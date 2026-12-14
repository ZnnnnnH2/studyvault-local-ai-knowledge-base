import unittest

from helpers import DB_QA, STUCK_QA, WRONG_QA, DBTestCase, conversation

import library
from fastapi import HTTPException


class StoreTest(DBTestCase):
    def test_new_then_append_then_skip(self):
        first = self.store(conversation("a", DB_QA[:2]), conversation("b", WRONG_QA))
        self.assertEqual((first["added"], first["updated"], first["skipped"]), (2, 0, 0))
        again = self.store(conversation("a", DB_QA), conversation("b", WRONG_QA))
        self.assertEqual((again["added"], again["updated"], again["skipped"]), (0, 1, 1))
        self.assertEqual(again["conversation_ids"], [first["conversation_ids"][0]])
        seqs = [r[0] for r in self.conn.execute("SELECT seq_no FROM message WHERE conversation_id=? ORDER BY seq_no",
                                               (first["conversation_ids"][0],))]
        self.assertEqual(seqs, [1, 2, 3, 4])
        batches = {r[0] for r in self.conn.execute("SELECT DISTINCT batch_id FROM message WHERE conversation_id=?",
                                                  (first["conversation_ids"][0],))}
        self.assertEqual(batches, {first["batch_id"], again["batch_id"]})

    def test_diverged_history_is_skipped_and_no_batch_left(self):
        self.store(conversation("a", DB_QA))
        changed = [("user", "改过的提问")] + DB_QA[1:] + [("user", "多一条")]
        out = self.store(conversation("a", changed))
        self.assertEqual((out["batch_id"], out["skipped"]), (None, 1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM import_batch").fetchone()[0], 1)

    def test_times_normalized(self):
        self.store(conversation("a", DB_QA, started_at="2026-12-01T08:00:00.123+08:00"))
        self.assertEqual(self.conn.execute("SELECT started_at FROM conversation").fetchone()[0], "2026-12-01 00:00:00")

    def test_delete_batch_removes_appended_messages(self):
        first = self.store(conversation("a", DB_QA[:2]))
        second = self.store(conversation("a", DB_QA))
        self.assertEqual(library.delete_batch(self.conn, second["batch_id"]), {"conversations": 0, "messages": 2})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM message").fetchone()[0], 2)
        self.assertEqual(library.delete_batch(self.conn, first["batch_id"]), {"conversations": 1, "messages": 2})
        with self.assertRaises(HTTPException):
            library.delete_batch(self.conn, first["batch_id"])

    def test_list_batches(self):
        self.store(conversation("a", DB_QA))
        page = library.list_batches(self.conn)
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["messages"], 4)
        self.assertEqual(page["items"][0]["conversations"], 1)


class SearchTest(DBTestCase):
    def setUp(self):
        super().setUp()
        self.store(conversation("a", DB_QA, "幻读", started_at="2026-12-02T00:00:00Z"),
                   conversation("b", WRONG_QA, "范式", started_at="2026-12-03T00:00:00Z"),
                   conversation("c", STUCK_QA, "TLB", platform="Codex", started_at="2026-12-01T00:00:00Z"))

    def test_order_and_shape(self):
        page = library.list_conversations(self.conn)
        self.assertEqual([i["title"] for i in page["items"]], ["范式", "幻读", "TLB"])
        item = page["items"][0]
        for key in ("conversation_id", "title", "platform", "started_at", "course_id", "course_name", "point_id",
                    "point_name", "tags", "messages", "cards", "analyzed_at", "snippet"):
            self.assertIn(key, item)
        self.assertIsNone(item["snippet"])

    def test_fts_and_like(self):
        long = library.list_conversations(self.conn, q="间隙锁")
        self.assertEqual([i["title"] for i in long["items"]], ["幻读"])
        self.assertIn("间隙锁", long["items"][0]["snippet"])
        short = library.list_conversations(self.conn, q="页表")
        self.assertEqual([i["title"] for i in short["items"]], ["TLB"])
        self.assertIn("页表", short["items"][0]["snippet"])
        self.assertEqual(library.list_conversations(self.conn, q="100%")["total"], 0)

    def test_filters_and_paging(self):
        self.assertEqual(library.list_conversations(self.conn, platform="Codex")["total"], 1)
        self.assertEqual(library.list_conversations(self.conn, analyzed=0)["total"], 3)
        page = library.list_conversations(self.conn, page=2, size=2)
        self.assertEqual((page["total"], len(page["items"]), page["page"], page["size"]), (3, 1, 2, 2))

    def test_tags(self):
        tag = library.add_tag(self.conn, 1, " 隔离级别 ")
        self.assertEqual(tag["tag_name"], "隔离级别")
        self.assertEqual(library.add_tag(self.conn, 2, "隔离级别")["tag_id"], tag["tag_id"])
        self.assertEqual(library.list_conversations(self.conn, tag_id=tag["tag_id"])["total"], 2)
        self.assertEqual(library.list_tags(self.conn)[0]["conversations"], 2)
        library.remove_tag(self.conn, 1, tag["tag_id"])
        library.remove_tag(self.conn, 2, tag["tag_id"])
        self.assertEqual(library.list_tags(self.conn), [])

    def test_update_course_point(self):
        courses = {c["course_name"]: c for c in library.list_courses(self.conn)}
        db_course = courses["数据库系统概论"]
        point = db_course["points"][0]["point_id"]
        conv = library.update_conversation(self.conn, 1, {"point_id": point})
        self.assertEqual((conv["course_id"], conv["point_id"]), (db_course["course_id"], point))
        conv = library.update_conversation(self.conn, 1, {"course_id": courses["操作系统"]["course_id"]})
        self.assertIsNone(conv["point_id"])
        with self.assertRaises(HTTPException) as ctx:
            library.update_conversation(self.conn, 1, {"course_id": courses["操作系统"]["course_id"], "point_id": point})
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(library.update_conversation(self.conn, 1, {"title": "  新标题 "})["title"], "新标题")

    def test_detail_and_annotations(self):
        mid = self.conn.execute("SELECT message_id FROM message WHERE conversation_id=1 AND seq_no=2").fetchone()[0]
        aid = library.add_annotation(self.conn, mid, "question", "间隙锁锁的是什么？")
        library.update_annotation(self.conn, aid, kind="note")
        detail = library.get_conversation(self.conn, 1)
        notes = detail["messages"][1]["annotations"]
        self.assertEqual((notes[0]["kind"], notes[0]["author"]), ("note", "me"))
        self.assertEqual(detail["cards"], [])
        library.delete_annotation(self.conn, aid)
        with self.assertRaises(HTTPException):
            library.add_annotation(self.conn, mid, "bad", "x")
        with self.assertRaises(HTTPException):
            library.get_conversation(self.conn, 999)


class CourseTest(DBTestCase):
    def test_seed_and_add(self):
        names = [c["course_name"] for c in library.list_courses(self.conn)]
        self.assertEqual(names, library.COURSES)
        self.assertNotIn("通用学习", names)
        course = library.add_course(self.conn, "编译原理")
        point = library.add_point(self.conn, course["course_id"], "语法分析")
        self.assertEqual(point["point_name"], "语法分析")
        with self.assertRaises(HTTPException) as ctx:
            library.add_course(self.conn, "编译原理")
        self.assertEqual(ctx.exception.status_code, 409)
        library.seed(self.conn)   # 再跑一次不重复
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM course").fetchone()[0], 5)

    def test_sources(self):
        rows = library.list_sources(self.conn)
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(r["conversations"] == 0 for r in rows))


if __name__ == "__main__":
    unittest.main()
