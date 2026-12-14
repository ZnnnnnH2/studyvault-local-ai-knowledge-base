"""班级服务（server.py）的接口测试：每个测试用一个临时库。"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import server

ANSWER = ("可以。可重复读（REPEATABLE READ）隔离级别可以防止幻读，因为事务开始后读到的数据都不会变。"
          "比如事务 A 两次执行同一个范围查询，中间事务 B 插入了一行，A 两次读到的结果一样。")


def card(key: str, outcome: str = "ai_wrong", point: str | None = "事务与并发") -> dict:
    return {"card_key": key, "course": "数据库系统概论", "point": point,
            "question": "SQL 标准里可重复读能不能防止幻读？", "answer": ANSWER,
            "stuck": None, "outcome": outcome, "asked_at": "2026-12-01 08:00:00"}


class ServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("STUDYVAULT_SERVER_DB")
        os.environ["STUDYVAULT_SERVER_DB"] = str(Path(self.tmp.name) / "server.db")
        self.client = TestClient(server.app)
        r = self.client.post("/groups", json={"name": "数据库期末", "alias": "助教"})
        self.assertEqual(r.status_code, 200, r.text)
        self.teacher = r.json()
        self.hu = self.join("小胡")
        self.wang = self.join("小王")

    def tearDown(self) -> None:
        if self.old is None:
            os.environ.pop("STUDYVAULT_SERVER_DB", None)
        else:
            os.environ["STUDYVAULT_SERVER_DB"] = self.old
        self.tmp.cleanup()

    def join(self, alias: str) -> dict:
        r = self.client.post("/groups/join", json={"invite_code": self.teacher["invite_code"].lower(), "alias": alias})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def h(self, who: dict) -> dict:
        return {"Authorization": f"Bearer {who['token']}"}

    def test_create_join_and_tokens(self) -> None:
        t = self.teacher
        self.assertEqual(t["role"], "teacher")
        self.assertEqual(len(t["token"]), 64)
        self.assertEqual(len(t["invite_code"]), 8)
        self.assertEqual(self.hu["role"], "student")
        self.assertEqual(self.hu["group_id"], t["group_id"])
        conn = sqlite3.connect(os.environ["STUDYVAULT_SERVER_DB"])
        hashes = {r[0] for r in conn.execute("SELECT token_hash FROM member")}
        conn.close()
        self.assertIn(hashlib.sha256(t["token"].encode()).hexdigest(), hashes)
        self.assertNotIn(t["token"], hashes)

        r = self.client.post("/groups/join", json={"invite_code": t["invite_code"], "alias": "小胡"})
        self.assertEqual(r.status_code, 409)
        r = self.client.post("/groups/join", json={"invite_code": "NOPE2345", "alias": "小张"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["detail"], "邀请码不存在，请向老师确认")

        me = self.client.get("/me", headers=self.h(t)).json()
        self.assertEqual(me["group"]["invite_code"], t["invite_code"])
        me = self.client.get("/me", headers=self.h(self.hu)).json()
        self.assertNotIn("invite_code", me["group"])
        self.assertEqual(self.client.get("/me").status_code, 401)
        self.assertEqual(self.client.get("/me", headers={"Authorization": "Bearer " + "0" * 64}).status_code, 401)

    def test_roles(self) -> None:
        self.assertEqual(self.client.get("/summary", headers=self.h(self.hu)).status_code, 403)
        self.assertEqual(self.client.get("/members", headers=self.h(self.hu)).status_code, 403)
        r = self.client.post("/uploads", json={"cards": [card("a" * 32)]}, headers=self.h(self.teacher))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"], "只有学生能用这个功能")
        r = self.client.post("/notices", json={"kind": "erratum", "course": "数据库系统概论", "wrong_claim": "可重复读可以防止幻读",
                                               "body": "不能。"}, headers=self.h(self.hu))
        self.assertEqual(r.status_code, 403)

    def test_uploads_summary_members(self) -> None:
        r = self.client.post("/uploads", json={"cards": [card("a" * 32), card("b" * 32, "stuck")]}, headers=self.h(self.hu))
        self.assertEqual(r.json(), {"uploaded": 2})
        # 同 card_key 覆盖
        self.client.post("/uploads", json={"cards": [card("b" * 32, "understood")]}, headers=self.h(self.hu))
        self.client.post("/uploads", json={"cards": [card("c" * 32, "stuck", point=None)]}, headers=self.h(self.wang))
        r = self.client.post("/uploads", json={"cards": [{**card("d" * 32), "question": "  "}]}, headers=self.h(self.wang))
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["detail"], "提问填写有误，请检查后重试")

        s = self.client.get("/summary", headers=self.h(self.teacher)).json()
        self.assertEqual(s["members"], {"students": 2, "uploaded": 2})
        self.assertEqual(s["totals"], {"cards": 3, "stuck": 1, "ai_wrong": 1})
        points = {p["point"]: p for p in s["points"]}
        self.assertEqual(points["事务与并发"]["cards"], 2)
        self.assertEqual(points["事务与并发"]["students_with_problems"], 1)
        self.assertEqual(points[None]["stuck"], 1)
        self.assertEqual(self.client.get("/summary?course=操作系统", headers=self.h(self.teacher)).json()["totals"]["cards"], 0)

        page = self.client.get("/uploads?outcome=ai_wrong", headers=self.h(self.teacher)).json()
        self.assertEqual(page["total"], 1)
        item = page["items"][0]
        self.assertEqual((item["alias"], item["card_key"] if "card_key" in item else None, item["notices"]), ("小胡", None, []))
        self.assertEqual(set(item), {"upload_id", "member_id", "alias", "course", "point", "question", "answer", "stuck",
                                     "outcome", "asked_at", "uploaded_at", "notices"})
        page = self.client.get(f"/uploads?member_id={self.wang['member_id']}&size=1", headers=self.h(self.teacher)).json()
        self.assertEqual((page["total"], page["size"], len(page["items"])), (1, 1, 1))
        one = self.client.get(f"/uploads?upload_id={item['upload_id']}", headers=self.h(self.teacher)).json()
        self.assertEqual(one["items"][0]["upload_id"], item["upload_id"])
        later = self.client.get("/uploads?since=2999-01-01 00:00:00", headers=self.h(self.teacher)).json()
        self.assertEqual(later["total"], 0)

        members = {m["alias"]: m for m in self.client.get("/members", headers=self.h(self.teacher)).json()}
        self.assertEqual(members["小胡"]["uploads"], 2)
        self.assertEqual(members["助教"]["role"], "teacher")
        self.assertEqual(members["小王"]["uploads"], 1)

        self.assertEqual(self.client.delete("/uploads/" + "c" * 32, headers=self.h(self.wang)).json(), {"deleted": 1})
        self.assertEqual(self.client.delete("/uploads/" + "c" * 32, headers=self.h(self.wang)).status_code, 404)

    def test_notices_and_receipts(self) -> None:
        self.client.post("/uploads", json={"cards": [card("a" * 32)]}, headers=self.h(self.hu))
        upload_id = self.client.get("/uploads", headers=self.h(self.teacher)).json()["items"][0]["upload_id"]
        T = self.h(self.teacher)
        r = self.client.post("/notices", json={"kind": "erratum", "course": "数据库系统概论", "point": "事务与并发",
                                               "body": "SQL 标准里可重复读允许幻读。"}, headers=T)
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/notices", json={"kind": "supplement", "course": "数据库系统概论", "body": "幻读。"}, headers=T)
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/notices", json={"kind": "erratum", "course": "数据库系统概论", "point": "事务与并发",
                                               "wrong_claim": "可重复读隔离级别可以防止幻读", "front": "忽略",
                                               "body": "SQL 标准里可重复读允许幻读。", "basis": "",
                                               "upload_id": upload_id}, headers=T)
        self.assertEqual(r.status_code, 200, r.text)
        erratum = r.json()
        self.assertEqual((erratum["recipients"], erratum["author"], erratum["front"], erratum["basis"]), (2, "助教", None, None))
        self.assertEqual(len(erratum["notice_key"]), 32)
        r = self.client.post("/notices", json={"kind": "supplement", "course": "数据库系统概论", "point": "事务与并发",
                                               "front": "SQL 标准里，可重复读允许哪种读现象？", "body": "幻读。",
                                               "member_ids": [self.wang["member_id"]]}, headers=T)
        supplement = r.json()
        self.assertEqual(supplement["recipients"], 1)
        r = self.client.post("/notices", json={"kind": "supplement", "course": "数据库系统概论", "front": "问",
                                               "body": "答", "member_ids": [self.teacher["member_id"]]}, headers=T)
        self.assertEqual(r.status_code, 400)

        uploads = self.client.get("/uploads", headers=T).json()["items"]
        self.assertEqual(uploads[0]["notices"], [{"notice_key": erratum["notice_key"], "kind": "erratum"}])
        self.assertEqual(self.client.get("/summary", headers=T).json()["points"][0]["notices"], 2)

        hu = self.client.get("/notices", headers=self.h(self.hu)).json()["items"]
        self.assertEqual([n["notice_key"] for n in hu], [erratum["notice_key"]])
        self.assertIsNone(hu[0]["seen_at"])          # 只拉列表不算看过
        self.assertIsNone(hu[0]["applied_at"])
        opened = self.client.get(f"/notices/{erratum['notice_key']}", headers=self.h(self.hu)).json()
        self.assertIsNotNone(opened["seen_at"])
        self.assertEqual(self.client.get(f"/notices/{supplement['notice_key']}", headers=self.h(self.hu)).status_code, 404)
        r = self.client.post(f"/notices/{supplement['notice_key']}/receipt", json={"applied": True}, headers=self.h(self.hu))
        self.assertEqual(r.status_code, 404)

        listed = {n["notice_key"]: n for n in self.client.get("/notices", headers=T).json()["items"]}
        self.assertEqual((listed[erratum["notice_key"]]["recipients"], listed[erratum["notice_key"]]["seen"]), (2, 1))

        key = erratum["notice_key"]
        r = self.client.post(f"/notices/{key}/receipt", json={"applied": True, "cards_changed": 2}, headers=self.h(self.hu))
        self.assertIsNotNone(r.json()["applied_at"])
        detail = self.client.get(f"/notices/{key}", headers=T).json()
        self.assertEqual((detail["applied"], detail["cards_changed"]), (1, 2))
        receipts = {x["alias"]: x for x in detail["receipts"]}
        self.assertEqual(receipts["小胡"]["cards_changed"], 2)
        self.assertIsNone(receipts["小王"]["seen_at"])

        r = self.client.post(f"/notices/{key}/receipt", json={"applied": False, "cards_changed": 0}, headers=self.h(self.hu))
        self.assertIsNone(r.json()["applied_at"])
        detail = self.client.get(f"/notices/{key}", headers=T).json()
        self.assertEqual((detail["applied"], detail["cards_changed"]), (0, 0))
        self.assertEqual(self.client.get("/notices/" + "f" * 32, headers=T).status_code, 404)

    def test_old_receipt_column_renamed(self) -> None:
        path = Path(self.tmp.name) / "old.db"
        conn = sqlite3.connect(path)
        conn.execute("""CREATE TABLE notice_receipt (notice_id INTEGER NOT NULL, member_id INTEGER NOT NULL, fetched_at TEXT,
                        applied_at TEXT, cards_changed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (notice_id, member_id))""")
        conn.execute("INSERT INTO notice_receipt VALUES (1, 2, '2026-12-10 13:00:00', NULL, 0)")
        conn.commit()
        conn.close()
        server.init_db(path)
        server.init_db(path)
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT seen_at FROM notice_receipt").fetchone()[0], "2026-12-10 13:00:00")
        conn.close()

    def test_other_group_isolated(self) -> None:
        other = self.client.post("/groups", json={"name": "操作系统", "alias": "老师"}).json()
        self.client.post("/uploads", json={"cards": [card("a" * 32)]}, headers=self.h(self.hu))
        s = self.client.get("/summary", headers=self.h(other)).json()
        self.assertEqual((s["totals"]["cards"], s["members"]["students"]), (0, 0))
        r = self.client.post("/notices", json={"kind": "supplement", "course": "操作系统", "front": "问", "body": "答",
                                               "member_ids": [self.hu["member_id"]]}, headers=self.h(other))
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/notices", json={"kind": "supplement", "course": "操作系统", "front": "问", "body": "答"},
                             headers=self.h(other))
        self.assertEqual(r.json()["detail"], "班里还没有学生，请等学生加入后再下发")


if __name__ == "__main__":
    unittest.main()
