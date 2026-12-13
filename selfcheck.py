"""闭卷验证：按知识点看你在 AI 上花了多少、离开 AI 自己答对过几次，对还没验证过的知识点做闭卷作答。

题目取自你当时问 AI 的原话；作答时不显示 AI 的回答。交卷后才给出当时的 AI 回答作对照，
如果那条回答后来被标成 AI 答错（你自己标的，或者按小组勘误修订的），会一起显示，免得照着错答案给自己判对。
判分由你自己做：答出要点算“答对”。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

STATE_ORDER = {"relapsed": 0, "owed": 1, "checking": 2, "cleared": 3}


class AttemptIn(BaseModel):
    point_id: int = Field(gt=0)
    prompt_message_id: int = Field(gt=0)
    answer: str = Field(min_length=1, max_length=4000)


class GradeIn(BaseModel):
    outcome: Literal["pass", "fail"]


def points(db, owner: int, course: str | None = None) -> list[dict[str, Any]]:
    rows = [dict(r) for r in db.execute(
        """SELECT * FROM point_reliance WHERE owner_id = ? AND (? IS NULL OR course_name = ?)""", (owner, course, course))]
    # Most AI time and least checked first; cleared points sink to the bottom.
    rows.sort(key=lambda r: (STATE_ORDER[r["state"]], -(r["ai_days"] + r["returns"] + r["outsourced"]), r["point_name"]))
    return rows


def next_prompt(db, owner: int, point_id: int) -> dict[str, Any] | None:
    """A question you asked AI on this point: the opening question of a conversation, least practised first."""
    row = db.execute("""
        SELECT u.message_id, u.content, c.title, c.started_at,
               (SELECT COUNT(*) FROM closed_book_attempt a WHERE a.prompt_message_id = u.message_id AND a.owner_id = c.owner_id) AS tries,
               (SELECT MAX(a.outcome = 'pass') FROM closed_book_attempt a WHERE a.prompt_message_id = u.message_id AND a.owner_id = c.owner_id) AS passed
        FROM conversation c JOIN effective_conversation_point e ON e.conversation_id = c.conversation_id
        JOIN message u ON u.conversation_id = c.conversation_id AND u.speaker = 'user'
        WHERE c.owner_id = ? AND e.point_id = ?
          AND u.seq_no = (SELECT MIN(x.seq_no) FROM message x WHERE x.conversation_id = c.conversation_id AND x.speaker = 'user')
          AND length(trim(u.content)) >= 6
        ORDER BY COALESCE(passed, 0), tries, c.started_at DESC, u.message_id
        LIMIT 1""", (owner, point_id)).fetchone()
    return dict(row) if row else None


def reference(db, owner: int, prompt_id: int) -> list[dict[str, Any]]:
    """The AI answers to that question, each with any correction you or the group recorded on it."""
    answers = [dict(r) for r in db.execute("""
        SELECT m.message_id, m.content FROM message_question q JOIN message m ON m.message_id = q.message_id
        JOIN conversation c ON c.conversation_id = m.conversation_id
        WHERE q.question_id = ? AND c.owner_id = ? ORDER BY m.seq_no LIMIT 2""", (prompt_id, owner))]
    for a in answers:
        a["corrections"] = [r[0] for r in db.execute(
            """SELECT content FROM annotation WHERE message_id = ? AND author_id = ? AND annotation_type = 'CORRECTION'
               ORDER BY created_at""", (a["message_id"], owner))]
    return answers


def create_router(sv: Any) -> APIRouter:
    router = APIRouter(prefix="/api/selfcheck")
    owner = sv.DEMO_USER_ID

    @router.get("/points")
    def list_points(course: str = Query("", max_length=60)) -> dict[str, Any]:
        with sv.connect() as db:
            rows = points(db, owner, course.strip() or None)
            courses = [r[0] for r in db.execute(
                "SELECT DISTINCT course_name FROM point_reliance WHERE owner_id = ? ORDER BY course_name", (owner,))]
        counts = {s: sum(r["state"] == s for r in rows) for s in STATE_ORDER}
        return {"items": rows, "counts": counts, "courses": courses}

    @router.get("/points/{point_id}/prompt")
    def prompt(point_id: int) -> dict[str, Any]:
        with sv.connect() as db:
            row = next_prompt(db, owner, point_id)
        if not row:
            raise HTTPException(404, "这个知识点下没有可用的提问")
        return row

    @router.post("/attempts")
    def submit(payload: AttemptIn) -> dict[str, Any]:
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            ok = db.execute("""SELECT 1 FROM message u JOIN conversation c USING(conversation_id)
                               JOIN effective_conversation_point e ON e.conversation_id = c.conversation_id
                               WHERE u.message_id = ? AND u.speaker = 'user' AND c.owner_id = ? AND e.point_id = ?""",
                            (payload.prompt_message_id, owner, payload.point_id)).fetchone()
            if not ok:
                raise HTTPException(404, "题目不在这个知识点下")
            attempt_id = db.execute("""INSERT INTO closed_book_attempt(owner_id, point_id, prompt_message_id, answer)
                                       VALUES(?,?,?,?) RETURNING attempt_id""",
                                    (owner, payload.point_id, payload.prompt_message_id, payload.answer.strip())).fetchone()[0]
            return {"attempt_id": attempt_id, "reference": reference(db, owner, payload.prompt_message_id)}

    @router.post("/attempts/{attempt_id}/grade")
    def grade(attempt_id: int, payload: GradeIn) -> dict[str, Any]:
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT point_id, outcome FROM closed_book_attempt WHERE attempt_id = ? AND owner_id = ?",
                             (attempt_id, owner)).fetchone()
            if not row:
                raise HTTPException(404, "作答记录不存在")
            if row["outcome"]:
                raise HTTPException(409, "这次作答已经判过")
            db.execute("UPDATE closed_book_attempt SET outcome = ?, graded_at = CURRENT_TIMESTAMP WHERE attempt_id = ?",
                       (payload.outcome, attempt_id))
            point = db.execute("SELECT * FROM point_reliance WHERE owner_id = ? AND point_id = ?", (owner, row["point_id"])).fetchone()
            return dict(point)

    return router
