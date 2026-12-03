"""Amend the last formal grade on one card, preserving its original review time."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field


class Amendment(BaseModel):
    ticket: str = Field(pattern=r"^[a-f0-9]{32}$")
    grade: Literal["correct","wrong"]
    request_id: UUID


def inspect(db, backend, log_id):
    event=db.execute("""SELECT l.*,p.ticket,p.lapses_before FROM review_log l
        JOIN review_card r USING(review_card_id) JOIN message m USING(message_id)
        JOIN conversation c USING(conversation_id) LEFT JOIN review_grade_receipt p USING(review_log_id)
        WHERE l.review_log_id=? AND r.owner_id=? AND c.owner_id=r.owner_id""",(log_id,backend.DEMO_USER_ID)).fetchone()
    if not event:
        raise HTTPException(404,"这次评分已不存在")
    card=backend.owned_card(db,event["review_card_id"])
    changes=[dict(r) for r in db.execute("""SELECT before_grade,after_grade,changed_at FROM review_grade_change
        WHERE review_log_id=? ORDER BY rowid""",(log_id,))]
    reason=None
    if event["ticket"] is None or event["ease_before"] is None:
        reason="这条历史评分没有保留更正所需的原始状态。"
    elif db.execute("SELECT 1 FROM review_log WHERE review_card_id=? AND review_log_id>? LIMIT 1",
                    (card["review_card_id"],log_id)).fetchone():
        reason="这张卡后来又复习过，可在它的最新一次评分中更正。"
    elif (card["status"]!="ACTIVE" or card["due_at"]!=event["due_after"] or
          card["last_reviewed_at"]!=event["reviewed_at"] or card["review_count"]!=event["streak_after"] or
          card["interval_days"]!=event["interval_after"] or card["ease_factor"]!=event["ease_after"] or
          card["lapse_count"]!=event["lapses_before"]+(event["grade"]=="wrong")):
        reason="卡片的状态或排期已经变更，请在卡片管理中核对当前设置。"
    result=dict(grade=event["grade"],question=card["question"],date=event["reviewed_at"],due=event["due_after"],
                changes=changes,reason=reason,ticket=event["ticket"],proposal=None)
    if not reason:
        opposite="wrong" if event["grade"]=="correct" else "correct"
        interval,streak,ease=backend.schedule_next(event["interval_before"],event["streak_before"],event["ease_before"],opposite)
        reviewed=datetime.fromisoformat(event["reviewed_at"]).replace(tzinfo=timezone.utc)
        result["proposal"]=dict(grade=opposite,interval=interval,streak=streak,ease=ease,
            due=backend.sql_time(reviewed+timedelta(days=interval)),lapses=event["lapses_before"]+(opposite=="wrong"))
    return event,result


def create_router(backend):
    router=APIRouter(prefix="/api/review-grades")

    @router.get("/{log_id}")
    def preview(log_id: int, ticket: str | None = Query(None,pattern=r"^[a-f0-9]{32}$")):
        with backend.connect() as db:
            view=inspect(db,backend,log_id)[1]
            if ticket and ticket!=view["ticket"]:
                raise HTTPException(409,"评分记录已更新，请从逐次复习记录重新打开")
            return view

    @router.post("/{log_id}")
    def change(log_id: int, payload: Amendment):
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            event,view=inspect(db,backend,log_id)
            prior=db.execute("SELECT review_log_id,prior_ticket,after_grade FROM review_grade_change WHERE request_id=?",
                             (str(payload.request_id),)).fetchone()
            if prior:
                if tuple(prior)==(log_id,payload.ticket,payload.grade):
                    return {"saved":True,"replayed":True}
                raise HTTPException(409,"这份请求已经处理，请重新打开评分")
            if view["reason"] or view["ticket"]!=payload.ticket:
                raise HTTPException(409,view["reason"] or "评分已有新的更正，请重新核对")
            next_grade=view["proposal"]
            if payload.grade!=next_grade["grade"]:
                raise HTTPException(422,"请选择需要更正的结果")
            db.execute("""UPDATE review_card SET interval_days=:interval,review_count=:streak,ease_factor=:ease,
                due_at=:due,lapse_count=:lapses WHERE review_card_id=:card""",dict(next_grade,card=event["review_card_id"]))
            db.execute("""UPDATE review_log SET grade=:grade,interval_after=:interval,streak_after=:streak,
                ease_after=:ease,due_after=:due WHERE review_log_id=:id""",dict(next_grade,id=log_id))
            db.execute("""INSERT INTO review_grade_change(request_id,review_log_id,prior_ticket,before_grade,after_grade)
                VALUES(?,?,?,?,?)""",(str(payload.request_id),log_id,payload.ticket,event["grade"],payload.grade))
            db.execute("UPDATE review_grade_receipt SET ticket=lower(hex(randomblob(16))) WHERE review_log_id=?",(log_id,))
            return {"saved":True,"replayed":False}

    return router
