"""Find a study record by literal text from anywhere in the personal library."""
from typing import Literal

from fastapi import APIRouter, Query

from study_share import SOURCES


KINDS = ("conversation", "message", "annotation", "card", "material", "point_note")
Kind = Literal["all", "conversation", "message", "annotation", "card", "material", "point_note"]


def matches(db, owner, kind, term, archived, offset, limit):
    # Keep message titles as context. Matching a conversation title should not
    # also return every message, annotation and card in that conversation.
    title_search = kind in {"conversation", "material", "point_note"}
    content_pos = "instr(lower(s.content), lower(:term))"
    title_pos = "instr(lower(s.title), lower(:term))" if title_search else "0"
    archive_filter = "" if archived else """AND NOT EXISTS (
        SELECT 1 FROM archived_conversation a WHERE a.conversation_id=s.conversation_id)"""
    source = SOURCES[kind].replace("?", ":owner")
    query = f"""SELECT s.id, s.title, s.conversation_id, s.message_id,
            substr(s.content, max(1,{content_pos}-18), 112) AS snippet
        FROM ({source}) s WHERE ({title_pos} OR {content_pos}) {archive_filter}
        ORDER BY CASE WHEN {title_pos}=1 AND length(s.title)=length(:term) THEN 0
            WHEN {title_pos}=1 THEN 1 WHEN {title_pos}>1 THEN 2 ELSE 3 END, s.id DESC
        LIMIT :limit OFFSET :offset"""
    params = dict(owner=owner, term=term, limit=limit+1, offset=offset)
    rows = db.execute(query, params).fetchall()
    return [dict(row, kind=kind) for row in rows[:limit]], len(rows)>limit


def create_router(backend):
    router = APIRouter()

    @router.get("/api/library/find")
    def find_records(q: str = Query("", max_length=160), kind: Kind = "all",
                     include_archived: bool = False, offset: int = Query(0, ge=0)):
        term = q.strip()
        owner = backend.DEMO_USER_ID
        with backend.connect() as db:
            if not term:
                recent = db.execute("""SELECT c.conversation_id id,c.title,c.conversation_id,
                        cs.last_message_id message_id,'' snippet FROM conversation_state cs
                    JOIN conversation c USING(conversation_id)
                    WHERE c.owner_id=? AND cs.owner_id=? AND cs.last_opened_at IS NOT NULL
                    AND (? OR NOT EXISTS (SELECT 1 FROM archived_conversation a
                        WHERE a.conversation_id=c.conversation_id))
                    ORDER BY cs.last_opened_at DESC,c.conversation_id DESC LIMIT 8""",
                    (owner, owner, include_archived)).fetchall()
                return {"items": [dict(r,kind="recent") for r in recent], "more": []}
            items, more = [], []
            for category in KINDS if kind == "all" else (kind,):
                rows, remaining = matches(db, owner, category, term, include_archived,
                                          0 if kind == "all" else offset, 3 if kind == "all" else 12)
                items.extend(rows)
                if remaining:
                    more.append(category)
        return {"items": items, "more": more}

    return router
