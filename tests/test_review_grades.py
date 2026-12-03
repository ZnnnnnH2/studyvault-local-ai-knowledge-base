import sqlite3
from uuid import uuid4

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class ReviewGradeTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))
        with app.connect() as db:
            self.card=db.execute("""INSERT INTO review_card(owner_id,message_id,question,answer,due_at,
                lapse_count,interval_days,review_count,ease_factor) VALUES(1,1,'选择哪种约束？','外键','2000-01-01',4,7,2,1.3)""").lastrowid
        self.review('wrong')
        self.log=self.history()[0]['review_log_id']
        self.path='/api/review-grades/'+str(self.log)

    def review(self,grade):
        self.client.post(f'/api/reviews/{self.card}/complete',params={'grade':grade}).raise_for_status()

    def history(self):
        return self.client.get('/api/reviews/history').json()['items']

    def request(self):
        p=self.client.get(self.path).json()
        return dict(request_id=str(uuid4()),grade=p['proposal']['grade'],ticket=p['ticket'])

    def card_state(self):
        with app.connect() as db:
            return dict(db.execute('SELECT * FROM review_card WHERE review_card_id=?',(self.card,)).fetchone())

    def test_correct_grade_against_original_state_and_keep_single_attempt(self):
        before=self.history()[0]
        spec=self.request()
        self.assertEqual(self.client.post(self.path,json=spec).json(),{'saved':True,'replayed':False})
        self.assertTrue(self.client.post(self.path,json=spec).json()['replayed'])
        row=self.history()[0]
        self.assertEqual((len(self.history()),row['grade'],row['reviewed_at'],row['review_log_id'],row['corrections']),
                         (1,'correct',before['reviewed_at'],self.log,1))
        card=self.card_state()
        self.assertEqual((card['interval_days'],card['review_count'],card['ease_factor'],card['lapse_count']),(9,3,1.3,4))
        self.assertEqual(card['due_at'],row['due_after'])
        self.assertEqual(self.client.post(self.path,json=dict(spec,request_id=str(uuid4()))).status_code,409)
        self.client.post(self.path,json=self.request()).raise_for_status()
        self.assertEqual((self.card_state()['due_at'],self.card_state()['lapse_count']),(before['due_after'],5))
        # An old tab cannot act on a later change which restored the original grade.
        self.assertEqual(self.client.get(self.path,params={'ticket':spec['ticket']}).status_code,409)
        self.assertEqual(self.history()[0]['corrections'],2)

    def test_refuse_superseded_or_rescheduled_and_roll_back_failed_audit(self):
        spec=self.request()
        original=self.card_state()
        with app.connect() as db:
            db.execute("CREATE TRIGGER reject_change BEFORE INSERT ON review_grade_change BEGIN SELECT RAISE(ABORT,'test rollback'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.client.post(self.path,json=spec)
        self.assertEqual(self.card_state(),original)
        self.assertEqual(self.history()[0]['grade'],'wrong')
        with app.connect() as db:
            db.execute("DROP TRIGGER reject_change")
            db.execute("UPDATE review_card SET due_at='2099-12-31' WHERE review_card_id=?",(self.card,))
        self.assertEqual(self.client.post(self.path,json=spec).status_code,409)
        self.review('correct')
        self.assertIsNone(self.client.get(self.path).json()['proposal'])
        self.assertEqual(self.client.post(self.path,json=spec).status_code,409)
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'peer','同组同学')")
            db.execute("UPDATE review_card SET owner_id=2 WHERE review_card_id=?",(self.card,))
        self.assertEqual(self.client.get(self.path).status_code,404)
