"""Interchange, ownership, stable identity and preview binding of optional Anki files."""
import csv
import hashlib
import io
import json
import sqlite3
import threading
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import study_packet
from fastapi import HTTPException
from test_workflows import DatabaseTest


QUESTION = '外键\t"是什么"？\r\n示例 <script>& 文本'
ANSWER = '甲\n乙：[sound:课堂.mp3] 和 [latex]x[/latex]'


class AnkiPacketTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.folder=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'关系模型','course')").lastrowid
            for mid in (1,2):
                db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)",(self.folder,mid))
                db.execute("INSERT INTO review_card(owner_id,message_id,question,answer,due_at) VALUES(1,?,?,?,'2099-01-01')",(mid,QUESTION,ANSWER))
            db.execute("INSERT INTO review_card(owner_id,message_id,question,answer,due_at) VALUES(1,3,'未收藏','私有邻题','2099-01-01')")
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','其他学生')")
            db.execute("INSERT INTO review_card(owner_id,message_id,question,answer,due_at) VALUES(2,1,'其他同学','保密答案','2099-01-01')")
            db.execute("INSERT INTO annotation(author_id,message_id,annotation_type,content) VALUES(1,1,'NOTE','单独笔记')")
        self.base=f"/api/study-packets/{self.folder}"

    def export(self,base=None):
        endpoint=base or self.base
        response=self.client.post(endpoint+"/preview",json={"anki":True})
        response.raise_for_status()
        info=response.json()
        response=self.client.post(endpoint+"/download",json={"anki":True,"expected":info["fingerprint"]})
        response.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            digest=hashlib.sha256()
            for entry in archive.infolist():
                data=archive.read(entry)
                digest.update(entry.filename.encode()+b"\0"+len(data).to_bytes(8,"big")+data)
            self.assertEqual(digest.hexdigest(),info["fingerprint"])
            return info,{name:archive.read(name) for name in archive.namelist()}

    def rows(self,files):
        content=files["anki/cards.txt"].decode("utf-8").splitlines()
        self.assertEqual(content[:6],["#separator:Tab","#html:true","#notetype:StudyVault 问答","#deck:StudyVault",
                                      "#guid column:4","#columns:StudyVaultID\t问题\t答案\tGUID"])
        return list(csv.reader(content[6:],delimiter="\t"))

    def test_optional_fields_are_scoped_escaped_and_identical_across_formats(self):
        self.client.post(self.base+"/preview",json={}).raise_for_status()
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM anki_card_revision").fetchone()[0],0)
        info,files=self.export()
        self.assertEqual((info["counts"]["cards"],info["counts"]["anki_cards"]),(0,2))
        rows=self.rows(files)
        self.assertNotEqual(rows[0][0],rows[1][0])
        self.assertRegex(rows[0][0],"^sv-[0-9a-f]{32}$")
        self.assertEqual(rows[0][1:3],[QUESTION.replace("\t","&#9;").replace("\r\n","<br>").replace("<script>&","&lt;script&gt;&amp;"),
                                       ANSWER.replace("\n","<br>").replace("[","&#91;")])
        with zipfile.ZipFile(io.BytesIO(files["anki/StudyVault.apkg"])) as deck:
            self.assertEqual(deck.namelist(),["collection.anki2","media"])
            self.assertEqual(json.loads(deck.read("media")),{})
            database=self.directory/"verify.anki2"
            database.write_bytes(deck.read("collection.anki2"))
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual([[*fields.split("\x1f"),guid] for fields,guid in db.execute("SELECT flds,guid FROM notes ORDER BY id")],rows)
            self.assertEqual(db.execute("SELECT count(*) FROM cards").fetchone()[0],2)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM anki_card_revision").fetchone()[0],2)
        self.assertNotIn("review.md",files)
        self.assertNotIn("单独笔记",files["messages/m-1.md"].decode())
        self.assertEqual(self.export()[0]["fingerprint"],info["fingerprint"])

    def test_restoration_id_reuse_different_folders_and_edit_revision(self):
        before,first=self.export()
        keys=[line[0] for line in self.rows(first)]
        backup=self.client.get("/api/backup").content
        with app.connect() as db:
            other=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'复习清单','second')").lastrowid
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,1)",(other,))
        self.assertEqual(self.rows(self.export(f"/api/study-packets/{other}")[1])[0][0],keys[0])
        with app.connect() as db:
            rid=db.execute("SELECT review_card_id FROM review_card WHERE owner_id=1 AND message_id=2").fetchone()[0]
            original=db.execute("SELECT modified FROM anki_card_revision WHERE review_card_id=?",(rid,)).fetchone()[0]
            db.execute("UPDATE review_card SET question='修订问题' WHERE review_card_id=?",(rid,))
            db.execute("UPDATE review_card SET answer='修订答案' WHERE review_card_id=?",(rid,))
            db.execute("UPDATE review_card SET due_at='2030-12-01' WHERE review_card_id=?",(rid,))
            updated=db.execute("SELECT modified FROM anki_card_revision WHERE review_card_id=?",(rid,)).fetchone()[0]
            self.assertGreaterEqual(updated,original+2)
        self.assertEqual(self.client.post(self.base+"/download",json={"anki":True,"expected":before["fingerprint"]}).status_code,409)
        self.assertEqual(self.rows(self.export()[1])[1][:3],[keys[1],"修订问题","修订答案"])
        with app.connect() as db:
            db.execute("DELETE FROM review_card WHERE review_card_id=?",(rid,))
            db.execute("INSERT INTO review_card(review_card_id,owner_id,message_id,question,answer,due_at) VALUES(?,1,2,?,?,'2099-01-01')",(rid,QUESTION,ANSWER))
        self.assertNotEqual(self.rows(self.export()[1])[1][0],keys[1])
        token=self.client.post("/api/backup/preview",files={"file":("original.db",backup)}).json()["token"]
        self.client.post("/api/backup/restore",json={"token":token}).raise_for_status()
        self.assertEqual(self.export()[0]["fingerprint"],before["fingerprint"])
        with app.connect() as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_empty_or_foreign_folder_never_allocates_card_identity(self):
        with app.connect() as db:
            peer=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(2,'外部专题','other')").lastrowid
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,1)",(peer,))
            db.execute("DELETE FROM review_card WHERE owner_id=1")
        self.assertEqual(self.client.post(f"/api/study-packets/{peer}/preview",json={"anki":True}).status_code,404)
        info,files=self.export()
        self.assertEqual(info["counts"]["anki_cards"],0)
        self.assertFalse(any(name.startswith("anki/") for name in files))
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM anki_card_revision").fetchone()[0],0)

    def test_interrupted_deck_build_releases_private_collection_and_stops_after_one_note(self):
        event=threading.Event()
        observed,notes=[],[]
        real_directory=study_packet.tempfile.TemporaryDirectory
        real_write=study_packet.anki_packet.genanki.Note.write_to_db
        def directory(*args,**kwargs):
            result=real_directory(*args,**kwargs)
            observed.append(Path(result.name))
            return result
        def interrupted(note,*args):
            real_write(note,*args)
            notes.append(note.guid)
            event.set()
        with patch.object(study_packet.tempfile,"TemporaryDirectory",directory), \
                patch.object(study_packet.anki_packet.genanki.Note,"write_to_db",interrupted), \
                self.assertRaises(HTTPException) as stopped:
            with study_packet.packet_snapshot(app,event,self.folder) as db:
                study_packet.collect(db,1,self.folder,study_packet.PacketOptions(anki=True),stopped=event)
        self.assertEqual((stopped.exception.status_code,len(notes),len(observed)),(499,1,1))
        self.assertFalse(observed[0].exists())
        self.assertEqual(self.export()[0]["counts"]["anki_cards"],2)
