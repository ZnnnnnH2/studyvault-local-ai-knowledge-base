from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class DatabaseLabTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        self.base='/api/db-lab'

    def test_real_relations_show_constraints_and_owned_counts(self):
        entries=self.client.get(self.base+'/tables').json()
        for entry in entries:
            probe=self.client.get(self.base+'/tables/'+entry['name'])
            self.assertEqual(probe.status_code,200,entry)
            self.assertTrue(probe.json()['columns'])
        relation=self.client.get(self.base+'/tables/annotation_point').json()
        self.assertEqual({k['target_field'] for k in relation['foreign_keys']},{'annotation_id','point_id'})
        self.assertEqual([(r['name'],r['pk']) for r in relation['columns'] if r['pk']],
                         [('annotation_id',1),('point_id',2)])
        self.assertEqual(self.client.get(self.base+'/tables/sqlite_master').status_code,404)
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','测试成员')")
            db.execute("UPDATE conversation SET owner_id=2 WHERE conversation_id=(SELECT MIN(conversation_id) FROM conversation)")
        self.assertEqual(self.client.get(self.base+'/tables/conversation').json()['row_count'],1)
        self.assertEqual(self.client.get(self.base+'/tables/message').json()['row_count'],2)

    def test_index_experiment_preserves_ordered_results_and_measures_vm(self):
        for name in ('due','history'):
            for breadth in ('narrow','wide'):
                r=self.client.post(self.base+'/index',json={'scenario':name,'rows':2000,'breadth':breadth}).json()
                self.assertTrue(r['same_results'])
                self.assertGreater(r['indexed']['rows'],0)
                self.assertEqual(r['baseline']['example'],r['indexed']['example'])
                self.assertLess(r['indexed']['steps'],r['baseline']['steps'])
                self.assertGreater(r['baseline']['median_ms'],0)
                self.assertTrue(r['indexed']['plan'])
        self.assertEqual(self.client.post(self.base+'/index',json={'rows':100000000}).status_code,422)

    def test_two_connections_commit_or_roll_back_both_changes(self):
        before=self.table_counts()
        for choice,expected in [('commit',{'due_day':8,'logs':1}),('rollback',{'due_day':1,'logs':0})]:
            result=self.client.post(self.base+'/transaction',json={'outcome':choice}).json()['events']
            self.assertEqual(result[1]['writer'],{'due_day':8,'logs':0})
            self.assertTrue(all(e['reader']=={'due_day':1,'logs':0} for e in result[:-1]))
            self.assertEqual(result[-1]['reader'],expected)
            self.assertEqual(result[-1]['writer'],expected)
        self.assertEqual(self.table_counts(),before)
