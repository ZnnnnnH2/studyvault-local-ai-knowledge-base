"""Knowledge organization regressions, including links on existing messages and multi-point deduplication."""
import time
import math
import struct
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class KnowledgeTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client = self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.cid, self.mid = db.execute("SELECT conversation_id,message_id FROM message ORDER BY message_id LIMIT 1").fetchone()
            self.course = db.execute("SELECT course_id FROM conversation WHERE conversation_id=?", (self.cid,)).fetchone()[0]
            self.primary = db.execute("SELECT point_id FROM effective_conversation_point WHERE conversation_id=?", (self.cid,)).fetchone()[0]
            self.other = db.execute("SELECT course_id FROM course WHERE course_id!=? LIMIT 1", (self.course,)).fetchone()[0]

    def get(self, path, **params):
        response = self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def post(self, path, data):
        response = self.client.post(path, json=data)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def point(self, name, course=None):
        return self.post('/api/knowledge-points', {'point_name': name, 'course_id': course or self.course,
                                                   'allow_similar': True})['point_id']

    def test_all_three_views_share_a_multi_point_note_and_card_without_double_counting(self):
        p1, p2 = self.point("知识点甲"), self.point("知识点乙")
        aid = self.post('/api/annotations', {'message_id': self.mid, 'annotation_type':'QUESTION',
                        'content':'需要核对', 'point_ids':[p1,p2]})['annotation_id']
        card = self.post(f'/api/mistakes/{aid}/card', {})
        self.client.post(f"/api/reviews/{card['review_card_id']}/complete?grade=wrong").raise_for_status()
        mistakes = self.get('/api/mistakes')
        self.assertEqual((mistakes['total'], mistakes['summary']['question'], mistakes['summary']['card']), (2,1,1))
        self.assertEqual({g['point_id'] for g in mistakes['groups']}, {p1,p2})
        gaps = {p['point_id']: p for p in self.get('/api/stats')['gaps']}
        for point in (p1,p2):
            self.assertEqual((gaps[point]['note_count'],gaps[point]['wrong_count']), (1,1))
            vocab = {p['point_id']: p for p in self.get('/api/knowledge-points/suggest', course_id=self.course)['items']}
            self.assertEqual(vocab[point]['conversation_count'],gaps[point]['conversations'])
            self.assertEqual(self.get(f'/api/knowledge-points/{point}/notes')['total'],1)
        self.assertEqual(self.get(f'/api/knowledge-points/{self.primary}/notes')['total'],0)
        self.client.patch(f'/api/annotations/{aid}',json={'point_ids':[]}).raise_for_status()
        self.assertEqual(self.get(f'/api/knowledge-points/{self.primary}/notes')['total'],1)
        self.assertEqual([g['point_id'] for g in self.get('/api/mistakes')['groups']], [self.primary])

    def test_hybrid_retrieves_paraphrase_with_message_evidence_and_filters(self):
        data=self.get('/api/knowledge/search', q='孤儿记录', course_id=self.course, limit=1)
        self.assertEqual((data['total'], len(data['items'])), (2,1))
        first=data['items'][0]
        self.assertIsNotNone(first['matched_message_id'])
        self.assertEqual(first['rank'],1)
        explanation=first['ranking_evidence']
        self.assertEqual(explanation['source'],'title')
        self.assertIn({'query':'孤儿记录','hit':'外键'},explanation['concepts'])
        self.assertIn('外键',explanation['excerpt'])
        self.assertAlmostEqual(first['score'],sum(explanation['contributions'].values()),places=3)
        self.assertEqual(self.get('/api/knowledge/search',q='孤儿记录',offset=1)['items'][0]['rank'],2)
        self.assertTrue(any('相关概念' in s for s in first['matched_by']))
        self.assertNotEqual(first['conversation_id'], self.get('/api/knowledge/search',q='孤儿记录',offset=1)['items'][0]['conversation_id'])
        self.assertEqual(self.get('/api/knowledge/search', q='孤儿记录', course_id=self.other)['total'],0)
        self.assertEqual(self.get('/api/knowledge/search', q='孤儿记录', favorites_only=True)['total'],0)
        self.assertEqual(self.get('/api/knowledge/search', q='xxzzyy_no_known_term')['total'],0)
        exact=self.get('/api/knowledge/search',q='什么是外键')['items'][0]
        self.assertIn('什么是外键',exact['match_snippet'])

    def test_unseen_chinese_query_words_do_not_drown_out_distinctive_corpus_evidence(self):
        with app.connect() as db:
            db.execute("UPDATE message SET content='站点记录松鼠的活动频率' WHERE message_id=?", (self.mid,))
        result=self.get('/api/knowledge/search',q='山林小小动物观察松鼠踪迹又如何')
        self.assertEqual([r['matched_message_id'] for r in result['items']], [self.mid])

    def test_missing_technical_name_keeps_broad_concepts_in_filtered_secondary_results(self):
        direct = self.get('/api/knowledge/search', q='CirrusDB 外键')
        self.assertEqual((direct['total'], direct['weak_total'], direct['unseen_identifiers']), (0, 2, ['cirrusdb']))
        first = self.get('/api/knowledge/search', q='CirrusDB 外键', evidence='weak', limit=1)
        second = self.get('/api/knowledge/search', q='CirrusDB 外键', evidence='weak', limit=1, offset=1)
        self.assertEqual([first['items'][0]['rank'], second['items'][0]['rank']], [1, 2])
        self.assertNotEqual(first['items'][0]['conversation_id'], second['items'][0]['conversation_id'])
        self.assertEqual(self.get('/api/knowledge/search', q='CirrusDB 外键', evidence='weak', favorites_only=True)['total'], 0)
        mapped = self.get('/api/knowledge/search', q='FOREIGN KEY')
        self.assertEqual((mapped['total'], mapped['unseen_identifiers']), (2, []))

    def test_same_conversation_cannot_appear_in_both_evidence_lists(self):
        from knowledge_search import MODEL
        with app.connect() as db:
            for mid, cid, seq in db.execute('SELECT message_id,conversation_id,seq_no FROM message').fetchall():
                cosine = .75 if cid == self.cid and seq == 1 else .50
                vector = struct.pack('<ff', cosine, math.sqrt(1 - cosine * cosine))
                db.execute('INSERT INTO message_embedding VALUES(?,?,?)', (mid, MODEL, vector))
        with patch('knowledge_search.embed', return_value=[(1., 0.)]):
            direct = self.get('/api/knowledge/search', q='山间朝雾')
            weak = self.get('/api/knowledge/search', q='山间朝雾', evidence='weak')
        self.assertEqual((direct['total'], direct['weak_total'], weak['total'], weak['direct_total']), (1, 1, 1, 1))
        self.assertEqual(direct['items'][0]['conversation_id'], self.cid)
        self.assertNotEqual(weak['items'][0]['conversation_id'], self.cid)
        self.assertTrue(weak['vector_query_reused'])
        result = direct['items'][0]
        e = result['ranking_evidence']
        self.assertEqual([m['seq_no'] for m in e['supporting_messages']], [1, 2])
        self.assertAlmostEqual(e['contributions']['conversation'], 8 * (.75 + .50) / 2)
        self.assertAlmostEqual(result['score'], sum(e['contributions'].values()), places=3)

    def test_long_excerpt_localizes_normalized_text_and_an_independent_sql_word(self):
        # Compatibility ligatures change offsets; the ASCII identifier at the start is not a standalone match.
        prefix='SQLAlchemy 的示例。'+'ﬃ 的内容。'*250+'摘录定位：'
        with app.connect() as db:
            db.execute("UPDATE message SET content=? WHERE message_id=?",(prefix+'ＳＱＬ 脚本的具体位置。',self.mid))
            db.execute("UPDATE conversation SET title='示例',summary='样例' WHERE conversation_id=?",(self.cid,))
        row=next(r for r in self.get('/api/knowledge/search',q='sql')['items'] if r['conversation_id']==self.cid)
        self.assertEqual(row['matched_message_id'],self.mid)
        self.assertIn('摘录定位：ＳＱＬ',row['match_snippet'])
        self.assertEqual(row['ranking_evidence']['excerpt'],row['match_snippet'])
        self.assertLessEqual(len(row['match_snippet']),142)

    def test_local_vector_checkpoint_resume_and_stale_message_invalidation(self):
        def vectors(texts):
            return [(1.0,0.0) if ('外键' in text or '测试问题' in text) else (0.0,1.0) for text in texts]
        with patch('knowledge_search.embed', side_effect=vectors) as embed:
            first=self.post('/api/knowledge/index',{})
            self.assertEqual((first['indexed'],first['total']), (4,4))
            self.post('/api/knowledge/index',{})
            self.assertEqual(embed.call_count,1)
            hit=self.get('/api/knowledge/search',q='测试问题')
            self.assertEqual(hit['retrieval'],'vector+lexical')
            self.assertIn('本机语义向量',hit['items'][0]['matched_by'])
            with app.connect() as db:
                db.execute("UPDATE message SET content='已修订' WHERE message_id=?",(self.mid,))
            self.assertEqual(self.get('/api/knowledge/index')['indexed'],3)
            partial=self.get('/api/knowledge/search',q='外键')
            self.assertEqual((partial['vector_messages'],partial['scope_messages']),(3,4))
            self.assertEqual(self.post('/api/knowledge/index',{})['indexed'],4)
        from fastapi import HTTPException
        with patch('knowledge_search.embed', side_effect=HTTPException(503,'offline')):
            self.assertTrue(self.get('/api/knowledge/search', q='参照完整性')['model_unavailable'])

    def wait_index(self, status, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.get('/api/knowledge/index')
            if result['job']['status'] == status:
                return result
            time.sleep(.02)
        self.fail(f"等待索引状态 {status} 超时，最后一次返回 {result}")

    def test_background_index_idempotent_pause_resume_and_failure_recovery(self):
        from fastapi import HTTPException
        entered, release = Event(), Event()
        def delayed(texts):
            entered.set()
            if not release.wait(4):
                raise AssertionError("测试等待未释放")
            return [(1.,0.) for _ in texts]
        with patch('knowledge_search.INDEX_BATCH',2), patch('knowledge_search.embed',side_effect=delayed):
            try:
                started = self.post('/api/knowledge/index/start',{})
                self.assertTrue(entered.wait(2))
                again = self.post('/api/knowledge/index/start',{})
                self.assertEqual(started['job']['id'],again['job']['id'])
                paused = self.post('/api/knowledge/index/pause?job_id='+started['job']['id'],{})
                self.assertEqual(paused['job']['status'],'pausing')
            finally:
                release.set()
            self.assertEqual(self.wait_index('paused')['indexed'],2)
        with patch('knowledge_search.embed',side_effect=HTTPException(503,'离线测试')):
            self.post('/api/knowledge/index/start',{})
            failed = self.wait_index('failed')
            self.assertEqual((failed['indexed'],failed['job']['error']),(2,'离线测试'))
        with patch('knowledge_search.embed',side_effect=lambda texts:[(1.,0.) for _ in texts]):
            self.post('/api/knowledge/index/start',{})
            complete = self.wait_index('done')
            self.assertEqual((complete['indexed'], complete['job']['processed']), (4,2))

    def test_paging_reuses_only_verified_vector_scores_and_reads_live_filters(self):
        def vectors(texts):
            return [(0.,1.) if '已换正文' in text else (1.,0.) for text in texts]
        with patch('knowledge_search.embed',side_effect=vectors):
            self.post('/api/knowledge/index',{})
            first = self.get('/api/knowledge/search',q='检索样本')
            next_page = self.get('/api/knowledge/search',q='检索样本',offset=1)
            self.assertFalse(first['vector_query_reused'])
            self.assertEqual((next_page['vector_query_reused'],next_page['vector_scores_reused']), (True,4))
            with app.connect() as db:
                db.execute("UPDATE message SET content='已换正文' WHERE message_id=?",(self.mid,))
            self.post('/api/knowledge/index',{})
            after = self.get('/api/knowledge/search',q='检索样本')
            self.assertEqual(after['vector_scores_reused'],3)
            self.assertEqual(self.get('/api/knowledge/search',q='检索样本',favorites_only=True)['total'],0)
            backup = self.client.get('/api/backup').content
            preview = self.client.post('/api/backup/preview',files={'file':('copy.db',backup)})
            preview.raise_for_status()
            self.post('/api/backup/restore',{'token':preview.json()['token'],'confirm':True})
            self.assertFalse(self.get('/api/knowledge/search',q='检索样本')['vector_query_reused'])

    def test_streaming_search_does_not_block_writes_or_return_pre_restore_results(self):
        import knowledge_search
        entered, release = Event(), Event()
        original_rank = knowledge_search.rank
        backup=self.client.get('/api/backup').content
        preview=self.client.post('/api/backup/preview',files={'file':('snapshot.db',backup)})
        preview.raise_for_status()
        def hold_rank(*args):
            entered.set()
            if not release.wait(7):
                raise RuntimeError("测试中的检索快照未释放")
            return original_rank(*args)
        with patch('knowledge_search.rank',side_effect=hold_rank), ThreadPoolExecutor(max_workers=2) as pool:
            request=pool.submit(self.client.get,'/api/knowledge/search',params={'q':'外键'})
            try:
                self.assertTrue(entered.wait(3))
                write=pool.submit(self.client.post,'/api/knowledge/folders',json={'name':'查询同时仍可收藏'})
                self.assertEqual(write.result(timeout=3).status_code,200)
                stale=pool.submit(self.client.post,'/api/backup/restore',
                                  json={'token':preview.json()['token'],'confirm':True}).result(timeout=3)
                self.assertEqual(stale.status_code,409)
                detail=stale.json()['detail']
                self.assertEqual(detail['code'],'live_backup_changed')
                self.assertIn('topic_folder',detail['preview']['changed_since_preview'])
                restore=pool.submit(self.client.post,'/api/backup/restore',
                                    json={'token':detail['preview']['token'],'confirm':True})
                self.assertEqual(restore.result(timeout=3).status_code,200)
            finally:
                release.set()
            self.assertEqual(request.result(timeout=3).status_code,409)

    def test_restore_cancels_inflight_index_before_vectors_can_touch_restored_database(self):
        import knowledge_search
        backup = self.client.get('/api/backup').content
        preview = self.client.post('/api/backup/preview',files={'file':('fixture.db',backup)})
        preview.raise_for_status()
        entered, release = Event(), Event()
        def delayed(texts):
            entered.set()
            if not release.wait(5):
                raise AssertionError("测试等待未释放")
            return [(1.,0.) for _ in texts]
        with patch('knowledge_search.embed',side_effect=delayed):
            try:
                self.post('/api/knowledge/index/start',{})
                self.assertTrue(entered.wait(2))
                self.post('/api/backup/restore',{'token':preview.json()['token'],'confirm':True})
            finally:
                release.set()
            self.assertTrue(knowledge_search.INDEX_LOCK.acquire(timeout=3))
            knowledge_search.INDEX_LOCK.release()
        restored = self.get('/api/knowledge/index')
        self.assertEqual((restored['indexed'],restored['job']['status']), (0,'idle'))

    def test_course_outline_import_validation_live_relevance_and_idempotent_startup(self):
        chapters=self.get('/api/knowledge/outline')['chapters']
        self.assertEqual([r['chapter_no'] for r in chapters],list(range(12)))
        self.assertEqual(next(r for r in chapters if r['chapter_no']==5)['conversation_count'],2)
        source=self.get(f'/api/knowledge/outline/{self.course}/5/conversations')['items'][0]
        self.assertIn('外键',source['matched_terms'])
        payload={'course_id':self.course,'chapters':[{'chapter_no':5,'title':'自选测试章节','keywords':['稀有测试词']}],
                 'source':'测试目录'}
        self.post('/api/knowledge/outline',payload)
        app.init_db()
        self.assertEqual(self.get(f'/api/knowledge/outline/{self.course}/5/conversations')['total'],0)
        payload['chapters'].extend([{'chapter_no':6,'title':'不应保存'},{'chapter_no':6,'title':'同号'}])
        self.assertEqual(self.client.post('/api/knowledge/outline',json=payload).status_code,400)
        chapters=self.get('/api/knowledge/outline')['chapters']
        self.assertEqual(chapters[5]['title'],'自选测试章节')
        self.assertEqual(chapters[6]['title'],'关系数据理论')
        self.assertEqual(self.get('/api/knowledge/outline',course_id=self.other)['chapters'],[])

    def test_chapter_preview_and_fullwidth_terms_match_the_same_page(self):
        with app.connect() as db:
            db.execute("UPDATE message SET content='ＳＱＬ 的第三范式示例' WHERE message_id=?",(self.mid,))
        self.post('/api/knowledge/outline', {'course_id':self.course,'chapters':[
            {'chapter_no':20,'title':'术语联检','keywords':['第三范式','第三','SQL']}]})
        details=self.get(f'/api/knowledge/outline/{self.course}/20/conversations',limit=1)
        preview=self.get('/api/knowledge/outline',course_id=self.course,chapter_no=20,include_preview=True,limit=1)['preview']
        self.assertEqual((preview['total'],preview['items']),(details['total'],details['items']))
        page=self.get(f'/api/knowledge/outline/{self.course}/20/conversations')['items']
        found=next(item for item in page if item['conversation_id']==self.cid)
        self.assertTrue({'第三范式','第三','SQL'} <= set(found['matched_terms']))

    def test_one_message_in_two_folders_private_and_retrievable_after_restore(self):
        f1=self.post('/api/knowledge/folders',{'name':'数据库期末'})['folder_id']
        f2=self.post('/api/knowledge/folders',{'name':'数据结构'})['folder_id']
        self.post(f'/api/knowledge/messages/{self.mid}/folders', {'add':[f1,f2]})
        self.post(f'/api/knowledge/messages/{self.mid}/folders', {'add':[f1,f2]})
        self.assertEqual(sum(f['contains_message'] for f in self.get('/api/knowledge/folders',message_id=self.mid)),2)
        for fid in [f1,f2]:
            result=self.get(f'/api/knowledge/folders/{fid}')
            self.assertEqual((result['total'], result['items'][0]['message_id']), (1,self.mid))
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(6,1,'guest','guest')")
            private=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(6,'他人的','他人的')").lastrowid
        denied=self.client.post(f'/api/knowledge/messages/{self.mid}/folders',json={'remove':[f1,private]})
        self.assertEqual(denied.status_code,404)
        self.assertEqual(self.get(f'/api/knowledge/folders/{f1}')['total'],1)
        self.assertEqual(self.client.get(f'/api/knowledge/folders/{private}').status_code,404)
        backup=self.client.get('/api/backup').content
        self.client.delete(f'/api/knowledge/folders/{f2}').raise_for_status()
        preview=self.client.post('/api/backup/preview',files={'file':('complete.sqlite3',backup)})
        self.assertEqual(preview.status_code,200,preview.text)
        self.post('/api/backup/restore',{'token':preview.json()['token'],'confirm':True})
        self.assertEqual(self.get(f'/api/knowledge/folders/{f2}')['total'],1)

    def test_archiving_hides_search_and_outline_while_preserving_collected_sources(self):
        folder=self.post('/api/knowledge/folders',{'name':'期末复习'})['folder_id']
        self.post(f'/api/knowledge/messages/{self.mid}/folders',{'add':[folder]})
        with app.connect() as db:
            db.execute("UPDATE import_batch SET archived=1")
        self.assertEqual(self.get('/api/knowledge/search',q='外键')['total'],0)
        self.assertEqual(self.get('/api/knowledge/index')['total'],0)
        self.assertEqual(self.get(f'/api/knowledge/outline/{self.course}/5/conversations')['total'],0)
        source=self.get(f'/api/knowledge/folders/{folder}')['items'][0]
        self.assertTrue(source['archived'])
        self.assertEqual(source['message_id'],self.mid)

    def test_fd_counterexample_detects_normalized_cross_course_homonyms(self):
        self.assertTrue(self.get('/api/knowledge/dependencies')['holds_in_sample'])
        p1,p2=self.point('B＋ 树'),self.point('B+树',self.other)
        data=self.get('/api/knowledge/dependencies')
        self.assertFalse(data['holds_in_sample'])
        self.assertEqual(len(data['conflicts']),1)
        self.assertEqual({r['point_id'] for r in data['conflicts'][0]}, {p1,p2})
        suggestions=self.get('/api/knowledge-points/suggest',course_id=self.course,q='B+树')['items']
        self.assertEqual(next(p for p in suggestions if p['point_id']==p1)['conflicting_courses'],1)
        self.client.patch(f'/api/knowledge-points/{p2}',json={'point_name':'跨课的索引结构','allow_similar':True}).raise_for_status()
        self.assertTrue(self.get('/api/knowledge/dependencies')['holds_in_sample'])
