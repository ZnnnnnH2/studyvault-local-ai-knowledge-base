"""Restore previews, per-database safety snapshots and interruption boundaries."""
import threading
import sqlite3
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import app
import backup_store
import usability
from test_usability import codex_file
from test_workflows import DatabaseTest


class RestoreSafetyTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.client=self.enterContext(TestClient(app.app))

    def preview(self,body):
        response=self.client.post("/api/backup/preview",files={"file":("old.sqlite3",body)})
        response.raise_for_status()
        return response.json()

    def test_latest_survives_restart_roundtrips_and_stays_in_the_same_database(self):
        self.restore()
        old=self.client.get("/api/backup").content
        path=self.directory/"next.jsonl"
        path.write_bytes(codex_file("fresh"))
        app.import_export_file(path,"Codex")
        preview=self.preview(old)
        self.assertEqual((preview["current_counts"]["conversation"],preview["counts"]["conversation"]),(3,2))
        self.assertEqual((preview["current_counts"]["message"],preview["counts"]["message"]),(6,4))
        self.assertEqual((preview["current_counts"]["message_origin"],preview["counts"]["message_origin"]),(6,4))
        self.assertIsNone(self.client.get("/api/backup/safety").json()["latest"])
        done=self.client.post("/api/backup/restore",json={"token":preview["token"]}).json()
        old_safety=done["safety_backup_id"]
        # A new router has empty in-memory preview/task dictionaries.
        fresh=FastAPI()
        fresh.include_router(usability.create_router(app))
        with TestClient(fresh) as reopened:
            latest=reopened.get("/api/backup/safety").json()["latest"]
            self.assertEqual(latest["id"],old_safety)
            self.assertEqual(len(reopened.get(latest["download_url"]).content),latest["bytes"])
            comparison=reopened.post(f"/api/backup/safety/{old_safety}/preview").json()
            self.assertEqual((comparison["current_counts"]["message"],comparison["counts"]["message"]),(4,6))
            restored=reopened.post("/api/backup/restore",json={"token":comparison["token"]}).json()
            self.assertEqual(restored["counts"]["message"],6)
            self.assertNotEqual(restored["safety_backup_id"],old_safety)
            self.assertEqual(reopened.get("/api/backup/safety").json()["latest"]["id"],restored["safety_backup_id"])
            with patch.object(app,"DB_PATH",self.directory/"another.db"):
                app.init_db()
                self.assertIsNone(reopened.get("/api/backup/safety").json()["latest"])
                self.assertEqual(reopened.get(latest["download_url"]).status_code,404)
                self.assertEqual(reopened.post(f"/api/backup/safety/{old_safety}/preview").status_code,404)

    def test_old_uuid_download_links_stay_valid_without_advertising_a_different_library(self):
        legacy_id="a"*32
        folder=app.DB_PATH.parent/"backups"
        folder.mkdir()
        old=self.client.get("/api/backup").content
        (folder/f"{legacy_id}.sqlite3").write_bytes(old)
        self.assertIsNone(self.client.get("/api/backup/safety").json()["latest"])
        self.assertEqual(self.client.get("/api/backup/safety/"+legacy_id).content,old)
        self.assertEqual(self.client.post(f"/api/backup/safety/{legacy_id}/preview").status_code,404)

    def test_temporary_uploads_are_released_after_verification_error_and_after_restore(self):
        prepared=[]
        real=backup_store.prepare
        def record(backend,uploaded,target):
            prepared.append((uploaded,target))
            return real(backend,uploaded,target)
        with patch.object(backup_store,"prepare",record):
            resp=self.client.post("/api/backup/preview",files={"file":("invalid.db",b"invalid")})
            self.assertEqual(resp.status_code,400)
            self.assertFalse(prepared[-1][0].parent.exists())
            accepted=self.preview(self.client.get("/api/backup").content)
            upload,target=prepared[-1]
            self.assertFalse(upload.exists())
            self.assertTrue(target.is_file())
            self.client.post("/api/backup/restore",json={"token":accepted["token"]}).raise_for_status()
            self.assertFalse(target.parent.exists())

    def test_restore_during_upload_inspection_invalidates_its_result_after_reader_exits(self):
        saved=self.preview(self.client.get("/api/backup").content)
        entered, release=threading.Event(),threading.Event()
        directories=[]
        parse=app.parse_file
        def wait_for_restore(path,platform,source_name=None):
            directories.append(path.parent.parent)
            entered.set()
            release.wait(8)
            return parse(path,platform,source_name)
        with patch.object(app,"parse_file",wait_for_restore),ThreadPoolExecutor(2) as pool:
            pending=pool.submit(self.client.post,"/api/import/preview",files={"files":("pending.jsonl",codex_file())})
            try:
                self.assertTrue(entered.wait(3))
                self.client.post("/api/backup/restore",json={"token":saved["token"]}).raise_for_status()
                self.assertTrue(directories[0].exists())
            finally:
                release.set()
            response=pending.result(timeout=8)
            self.assertEqual(response.status_code,404,response.text)
            self.assertFalse(directories[0].exists())

    def test_old_confirmation_cannot_replace_changed_learning_content_even_if_counts_match(self):
        self.restore()
        with app.connect() as db:
            cid=db.execute("SELECT min(conversation_id) FROM conversation").fetchone()[0]
            mid=db.execute("SELECT min(message_id) FROM message WHERE conversation_id=?",(cid,)).fetchone()[0]
            card=db.execute("INSERT INTO review_card(owner_id,message_id,question,answer,due_at) VALUES(1,?,'原题','原答案','2099-01-01')",(mid,)).lastrowid
        backup=self.client.get("/api/backup").content
        old=self.preview(backup)
        self.client.patch(f"/api/reviews/cards/{card}",json={"answer":"预览后另页补写的内容"}).raise_for_status()
        stale=self.client.post("/api/backup/restore",json={"token":old["token"]})
        self.assertEqual(stale.status_code,409,stale.text)
        problem=stale.json()["detail"]
        fresh=problem["preview"]
        self.assertEqual(problem["code"],"live_backup_changed")
        self.assertNotEqual(fresh["token"],old["token"])
        self.assertIn("review_card",fresh["changed_since_preview"])
        self.assertEqual(fresh["current_counts"]["review_card"],old["current_counts"]["review_card"])
        self.assertIsNone(self.client.get("/api/backup/safety").json()["latest"])
        self.assertEqual(self.client.post("/api/backup/restore",json={"token":old["token"]}).status_code,404)
        # Browsing, an editorial guard allocation and viewing a card are not new learning work.
        self.client.post("/api/library/progress",json={"conversation_id":cid,"message_id":mid}).raise_for_status()
        self.client.post("/api/preferences",json={"view":"library","q":"因阅读产生的界面设置"}).raise_for_status()
        self.client.get("/api/reviews/cards?editable=true").raise_for_status()
        restored=self.client.post("/api/backup/restore",json={"token":fresh["token"]})
        restored.raise_for_status()
        self.assertEqual(self.client.get("/api/reviews/cards").json()["items"][0]["answer"],"原答案")
        with closing(sqlite3.connect(backup_store.find_safety(app.DB_PATH,restored.json()["safety_backup_id"]))) as db:
            self.assertEqual(db.execute("SELECT answer FROM review_card WHERE review_card_id=?",(card,)).fetchone()[0],"预览后另页补写的内容")

    def test_favorites_and_undated_content_are_part_of_current_library_review(self):
        self.restore()
        saved=self.preview(self.client.get("/api/backup").content)
        with app.connect() as db:
            cid=db.execute("SELECT min(conversation_id) FROM conversation").fetchone()[0]
        self.client.post("/api/library/favorite",json={"conversation_id":cid,"is_favorite":True}).raise_for_status()
        first=self.client.post("/api/backup/restore",json={"token":saved["token"]})
        self.assertEqual(first.status_code,409)
        fresh=first.json()["detail"]["preview"]
        self.assertIn("conversation_state",fresh["changed_since_preview"])
        with app.connect() as db:
            db.execute("UPDATE message SET content='原文中可保留零字符'||char(0)||'甲' WHERE message_id=(SELECT min(message_id) FROM message)")
        second=self.client.post("/api/backup/restore",json={"token":fresh["token"]})
        self.assertEqual(second.status_code,409)
        next_token=second.json()["detail"]["preview"]["token"]
        with app.connect() as db:
            db.execute("UPDATE message SET content=replace(substr(content,1,9),'零','另')||char(0)||'乙' WHERE message_id=(SELECT min(message_id) FROM message)")
        third=self.client.post("/api/backup/restore",json={"token":next_token})
        self.assertEqual(third.status_code,409)
        self.assertIn("message",third.json()["detail"]["preview"]["changed_since_preview"])

    def test_edit_during_confirmation_scan_is_observed_under_replacement_lock(self):
        self.restore()
        saved=self.preview(self.client.get("/api/backup").content)
        entered,release=threading.Event(),threading.Event()
        original=backup_store.learning_signatures
        scans=[]
        def paused(db):
            result=original(db)
            scans.append(True)
            if len(scans)==1:
                entered.set()
                if not release.wait(7):
                    raise TimeoutError("没有释放只读核对")
            return result
        with patch.object(backup_store,"learning_signatures",paused),ThreadPoolExecutor(3) as pool:
            restore=pool.submit(self.client.post,"/api/backup/restore",json={"token":saved["token"]})
            try:
                self.assertTrue(entered.wait(5))
                pool.submit(self.client.get,"/api/summary").result(timeout=3).raise_for_status()
                note=pool.submit(self.client.post,"/api/annotations",json={"message_id":1,"annotation_type":"NOTE","content":"读取快照中同时写入的笔记"})
                note.result(timeout=3).raise_for_status()
            finally:
                release.set()
            response=restore.result(timeout=8)
        self.assertEqual((response.status_code,len(scans)),(409,2))
        self.assertIn("annotation",response.json()["detail"]["preview"]["changed_since_preview"])
        self.assertIsNone(self.client.get("/api/backup/safety").json()["latest"])

    def test_missing_or_changed_prepared_file_cannot_replace_live_data(self):
        self.restore()
        blob=self.client.get("/api/backup").content
        actual=self.client.get("/api/summary").json()
        targets=[]
        prepare=backup_store.prepare
        def record(backend,source,target):
            prepare(backend,source,target)
            targets.append(target)
        with patch.object(backup_store,"prepare",record):
            missing=self.preview(blob)
            targets[-1].unlink()
            self.assertEqual(self.client.post("/api/backup/restore",json={"token":missing["token"]}).status_code,410)
            changed=self.preview(blob)
            with closing(sqlite3.connect(targets[-1])) as db,db:
                db.execute("UPDATE conversation SET title='同数量但正文发生变化'")
            self.assertEqual(self.client.post("/api/backup/restore",json={"token":changed["token"]}).status_code,410)
        self.assertEqual(self.client.get("/api/summary").json(),actual)
        self.assertIsNone(self.client.get("/api/backup/safety").json()["latest"])
