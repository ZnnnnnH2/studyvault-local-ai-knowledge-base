"""Personal vocabulary links keep metadata evidence outside the full-text ranker."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import vocabulary_associations
from support import write_bundle
from test_workflows import DatabaseTest


class AssociationTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.cids = [r[0] for r in db.execute("SELECT conversation_id FROM conversation ORDER BY conversation_id")]
            self.course = db.execute("SELECT course_id FROM conversation LIMIT 1").fetchone()[0]
            self.other = db.execute("SELECT course_id FROM course WHERE course_id!=? LIMIT 1", (self.course,)).fetchone()[0]

    def lookup(self, q, *, kind="all", limit=8, offset=0, **criteria):
        reply = self.client.post("/api/knowledge/term-associations",
                                 json={"criteria": {"q": q, **criteria}, "kind": kind, "limit": limit, "offset": offset})
        reply.raise_for_status()
        return reply.json()

    def tag(self, cid, name):
        reply = self.client.post(f"/api/conversations/{cid}/tags", json={"tag_name": name})
        reply.raise_for_status()
        return reply.json()["tag_id"]

    def test_old_spelling_and_canonical_label_resolve_without_changing_body_search(self):
        tag = self.tag(self.cids[0], "ＣＦ_复盘")
        self.client.patch(f"/api/tags/{tag}", json={"tag_name": "云岫札记"}).raise_for_status()
        for q, alias in (("cf 复盘", 1), ("云岫札记", 0)):
            result = self.lookup(q)
            self.assertEqual((result["total"], result["term_count"], result["items"][0]["conversation_id"]), (1, 1, self.cids[0]))
            match = result["items"][0]["matches"][0]
            self.assertEqual((match["kind"], match["name"], match["alias"]), ("tag", "云岫札记", alias))
            for path in ("/api/conversations", "/api/knowledge/search"):
                self.assertEqual(self.client.get(path, params={"q": q}).json()["total"], 0)
        self.assertEqual(self.lookup("云岫")["term_count"], 0)
        filtered = self.lookup("云岫札记", course_id=self.other)
        self.assertEqual((filtered["term_count"], filtered["total"]), (1, 0))
        self.assertEqual(self.lookup("云岫札记", favorites_only=True)["total"], 0)

    def test_homonyms_are_scoped_and_duplicate_sources_count_once(self):
        name = "云岫札记"
        self.tag(self.cids[0], name)
        for course in (self.course, self.other):
            created = self.client.post("/api/knowledge-points", json={"point_name": name, "course_id": course})
            created.raise_for_status()
            if course == self.course:
                pid = created.json()["point_id"]
        with app.connect() as db:
            mids = [r[0] for r in db.execute("SELECT MIN(message_id) FROM message GROUP BY conversation_id")]
        for mid in mids:
            self.client.post("/api/annotations", json={"message_id": mid, "annotation_type": "QUESTION",
                             "content": "手工归入本章", "point_ids": [pid]}).raise_for_status()
        all_links = self.lookup(name)
        self.assertEqual((all_links["term_count"], all_links["total"]), (3, 2))
        matches = {r["conversation_id"]: [t["kind"] for t in r["matches"]] for r in all_links["items"]}
        self.assertEqual(matches, {self.cids[0]: ["point", "tag"], self.cids[1]: ["point"]})
        self.assertEqual(self.lookup(name, kind="tag")["total"], 1)
        self.assertEqual(self.lookup(name, course_id=self.course)["term_count"], 2)
        other_tag = self.tag(self.cids[1], "银杉")
        intersection = self.lookup(name, tag_id=other_tag, point_id=pid, annotation_status="open")
        self.assertEqual([r["conversation_id"] for r in intersection["items"]], [self.cids[1]])

    def test_private_tag_and_foreign_owner_conversation_never_leak(self):
        tag = self.tag(self.cids[0], "云岫札记")
        self.client.post(f"/api/conversations/{self.cids[1]}/tags", json={"tag_id": tag}).raise_for_status()
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(5,1,'reader5','同学')")
            db.execute("UPDATE conversation SET owner_id=5 WHERE conversation_id=?", (self.cids[1],))
            db.execute("INSERT INTO tag(owner_id,tag_name) VALUES(5,'私人札记')")
        self.assertEqual(self.lookup("私人札记")["term_count"], 0)
        self.assertEqual([r["conversation_id"] for r in self.lookup("云岫札记")["items"]], [self.cids[0]])

    def test_live_paging_clamps_after_links_change_and_archive_removes_sources(self):
        app.restore_bundled(*write_bundle(self.directory, 20))
        tag = self.tag(self.cids[0], "云岫札记")
        with app.connect() as db:
            db.execute("INSERT OR IGNORE INTO conversation_tag SELECT conversation_id,? FROM conversation", (tag,))
        first = self.lookup("云岫札记")
        tail = self.lookup("云岫札记", offset=96)
        self.assertEqual((first["total"], len(first["items"]), tail["offset"], len(tail["items"])), (20, 8, 16, 4))
        self.assertFalse({r["conversation_id"] for r in first["items"]} & {r["conversation_id"] for r in tail["items"]})
        with app.connect() as db:
            db.execute("DELETE FROM conversation_tag WHERE tag_id=? AND conversation_id>3", (tag,))
        tail = self.lookup("云岫札记", offset=16)
        self.assertEqual((tail["offset"], tail["total"], len(tail["items"])), (0, 3, 3))
        with app.connect() as db:
            db.execute("UPDATE import_batch SET archived=1")
        self.assertEqual(self.lookup("云岫札记")["total"], 0)

    def test_long_reader_does_not_hold_writer_lock_and_rechecks_after_rename(self):
        tag = self.tag(self.cids[0], "云岫札记")
        entered, release = Event(), Event()
        original = vocabulary_associations.resolve_terms
        def delayed(*args):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("关联查询未释放")
            return original(*args)
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(vocabulary_associations, "resolve_terms", side_effect=delayed):
            read = pool.submit(self.lookup, "云岫札记")
            self.assertTrue(entered.wait(3))
            def write():
                with app.connect() as db:
                    db.execute("UPDATE tag SET tag_name='银杉' WHERE tag_id=?", (tag,))
            try:
                pool.submit(write).result(timeout=2)
            finally:
                release.set()
            self.assertEqual(read.result(timeout=5)["term_count"], 0)
