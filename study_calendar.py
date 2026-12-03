"""Local calendar days with counts and the underlying personal study records."""
import calendar
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query


Kind = Literal["all", "review", "rehearsal", "annotation", "point_note"]
# The month grid and the daily list read exactly the same set of events.
EVENTS = {
    "review": """SELECT l.review_log_id id,l.reviewed_at stamp,l.grade outcome,r.question title,
        c.course_id,c.conversation_id,r.message_id FROM review_log l
        JOIN review_card r USING(review_card_id) JOIN message m USING(message_id)
        JOIN conversation c USING(conversation_id) WHERE r.owner_id=:owner AND c.owner_id=r.owner_id""",
    "rehearsal": """SELECT i.rowid id,i.answered_at stamp,i.outcome,
        COALESCE(r.question,'原复习卡已删除') title,COALESCE(c.course_id,rr.course_id) course_id,
        c.conversation_id,r.message_id FROM rehearsal_item i JOIN rehearsal_round rr USING(round_id)
        LEFT JOIN review_card r ON r.review_card_id=i.card_id AND r.owner_id=rr.owner_id
        LEFT JOIN message m ON m.message_id=r.message_id
        LEFT JOIN conversation c ON c.conversation_id=m.conversation_id AND c.owner_id=rr.owner_id
        WHERE rr.owner_id=:owner AND i.outcome IN ('correct','wrong')
        AND (i.card_id IS NULL OR c.conversation_id IS NOT NULL)""",
    "annotation": """SELECT a.annotation_id id,a.created_at stamp,a.annotation_type outcome,a.content title,
        c.course_id,c.conversation_id,a.message_id FROM annotation a JOIN message m USING(message_id)
        JOIN conversation c USING(conversation_id) WHERE a.author_id=:owner AND c.owner_id=a.author_id""",
    "point_note": """SELECT n.point_note_id id,n.created_at stamp,NULL outcome,n.content title,
        k.course_id,NULL conversation_id,NULL message_id FROM point_note n
        JOIN knowledge_point k USING(point_id) WHERE n.author_id=:owner""",
}


def event_query(kind, course):
    parts = [f"SELECT '{key}' kind,s.* FROM ({source}) s" for key,source in EVENTS.items()
             if kind == "all" or kind == key]
    where = " WHERE date(stamp,'localtime') BETWEEN :first AND :last"
    if course is not None:
        where += " AND course_id=:course"
    return " FROM (" + " UNION ALL ".join(parts) + ") events" + where


def create_router(backend):
    router = APIRouter(prefix="/api/study-calendar")

    @router.get("/month")
    def month_grid(month: str = Query(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$"),
                   kind: Kind = "all", course_id: int | None = Query(None,ge=1)):
        try:
            start = date.fromisoformat(month+"-01")
        except ValueError as exc:
            raise HTTPException(422,"月份无效") from exc
        weekday,length = calendar.monthrange(start.year,start.month)
        params = dict(owner=backend.DEMO_USER_ID,course=course_id,first=start.isoformat(),
                      last=start.replace(day=length).isoformat())
        with backend.connect() as db:
            rows = db.execute("SELECT date(stamp,'localtime') day,kind,count(*) n"
                              +event_query(kind,course_id)+" GROUP BY day,kind ORDER BY day,kind",params).fetchall()
        days = {}
        for day,category,count in rows:
            days.setdefault(day,{})[category]=count
        return dict(month=month,length=length,first_weekday=weekday,days=days)

    @router.get("/day")
    def day_records(day: date, kind: Kind = "all", course_id: int | None = Query(None,ge=1),
                    offset: int = Query(0,ge=0), limit: int = Query(12,ge=1,le=50)):
        params = dict(owner=backend.DEMO_USER_ID,course=course_id,first=day.isoformat(),
                      last=day.isoformat(),offset=offset,limit=limit+1)
        with backend.connect() as db:
            rows = db.execute("""SELECT kind,id,strftime('%H:%M',stamp,'localtime') time,
                    outcome,substr(title,1,200) title,conversation_id,message_id"""
                +event_query(kind,course_id)
                +" ORDER BY julianday(stamp) DESC,kind,id DESC LIMIT :limit OFFSET :offset",params).fetchall()
        return {"items":[dict(row) for row in rows[:limit]],"more":len(rows)>limit}

    return router
