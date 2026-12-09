import json
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import app
import mistake_detect
from test_workflows import DatabaseTest


def dialogue(*turns):
    return [{"message_id": n, "speaker": speaker, "content": text} for n, (speaker, text) in enumerate(turns, start=1)]


class DetectRulesTest(DatabaseTest):
    def test_pushback_then_admission_marks_the_earlier_answer(self):
        found = mistake_detect.detect(dialogue(
            ("user", "投影会保留重复元组吗？"),
            ("assistant", "会的，关系代数的投影和 SQL 的 SELECT 一样保留重复元组。"),
            ("user", "不对吧，课本上说关系是集合，投影之后要去重。"),
            ("assistant", "你说得对，我前面说错了。关系代数的投影会去掉重复元组。"),
        ))
        self.assertEqual([(c["message_id"], c["annotation_type"], c["rule"]) for c in found], [(2, "CORRECTION", "pushback_admitted")])
        self.assertIn("课本上说", found[0]["evidence"])
        self.assertIn("你说得对", found[0]["suggestion"])

    def test_blunt_accusations_count_as_pushback(self):
        # Wording from the redacted real sample: students accuse rather than cite the textbook.
        for push in ("你是在骗我吧 这里不是 idea 生成的阶段吗？", "哪里有想法！你到底在说什么！"):
            found = mistake_detect.detect(dialogue(
                ("user", "一批想法怎么分配学科？"),
                ("assistant", "一批 112 个想法分到 112 个不同的学科。"),
                ("user", push),
                ("assistant", "你说得对，那句话我写得不准确。分配学科时还没有想法。"),
            ))
            self.assertEqual([(c["message_id"], c["rule"]) for c in found], [(2, "pushback_admitted")], push)

    def test_code_edits_and_conditionals_are_not_admissions(self):
        found = mistake_detect.detect(dialogue(
            ("user", "帮我把测试跑一下"),
            ("assistant", "测试有一处失败。"),
            ("assistant", "我把 contract 类型也修正一下，避免后面再有人按旧假设写错。"),
            ("user", "继续"),
            ("assistant", "若原文不是这样，我会明确更正之前的结论。"),
            ("assistant", "```python\n# 我之前写错了\n```\n已完成。"),
        ))
        self.assertEqual(found, [])

    def test_self_correction_that_points_back_counts(self):
        found = mistake_detect.detect(dialogue(
            ("user", "2PL 能防止死锁吗？"),
            ("assistant", "能，两阶段锁可以保证不发生死锁。"),
            ("assistant", "更正一下，我刚才说错了：2PL 只保证冲突可串行化，不保证无死锁。"),
        ))
        self.assertEqual([(c["message_id"], c["rule"]) for c in found], [(2, "self_corrected")])

    def test_confusion_at_the_end_or_repeated(self):
        ended = mistake_detect.detect(dialogue(
            ("user", "除运算在求什么？"), ("assistant", "求选了全部课程的学生。"),
            ("user", "还是有点绕，为什么要先做笛卡尔积再减？"), ("assistant", "可以这样想……"),
        ))
        self.assertEqual([(c["message_id"], c["annotation_type"], c["rule"]) for c in ended], [(3, "QUESTION", "ends_confused")])
        repeated = mistake_detect.detect(dialogue(
            ("user", "没懂 MVCC 的快照"), ("assistant", "解释一"),
            ("user", "还是不太明白版本链"), ("assistant", "解释二"),
            ("user", "好的谢谢，我去看看例题"), ("assistant", "不客气"),
        ))
        self.assertEqual([(c["message_id"], c["rule"]) for c in repeated], [(3, "repeated_confusion")])
        # "卡住" about a program hanging is not the student being stuck.
        self.assertEqual(mistake_detect.detect(dialogue(("user", "为什么会卡住？进程一直不退出"), ("assistant", "看一下日志"))), [])


class CandidateApiTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        manifest = self.directory / "detect.jsonl"
        rows = [{
            "platform": "ChatGPT", "source_id": "detect-01", "title": "投影与去重", "started_at": "2026-01-01T00:00:00Z",
            "summary": "合成对话", "tags": ["数据库"], "knowledge_points": ["SQL 与查询"],
            "messages": [
                {"speaker": "user", "content": "投影会保留重复元组吗？", "created_at": "2026-01-01T00:00:00Z"},
                {"speaker": "assistant", "content": "会，和 SELECT 一样保留重复。", "created_at": "2026-01-01T00:00:01Z"},
                {"speaker": "user", "content": "不对，课本上说投影要去重。", "created_at": "2026-01-01T00:00:02Z"},
                {"speaker": "assistant", "content": "你说得对，我之前说错了，投影会去重。", "created_at": "2026-01-01T00:00:03Z"},
                {"speaker": "user", "content": "那 SQL 为什么默认不去重？还是没懂。", "created_at": "2026-01-01T00:00:04Z"},
            ],
        }]
        for row in rows:
            row.update(message_count=len(row["messages"]),
                       user_message_count=sum(m["speaker"] == "user" for m in row["messages"]),
                       assistant_message_count=sum(m["speaker"] == "assistant" for m in row["messages"]))
        manifest.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        notes = self.directory / "notes.jsonl"
        notes.write_text(json.dumps({"platform": "ChatGPT", "source_id": "detect-01", "summary_manual": "合成对话",
                                     "intent": "学习", "topics": ["投影"], "key_points": [], "unresolved_questions": [],
                                     "action_items": [], "quality": "有效", "confidence": "high"}, ensure_ascii=False) + "\n",
                         encoding="utf-8")
        app.restore_bundled(manifest, notes)
        self.client = self.enterContext(TestClient(app.app))

    def test_scan_confirm_reject_and_rescan(self):
        self.assertEqual(self.client.get("/api/mistakes").json()["summary"]["correction"], 0)
        first = self.client.post("/api/mistakes/scan").json()
        self.assertEqual((first["added_correction"], first["added_question"], first["proposed"]), (1, 1, 2))
        self.assertEqual(self.client.post("/api/mistakes/scan").json()["added"], 0)

        listing = self.client.get("/api/mistakes/candidates").json()
        self.assertEqual(listing["total"], 2)
        correction = next(i for i in listing["items"] if i["annotation_type"] == "CORRECTION")
        question = next(i for i in listing["items"] if i["annotation_type"] == "QUESTION")
        self.assertEqual((correction["seq_no"], correction["speaker"], correction["point_name"]), (2, "assistant", "SQL 与查询"))

        done = self.client.post(f"/api/mistakes/candidates/{correction['candidate_id']}/confirm",
                                json={"content": "错误：投影保留重复。正确：关系代数投影去重。"}).json()
        self.assertEqual(done["confirmed"], 1)
        book = self.client.get("/api/mistakes").json()
        self.assertEqual(book["summary"]["correction"], 1)
        self.assertIn("关系代数投影去重", json.dumps(book, ensure_ascii=False))
        # Confirming twice is harmless and does not add a second note.
        again = self.client.post(f"/api/mistakes/candidates/{correction['candidate_id']}/confirm").json()
        self.assertEqual(again["annotation_id"], done["annotation_id"])

        rejected = self.client.post(f"/api/mistakes/candidates/{question['candidate_id']}/reject").json()
        self.assertEqual((rejected["proposed"], rejected["confirmed"], rejected["rejected"], rejected["confirm_rate"]), (0, 1, 1, 0.5))
        self.assertEqual(self.client.post("/api/mistakes/scan").json()["added"], 0)
        self.assertEqual(self.client.post(f"/api/mistakes/candidates/{question['candidate_id']}/confirm").status_code, 409)
        self.assertEqual(self.client.post(f"/api/mistakes/candidates/{question['candidate_id']}/reopen").json()["proposed"], 1)

        # Deleting the note keeps the decision but drops the link.
        self.client.delete(f"/api/annotations/{done['annotation_id']}").raise_for_status()
        with app.connect() as db:
            row = db.execute("SELECT status, annotation_id FROM mistake_candidate WHERE candidate_id=?",
                             (correction["candidate_id"],)).fetchone()
        self.assertEqual(tuple(row), ("CONFIRMED", None))

    def test_message_already_noted_is_not_proposed(self):
        with app.connect() as db:
            mid = db.execute("SELECT message_id FROM message WHERE seq_no=5").fetchone()[0]
        self.client.post("/api/annotations", json={"message_id": mid, "annotation_type": "QUESTION", "content": "自己记的"}).raise_for_status()
        result = self.client.post("/api/mistakes/scan").json()
        self.assertEqual((result["added_question"], result["added_correction"]), (0, 1))

    def test_bundled_corpus_check_matches_eval(self):
        """The shipped synthetic corpus: every planted AI error is proposed on the exact message, no false alarms."""
        import sys
        sys.path.insert(0, str(Path(app.__file__).resolve().parent / "eval"))
        import run_mistake_detect_eval
        stats = run_mistake_detect_eval.synthetic()["stats"]
        self.assertEqual(stats["correction_exact"], stats["correction_truth"])
        self.assertEqual(stats.get("correction_false_conv", 0), 0)
        self.assertEqual(stats.get("question_false_conv", 0), 0)
        self.assertGreaterEqual(stats["question_hit_conv"], stats["question_truth"] - 1)


class ImportScanTest(DatabaseTest):
    def test_import_proposes_candidates_for_the_new_conversation(self):
        app.init_db()
        messages = [("user", "WHERE 和 HAVING 谁先执行？"), ("assistant", "HAVING 在 GROUP BY 之前执行，所以是先筛选再分组。"),
                    ("user", "不对吧，课本上说 HAVING 是分组之后才过滤的。"), ("assistant", "你说得对，抱歉，HAVING 在 GROUP BY 之后执行。")]
        result = app.import_parsed({"path": "fixture.jsonl", "source_id": "import-scan", "title": "HAVING 顺序", "started_at": None,
                                    "messages": [{"speaker": s, "content": c, "created_at": None} for s, c in messages]}, "Codex")
        with app.connect() as db:
            rows = db.execute("""SELECT mc.rule, m.seq_no FROM mistake_candidate mc JOIN message m USING(message_id)
                                 WHERE m.conversation_id=?""", (result["conversation_id"],)).fetchall()
        self.assertEqual([tuple(r) for r in rows], [("pushback_admitted", 2)])


class LegacyLabelTests(unittest.TestCase):
    def test_old_labels_are_shortened_once(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE mistake_candidate(candidate_id INTEGER PRIMARY KEY, suggestion TEXT)")
        db.execute("CREATE TABLE annotation(annotation_id INTEGER PRIMARY KEY, content TEXT)")
        db.executemany("INSERT INTO mistake_candidate(suggestion) VALUES(?)", [
            ("学生指出：投影要去重\nAI 随后承认：你说得对",), ("AI 在后面自己更正：应为 3NF",),
            ("这段对话里 3 次说没懂，最后一次：还是没懂闭包",), ("我自己写的笔记",)])
        db.execute("INSERT INTO annotation(content) VALUES('对话结束时还没弄懂：MVCC 怎么回滚')")
        self.assertEqual(mistake_detect.migrate_legacy_labels(db), 4)
        self.assertEqual([r[0] for r in db.execute("SELECT suggestion FROM mistake_candidate")],
                         ["你：投影要去重\nAI：你说得对", "AI 更正：应为 3NF", "还是没懂闭包", "我自己写的笔记"])
        self.assertEqual(db.execute("SELECT content FROM annotation").fetchone()[0], "MVCC 怎么回滚")
        self.assertEqual(mistake_detect.migrate_legacy_labels(db), 0)
