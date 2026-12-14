import csv
import io
import unittest
from datetime import datetime, timedelta, timezone

from helpers import DB_QA, WRONG_QA, DBTestCase, conversation

import cards
import db
from fastapi import HTTPException

CARD_KEYS = {"card_id", "card_key", "conversation_id", "conversation_title", "question_message_id", "answer_message_id",
             "course_id", "course_name", "point_id", "point_name", "front", "back", "stuck", "outcome", "origin",
             "status", "due_at", "interval_days", "ease", "streak", "lapses", "uploaded_at", "created_at", "notice_key", "change"}


class ScheduleTest(unittest.TestCase):
    def test_sm2(self):
        self.assertEqual(cards.schedule_next(0, 0, 2.5, "correct"), (3, 1, 2.5))
        self.assertEqual(cards.schedule_next(3, 1, 2.5, "correct"), (8, 2, 2.5))
        self.assertEqual(cards.schedule_next(8, 2, 1.3, "correct"), (10, 3, 1.3))
        self.assertEqual(cards.schedule_next(8, 2, 2.5, "wrong"), (1, 0, 2.3))
        self.assertEqual(cards.schedule_next(8, 2, 1.4, "wrong"), (1, 0, 1.3))
        self.assertEqual(cards.schedule_next(300, 5, 2.5, "correct")[0], 365)


class CardTest(DBTestCase):
    def setUp(self):
        super().setUp()
        self.store(conversation("a", DB_QA, "幻读"), conversation("b", WRONG_QA, "范式"))
        self.msg = {(r[0], r[1]): r[2] for r in self.conn.execute("SELECT conversation_id, seq_no, message_id FROM message")}

    def test_create_and_fetch_shape(self):
        cid = cards.create(self.conn, conversation_id=1, question_message_id=self.msg[1, 1], answer_message_id=self.msg[1, 2],
                           front="Q", back="A", outcome="stuck", origin="analysis", status="pending")
        card = cards.fetch(self.conn, [cid, 999])[0]
        self.assertEqual(set(card), CARD_KEYS)
        self.assertEqual((card["status"], card["due_at"], card["conversation_title"], card["change"]), ("pending", None, "幻读", None))
        teacher = cards.create(self.conn, front="补充", back="内容", origin="teacher", notice_key="f" * 32)
        t = cards.get(self.conn, teacher)
        self.assertEqual((t["status"], t["outcome"]), ("active", "understood"))
        self.assertIsNotNone(t["due_at"])
        self.conn.execute("""INSERT INTO card_change(card_id, notice_key, back_before, outcome_before, status_before,
                             interval_before, ease_before, streak_before) VALUES (?,?,?,?,?,?,?,?)""",
                          (cid, "a" * 32, "A", "stuck", "pending", 0, 2.5, 0))
        self.assertEqual(cards.get(self.conn, cid)["change"]["notice_key"], "a" * 32)
        with self.assertRaises(ValueError):
            cards.create(self.conn, bogus=1)

    def test_manual_card_pairs_messages(self):
        from_answer = cards.create_manual(self.conn, self.msg[1, 4])
        self.assertEqual((from_answer["front"], from_answer["back"]), (DB_QA[2][1], DB_QA[3][1]))
        from_question = cards.create_manual(self.conn, self.msg[2, 1], stuck="分不清", outcome="stuck")
        self.assertEqual((from_question["front"], from_question["back"]), (WRONG_QA[0][1], WRONG_QA[1][1]))
        self.assertEqual((from_question["origin"], from_question["status"]), ("manual", "active"))
        with self.assertRaises(HTTPException):
            cards.create_manual(self.conn, 9999)

    def test_confirm_dismiss_update_list(self):
        ids = [cards.create(self.conn, conversation_id=1, front=f"Q{n}", back="A", origin="manual", status="pending")
               for n in range(3)]
        self.assertEqual(cards.confirm(self.conn, ids[:2]), {"changed": 2})
        self.assertEqual(cards.confirm(self.conn, ids[:2]), {"changed": 0})
        self.assertEqual(cards.dismiss(self.conn, [ids[2]]), {"changed": 1})
        page = cards.list_cards(self.conn, status="active")
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["counts"], {"pending": 0, "active": 2, "due": 2, "dismissed": 1})
        self.assertEqual(cards.list_cards(self.conn, due=1)["total"], 2)
        self.assertEqual(cards.list_cards(self.conn, q="Q1")["total"], 1)
        restored = cards.update(self.conn, ids[2], {"status": "active", "outcome": "ai_wrong", "stuck": "  "})
        self.assertEqual((restored["status"], restored["outcome"], restored["stuck"]), ("active", "ai_wrong", None))
        point = self.conn.execute("SELECT point_id, course_id FROM knowledge_point LIMIT 1").fetchone()
        moved = cards.update(self.conn, ids[0], {"point_id": point[0]})
        self.assertEqual((moved["course_id"], moved["point_id"]), (point[1], point[0]))
        self.assertEqual(cards.list_cards(self.conn, point_id=point[0])["total"], 1)
        with self.assertRaises(HTTPException):
            cards.update(self.conn, ids[0], {"outcome": "bad"})

    def test_review_flow(self):
        cid = cards.create(self.conn, conversation_id=1, front="Q", back="A", origin="manual",
                           due_at=db.sql_time(datetime.now(timezone.utc) - timedelta(hours=1)))
        later = cards.create(self.conn, conversation_id=1, front="Q2", back="A", origin="manual")
        nxt = cards.review_next(self.conn)
        self.assertEqual((nxt["card"]["card_id"], nxt["remaining"]), (cid, 2))
        out = cards.review(self.conn, cid, "correct", "我的答案")
        self.assertEqual((out["card"]["interval_days"], out["card"]["streak"]), (3, 1))
        self.assertEqual(set(out["review"]), {"review_id", "reviewed_at", "my_answer", "grade", "interval_before", "interval_after"})
        out = cards.review(self.conn, cid, "wrong")
        self.assertEqual((out["card"]["interval_days"], out["card"]["lapses"], out["card"]["ease"]), (1, 1, 2.3))
        self.assertEqual(len(cards.reviews(self.conn, cid)), 2)
        self.assertEqual(cards.review_next(self.conn)["card"]["card_id"], later)
        cards.update(self.conn, later, {"status": "pending"})
        with self.assertRaises(HTTPException) as ctx:
            cards.review(self.conn, later, "correct")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(cards.review_next(self.conn), {"card": None, "remaining": 0})

    def test_stats_and_exports(self):
        cid = cards.create(self.conn, conversation_id=2, front="第三范式？", back="传递依赖", outcome="ai_wrong", origin="manual")
        cards.review(self.conn, cid, "correct")
        cards.review(self.conn, cid, "wrong")
        s = cards.stats(self.conn)
        self.assertEqual(s["totals"]["conversations"], 2)
        self.assertEqual(s["totals"]["reviews"], 2)
        self.assertEqual(s["totals"]["correct_rate"], 50)
        self.assertEqual(len(s["by_week"]), 12)
        self.assertEqual(s["by_week"][-1]["reviews"], 2)
        self.assertEqual(s["by_week"][-1]["new_cards"], 1)
        self.assertEqual(datetime.fromisoformat(s["by_week"][0]["week_start"]).weekday(), 0)
        self.assertEqual(s["by_platform"], [{"platform": "ChatGPT", "conversations": 2}])
        self.assertTrue(s["by_point"])
        rows = list(csv.reader(io.StringIO(cards.export_csv(self.conn).lstrip("﻿"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][6], "AI 答错")
        md = cards.export_stats_md(self.conn)
        self.assertTrue(md.startswith("# 学习统计"))
        self.assertIn("50%", md)

    def test_deleted_cards_leave_stats(self):
        course = self.conn.execute("INSERT INTO course(course_name) VALUES ('编译原理')").lastrowid
        point = self.conn.execute("INSERT INTO knowledge_point(course_id, point_name) VALUES (?, '规范化')", (course,)).lastrowid
        kept = cards.create(self.conn, conversation_id=2, front="第三范式？", back="传递依赖", outcome="stuck",
                            origin="manual", course_id=course, point_id=point)
        gone = cards.create(self.conn, conversation_id=2, front="BCNF？", back="决定因素都是超码", outcome="stuck",
                            origin="manual", course_id=course, point_id=point)
        cards.review(self.conn, kept, "correct")
        cards.review(self.conn, gone, "wrong")
        cards.review(self.conn, gone, "wrong")
        cards.dismiss(self.conn, [gone])
        row = self.conn.execute("SELECT cards, stuck_cards, reviews, correct_rate FROM point_progress WHERE point_id = ?",
                                (point,)).fetchone()
        self.assertEqual(tuple(row), (1, 1, 1, 100))
        s = cards.stats(self.conn)
        self.assertEqual((s["totals"]["cards"], s["totals"]["reviews"], s["totals"]["correct_rate"]), (1, 1, 100))
        self.assertEqual((s["by_week"][-1]["reviews"], s["by_week"][-1]["correct"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
