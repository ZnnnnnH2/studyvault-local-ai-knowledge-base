import difflib
import random
from fastapi.testclient import TestClient

import app
import vocabulary
from test_workflows import DatabaseTest


class VocabularyPagingTest(DatabaseTest):
    def test_fuzzy_pruning_matches_unrestricted_sequence_matcher(self):
        alphabet='函数依赖关系模式ＡＢｃ 123456789-/'
        rng=random.Random(5)
        for _ in range(1500):
            q=''.join(rng.choices(alphabet,k=rng.randint(1,45)))
            options=[q.replace(q[0],rng.choice(alphabet),1),q[:rng.randrange(len(q))],q[::-1],
                     ''.join(rng.choices(alphabet,k=rng.randint(1,50)))]
            for candidate in options:
                left,right=vocabulary.normalize_term(q),vocabulary.normalize_term(candidate)
                expected=None
                if left and right:
                    short,long=sorted([left,right],key=len)
                    ratio=difflib.SequenceMatcher(None,left,right).ratio()
                    if left==right: expected=('exact',1.)
                    elif len(short)>=2 and short in long: expected=('similar',.95 if short==left else .9)
                    elif ratio>=vocabulary.SIMILARITY_THRESHOLD: expected=('similar',ratio)
                    elif short in long: expected=('contains',len(short)/len(long))
                self.assertEqual(vocabulary.term_relation(q,candidate),expected,(q,candidate))

    def test_pages_expose_whole_library_and_active_count_excludes_archives(self):
        self.restore()
        with app.connect() as db:
            db.executemany('INSERT INTO tag(owner_id,tag_name) VALUES(1,?)',[(f'词条 {i:03d}',) for i in range(300)])
            original=db.execute("SELECT tag_id FROM tag WHERE tag_name='数据库'").fetchone()[0]
        with TestClient(app.app) as client:
            listed=[]
            for offset in range(0,302,37):
                page=client.get('/api/tags',params={'limit':37,'offset':offset}).json()
                self.assertEqual(page['total'],302)
                listed.extend(r['tag_id'] for r in page['items'])
            self.assertEqual(len(set(listed)),302)
            result=client.get('/api/tags',params={'q':'词条 299','exclude_id':original,'limit':10}).json()
            self.assertEqual(result['items'][0]['tag_name'],'词条 299')
            responses=[]
            for archived in (0,1):
                with app.connect() as db:
                    db.execute('UPDATE import_batch SET archived=?',(archived,))
                exact=client.get('/api/tags',params={'q':'数据库'}).json()['items'][0]
                actual=client.get('/api/conversations',params={'tag_id':original}).json()['total']
                responses.append((exact['conversation_count'],exact['library_count'],actual))
            self.assertEqual(responses,[(2,2,2),(2,0,0)])
