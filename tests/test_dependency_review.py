"""Check live vocabulary revisions, bounded witnesses and full-backup behavior."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import dependency_review
from test_workflows import DatabaseTest


class DependencyReviewTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app.app))
        self.root = "/api/knowledge/dependencies"
        with app.connect() as db:
            self.courses = [r[0] for r in db.execute("SELECT course_id FROM course ORDER BY course_id LIMIT 3")]

    def report(self, **params):
        response = self.client.get(self.root, params=params)
        response.raise_for_status()
        return response.json()

    def rev(self):
        return self.client.get(self.root + "/revision").json()

    def point(self, course, name):
        response = self.client.post("/api/knowledge-points", json={"course_id": course, "point_name": name, "allow_similar": True})
        response.raise_for_status()
        return response.json()["point_id"]

    def restore(self, blob):
        preview = self.client.post("/api/backup/preview", files={"file": ("vocab.sqlite3", blob)})
        preview.raise_for_status()
        self.client.post("/api/backup/restore", json={"token": preview.json()["token"], "confirm": True}).raise_for_status()

    def test_bounded_stable_groups_mark_independent_of_offset_and_anchor_clamps(self):
        with app.connect() as db:
            db.execute("DELETE FROM knowledge_point")
            db.executemany("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)",
                           ((course, f"习题{i:02d}") for i in range(21) for course in self.courses[:2]))
            extra = db.execute("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)",
                               (self.courses[2], "习题２０")).lastrowid
            db.execute("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)", (self.courses[0], "无冲突"))
        all_groups = self.report()
        self.assertEqual((all_groups["sample_count"], all_groups["distinct_names"], all_groups["conflict_count"]), (44, 22, 21))
        self.assertEqual(all_groups["examples"][0]["point_name"], "无冲突")
        one = self.report(limit=8, mark=extra)
        two, three = self.report(limit=8, offset=8), self.report(limit=8, offset=9999)
        self.assertEqual((one["offset"], two["offset"], three["offset"]), (0, 8, 16))
        self.assertEqual(one["conflicts"] + two["conflicts"] + three["conflicts"], all_groups["conflicts"])
        self.assertEqual(len(one["recent_conflict"]), 3)
        self.assertEqual({r["comparison_name"] for r in one["recent_conflict"]}, {"习题20"})
        self.assertIn(extra, [r["point_id"] for r in one["recent_conflict"]])
        anchored = self.report(limit=8, anchor=extra, mark=extra)
        self.assertEqual(anchored["offset"], 16)
        self.assertIn(anchored["recent_conflict"], anchored["conflicts"])
        self.assertEqual(anchored["revision"], self.rev()["revision"])
        with app.connect() as db:
            db.execute("DELETE FROM knowledge_point WHERE course_id!=?", (self.courses[0],))
        empty = self.report(limit=8, offset=16, mark=extra)
        self.assertEqual((empty["offset"], empty["conflicts"], empty["recent_conflict"], empty["holds_in_sample"]), (0, [], None, True))
        with app.connect() as db:
            db.execute("DELETE FROM knowledge_point")
        self.assertIsNone(self.report()["holds_in_sample"])

    def test_revisions_follow_membership_changes_and_ignore_unrelated_writes(self):
        first = self.point(self.courses[0], "蓝桦")
        start = self.rev()
        self.assertEqual(start["last_point_id"], first)
        self.assertEqual(self.point(self.courses[0], "蓝桦"), first)
        self.assertEqual(start, self.rev())
        self.client.post(f"/api/knowledge-points/{first}/notes", json={"content": "课堂观察"}).raise_for_status()
        self.assertEqual(start, self.rev())
        second = self.point(self.courses[1], "蓝 桦")
        added = self.rev()
        self.assertNotEqual(added["revision"], start["revision"])
        self.assertEqual(added["last_point_id"], second)
        self.assertEqual({r["point_id"] for r in self.report(mark=second)["recent_conflict"]}, {first, second})
        self.client.patch(f"/api/knowledge-points/{second}", json={"point_name": "另一术语", "allow_similar": True}).raise_for_status()
        self.assertNotEqual(self.rev()["revision"], added["revision"])
        self.assertIsNone(self.report(mark=second)["recent_conflict"])
        with app.connect() as db:
            db.execute("DELETE FROM knowledge_point WHERE point_id=?", (second,))
        self.assertIsNone(self.rev()["last_point_id"])

    def test_present_and_legacy_backups_rebuild_revision_and_witnesses(self):
        one = self.point(self.courses[0], "B＋ 树")
        two = self.point(self.courses[1], "B+树")
        blob = self.client.get("/api/backup").content
        self.client.patch(f"/api/knowledge-points/{two}", json={"point_name":"其他算法", "allow_similar": True}).raise_for_status()
        changed_version = self.rev()["revision"]
        self.restore(blob)
        self.assertNotEqual(self.rev()["revision"], changed_version)
        self.assertEqual({r["point_id"] for r in self.report(mark=two)["recent_conflict"]}, {one, two})
        legacy = self.directory / "before-revision.sqlite3"
        legacy.write_bytes(blob)
        with closing(sqlite3.connect(legacy)) as db:
            for name in ("dependency_point_added", "dependency_point_changed", "dependency_point_removed", "dependency_course_renamed"):
                db.execute("DROP TRIGGER " + name)
            db.execute("DROP TABLE dependency_revision")
            db.commit()
        self.restore(legacy.read_bytes())
        self.assertEqual(len(self.rev()["revision"]), 32)
        self.assertEqual({r["point_id"] for r in self.report(mark=two)["recent_conflict"]}, {one, two})
        self.point(self.courses[2], "B+ 树")
        self.assertEqual(len(self.report(mark=two)["recent_conflict"]), 3)

    def test_long_read_rechecks_a_committed_counterexample(self):
        self.point(self.courses[0], "同一词")
        entered, release = Event(), Event()
        original = dependency_review.report
        def delayed(*args):
            if not entered.is_set():
                entered.set()
                if not release.wait(4):
                    raise TimeoutError("依赖报告未释放")
            return original(*args)
        with patch.object(dependency_review, "report", side_effect=delayed), ThreadPoolExecutor(max_workers=2) as pool:
            read = pool.submit(self.report, limit=8)
            try:
                self.assertTrue(entered.wait(3))
                pool.submit(self.point, self.courses[1], "同一词").result(timeout=2)
            finally:
                release.set()
            self.assertFalse(read.result(timeout=5)["holds_in_sample"])
