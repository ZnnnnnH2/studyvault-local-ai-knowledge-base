import json
import threading
import time
import unittest
from unittest import mock

from helpers import DB_QA, STUCK_QA, WRONG_QA, DBTestCase, conversation

import analysis
import llm

FAKE_CFG = {"api_key": "test", "base_url": "http://127.0.0.1:9", "model": "fake-model", "timeout": 5, "samples": 3}


def msgs(pairs):
    return [{"message_id": n, "seq_no": n, "speaker": s, "content": c} for n, (s, c) in enumerate(pairs, 1)]


class RuleTest(unittest.TestCase):
    def test_pushback_admitted(self):
        found = analysis.rule_findings(msgs(WRONG_QA))
        self.assertEqual(found, [{"question_seq": 1, "answer_seq": 2, "outcome": "ai_wrong",
                                  "stuck": "不对吧，课本上说消除部分依赖是第二范式的要求，第三范式是消除传递依赖。"}])

    def test_accusations(self):
        for push in ("你是在骗我吧，书上不是这么写的", "你到底在说什么？前后矛盾了"):
            pairs = [("user", "TCP 三次握手为什么不是两次？"), ("assistant", "两次就够了，第三次只是习惯。"),
                     ("user", push), ("assistant", "抱歉，我前面的说法有误：第三次握手用来确认客户端收到了服务端的序号。")]
            self.assertEqual(analysis.rule_findings(msgs(pairs))[0]["outcome"], "ai_wrong", push)

    def test_stuck_points_at_original_question(self):
        found = analysis.rule_findings(msgs(STUCK_QA))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["question_seq"], found[0]["answer_seq"], found[0]["outcome"]), (1, 2, "stuck"))
        self.assertIn("还是没懂", found[0]["stuck"])

    def test_new_stuck_phrases(self):
        for said in ("能再解释一下吗", "我不知道为什么要加锁", "还是报错"):
            pairs = [("user", "死锁的四个条件是什么？"), ("assistant", "互斥、占有并等待、不可抢占、循环等待。"), ("user", said)]
            self.assertEqual(analysis.rule_findings(msgs(pairs))[0]["outcome"], "stuck", said)

    def test_default_first_question(self):
        self.assertEqual(analysis.rule_findings(msgs(DB_QA)),
                         [{"question_seq": 1, "answer_seq": 2, "stuck": None, "outcome": "understood"}])
        self.assertEqual(analysis.rule_findings(msgs([("assistant", "你好")])), [])

    def test_conditional_self_correction_ignored(self):
        pairs = [("user", "索引什么时候失效？"), ("assistant", "对列做函数运算时会失效。"),
                 ("assistant", "如果我之前说错了，请告诉我。")]
        self.assertEqual(analysis.rule_findings(msgs(pairs))[0]["outcome"], "understood")

    def test_guess_course(self):
        self.assertEqual(analysis.guess_course("事务隔离级别"), "数据库系统概论")
        self.assertIsNone(analysis.guess_course("今天吃什么"))


class PromptTest(unittest.TestCase):
    def test_redact_and_number(self):
        text = analysis.transcript(msgs([("user", "我的邮箱是 someone@example.com，手机 13912345678"), ("assistant", "好的")]))
        self.assertNotIn("someone@example.com", text)
        self.assertNotIn("13912345678", text)
        self.assertTrue(text.startswith("[1] 学生："))
        self.assertIn("[2] AI：", text)

    def test_truncation(self):
        long = msgs([("user", "问" * 5000), ("assistant", "答" * 20000)] * 20)
        text = analysis.transcript(long)
        self.assertLessEqual(len(text), analysis.PROMPT_BUDGET + 2000)
        self.assertIn("中间省略", text)
        self.assertIn("[1] 学生：", text)
        self.assertIn("[40] AI：", text)


class AnalyzeTest(DBTestCase):
    def setUp(self):
        super().setUp()
        self.store(conversation("a", DB_QA, "幻读"), conversation("b", WRONG_QA, "范式"), conversation("c", STUCK_QA, "TLB"))
        self.patches = [mock.patch.object(llm, "enabled", return_value=True),
                        mock.patch.object(llm, "config", return_value=FAKE_CFG)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def reply(self, messages):
        prompt = messages[1]["content"]
        if "范式" in prompt:
            return "```json\n" + json.dumps({"course": "数据库系统概论", "point": "规范化与模式设计", "tags": ["第三范式", "传递依赖", "第二范式"],
                                             "findings": [{"question_seq": 1, "answer_seq": 2, "stuck": "我分不清 2NF 和 3NF", "outcome": "ai_wrong"},
                                                          {"question_seq": 2, "answer_seq": 3, "stuck": None, "outcome": "stuck"}]},
                                            ensure_ascii=False) + "\n```"
        if "TLB" in prompt:
            return "这不是 JSON"
        raise TimeoutError("timed out")

    def test_llm_with_fallbacks(self):
        with mock.patch.object(llm, "chat", side_effect=self.reply):
            out = analysis.analyze(self.conn)
        self.assertEqual((out["source"], out["model"]), ("llm", "fake-model"))
        items = {i["title"]: i for i in out["items"]}
        norm = items["范式"]
        self.assertEqual((norm["source"], norm["error"], norm["point_name"]), ("llm", None, "规范化与模式设计"))
        self.assertEqual(len(norm["cards"]), 1)     # 第二条 question_seq 指向 AI 消息，丢掉
        card = norm["cards"][0]
        self.assertEqual((card["outcome"], card["status"], card["front"]), ("ai_wrong", "pending", WRONG_QA[0][1]))
        self.assertEqual(sorted(norm["tags"]), sorted(["第三范式", "传递依赖", "第二范式"]))
        self.assertEqual(items["TLB"]["source"], "rules")
        self.assertIn("JSON", items["TLB"]["error"])
        self.assertEqual(items["TLB"]["course_name"], "操作系统")
        self.assertIn("模型请求失败", items["幻读"]["error"])
        self.assertEqual(out["cards_added"], 3)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM conversation WHERE analyzed_at IS NULL").fetchone()[0], 0)

    def test_new_point_and_unknown_course(self):
        answers = iter([{"course": "数据库系统概论", "point": "MVCC 快照", "tags": ["MVCC"], "findings": []}])

        def chat(messages, *a, **k):
            return json.dumps(next(answers), ensure_ascii=False)
        with mock.patch.object(llm, "chat", side_effect=chat):
            out = analysis.analyze(self.conn, [1])
        self.assertEqual((out["items"][0]["point_name"], out["cards_added"]), ("MVCC 快照", 0))
        bad = {"course": "天文学", "point": "黑洞", "tags": [], "findings": []}
        with mock.patch.object(llm, "chat", return_value=json.dumps(bad, ensure_ascii=False)):
            out = analysis.analyze(self.conn, [3])
        self.assertIsNone(out["items"][0]["course_name"])

    def test_reanalyze_keeps_decided_cards(self):
        with mock.patch.object(llm, "enabled", return_value=False):
            first = analysis.analyze(self.conn)
        self.assertEqual(first["cards_added"], 3)
        ids = [c["card_id"] for i in first["items"] for c in i["cards"]]
        self.conn.execute("UPDATE card SET status='active', due_at=datetime('now') WHERE card_id=?", (ids[0],))
        self.conn.execute("UPDATE card SET status='dismissed' WHERE card_id=?", (ids[1],))
        with mock.patch.object(llm, "enabled", return_value=False):
            second = analysis.analyze(self.conn, [1, 2, 3])
        self.assertEqual(second["cards_added"], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM card").fetchone()[0], 3)

    def test_runs_concurrently(self):
        state = {"now": 0, "peak": 0}
        lock = threading.Lock()
        self.store(*[conversation(f"x{n}", DB_QA, f"并发 {n}") for n in range(12)])

        def chat(messages, *a, **k):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
            time.sleep(0.05)
            with lock:
                state["now"] -= 1
            return '{"course": null, "point": null, "tags": [], "findings": []}'
        with mock.patch.object(llm, "chat", side_effect=chat):
            out = analysis.analyze(self.conn)
        self.assertEqual(len(out["items"]), 15)
        self.assertGreater(state["peak"], 1)
        self.assertLessEqual(state["peak"], analysis.WORKERS)


if __name__ == "__main__":
    unittest.main()
