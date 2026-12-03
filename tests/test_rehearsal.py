from uuid import uuid4

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class RehearsalTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        self.base='/api/rehearsals'
        with app.connect() as db:
            messages=list(db.execute('SELECT message_id,course_id FROM message JOIN conversation USING(conversation_id) ORDER BY message_id'))
            self.course=messages[0]['course_id']
            self.point=db.execute('SELECT point_id FROM conversation_point LIMIT 1').fetchone()[0]
            for i, m in enumerate(messages):
                db.execute("""INSERT INTO review_card(message_id,owner_id,question,answer,due_at,lapse_count,status)
                    VALUES(?,1,?,'解答',?,?,?)""",(m['message_id'],'练习 '+str(i),'2001-01-01' if i<2 else '2099-01-01',
                    i,'SUSPENDED' if i==3 else 'ACTIVE'))

    def start(self,**opts):
        spec=dict(request_id=str(uuid4()),**opts)
        response=self.client.post(self.base,json=spec)
        response.raise_for_status()
        return response.json(),spec

    def test_preview_scopes_and_independent_persistent_results(self):
        for scope,total in [('all',3),('due',2),('lapsed',2)]:
            result=self.client.post(self.base+'/preview',json={'scope':scope,'limit':1,'point_id':self.point}).json()
            self.assertEqual((result['eligible'],result['selected']),(total,1))
        snapshot=lambda:[tuple(r.values()) for r in self.client.get('/api/reviews/due').json()]
        before=snapshot()
        round_,spec=self.start(limit=2)
        key=round_['id']
        self.assertEqual(self.client.post(self.base,json=spec).json(),round_)
        self.assertEqual(self.client.post(self.base,json=dict(spec,limit=3)).status_code,409)
        paper=self.base+'/'+key
        self.assertEqual(self.client.post(paper+'/mark',json={'position':2,'outcome':'wrong'}).status_code,409)
        answer={'position':1,'outcome':'wrong'}
        first=self.client.post(paper+'/mark',json=answer).json()
        self.assertEqual(self.client.post(paper+'/mark',json=answer).json(),first)
        self.assertEqual(self.client.post(paper+'/mark',json=dict(answer,outcome='correct')).status_code,409)
        finished=self.client.post(paper+'/mark',json={'position':2,'outcome':'correct'}).json()
        self.assertEqual(finished['counts']['wrong'],1)
        self.assertIsNotNone(finished['finished_at'])
        self.assertEqual(snapshot(),before)
        self.assertEqual(self.client.get('/api/reviews/history').json()['total'],0)
        again,_=self.start(scope='repeat',repeat_round=key)
        self.assertEqual(again['total'],1)
        self.assertEqual(again['current']['message_id'],round_['current']['message_id'])

    def test_missing_cards_and_foreign_ownership(self):
        round_,_=self.start()
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','测试成员')")
            db.execute("UPDATE review_card SET owner_id=2 WHERE message_id=?",(round_['current']['message_id'],))
        updated=self.client.get(self.base+'/'+round_['id']).json()
        self.assertEqual(updated['counts']['unavailable'],1)
        self.assertNotEqual(updated['current']['message_id'],round_['current']['message_id'])
        stopped=self.client.post(self.base+'/'+round_['id']+'/finish').json()
        self.assertTrue(stopped['stopped'])
        self.assertIsNone(stopped['current'])
        self.assertEqual(stopped['counts']['pending'],2)
        with app.connect() as db:
            db.execute('UPDATE rehearsal_round SET owner_id=2 WHERE round_id=?',(round_['id'],))
        self.assertEqual(self.client.get(self.base+'/'+round_['id']).status_code,404)
        self.assertEqual(self.client.get(self.base).json(),[])

    def test_empty_preview_creates_no_round(self):
        self.assertEqual(self.client.post(self.base+'/preview',json={'course_id':99999}).json()['eligible'],0)
        self.assertEqual(self.client.post(self.base,json={'request_id':str(uuid4()),'course_id':99999}).status_code,422)
        self.assertEqual(self.client.get(self.base).json(),[])
