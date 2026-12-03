import io
import re
import zipfile

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class StudyPacketTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.folder=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'专题 [一]','fixture')").lastrowid
            self.mid,self.unselected=[r[0] for r in db.execute("SELECT message_id FROM message ORDER BY message_id LIMIT 2")]
            db.execute("UPDATE message SET content='未收藏的相邻消息' WHERE message_id=?",(self.unselected,))
            db.execute("UPDATE message SET content='收藏的原文\n---\n# 公式' WHERE message_id=?",(self.mid,))
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)",(self.folder,self.mid))
            db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,1,'NOTE','我的附注')",(self.mid,))
            db.execute("INSERT INTO review_card(message_id,owner_id,question,answer,due_at) VALUES(?,1,'练习题干','练习答案','2099-01-01')",(self.mid,))
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','其他成员')")
            db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,2,'NOTE','其他成员私有批注')",(self.mid,))
        self.base=f'/api/study-packets/{self.folder}'

    def download(self,options):
        preview=self.client.post(self.base+'/preview',json=options)
        preview.raise_for_status()
        digest=preview.json()['fingerprint']
        response=self.client.post(self.base+'/download',json=dict(options,expected=digest))
        response.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            self.assertIsNone(z.testzip())
            return {name:z.read(name).decode() for name in z.namelist()},preview.json()

    def test_only_selected_messages_and_chosen_personal_records(self):
        plain,_=self.download({})
        self.assertEqual(set(plain),{'index.md',f'messages/m-{self.mid}.md'})
        contents=''.join(plain.values())
        for excluded in ['未收藏的相邻消息','我的附注','练习答案','其他成员私有批注']:
            self.assertNotIn(excluded,contents)
        full,info=self.download(dict(notes=True,cards=True,sources=True))
        self.assertEqual((info['counts']['notes'],info['counts']['cards']),(1,1))
        self.assertIn('review.md',full)
        self.assertIn('我的附注',full[f'messages/m-{self.mid}.md'])
        self.assertNotIn('其他成员私有批注',''.join(full.values()))
        self.assertIn('收藏的原文\n> ---\n> # 公式',full[f'messages/m-{self.mid}.md'])
        for target in re.findall(r'\]\(([^)]+)\)',full['index.md']):
            self.assertIn(target,full)

    def test_detects_changes_after_preview_without_leaking_another_folder(self):
        digest=self.client.post(self.base+'/preview',json={'notes':True}).json()['fingerprint']
        with app.connect() as db:
            db.execute("UPDATE annotation SET content='已修改' WHERE author_id=1")
            other=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(2,'另一专题','peer')").lastrowid
        self.assertEqual(self.client.post(self.base+'/download',json={'notes':True,'expected':digest}).status_code,409)
        self.assertEqual(self.client.post(f'/api/study-packets/{other}/preview',json={}).status_code,404)
