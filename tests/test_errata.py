import sqlite3
from contextlib import closing
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import errata
from test_study_share import group_service
from test_workflows import DatabaseTest

CLAIM = "外键可以引用被参照表里的任意一列，不必是主键或唯一键"
RIGHT = "外键只能引用被参照表的主键或唯一键"


class MatchTest(DatabaseTest):
    def test_statement_matches_and_refutation_does_not(self):
        wrong = errata.claim_grams(CLAIM)
        neg = errata.negations(CLAIM)
        stated = errata.best_sentence(f"简单说：{CLAIM}，因为外键本身不能自己保证唯一。", wrong, neg)
        self.assertIsNotNone(stated)
        self.assertGreaterEqual(stated[0], errata.SENTENCE_BAR)
        refuted = errata.best_sentence("外键并不是可以引用被参照表里的任意一列，不必是主键或唯一键这种说法是错的。", wrong, neg)
        self.assertTrue(refuted is None or refuted[0] < errata.SAME_TOPIC_BAR)

    def test_not_after_is_not_a_negation(self):
        self.assertEqual(errata.negations("不过有句话说得很对"), 0)
        self.assertEqual(errata.negations("缺页次数不一定不会增加"), 2)


class ErrataFlowTest(DatabaseTest):
    """Group erratum → local scan → lineage → one transaction fix → undo; the group only sees counts."""

    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))
        self.group_db = self.directory / "group.db"
        self.url = self.enterContext(group_service(self.group_db))
        with app.connect() as db:
            rows = db.execute("""SELECT m.message_id, m.conversation_id FROM message m JOIN conversation c USING(conversation_id)
                                 WHERE m.speaker='assistant' ORDER BY m.message_id""").fetchall()
            self.answer, self.other = rows[0]["message_id"], rows[1]["message_id"]
            db.execute("UPDATE message SET content=? WHERE message_id=?", (f"简单说：{CLAIM}。所以建表时随便挑一列就行。", self.answer))
            db.execute("UPDATE message SET content=? WHERE message_id=?", (f"常见误解是“{CLAIM}”，这并不对：{RIGHT}。", self.other))
            self.course, self.point = db.execute("""SELECT co.course_name, kp.point_name FROM conversation c JOIN course co USING(course_id)
                LEFT JOIN effective_conversation_point e ON e.conversation_id=c.conversation_id
                LEFT JOIN knowledge_point kp ON kp.point_id=e.point_id WHERE c.conversation_id=?""",
                                                 (rows[0]["conversation_id"],)).fetchone()

    def derive(self):
        """The student kept a note, made a card from it and answered it right twice, and filed the answer."""
        note = self.client.post("/api/annotations", json={"message_id": self.answer, "annotation_type": "IMPORTANT",
                                                          "content": "口诀：外键随便挑一列"}).json()["annotation_id"]
        card = self.client.post("/api/reviews", json={"message_id": self.answer, "question": "外键能引用哪些列？",
                                                      "answer": "任意一列", "source_annotation_id": note}).json()
        for _ in range(2):
            self.client.post(f"/api/reviews/{card['review_card_id']}/complete", params={"grade": "correct"}).raise_for_status()
        with app.connect() as db:
            folder = db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(?,?,?) RETURNING folder_id",
                                (app.DEMO_USER_ID, "考前必背", "考前必背")).fetchone()[0]
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)", (folder, self.answer))
        return card["review_card_id"]

    def erratum(self, mid, **extra):
        body = {"course": self.course, "point": self.point, "wrong_claim": CLAIM, "correct_claim": RIGHT, **extra}
        response = self.client.post(f"/api/study/groups/{mid}/errata", json=body)
        response.raise_for_status()
        return response.json()

    def test_member_erratum_needs_a_second_voice(self):
        a = self.client.post("/api/study/groups", json={"name": "勘误组", "alias": "助教"}).json()
        invite = self.client.get("/api/study/groups").json()["items"][0]["invite"]
        with patch.object(app, "DB_PATH", self.directory / "member-b.db"):
            app.restore_bundled(self.manifest, self.annotations)
            b = self.client.post("/api/study/groups/join", json={"invite": invite, "alias": "乙"}).json()
            item = self.erratum(b["membership_id"], basis="课本 5.2 节，学号 A2026001")
            self.assertEqual(item["status"], "pending")
            self.assertNotIn("A2026001", item["basis"])
        key = item["erratum_key"]
        vote = lambda verdict: self.client.post(f"/api/study/groups/{a['membership_id']}/errata/{key}/vote",
                                                json={"verdict": verdict}).json()["status"]
        self.assertEqual(vote("dispute"), "disputed")
        # The group's creator agreeing confirms it.
        self.assertEqual(vote("agree"), "confirmed")
        # Submitting the same claim again is a vote, not a second erratum.
        again = self.erratum(a["membership_id"], wrong_claim=" " + CLAIM + " ")
        self.assertFalse(again["created"])
        self.assertEqual(len(self.client.get(f"/api/study/groups/{a['membership_id']}/errata").json()["items"]), 1)

    def test_scan_lineage_fix_and_undo(self):
        card_id = self.derive()
        a = self.client.post("/api/study/groups", json={"name": "勘误组", "alias": "助教"}).json()
        mid = a["membership_id"]
        key = self.erratum(mid)["erratum_key"]
        scan = self.client.get(f"/api/study/groups/{mid}/errata/{key}/scan").json()
        self.assertEqual([h["message_id"] for h in scan["items"]], [self.answer])   # the refutation is not a hit
        counts = scan["items"][0]["lineage"]["counts"]
        self.assertEqual((counts["notes"], counts["cards"], counts["folders"], counts["correct_reviews"]), (1, 1, 1, 2))
        self.assertIsNotNone(scan["items"][0]["lineage"]["batch"])
        with app.connect() as db:
            before = dict(db.execute("SELECT answer, due_at, interval_days, review_count FROM review_card WHERE review_card_id=?",
                                     (card_id,)).fetchone())

        fixed = self.client.post(f"/api/study/groups/{mid}/errata/{key}/fix", json={"message_ids": [self.answer]})
        fixed.raise_for_status()
        self.assertEqual(fixed.json()["items"][0]["cards"], 1)
        with app.connect() as db:
            card = db.execute("SELECT answer, review_count, interval_days FROM review_card WHERE review_card_id=?", (card_id,)).fetchone()
            self.assertIn(RIGHT, card["answer"])
            self.assertEqual((card["review_count"], card["interval_days"]), (0, 1))
            note = db.execute("""SELECT content FROM annotation WHERE message_id=? AND annotation_type='CORRECTION'""", (self.answer,)).fetchone()
            self.assertTrue(note["content"].startswith(errata.FIX_PREFIX))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM erratum_fix_change").fetchone()[0], 4)  # added note, card, flagged note, folder
        # The same answer cannot be fixed twice for one erratum.
        self.assertEqual(self.client.post(f"/api/study/groups/{mid}/errata/{key}/fix", json={"message_ids": [self.answer]}).status_code, 409)
        # The group learns counts only.
        with closing(sqlite3.connect(self.group_db)) as gdb:
            self.assertEqual(gdb.execute("SELECT answers, cards, fixed FROM erratum_report").fetchone(), (1, 1, 1))
            columns = {r[1] for r in gdb.execute("PRAGMA table_info(erratum_report)")}
            self.assertFalse(columns & {"message_id", "conversation_id", "content", "title"})
        listed = self.client.get(f"/api/study/groups/{mid}/errata").json()["items"][0]
        self.assertEqual((listed["hit_members"], listed["fixed_members"], listed["fixed_here"]), (1, 1, 1))

        fix_id = fixed.json()["items"][0]["fix_id"]
        self.client.post(f"/api/study/groups/{mid}/errata/fixes/{fix_id}/undo").raise_for_status()
        with app.connect() as db:
            after = dict(db.execute("SELECT answer, due_at, interval_days, review_count FROM review_card WHERE review_card_id=?",
                                    (card_id,)).fetchone())
            self.assertEqual(after, before)
            self.assertIsNone(db.execute("SELECT 1 FROM annotation WHERE message_id=? AND annotation_type='CORRECTION'", (self.answer,)).fetchone())
        self.assertEqual(self.client.post(f"/api/study/groups/{mid}/errata/fixes/{fix_id}/undo").status_code, 409)

    def test_failed_fix_leaves_nothing_behind(self):
        self.derive()
        a = self.client.post("/api/study/groups", json={"name": "勘误组", "alias": "助教"}).json()
        key = self.erratum(a["membership_id"])["erratum_key"]
        real, calls = errata.lineage, []

        def flaky(*args):
            # The fix has written its note and card changes before the final read fails.
            calls.append(args)
            if len(calls) > 1:
                raise RuntimeError("boom")
            return real(*args)
        with patch.object(errata, "lineage", flaky), self.assertRaises(RuntimeError):
            self.client.post(f"/api/study/groups/{a['membership_id']}/errata/{key}/fix", json={"message_ids": [self.answer]})
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM erratum_fix").fetchone()[0], 0)
            self.assertIsNone(db.execute("SELECT 1 FROM annotation WHERE annotation_type='CORRECTION'").fetchone())

    def test_brief_lists_confirmed_errata_and_stuck_points(self):
        a = self.client.post("/api/study/groups", json={"name": "勘误组", "alias": "助教"}).json()
        mid = a["membership_id"]
        self.client.post("/api/annotations", json={"message_id": self.answer, "annotation_type": "QUESTION",
                                                    "content": "外键到底能引用哪些列"}).raise_for_status()
        preview = self.client.get(f"/api/study/groups/{mid}/issues/preview").json()
        self.client.post(f"/api/study/groups/{mid}/issues/sync", json={"mode": "text", "receipt": preview["receipt"]}).raise_for_status()
        key = self.erratum(mid)["erratum_key"]
        self.client.get(f"/api/study/groups/{mid}/errata/{key}/scan").raise_for_status()
        brief = self.client.get(f"/api/study/groups/{mid}/errata/brief").json()
        self.assertEqual(brief["role"], "owner")
        self.assertEqual(brief["top_errata"][0]["wrong_claim"], CLAIM)
        self.assertEqual(brief["top_errata"][0]["hit_members"], 1)
        self.assertEqual(brief["top_stuck"][0]["stuck"], 1)
        report = self.client.get(f"/api/study/groups/{mid}/errata/brief/report")
        self.assertIn("AI 最常说错的地方", report.text)
        self.assertIn(RIGHT, report.text)


class LegacyGroupTest(DatabaseTest):
    def test_old_group_database_gains_roles(self):
        import group_server
        path = self.directory / "old-group.db"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""CREATE TABLE study_group (group_id INTEGER PRIMARY KEY, name TEXT NOT NULL, invite_hash TEXT NOT NULL UNIQUE);
                                CREATE TABLE group_member (member_id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL, alias TEXT NOT NULL,
                                                           token_hash TEXT NOT NULL UNIQUE);
                                INSERT INTO study_group VALUES(1,'旧组','h');
                                INSERT INTO group_member VALUES(1,1,'组长','t1'),(2,1,'成员','t2');""")
            db.commit()
        with group_service(path):
            pass
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT role FROM group_member ORDER BY member_id").fetchall(), [("owner",), ("member",)])
        self.assertTrue(group_server.app)
