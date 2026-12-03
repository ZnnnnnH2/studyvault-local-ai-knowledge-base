"""Audit chapter coverage, manual relationships, scope and restoration."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import knowledge
from chapter_review_fixture import CHAPTERS, SOURCE, seed
from test_workflows import DatabaseTest


class ChapterReviewTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.course = seed(self.directory)
        self.root = f"/api/knowledge/outline/{self.course}"
        self.client = self.enterContext(TestClient(app.app))

    def outline(self):
        return self.client.get("/api/knowledge/outline", params={"course_id": self.course}).json()

    def import_chapters(self, chapters=CHAPTERS):
        return self.client.post("/api/knowledge/outline", json={"course_id": self.course, "chapters": chapters, "source": SOURCE})

    def assign(self, cid, no=31, title="习题课"):
        return self.client.put(f"{self.root}/{no}/assignments/{cid}", json={"expected_title": title})

    def test_coverage_deduplicates_homonyms_and_records_only_actual_field_hits(self):
        self.assertEqual(self.outline()["coverage"], {"total": 36, "assigned": 0, "pending": 36})
        self.import_chapters().raise_for_status()
        data = self.outline()
        self.assertEqual(data["coverage"], {"total": 36, "assigned": 19, "pending": 17})
        self.assertEqual([c["source"] for c in data["chapters"]], [SOURCE, SOURCE])
        one = self.client.get(self.root + "/31/conversations", params={"limit": 50}).json()["items"]
        two = self.client.get(self.root + "/32/conversations", params={"limit": 50}).json()["items"]
        by_id = {r["conversation_id"]: r for r in one + two}
        self.assertEqual([by_id[i]["match_sources"][0]["type"] for i in (1, 2, 3, 4, 5)],
                         ["title", "summary", "point", "point_alias", "message"])
        self.assertEqual(by_id[4]["match_sources"][0], {"type": "point_alias", "spelling": "桦林备忘",
                         "canonical": "寒树", "status": "PROPOSED", "terms": ["桦林"]})
        self.assertIsNone(by_id[2]["matched_message_id"])
        self.assertEqual(by_id[5]["match_seq_no"], 2)
        self.assertIn(6, {r["conversation_id"] for r in one} & {r["conversation_id"] for r in two})
        pending = self.client.get(self.root + "/unassigned", params={"limit": 50}).json()
        self.assertEqual(pending["total"], 17)
        self.assertIn(7, {r["conversation_id"] for r in pending["items"]})
        self.assertNotIn(7, by_id)  # Half a multiword keyword in two different fields is not an exact match.

    def test_manual_placement_is_idempotent_page_anchored_and_preserved_across_revisions(self):
        self.import_chapters().raise_for_status()
        self.assertTrue(self.assign(35).json()["created"])
        self.assertFalse(self.assign(35).json()["created"])
        self.assertEqual(self.outline()["coverage"]["pending"], 16)
        result = self.client.get(self.root + "/31/conversations", params={"limit": 8, "anchor": 35}).json()
        row = next(r for r in result["items"] if r["conversation_id"] == 35)
        self.assertEqual(result["offset"], 16)
        self.assertTrue(row["manual"])
        self.assertIsNone(row["matched_message_id"])
        self.assertEqual(row["match_sources"], [])
        renamed = dict(CHAPTERS[0], title="课堂订正版")
        self.import_chapters([renamed]).raise_for_status()
        self.assertEqual(self.assign(36).status_code, 409)
        self.assertTrue(self.assign(36, title="课堂订正版").json()["created"])
        # Renaming chapter 31 removes its title-only match on shared conversation 6.
        self.assertEqual(self.client.get(self.root + "/31/conversations", params={"anchor": 35}).json()["total"], 17)
        self.assertTrue(self.client.delete(self.root + "/31/assignments/35").json()["removed"])
        self.assertFalse(self.client.delete(self.root + "/31/assignments/35").json()["removed"])
        self.assign(1, title="课堂订正版").raise_for_status()
        self.client.delete(self.root + "/31/assignments/1").raise_for_status()
        self.assertEqual(self.outline()["coverage"]["pending"], 16)

    def test_manual_placements_follow_visibility_and_do_not_cross_course_or_owner(self):
        self.import_chapters().raise_for_status()
        self.assign(35).raise_for_status()
        with app.connect() as db:
            other = db.execute("SELECT course_id FROM course WHERE course_id!=? LIMIT 1", (self.course,)).fetchone()[0]
            db.execute("UPDATE conversation SET course_id=? WHERE conversation_id=35", (other,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM syllabus_conversation").fetchone()[0], 0)
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(5,1,'reader5','同学')")
            db.execute("UPDATE conversation SET owner_id=5 WHERE conversation_id=34")
        self.assertEqual(self.assign(35).status_code, 404)
        self.assertEqual(self.assign(34).status_code, 404)
        self.assign(33).raise_for_status()
        with app.connect() as db:
            db.execute("UPDATE import_batch SET archived=1")
        self.assertEqual(self.outline()["coverage"], {"total": 0, "assigned": 0, "pending": 0})
        self.assertEqual(self.assign(31).status_code, 404)
        with app.connect() as db:
            db.execute("UPDATE import_batch SET archived=0")
        self.assertEqual(self.outline()["coverage"]["assigned"], 20)

    def test_old_and_new_backups_preserve_every_original_message(self):
        self.import_chapters().raise_for_status()
        self.assign(35).raise_for_status()
        snapshot = self.client.get("/api/backup").content
        def restore(data):
            preview = self.client.post("/api/backup/preview", files={"file": ("课程.sqlite3", data)})
            preview.raise_for_status()
            self.client.post("/api/backup/restore", json={"token": preview.json()["token"], "confirm": True}).raise_for_status()
        self.client.delete(self.root + "/31/assignments/35").raise_for_status()
        restore(snapshot)
        self.assertEqual(self.outline()["coverage"]["assigned"], 20)
        legacy = self.directory / "before-manual-placement.sqlite3"
        legacy.write_bytes(snapshot)
        with closing(sqlite3.connect(legacy)) as db:
            db.execute("DROP TRIGGER syllabus_conversation_moved")
            db.execute("DROP TABLE syllabus_conversation")
            db.commit()
        restore(legacy.read_bytes())
        self.assertEqual(self.outline()["coverage"], {"total": 36, "assigned": 19, "pending": 17})
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message").fetchone()[0], 72)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_read_rechecks_after_concurrent_assignment_or_backup_restoration(self):
        self.import_chapters().raise_for_status()
        backup = self.client.get("/api/backup").content
        original = knowledge.chapter_matches
        def check(write, expected):
            with self.subTest(expected=expected):
                entered, release = Event(), Event()
                def delayed(*args, **kwargs):
                    if not entered.is_set():
                        entered.set()
                        if not release.wait(10):
                            raise RuntimeError("目录读取未释放")
                    return original(*args, **kwargs)
                with patch.object(knowledge, "chapter_matches", side_effect=delayed), ThreadPoolExecutor(max_workers=2) as pool:
                    read = pool.submit(self.client.get, self.root + "/unassigned")
                    try:
                        self.assertTrue(entered.wait(3))
                        pool.submit(write).result(timeout=7).raise_for_status()
                    finally:
                        release.set()
                    response = read.result(timeout=5)
                    response.raise_for_status()
                    self.assertEqual(response.json()["total"], expected)
        check(lambda: self.assign(35), 16)
        preview = self.client.post("/api/backup/preview", files={"file": ("before.sqlite3", backup)})
        preview.raise_for_status()
        check(lambda: self.client.post("/api/backup/restore", json={"token": preview.json()["token"], "confirm": True}), 17)
