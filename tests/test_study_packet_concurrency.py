"""Snapshot consistency and response cleanup for independent packet readers."""
import asyncio
import hashlib
import io
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import study_packet
from test_workflows import DatabaseTest


class PacketConcurrencyTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.mid=db.execute("SELECT MIN(message_id) FROM message").fetchone()[0]
            self.fid=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'事务摘录','snapshot')").lastrowid
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)",(self.fid,self.mid))
            db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,1,'NOTE','导出时的笔记')",(self.mid,))
        self.route=f"/api/study-packets/{self.fid}"

    def preview(self):
        r=self.client.post(self.route+"/preview",json={"notes":True,"cards":True,"sources":True})
        r.raise_for_status()
        return r.json()["fingerprint"]

    def download(self,digest,headers=None):
        return self.client.post(self.route+"/download",json={"notes":True,"cards":True,"sources":True,"expected":digest},headers=headers)

    def while_open(self,digest,operation):
        enter, release=threading.Event(),threading.Event()
        real=study_packet.collect
        def paused(db,owner,folder_id,options,archive=None,stopped=None):
            if archive is not None:
                enter.set()
                if not release.wait(8):
                    raise TimeoutError("测试没有释放快照")
            return real(db,owner,folder_id,options,archive,stopped)
        with patch.object(study_packet,"collect",paused),ThreadPoolExecutor(2) as pool:
            packet=pool.submit(self.download,digest)
            try:
                self.assertTrue(enter.wait(3))
                pool.submit(operation).result(timeout=5)
            finally:
                release.set()
            result=packet.result(timeout=8)
        self.assertEqual(result.status_code,200,result.text[:100] if result.status_code!=200 else "")
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            verified=hashlib.sha256()
            for entry in archive.infolist():
                data=archive.read(entry)
                verified.update(entry.filename.encode()+b"\0"+len(data).to_bytes(8,"big"))
                verified.update(data)
            self.assertEqual(verified.hexdigest(),digest)
            return archive.read(f"messages/m-{self.mid}.md").decode()

    def test_inflight_export_retains_exact_preview_during_an_edit(self):
        digest=self.preview()
        def edit():
            self.client.get("/api/summary").raise_for_status()
            self.client.post("/api/annotations",json={"message_id":self.mid,"annotation_type":"NOTE",
                                                     "content":"稍后增加的笔记"}).raise_for_status()
        text=self.while_open(digest,edit)
        self.assertIn("导出时的笔记",text)
        self.assertNotIn("稍后增加的笔记",text)
        self.assertEqual(self.download(digest).status_code,409)

    def test_replacing_database_during_export_cannot_mix_versions(self):
        saved=self.client.get("/api/backup").content
        verified=self.client.post("/api/backup/preview",files={"file":("older.db",saved)})
        verified.raise_for_status()
        self.client.post("/api/annotations",json={"message_id":self.mid,"annotation_type":"NOTE","content":"当前版本新增内容"}).raise_for_status()
        digest=self.preview()
        def restore():
            response=self.client.post("/api/backup/restore",json={"token":verified.json()["token"]})
            self.assertEqual(response.status_code,409,response.text)
            renewed=response.json()["detail"]["preview"]
            self.assertIn("annotation",renewed["changed_since_preview"])
            self.client.post("/api/backup/restore",json={"token":renewed["token"]}).raise_for_status()
        text=self.while_open(digest,restore)
        self.assertIn("当前版本新增内容",text)
        self.assertEqual(self.download(digest).status_code,409)

    def test_new_owner_and_dangling_cross_owner_bookmark_cannot_enter_export(self):
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'reader-2','另一个账户')")
            job=db.execute("""INSERT INTO import_job(owner_id,source_id,file_name,source_conversation_id,status)
                    SELECT 2,source_id,'other.json','different-owner','SUCCESS' FROM conversation LIMIT 1""").lastrowid
            cid=db.execute("""INSERT INTO conversation(owner_id,course_id,source_id,import_job_id,source_conversation_id,title)
                    SELECT 2,course_id,source_id,?,'different-owner','另一账户的会话' FROM conversation LIMIT 1""",(job,)).lastrowid
            mid=db.execute("INSERT INTO message(conversation_id,seq_no,speaker,content) VALUES(?,1,'user','另一账户正文')",(cid,)).lastrowid
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)",(self.fid,mid))
            db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,2,'NOTE','另一账户在同一消息写的笔记')",(self.mid,))
        digest=self.preview()
        def transfer():
            with app.connect() as db:
                db.execute("UPDATE topic_folder SET owner_id=2 WHERE folder_id=?",(self.fid,))
        text=self.while_open(digest,transfer)
        self.assertNotIn("另一账户",text)
        self.assertEqual(self.download(digest).status_code,404)
        self.assertEqual(self.client.post(self.route+"/preview",json={}).status_code,404)

    def test_temporary_zip_cleaned_on_stale_request_write_failure_and_interrupted_send(self):
        real=study_packet.tempfile.mkstemp
        paths=[]
        def tracked(*args,**kwargs):
            if kwargs.get("prefix")=="studyvault-packet-":
                kwargs["dir"]=self.directory
                fd,name=real(*args,**kwargs)
                paths.append(Path(name))
                return fd,name
            return real(*args,**kwargs)
        with patch.object(study_packet.tempfile,"mkstemp",tracked):
            digest=self.preview()
            self.assertEqual(self.download(digest).status_code,200)
            with patch.object(zipfile.ZipFile,"writestr",side_effect=OSError("模拟临时写入失败")),self.assertRaises(OSError):
                self.download(digest)
            self.assertEqual(self.download("0"*64).status_code,409)
        self.assertEqual(len(paths),3)
        self.assertTrue(all(not f.exists() for f in paths))
        path=self.directory/"interrupted.zip"
        path.write_bytes(b"synthetic packet")
        async def send(message):
            if message["type"]=="http.response.body":
                raise OSError("模拟传输中断")
        async def receive():
            return {"type":"http.disconnect"}
        with self.assertRaises(OSError):
            asyncio.run(study_packet.TemporaryPacketResponse(path)(
                {"type":"http","method":"GET","headers":[],"asgi":{"spec_version":"2.4"}},receive,send))
        self.assertFalse(path.exists())
