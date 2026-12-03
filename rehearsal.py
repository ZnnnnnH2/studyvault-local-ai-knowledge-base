"""Bounded exam practice sessions with progress independent from scheduled reviews."""
import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field


class Criteria(BaseModel):
    course_id: int | None = Field(None, ge=1)
    point_id: int | None = Field(None, ge=1)
    scope: Literal["all","due","lapsed","repeat"] = "all"
    ordering: Literal["due","lapses","oldest"] = "lapses"
    limit: int = Field(10, ge=1, le=50)
    repeat_round: UUID | None = None


class CreateRound(Criteria):
    request_id: UUID


class Mark(BaseModel):
    position: int = Field(ge=1, le=50)
    outcome: Literal["correct","wrong","skip"]


CARD_RELATIONS = """ FROM review_card r JOIN message m USING(message_id)
    JOIN conversation c USING(conversation_id) JOIN course co USING(course_id) """


def selection(db, owner, spec):
    where = ["r.owner_id=?","r.owner_id=c.owner_id","r.status='ACTIVE'"]
    args = [owner]
    if spec.course_id:
        where.append("c.course_id=?")
        args.append(spec.course_id)
    if spec.point_id:
        where.append("EXISTS(SELECT 1 FROM effective_card_point ep WHERE ep.review_card_id=r.review_card_id AND ep.point_id=?)")
        args.append(spec.point_id)
    if spec.scope=="due":
        where.append("r.due_at<=CURRENT_TIMESTAMP")
    if spec.scope=="lapsed":
        where.append("r.lapse_count>0")
    if spec.scope=="repeat":
        if not spec.repeat_round or not db.execute("SELECT 1 FROM rehearsal_round WHERE round_id=? AND owner_id=?",
                                                    (str(spec.repeat_round),owner)).fetchone():
            raise HTTPException(404,"找不到可重新练习的自测记录")
        where.append("EXISTS(SELECT 1 FROM rehearsal_item i WHERE i.round_id=? AND i.card_id=r.review_card_id AND i.outcome='wrong')")
        args.append(str(spec.repeat_round))
    scope = CARD_RELATIONS + " WHERE " + " AND ".join(where)
    order = {"due":"r.due_at","lapses":"r.lapse_count DESC,r.review_count,r.due_at",
             "oldest":"r.last_reviewed_at IS NOT NULL,r.last_reviewed_at"}[spec.ordering]
    total = db.execute("SELECT COUNT(*)"+scope,args).fetchone()[0]
    candidates = [dict(r) for r in db.execute("SELECT r.review_card_id,r.question,co.course_name"+scope+
        " ORDER BY "+order+",r.review_card_id LIMIT ?",(*args,spec.limit))]
    return total,candidates


def own_round(db, owner, key):
    row = db.execute("""SELECT rr.*,co.course_name,k.point_name FROM rehearsal_round rr
        LEFT JOIN course co USING(course_id) LEFT JOIN knowledge_point k USING(point_id)
        WHERE rr.round_id=? AND rr.owner_id=?""",(key,owner)).fetchone()
    if row is None:
        raise HTTPException(404,"这次自测不存在")
    return row


def progress(db, owner, key):
    head = own_round(db,owner,key)
    if head["finished_at"] is None:
        # A card can be removed, suspended or reassigned in another window.
        db.execute("""UPDATE rehearsal_item SET outcome='unavailable',answered_at=CURRENT_TIMESTAMP
            WHERE round_id=? AND outcome IS NULL AND NOT EXISTS(SELECT 1 """+CARD_RELATIONS+
            " WHERE r.review_card_id=rehearsal_item.card_id AND r.status='ACTIVE' AND c.owner_id=r.owner_id AND r.owner_id=?)",(key,owner))
    counts = {name:0 for name in ("correct","wrong","skip","unavailable","pending")}
    for outcome,n in db.execute("SELECT outcome,COUNT(*) FROM rehearsal_item WHERE round_id=? GROUP BY outcome",(key,)):
        counts[outcome or "pending"]=n
    current = None
    if head["finished_at"] is None:
        if counts["pending"]:
            current = dict(db.execute("""SELECT i.position,r.question,r.answer,r.message_id,c.conversation_id,c.title,
                co.course_name,r.lapse_count FROM rehearsal_item i JOIN review_card r ON r.review_card_id=i.card_id
                JOIN message m USING(message_id) JOIN conversation c USING(conversation_id) JOIN course co USING(course_id)
                WHERE i.round_id=? AND i.outcome IS NULL AND r.owner_id=c.owner_id AND c.owner_id=?
                ORDER BY i.position LIMIT 1""",(key,owner)).fetchone())
        else:
            db.execute("UPDATE rehearsal_round SET finished_at=CURRENT_TIMESTAMP WHERE round_id=?",(key,))
            head = own_round(db,owner,key)
    return {"id":key,"scope":head["scope"],"course":head["course_name"],"point":head["point_name"],
            "created_at":head["created_at"],"finished_at":head["finished_at"],"stopped":bool(head["stopped"]),
            "total":sum(counts.values()), "counts":counts, "current":current}


def create_router(backend):
    router=APIRouter(prefix="/api/rehearsals")
    owner=backend.DEMO_USER_ID

    @router.post("/preview")
    def preview(spec: Criteria):
        with backend.connect() as db:
            total, rows=selection(db,owner,spec)
            return {"eligible":total,"selected":len(rows),"sample":rows[:3]}

    @router.post("")
    def create(spec: CreateRound):
        key=str(spec.request_id)
        criteria=json.dumps(spec.model_dump(mode="json",exclude={"request_id"}),sort_keys=True)
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing=db.execute("SELECT owner_id,request_json FROM rehearsal_round WHERE round_id=?",(key,)).fetchone()
            if existing:
                if existing["owner_id"]!=owner or existing["request_json"]!=criteria:
                    raise HTTPException(409,"这份创建请求已被使用，请重新开始")
                return progress(db,owner,key)
            _, rows=selection(db,owner,spec)
            if not rows:
                raise HTTPException(422,"这个范围没有可练习的卡片")
            db.execute("""INSERT INTO rehearsal_round(round_id,owner_id,course_id,point_id,scope,ordering,size_limit,request_json)
                VALUES(?,?,?,?,?,?,?,?)""",(key,owner,spec.course_id,spec.point_id,spec.scope,spec.ordering,spec.limit,criteria))
            db.executemany("INSERT INTO rehearsal_item(round_id,position,card_id) VALUES(?,?,?)",
                           [(key,n,row["review_card_id"]) for n,row in enumerate(rows,1)])
            return progress(db,owner,key)

    @router.get("")
    def recent():
        with backend.connect() as db:
            rows=db.execute("""SELECT rr.round_id id,rr.created_at,rr.finished_at,rr.scope,co.course_name,k.point_name,
                COUNT(*) total,COUNT(i.outcome) done,SUM(CASE WHEN i.outcome='wrong' THEN 1 ELSE 0 END) wrong
                FROM rehearsal_round rr JOIN rehearsal_item i USING(round_id) LEFT JOIN course co USING(course_id)
                LEFT JOIN knowledge_point k USING(point_id) WHERE rr.owner_id=? GROUP BY rr.round_id
                ORDER BY rr.finished_at IS NOT NULL,rr.created_at DESC,rr.rowid DESC LIMIT 30""",(owner,))
            return [dict(r) for r in rows]

    @router.get("/{round_id}")
    def read(round_id: UUID):
        with backend.connect() as db:
            return progress(db,owner,str(round_id))

    @router.post("/{round_id}/mark")
    def mark(round_id: UUID, answer: Mark):
        key=str(round_id)
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            result=progress(db,owner,key)
            row=db.execute("SELECT outcome FROM rehearsal_item WHERE round_id=? AND position=?",(key,answer.position)).fetchone()
            if row and row["outcome"]==answer.outcome:
                return result
            if not result["current"] or result["current"]["position"]!=answer.position:
                raise HTTPException(409,"这次自测已经更新，请查看当前进度")
            db.execute("UPDATE rehearsal_item SET outcome=?,answered_at=CURRENT_TIMESTAMP WHERE round_id=? AND position=?",
                       (answer.outcome,key,answer.position))
            return progress(db,owner,key)

    @router.post("/{round_id}/finish")
    def finish(round_id: UUID):
        key=str(round_id)
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            own_round(db,owner,key)
            db.execute("UPDATE rehearsal_round SET stopped=1,finished_at=CURRENT_TIMESTAMP WHERE round_id=? AND finished_at IS NULL",(key,))
            return progress(db,owner,key)

    return router
