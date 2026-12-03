"""Student judgements, exam preparation and reports over the personal SQLite library."""
from __future__ import annotations

import json
import re
import secrets
from collections import defaultdict
from datetime import date, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field


class ComparisonInput(BaseModel):
    answer_ids: list[int] = Field(min_length=2, max_length=2)
    question: str = Field(min_length=1, max_length=2000)
    confirm_same_question: bool = False


class Verdict(BaseModel):
    verdict: Literal["A", "B", "both", "neither", "unsure"]
    evidence_side: Literal["A", "B"]
    evidence_quote: str = Field(min_length=1, max_length=2000)


class PlanInput(BaseModel):
    course_id: int
    title: str = Field(min_length=1, max_length=100)
    start_date: date
    exam_date: date
    daily_minutes: int = Field(ge=5, le=720)
    chapters: list[str] = Field(min_length=1, max_length=100)
    availability: dict[date, Annotated[int, Field(ge=0, le=720)]] = Field(default_factory=dict, max_length=366)


class PlanRevision(PlanInput):
    revision: int = Field(ge=1)


class TaskState(BaseModel):
    done: bool
    revision: int | None = Field(default=None, ge=1)


class ExamSource(BaseModel):
    course_id: int
    point_id: int
    kind: Literal["paper", "web"]
    source_title: str = Field(min_length=1, max_length=150)
    source_url: str = Field(default="", max_length=1500)
    question: str = Field(min_length=1, max_length=2500)


def escaped_match(query):
    return "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# The importer's parent-chain view also pairs two regenerated answers with their shared question.
ANSWERS = """
    SELECT m.message_id,m.content,m.conversation_id,s.platform_name,mm.model_name,
           p.content AS prompt FROM message m
    JOIN conversation c ON c.conversation_id=m.conversation_id
    JOIN conversation_source s ON c.source_id=s.source_id
    LEFT JOIN message_model mm ON mm.message_id=m.message_id
    JOIN message_question mq ON mq.message_id=m.message_id
    JOIN message p ON p.message_id=mq.question_id
    WHERE m.speaker='assistant' AND c.owner_id=?
"""

VISIBLE_ANSWERS = ANSWERS + " AND c.conversation_id NOT IN (SELECT conversation_id FROM archived_conversation)"


def blind_text(text, answers):
    names = {"ChatGPT", "DeepSeek", "Gemini", "Claude", "Codex", "OpenAI",
             "Anthropic", "通义千问", "豆包", "文心一言"}
    for answer in answers:
        names.add(answer["platform_name"])
        if answer["model_name"]:
            names.add(answer["model_name"])
    # Generic short platform names such as Pi must not mask pieces of ordinary words.
    patterns = []
    for name in sorted(names, key=len, reverse=True):
        rule = re.escape(name)
        if name.isascii():
            rule = r"(?<![A-Za-z0-9])" + rule + r"(?![A-Za-z0-9])"
        patterns.append(rule)
    # Source exports can omit metadata even when the assistant identifies itself in prose.
    families = r"(?<![A-Za-z0-9])(?:gpt[- ]?\d[\w.:-]*|o[134](?:-(?:mini|preview|pro))?|claude(?:[- ](?:sonnet|opus|haiku|\d)[\w.-]*)*|deepseek(?:[- :](?:r1|v\d|chat|reasoner)[\w.:-]*)?|qwen[\w.:-]*|llama(?:[- .]?\d[\w.:-]*)?|gemini(?:[- ]\d[\w.:-]*)?)(?![A-Za-z0-9])"
    return re.sub("|".join([families, *patterns]), "〔来源已隐藏〕", text, flags=re.I | re.ASCII)


def comparison_result(db, owner, comparison_id):
    entry = db.execute("SELECT * FROM answer_comparison WHERE comparison_id=? AND owner_id=?",
                       (comparison_id, owner)).fetchone()
    if entry is None:
        raise HTTPException(404, "这次对比已不存在")
    answers = [db.execute(ANSWERS + " AND m.message_id=?", (owner, entry[key])).fetchone()
               for key in ("answer_a", "answer_b")]
    if not all(answers):
        raise HTTPException(404, "对应的题目或回答已删除")
    result = {"comparison_id": comparison_id, "question": blind_text(entry["question"], answers),
              "answers": {side: blind_text(answer["content"], answers) for side, answer in zip("AB", answers)},
              "verdict": entry["verdict"]}
    if entry["verdict"]:
        result.update(evidence_side=entry["evidence_side"], evidence_quote=entry["evidence_quote"],
                      sources={side: {key: answer[key] for key in
                               ("platform_name", "model_name", "conversation_id", "message_id")}
                               for side, answer in zip("AB", answers)})
    return result


def schedule(payload, completed=()):
    days = (payload.exam_date - payload.start_date).days
    if not 1 <= days <= 366:
        raise HTTPException(422, "开始日须在考试前 1 至 366 天内")
    chapters = list(dict.fromkeys(x.strip() for x in payload.chapters))
    if not payload.title.strip() or any(not x or len(x) > 100 for x in chapters):
        raise HTTPException(422, "请填写计划名称，每个章节名为 1 至 100 字")
    if any(day < payload.start_date or day >= payload.exam_date for day in payload.availability):
        raise HTTPException(422, "特殊日期须落在开始日至考试前一天")
    already_done = {(t["chapter"], t["activity"]) for t in completed}
    budgets = {day:payload.availability.get(day, payload.daily_minutes) for day in
               (payload.start_date + timedelta(days=n) for n in range(days))}
    for task in completed:
        day = date.fromisoformat(task["study_date"])
        if day >= payload.exam_date:
            raise HTTPException(422, "新考试日期须晚于已完成任务的日期")
        if day in budgets:
            budgets[day] -= task["minutes"]
            if budgets[day] < 0:
                raise HTTPException(422, f"{day} 的可用时间小于该日已完成的分钟数")
    available = [day for day in budgets if budgets[day] >= 5]
    slots = sum(budgets[day] // 5 for day in available)
    lessons = [(c, "梳理概念与例题") for c in chapters if (c, "梳理概念与例题") not in already_done]
    drills = [(c, "闭卷回忆与订正") for c in chapters if (c, "闭卷回忆与订正") not in already_done]
    if slots < len(lessons):
        raise HTTPException(422, "时间不足以给每章安排 5 分钟，请增加每日时间或缩小范围")
    activities = lessons + drills[:slots-len(lessons)]
    if not activities:
        return []
    # Use the first and last available days for widely separated sessions. Where
    # several sessions fit in one day, distribute them without exceeding its budget.
    if len(activities) <= len(available):
        assigned = [available[-1]] if len(activities) == 1 else [
            available[i * (len(available)-1) // (len(activities)-1)] for i in range(len(activities))]
    else:
        counts = dict.fromkeys(available, 1)
        remaining = len(activities) - len(available)
        while remaining:
            for day in reversed(available):
                if remaining and counts[day] < budgets[day] // 5:
                    counts[day] += 1
                    remaining -= 1
        assigned = [day for day, count in counts.items() for _ in range(count)]
    by_day = defaultdict(list)
    for day, pair in zip(assigned, activities):
        by_day[day].append(pair)
    tasks = []
    for day, pairs in by_day.items():
        minutes, extra = divmod(budgets[day], len(pairs))
        for i, (chapter, activity) in enumerate(pairs):
            tasks.append((day.isoformat(), chapter, activity, minutes + int(i < extra)))
    return tasks


def weekly(db, owner, anchor, course):
    monday = anchor - timedelta(days=anchor.weekday())
    sunday = monday + timedelta(days=min(6, (date.max - monday).days))
    args = (owner, course, course, monday.isoformat(), sunday.isoformat())
    joins = """ JOIN message m ON m.message_id={alias}.message_id
                JOIN conversation c ON c.conversation_id=m.conversation_id """
    filters = " WHERE c.owner_id=? AND (? IS NULL OR c.course_id=?) AND date({time},'localtime') BETWEEN ? AND ?"
    sessions = db.execute("SELECT COUNT(*) FROM conversation c" +
        filters.format(time="c.started_at"), args).fetchone()[0]
    notes = db.execute("SELECT COUNT(*) FROM annotation a" + joins.format(alias="a") +
        filters.format(time="a.created_at") + " AND a.author_id=c.owner_id", args).fetchone()[0]
    free_notes = db.execute("""SELECT COUNT(*) FROM point_note n JOIN knowledge_point p USING(point_id)
        WHERE n.author_id=? AND (? IS NULL OR p.course_id=?) AND date(n.created_at,'localtime') BETWEEN ? AND ?""", args).fetchone()[0]
    reviews = db.execute("SELECT COUNT(*),COALESCE(SUM(l.grade='correct'),0) FROM review_log l "
        "JOIN review_card r USING(review_card_id)" + joins.format(alias="r") +
        filters.format(time="l.reviewed_at") + " AND r.owner_id=c.owner_id", args).fetchone()
    return dict(start=monday.isoformat(), end=sunday.isoformat(),
                conversations=sessions, notes=notes + free_notes, reviews=reviews[0], correct=reviews[1])


def week_details(db, owner, week, course):
    args = (owner, course, course, week["start"], week["end"])
    visits = """ FROM review_log l JOIN review_card r USING(review_card_id) JOIN message m USING(message_id)
        JOIN conversation c USING(conversation_id)
        WHERE r.owner_id=c.owner_id AND c.owner_id=? AND (? IS NULL OR c.course_id=?)
        AND date(l.reviewed_at,'localtime') BETWEEN ? AND ? """
    week["days"] = [dict(r) for r in db.execute("""SELECT date(l.reviewed_at,'localtime') day,
        COUNT(*) reviews,SUM(l.grade='correct') correct""" + visits + " GROUP BY day ORDER BY day", args)]
    week["mistakes"] = [dict(r) for r in db.execute("""SELECT r.question,m.message_id,c.conversation_id,
        COUNT(*) wrong""" + visits + """ AND l.grade='wrong' GROUP BY r.review_card_id
        ORDER BY wrong DESC,MAX(l.reviewed_at) DESC,r.review_card_id LIMIT 5""", args)]


def answer_scope(owner, course, month, model, missing_model=False, missing_date=False):
    joins = """ FROM message m JOIN conversation c USING(conversation_id)
        JOIN course co USING(course_id) LEFT JOIN message_model mm USING(message_id) """
    tests, args = ["c.owner_id=?","m.speaker='assistant'"], [owner]
    if course is not None:
        tests.append("c.course_id=?"); args.append(course)
    month_expr = "strftime('%Y-%m',COALESCE(m.created_at,c.started_at),'localtime')"
    if month:
        tests.append(month_expr+"=?"); args.append(month)
    if missing_date:
        tests.append(month_expr+" IS NULL")
    if model is not None:
        tests.append("mm.model_name=?"); args.append(model)
    if missing_model:
        tests.append("mm.model_name IS NULL")
    return joins+" WHERE "+" AND ".join(tests), args


def save_plan_schedule(db, plan_id, payload, tasks):
    db.execute("DELETE FROM exam_plan_day WHERE plan_id=?", (plan_id,))
    db.executemany("INSERT INTO exam_plan_day(plan_id,study_date,available_minutes) VALUES(?,?,?)",
                   [(plan_id, day.isoformat(), minutes) for day, minutes in payload.availability.items()])
    chapters = list(dict.fromkeys(c.strip() for c in payload.chapters))
    db.execute("DELETE FROM exam_plan_chapter WHERE plan_id=?", (plan_id,))
    db.executemany("INSERT INTO exam_plan_chapter(plan_id,position,chapter) VALUES(?,?,?)",
                   [(plan_id, index, chapter) for index, chapter in enumerate(chapters)])
    # Keeping retired task identities prevents a stale checkbox from modifying
    # a different task after rescheduling. Completed rows keep their IDs and time.
    db.execute("UPDATE exam_task SET active=0 WHERE plan_id=? AND done=0", (plan_id,))
    db.executemany("""INSERT INTO exam_task(plan_id,study_date,chapter,activity,minutes) VALUES(?,?,?,?,?)
        ON CONFLICT(plan_id,study_date,chapter,activity) DO UPDATE SET minutes=excluded.minutes,active=1
        WHERE exam_task.done=0""", [(plan_id, *task) for task in tasks])


def calendar_text(value):
    value = str(value).replace("\r\n","\n").replace("\r","\n")
    value = "".join(c for c in value if ord(c)>=32 and ord(c)!=127 or c in "\n\t")
    return value.replace("\\","\\\\").replace("\n","\\n").replace(",","\\,").replace(";","\\;")


def encode_calendar(lines):
    # RFC 5545 §3.1 counts UTF-8 octets, including the leading continuation space.
    result = bytearray()
    for line in lines:
        length = 0
        for character in line:
            data = character.encode("utf-8")
            if length+len(data)>75:
                result.extend(b"\r\n ")
                length = 1
            result.extend(data)
            length += len(data)
        result.extend(b"\r\n")
    return bytes(result)


def calendar_event(plan, uid, day, summary, description, cancelled=False):
    start = date.fromisoformat(day)
    lines = ["BEGIN:VEVENT","UID:"+str(uid)+"@studyvault.local","DTSTAMP:"+plan["changed_at"],
             "SEQUENCE:"+str(plan["revision"]),"DTSTART;VALUE=DATE:"+day.replace("-","")]
    if start<date.max:
        lines.append("DTEND;VALUE=DATE:"+(start+timedelta(days=1)).isoformat().replace("-",""))
    return lines+["SUMMARY:"+calendar_text(summary),"DESCRIPTION:"+calendar_text(description),"TRANSP:TRANSPARENT",
                  "STATUS:"+("CANCELLED" if cancelled else "CONFIRMED"),"END:VEVENT"]


def practice_questions(db, owner, course_id):
    # Count exam evidence by distinct source; multiple exercises in one paper count once.
    sources = defaultdict(list)
    for row in db.execute("""SELECT * FROM exam_source_question WHERE owner_id=? AND course_id=?
            ORDER BY kind, source_question_id DESC""", (owner, course_id)):
        sources[row["point_id"]].append(dict(row))
    personal = defaultdict(list)
    counts = {}
    for evidence in db.execute("""WITH candidates AS (
        SELECT ap.point_id,'note' kind,a.annotation_id record_id,m.message_id,c.conversation_id,c.title,
               a.annotation_type detail,substr(a.content,1,250) excerpt,a.updated_at stamp
        FROM effective_annotation_point ap JOIN annotation a USING(annotation_id)
        JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
        WHERE c.course_id=:course AND a.author_id=:owner AND c.owner_id=a.author_id AND a.is_resolved=0
          AND a.annotation_type IN ('QUESTION','CORRECTION')
        UNION ALL
        SELECT cp.point_id,'card',r.review_card_id,m.message_id,c.conversation_id,c.title,
               r.lapse_count,substr(r.question,1,250),r.last_reviewed_at
        FROM effective_card_point cp JOIN review_card r USING(review_card_id)
        JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
        WHERE c.course_id=:course AND r.owner_id=:owner AND c.owner_id=r.owner_id AND r.status='ACTIVE'
          AND r.lapse_count>0 AND r.review_count<3
    ), ranked AS (
        SELECT *,COUNT(*) OVER(PARTITION BY point_id,kind) AS total,
               row_number() OVER(PARTITION BY point_id,kind ORDER BY stamp DESC,record_id DESC) AS pos FROM candidates
    ) SELECT * FROM ranked WHERE pos<=2 ORDER BY point_id,kind,pos""",{"owner":owner,"course":course_id}):
        record = dict(evidence)
        counts[record["point_id"],record["kind"]] = record.pop("total")
        record.pop("pos")
        personal[record["point_id"]].append(record)
    rows = db.execute("SELECT point_id,point_name FROM knowledge_point WHERE course_id=?",(course_id,)).fetchall()
    history = defaultdict(list)
    for row in db.execute("""WITH ranked AS (
        SELECT cp.point_id,m.content,m.message_id,c.conversation_id,c.title,
               ROW_NUMBER() OVER(PARTITION BY cp.point_id ORDER BY c.updated_at DESC,m.seq_no,m.message_id) pos
        FROM conversation_point cp JOIN conversation c USING(conversation_id)
        JOIN message m USING(conversation_id)
        WHERE c.owner_id=? AND c.course_id=? AND cp.status<>'REJECTED' AND m.speaker='user'
        AND c.conversation_id NOT IN (SELECT conversation_id FROM archived_conversation))
        SELECT * FROM ranked WHERE pos<=2 ORDER BY point_id,pos""", (owner, course_id)):
        history[row["point_id"]].append(dict(row))
    items = []
    for result in rows:
        row = dict(result)
        point = row["point_id"]
        row.update(doubts=counts.get((point,"note"),0), unstable=counts.get((point,"card"),0))
        refs = sources[point]
        chats = history[point]
        papers = len({r["source_title"] for r in refs if r["kind"] == "paper"})
        websites = len({r["source_url"] for r in refs if r["kind"] == "web"})
        if not (refs or chats or row["doubts"] or row["unstable"]):
            continue
        exam_signal = min(papers, 3) * 3 + min(websites, 3)
        gap_signal = min(row["doubts"], 3) * 2 + min(row["unstable"], 3) * 2
        priority = exam_signal + gap_signal
        question = refs[0]["question"] if refs else (chats[0]["content"] if chats else
            f"请用一个具体例子解释「{row['point_name']}」，再说明容易出错的条件。")
        items.append(dict(row, question=question, sources=refs, history=chats, personal_evidence=personal[point], papers=papers,
                          websites=websites, priority=priority, has_both_signals=bool(exam_signal and gap_signal)))
    return sorted(items, key=lambda x: (not x["has_both_signals"], -x["priority"], x["point_name"], x["point_id"]))


def create_router(backend):
    router = APIRouter(prefix="/api/learning")
    owner = backend.DEMO_USER_ID

    @router.post("/classroom-example")
    def classroom_example():
        path = backend.BASE_DIR / "static" / "examples" / "classroom-comparison.json"
        parsed = backend.parse_chatgpt_export(path, include_branches=True)[0]
        parsed.update(batch_token="studyvault-classroom-v1", batch_label="课堂合成示例 · 同题双答")
        with backend.DATA_LOCK:
            result = backend.import_parsed(parsed, "ChatGPT")
            cid = result["conversation_id"]
            with backend.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                seeded = db.execute("""SELECT 1 FROM audit_log WHERE actor_id=? AND operation='CLASSROOM_EXAMPLE'
                    AND table_name='conversation' AND record_id=?""", (owner,cid)).fetchone()
                mid = db.execute("""SELECT message_id FROM imported_message_key
                    WHERE conversation_id=? AND external_key='b'""", (cid,)).fetchone()[0]
                if not seeded:
                    note = db.execute("""INSERT INTO annotation(message_id,author_id,annotation_type,content)
                        VALUES(?,?,'CORRECTION',?)""", (mid,owner,"课堂合成批注：WHERE 先于分组执行，工资总额条件应写入 HAVING。")).lastrowid
                    card = db.execute("""INSERT INTO review_card(owner_id,message_id,question,answer,due_at)
                        VALUES(?,?,?,?,datetime('now')) ON CONFLICT(owner_id,message_id) DO NOTHING RETURNING review_card_id""",
                        (owner,mid,"分组后如何筛选工资总额超过十万元的部门？",
                         "按部门 GROUP BY，再用 HAVING SUM(salary) > 100000 筛选。")).fetchone()
                    if card:
                        db.execute("INSERT INTO review_origin(review_card_id,annotation_id) VALUES(?,?)",(card[0],note))
                    db.execute("""INSERT INTO audit_log(actor_id,operation,table_name,record_id)
                        VALUES(?,'CLASSROOM_EXAMPLE','conversation',?)""",(owner,cid))
                return {"conversation_id":cid, "query":"WHERE 与 HAVING 如何筛选数据", "new":not bool(seeded)}

    @router.get("/answers")
    def answers(q: str = Query("", max_length=200), offset: int = Query(0, ge=0),
                group: int | None = Query(None, ge=1)):
        with backend.connect() as db:
            if group is not None:
                anchor = db.execute(VISIBLE_ANSWERS + " AND m.message_id=?", (owner, group)).fetchone()
                if not anchor:
                    raise HTTPException(404, "该组原题已不在当前会话库")
                predicate, value = "p.content=?", anchor["prompt"]
            else:
                predicate, value = "p.content LIKE ? ESCAPE '\\'", escaped_match(q.strip())
            rows = db.execute(VISIBLE_ANSWERS + f" AND {predicate} ORDER BY p.content,m.message_id LIMIT 31 OFFSET ?",
                              (owner, value, offset)).fetchall()
        return {"items": [{"id": r["message_id"], "prompt": blind_text(r["prompt"], [r])[:500],
                           "excerpt": blind_text(r["content"], [r])[:110]} for r in rows[:30]], "more": len(rows) > 30}

    @router.get("/answer-groups")
    def answer_groups(q: str = Query("", max_length=200), offset: int = Query(0, ge=0)):
        with backend.connect() as db:
            rows = db.execute(f"""SELECT prompt,MIN(message_id) anchor,COUNT(*) n,
                json_group_array(DISTINCT json_object('platform_name',platform_name,'model_name',model_name)) names
                FROM ({VISIBLE_ANSWERS}) WHERE prompt LIKE ? ESCAPE '\\'
                GROUP BY prompt HAVING COUNT(*)>=2 ORDER BY n DESC,anchor LIMIT 7 OFFSET ?""",
                (owner, escaped_match(q.strip()), offset)).fetchall()
        return {"items": [{"group": r["anchor"], "count": r["n"],
                           "prompt": blind_text(r["prompt"], json.loads(r["names"]))[:500]} for r in rows[:6]],
                "more": len(rows)>6}

    @router.post("/comparisons")
    def create_comparison(payload: ComparisonInput):
        if len(set(payload.answer_ids)) != 2 or not payload.question.strip():
            raise HTTPException(422, "请选择两个不同的已有回答并填写对比题目")
        with backend.connect() as db:
            rows = db.execute(VISIBLE_ANSWERS + " AND m.message_id IN (?,?)", (owner, *payload.answer_ids)).fetchall()
            if len(rows) != 2:
                raise HTTPException(404, "找不到所选回答或对应的学生提问")
            if rows[0]["prompt"].strip() != rows[1]["prompt"].strip() and not payload.confirm_same_question:
                raise HTTPException(422, "两条原始提问文字有差异，请核对后确认属于同一道题")
            first, second = payload.answer_ids if secrets.randbelow(2) else reversed(payload.answer_ids)
            key = db.execute("""INSERT INTO answer_comparison(owner_id,question,answer_a,answer_b)
                VALUES(?,?,?,?)""", (owner, payload.question.strip(), first, second)).lastrowid
            return comparison_result(db, owner, key)

    @router.get("/comparisons")
    def comparisons():
        with backend.connect() as db:
            rows = db.execute("""SELECT ac.comparison_id,ac.created_at,ac.verdict,ac.question,
                    s.platform_name,mm.model_name
                FROM (SELECT * FROM answer_comparison WHERE owner_id=? ORDER BY comparison_id DESC LIMIT 30) ac
                JOIN message m ON m.message_id IN (ac.answer_a,ac.answer_b)
                JOIN conversation c ON c.conversation_id=m.conversation_id AND c.owner_id=ac.owner_id
                JOIN conversation_source s USING(source_id) LEFT JOIN message_model mm USING(message_id)
                ORDER BY ac.comparison_id DESC""", (owner,)).fetchall()
            grouped = defaultdict(list)
            for row in rows:
                grouped[row["comparison_id"]].append(row)
            return [{"comparison_id":key, "created_at":pair[0]["created_at"], "verdict":pair[0]["verdict"],
                     "question":blind_text(pair[0]["question"],pair)[:180]} for key,pair in grouped.items()]

    @router.get("/comparisons/{key}")
    def comparison(key: int):
        with backend.connect() as db:
            return comparison_result(db, owner, key)

    @router.post("/comparisons/{key}/verdict")
    def judge(key: int, payload: Verdict):
        with backend.connect() as db:
            result = comparison_result(db, owner, key)
            if result["verdict"]:
                raise HTTPException(409, "此判断已提交并揭晓")
            quote = payload.evidence_quote.strip()
            if not quote or quote not in result["answers"][payload.evidence_side]:
                raise HTTPException(422, "请从所选回答摘录一句原文作为依据")
            db.execute("""UPDATE answer_comparison SET verdict=?,evidence_side=?,evidence_quote=?
                WHERE comparison_id=? AND owner_id=? AND verdict IS NULL""",
                (payload.verdict, payload.evidence_side, quote, key, owner))
            return comparison_result(db, owner, key)

    @router.post("/plans")
    def create_plan(payload: PlanInput):
        tasks = schedule(payload)
        with backend.connect() as db:
            if not db.execute("SELECT 1 FROM course WHERE course_id=?", (payload.course_id,)).fetchone():
                raise HTTPException(404, "课程不存在")
            key = db.execute("""INSERT INTO exam_plan(owner_id,course_id,title,start_date,exam_date,daily_minutes)
                VALUES(?,?,?,?,?,?)""", (owner, payload.course_id, payload.title.strip(),
                payload.start_date.isoformat(), payload.exam_date.isoformat(), payload.daily_minutes)).lastrowid
            db.execute("INSERT INTO exam_plan_calendar(plan_id) VALUES(?)", (key,))
            save_plan_schedule(db, key, payload, tasks)
            return {"plan_id": key, "tasks": len(tasks)}

    @router.put("/plans/{key}")
    def revise_plan(key: int, payload: PlanRevision):
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT course_id,revision FROM exam_plan WHERE plan_id=? AND owner_id=?", (key,owner)).fetchone()
            if not old:
                raise HTTPException(404, "复习计划不存在")
            if old["revision"] != payload.revision:
                raise HTTPException(409, "计划已在其他页面更新，请重新打开计划后调整")
            if old["course_id"] != payload.course_id:
                raise HTTPException(422, "修改计划时请使用原课程")
            done = db.execute("SELECT * FROM exam_task WHERE plan_id=? AND done=1", (key,)).fetchall()
            tasks = schedule(payload, done)
            db.execute("""UPDATE exam_plan SET title=?,start_date=?,exam_date=?,daily_minutes=?,revision=revision+1
                WHERE plan_id=?""", (payload.title.strip(),payload.start_date.isoformat(),payload.exam_date.isoformat(),
                                    payload.daily_minutes,key))
            save_plan_schedule(db, key, payload, tasks)
            return {"plan_id":key, "tasks":len(tasks), "completed":len(done), "revision":old["revision"]+1}

    @router.get("/plans/{key}/calendar.ics")
    def plan_calendar(key: int):
        with backend.connect() as db:
            row = db.execute("""SELECT p.*,c.course_name,cal.calendar_uid,cal.changed_at FROM exam_plan p
                JOIN course c USING(course_id) JOIN exam_plan_calendar cal USING(plan_id)
                WHERE p.plan_id=? AND p.owner_id=?""",(key,owner)).fetchone()
            if row is None:
                raise HTTPException(404, "未找到这份计划的日历")
            events = db.execute("""SELECT * FROM (SELECT t.*,row_number() OVER
                (PARTITION BY chapter,activity ORDER BY active DESC,task_id DESC) pos
                FROM exam_task t WHERE plan_id=?) WHERE pos=1 ORDER BY study_date,task_id""",(key,)).fetchall()
        namespace = UUID(row["calendar_uid"])
        lines = ["BEGIN:VCALENDAR","VERSION:2.0","PRODID:-//StudyVault//Course Planner//ZH","CALSCALE:GREGORIAN"]
        lines.extend(calendar_event(row,namespace,row["exam_date"],row["title"]+" · 考试",row["course_name"]))
        for event in events:
            uid = uuid5(namespace,json.dumps([event["chapter"],event["activity"]],ensure_ascii=False))
            title = ("已完成 · " if event["done"] else "")+event["chapter"]+" · "+event["activity"]
            details = f'{row["course_name"]} · {row["title"]}\n预计学习 {event["minutes"]} 分钟'
            lines.extend(calendar_event(row,uid,event["study_date"],title,details,not event["active"]))
        lines.append("END:VCALENDAR")
        return Response(encode_calendar(lines),media_type="text/calendar; charset=utf-8",
                        headers={"Content-Disposition":f'attachment; filename="StudyVault-plan-{key}.ics"',
                                 "Cache-Control":"no-store"})

    @router.get("/plans")
    def list_plans(course_id: int | None = None):
        with backend.connect() as db:
            plans = [dict(r) for r in db.execute("""SELECT p.*,c.course_name FROM exam_plan p JOIN course c USING(course_id)
                WHERE p.owner_id=? AND (? IS NULL OR p.course_id=?) ORDER BY p.exam_date,p.plan_id DESC""", (owner,course_id,course_id))]
            tasks = defaultdict(list)
            for r in db.execute("""SELECT t.* FROM exam_task t JOIN exam_plan p USING(plan_id)
                WHERE p.owner_id=? AND t.active=1 AND (? IS NULL OR p.course_id=?) ORDER BY t.study_date,t.task_id""", (owner,course_id,course_id)):
                tasks[r["plan_id"]].append(dict(r))
            availability = defaultdict(dict)
            chapters = defaultdict(list)
            for plan_id, day, minutes in db.execute("""SELECT d.plan_id,d.study_date,d.available_minutes
                FROM exam_plan_day d JOIN exam_plan p USING(plan_id)
                WHERE p.owner_id=? AND (? IS NULL OR p.course_id=?)""", (owner,course_id,course_id)):
                availability[plan_id][day] = minutes
            for plan_id, chapter in db.execute("""SELECT ch.plan_id,ch.chapter FROM exam_plan_chapter ch
                JOIN exam_plan p USING(plan_id) WHERE p.owner_id=? AND (? IS NULL OR p.course_id=?)
                ORDER BY ch.plan_id,ch.position""", (owner,course_id,course_id)):
                chapters[plan_id].append(chapter)
            for p in plans:
                key = p["plan_id"]
                p["tasks"] = tasks[key]
                p["availability"] = availability[key]
                p["chapters"] = chapters[key] or list(dict.fromkeys(t["chapter"] for t in tasks[key]))
            return plans

    @router.put("/tasks/{key}")
    def set_task(key: int, payload: TaskState):
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = db.execute("""SELECT p.plan_id,p.revision,t.done FROM exam_task t JOIN exam_plan p USING(plan_id)
                WHERE t.task_id=? AND p.owner_id=? AND t.active=1""", (key,owner)).fetchone()
            if not plan:
                raise HTTPException(404, "复习任务不存在")
            if payload.revision is not None and plan["revision"] != payload.revision:
                raise HTTPException(409, "计划已更新，请刷新后核对任务")
            if plan["done"] != payload.done:
                db.execute("UPDATE exam_task SET done=? WHERE task_id=?", (payload.done,key))
                db.execute("UPDATE exam_plan SET revision=revision+1 WHERE plan_id=?", (plan["plan_id"],))
            return {"done": payload.done, "revision":plan["revision"]+int(plan["done"] != payload.done)}

    @router.get("/analytics")
    def analytics(course_id: int | None = None, month: str = Query("", pattern=r"^(|\d{4}-(0[1-9]|1[0-2]))$"),
                  week: date | None = None, model_name: str | None = Query(None,max_length=200), missing_model: bool=False):
        anchor = week or date.today()
        base, args = answer_scope(owner,course_id,month,model_name,missing_model)
        with backend.connect() as db:
            groups = {}
            month_key = "strftime('%Y-%m',COALESCE(m.created_at,c.started_at),'localtime')"
            for name, key, expr in [("course","co.course_id","co.course_name"),
                    ("model","mm.model_name","COALESCE(mm.model_name,'未记录模型')"),
                    ("month",month_key,f"COALESCE({month_key},'日期未知')")]:
                order = "label DESC" if name == "month" else "count DESC,label"
                groups[name] = [dict(r) for r in db.execute(f"SELECT {key} key,{expr} label,COUNT(*) count" + base +
                    f" GROUP BY {key} ORDER BY {order}", args)]
            sources, source_args = answer_scope(owner,course_id,month,None)
            models = [r[0] for r in db.execute("SELECT DISTINCT mm.model_name"+sources+" ORDER BY mm.model_name",source_args)]
            report = weekly(db, owner, anchor, course_id)
            week_details(db,owner,report,course_id)
            previous = weekly(db,owner,anchor-timedelta(days=7),course_id) if anchor.toordinal()>7 else None
            return {"groups":groups,"week":report,"previous_week":previous,"models":models}

    @router.get("/analytics/messages")
    def answer_evidence(course_id: int | None=None, month: str=Query("",pattern=r"^(|\d{4}-(0[1-9]|1[0-2]))$"),
                        model_name: str | None=Query(None,max_length=200), missing_model: bool=False,
                        missing_date: bool=False, offset: int=Query(0,ge=0), limit: int=Query(15,ge=1,le=100)):
        base, args = answer_scope(owner,course_id,month,model_name,missing_model,missing_date)
        with backend.connect() as db:
            total = db.execute("SELECT COUNT(*)"+base,args).fetchone()[0]
            records = [dict(r) for r in db.execute("""SELECT m.message_id,c.conversation_id,c.title,co.course_name,
                mm.model_name,COALESCE(m.created_at,c.started_at) recorded_at,substr(m.content,1,180) excerpt""" +
                base+" ORDER BY recorded_at DESC,m.message_id DESC LIMIT ? OFFSET ?",(*args,limit,offset))]
            return {"total":total,"items":records,"offset":offset,"limit":limit}

    @router.post("/exam-sources")
    def add_exam_source(payload: ExamSource):
        title, question, url = (s.strip() for s in (payload.source_title, payload.question, payload.source_url))
        if not title or not question:
            raise HTTPException(422, "请填写可核对的出处和题干")
        if url or payload.kind == "web":
            try:
                loc = urlsplit(url)
                valid = loc.scheme in {"http", "https"} and bool(loc.hostname) and loc.port != 0
            except ValueError:
                valid = False
            if not valid:
                raise HTTPException(422, "网络资料需要完整的 http 或 https 来源链接")
        with backend.connect() as db:
            if not db.execute("SELECT 1 FROM knowledge_point WHERE point_id=? AND course_id=?",
                              (payload.point_id, payload.course_id)).fetchone():
                raise HTTPException(422, "知识点与资料课程不匹配")
            db.execute("""INSERT INTO exam_source_question(owner_id,course_id,point_id,kind,source_title,source_url,question)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(owner_id,course_id,point_id,kind,source_title,question)
                DO UPDATE SET source_url=excluded.source_url""",
                (owner, payload.course_id, payload.point_id, payload.kind, title, url, question))
            return {"saved": True}

    @router.get("/practice")
    def practice(course_id: int):
        with backend.connect() as db:
            return practice_questions(db, owner, course_id)

    return router
