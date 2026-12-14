"""会话库：导入批次、会话列表与搜索、标签、课程与知识点、来源、批注。

所有函数都接收一个 sqlite3 连接，事务由调用方（db.connect）管理。
出错时抛 HTTPException，detail 是给用户看的一句话。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

import db

COURSES = ["数据库系统概论", "操作系统", "机器学习与数据分析", "程序设计与工程实践"]
KNOWLEDGE_POINTS = {
    "数据库系统概论": ["关系模型与关系代数", "SQL 与查询", "数据库完整性", "规范化与模式设计", "索引与查询优化", "事务与并发", "故障恢复"],
    "操作系统": ["进程与线程", "CPU 调度", "同步与死锁", "内存管理", "文件系统"],
    "机器学习与数据分析": ["模型评估与调优", "过拟合与正则化", "优化与梯度下降", "树模型与集成学习"],
    "程序设计与工程实践": ["软件工程与测试", "Git 与协作", "Python 与调试"],
}
ANNOTATION_KINDS = ("note", "question", "correction")
SNIPPET_RADIUS = 40


def seed(conn: sqlite3.Connection) -> None:
    """预置课程和知识点；已有的不动。"""
    for name in COURSES:
        conn.execute("INSERT OR IGNORE INTO course(course_name) VALUES (?)", (name,))
    for course, points in KNOWLEDGE_POINTS.items():
        course_id = conn.execute("SELECT course_id FROM course WHERE course_name=?", (course,)).fetchone()[0]
        conn.executemany("INSERT OR IGNORE INTO knowledge_point(course_id, point_name) VALUES (?, ?)",
                         [(course_id, p) for p in points])


def page_args(page: int, size: int) -> tuple[int, int]:
    page, size = max(1, int(page)), min(100, max(1, int(size)))
    return page, size


def paged(items: list[dict], total: int, page: int, size: int, **extra: Any) -> dict[str, Any]:
    return {"items": items, "total": total, "page": page, "size": size, **extra}


def to_sql_time(value: Any) -> str | None:
    """导入器给的 ISO 时间（可能带时区、带 Z）统一成 UTC 文本；认不出就是 None。"""
    if value in (None, ""):
        return None
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return db.sql_time(moment)


# ---- 导入 -----------------------------------------------------------------

def clean_messages(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages or []:
        content = (m.get("content") or "").strip()
        if m.get("speaker") in ("user", "assistant") and content:
            out.append({"speaker": m["speaker"], "content": content, "created_at": to_sql_time(m.get("created_at"))})
    return out


def store_conversations(conn: sqlite3.Connection, conversations: list[dict], file_name: str,
                        errors: list[str] | None = None) -> dict[str, Any]:
    """把解析好的会话写成一个批次。

    已有的会话（同来源 + 同编号）：新消息比库里多、而且前面逐条一致，就把多出来的续上，算 updated；
    否则算 skipped。一条都没新建也没续上时，不留这个批次。
    """
    errors = list(errors or [])
    file_name = (file_name or "导入")[:200]
    batch_id = conn.execute("INSERT INTO import_batch(file_name) VALUES (?)", (file_name,)).lastrowid
    sources = {r["platform"]: r["source_id"] for r in conn.execute("SELECT source_id, platform FROM source")}
    added = updated = skipped = 0
    touched: list[int] = []
    for conv in conversations:
        source_id = sources.get(conv.get("platform"))
        external_id = str(conv.get("external_id") or "").strip()
        messages = clean_messages(conv.get("messages"))
        if source_id is None or not external_id or not messages:
            continue
        existing = conn.execute("SELECT conversation_id FROM conversation WHERE source_id=? AND external_id=?",
                                (source_id, external_id)).fetchone()
        if existing:
            conversation_id = existing[0]
            old = conn.execute("SELECT speaker, content FROM message WHERE conversation_id=? ORDER BY seq_no",
                               (conversation_id,)).fetchall()
            same_prefix = all(o["speaker"] == n["speaker"] and o["content"] == n["content"] for o, n in zip(old, messages))
            if len(messages) <= len(old) or not same_prefix:
                skipped += 1
                continue
            insert_messages(conn, conversation_id, batch_id, messages[len(old):], start=len(old) + 1)
            updated += 1
        else:
            title = re.sub(r"\s+", " ", conv.get("title") or "").strip()[:200] or messages[0]["content"][:60].strip() or "未命名会话"
            started = to_sql_time(conv.get("started_at")) or messages[0]["created_at"]
            conversation_id = conn.execute(
                "INSERT INTO conversation(source_id, batch_id, external_id, title, started_at) VALUES (?,?,?,?,?)",
                (source_id, batch_id, external_id, title, started)).lastrowid
            insert_messages(conn, conversation_id, batch_id, messages, start=1)
            added += 1
        if conversation_id not in touched:
            touched.append(conversation_id)
    if added or updated:
        conn.execute("UPDATE import_batch SET added=?, updated=?, skipped=? WHERE batch_id=?",
                     (added, updated, skipped, batch_id))
    else:
        conn.execute("DELETE FROM import_batch WHERE batch_id=?", (batch_id,))
        batch_id = None
    return {"batch_id": batch_id, "file_name": file_name, "added": added, "updated": updated, "skipped": skipped,
            "conversation_ids": touched, "errors": errors}


def insert_messages(conn: sqlite3.Connection, conversation_id: int, batch_id: int, messages: list[dict], start: int) -> None:
    conn.executemany(
        "INSERT INTO message(conversation_id, batch_id, seq_no, speaker, content, created_at) VALUES (?,?,?,?,?,?)",
        [(conversation_id, batch_id, start + i, m["speaker"], m["content"], m["created_at"]) for i, m in enumerate(messages)])


BATCH_SELECT = """
SELECT b.batch_id, b.file_name, b.imported_at, b.added, b.updated, b.skipped,
       (SELECT COUNT(*) FROM conversation c WHERE c.batch_id = b.batch_id) AS conversations,
       (SELECT COUNT(*) FROM message m WHERE m.batch_id = b.batch_id) AS messages
FROM import_batch b"""


def list_batches(conn: sqlite3.Connection, page: int = 1, size: int = 20) -> dict[str, Any]:
    page, size = page_args(page, size)
    total = conn.execute("SELECT COUNT(*) FROM import_batch").fetchone()[0]
    items = db.rows(conn.execute(BATCH_SELECT + " ORDER BY b.imported_at DESC, b.batch_id DESC LIMIT ? OFFSET ?",
                                 (size, (page - 1) * size)))
    return paged(items, total, page, size)


def delete_batch(conn: sqlite3.Connection, batch_id: int) -> dict[str, int]:
    """撤销一次导入：它新建的会话（连同后来续上的消息）和它续到旧会话上的消息都删掉。"""
    if not conn.execute("SELECT 1 FROM import_batch WHERE batch_id=?", (batch_id,)).fetchone():
        raise HTTPException(404, "导入记录不存在或已撤销")
    conversations = conn.execute("SELECT COUNT(*) FROM conversation WHERE batch_id=?", (batch_id,)).fetchone()[0]
    messages = conn.execute(
        """SELECT COUNT(*) FROM message WHERE batch_id=?
           OR conversation_id IN (SELECT conversation_id FROM conversation WHERE batch_id=?)""",
        (batch_id, batch_id)).fetchone()[0]
    conn.execute("DELETE FROM import_batch WHERE batch_id=?", (batch_id,))
    return {"conversations": conversations, "messages": messages}


# ---- 会话 -----------------------------------------------------------------

CONVERSATION_SELECT = """
SELECT c.conversation_id, c.title, s.platform, c.started_at, c.course_id, co.course_name,
       c.point_id, kp.point_name, c.analyzed_at,
       (SELECT COUNT(*) FROM message m WHERE m.conversation_id = c.conversation_id) AS messages,
       (SELECT COUNT(*) FROM card ca WHERE ca.conversation_id = c.conversation_id AND ca.status <> 'dismissed') AS cards
FROM conversation c
JOIN source s ON s.source_id = c.source_id
LEFT JOIN course co ON co.course_id = c.course_id
LEFT JOIN knowledge_point kp ON kp.point_id = c.point_id"""


def attach_tags(conn: sqlite3.Connection, items: list[dict]) -> list[dict]:
    if not items:
        return items
    ids = [i["conversation_id"] for i in items]
    tags: dict[int, list[dict]] = {i: [] for i in ids}
    for r in conn.execute(
            f"""SELECT ct.conversation_id, t.tag_id, t.tag_name FROM conversation_tag ct JOIN tag t ON t.tag_id = ct.tag_id
                WHERE ct.conversation_id IN ({','.join('?' * len(ids))}) ORDER BY t.tag_name""", ids):
        tags[r["conversation_id"]].append({"tag_id": r["tag_id"], "tag_name": r["tag_name"]})
    for item in items:
        item["tags"] = tags[item["conversation_id"]]
        item.setdefault("snippet", None)
    return items


def like_pattern(q: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"


def fts_phrase(q: str) -> str:
    return '"' + q.replace('"', '""') + '"'


def snippet_of(content: str, q: str) -> str:
    pos = content.lower().find(q.lower())
    if pos < 0:
        return content[:SNIPPET_RADIUS * 2].replace("\n", " ")
    start, end = max(0, pos - SNIPPET_RADIUS), min(len(content), pos + len(q) + SNIPPET_RADIUS)
    text = content[start:end].replace("\n", " ")
    return ("…" if start else "") + text + ("…" if end < len(content) else "")


def message_hits(q: str) -> tuple[str, str]:
    """命中 q 的消息的子查询（返回 message_id, conversation_id, seq_no）和参数，按长度选 FTS 或 LIKE。"""
    if len(q) >= 3:
        return ("SELECT m.message_id, m.conversation_id, m.seq_no FROM message_fts f JOIN message m ON m.message_id = f.rowid "
                "WHERE message_fts MATCH ?", fts_phrase(q))
    return ("SELECT m.message_id, m.conversation_id, m.seq_no FROM message m WHERE m.content LIKE ? ESCAPE '\\'",
            like_pattern(q))


def list_conversations(conn: sqlite3.Connection, q: str | None = None, course_id: int | None = None,
                       point_id: int | None = None, tag_id: int | None = None, platform: str | None = None,
                       analyzed: int | None = None, page: int = 1, size: int = 20) -> dict[str, Any]:
    page, size = page_args(page, size)
    where, args = [], []
    q = (q or "").strip()
    if q:
        hits, arg = message_hits(q)
        where.append(f"(c.conversation_id IN (SELECT conversation_id FROM ({hits})) OR c.title LIKE ? ESCAPE '\\')")
        args += [arg, like_pattern(q)]
    if course_id is not None:
        where.append("c.course_id = ?")
        args.append(course_id)
    if point_id is not None:
        where.append("c.point_id = ?")
        args.append(point_id)
    if tag_id is not None:
        where.append("EXISTS (SELECT 1 FROM conversation_tag ct WHERE ct.conversation_id = c.conversation_id AND ct.tag_id = ?)")
        args.append(tag_id)
    if platform:
        where.append("s.platform = ?")
        args.append(platform)
    if analyzed is not None:
        where.append("c.analyzed_at IS NOT NULL" if analyzed else "c.analyzed_at IS NULL")
    sql = CONVERSATION_SELECT + (" WHERE " + " AND ".join(where) if where else "")
    total = conn.execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]
    items = db.rows(conn.execute(sql + " ORDER BY c.started_at IS NULL, c.started_at DESC, c.conversation_id DESC LIMIT ? OFFSET ?",
                                 (*args, size, (page - 1) * size)))
    attach_tags(conn, items)
    if q and items:
        hits, arg = message_hits(q)
        ids = [i["conversation_id"] for i in items]
        first = {}
        for r in conn.execute(
                f"""SELECT h.conversation_id, m.content FROM ({hits}) h JOIN message m ON m.message_id = h.message_id
                    WHERE h.conversation_id IN ({','.join('?' * len(ids))}) ORDER BY h.conversation_id, h.seq_no""",
                (arg, *ids)):
            first.setdefault(r["conversation_id"], r["content"])
        for item in items:
            item["snippet"] = snippet_of(first[item["conversation_id"]], q) if item["conversation_id"] in first else None
    return paged(items, total, page, size)


def get_conversation_row(conn: sqlite3.Connection, conversation_id: int) -> dict[str, Any]:
    row = conn.execute(CONVERSATION_SELECT + " WHERE c.conversation_id = ?", (conversation_id,)).fetchone()
    if not row:
        raise HTTPException(404, "会话不存在或已删除")
    return attach_tags(conn, [dict(row)])[0]


def get_conversation(conn: sqlite3.Connection, conversation_id: int) -> dict[str, Any]:
    import cards
    conversation = get_conversation_row(conn, conversation_id)
    messages = db.rows(conn.execute(
        "SELECT message_id, seq_no, speaker, content, created_at FROM message WHERE conversation_id=? ORDER BY seq_no",
        (conversation_id,)))
    notes: dict[int, list[dict]] = {}
    for r in conn.execute(
            """SELECT a.message_id, a.annotation_id, a.kind, a.content, a.author, a.created_at FROM annotation a
               JOIN message m ON m.message_id = a.message_id WHERE m.conversation_id=? ORDER BY a.annotation_id""",
            (conversation_id,)):
        r = dict(r)
        notes.setdefault(r.pop("message_id"), []).append(r)
    for m in messages:
        m["annotations"] = notes.get(m["message_id"], [])
    card_ids = [r[0] for r in conn.execute(
        "SELECT card_id FROM card WHERE conversation_id=? AND status <> 'dismissed' ORDER BY card_id", (conversation_id,))]
    return {"conversation": conversation, "messages": messages, "cards": cards.fetch(conn, card_ids)}


def resolve_course_point(conn: sqlite3.Connection, course_id: int | None, point_id: int | None,
                         old_course: int | None, old_point: int | None, given: set[str]) -> tuple[int | None, int | None]:
    """合并新旧课程和知识点：只给知识点就跟着它的课程走；换了课程而知识点不在新课里就清空。"""
    course = course_id if "course_id" in given else old_course
    point = point_id if "point_id" in given else old_point
    if course is not None and not conn.execute("SELECT 1 FROM course WHERE course_id=?", (course,)).fetchone():
        raise HTTPException(404, "课程不存在，请刷新后重选")
    if point is not None:
        owner = conn.execute("SELECT course_id FROM knowledge_point WHERE point_id=?", (point,)).fetchone()
        if not owner:
            raise HTTPException(404, "知识点不存在，请刷新后重选")
        if "point_id" in given and "course_id" not in given:
            course = owner[0]
        elif owner[0] != course:
            if "point_id" in given:
                raise HTTPException(422, "知识点不属于这门课，请重新选择")
            point = None
    return course, point


def update_conversation(conn: sqlite3.Connection, conversation_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT course_id, point_id FROM conversation WHERE conversation_id=?", (conversation_id,)).fetchone()
    if not row:
        raise HTTPException(404, "会话不存在或已删除")
    if "title" in fields:
        title = re.sub(r"\s+", " ", fields["title"] or "").strip()
        if not title:
            raise HTTPException(422, "标题不能为空")
        conn.execute("UPDATE conversation SET title=? WHERE conversation_id=?", (title[:200], conversation_id))
    if {"course_id", "point_id"} & fields.keys():
        course, point = resolve_course_point(conn, fields.get("course_id"), fields.get("point_id"),
                                             row["course_id"], row["point_id"], set(fields))
        conn.execute("UPDATE conversation SET course_id=?, point_id=? WHERE conversation_id=?", (course, point, conversation_id))
        # 跟着会话归类的卡（课程、知识点和会话原来一样）一起改。
        conn.execute("""UPDATE card SET course_id=?, point_id=? WHERE conversation_id=? AND origin <> 'teacher'
                        AND course_id IS ? AND point_id IS ?""",
                     (course, point, conversation_id, row["course_id"], row["point_id"]))
    return get_conversation_row(conn, conversation_id)


# ---- 标签 -----------------------------------------------------------------

def clean_tag(name: str) -> str:
    name = re.sub(r"\s+", " ", name or "").strip().lstrip("#").strip()
    return name[:30]


def ensure_tag(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    name = clean_tag(name)
    if not name:
        raise HTTPException(422, "标签名不能为空")
    conn.execute("INSERT OR IGNORE INTO tag(tag_name) VALUES (?)", (name,))
    return dict(conn.execute("SELECT tag_id, tag_name FROM tag WHERE tag_name=?", (name,)).fetchone())


def add_tag(conn: sqlite3.Connection, conversation_id: int, name: str, origin: str = "manual") -> dict[str, Any]:
    if not conn.execute("SELECT 1 FROM conversation WHERE conversation_id=?", (conversation_id,)).fetchone():
        raise HTTPException(404, "会话不存在或已删除")
    tag = ensure_tag(conn, name)
    if origin == "manual":
        # 手动加上分析出的标签，就当成手动的，重新分析时不再删掉。
        conn.execute("""INSERT INTO conversation_tag(conversation_id, tag_id, origin) VALUES (?,?,'manual')
                        ON CONFLICT DO UPDATE SET origin='manual'""", (conversation_id, tag["tag_id"]))
    else:
        conn.execute("INSERT OR IGNORE INTO conversation_tag(conversation_id, tag_id, origin) VALUES (?,?,?)",
                     (conversation_id, tag["tag_id"], origin))
    return tag


def remove_tag(conn: sqlite3.Connection, conversation_id: int, tag_id: int) -> dict[str, int]:
    removed = conn.execute("DELETE FROM conversation_tag WHERE conversation_id=? AND tag_id=?",
                           (conversation_id, tag_id)).rowcount
    if not removed:
        raise HTTPException(404, "这段会话没有这个标签")
    conn.execute("DELETE FROM tag WHERE tag_id=? AND NOT EXISTS (SELECT 1 FROM conversation_tag WHERE tag_id=?)",
                 (tag_id, tag_id))
    return {"removed": removed}


def list_tags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return db.rows(conn.execute(
        """SELECT t.tag_id, t.tag_name, COUNT(ct.conversation_id) AS conversations FROM tag t
           LEFT JOIN conversation_tag ct ON ct.tag_id = t.tag_id GROUP BY t.tag_id
           ORDER BY conversations DESC, t.tag_name"""))


# ---- 课程、知识点、来源 ----------------------------------------------------

def list_courses(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    courses = db.rows(conn.execute("SELECT course_id, course_name FROM course ORDER BY course_id"))
    points: dict[int, list[dict]] = {}
    for r in conn.execute("SELECT point_id, course_id, point_name FROM knowledge_point ORDER BY point_id"):
        points.setdefault(r["course_id"], []).append({"point_id": r["point_id"], "point_name": r["point_name"]})
    for c in courses:
        c["points"] = points.get(c["course_id"], [])
    return courses


def clean_name(name: str, limit: int = 60) -> str:
    return re.sub(r"\s+", " ", name or "").strip()[:limit]


def add_course(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    name = clean_name(name)
    if not name:
        raise HTTPException(422, "课程名不能为空")
    if conn.execute("SELECT 1 FROM course WHERE course_name=?", (name,)).fetchone():
        raise HTTPException(409, "已有同名课程")
    course_id = conn.execute("INSERT INTO course(course_name) VALUES (?)", (name,)).lastrowid
    return {"course_id": course_id, "course_name": name, "points": []}


def ensure_point(conn: sqlite3.Connection, course_id: int, name: str) -> int:
    conn.execute("INSERT OR IGNORE INTO knowledge_point(course_id, point_name) VALUES (?,?)", (course_id, name))
    return conn.execute("SELECT point_id FROM knowledge_point WHERE course_id=? AND point_name=?", (course_id, name)).fetchone()[0]


def add_point(conn: sqlite3.Connection, course_id: int, name: str) -> dict[str, Any]:
    name = clean_name(name)
    if not name:
        raise HTTPException(422, "知识点名不能为空")
    if not conn.execute("SELECT 1 FROM course WHERE course_id=?", (course_id,)).fetchone():
        raise HTTPException(404, "课程不存在，请刷新后重试")
    if conn.execute("SELECT 1 FROM knowledge_point WHERE course_id=? AND point_name=?", (course_id, name)).fetchone():
        raise HTTPException(409, "这门课已有同名知识点")
    point_id = conn.execute("INSERT INTO knowledge_point(course_id, point_name) VALUES (?,?)", (course_id, name)).lastrowid
    return {"point_id": point_id, "point_name": name, "course_id": course_id}


def list_sources(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return db.rows(conn.execute(
        """SELECT s.source_id, s.platform, COUNT(c.conversation_id) AS conversations FROM source s
           LEFT JOIN conversation c ON c.source_id = s.source_id GROUP BY s.source_id ORDER BY s.source_id"""))


# ---- 批注 -----------------------------------------------------------------

def check_annotation(kind: str | None, content: str | None) -> None:
    if kind is not None and kind not in ANNOTATION_KINDS:
        raise HTTPException(422, "批注类型只能是笔记、疑问或纠错")
    if content is not None and not 1 <= len(content.strip()) <= 2000:
        raise HTTPException(422, "批注内容不能为空，也不能超过 2000 字")


def add_annotation(conn: sqlite3.Connection, message_id: int, kind: str, content: str, author: str = "me") -> int:
    check_annotation(kind, content)
    if not conn.execute("SELECT 1 FROM message WHERE message_id=?", (message_id,)).fetchone():
        raise HTTPException(404, "消息不存在或已删除")
    return conn.execute("INSERT INTO annotation(message_id, kind, content, author) VALUES (?,?,?,?)",
                        (message_id, kind, content.strip(), author)).lastrowid


def get_annotation(conn: sqlite3.Connection, annotation_id: int) -> dict[str, Any]:
    row = conn.execute("""SELECT annotation_id, message_id, kind, content, author, created_at, updated_at
                          FROM annotation WHERE annotation_id=?""", (annotation_id,)).fetchone()
    if not row:
        raise HTTPException(404, "批注不存在或已删除")
    return dict(row)


def update_annotation(conn: sqlite3.Connection, annotation_id: int, kind: str | None = None,
                      content: str | None = None) -> dict[str, Any]:
    get_annotation(conn, annotation_id)
    check_annotation(kind, content)
    conn.execute("""UPDATE annotation SET kind=COALESCE(?, kind), content=COALESCE(?, content), updated_at=datetime('now')
                    WHERE annotation_id=?""", (kind, content.strip() if content is not None else None, annotation_id))
    return get_annotation(conn, annotation_id)


def delete_annotation(conn: sqlite3.Connection, annotation_id: int) -> dict[str, int]:
    if not conn.execute("DELETE FROM annotation WHERE annotation_id=?", (annotation_id,)).rowcount:
        raise HTTPException(404, "批注不存在或已删除")
    return {"deleted": 1}
