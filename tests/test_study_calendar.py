from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class CalendarTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        with app.connect() as db:
            mid,self.course=db.execute("SELECT message_id,course_id FROM message JOIN conversation USING(conversation_id) LIMIT 1").fetchone()
            t=db.execute("SELECT datetime('2024-02-29 00:01','utc')").fetchone()[0]
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','另一名同学')")
            db.executemany("""INSERT INTO annotation(message_id,author_id,annotation_type,content,created_at)
                VALUES(?,?,'NOTE',?,?)""",[(mid,1,'自己的笔记',t)]*13+[(mid,2,'其他人的笔记',t)])
            point=db.execute("SELECT point_id FROM knowledge_point WHERE course_id=? LIMIT 1",(self.course,)).fetchone()[0]
            db.execute("INSERT INTO point_note(point_id,author_id,content,created_at) VALUES(?,1,'单独记录',?)",(point,t))
            self.card=db.execute("INSERT INTO review_card(message_id,owner_id,question,answer,due_at) VALUES(?,1,'哪天复习？','闰日',?)",(mid,t)).lastrowid
            db.execute("""INSERT INTO review_log(review_card_id,reviewed_at,grade,interval_before,interval_after,streak_before,
                streak_after,due_before,due_after) VALUES(?,?,'wrong',1,1,0,0,?,?)""",(self.card,t,t,t))
            db.execute("""INSERT INTO rehearsal_round(round_id,owner_id,course_id,scope,ordering,size_limit,request_json)
                VALUES('r',1,?,'all','due',2,'{}')""",(self.course,))
            db.execute("INSERT INTO rehearsal_item(round_id,position,card_id,outcome,answered_at) VALUES('r',1,?,'correct',?)",(self.card,t))
            db.execute("INSERT INTO rehearsal_item(round_id,position,outcome,answered_at) VALUES('r',2,'skip',?)",(t,))
            db.execute("""INSERT INTO annotation(message_id,author_id,annotation_type,content,created_at)
                VALUES(?,1,'NOTE','次月的笔记',datetime('2024-03-01 00:00','utc'))""",(mid,))

    def query(self,part,**params):
        response=self.client.get('/api/study-calendar/'+part,params=params)
        response.raise_for_status()
        return response.json()

    def test_leap_day_owner_scope_and_conserved_counts(self):
        grid=self.query('month',month='2024-02')
        counts={'review':1,'annotation':13,'point_note':1,'rehearsal':1}
        self.assertEqual((grid['length'],grid['first_weekday'],grid['days']),(29,3,{'2024-02-29':counts}))
        self.assertEqual(self.query('month',month='2024-03')['days'],{'2024-03-01':{'annotation':1}})
        self.assertEqual(self.query('month',month='2024-02',course_id=self.course+100)['days'],{})
        self.assertEqual(self.query('month',month='2024-02',kind='review')['days'],{'2024-02-29':{'review':1}})
        first=self.query('day',day='2024-02-29')
        last=self.query('day',day='2024-02-29',offset=12)
        rows=first['items']+last['items']
        self.assertTrue(first['more'])
        self.assertFalse(last['more'])
        self.assertEqual(len({(r['kind'],r['id']) for r in rows}),sum(counts.values()))
        self.assertTrue(all(r['time']=='00:01' and r['title']!='其他人的笔记' for r in rows))
        with app.connect() as db:
            db.execute("DELETE FROM review_card WHERE review_card_id=?",(self.card,))
        row=self.query('day',day='2024-02-29',kind='rehearsal')['items'][0]
        self.assertEqual((row['title'],row['message_id']),('原复习卡已删除',None))

    def test_invalid_day_and_month(self):
        for path in ('day?day=2025-02-29','month?month=2024-13','month?month=0000-01'):
            self.assertEqual(self.client.get('/api/study-calendar/'+path).status_code,422)
