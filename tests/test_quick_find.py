from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class QuickFindTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.cid, self.mid = db.execute(
                "SELECT conversation_id,message_id FROM message ORDER BY message_id LIMIT 1").fetchone()
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','同组同学')")
            db.execute("INSERT INTO conversation_state(owner_id,conversation_id,last_message_id,last_opened_at) VALUES(1,?,?,'2026-01-01')",(self.cid,self.mid))
            db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,1,'NOTE','通配 %_ 外键')",(self.mid,))
            db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,2,'NOTE','同组同学私有外键笔记')",(self.mid,))
            db.executemany("INSERT INTO study_material(owner_id,title,content) VALUES(1,?,?)",
                           [(f'第{i}份讲义','参照完整性练习') for i in range(16)])
            db.execute("INSERT INTO study_material(owner_id,title,content) VALUES(2,'私有资料','参照完整性练习')")

    def records(self, **params):
        response = self.client.get('/api/library/find', params=params)
        response.raise_for_status()
        return response.json()

    def test_literal_matching_grouping_and_pagination(self):
        found = self.records(q='参照完整性')
        self.assertIn('material',found['more'])
        self.assertEqual(sum(row['kind']=='material' for row in found['items']),3)
        material = dict(q='参照完整性',kind='material')
        one, two = self.records(**material),self.records(**material,offset=12)
        ids = [row['id'] for row in one['items']+two['items']]
        self.assertEqual((len(one['items']),len(two['items']),len(set(ids))),(12,4,16))
        self.assertEqual(two['more'],[])
        self.assertTrue(all(row['kind']=='conversation' for row in self.records(q='SQL 外键学习')['items']))
        literal = self.records(q='%_')['items']
        self.assertEqual([(r['kind'],r['message_id']) for r in literal],[('annotation',self.mid)])
        self.assertEqual(self.records(q='同组同学')['items'],[])

    def test_recent_and_archived_are_consistent_for_linked_records(self):
        self.assertEqual(self.records()['items'][0]['message_id'],self.mid)
        with app.connect() as db:
            db.execute("UPDATE import_batch SET archived=1")
        self.assertEqual(self.records()['items'],[])
        self.assertEqual(self.records(q='外键')['items'],[])
        self.assertEqual(len(self.records(include_archived=True)['items']),1)
        self.assertTrue(self.records(q='外键',include_archived=True)['items'])
        self.assertEqual(len(self.records(q='参照完整性',kind='material')['items']),12)
