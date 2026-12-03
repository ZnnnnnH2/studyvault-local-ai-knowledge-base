"""Private learning records require both the record owner and the conversation owner to match."""
from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class PersonalOwnershipTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','同学乙')")
            left, right = db.execute("SELECT conversation_id,course_id FROM conversation ORDER BY conversation_id").fetchall()
            self.cid, self.course = left
            db.execute("UPDATE conversation SET owner_id=2,title='乙的私人会话' WHERE conversation_id=?", (right[0],))
            first, second = [r[0] for r in db.execute("SELECT MIN(message_id) FROM message GROUP BY conversation_id ORDER BY conversation_id")]
            self.other_notes, self.other_cards = [], []
            for mid, user in ((first, 2), (second, 1)):
                note = db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,?,'QUESTION','非当前个人批注')",
                                  (mid, user)).lastrowid
                self.other_notes.append(note)
                rid = db.execute("""INSERT INTO review_card(message_id,owner_id,question,answer,due_at,lapse_count)
                                    VALUES(?,?,'非当前个人卡片','参考答案','2000-01-01',1)""", (mid, user)).lastrowid
                self.other_cards.append(rid)
                db.execute("""INSERT INTO review_log(review_card_id,grade,interval_before,interval_after,streak_before,streak_after,due_before,due_after)
                              VALUES(?,'wrong',1,1,0,0,'2000-01-01','2000-01-02')""", (rid,))
            self.mid = first
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_reads_filters_and_mutations_require_both_matching_owners(self):
        client = self.client
        self.assertEqual(client.get("/api/annotations").json(), [])
        self.assertEqual(client.get("/api/todos").json()["total"], 0)
        detail = client.get(f"/api/conversations/{self.cid}").json()
        self.assertTrue(all(not m["annotations"] and not m["review_card"] for m in detail["messages"]))
        for base in ("/api/search", "/api/conversations"):
            self.assertEqual(client.get(base + "?annotation_status=open").json()["total"], 0)
            self.assertEqual(client.get(base).json()["items"][0]["unresolved_count"], 0)
        for aid in self.other_notes:
            self.assertEqual(client.patch(f"/api/annotations/{aid}", json={"content":"测试修改"}).status_code, 404)
            self.assertEqual(client.post(f"/api/annotations/{aid}/resolve").status_code, 404)
            self.assertEqual(client.delete(f"/api/annotations/{aid}").status_code, 404)
            self.assertEqual(client.post(f"/api/mistakes/{aid}/card",json={}).status_code, 404)
        self.assertEqual(client.get("/api/reviews/cards").json()["total"], 0)
        self.assertEqual(client.get("/api/reviews/history").json()["total"], 0)
        self.assertEqual(client.get("/api/reviews/due").json(), [])
        for rid in self.other_cards:
            self.assertEqual(client.get(f"/api/reviews/history?review_card_id={rid}").status_code, 404)
            self.assertEqual(client.post(f"/api/reviews/{rid}/complete?grade=correct").status_code, 404)
            self.assertEqual(client.patch(f"/api/reviews/cards/{rid}",json={"question":"测试修改"}).status_code, 404)
        note = client.post("/api/annotations", json={"message_id":self.mid,"annotation_type":"QUESTION","content":"我的疑问"}).json()
        self.assertEqual(client.patch(f"/api/annotations/{note['annotation_id']}", json={"content":"我的更新"}).status_code, 200)
        self.assertEqual(client.get("/api/annotations").json()[0]["content"], "我的更新")
        self.assertEqual(client.delete(f"/api/annotations/{note['annotation_id']}").status_code, 200)

    def test_personal_report_and_export_use_same_scope_as_library(self):
        client = self.client
        summary = client.get("/api/summary").json()["counts"]
        self.assertEqual((summary["annotations"], summary["due"]), (0,0))
        self.assertEqual(client.get("/api/stats").json()["reviews"]["total"], 0)
        week = client.get("/api/learning/analytics").json()["week"]
        self.assertEqual((week["notes"],week["reviews"],week["correct"]), (0,0,0))
        self.assertEqual(client.get("/api/learning/analytics?week=9999-12-31").json()["week"]["end"], "9999-12-31")
        errors = client.get("/api/mistakes").json()["summary"]
        self.assertEqual((errors["week"]["new"], errors["question"], errors["card"]), (0,0,0))
        for row in client.get("/api/mistakes/weekly").json():
            self.assertEqual((row["noted"],row["reviews"]), (0,0))
        recommendations = client.get(f"/api/learning/practice?course_id={self.course}").json()
        self.assertTrue(all(r["doubts"] == 0 and r["unstable"] == 0 for r in recommendations))
        for url in ("/api/export/conversations.json",f"/api/export/course/{self.course}.md"):
            r = client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("乙的私人会话", r.text)
        client.post("/api/annotations",json={"message_id":self.mid,"annotation_type":"QUESTION","content":"自己的"})
        self.assertEqual(client.get("/api/learning/analytics").json()["week"]["notes"],1)
