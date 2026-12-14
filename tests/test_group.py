"""班级路由（group.py）的测试：路由挂在一个空的 FastAPI 上，每个人一个临时学生库，
班级服务用进程内的 TestClient(server.app)。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

import db
import group
import privacy
import server

SERVER_URL = "http://class.test"
QUESTION = "SQL 标准里可重复读能不能防止幻读？"
ANSWER = ("可以。可重复读（REPEATABLE READ）隔离级别可以防止幻读，因为事务开始后读到的数据都不会变。\n\n"
          "比如事务 A 两次执行 `SELECT COUNT(*) FROM orders WHERE amount > 100`，中间事务 B 插入了一行，"
          "A 两次读到的结果一样。")
OTHER_Q = "B+ 树索引为什么适合范围查询？"
OTHER_A = "B+ 树的叶子节点按键值顺序用指针连起来，找到范围的起点后顺着叶子链表往后扫就行。"
BODY = "SQL 标准里可重复读允许幻读，只有可串行化才禁止。MySQL InnoDB 在可重复读下用间隙锁避免幻读，这是实现行为，不是标准规定。"
BASIS = "SQL-92 标准隔离级别定义"


def seed_card(path: Path, question: str, answer: str, *, outcome: str = "understood", status: str = "active",
              point: str | None = "事务与并发", external_id: str = "c1") -> int:
    """直接写 SQL 插入一段两条消息的会话和它的分析卡，返回 card_id。"""
    with db.connect(path) as conn:
        course_id = conn.execute("INSERT OR IGNORE INTO course(course_name) VALUES ('数据库系统概论')").lastrowid
        course_id = conn.execute("SELECT course_id FROM course WHERE course_name = '数据库系统概论'").fetchone()[0]
        point_id = None
        if point:
            conn.execute("INSERT OR IGNORE INTO knowledge_point(course_id, point_name) VALUES (?, ?)", (course_id, point))
            point_id = conn.execute("SELECT point_id FROM knowledge_point WHERE point_name = ?", (point,)).fetchone()[0]
        source_id = conn.execute("SELECT source_id FROM source WHERE platform = 'ChatGPT'").fetchone()[0]
        batch_id = conn.execute("INSERT INTO import_batch(file_name, added) VALUES ('conversations.json', 1)").lastrowid
        conv = conn.execute("""INSERT INTO conversation(source_id, batch_id, external_id, title, started_at, course_id, point_id)
                               VALUES (?, ?, ?, ?, '2026-12-01 08:00:00', ?, ?)""",
                            (source_id, batch_id, external_id, question[:30], course_id, point_id)).lastrowid
        q = conn.execute("""INSERT INTO message(conversation_id, batch_id, seq_no, speaker, content, created_at)
                            VALUES (?, ?, 1, 'user', ?, '2026-12-01 08:00:00')""", (conv, batch_id, question)).lastrowid
        a = conn.execute("""INSERT INTO message(conversation_id, batch_id, seq_no, speaker, content, created_at)
                            VALUES (?, ?, 2, 'assistant', ?, '2026-12-01 08:00:30')""", (conv, batch_id, answer)).lastrowid
        return conn.execute(
            """INSERT INTO card(conversation_id, question_message_id, answer_message_id, course_id, point_id, front, back,
                                outcome, origin, status, due_at, interval_days, streak)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'analysis', ?, ?, 3, 1)""",
            (conv, q, a, course_id, point_id, question, answer, outcome, status,
             "2026-12-20 00:00:00" if status == "active" else None)).lastrowid


class GroupTestBase(unittest.TestCase):
    people = ("ta", "hu", "wang")

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"STUDYVAULT_SERVER_DB": str(root / "server.db"),
                                                "STUDYVAULT_SERVER_URL": SERVER_URL})
        self.env.start()
        self.terms = mock.patch.object(privacy, "LOCAL_TERMS", root / "no-terms.local")
        self.terms.start()
        self.paths = {p: root / f"{p}.db" for p in self.people}
        for path in self.paths.values():
            db.init_db(path)
        self.server = TestClient(server.app)
        self.calls: list[tuple[str, str]] = []

        def transport(method, url, payload, token, timeout):
            parts = urlsplit(url)
            self.assertEqual(f"{parts.scheme}://{parts.netloc}", SERVER_URL)
            self.calls.append((method, parts.path))
            r = self.server.request(method, parts.path + (f"?{parts.query}" if parts.query else ""), json=payload,
                                    headers={"Authorization": f"Bearer {token}"} if token else {})
            return r.status_code, r.json()

        self.transport = mock.patch.object(group, "transport", transport)
        self.transport.start()
        app = FastAPI()
        app.include_router(group.router)
        self.client = TestClient(app)
        group._uploads_seen.clear()

    def tearDown(self) -> None:
        self.transport.stop()
        self.terms.stop()
        self.env.stop()
        self.tmp.cleanup()

    def as_(self, who: str) -> TestClient:
        os.environ["STUDYVAULT_DB"] = str(self.paths[who])
        return self.client

    def ok(self, response, status: int = 200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def setup_class(self) -> str:
        created = self.ok(self.as_("ta").post("/api/group/create", json={"name": "数据库期末", "alias": "助教"}))
        self.ok(self.as_("hu").post("/api/group/join", json={"invite_code": created["invite_code"], "alias": "小胡"}))
        self.ok(self.as_("wang").post("/api/group/join", json={"invite_code": created["invite_code"], "alias": "小王"}))
        return created["invite_code"]


class EndToEndTest(GroupTestBase):
    def test_erratum_and_supplement_flow(self) -> None:
        # 1. 老师建班，两个学生加入
        self.setup_class()
        ta = self.ok(self.as_("ta").get("/api/group"))
        self.assertEqual((ta["role"], ta["server_url"], ta["group_name"]), ("teacher", SERVER_URL, "数据库期末"))
        self.assertNotIn("token", ta)

        # 2. 小胡上传一张 AI 答错的卡；另一张卡讲别的，不该匹配
        wrong_id = seed_card(self.paths["hu"], QUESTION, ANSWER)
        other_id = seed_card(self.paths["hu"], OTHER_Q, OTHER_A, point="索引", external_id="c2")
        preview = self.ok(self.as_("hu").post("/api/group/upload/preview", json={"card_ids": [wrong_id]}))
        self.assertEqual(preview["items"][0]["answer"], ANSWER)
        self.assertEqual(preview["items"][0]["hidden"], [])
        self.assertEqual(self.ok(self.as_("hu").post("/api/group/upload", json={"card_ids": [wrong_id]})), {"uploaded": 1})
        with db.connect(self.paths["hu"]) as conn:
            self.assertIsNotNone(conn.execute("SELECT uploaded_at FROM card WHERE card_id = ?", (wrong_id,)).fetchone()[0])
        self.as_("ta")
        self.assertEqual(group.teacher_counts(), {"new_uploads": 1})

        # 3. 老师看上传，取规则草稿，补上正确说法后发给全班
        uploads = self.ok(self.as_("ta").get("/api/teacher/uploads"))
        self.assertEqual(group.teacher_counts(), {"new_uploads": 0})
        upload = uploads["items"][0]
        self.assertEqual((upload["alias"], upload["question"]), ("小胡", QUESTION))
        with mock.patch.object(group.llm, "enabled", return_value=False):
            draft = self.ok(self.as_("ta").post("/api/teacher/draft", json={"upload_id": upload["upload_id"]}))
        self.assertEqual(draft, {"wrong_claim": "可重复读（REPEATABLE READ）隔离级别可以防止幻读，因为事务开始后读到的数据都不会变",
                                 "body": "", "basis": "", "source": "rule", "model": None})
        erratum = self.ok(self.as_("ta").post("/api/teacher/notices", json={
            "kind": "erratum", "course": upload["course"], "point": upload["point"], "wrong_claim": draft["wrong_claim"],
            "body": BODY, "basis": BASIS, "upload_id": upload["upload_id"]}))
        key = erratum["notice_key"]
        self.assertEqual(erratum["recipients"], 2)

        # 4. 小胡预览：这张卡匹配，另一张不匹配
        self.as_("hu")
        self.assertEqual(group.new_notice_count(), 1)
        notices = self.ok(self.client.get("/api/group/notices"))["items"]
        self.assertEqual([(n["notice_key"], n["state"], n["author"]) for n in notices], [(key, "new", "助教")])
        matches = self.ok(self.client.post(f"/api/group/notices/{key}/preview"))["matches"]
        self.assertEqual([m["card"]["card_id"] for m in matches], [wrong_id])
        self.assertIn("可以防止幻读", matches[0]["sentence"])
        self.assertEqual(matches[0]["score"], 1.0)
        self.assertNotIn(other_id, [m["card"]["card_id"] for m in matches])

        # 应用：背面改掉、加批注、回执
        self.assertEqual(self.ok(self.client.post(f"/api/group/notices/{key}/apply", json={})), {"changed": 1})
        card = self.card("hu", wrong_id)
        self.assertEqual(card["back"], f"{BODY}\n\n依据：{BASIS}")
        self.assertEqual((card["outcome"], card["status"], card["interval_days"], card["streak"]), ("ai_wrong", "active", 0, 1 - 1))
        self.assertEqual(card["change"]["notice_key"], key)
        notes = self.annotations("hu")
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]["kind"], notes[0]["author"]), ("correction", "teacher"))
        self.assertEqual(notes[0]["content"], f"AI 说「{draft['wrong_claim']}」不对。正确：{BODY}依据：{BASIS}")
        self.assertIn(("POST", f"/notices/{key}/receipt"), self.calls)
        self.assertEqual(self.ok(self.client.post(f"/api/group/notices/{key}/apply")), {"changed": 0})
        notices = self.ok(self.client.get("/api/group/notices"))["items"]
        self.assertEqual((notices[0]["state"], notices[0]["cards_changed"]), ("applied", 1))
        self.assertEqual(group.new_notice_count(), 0)

        sent = {n["notice_key"]: n for n in self.ok(self.as_("ta").get("/api/teacher/notices"))["items"]}
        self.assertEqual((sent[key]["applied"], sent[key]["cards_changed"], sent[key]["seen"]), (1, 1, 1))
        detail = self.ok(self.as_("ta").get(f"/api/teacher/notices/{key}"))
        self.assertEqual({r["alias"]: r["cards_changed"] for r in detail["receipts"]}, {"小胡": 1, "小王": 0})
        uploads = self.ok(self.as_("ta").get("/api/teacher/uploads"))
        self.assertEqual(uploads["items"][0]["notices"], [{"notice_key": key, "kind": "erratum"}])

        # 撤销：卡片和批注恢复，回执清掉
        undone = self.ok(self.as_("hu").post(f"/api/group/changes/{card['change']['change_id']}/undo"))["card"]
        self.assertEqual((undone["back"], undone["outcome"], undone["interval_days"], undone["streak"], undone["due_at"]),
                         (ANSWER, "understood", 3, 1, "2026-12-20 00:00:00"))
        self.assertIsNone(undone["change"])
        self.assertEqual(self.annotations("hu"), [])
        self.assertEqual(self.client.post(f"/api/group/changes/{card['change']['change_id']}/undo").status_code, 409)
        self.assertEqual(self.ok(self.client.get("/api/group/notices"))["items"][0]["state"], "undone")
        detail = self.ok(self.as_("ta").get(f"/api/teacher/notices/{key}"))
        self.assertEqual((detail["applied"], detail["cards_changed"]), (0, 0))

        # 5. 补充卡只发给小王
        members = {m["alias"]: m for m in self.ok(self.as_("ta").get("/api/teacher/members"))}
        supplement = self.ok(self.as_("ta").post("/api/teacher/notices", json={
            "kind": "supplement", "course": "数据库系统概论", "point": "事务与并发",
            "front": "SQL 标准里，可重复读允许哪种读现象？", "body": "幻读。", "basis": BASIS,
            "member_ids": [members["小王"]["member_id"]]}))
        skey = supplement["notice_key"]
        self.as_("wang")
        self.assertEqual(group.new_notice_count(), 2)
        states = {n["notice_key"]: n["state"] for n in self.ok(self.client.get("/api/group/notices"))["items"]}
        self.assertEqual(states, {key: "new", skey: "new"})
        shown = self.ok(self.client.post(f"/api/group/notices/{skey}/preview"))
        self.assertEqual(shown, {"card": {"front": "SQL 标准里，可重复读允许哪种读现象？", "back": f"幻读。\n\n依据：{BASIS}",
                                          "course": "数据库系统概论", "point": "事务与并发"}})
        self.assertEqual(self.ok(self.client.post(f"/api/group/notices/{skey}/apply")), {"changed": 1})
        self.assertEqual(self.client.post(f"/api/group/notices/{skey}/apply").status_code, 409)
        with db.connect(self.paths["wang"]) as conn:
            row = dict(conn.execute("""SELECT c.*, co.course_name, kp.point_name FROM card c
                                       JOIN course co USING (course_id) JOIN knowledge_point kp USING (point_id)
                                       WHERE notice_key = ?""", (skey,)).fetchone())
        self.assertEqual((row["origin"], row["status"], row["course_name"], row["point_name"]),
                         ("teacher", "active", "数据库系统概论", "事务与并发"))
        self.assertIsNotNone(row["due_at"])
        # 小王本机没有对应的卡：勘误处理过就是 no_match
        self.assertEqual(self.ok(self.client.post(f"/api/group/notices/{key}/preview")), {"matches": []})
        self.assertEqual(self.ok(self.client.post(f"/api/group/notices/{key}/apply")), {"changed": 0})
        states = {n["notice_key"]: n["state"] for n in self.ok(self.client.get("/api/group/notices"))["items"]}
        self.assertEqual(states, {key: "no_match", skey: "applied"})

        # 小胡始终看不到这张补充卡
        self.as_("hu")
        self.assertEqual([n["notice_key"] for n in self.ok(self.client.get("/api/group/notices"))["items"]], [key])
        self.assertEqual(self.client.post(f"/api/group/notices/{skey}/preview").status_code, 404)
        self.assertEqual(self.client.post(f"/api/group/notices/{skey}/apply").status_code, 404)

        md = self.as_("ta").get("/api/teacher/export.md")
        self.assertEqual(md.status_code, 200)
        self.assertIn("| 数据库系统概论 | 事务与并发 | 1 | 1 | 0 | 0 | 2 |", md.text)
        summary = self.ok(self.as_("ta").get("/api/teacher/summary"))
        self.assertEqual((summary["members"], summary["totals"]["ai_wrong"]), ({"students": 2, "uploaded": 1}, 0))

    def card(self, who: str, card_id: int) -> dict:
        import cards
        with db.connect(self.paths[who]) as conn:
            return cards.fetch(conn, [card_id])[0]

    def annotations(self, who: str) -> list[dict]:
        with db.connect(self.paths[who]) as conn:
            return db.rows(conn.execute("SELECT kind, author, content FROM annotation ORDER BY annotation_id"))


class GroupRouteTest(GroupTestBase):
    def test_membership_and_errors(self) -> None:
        with db.connect(self.paths["hu"]) as conn:
            self.assertIsNone(group.membership(conn))
        self.as_("hu")
        self.assertIsNone(group.new_notice_count())
        self.assertIsNone(self.ok(self.client.get("/api/group")))
        r = self.client.post("/api/group/join", json={"invite_code": "NOPE2345", "alias": "小胡"})
        self.assertEqual((r.status_code, r.json()["detail"]), (404, "邀请码不存在，请向老师确认"))
        self.assertEqual(self.client.post("/api/group/upload", json={"card_ids": [1]}).json()["detail"], "还没有加入班级，请先加入")

        code = self.setup_class()
        r = self.as_("hu").post("/api/group/join", json={"invite_code": code, "alias": "小胡"})
        self.assertEqual((r.status_code, r.json()["detail"]), (409, "已经加入了一个班级，请先退出"))
        self.assertEqual(self.as_("hu").get("/api/teacher/summary").status_code, 403)
        self.assertEqual(self.as_("ta").get("/api/group/notices").status_code, 403)
        r = self.as_("hu").post("/api/group/join", json={"invite_code": code, "alias": "小胡", "server_url": "ftp://x"})
        self.assertEqual(r.status_code, 409)

        with db.connect(self.paths["hu"]) as conn:
            m = group.membership(conn)
        self.assertEqual(set(m), {"group_id", "group_name", "alias", "role", "invite_code", "server_url", "joined_at"})
        self.assertEqual((m["role"], m["invite_code"]), ("student", None))

        def down(*_args):
            raise OSError("refused")
        with mock.patch.object(group, "transport", down):
            self.as_("hu")
            self.assertIsNone(group.new_notice_count())
            r = self.client.get("/api/group/notices")
            self.assertEqual((r.status_code, r.json()["detail"]), (503, "连不上班级服务，请检查服务地址后重试"))
            self.as_("ta")
            self.assertEqual(group.teacher_counts(), {"new_uploads": None})

        self.assertEqual(self.ok(self.as_("wang").delete("/api/group")), {"left": 1})
        self.assertIsNone(self.ok(self.client.get("/api/group")))

    def test_upload_redacts_and_only_active(self) -> None:
        self.setup_class()
        card_id = seed_card(self.paths["hu"], "我的学号 20231234，作业里这道可重复读的题怎么做？", ANSWER)
        pending = seed_card(self.paths["hu"], OTHER_Q, OTHER_A, status="pending", external_id="c2")
        item = self.ok(self.as_("hu").post("/api/group/upload/preview", json={"card_ids": [card_id]}))["items"][0]
        self.assertEqual(item["hidden"], ["学号"])
        self.assertNotIn("20231234", item["question"])
        self.assertEqual(set(item), {"card_id", "card_key", "course", "point", "question", "answer", "stuck", "outcome", "hidden"})
        r = self.client.post("/api/group/upload", json={"card_ids": [card_id, pending]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post("/api/group/upload/preview", json={"card_ids": [9999]}).status_code, 404)
        self.ok(self.client.post("/api/group/upload", json={"card_ids": [card_id]}))
        question = self.ok(self.as_("ta").get("/api/teacher/uploads"))["items"][0]["question"]
        self.assertNotIn("20231234", question)
        self.assertIn("〔学号已隐去〕", question)

    def test_withdraw_upload(self) -> None:
        self.setup_class()
        uploaded = seed_card(self.paths["hu"], QUESTION, ANSWER)
        kept = seed_card(self.paths["hu"], OTHER_Q, OTHER_A, point="索引", external_id="c2")
        never = seed_card(self.paths["hu"], "没上传的卡", OTHER_A, point="索引", external_id="c3")
        self.ok(self.as_("hu").post("/api/group/upload", json={"card_ids": [uploaded, kept]}))
        self.assertEqual(self.ok(self.as_("ta").get("/api/teacher/uploads"))["total"], 2)

        r = self.ok(self.as_("hu").post("/api/group/upload/withdraw", json={"card_ids": [uploaded, never]}))
        self.assertEqual(r, {"withdrawn": 1})
        self.assertIn(("DELETE", "/uploads/"), [(m, p[:9]) for m, p in self.calls])
        items = self.ok(self.as_("ta").get("/api/teacher/uploads"))["items"]
        self.assertEqual([u["question"] for u in items], [OTHER_Q])
        with db.connect(self.paths["hu"]) as conn:
            marks = dict(conn.execute("SELECT card_id, uploaded_at IS NOT NULL FROM card"))
        self.assertEqual(marks, {uploaded: 0, kept: 1, never: 0})

        # 班级服务那边已经没有了（比如被删过）：本机照样标成未上传
        with db.connect(self.paths["hu"]) as conn:
            conn.execute("UPDATE card SET uploaded_at = datetime('now') WHERE card_id = ?", (uploaded,))
        self.assertEqual(self.ok(self.as_("hu").post("/api/group/upload/withdraw", json={"card_ids": [uploaded]})),
                         {"withdrawn": 1})
        self.ok(self.as_("ta").post("/api/group/upload/withdraw", json={"card_ids": [kept]}), 403)

    def test_pending_card_matches_and_selected_cards(self) -> None:
        self.setup_class()
        a = seed_card(self.paths["hu"], QUESTION, ANSWER, status="pending")
        b = seed_card(self.paths["hu"], "可重复读和幻读的关系？", "在可重复读级别下，同一个事务里可重复读隔离级别可以防止幻读。",
                      point=None, external_id="c2")
        dismissed = seed_card(self.paths["hu"], "再问一次", ANSWER, status="dismissed", external_id="c3")
        notice = self.ok(self.as_("ta").post("/api/teacher/notices", json={
            "kind": "erratum", "course": "数据库系统概论", "point": "事务与并发",
            "wrong_claim": "可重复读隔离级别可以防止幻读", "body": BODY}))
        key = notice["notice_key"]
        matches = self.ok(self.as_("hu").post(f"/api/group/notices/{key}/preview"))["matches"]
        self.assertEqual(sorted(m["card"]["card_id"] for m in matches), sorted([a, b]))
        self.assertNotIn(dismissed, [m["card"]["card_id"] for m in matches])
        r = self.client.post(f"/api/group/notices/{key}/apply", json={"card_ids": [dismissed]})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.ok(self.client.post(f"/api/group/notices/{key}/apply", json={"card_ids": [a]})), {"changed": 1})
        with db.connect(self.paths["hu"]) as conn:
            status, back = conn.execute("SELECT status, back FROM card WHERE card_id = ?", (a,)).fetchone()
            note = conn.execute("SELECT content FROM annotation").fetchone()[0]
        self.assertEqual((status, back), ("active", BODY))
        self.assertEqual(note, f"AI 说「可重复读隔离级别可以防止幻读」不对。正确：{BODY}")
        change_id = self.ok(self.client.post(f"/api/group/notices/{key}/preview"))["matches"]
        change_id = next(m["card"]["change"]["change_id"] for m in change_id if m["card"]["card_id"] == a)
        restored = self.ok(self.client.post(f"/api/group/changes/{change_id}/undo"))["card"]
        self.assertEqual((restored["status"], restored["due_at"]), ("pending", None))


class DraftTest(GroupTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.setup_class()
        seed_card(self.paths["hu"], QUESTION, ANSWER)
        with db.connect(self.paths["hu"]) as conn:
            card_id = conn.execute("SELECT card_id FROM card").fetchone()[0]
        self.ok(self.as_("hu").post("/api/group/upload", json={"card_ids": [card_id]}))
        self.upload_id = self.ok(self.as_("ta").get("/api/teacher/uploads"))["items"][0]["upload_id"]
        self.cfg = mock.patch.object(group.llm, "config", return_value={"model": "step-5"})
        self.cfg.start()

    def tearDown(self) -> None:
        self.cfg.stop()
        super().tearDown()

    def test_llm_draft(self) -> None:
        reply = json.dumps({"wrong_claim": "可重复读（REPEATABLE READ）隔离级别可以防止幻读", "body": BODY, "basis": BASIS},
                           ensure_ascii=False)
        with mock.patch.object(group.llm, "enabled", return_value=True), \
                mock.patch.object(group.llm, "chat", return_value="```json\n" + reply + "\n```") as chat:
            draft = self.ok(self.as_("ta").post("/api/teacher/draft", json={"upload_id": self.upload_id}))
        self.assertEqual(draft, {"wrong_claim": "可重复读（REPEATABLE READ）隔离级别可以防止幻读", "body": BODY, "basis": BASIS,
                                 "source": "llm", "model": "step-5"})
        prompt = chat.call_args[0][0][0]["content"]
        self.assertIn(QUESTION, prompt)
        self.assertIn("可以防止幻读", prompt)

    def test_llm_failure_falls_back(self) -> None:
        with mock.patch.object(group.llm, "enabled", return_value=True), \
                mock.patch.object(group.llm, "chat", side_effect=OSError("timeout")):
            draft = self.ok(self.as_("ta").post("/api/teacher/draft", json={"upload_id": self.upload_id}))
        self.assertEqual((draft["source"], draft["model"], draft["body"]), ("rule", None, ""))
        self.assertTrue(draft["wrong_claim"].startswith("可重复读"))
        with mock.patch.object(group.llm, "enabled", return_value=True), \
                mock.patch.object(group.llm, "chat", return_value="抱歉，我无法判断。"):
            draft = self.ok(self.as_("ta").post("/api/teacher/draft", json={"upload_id": self.upload_id}))
        self.assertEqual(draft["source"], "rule")
        self.assertEqual(self.client.post("/api/teacher/draft", json={"upload_id": 9999}).status_code, 404)


class QuestionGroupTest(GroupTestBase):
    WANG_Q = "可重复读到底防不防幻读？"

    def setUp(self) -> None:
        super().setUp()
        self.setup_class()
        rr = seed_card(self.paths["hu"], QUESTION, ANSWER, outcome="ai_wrong")
        bplus = seed_card(self.paths["hu"], OTHER_Q, OTHER_A, point="索引与查询优化", external_id="c2")
        self.ok(self.as_("hu").post("/api/group/upload", json={"card_ids": [rr, bplus]}))
        self.wang_card = seed_card(self.paths["wang"], self.WANG_Q, ANSWER, outcome="stuck")
        self.ok(self.as_("wang").post("/api/group/upload", json={"card_ids": [self.wang_card]}))
        # 编号按老师看到的上传顺序（最新在前）
        self.order = [u["question"] for u in self.ok(self.as_("ta").get("/api/teacher/uploads"))["items"]]
        self.cfg = mock.patch.object(group.llm, "config", return_value={"model": "step-5"})
        self.cfg.start()
        group._question_groups.clear()

    def tearDown(self) -> None:
        self.cfg.stop()
        super().tearDown()

    def n(self, question: str) -> int:
        return self.order.index(question) + 1

    def test_llm_groups_same_question(self) -> None:
        reply = json.dumps({"groups": [
            {"title": "可重复读能不能防幻读", "stuck": "分不清标准和 MySQL 的做法",
             "ids": [self.n(QUESTION), str(self.n(self.WANG_Q)), 99, self.n(QUESTION)]},
        ]}, ensure_ascii=False)
        self.assertIsNone(self.ok(self.client.get("/api/teacher/questions"))["result"])
        with mock.patch.object(group.llm, "enabled", return_value=True), \
                mock.patch.object(group.llm, "chat", return_value=reply) as chat:
            result = self.ok(self.client.post("/api/teacher/questions", json={}))["result"]
        prompt = chat.call_args.args[0][0]["content"]
        self.assertIn(f"{self.n(self.WANG_Q)}｜事务与并发｜｜{self.WANG_Q}", prompt)
        self.assertEqual((result["source"], result["model"], result["uploads"]), ("llm", "step-5", 3))
        first, second = result["groups"]
        self.assertEqual((first["title"], first["stuck"], first["students"], first["questions"], first["stuck_cards"],
                          first["ai_wrong"], first["points"]),
                         ("可重复读能不能防幻读", "分不清标准和 MySQL 的做法", 2, 2, 1, 1, ["事务与并发"]))
        self.assertEqual({i["alias"] for i in first["items"]}, {"小胡", "小王"})
        # 模型漏掉的卡单独成一类，标题取提问
        self.assertEqual((second["title"], second["questions"], second["points"]), (OTHER_Q, 1, ["索引与查询优化"]))
        group._question_groups.clear()   # 重启以后从库旁边的 .questions.json 读回来
        again = self.ok(self.client.get("/api/teacher/questions"))
        self.assertEqual((again["result"]["created_at"], again["stale"]), (result["created_at"], False))

    def test_rule_fallback_and_stale(self) -> None:
        with mock.patch.object(group.llm, "enabled", return_value=True), \
                mock.patch.object(group.llm, "chat", return_value="抱歉，我做不到。") as chat:
            result = self.ok(self.client.post("/api/teacher/questions", json={"course": "数据库系统概论"}))["result"]
        self.chat_calls = chat.call_count
        self.assertEqual(self.chat_calls, 2)   # 不是 JSON 时再要一次
        self.assertEqual((result["source"], result["model"]), ("rule", None))
        self.assertTrue(result["error"].startswith("JSONDecodeError"), result["error"])
        self.assertEqual([(g["title"], g["students"], g["questions"]) for g in result["groups"]],
                         [("事务与并发", 2, 2), ("索引与查询优化", 1, 1)])
        got = self.ok(self.client.get("/api/teacher/questions", params={"course": "数据库系统概论"}))
        self.assertEqual((got["result"]["created_at"], got["stale"]), (result["created_at"], False))
        self.assertIsNone(self.ok(self.client.get("/api/teacher/questions"))["result"])   # 别的课程范围另算
        md = self.client.get("/api/teacher/export.md", params={"course": "数据库系统概论"}).text
        self.assertIn("| 事务与并发 | 事务与并发 | 2 | 2 | 1 | 1 |  |", md)
        self.ok(self.as_("wang").post("/api/group/upload/withdraw", json={"card_ids": [self.wang_card]}))
        self.assertTrue(self.ok(self.as_("ta").get("/api/teacher/questions", params={"course": "数据库系统概论"}))["stale"])

    def test_retry_after_bad_json(self) -> None:
        good = json.dumps({"groups": [{"title": "B+ 树", "stuck": "", "ids": [1, 2, 3]}]}, ensure_ascii=False)
        with mock.patch.object(group.llm, "enabled", return_value=True), \
                mock.patch.object(group.llm, "chat", side_effect=['{"groups": [{"title": "说"不怕"", "ids": [1]}]}', good]):
            result = self.ok(self.client.post("/api/teacher/questions", json={}))["result"]
        self.assertEqual((result["source"], result["error"], len(result["groups"])), ("llm", None, 1))

    def test_students_cannot_group(self) -> None:
        self.assertEqual(self.as_("hu").post("/api/teacher/questions", json={}).status_code, 403)


class MatchTest(unittest.TestCase):
    def test_best_sentence(self) -> None:
        claim = "可重复读隔离级别可以防止幻读"
        score, sentence = group.best_sentence(ANSWER, claim)
        self.assertGreater(score, 0.9)   # 括号里的英文名拆开了“读隔”一个二元组
        self.assertTrue(sentence.startswith("可重复读（REPEATABLE READ）"))
        # 否定词个数不同：说的是反话
        self.assertIsNone(group.best_sentence("可重复读隔离级别不能防止幻读，要用可串行化。", claim))
        # 在讨论这个说法是错的
        self.assertIsNone(group.best_sentence("“可重复读可以防止幻读”这个说法是错的。", claim))
        # 反义词
        self.assertIsNone(group.best_sentence("索引会降低查询速度。", "索引会提高查询速度"))
        # 代码块里的不算
        self.assertIsNone(group.best_sentence("```\n-- 可重复读隔离级别可以防止幻读\n```", claim))
        self.assertIsNone(group.best_sentence(ANSWER, "幻读"))

    def test_rule_wrong_claim(self) -> None:
        self.assertEqual(group.rule_wrong_claim("**是的。** 2PL 可以避免死锁。"), "2PL 可以避免死锁")
        self.assertEqual(group.rule_wrong_claim(""), "")

    def test_correction_note(self) -> None:
        n = {"wrong_claim": "2PL 可以避免死锁", "body": "两阶段锁不能避免死锁", "basis": "教材 11.5 节"}
        self.assertEqual(group.correction_note(n), "AI 说「2PL 可以避免死锁」不对。正确：两阶段锁不能避免死锁。依据：教材 11.5 节")
        self.assertEqual(group.correction_note({**n, "basis": None}), "AI 说「2PL 可以避免死锁」不对。正确：两阶段锁不能避免死锁")


if __name__ == "__main__":
    unittest.main()
