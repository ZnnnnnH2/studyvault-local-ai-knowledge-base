"""Named, personal definitions that reopen the existing library query against current data."""
import sqlite3
import unicodedata
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field


class Criteria(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field("", max_length=2000)
    search_mode: Literal["keyword","hybrid"] = "keyword"
    course_id: int | None = Field(None,gt=0)
    source_id: int | None = Field(None,gt=0)
    point_id: int | None = Field(None,gt=0)
    tag_id: int | None = Field(None,gt=0)
    annotation_status: Literal["","open","resolved"] = ""
    review_status: Literal["","due","active","none"] = ""
    favorites_only: bool = False


class CreateSearch(BaseModel):
    name: str = Field(min_length=1,max_length=80)
    criteria: Criteria


class UpdateSearch(BaseModel):
    version: int = Field(gt=0)
    name: str | None = Field(None,min_length=1,max_length=80)
    criteria: Criteria | None = None


REFERENCES = {"course":("course","course_name"),"source":("conversation_source","platform_name"),
              "point":("knowledge_point","point_name"),"tag":("tag","tag_name")}
FROM = """FROM saved_library_search ss
          LEFT JOIN course c ON c.course_id=ss.course_id
          LEFT JOIN conversation_source s ON s.source_id=ss.source_id
          LEFT JOIN knowledge_point p ON p.point_id=ss.point_id
          LEFT JOIN tag t ON t.tag_id=ss.tag_id AND t.owner_id=ss.owner_id"""
COLUMNS = """ss.*,c.course_name AS current_course,s.platform_name AS current_source,p.point_name AS current_point,t.tag_name AS current_tag"""


def name_parts(value):
    name = " ".join(unicodedata.normalize("NFKC",value).split())
    if not name or len(name)>80:
        raise HTTPException(400,"检索名称限 1 至 80 字")
    return {"name":name,"name_key":name.casefold()}


def criteria_values(db, criteria, owner):
    if criteria.search_mode=="hybrid" and criteria.q and (not criteria.q.strip() or len(criteria.q)>300):
        raise HTTPException(400,"中文混合检索的查询限 1 至 300 字，也可留空使用筛选条件")
    values = criteria.model_dump()
    for ref,(table,label) in REFERENCES.items():
        key = ref+"_id"
        values[ref+"_label"] = None
        if values[key] is not None:
            predicate = f"{key}=? AND owner_id=?" if ref=="tag" else f"{key}=?"
            params = (values[key],owner) if ref=="tag" else (values[key],)
            row = db.execute(f"SELECT * FROM {table} WHERE {predicate}",params).fetchone()
            if row is None:
                raise HTTPException(409,"课程、来源、标签或知识点已移除，请重新选择筛选条件")
            if ref=="point" and criteria.course_id and row["course_id"]!=criteria.course_id:
                raise HTTPException(400,"知识点与所选课程不一致")
            values[ref+"_label"] = row[label]
    return values


def describe(row):
    criteria = {key:row[key] for key in Criteria.model_fields}
    criteria["favorites_only"] = bool(criteria["favorites_only"])
    labels = {ref:row["current_"+ref] or row[ref+"_label"] for ref in REFERENCES}
    missing = [ref for ref in REFERENCES if (row[ref+"_label"] is not None or row[ref+"_id"] is not None) and row["current_"+ref] is None]
    return {"search_id":row["search_id"],"name":row["name"],"version":row["version"],"updated_at":row["updated_at"],
            "criteria":criteria,"labels":labels,"missing":missing}


def require(db, owner, search_id, expected=None):
    row = db.execute(f"SELECT {COLUMNS} {FROM} WHERE ss.owner_id=? AND ss.search_id=?",(owner,search_id)).fetchone()
    if not row:
        raise HTTPException(404,"保存的检索已移除或不属于当前用户")
    if expected is not None and row["version"]!=expected:
        raise HTTPException(409,"另一处已更新此检索，请重新载入后再操作")
    return row


def create_saved_search_router(backend):
    router = APIRouter(prefix="/saved-searches")
    owner = backend.DEMO_USER_ID

    @router.get("")
    def searches(q: str = Query("",max_length=80),sort: Literal["updated","name"]="updated",
                 limit: int = Query(12,ge=1,le=100),offset: int=Query(0,ge=0),
                 anchor: str | None=Query(None,max_length=64)):
        term = " ".join(unicodedata.normalize("NFKC",q).split()).casefold()
        where, args = "ss.owner_id=?", [owner]
        if term:
            where+=" AND instr(ss.name_key,?)>0"
            args.append(term)
        order = "ss.updated_at DESC,ss.name_key" if sort=="updated" else "ss.name_key"
        with backend.connect() as db:
            db.execute("BEGIN")
            total = db.execute(f"SELECT COUNT(*) FROM saved_library_search ss WHERE {where}",args).fetchone()[0]
            anchor_found = False
            if anchor:
                target = db.execute(f"SELECT name_key,updated_at FROM saved_library_search ss WHERE {where} AND ss.search_id=?",
                                    [*args,anchor]).fetchone()
                if target:
                    anchor_found = True
                    before = "ss.name_key<?"
                    values = [target["name_key"]]
                    if sort=="updated":
                        before = "(ss.updated_at>? OR (ss.updated_at=? AND ss.name_key<?))"
                        values = [target["updated_at"],target["updated_at"],target["name_key"]]
                    count = db.execute(f"SELECT COUNT(*) FROM saved_library_search ss WHERE {where} AND {before}",
                                       [*args,*values]).fetchone()[0]
                    offset = count//limit*limit
            rows = db.execute(f"SELECT {COLUMNS} {FROM} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                              [*args,limit,offset])
            return {"items":[describe(row) for row in rows],"total":total,"offset":offset,"limit":limit,"anchor_found":anchor_found}

    @router.get("/{search_id}")
    def get_search(search_id: str):
        with backend.connect() as db:
            return describe(require(db,owner,search_id))

    @router.post("")
    def save(payload: CreateSearch):
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            search_id = uuid4().hex
            values = {**name_parts(payload.name),**criteria_values(db,payload.criteria,owner),"owner_id":owner,"search_id":search_id}
            try:
                db.execute(f"INSERT INTO saved_library_search({','.join(values)}) VALUES({','.join('?' for _ in values)})",
                           list(values.values()))
            except sqlite3.IntegrityError as error:
                if db.execute("SELECT 1 FROM saved_library_search WHERE owner_id=? AND name_key=?",(owner,values["name_key"])).fetchone():
                    raise HTTPException(409,"已存在同名检索，请换一个名称") from error
                raise
            return describe(require(db,owner,search_id))

    @router.patch("/{search_id}")
    def update(search_id: str, payload: UpdateSearch):
        if payload.name is None and payload.criteria is None:
            raise HTTPException(400,"请选择要更新的名称或检索条件")
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = require(db,owner,search_id,payload.version)
            changes = name_parts(payload.name) if payload.name is not None else {}
            if payload.criteria is not None:
                changes.update(criteria_values(db,payload.criteria,owner))
            if all(current[key]==value for key,value in changes.items()):
                return describe(current)
            setters = ",".join(f"{key}=?" for key in changes)
            try:
                db.execute(f"""UPDATE saved_library_search SET {setters},version=version+1,
                           updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE owner_id=? AND search_id=?""",
                           [*changes.values(),owner,search_id])
            except sqlite3.IntegrityError as error:
                if "name_key" in changes and db.execute("SELECT 1 FROM saved_library_search WHERE owner_id=? AND name_key=? AND search_id<>?",
                                                       (owner,changes["name_key"],search_id)).fetchone():
                    raise HTTPException(409,"已存在同名检索，请换一个名称") from error
                raise
            return describe(require(db,owner,search_id))

    @router.delete("/{search_id}")
    def delete(search_id: str, version: int=Query(gt=0)):
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            require(db,owner,search_id,version)
            db.execute("DELETE FROM saved_library_search WHERE owner_id=? AND search_id=?",(owner,search_id))
            return {"deleted":True}

    return router
