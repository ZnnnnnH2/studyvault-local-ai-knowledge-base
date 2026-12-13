from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class SelfCheckTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))

    def point(self):
        items = self.client.get("/api/selfcheck/points").json()["items"]
        self.assertEqual(len(items), 1)
        return items[0]

    def attempt(self, point_id, outcome, graded_at=None):
        prompt = self.client.get(f"/api/selfcheck/points/{point_id}/prompt").json()
        made = self.client.post("/api/selfcheck/attempts", json={"point_id": point_id, "prompt_message_id": prompt["message_id"],
                                                                  "answer": "外键引用父表的主键或唯一键"}).json()
        self.assertTrue(made["reference"], "the AI answer is shown only after answering")
        graded = self.client.post(f"/api/selfcheck/attempts/{made['attempt_id']}/grade", json={"outcome": outcome}).json()
        if graded_at:
            with app.connect() as db:
                db.execute("UPDATE closed_book_attempt SET graded_at=? WHERE attempt_id=?", (graded_at, made["attempt_id"]))
        return made

    def test_signals_and_states(self):
        with app.connect() as db:
            # Two conversations on the point, three days apart; the second opens with a pasted assignment.
            ids = [r[0] for r in db.execute("SELECT conversation_id FROM conversation ORDER BY conversation_id")]
            db.execute("UPDATE conversation SET started_at='2026-11-01T10:00:00Z' WHERE conversation_id=?", (ids[0],))
            db.execute("UPDATE conversation SET started_at='2026-11-04T10:00:00Z' WHERE conversation_id=?", (ids[1],))
            db.execute("""UPDATE message SET content='这道题帮我做一下：外键是什么？' WHERE conversation_id=? AND speaker='user'""", (ids[1],))
        p = self.point()
        self.assertEqual((p["conversations"], p["ai_days"], p["returns"], p["outsourced"], p["state"]), (2, 2, 1, 1, "owed"))

        self.attempt(p["point_id"], "fail")
        self.assertEqual(self.point()["state"], "checking")
        self.attempt(p["point_id"], "pass", "2026-11-05 09:00:00")
        self.assertEqual(self.point()["state"], "checking")
        self.attempt(p["point_id"], "pass", "2026-11-07 09:00:00")
        self.assertEqual(self.point()["state"], "cleared")

        # Asking AI about it again after passing reopens the point.
        with app.connect() as db:
            db.execute("UPDATE conversation SET started_at='2026-11-09T10:00:00Z' WHERE conversation_id=?", (ids[0],))
        self.assertEqual(self.point()["state"], "relapsed")

    def test_grading_twice_is_rejected_and_reference_carries_corrections(self):
        p = self.point()
        prompt = self.client.get(f"/api/selfcheck/points/{p['point_id']}/prompt").json()
        with app.connect() as db:
            answer = db.execute("""SELECT q.message_id FROM message_question q WHERE q.question_id=?""", (prompt["message_id"],)).fetchone()[0]
        self.client.post("/api/annotations", json={"message_id": answer, "annotation_type": "CORRECTION",
                                                    "content": "小组勘误：AI 说错了"}).raise_for_status()
        made = self.client.post("/api/selfcheck/attempts", json={"point_id": p["point_id"], "prompt_message_id": prompt["message_id"],
                                                                  "answer": "不知道"}).json()
        self.assertEqual(made["reference"][0]["corrections"], ["小组勘误：AI 说错了"])
        self.client.post(f"/api/selfcheck/attempts/{made['attempt_id']}/grade", json={"outcome": "fail"}).raise_for_status()
        self.assertEqual(self.client.post(f"/api/selfcheck/attempts/{made['attempt_id']}/grade", json={"outcome": "pass"}).status_code, 409)

    def test_prompt_must_belong_to_point(self):
        p = self.point()
        with app.connect() as db:
            assistant = db.execute("SELECT message_id FROM message WHERE speaker='assistant' LIMIT 1").fetchone()[0]
        bad = self.client.post("/api/selfcheck/attempts", json={"point_id": p["point_id"], "prompt_message_id": assistant, "answer": "x"})
        self.assertEqual(bad.status_code, 404)
