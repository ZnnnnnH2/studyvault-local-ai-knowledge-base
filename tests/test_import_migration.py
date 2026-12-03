"""Synthetic fixtures reproduce the documented original column layout without using a personal database."""
import re
import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


CORE = ("app_role","app_user","course","knowledge_point","conversation_source","import_job","conversation",
        "conversation_annotation","message","tag","conversation_tag","conversation_point","annotation","review_card","audit_log","review_log")


def legacy_copy(current_db, destination, old_fts=True):
    with closing(sqlite3.connect(current_db)) as source, closing(sqlite3.connect(destination)) as old:
        with old:
            for table in CORE:
                sql = source.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
                later = {name for name,_ in app.MIGRATION_COLUMNS.get(table,[])}
                definition = "\n".join(line for line in sql.splitlines() if not any(re.match(r"^\s*"+key+r"\s",line) for key in later))
                old.execute(re.sub(r",\s*\)$","\n)",definition))
                columns = ",".join(r[1] for r in old.execute(f"PRAGMA table_info({table})"))
                rows = source.execute(f"SELECT {columns} FROM {table}")
                placeholders = ",".join("?" for _ in rows.description)
                old.executemany(f"INSERT INTO {table}({columns}) VALUES({placeholders})",rows)
            if old_fts:
                old.execute("CREATE VIRTUAL TABLE message_fts USING fts5(content,conversation_id UNINDEXED,message_id UNINDEXED)")
                old.execute("INSERT INTO message_fts(rowid,content,conversation_id,message_id) SELECT message_id,content,conversation_id,message_id FROM message")
            assert old.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not old.execute("PRAGMA foreign_key_check").fetchall()


class ImportMigrationTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))

    def test_previous_view_definition_uses_current_schema_without_reusing_batch_numbers(self):
        path = self.directory / "earlier-view.sqlite3"
        path.write_bytes(self.client.get("/api/backup").content)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP VIEW archived_conversation")
            db.execute("""CREATE VIEW archived_conversation AS SELECT i.conversation_id FROM import_item i
                JOIN import_batch b USING(batch_id) GROUP BY i.conversation_id HAVING MIN(b.archived)=1""")
            db.execute("UPDATE sqlite_sequence SET seq=500 WHERE name='import_batch'")
        preview = self.client.post("/api/backup/preview",files={"file":(path.name,path.read_bytes())})
        self.assertEqual(preview.status_code,200,preview.text)
        restored = self.client.post("/api/backup/restore",json={"token":preview.json()["token"]})
        self.assertEqual(restored.status_code,200,restored.text)
        with app.connect() as db:
            view = db.execute("SELECT sql FROM sqlite_master WHERE name='archived_conversation'").fetchone()[0]
            self.assertIn("MAX(1 - b.archived)",view)
            self.assertEqual(db.execute("SELECT seq FROM sqlite_sequence WHERE name='import_batch'").fetchone()[0],500)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_old_backup_reconstructs_fts_batches_card_id_and_review_history(self):
        with app.connect() as db:
            mid = db.execute("SELECT min(message_id) FROM message").fetchone()[0]
        annotation = self.client.post("/api/annotations",json={"message_id":mid,"annotation_type":"QUESTION","content":"旧库疑问"}).json()
        card = self.client.post(f"/api/mistakes/{annotation['annotation_id']}/card",json={}).json()
        card_id = card["review_card_id"]
        self.client.post(f"/api/reviews/{card_id}/complete?grade=wrong").raise_for_status()
        path = self.directory / "prior-release.sqlite3"
        legacy_copy(app.DB_PATH, path)
        preview = self.client.post("/api/backup/preview",files={"file":("legacy.sqlite3",path.read_bytes())})
        self.assertEqual(preview.status_code,200,preview.text)
        confirmed = self.client.post("/api/backup/restore",json={"token":preview.json()["token"]})
        self.assertEqual(confirmed.status_code,200,confirmed.text)
        trace = self.client.get(f"/api/history/cards/{card_id}").json()
        self.assertEqual(trace["message_id"],mid)
        self.assertIsNone(trace["annotation_id"])  # The old layout did not identify the originating note.
        self.assertEqual(trace["origins"][0]["file_name"],self.manifest.name)
        self.assertEqual(self.client.get("/api/history/batches").json()["total"],2)
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT lapse_count FROM review_card WHERE review_card_id=?",(card_id,)).fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message_fts_docsize").fetchone()[0],4)
            self.assertEqual(db.execute("SELECT source FROM conversation_annotation LIMIT 1").fetchone()[0],"MANUAL")
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
