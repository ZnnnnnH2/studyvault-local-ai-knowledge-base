import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import DB_QA, STUCK_QA, WRONG_QA, chatgpt_item

from fastapi.testclient import TestClient

import app as app_module


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sv-app-")
        os.environ["STUDYVAULT_DB"] = str(Path(self.tmp) / "app.db")
        self.client = TestClient(app_module.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)
        for key in ("STUDYVAULT_PORTAL", "STUDYVAULT_DEMO_ROLES", "STUDYVAULT_DEMO_SLUG"):
            os.environ.pop(key, None)

    def export(self):
        items = [chatgpt_item("conv-norm", "范式", WRONG_QA, 1764576000.0),
                 chatgpt_item("conv-tlb", "TLB", STUCK_QA, 1764662400.0),
                 chatgpt_item("conv-rr", "幻读", DB_QA, 1764748800.0)]
        return json.dumps(items, ensure_ascii=False).encode("utf-8")

    def upload(self, data=None, name="conversations.json"):
        return self.client.post("/api/import", files=[("files", (name, data or self.export(), "application/json"))],
                                data={"platform": "auto"})

    def test_full_flow(self):
        r = self.upload()
        self.assertEqual(r.status_code, 200, r.text)
        imp = r.json()
        self.assertEqual((imp["added"], imp["updated"], imp["skipped"], imp["file_name"]), (3, 0, 0, "conversations.json"))
        self.assertEqual(self.upload().json()["batch_id"], None)

        me = self.client.get("/api/me").json()
        self.assertEqual(me["portal"], "student")
        self.assertEqual(me["counts"]["unanalyzed"], 3)
        self.assertFalse(me["llm"]["enabled"])

        out = self.client.post("/api/analyze", json={}).json()
        self.assertEqual((out["source"], out["cards_added"]), ("rules", 3))
        outcomes = {i["title"]: i["cards"][0]["outcome"] for i in out["items"]}
        self.assertEqual(outcomes, {"范式": "ai_wrong", "TLB": "stuck", "幻读": "understood"})

        pending = self.client.get("/api/cards", params={"status": "pending"}).json()
        self.assertEqual(pending["counts"]["pending"], 3)
        ids = [c["card_id"] for c in pending["items"]]
        self.assertEqual(self.client.post("/api/cards/confirm", json={"card_ids": ids}).json(), {"changed": 3})

        nxt = self.client.get("/api/review/next").json()
        self.assertEqual(nxt["remaining"], 3)
        card_id = nxt["card"]["card_id"]
        rev = self.client.post(f"/api/cards/{card_id}/review", json={"grade": "correct", "my_answer": "试着答一下"}).json()
        self.assertEqual(rev["card"]["interval_days"], 3)
        self.assertEqual(self.client.get(f"/api/cards/{card_id}/reviews").json()[0]["my_answer"], "试着答一下")

        stats = self.client.get("/api/stats").json()
        self.assertEqual((stats["totals"]["active"], stats["totals"]["due"], stats["totals"]["reviews"]), (3, 2, 1))
        self.assertEqual(stats["totals"]["correct_rate"], 100)

        q = self.client.post("/api/text2sql", json={"question": "每门课程各有多少会话？", "method": "c3"}).json()
        self.assertEqual(q["method"], "fallback")
        self.assertIn("数据库系统概论", [row[0] for row in q["rows"]])
        self.assertIn("schema", self.client.get("/api/text2sql/schema").json())

        csv_text = self.client.get("/api/export/cards.csv").text
        self.assertEqual(len(csv_text.strip().splitlines()), 4)
        self.assertTrue(self.client.get("/api/export/stats.md").text.startswith("# 学习统计"))

        batch = self.client.get("/api/batches").json()["items"][0]
        self.assertEqual(batch["conversations"], 3)
        self.assertEqual(self.client.delete(f"/api/batches/{batch['batch_id']}").json(), {"conversations": 3, "messages": 12})
        self.assertEqual(self.client.get("/api/stats").json()["totals"]["conversations"], 0)

    def test_library_routes(self):
        self.upload()
        listing = self.client.get("/api/conversations", params={"q": "传递依赖"}).json()
        self.assertEqual([i["title"] for i in listing["items"]], ["范式"])
        cid = listing["items"][0]["conversation_id"]
        detail = self.client.get(f"/api/conversations/{cid}").json()
        self.assertEqual(len(detail["messages"]), 4)
        tag = self.client.post(f"/api/conversations/{cid}/tags", json={"name": "范式"}).json()
        self.assertEqual(self.client.get("/api/tags").json()[0]["tag_name"], "范式")
        self.assertEqual(self.client.delete(f"/api/conversations/{cid}/tags/{tag['tag_id']}").status_code, 200)
        course = self.client.post("/api/courses", json={"name": "编译原理"}).json()
        point = self.client.post(f"/api/courses/{course['course_id']}/points", json={"name": "词法分析"}).json()
        patched = self.client.patch(f"/api/conversations/{cid}", json={"point_id": point["point_id"]}).json()
        self.assertEqual((patched["course_name"], patched["point_name"]), ("编译原理", "词法分析"))
        self.assertEqual(self.client.patch(f"/api/conversations/{cid}", json={"course_id": None}).json()["point_id"], None)
        mid = detail["messages"][1]["message_id"]
        note = self.client.post("/api/annotations", json={"message_id": mid, "kind": "correction", "content": "应为传递依赖"}).json()
        self.assertEqual(self.client.patch(f"/api/annotations/{note['annotation_id']}", json={"content": "改"}).json()["content"], "改")
        self.assertEqual(self.client.delete(f"/api/annotations/{note['annotation_id']}").status_code, 200)
        card = self.client.post("/api/cards", json={"message_id": mid}).json()
        self.assertEqual((card["origin"], card["status"]), ("manual", "active"))
        self.assertEqual(self.client.patch(f"/api/cards/{card['card_id']}", json={"outcome": "stuck"}).json()["outcome"], "stuck")
        sources = {s["platform"]: s["conversations"] for s in self.client.get("/api/sources").json()}
        self.assertEqual(sources["ChatGPT"], 3)

    def test_errors_are_chinese(self):
        r = self.client.get("/api/conversations/999")
        self.assertEqual((r.status_code, r.json()), (404, {"detail": "会话不存在或已删除"}))
        r = self.client.get("/api/conversations", params={"size": 500})
        self.assertEqual(r.status_code, 422)
        self.assertIn("每页条数", r.json()["detail"])
        self.assertEqual(self.client.get("/api/nope").json(), {"detail": "接口不存在"})
        r = self.client.post("/api/cards/1/review", json={"grade": "maybe"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("评分", r.json()["detail"])
        bad = self.upload(b"not json", "conversations.json").json()
        self.assertEqual(bad["batch_id"], None)
        self.assertTrue(bad["errors"])
        r = self.client.post("/api/import", files=[("files", ("a.json", b"[]", "application/json"))], data={"platform": "火星"})
        self.assertEqual(r.status_code, 422)
        r = self.client.post("/api/text2sql", json={"question": "天气怎么样"})
        self.assertEqual(r.status_code, 422)

    def test_portal_demo_and_missing_group(self):
        os.environ["STUDYVAULT_DEMO_ROLES"] = json.dumps([{"slug": "ta", "name": "助教"}, {"slug": "hu", "name": "小胡"}],
                                                         ensure_ascii=False)
        os.environ["STUDYVAULT_DEMO_SLUG"] = "hu"
        with mock.patch.object(app_module, "group", None):
            me = self.client.get("/api/me").json()
        self.assertEqual((me["name"], me["demo"]["current"], me["group"]), ("小胡", "hu", None))
        self.assertIsNone(me["counts"]["new_notices"])
        os.environ["STUDYVAULT_PORTAL"] = "teacher"
        with mock.patch.object(app_module, "group", None):
            me = self.client.get("/api/me").json()
        self.assertEqual((me["portal"], me["counts"]), ("teacher", {"new_uploads": None}))

    def test_scan_uses_importers(self):
        conv = {"platform": "Codex", "external_id": "s1", "title": "本机", "started_at": None,
                "messages": [{"speaker": "user", "content": "git rebase 怎么用？", "created_at": None},
                             {"speaker": "assistant", "content": "git rebase main", "created_at": None}]}
        with mock.patch("importers.scan_local", return_value=([conv], ["坏文件"])):
            out = self.client.post("/api/import/scan").json()
        self.assertEqual((out["file_name"], out["added"], out["errors"]), ("本机扫描", 1, ["坏文件"]))

    def test_index(self):
        r = self.client.get("/")
        self.assertIn(r.status_code, (200, 404))
        if r.status_code == 404:
            self.assertIn("页面", r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
