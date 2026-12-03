"""Resolve exact vocabulary names and aliases to the user's currently visible conversations."""
import json
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from local_read_snapshot import read_current
from saved_searches import Criteria
from vocabulary import normalize_term


class AssociationQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    criteria: Criteria
    kind: Literal["all", "tag", "point"] = "all"
    limit: int = Field(0, ge=0, le=50)
    offset: int = Field(0, ge=0)


def resolve_terms(db, owner, query, course_id):
    key = normalize_term(query)
    if not key:
        return []
    db.create_function("sv_term_key", 1, normalize_term, deterministic=True)
    rows = db.execute("""SELECT 'tag' kind,t.tag_id id,t.tag_name name,NULL course_id,'' course_name,t.tag_name spelling,0 alias
        FROM tag t WHERE t.owner_id=:owner AND sv_term_key(t.tag_name)=:key
        UNION ALL SELECT 'tag',t.tag_id,t.tag_name,NULL,'',a.alias_name,1
        FROM tag_alias a JOIN tag t ON t.tag_id=a.tag_id AND t.owner_id=a.owner_id
        WHERE a.owner_id=:owner AND sv_term_key(a.alias_name)=:key
        UNION ALL SELECT 'point',p.point_id,p.point_name,p.course_id,c.course_name,p.point_name,0
        FROM knowledge_point p JOIN course c USING(course_id)
        WHERE (:course IS NULL OR p.course_id=:course) AND sv_term_key(p.point_name)=:key
        UNION ALL SELECT 'point',p.point_id,p.point_name,p.course_id,c.course_name,a.alias_name,1
        FROM knowledge_point_alias a JOIN knowledge_point p ON p.point_id=a.point_id AND p.course_id=a.course_id
        JOIN course c ON c.course_id=p.course_id
        WHERE (:course IS NULL OR a.course_id=:course) AND sv_term_key(a.alias_name)=:key
        ORDER BY alias,kind,course_name,name,id,spelling""", {"owner": owner, "key": key, "course": course_id})
    terms = {}
    for row in rows:
        terms.setdefault((row["kind"], row["id"]), dict(row))
    return list(terms.values())


def associations(db, backend, request):
    criteria = request.criteria
    owner = backend.DEMO_USER_ID
    terms = resolve_terms(db, owner, criteria.q, criteria.course_id)
    selected = [t for t in terms if request.kind == "all" or t["kind"] == request.kind]
    result = {"term_count": len(terms), "terms": selected[:8], "selected_term_count": len(selected),
              "kinds": sorted({term["kind"] for term in terms}), "items": [], "total": 0,
              "limit": request.limit, "offset": 0}
    if not selected:
        return result

    ids = {kind: [t["id"] for t in selected if t["kind"] == kind] for kind in ("tag", "point")}
    link_queries, link_args = [], []
    if ids["tag"]:
        link_queries.append("""SELECT 'tag' kind,tag_id term_id,conversation_id FROM conversation_tag
            WHERE tag_id IN (SELECT value FROM json_each(?))""")
        link_args.append(json.dumps(ids["tag"]))
    if ids["point"]:
        link_queries.append("""SELECT 'point' kind,point_id term_id,conversation_id FROM point_conversation_evidence
            WHERE point_id IN (SELECT value FROM json_each(?))""")
        link_args.append(json.dumps(ids["point"]))
    links = "WITH links AS (" + " UNION ALL ".join(link_queries) + ") "
    where = ["c.owner_id=?", "c.conversation_id NOT IN (SELECT conversation_id FROM archived_conversation)",
             "c.conversation_id IN (SELECT conversation_id FROM links)"]
    args = [owner]
    for column, value in (("course_id", criteria.course_id), ("source_id", criteria.source_id)):
        if value is not None:
            where.append("c." + column + "=?")
            args.append(value)
    if criteria.favorites_only:
        where.append("""EXISTS (SELECT 1 FROM conversation_state cs WHERE cs.conversation_id=c.conversation_id
            AND cs.owner_id=c.owner_id AND cs.is_favorite=1)""")
    backend.learning_filters(where, args, criteria.point_id, criteria.tag_id, criteria.annotation_status, criteria.review_status)
    condition = " AND ".join(where)
    total = db.execute(links + "SELECT COUNT(*) FROM conversation c WHERE " + condition, [*link_args, *args]).fetchone()[0]
    result["total"] = total
    if not request.limit or not total:
        return result
    offset = min(request.offset, ((total - 1) // request.limit) * request.limit)
    rows = db.execute(links + """SELECT c.conversation_id,c.title,c.updated_at,co.course_name,s.platform_name
        FROM conversation c JOIN course co USING(course_id) JOIN conversation_source s USING(source_id)
        WHERE """ + condition + " ORDER BY c.updated_at DESC,c.conversation_id DESC LIMIT ? OFFSET ?",
                      [*link_args, *args, request.limit, offset])
    items = {r["conversation_id"]: {**dict(r), "matches": []} for r in rows}
    by_id = {(t["kind"], t["id"]): t for t in selected}
    for link in db.execute(links + """SELECT DISTINCT kind,term_id,conversation_id FROM links
        WHERE conversation_id IN (SELECT value FROM json_each(?)) ORDER BY kind,term_id""",
                           [*link_args, json.dumps(list(items))]):
        items[link["conversation_id"]]["matches"].append(by_id[(link["kind"], link["term_id"])])
    result.update(offset=offset, items=list(items.values()))
    return result


def create_association_router(backend):
    router = APIRouter()

    @router.post("/term-associations")
    def lookup(request: AssociationQuery):
        return read_current(backend, lambda db: associations(db, backend, request), "资料正在更新，请重新读取词库关联")

    return router
