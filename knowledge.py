"""课程大纲、跨课专题夹与基于当前样本的函数依赖检验。"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import chain, groupby
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from knowledge_search import ascii_pattern, create_search_router, invalidate_index_jobs, normalized
from dependency_review import create_router as create_dependency_router
from folder_messages import read as read_folder_messages
from local_read_snapshot import read_current
from vocabulary_associations import create_association_router
from saved_searches import create_saved_search_router


# Chapter numbers and names follow the supplied teaching slides, including the
# introductory chapter and the two slide files belonging to chapter 3.
CHAPTERS = [
    (0, "关于本课程", "课程介绍 课程考核 课程目标 课程安排"),
    (1, "数据库系统的发展简史", "发展简史 数据管理发展 层次模型 网状模型 三级模式 两级映像 数据独立性"),
    (2, "关系数据模型", "关系模型 关系代数 投影运算 选择运算 笛卡尔积 自然连接 关系演算"),
    (3, "关系数据库标准语言SQL", "SQL SELECT JOIN GROUP_BY HAVING 子查询 数据定义 数据更新 视图"),
    (4, "数据库安全", "数据库安全 数据安全性 身份鉴别 权限 授权 GRANT REVOKE 存取控制"),
    (5, "数据完整性", "数据库完整性 参照完整性 实体完整性 外键 主键 唯一约束 检查约束"),
    (6, "关系数据理论", "关系数据理论 函数依赖 多值依赖 范式 闭包 候选码 候选键 规范化 模式分解 BCNF 3NF"),
    (7, "数据库设计", "数据库设计 需求分析 概念结构 E-R 实体联系 逻辑结构 物理设计"),
    (8, "数据库编程", "数据库编程 存储过程 游标 嵌入式SQL 触发器 JDBC ODBC"),
    (9, "关系数据库存储管理", "存储管理 数据页 缓冲区 堆文件 索引 B+树 B树 散列"),
    (10, "查询优化", "查询优化 执行计划 代价估算 查询处理 EXPLAIN 连接顺序 谓词下推"),
    (11, "数据库恢复技术", "数据库恢复 故障恢复 检查点 日志文件 故障转储 UNDO REDO WAL"),
]


def seed_outline(db: sqlite3.Connection) -> None:
    course = db.execute("SELECT course_id FROM course WHERE course_code='DB'").fetchone()
    if course:
        db.executemany(
            "INSERT OR IGNORE INTO syllabus_chapter(course_id,chapter_no,title,keywords_json,source) "
            "VALUES(?,?,?,?,?)",
            [(course[0], n, title, json.dumps([t.replace("_", " ") for t in terms.split()], ensure_ascii=False),
              "《数据库系统概论》封存课件目录")
             for n, title, terms in CHAPTERS],
        )


def point_statistics(db: sqlite3.Connection, owner: int) -> tuple[list[dict], list[dict]]:
    """Join pre-aggregated point counts so unrelated notes and cards never multiply."""
    rows = [dict(r) for r in db.execute("""
        WITH conversations AS (
            SELECT pc.point_id,pc.conversation_id FROM point_conversation_evidence pc
            JOIN conversation c USING(conversation_id) WHERE c.owner_id=:owner
        ), notes AS (
            SELECT ap.point_id, COUNT(*) AS notes,
                SUM(a.is_resolved=0 AND a.annotation_type IN ('QUESTION','CORRECTION','IMPORTANT')) AS unresolved
            FROM effective_annotation_point ap JOIN annotation a USING(annotation_id)
            JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
            WHERE c.owner_id=:owner AND a.author_id=:owner GROUP BY ap.point_id
        ), cards AS (
            SELECT ep.point_id, COUNT(DISTINCT CASE WHEN r.status='ACTIVE' AND datetime(r.due_at)<=datetime('now')
                    THEN r.review_card_id END) AS overdue, COUNT(l.review_log_id) AS wrong
            FROM effective_card_point ep JOIN review_card r USING(review_card_id)
            JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
            LEFT JOIN review_log l ON l.review_card_id=r.review_card_id AND l.grade='wrong'
            WHERE r.owner_id=:owner AND c.owner_id=:owner GROUP BY ep.point_id
        )
        SELECT p.point_id,p.point_name,p.course_id,co.course_name,
            (SELECT COUNT(*) FROM conversations cv WHERE cv.point_id=p.point_id) AS conversations,
            COALESCE(notes.notes,0)+(SELECT COUNT(*) FROM point_note pn WHERE pn.point_id=p.point_id
                AND pn.author_id=:owner) AS note_count,
            COALESCE(notes.unresolved,0) AS unresolved_count,COALESCE(cards.overdue,0) AS overdue_count,
            COALESCE(cards.wrong,0) AS wrong_count
        FROM knowledge_point p JOIN course co USING(course_id)
        LEFT JOIN notes ON notes.point_id=p.point_id LEFT JOIN cards ON cards.point_id=p.point_id
        ORDER BY conversations DESC,p.point_name,co.course_name
    """, {"owner": owner})]
    for row in rows:
        row["priority"] = 3 * row["unresolved_count"] + 2 * (row["overdue_count"] + row["wrong_count"])
    return rows, sorted(rows, key=lambda r: (-r["priority"], r["point_name"], r["course_name"]))


class FolderInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class FolderChanges(BaseModel):
    add: list[int] = Field(default_factory=list, max_length=1000)
    remove: list[int] = Field(default_factory=list, max_length=1000)


class ChapterInput(BaseModel):
    chapter_no: int = Field(ge=0, le=99)
    title: str = Field(min_length=1, max_length=100)
    keywords: list[str] = Field(default_factory=list, max_length=40)


class OutlineInput(BaseModel):
    course_id: int
    chapters: list[ChapterInput] = Field(min_length=1, max_length=100)
    source: str = Field(default="手工导入目录", min_length=1, max_length=120)


class ChapterAssignmentInput(BaseModel):
    expected_title: str = Field(min_length=1, max_length=100)


class ChapterTermsInput(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    previous: list[str] = Field(max_length=40)
    keywords: list[str] = Field(max_length=40)


def chapter_rows(db, course_id: int) -> list[dict]:
    return [{"chapter_no": r["chapter_no"], "title": r["title"], "keywords": json.loads(r["keywords_json"]),
             "source": r["source"]} for r in db.execute(
        "SELECT * FROM syllabus_chapter WHERE course_id=? ORDER BY chapter_no", (course_id,))]


class ChapterMatcher:
    """Find applicable chapter terms in a single pass, including overlapping labels."""

    def __init__(self, chapters):
        self.terms = defaultdict(list)
        self.single = len(chapters) == 1
        for chapter in chapters:
            for label in dict.fromkeys([chapter["title"], *chapter["keywords"]]):
                term = normalized(label)
                if not term:
                    continue
                bounded = term.isascii() and term[0].isalnum()
                self.terms[term[0]].append((term, bounded, chapter["chapter_no"], label))
        self.starts = re.compile("[" + re.escape("".join(self.terms)) + "]") if self.terms else None
        # Chinese prose often contains full-width commas. Running full NFKC on
        # every message just for those commas is costly. Skip normalization only
        # for unchanged characters, or punctuation whose expansion cannot match
        # any character in a configured term. All other Unicode takes the full path.
        characters = {ch for bucket in self.terms.values() for term,*_ in bucket for ch in term}
        punctuation = "，。！？：；、（）“”‘’《》【】…—·→「」『』"
        safe = []
        for char in punctuation:
            expansion = unicodedata.normalize("NFKC", char).casefold()
            if expansion == char or not characters.intersection(expansion):
                safe.append(char)
        self.needs_normalization = re.compile(r"[^\x00-\x7f\u3400-\u9fff" + re.escape("".join(safe)) + "]")

    def matches(self, text):
        if not self.starts:
            return
        body = normalized(text) if self.needs_normalization.search(text) else text.casefold()
        if self.single:
            # For the few terms in one chapter, C substring scans are cheaper
            # than enumerating every possible starting character in Python.
            for bucket in self.terms.values():
                for term, bounded, chapter, label in bucket:
                    if term in body and (not bounded or ascii_pattern(term).search(body)):
                        yield chapter, label
            return
        for start in self.starts.finditer(body):
            i = start.start()
            for term, bounded, chapter, label in self.terms[start.group()]:
                if not body.startswith(term, i):
                    continue
                if bounded:
                    previous = body[i-1] if i else ""
                    following = body[i+len(term):i+len(term)+1]
                    if _ascii_word(previous) or _ascii_word(following):
                        continue
                yield chapter, label


def _ascii_word(char):
    return char.isascii() and (char.isalnum() or char == "_")


@dataclass
class CourseMatches:
    totals: Counter = field(default_factory=Counter)
    pages: dict = field(default_factory=lambda: defaultdict(list))
    course_total: int = 0
    pending_total: int = 0
    pending_items: list = field(default_factory=list)
    positions: dict = field(default_factory=dict)


ACTIVE_COURSE = "c.owner_id=? AND c.course_id=? AND c.conversation_id NOT IN (SELECT conversation_id FROM archived_conversation)"


def chapter_matches(db, owner, course_id, chapters, limit=0, offset=0, pending_limit=0, anchor=None):
    """Count unique source conversations and retain at most one requested page per group."""
    result = CourseMatches()
    matcher = ChapterMatcher(chapters)
    if not chapters:
        result.course_total = result.pending_total = db.execute(
            "SELECT COUNT(*) FROM conversation c WHERE " + ACTIVE_COURSE, (owner, course_id)).fetchone()[0]
        if pending_limit:
            result.pending_items = [dict(r) for r in db.execute(
                """SELECT c.conversation_id,c.title,s.platform_name FROM conversation c JOIN conversation_source s USING(source_id)
                WHERE """ + ACTIVE_COURSE + " ORDER BY c.updated_at DESC,c.conversation_id LIMIT ? OFFSET ?",
                (owner, course_id, pending_limit, offset))]
        return result
    query = f"""
        SELECT c.conversation_id,c.title,c.summary,s.platform_name,m.message_id,m.seq_no,m.content
        FROM conversation c JOIN conversation_source s USING(source_id) LEFT JOIN message m USING(conversation_id)
        WHERE {ACTIVE_COURSE}
        ORDER BY c.updated_at DESC,c.conversation_id,m.seq_no"""
    numbers = {c["chapter_no"] for c in chapters}
    manual = defaultdict(set)
    for cid, no in db.execute("SELECT conversation_id,chapter_no FROM syllabus_conversation WHERE owner_id=? AND course_id=?",
                              (owner, course_id)):
        if no in numbers:
            manual[cid].add(no)
    point_names = defaultdict(list)
    for cid, kind, spelling, canonical, status in db.execute("""
        SELECT cp.conversation_id,'point',kp.point_name,kp.point_name,cp.status
        FROM conversation_point cp JOIN knowledge_point kp USING(point_id) JOIN conversation c USING(conversation_id)
        WHERE c.owner_id=? AND c.course_id=? AND kp.course_id=c.course_id AND cp.status!='REJECTED'
        UNION SELECT cp.conversation_id,'point_alias',ka.alias_name,kp.point_name,cp.status
        FROM conversation_point cp JOIN knowledge_point kp USING(point_id) JOIN knowledge_point_alias ka USING(point_id)
        JOIN conversation c USING(conversation_id)
        WHERE c.owner_id=? AND c.course_id=? AND ka.course_id=c.course_id AND kp.course_id=c.course_id AND cp.status!='REJECTED'
    """, (owner, course_id, owner, course_id)):
        point_names[cid].append((kind, spelling, canonical, status, None, None))
    for cid, group in groupby(db.execute(query, (owner, course_id)), key=lambda r: r["conversation_id"]):
        head = next(group)
        hits = defaultdict(dict)
        sources = defaultdict(dict)
        first_message, first_seq = {}, {}
        fields = chain((("title", head["title"], None, None, None, None),
                        ("summary", head["summary"] or "", None, None, None, None)),
                       point_names.get(cid, ()),
                       (("message", r["content"] or "", None, None, r["message_id"], r["seq_no"]) for r in chain((head,), group)))
        for kind, text, canonical, status, mid, seq in fields:
            for number, term in matcher.matches(text):
                hits[number][term] = None
                if mid is not None and number not in first_message:
                    first_message[number], first_seq[number] = mid, seq
                if limit and offset <= result.totals[number] < offset + limit:
                    key = (kind, text if canonical else None, canonical, status)
                    sources[number].setdefault(key, {})[term] = None
        manual_chapters = manual.get(cid, ())
        for number in manual_chapters:
            hits.setdefault(number, {})
        result.course_total += 1
        if not hits:
            if offset <= result.pending_total < offset + pending_limit:
                result.pending_items.append({"conversation_id": cid, "title": head["title"], "platform_name": head["platform_name"]})
            result.pending_total += 1
        for number, evidence in hits.items():
            index = result.totals[number]
            if cid == anchor:
                result.positions[number] = index
            result.totals[number] += 1
            if offset <= index < offset+limit:
                result.pages[number].append({"conversation_id":cid, "title":head["title"],
                    "platform_name":head["platform_name"], "matched_message_id":first_message.get(number),
                    "match_seq_no":first_seq.get(number), "matched_terms":sorted(evidence), "manual":number in manual_chapters,
                    "match_sources":[{"type":kind,"spelling":spelling,"canonical":canonical,"status":status,"terms":sorted(terms)}
                                     for (kind,spelling,canonical,status),terms in sources[number].items()]})
    return result


def folder_name(value: str) -> tuple[str, str]:
    name = " ".join(unicodedata.normalize("NFKC", value).split())
    if not name or len(name) > 80:
        raise HTTPException(400, "请输入 1 至 80 字的专题夹名称")
    return name, name.casefold()


def create_router(backend: Any) -> APIRouter:
    router = APIRouter(prefix="/api/knowledge")
    router.include_router(create_search_router(backend))
    router.include_router(create_saved_search_router(backend))
    router.include_router(create_association_router(backend))
    router.include_router(create_dependency_router(backend))
    owner = backend.DEMO_USER_ID
    stale_outline = "资料正在更新，请重新读取课程目录"

    @router.get("/outline")
    def outline(course_id: int | None = None, include_preview: bool = False, chapter_no: int | None = None,
                limit: int = Query(12,ge=1,le=100), offset: int = Query(0, ge=0)):
        def read(db):
            course = db.execute("SELECT course_id,course_name FROM course WHERE course_code='DB'" if course_id is None
                                else "SELECT course_id,course_name FROM course WHERE course_id=?",
                                () if course_id is None else (course_id,)).fetchone()
            if not course:
                raise HTTPException(404, "课程不存在")
            chapters = chapter_rows(db, course["course_id"])
            matches = chapter_matches(db, owner, course["course_id"], chapters, limit if include_preview else 0, offset)
            counts, previews = matches.totals, matches.pages
            for chapter in chapters:
                chapter["conversation_count"] = counts[chapter["chapter_no"]]
            result = {**dict(course), "chapters": chapters, "coverage": {"total": matches.course_total,
                      "assigned": matches.course_total - matches.pending_total, "pending": matches.pending_total}}
            if include_preview and chapters:
                numbers = [ch["chapter_no"] for ch in chapters]
                selected = chapter_no if chapter_no in numbers else next((n for n in numbers if counts[n]),numbers[0])
                result["preview"] = {"chapter_no":selected,"items":previews[selected],"total":counts[selected],
                                     "limit":limit,"offset":offset}
            return result
        return read_current(backend, read, stale_outline)

    @router.get("/outline/{course_id}/{chapter_no}/conversations")
    def chapter_conversations(course_id: int, chapter_no: int, limit: int = Query(20, ge=1, le=100),
                              offset: int = Query(0, ge=0), anchor: int | None = Query(None, gt=0)):
        def read(db):
            chapter = next((c for c in chapter_rows(db, course_id) if c["chapter_no"] == chapter_no), None)
            if chapter is None:
                raise HTTPException(404, "章节不存在")
            matches = chapter_matches(db, owner, course_id, [chapter], limit, offset, anchor=anchor)
            position = matches.positions.get(chapter_no)
            page_offset = position // limit * limit if position is not None else offset
            if page_offset != offset:
                matches = chapter_matches(db, owner, course_id, [chapter], limit, page_offset)
            return {"items": matches.pages[chapter_no], "total": matches.totals[chapter_no], "limit": limit,
                    "offset": page_offset, "anchor_position": position}
        return read_current(backend, read, stale_outline)

    @router.get("/outline/{course_id}/unassigned")
    def unassigned(course_id: int, limit: int = Query(12, ge=1, le=100), offset: int = Query(0, ge=0)):
        def read(db):
            if not db.execute("SELECT 1 FROM course WHERE course_id=?", (course_id,)).fetchone():
                raise HTTPException(404, "课程不存在")
            matches = chapter_matches(db, owner, course_id, chapter_rows(db, course_id), offset=offset, pending_limit=limit)
            return {"items": matches.pending_items, "total": matches.pending_total, "limit": limit, "offset": offset}
        return read_current(backend, read, stale_outline)

    @router.put("/outline/{course_id}/{chapter_no}/assignments/{cid}")
    def assign_chapter(course_id: int, chapter_no: int, cid: int, payload: ChapterAssignmentInput):
        with backend.connect() as db:
            chapter = db.execute("SELECT title FROM syllabus_chapter WHERE course_id=? AND chapter_no=?",
                                 (course_id, chapter_no)).fetchone()
            if not chapter or not db.execute("SELECT 1 FROM conversation c WHERE " + ACTIVE_COURSE + " AND c.conversation_id=?",
                                             (owner, course_id, cid)).fetchone():
                raise HTTPException(404, "本课程中的章节或可见会话已更新")
            if chapter["title"] != payload.expected_title:
                raise HTTPException(409, "目录中的章名已更新，请核对最新章节后再归入")
            created = db.execute("""INSERT OR IGNORE INTO syllabus_conversation(owner_id,course_id,chapter_no,conversation_id)
                VALUES(?,?,?,?)""", (owner, course_id, chapter_no, cid)).rowcount
            return {"created": bool(created), "chapter_no": chapter_no}

    @router.delete("/outline/{course_id}/{chapter_no}/assignments/{cid}")
    def unassign_chapter(course_id: int, chapter_no: int, cid: int):
        with backend.connect() as db:
            removed = db.execute("""DELETE FROM syllabus_conversation
                WHERE owner_id=? AND course_id=? AND chapter_no=? AND conversation_id=?""",
                                 (owner, course_id, chapter_no, cid)).rowcount
            return {"removed": bool(removed)}

    @router.post("/outline")
    def import_outline(payload: OutlineInput):
        with backend.connect() as db:
            if not db.execute("SELECT 1 FROM course WHERE course_id=?", (payload.course_id,)).fetchone():
                raise HTTPException(404, "课程不存在")
            chapters, numbers = [], set()
            for row in payload.chapters:
                title = row.title.strip()
                terms = list(dict.fromkeys(term.strip() for term in row.keywords if term.strip()))
                if not title or not payload.source.strip() or any(len(term) > 80 for term in terms):
                    raise HTTPException(400, "章节标题和来源不能为空，每个匹配词最多 80 字")
                if row.chapter_no in numbers:
                    raise HTTPException(400, f"第 {row.chapter_no} 章重复，请核对目录")
                numbers.add(row.chapter_no)
                chapters.append((payload.course_id, row.chapter_no, title, json.dumps(terms, ensure_ascii=False), payload.source.strip()))
            db.executemany("""INSERT INTO syllabus_chapter(course_id,chapter_no,title,keywords_json,source)
                VALUES(?,?,?,?,?) ON CONFLICT(course_id,chapter_no) DO UPDATE SET title=excluded.title,
                keywords_json=excluded.keywords_json,source=excluded.source""", chapters)
            return {"imported": len(chapters), "course_id": payload.course_id}

    @router.patch("/outline/{course_id}/{chapter_no}/terms")
    def update_terms(course_id: int, chapter_no: int, payload: ChapterTermsInput):
        keywords = list(dict.fromkeys(word.strip() for word in payload.keywords if word.strip()))
        if any(len(word)>80 for word in keywords):
            raise HTTPException(400, "每个匹配词最多 80 字")
        with backend.connect() as db:
            row = db.execute("SELECT title,keywords_json,source FROM syllabus_chapter WHERE course_id=? AND chapter_no=?",
                             (course_id,chapter_no)).fetchone()
            if not row:
                raise HTTPException(404, "本章已移除，请重新读取课程目录")
            previous = json.loads(row["keywords_json"])
            if row["title"] != payload.title or (previous != payload.previous and previous != keywords):
                raise HTTPException(409, {"message":"本章已被更新，可载入最新匹配词后继续编辑。",
                                          "title":row["title"], "keywords":previous})
            if previous != keywords:
                source = row["source"]
                if not source.startswith("手工调整"):
                    source = ("手工调整 · "+source)[:120]
                db.execute("UPDATE syllabus_chapter SET keywords_json=?,source=? WHERE course_id=? AND chapter_no=?",
                           (json.dumps(keywords,ensure_ascii=False),source,course_id,chapter_no))
            return {"keywords":keywords}

    def require_folder(db, fid: int):
        row = db.execute("SELECT folder_id,name FROM topic_folder WHERE folder_id=? AND owner_id=?", (fid, owner)).fetchone()
        if not row:
            raise HTTPException(404, "专题夹不存在")
        return row

    @router.post("/messages/{mid}/folders")
    def update_memberships(mid: int, payload: FolderChanges):
        adding, removing = set(payload.add), set(payload.remove)
        if adding & removing:
            raise HTTPException(400, "同一专题夹的操作重复，请重新选择")
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM message m JOIN conversation c USING(conversation_id) "
                              "WHERE m.message_id=? AND c.owner_id=?", (mid, owner)).fetchone():
                raise HTTPException(404, "消息不存在或无权访问")
            for fid in adding | removing:
                require_folder(db, fid)
            db.executemany("INSERT OR IGNORE INTO topic_folder_message(folder_id,message_id) VALUES(?,?)",
                           [(fid, mid) for fid in adding])
            db.executemany("DELETE FROM topic_folder_message WHERE folder_id=? AND message_id=?",
                           [(fid, mid) for fid in removing])
            return {"saved": True}

    @router.get("/folders")
    def folders(message_id: int | None = None):
        with backend.connect() as db:
            return [dict(r) for r in db.execute("""SELECT f.folder_id,f.name,COUNT(c.conversation_id) AS message_count,
                    COUNT(DISTINCT c.course_id) AS course_count,
                    MAX(CASE WHEN m.message_id=? AND c.owner_id=f.owner_id THEN 1 ELSE 0 END) AS contains_message
                FROM topic_folder f LEFT JOIN topic_folder_message fm USING(folder_id)
                LEFT JOIN message m USING(message_id) LEFT JOIN conversation c ON c.conversation_id=m.conversation_id AND c.owner_id=f.owner_id
                WHERE f.owner_id=? GROUP BY f.folder_id ORDER BY f.name""", (message_id, owner))]

    @router.post("/folders")
    def create_folder(payload: FolderInput):
        name, key = folder_name(payload.name)
        with backend.connect() as db:
            try:
                fid = db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(?,?,?)", (owner, name, key)).lastrowid
            except sqlite3.IntegrityError as e:
                raise HTTPException(409, "已存在同名专题夹") from e
            return {"folder_id": fid, "name": name}

    @router.patch("/folders/{fid}")
    def rename_folder(fid: int, payload: FolderInput):
        name, key = folder_name(payload.name)
        with backend.connect() as db:
            require_folder(db, fid)
            try:
                db.execute("UPDATE topic_folder SET name=?,name_key=? WHERE folder_id=?", (name, key, fid))
            except sqlite3.IntegrityError as e:
                raise HTTPException(409, "已存在同名专题夹") from e
            return {"folder_id": fid, "name": name}

    @router.delete("/folders/{fid}")
    def delete_folder(fid: int):
        with backend.connect() as db:
            require_folder(db, fid)
            db.execute("DELETE FROM topic_folder WHERE folder_id=?", (fid,))
            return {"deleted": True}

    @router.get("/folders/{fid}")
    def folder_detail(fid: int, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                      q: str = Query("", max_length=160), course_id: int | None = Query(None, gt=0)):
        return read_current(backend, lambda db: read_folder_messages(db,require_folder(db,fid),owner,limit,offset,q,course_id),
                            "专题夹正在更新，请重新读取收藏消息")

    @router.put("/folders/{fid}/messages/{mid}")
    def add_message(fid: int, mid: int):
        with backend.connect() as db:
            require_folder(db, fid)
            if not db.execute("SELECT 1 FROM message m JOIN conversation c USING(conversation_id) "
                              "WHERE m.message_id=? AND c.owner_id=?", (mid, owner)).fetchone():
                raise HTTPException(404, "消息不存在或无权访问")
            added = db.execute("INSERT OR IGNORE INTO topic_folder_message(folder_id,message_id) VALUES(?,?)", (fid, mid)).rowcount
            return {"added": bool(added)}

    @router.delete("/folders/{fid}/messages/{mid}")
    def remove_message(fid: int, mid: int):
        with backend.connect() as db:
            require_folder(db, fid)
            removed = db.execute("DELETE FROM topic_folder_message WHERE folder_id=? AND message_id=?", (fid, mid)).rowcount
            return {"removed": bool(removed)}

    return router
