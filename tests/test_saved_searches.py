import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from fastapi.testclient import TestClient

import app
from support import write_bundle
from test_workflows import DatabaseTest


class SavedSearchTest(DatabaseTest):
    path='/api/knowledge/saved-searches'

    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.course,self.source,self.point=db.execute("""SELECT c.course_id,c.source_id,p.point_id FROM conversation c
                         JOIN conversation_point p USING(conversation_id) LIMIT 1""").fetchone()

    def create(self,name,**criteria):
        result=self.client.post(self.path,json={'name':name,'criteria':criteria})
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def item(self,row):
        return self.path+'/'+row['search_id']

    def results(self,definition):
        criteria=definition['criteria']
        params={k:v for k,v in criteria.items() if k!='search_mode' and v not in (None,'',False)}
        url='/api/knowledge/search' if criteria['q'] and criteria['search_mode']=='hybrid' else '/api/conversations'
        response=self.client.get(url,params=params)
        response.raise_for_status()
        return response.json()

    def test_criteria_requery_added_archived_and_reclassified_records(self):
        row=self.create('期末待查',q='孤儿记录',search_mode='hybrid',course_id=self.course,source_id=self.source,
                        point_id=self.point,review_status='none')
        self.assertFalse(row['missing'])
        self.assertEqual(self.results(row)['total'],2)
        app.restore_bundled(*write_bundle(self.directory/'one-more',3))
        latest=self.client.get(self.item(row)).json()
        self.assertEqual(self.results(latest)['total'],3)
        self.assertEqual(latest['criteria'],row['criteria'])
        with app.connect() as db:
            db.execute('DELETE FROM conversation_point WHERE conversation_id=(SELECT MAX(conversation_id) FROM conversation)')
        self.assertEqual(self.results(row)['total'],2)
        with app.connect() as db:
            db.execute('UPDATE import_batch SET archived=1')
        self.assertEqual(self.results(row)['total'],0)
        self.assertEqual(self.client.get(self.item(row)).json()['name'],'期末待查')

    def test_filter_validation_unicode_uniqueness_and_owner_isolation(self):
        row=self.create(' ＤＢ  期末 ',favorites_only=True,annotation_status='open')
        duplicate=self.client.post(self.path,json={'name':'db 期末','criteria':{}})
        self.assertEqual(duplicate.status_code,409)
        self.assertEqual(row['name'],'DB 期末')
        for invalid,code in [({'offset':40},422),({'review_status':'invalid'},422),({'course_id':123456},409),
                             ({'search_mode':'hybrid','q':'x'*301},400),({'search_mode':'hybrid','q':'  '},400)]:
            response=self.client.post(self.path,json={'name':'检查无效条件','criteria':invalid})
            self.assertEqual(response.status_code,code,response.text)
        with app.connect() as db:
            other=db.execute("SELECT course_id FROM course WHERE course_id!=? LIMIT 1",(self.course,)).fetchone()[0]
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(5,1,'reader5','读者')")
            db.execute("UPDATE saved_library_search SET owner_id=5 WHERE search_id=?",(row['search_id'],))
        self.assertEqual(self.client.post(self.path,json={'name':'不兼容','criteria':{'course_id':other,'point_id':self.point}}).status_code,400)
        self.assertEqual(self.client.get(self.path).json()['total'],0)
        self.assertEqual(self.client.get(self.item(row)).status_code,404)
        self.assertEqual(self.client.patch(self.item(row),json={'name':'改名','version':1}).status_code,404)
        self.assertEqual(self.client.delete(self.item(row),params={'version':1}).status_code,404)

    def test_concurrent_edits_stale_delete_and_conversations_preserved(self):
        row=self.create('原检索',q='外键')
        url=self.item(row)
        def rename(name):
            return self.client.patch(url,json={'name':name,'version':1})
        with ThreadPoolExecutor(2) as workers:
            responses=list(workers.map(rename,['A','B']))
        self.assertEqual(sorted(r.status_code for r in responses),[200,409])
        new=next(r.json() for r in responses if r.status_code==200)
        unchanged=self.client.patch(url,json={'name':new['name'],'version':new['version']}).json()
        self.assertEqual(new['version'],unchanged['version'])
        self.assertEqual(self.client.delete(url,params={'version':1}).status_code,409)
        self.client.delete(url,params={'version':new['version']}).raise_for_status()
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(self.client.get('/api/conversations').json()['total'],2)

    def test_point_merge_retargets_and_deleted_reference_remains_visible(self):
        response=self.client.post('/api/knowledge-points',json={'point_name':'新归类','course_id':self.course,'allow_similar':True})
        response.raise_for_status()
        target=response.json()['point_id']
        row=self.create('关注知识点',point_id=self.point)
        merged=self.client.post(f'/api/knowledge-points/{target}/merge',json={'source_point_id':self.point})
        merged.raise_for_status()
        moved=self.client.get(self.item(row)).json()
        self.assertEqual((moved['criteria']['point_id'],moved['labels']['point'],moved['version']),(target,'新归类',2))
        with app.connect() as db:
            db.execute('DELETE FROM knowledge_point WHERE point_id=?',(target,))
        missing=self.client.get(self.item(row)).json()
        self.assertEqual(missing['missing'],['point'])
        self.assertEqual(missing['labels']['point'],'新归类')
        fixed=self.client.patch(self.item(row),json={'version':missing['version'],'criteria':{'q':'外键'}}).json()
        self.assertEqual((fixed['missing'],fixed['labels']['point']),([],None))

    def test_tag_and_point_intersection_owner_visibility_and_merge(self):
        with app.connect() as db:
            tag=db.execute("INSERT INTO tag(owner_id,tag_name) VALUES(1,'本次考试')").lastrowid
            target=db.execute("INSERT INTO tag(owner_id,tag_name) VALUES(1,'重点章节')").lastrowid
            cid=db.execute("SELECT min(conversation_id) FROM conversation").fetchone()[0]
            db.execute("INSERT INTO conversation_tag VALUES(?,?)",(cid,tag))
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(7,1,'reader7','读者七')")
            foreign=db.execute("INSERT INTO tag(owner_id,tag_name) VALUES(7,'私有标签')").lastrowid
        self.assertEqual(self.client.get(f'/api/tags/{foreign}').status_code,404)
        self.assertEqual(self.client.post(self.path,json={'name':'引用他人','criteria':{'tag_id':foreign}}).status_code,409)
        for mode,q in [('keyword','外键'),('hybrid','孤儿记录')]:
            row=self.create(mode,point_id=self.point,tag_id=tag,search_mode=mode,q=q)
            self.assertEqual([r['conversation_id'] for r in self.results(row)['items']],[cid])
        self.client.post(f'/api/tags/{target}/merge',json={'source_tag_id':tag}).raise_for_status()
        moved=self.client.get(self.item(row)).json()
        self.assertEqual((moved['criteria']['tag_id'],moved['labels']['tag'],moved['version']),(target,'重点章节',2))
        with app.connect() as db:
            db.execute("DELETE FROM conversation_point WHERE conversation_id=?",(cid,))
        self.assertEqual(self.results(moved)['total'],0)

    def test_literal_name_filter_and_stable_sort_pages(self):
        for name in ['%_局部','C','A','B']: self.create(name)
        first=self.client.get(self.path,params={'sort':'name','limit':2}).json()
        second=self.client.get(self.path,params={'sort':'name','limit':2,'offset':2}).json()
        self.assertEqual([i['name'] for i in first['items']+second['items']],['%_局部','A','B','C'])
        self.assertEqual(self.client.get(self.path,params={'q':'%_'}).json()['total'],1)
        last_id=second['items'][-1]['search_id']
        found=self.client.get(self.path,params={'sort':'name','limit':2,'anchor':last_id}).json()
        self.assertTrue(found['anchor_found'])
        self.assertEqual(found['offset'],2)
        self.assertEqual(found['items'],second['items'])
        self.assertFalse(self.client.get(self.path,params={'q':'%_','anchor':last_id}).json()['anchor_found'])

    def test_current_and_legacy_sqlite_backup_roundtrip(self):
        row=self.create('随库恢复',q='外键',favorites_only=True)
        snapshot=self.client.get('/api/backup').content
        def restore(payload):
            preview=self.client.post('/api/backup/preview',files={'file':('资料.db',payload)})
            preview.raise_for_status()
            self.client.post('/api/backup/restore',json={'token':preview.json()['token'],'confirm':True}).raise_for_status()
        self.client.delete(self.item(row),params={'version':1}).raise_for_status()
        restore(snapshot)
        self.assertEqual(self.client.get(self.item(row)).json()['criteria'],row['criteria'])
        legacy=self.directory/'legacy.sqlite3'
        legacy.write_bytes(snapshot)
        with closing(sqlite3.connect(legacy)) as db:
            db.execute('ALTER TABLE saved_library_search DROP COLUMN tag_label')
            db.execute('ALTER TABLE saved_library_search DROP COLUMN tag_id')
            db.commit()
        restore(legacy.read_bytes())
        restored=self.client.get(self.item(row)).json()
        self.assertIsNone(restored['criteria']['tag_id'])
        self.assertEqual(restored['criteria']['q'],'外键')
        with closing(sqlite3.connect(legacy)) as db:
            db.execute('DROP TABLE saved_library_search')
            db.commit()
        restore(legacy.read_bytes())
        self.assertEqual(self.client.get(self.path).json()['total'],0)
        self.assertEqual(self.client.get('/api/conversations').json()['total'],2)
        self.assertTrue(self.create('旧备份上保存',q='SQL')['search_id'])
