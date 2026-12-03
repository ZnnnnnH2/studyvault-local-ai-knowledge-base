import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
from import_scale_check import export
from test_usability import codex_file
from test_workflows import DatabaseTest


class ImportTaskTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app.app))

    def preview(self, files, **form):
        result = self.client.post("/api/import/preview", data=form, files=[("files", p) for p in files])
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def complete(self, task_id):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            response = self.client.get(f"/api/import/tasks/{task_id}", params={"compact": True})
            response.raise_for_status()
            status = response.json()
            if status["status"] in {"completed","cancelled"}:
                return status
            time.sleep(.015)
        self.fail("导入任务超时")

    def start(self, payload):
        response = self.client.post("/api/import/tasks", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["task_id"]

    def test_missing_session_id_uses_original_name_even_for_reserved_windows_names(self):
        rows = codex_file().split(b"\n", 1)[1]
        seed = self.preview([("CON.jsonl", rows), ("second.jsonl", rows)], platform="Codex")
        status = self.complete(self.start({"preview_token": seed["token"], "use_defaults": True}))
        self.assertEqual(status["imported"], 2)
        with app.connect() as db:
            identities = db.execute("""SELECT c.source_conversation_id,i.file_name FROM conversation c
                JOIN import_item i USING(conversation_id) ORDER BY c.conversation_id""")
            self.assertEqual([tuple(row) for row in identities], [("CON","CON.jsonl"),("second","second.jsonl")])

    def test_duplicate_external_identifiers_are_rejected_before_first_write(self):
        rows = [json.loads(row) for row in codex_file("invalid").splitlines()]
        rows[1]["payload"]["id"] = rows[2]["payload"]["id"] = "repeated-id"
        payload = "\n".join(json.dumps(row) for row in rows).encode()
        seed = self.preview([("duplicate-ids.jsonl",payload)])
        self.assertEqual(seed["counts"]["INVALID"],1)
        self.assertIn("重复的原始消息标识",seed["candidates"][0]["error"])
        origin = self.directory / "duplicate-ids.jsonl"
        origin.write_bytes(payload)
        with self.assertRaisesRegex(ValueError,"重复的原始消息标识"):
            app.import_export_file(origin,"Codex")
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM import_batch").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM message").fetchone()[0],0)

    def test_paged_preview_survives_one_bad_tree_and_selects_across_files(self):
        valid = json.loads(export(1, 36, 4))
        valid.insert(16, {"title":"损坏会话","mapping":{"bad":{"message":1}}})
        qa = json.dumps(valid).encode()
        seed = self.preview([("archive.json", qa), ("one.jsonl", codex_file("single"))], page_size="8")
        self.assertEqual((len(seed["candidates"]), seed["total"], seed["counts"]["INVALID"]), (8,38,1))
        token = seed["token"]
        filtered = self.client.get("/api/import/previews/"+token, params={"q":"scale-01", "status":"NEW", "limit":8, "offset":16}).json()
        self.assertEqual((filtered["total"], len(filtered["candidates"])), (36,8))
        invalid = self.client.get("/api/import/previews/"+token, params={"status":"INVALID"}).json()
        self.assertIn("第 17 条", invalid["candidates"][0]["error"])
        self.assertEqual(self.client.post("/api/import/tasks",json={"preview_token":token,"selected":[16]}).status_code,400)
        tid = self.start({"preview_token":token, "use_defaults":True, "excluded":[0,1]})
        status = self.complete(tid)
        self.assertEqual((status["processed"],status["imported"],status["added_messages"]),(35,35,138))
        self.assertEqual(len(status["results"]),5)
        self.assertEqual([(f["file_name"], f["processed"]) for f in status["files"]],[("archive.json",34),("one.jsonl",1)])
        full = self.client.get("/api/import/tasks/"+tid).json()
        self.assertEqual(len(full["results"]),35)
        last = self.client.get(f"/api/import/tasks/{tid}/results",params={"offset":32,"limit":8}).json()
        self.assertEqual((last["total"], len(last["items"])),(35,3))

    def test_concurrent_start_and_retry_keep_successes_exactly_once(self):
        files = [(name+".jsonl", codex_file(name)) for name in ("first","recover","third")]
        token = self.preview(files)["token"]
        payload = {"preview_token":token, "selected":[0,1,2], "request_id":"same-start-request-id"}
        actual = app.import_parsed
        counts = {}
        def transient(parsed, platform):
            identity = parsed["source_id"]
            counts[identity] = counts.get(identity,0)+1
            if identity == "recover" and counts[identity] == 1:
                raise sqlite3.OperationalError("模拟一次文件写入暂不可用")
            return actual(parsed,platform)
        with patch.object(app,"import_parsed",transient), ThreadPoolExecutor(2) as pool:
            ids = list(pool.map(lambda _:self.start(payload),range(2)))
            self.assertEqual(len(set(ids)),1)
            task = ids[0]
            partial = self.complete(task)
            self.assertEqual((partial["imported"],partial["failed"],partial["retryable"]),(2,1,True))
            failed = self.client.get(f"/api/import/tasks/{task}/results", params={"status":"FAILED"}).json()
            self.assertEqual(failed["items"][0]["file_name"],"recover.jsonl")
            retries = list(pool.map(lambda _:self.client.post(f"/api/import/tasks/{task}/retry"),range(2)))
            self.assertTrue(all(r.status_code == 200 for r in retries))
            done = self.complete(task)
        self.assertEqual((done["attempt"],done["total"],done["imported"],done["failed"]),(2,3,3,0))
        self.assertEqual(counts,{"first":1,"recover":2,"third":1})
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM import_batch").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message").fetchone()[0],6)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_cancel_resume_only_unprocessed_and_restore_invalidates_old_preview(self):
        files = [(name+".jsonl", codex_file(name)) for name in ("start","pause","resume")]
        backup = self.client.get("/api/backup").content
        restore = self.client.post("/api/backup/preview",files={"file":("original.sqlite",backup)}).json()["token"]
        token = self.preview(files)["token"]
        unused = self.preview([("later.jsonl",codex_file("late"))])["token"]
        entered, release = threading.Event(), threading.Event()
        actual = app.import_parsed
        def slow(parsed,platform):
            if parsed["source_id"] == "start":
                entered.set(); release.wait(5)
            return actual(parsed,platform)
        with patch.object(app,"import_parsed",slow):
            task = self.start({"preview_token":token,"selected":[0,1,2]})
            try:
                self.assertTrue(entered.wait(3))
                self.client.post(f"/api/import/tasks/{task}/cancel")
            finally:
                release.set()
            stopped = self.complete(task)
        self.assertEqual((stopped["status"],stopped["processed"],stopped["retryable"]),("cancelled",1,True))
        self.client.post(f"/api/import/tasks/{task}/retry").raise_for_status()
        resumed = self.complete(task)
        self.assertEqual((resumed["attempt"],resumed["imported"],resumed["added_messages"]),(2,3,6))
        replacement = self.client.post("/api/backup/restore",json={"token":restore})
        self.assertEqual(replacement.status_code,409,replacement.text)
        renewed=replacement.json()["detail"]["preview"]
        self.assertIn("message",renewed["changed_since_preview"])
        replacement=self.client.post("/api/backup/restore",json={"token":renewed["token"]})
        self.assertEqual(replacement.status_code,200,replacement.text)
        self.assertEqual(self.client.get(replacement.json()["safety_backup_url"]).status_code,200)
        self.assertEqual(self.client.get("/api/import/tasks/"+task).status_code,404)
        self.assertEqual(self.client.post(f"/api/import/tasks/{task}/retry").status_code,404)
        self.assertEqual(self.client.post("/api/import/tasks",json={"preview_token":unused,"selected":[0]}).status_code,404)
        self.assertEqual(self.client.get("/api/import/tasks").json()["items"],[])

    def test_server_answers_other_requests_during_file_parsing(self):
        entered, release = threading.Event(), threading.Event()
        original = app.parse_file
        def parse(path,platform,source_name=None):
            entered.set(); release.wait(6)
            return original(path,platform,source_name)
        with patch.object(app,"parse_file",parse),ThreadPoolExecutor(2) as pool:
            upload = pool.submit(self.preview,[("blocking.jsonl",codex_file())])
            try:
                self.assertTrue(entered.wait(3))
                heartbeat = pool.submit(self.client.get,"/api/summary").result(timeout=2)
                self.assertEqual(heartbeat.status_code,200)
            finally:
                release.set()
            self.assertEqual(upload.result()["counts"]["NEW"],1)
