import json
from collections import defaultdict
from datetime import date, timedelta

from fastapi.testclient import TestClient

import app
from learning_lab import PlanInput, blind_text, schedule
from support import dump_jsonl
from test_workflows import DatabaseTest


class LearningLabTest(DatabaseTest):
    def setUp(self):
        super().setUp()
        docs = [json.loads(line) for line in self.manifest.read_text("utf-8").splitlines()]
        for i, doc in enumerate(docs):
            doc["messages"][0]["content"] = "外键有什么用？"
            doc["messages"][1].update(model_name="Classroom-" + str(i), content=f"Classroom-{i}：外键维护参照完整性。")
        dump_jsonl(self.manifest, docs)
        self.restore()
        self.client = TestClient(app.app)
        self.addCleanup(self.client.close)
        self.base = "/api/learning"
        with app.connect() as db:
            self.course = db.execute("SELECT course_id FROM course WHERE course_code='DB'").fetchone()[0]
            self.point = db.execute("SELECT point_id FROM knowledge_point WHERE course_id=? LIMIT 1", (self.course,)).fetchone()[0]

    def test_blind_comparison_evidence_then_unmask_and_reopen(self):
        choices = self.client.get(self.base + "/answers", params={"q":"外键"}).json()["items"]
        self.assertEqual(len(choices), 2)
        self.assertNotIn("Classroom", str(choices))
        payload = {"answer_ids":[v["id"] for v in choices],"question":"外键有什么用？"}
        item = self.client.post(self.base + "/comparisons",json=payload).json()
        self.assertNotIn("sources", item)
        self.assertNotIn("Classroom", str(item))
        self.assertIsNone(item["verdict"])
        url = f"{self.base}/comparisons/{item['comparison_id']}"
        bad = {"verdict":"both","evidence_side":"B","evidence_quote":"凭空编写"}
        self.assertEqual(self.client.post(url+"/verdict",json=bad).status_code,422)
        self.assertNotIn("sources",self.client.get(url).json())
        good = dict(bad, evidence_quote="外键维护参照完整性。")
        revealed = self.client.post(url+"/verdict",json=good).json()
        self.assertEqual({r["model_name"] for r in revealed["sources"].values()}, {"Classroom-0", "Classroom-1"})
        self.assertEqual(self.client.get(url).json(), revealed)
        self.assertEqual(self.client.post(url+"/verdict",json=good).status_code,409)

    def test_actual_model_month_course_chart_and_calendar_week(self):
        stats = self.client.get(self.base + "/analytics",params={"month":"2026-01","week":"2026-01-01","course_id":self.course}).json()
        self.assertEqual(stats["groups"]["month"], [{"key":"2026-01","label":"2026-01","count":2}])
        self.assertEqual(len(stats["groups"]["course"]),1)
        self.assertEqual({r["label"] for r in stats["groups"]["model"]},{"Classroom-0","Classroom-1"})
        self.assertEqual(stats["week"]["start"], "2025-12-29")
        self.assertEqual(stats["week"]["conversations"], 2)
        with app.connect() as db:
            db.execute("DELETE FROM message_model")
        self.assertEqual(self.client.get(self.base+"/analytics").json()["groups"]["model"], [{"key":None,"label":"未记录模型","count":2}])

    def test_same_prompt_groups_and_programming_symbols(self):
        result = self.client.get(self.base+"/answer-groups",params={"q":"外键"}).json()
        self.assertEqual([(group["count"],group["prompt"]) for group in result["items"]],[(2,"外键有什么用？")])
        group = result["items"][0]["group"]
        choices = self.client.get(self.base+"/answers",params={"group":group}).json()["items"]
        self.assertEqual(len(choices),2)
        self.assertFalse(self.client.get(self.base+"/answer-groups",params={"q":"%"}).json()["items"])
        self.assertEqual(self.client.get(self.base+"/answers",params={"group":999999}).status_code,404)
        with app.connect() as db:
            prompts = db.execute("SELECT message_id FROM message WHERE speaker='user' ORDER BY message_id").fetchall()
            for prompt, symbol in zip(prompts,['<','>']):
                db.execute("UPDATE message SET content=? WHERE message_id=?",("SQL 中 a"+symbol+"b 何时成立？",prompt[0]))
        self.assertFalse(self.client.get(self.base+"/answer-groups").json()["items"])
        payload = {"answer_ids":[c["id"] for c in choices],"question":"比较表达式"}
        self.assertEqual(self.client.post(self.base+"/comparisons",json=payload).status_code,422)
        self.assertEqual(self.client.post(self.base+"/comparisons",json=dict(payload,confirm_same_question=True)).status_code,200)

    def test_calendar_preserves_identities_for_moved_and_removed_tasks(self):
        chapter='关系模型与外键'*12
        payload=dict(course_id=self.course,title='考试,分号;换行\n第二行',start_date='2026-12-01',
                     exam_date='2026-12-09',daily_minutes=30,chapters=[chapter,'事务'])
        key=self.client.post(self.base+'/plans',json=payload).json()['plan_id']
        url=f'{self.base}/plans/{key}/calendar.ics'
        first=self.client.get(url)
        self.assertEqual(first.status_code,200)
        self.assertTrue(first.headers['content-type'].startswith('text/calendar'))
        self.assertTrue(all(len(line)<=75 for line in first.content.split(b'\r\n')))
        def events(response):
            unfolded=response.content.replace(b'\r\n ',b'').decode('utf-8')
            return {props['UID']:props for block in unfolded.split('BEGIN:VEVENT\r\n')[1:]
                    if (props:=dict(line.split(':',1) for line in block.split('END:VEVENT')[0].strip().split('\r\n')))}
        before=events(first)
        self.assertEqual(len(before),5)
        exam=next(data for data in before.values() if data['SUMMARY'].endswith(' · 考试'))
        self.assertEqual(exam['SUMMARY'],'考试\\,分号\\;换行\\n第二行 · 考试')
        self.assertEqual(exam['DTEND;VALUE=DATE'],'20261210')
        self.assertEqual(self.client.get(url).content,first.content)
        self.assertEqual(self.client.put(self.base+f'/plans/{key}',json=dict(payload,revision=1,
            exam_date='2026-12-12',chapters=[chapter])).status_code,200)
        after=events(self.client.get(url))
        self.assertEqual(before.keys(),after.keys())
        self.assertEqual(sum(t['STATUS']=='CANCELLED' for t in after.values()),2)
        self.assertTrue(all(t['SEQUENCE']=='2' for t in after.values()))
        backup=self.client.get('/api/backup')
        preview=self.client.post('/api/backup/preview', files={'file':('calendar.sqlite3',backup.content)})
        preview.raise_for_status()
        self.client.post('/api/backup/restore',json={'token':preview.json()['token']}).raise_for_status()
        self.assertEqual(events(self.client.get(url)),after)

    def test_anonymous_body_masks_model_without_metadata(self):
        answer = {"platform_name":"ChatGPT", "model_name":None}
        self.assertEqual(blind_text("我是 GPT-4o。外键是约束。", [answer]), "我是 〔来源已隐藏〕。外键是约束。")
        self.assertNotIn("Qwen", blind_text("Qwen2.5:7b 回答", [answer]))

    def test_chart_drilldown_agrees_with_aggregate_and_missing_values(self):
        with app.connect() as db:
            mid=db.execute("SELECT message_id FROM message_model ORDER BY message_id LIMIT 1").fetchone()[0]
            db.execute("DELETE FROM message_model WHERE message_id=?", (mid,))
            db.execute("UPDATE message SET created_at=NULL WHERE message_id=?", (mid,))
            db.execute("UPDATE conversation SET started_at=NULL WHERE conversation_id=(SELECT conversation_id FROM message WHERE message_id=?)",(mid,))
        for params in ({"model_name":"Classroom-1"}, {"missing_model":True}, {"month":"2026-01"}, {}):
            data=self.client.get(self.base+"/analytics",params=params).json()
            evidence=self.client.get(self.base+"/analytics/messages",params=dict(params,limit=1)).json()
            self.assertEqual(sum(x["count"] for x in data["groups"]["course"]),evidence["total"])
            self.assertEqual(len(evidence["items"]),1)
        unknown=self.client.get(self.base+"/analytics/messages",params={"missing_date":True}).json()
        self.assertEqual(unknown["items"][0]["message_id"],mid)
        self.assertIsNone(unknown["items"][0]["recorded_at"])

    def test_classroom_example_is_repeatable_and_has_real_lineage(self):
        example = self.client.post(self.base+"/classroom-example").json()
        self.assertTrue(example["new"])
        again = self.client.post(self.base+"/classroom-example").json()
        self.assertEqual(again["conversation_id"],example["conversation_id"])
        self.assertFalse(again["new"])
        choices = self.client.get(self.base+"/answers",params={"q":example["query"]}).json()["items"]
        self.assertEqual(len(choices),2)
        self.assertNotIn("教学模型",str(choices))
        with app.connect() as db:
            linked = db.execute("""SELECT COUNT(*) FROM review_origin o JOIN annotation a USING(annotation_id)
                JOIN message m USING(message_id) JOIN message_origin mo USING(message_id)
                WHERE m.conversation_id=?""",(example["conversation_id"],)).fetchone()[0]
        self.assertEqual(linked,1)

    def test_schedule_covers_scope_and_never_exceeds_budget(self):
        start = date(2026,12,1)
        for days in (1, 2, 3, 15, 366):
            for budget in (5, 11, 30):
                for size in sorted({1, min(days*(budget//5), 16)}):
                    chapters = ["章节"+str(i) for i in range(size)]
                    plan = PlanInput(course_id=self.course,title="考试",start_date=start,exam_date=start+timedelta(days=days),
                                     daily_minutes=budget,chapters=chapters)
                    tasks = schedule(plan)
                    totals = defaultdict(int)
                    for day, chapter, activity, minutes in tasks:
                        totals[day] += minutes
                        self.assertGreaterEqual(minutes,5)
                        self.assertLess(day,plan.exam_date.isoformat())
                        self.assertGreaterEqual(day,start.isoformat())
                    self.assertEqual({t[1] for t in tasks},set(chapters))
                    self.assertLessEqual(max(totals.values()),budget)
                    self.assertEqual(max(totals),(plan.exam_date-timedelta(days=1)).isoformat())

    def test_plan_transaction_task_status_and_capacity_overflow(self):
        args = dict(course_id=self.course,title="SQL 期末", start_date="2026-12-01", exam_date="2026-12-02",
                    daily_minutes=5, chapters=["SQL","关系代数"])
        self.assertEqual(self.client.post(self.base+"/plans",json=args).status_code,422)
        self.assertEqual(self.client.get(self.base+"/plans").json(),[])
        self.assertEqual(self.client.post(self.base+"/plans",json=dict(args,daily_minutes=20)).status_code,200)
        p = self.client.get(self.base+"/plans").json()[0]
        self.assertEqual(sum(t["minutes"] for t in p["tasks"]),20)
        self.client.put(self.base+"/tasks/"+str(p["tasks"][0]["task_id"]),json={"done":True}).raise_for_status()
        self.assertTrue(self.client.get(self.base+"/plans").json()[0]["tasks"][0]["done"])

    def test_exam_ranking_cites_paper_web_and_personal_history(self):
        payload = dict(course_id=self.course, point_id=self.point, kind="paper", source_title="合成往年试题", question="给出一个关系模式并分解。")
        for _ in range(2):
            self.client.post(self.base+"/exam-sources",json=payload).raise_for_status()
        web = dict(payload,kind="web",source_title="公开课程练习",question="举一个函数依赖的例子")
        self.assertEqual(self.client.post(self.base+"/exam-sources",json=web).status_code,422)
        self.client.post(self.base+"/exam-sources",json=dict(web,source_url="https://example.org/course")).raise_for_status()
        items = self.client.get(self.base+"/practice",params={"course_id":self.course}).json()
        self.assertEqual(items[0]["papers"],1)
        self.assertEqual(items[0]["websites"],1)
        self.assertEqual(len(items[0]["sources"]),2)
        self.assertTrue(any(i["history"] for i in items))

    def test_reschedule_preserves_completed_tasks_and_rejects_stale_editor(self):
        args = dict(course_id=self.course,title="关系理论",start_date="2026-12-01",exam_date="2026-12-08",
                    daily_minutes=30,chapters=["范式","依赖"],availability={"2026-12-02":0,"2026-12-07":15})
        key = self.client.post(self.base+"/plans",json=args).json()["plan_id"]
        def current():
            return self.client.get(self.base+"/plans",params={"course_id":self.course}).json()[0]
        first = current()
        self.assertEqual(first["availability"],args["availability"])
        self.assertFalse(any(t["study_date"]=="2026-12-02" for t in first["tasks"]))
        task=first["tasks"][0]
        self.client.put(self.base+"/tasks/"+str(task["task_id"]),json={"done":True,"revision":first["revision"]}).raise_for_status()
        url = self.base+"/plans/"+str(key)
        args.update(exam_date="2026-12-12",chapters=["范式","依赖","无损连接"])
        self.assertEqual(self.client.put(url,json=dict(args,revision=first["revision"])).status_code,409)
        revision=current()["revision"]
        self.assertEqual(self.client.put(url,json=dict(args,revision=revision,availability={task["study_date"]:0})).status_code,422)
        self.assertEqual(current()["revision"],revision)
        self.client.put(url,json=dict(args,revision=revision)).raise_for_status()
        revised = current()
        kept = next(t for t in revised["tasks"] if t["task_id"]==task["task_id"])
        self.assertTrue(kept["done"])
        self.assertEqual((kept["minutes"],kept["study_date"]),(task["minutes"],task["study_date"]))
        totals=defaultdict(int)
        for t in revised["tasks"]:
            totals[t["study_date"]]+=t["minutes"]
        self.assertTrue(all(minutes<=args["availability"].get(day,30) for day,minutes in totals.items()))
        self.assertEqual(revised["chapters"],args["chapters"])
