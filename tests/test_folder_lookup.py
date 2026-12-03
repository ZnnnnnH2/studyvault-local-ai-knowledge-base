"""Search within the actual collected messages without losing source boundaries."""
from concurrent.futures import ThreadPoolExecutor
import random
import re
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
import knowledge
from folder_messages import Literal, fold_width
from support import write_bundle
from test_workflows import DatabaseTest


class FolderLookupTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app.app))

    def create_folder(self, name):
        r=self.client.post("/api/knowledge/folders", json={"name": name})
        r.raise_for_status()
        return r.json()["folder_id"]

    def read(self, fid, **params):
        r=self.client.get(f"/api/knowledge/folders/{fid}", params=params)
        r.raise_for_status()
        return r.json()

    def test_bundled_course_review_finds_full_text_beyond_original_excerpt(self):
        app.restore_bundled()
        fid=self.create_folder("数据库与操作系统期末")
        with app.connect() as db:
            db.execute("""INSERT INTO topic_folder_message(folder_id,message_id)
                SELECT ?,m.message_id FROM message m JOIN conversation c USING(conversation_id) JOIN course co USING(course_id)
                WHERE co.course_code IN ('DB','OS') AND m.speaker='assistant'""",(fid,))
            hit=db.execute("""SELECT m.message_id,instr(m.content,'ICP 条件下推') pos FROM message m
                JOIN topic_folder_message fm USING(message_id) WHERE fm.folder_id=? AND pos>0""", (fid,)).fetchone()
        self.assertEqual(hit["pos"],434)
        original=self.read(fid, limit=12, offset=8*12)
        unchanged=next(r for r in original["items"] if r["message_id"]==hit["message_id"])
        self.assertNotIn("ICP 条件下推", unchanged["excerpt"])
        data=self.read(fid,q="icp 条件下推",limit=12)
        self.assertEqual((data["all_count"],data["total"],len(data["courses"])),(178,1,2))
        row=data["items"][0]
        self.assertEqual(row["message_id"],hit["message_id"])
        self.assertEqual(row["content_hit"]["match"],"ICP 条件下推")
        self.assertEqual(row["content_hit"]["start"],433)
        self.assertTrue(row["content_hit"]["leading_cut"])
        self.assertIsNone(row["title_hit"])
        self.assertIn("ICP 条件下推", row["excerpt"])
        os=next(c for c in data["courses"] if c["course_name"]=="操作系统")
        self.assertEqual(self.read(fid,q="icp 条件下推",course_id=os["course_id"])["total"],0)
        self.assertEqual(self.read(fid,course_id=os["course_id"])["total"],os["message_count"])

    def test_literal_marking_with_unicode_punctuation_and_owner_scope(self):
        app.restore_bundled(*write_bundle(self.directory,4))
        fid=self.create_folder("真实收藏")
        other=self.create_folder("其他夹")
        with app.connect() as db:
            mids=[r[0] for r in db.execute("SELECT MIN(message_id) FROM message GROUP BY conversation_id ORDER BY conversation_id")]
            db.execute("UPDATE conversation SET title='％＿ 引号与标题' WHERE conversation_id=1")
            db.execute("UPDATE message SET content=? WHERE message_id=?",("🧭"*450+" <证据> ＳＱＬ＿100％ '尖括号'",mids[0]))
            db.execute("UPDATE conversation SET title='另外一条' WHERE conversation_id=2")
            db.execute("UPDATE message SET content='仅在其他夹' WHERE message_id=?", (mids[2],))
            db.executemany("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)",
                           [(fid,mids[0]),(fid,mids[1]),(other,mids[0]),(other,mids[2]),(fid,mids[3])])
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(10,1,'window10','另一同学')")
            db.execute("UPDATE conversation SET owner_id=10 WHERE conversation_id=4")
            private=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(10,'私人','私人')").lastrowid
        self.assertEqual(self.client.get(f"/api/knowledge/folders/{private}").status_code,404)
        self.assertEqual(self.read(fid)["all_count"],2)
        self.assertEqual(self.read(fid,q="仅在其他夹")["total"],0)
        self.assertEqual(self.read(other,q="仅在其他夹")["total"],1)
        title=self.read(fid,q="%_")["items"][0]
        self.assertEqual(title["title_hit"]["match"],"％＿")
        self.assertIsNone(title["content_hit"])
        body=self.read(fid,q="sql_100%")["items"][0]["content_hit"]
        self.assertEqual(body["match"],"ＳＱＬ＿100％")
        self.assertEqual(body["end"]-body["start"],len("ＳＱＬ＿100％"))
        self.assertIn("<证据>",body["before"])
        self.assertIn("尖括号",body["after"])
        self.assertTrue(body["leading_cut"])
        dual=self.read(fid,q="%")["items"][0]
        self.assertEqual(dual["title_hit"]["match"],dual["content_hit"]["match"])
        self.assertEqual(self.read(fid,q="  ")["total"],2)
        with app.connect() as db:
            db.execute("UPDATE import_batch SET archived=1")
        self.assertTrue(self.read(fid,q="sql_100%")["items"][0]["archived"])
        self.assertEqual(self.client.get(f"/api/knowledge/folders/{fid}",params={"q":"甲"*161}).status_code,422)

    def test_last_page_clamps_after_other_window_removes_membership_while_reading(self):
        app.restore_bundled(*write_bundle(self.directory,15))
        fid=self.create_folder("期末练习")
        with app.connect() as db:
            db.execute("UPDATE message SET content='共同练习题'")
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) SELECT ?,MIN(message_id) FROM message GROUP BY conversation_id", (fid,))
        page=self.read(fid,limit=12,offset=12,q="练习")
        self.assertEqual((page["total"],len(page["items"])),(15,3))
        entered,release=Event(),Event()
        original=knowledge.read_folder_messages
        def hold(*args):
            if not entered.is_set():
                entered.set()
                if not release.wait(7):
                    raise TimeoutError("专题读取未释放")
            return original(*args)
        def remove():
            for row in page["items"]:
                self.client.delete(f"/api/knowledge/folders/{fid}/messages/{row['message_id']}").raise_for_status()
        with patch.object(knowledge,"read_folder_messages",side_effect=hold),ThreadPoolExecutor(max_workers=2) as pool:
            pending=pool.submit(self.read,fid,limit=12,offset=12,q="练习")
            try:
                self.assertTrue(entered.wait(3))
                pool.submit(remove).result(timeout=4)
            finally:
                release.set()
            result=pending.result(timeout=5)
        self.assertEqual((result["offset"],result["total"],len(result["items"])),(0,12,12))
        with app.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message").fetchone()[0],30)

    def test_selective_width_conversion_matches_full_conversion_for_literal_spans(self):
        pairs=[("K","前缀Ｋ"),("ı","ＡＩ"),("ſ","前Ｓ"),("İ","ｉ"),("icp","ＩＣＰ and ICP"),("锁","💡读锁")]
        rng=random.Random(3239)
        alphabet="ABCabc123ＫＩｓ。． %％ _＿(（）)甲乙🧭Kıſİ"
        for _ in range(1200):
            body="".join(rng.choices(alphabet,k=25))
            i=rng.randrange(len(body))
            pairs.append((fold_width(body[i:i+rng.randint(1,4)]),body))
        for q,body in pairs:
            direct=re.search(re.escape(fold_width(q)),fold_width(body),re.IGNORECASE)
            self.assertEqual(Literal(q).span(body), direct.span() if direct else None, (q,body))
