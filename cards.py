"""复习卡：列表、手动做卡、确认和删除、SM-2 复习、统计和导出。

所有函数都接收一个 sqlite3 连接，事务由调用方管理。班级模块会调用 fetch 和 create。
"""
from __future__ import annotations

import csv
import io
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException

import db
import library

OUTCOMES = ("understood", "stuck", "ai_wrong")
STATUSES = ("pending", "active", "dismissed")
ORIGINS = ("analysis", "manual", "teacher")
OUTCOME_LABEL = {"understood": "弄懂了", "stuck": "没懂", "ai_wrong": "AI 答错"}
MIN_EASE = 1.3
MAX_INTERVAL = 365
FRONT_LIMIT, BACK_LIMIT, STUCK_LIMIT = 1000, 8000, 500

CARD_COLUMNS = {"conversation_id", "question_message_id", "answer_message_id", "course_id", "point_id", "front", "back",
                "stuck", "outcome", "origin", "notice_key", "status", "due_at", "interval_days", "ease", "streak",
                "lapses", "uploaded_at", "created_at", "card_key"}

CARD_SELECT = """
SELECT ca.card_id, ca.card_key, ca.conversation_id, cv.title AS conversation_title,
       ca.question_message_id, ca.answer_message_id, ca.course_id, co.course_name, ca.point_id, kp.point_name,
       ca.front, ca.back, ca.stuck, ca.outcome, ca.origin, ca.status, ca.due_at, ca.interval_days, ca.ease,
       ca.streak, ca.lapses, ca.uploaded_at, ca.created_at, ca.notice_key,
       ch.change_id AS change_id, ch.notice_key AS change_notice_key, ch.applied_at AS change_applied_at
FROM card ca
LEFT JOIN conversation cv ON cv.conversation_id = ca.conversation_id
LEFT JOIN course co ON co.course_id = ca.course_id
LEFT JOIN knowledge_point kp ON kp.point_id = ca.point_id
LEFT JOIN card_change ch ON ch.change_id = (SELECT MAX(x.change_id) FROM card_change x
                                            WHERE x.card_id = ca.card_id AND x.undone_at IS NULL)"""


def now() -> str:
    return db.sql_time()


def card_json(row: sqlite3.Row | dict) -> dict[str, Any]:
    card = dict(row)
    change_id = card.pop("change_id")
    notice_key, applied_at = card.pop("change_notice_key"), card.pop("change_applied_at")
    card["change"] = {"change_id": change_id, "notice_key": notice_key, "applied_at": applied_at} if change_id else None
    return card


def fetch(conn: sqlite3.Connection, card_ids: list[int]) -> list[dict[str, Any]]:
    """按给定顺序取卡片 JSON（DESIGN §3.5），不存在的跳过。"""
    ids = [int(i) for i in card_ids]
    if not ids:
        return []
    found: dict[int, dict] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for r in conn.execute(CARD_SELECT + f" WHERE ca.card_id IN ({','.join('?' * len(chunk))})", chunk):
            found[r["card_id"]] = card_json(r)
    return [found[i] for i in ids if i in found]


def get(conn: sqlite3.Connection, card_id: int) -> dict[str, Any]:
    cards = fetch(conn, [card_id])
    if not cards:
        raise HTTPException(404, "卡片不存在或已删除")
    return cards[0]


def create(conn: sqlite3.Connection, **fields: Any) -> int:
    """插入一张卡，返回 card_id。字段名同 card 表；status 为 active 且没给 due_at 时，due_at 取现在。"""
    unknown = set(fields) - CARD_COLUMNS
    if unknown:
        raise ValueError(f"unknown card fields: {sorted(unknown)}")
    fields = {k: v for k, v in fields.items() if v is not None}
    fields.setdefault("status", "active")
    fields.setdefault("outcome", "understood")
    if fields["status"] == "active":
        fields.setdefault("due_at", now())
    if "front" in fields:
        fields["front"] = fields["front"].strip()[:FRONT_LIMIT]
    if "back" in fields:
        fields["back"] = fields["back"].strip()[:BACK_LIMIT]
    if fields.get("stuck") is not None:
        fields["stuck"] = fields["stuck"].strip()[:STUCK_LIMIT] or None
    columns = list(fields)
    return conn.execute(f"INSERT INTO card({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                        [fields[c] for c in columns]).lastrowid


# ---- 列表 -----------------------------------------------------------------

def counts(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        """SELECT COUNT(*) FILTER (WHERE status='pending') AS pending, COUNT(*) FILTER (WHERE status='active') AS active,
                  COUNT(*) FILTER (WHERE status='active' AND due_at <= ?) AS due,
                  COUNT(*) FILTER (WHERE status='dismissed') AS dismissed FROM card""", (now(),)).fetchone()
    return dict(row)


def list_cards(conn: sqlite3.Connection, status: str | None = None, due: int | None = None, outcome: str | None = None,
               course_id: int | None = None, point_id: int | None = None, uploaded: int | None = None,
               origin: str | None = None, q: str | None = None, page: int = 1, size: int = 20) -> dict[str, Any]:
    page, size = library.page_args(page, size)
    where, args = [], []
    if status:
        where.append("ca.status = ?")
        args.append(status)
    if due:
        where.append("ca.status = 'active' AND ca.due_at <= ?")
        args.append(now())
    for column, value in (("outcome", outcome), ("course_id", course_id), ("point_id", point_id), ("origin", origin)):
        if value is not None and value != "":
            where.append(f"ca.{column} = ?")
            args.append(value)
    if uploaded is not None:
        where.append("ca.uploaded_at IS NOT NULL" if uploaded else "ca.uploaded_at IS NULL")
    q = (q or "").strip()
    if q:
        where.append("(" + " OR ".join(f"ca.{c} LIKE ? ESCAPE '\\'" for c in ("front", "back", "stuck")) + ")")
        args += [library.like_pattern(q)] * 3
    sql = "SELECT ca.card_id FROM card ca" + (" WHERE " + " AND ".join(where) if where else "")
    total = conn.execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]
    order = " ORDER BY ca.due_at, ca.card_id" if due else " ORDER BY ca.created_at DESC, ca.card_id DESC"
    ids = [r[0] for r in conn.execute(sql + order + " LIMIT ? OFFSET ?", (*args, size, (page - 1) * size))]
    return library.paged(fetch(conn, ids), total, page, size, counts=counts(conn))


# ---- 手动做卡、修改、确认、删除 ---------------------------------------------

def create_manual(conn: sqlite3.Connection, message_id: int, front: str | None = None, back: str | None = None,
                  stuck: str | None = None, outcome: str | None = None) -> dict[str, Any]:
    """从一条消息做卡：AI 回答配它前面最近的提问，学生提问配它后面第一条回答。"""
    msg = conn.execute(
        """SELECT m.message_id, m.conversation_id, m.seq_no, m.speaker, m.content, c.course_id, c.point_id
           FROM message m JOIN conversation c ON c.conversation_id = m.conversation_id WHERE m.message_id=?""",
        (message_id,)).fetchone()
    if not msg:
        raise HTTPException(404, "消息不存在或已删除")
    if msg["speaker"] == "assistant":
        answer = msg
        question = conn.execute("""SELECT message_id, content FROM message WHERE conversation_id=? AND seq_no<?
                                   AND speaker='user' ORDER BY seq_no DESC LIMIT 1""",
                                (msg["conversation_id"], msg["seq_no"])).fetchone()
    else:
        question = msg
        answer = conn.execute("""SELECT message_id, content FROM message WHERE conversation_id=? AND seq_no>?
                                 AND speaker='assistant' ORDER BY seq_no LIMIT 1""",
                              (msg["conversation_id"], msg["seq_no"])).fetchone()
    front = (front or "").strip() or (question["content"] if question else "")
    back = (back or "").strip() or (answer["content"] if answer else "")
    if not front.strip() or not back.strip():
        raise HTTPException(422, "这条消息找不到对应的提问或回答，请手动填写正面和背面")
    check_fields(outcome=outcome)
    card_id = create(conn, conversation_id=msg["conversation_id"],
                     question_message_id=question["message_id"] if question else None,
                     answer_message_id=answer["message_id"] if answer else None,
                     course_id=msg["course_id"], point_id=msg["point_id"], front=front, back=back, stuck=stuck,
                     outcome=outcome or "understood", origin="manual", status="active")
    return get(conn, card_id)


def check_fields(**fields: Any) -> None:
    if fields.get("outcome") is not None and fields["outcome"] not in OUTCOMES:
        raise HTTPException(422, "结果只能是弄懂了、没懂或 AI 答错")
    if fields.get("status") is not None and fields["status"] not in STATUSES:
        raise HTTPException(422, "状态只能是待确认、复习中或已删除")
    for key, limit in (("front", FRONT_LIMIT), ("back", BACK_LIMIT)):
        if key in fields and fields[key] is not None and not 1 <= len(fields[key].strip()) <= limit:
            raise HTTPException(422, f"{'正面' if key == 'front' else '背面'}不能为空，也不能超过 {limit} 字")
    if fields.get("stuck") is not None and len(fields["stuck"]) > STUCK_LIMIT:
        raise HTTPException(422, f"卡在哪不能超过 {STUCK_LIMIT} 字")


def update(conn: sqlite3.Connection, card_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT course_id, point_id, status FROM card WHERE card_id=?", (card_id,)).fetchone()
    if not row:
        raise HTTPException(404, "卡片不存在或已删除")
    check_fields(**fields)
    sets: dict[str, Any] = {}
    for key in ("front", "back"):
        if fields.get(key) is not None:
            sets[key] = fields[key].strip()
    if "stuck" in fields:
        sets["stuck"] = (fields["stuck"] or "").strip() or None
    if fields.get("outcome") is not None:
        sets["outcome"] = fields["outcome"]
    if {"course_id", "point_id"} & fields.keys():
        sets["course_id"], sets["point_id"] = library.resolve_course_point(
            conn, fields.get("course_id"), fields.get("point_id"), row["course_id"], row["point_id"], set(fields))
    if fields.get("status") is not None:
        sets["status"] = fields["status"]
        if fields["status"] == "active" and row["status"] != "active":
            sets["due_at"] = now()
    if sets:
        conn.execute(f"UPDATE card SET {', '.join(f'{k}=?' for k in sets)} WHERE card_id=?", (*sets.values(), card_id))
    return get(conn, card_id)


def confirm(conn: sqlite3.Connection, card_ids: list[int]) -> dict[str, int]:
    if not card_ids:
        return {"changed": 0}
    marks = ",".join("?" * len(card_ids))
    changed = conn.execute(f"UPDATE card SET status='active', due_at=? WHERE status<>'active' AND card_id IN ({marks})",
                           (now(), *card_ids)).rowcount
    return {"changed": changed}


def dismiss(conn: sqlite3.Connection, card_ids: list[int]) -> dict[str, int]:
    if not card_ids:
        return {"changed": 0}
    marks = ",".join("?" * len(card_ids))
    changed = conn.execute(f"UPDATE card SET status='dismissed' WHERE status<>'dismissed' AND card_id IN ({marks})",
                           card_ids).rowcount
    return {"changed": changed}


# ---- 复习 -----------------------------------------------------------------

def schedule_next(interval_days: int, streak: int, ease: float, grade: str) -> tuple[int, int, float]:
    """二元评分的 SM-2，返回 (下次间隔天数, 连续答对次数, ease)。

    答错：1 天后再来，ease 降 0.2（不低于 1.3），连续答对归零。
    答对：第一次 3 天，之后 max(上次 + 1, round(上次 × ease))，最多 365 天。
    """
    if grade == "wrong":
        return 1, 0, round(max(MIN_EASE, ease - 0.2), 2)
    streak += 1
    interval = 3 if streak == 1 else max(interval_days + 1, round(interval_days * ease))
    return min(interval, MAX_INTERVAL), streak, ease


def review_next(conn: sqlite3.Connection, course_id: int | None = None) -> dict[str, Any]:
    where, args = "status='active' AND due_at <= ?", [now()]
    if course_id is not None:
        where += " AND course_id = ?"
        args.append(course_id)
    remaining = conn.execute(f"SELECT COUNT(*) FROM card WHERE {where}", args).fetchone()[0]
    row = conn.execute(f"SELECT card_id FROM card WHERE {where} ORDER BY due_at, card_id LIMIT 1", args).fetchone()
    return {"card": get(conn, row[0]) if row else None, "remaining": remaining}


REVIEW_COLUMNS = "review_id, reviewed_at, my_answer, grade, interval_before, interval_after"


def review(conn: sqlite3.Connection, card_id: int, grade: str, my_answer: str | None = None,
           at: datetime | None = None) -> dict[str, Any]:
    if grade not in ("correct", "wrong"):
        raise HTTPException(422, "评分只能是答对或答错")
    card = conn.execute("SELECT * FROM card WHERE card_id=?", (card_id,)).fetchone()
    if not card:
        raise HTTPException(404, "卡片不存在或已删除")
    if card["status"] != "active":
        raise HTTPException(409, "这张卡还没确认，确认后才能复习")
    my_answer = (my_answer or "").strip()[:4000] or None
    at = at or datetime.now(timezone.utc)
    interval, streak, ease = schedule_next(card["interval_days"], card["streak"], card["ease"], grade)
    conn.execute("UPDATE card SET interval_days=?, streak=?, ease=?, lapses=lapses+?, due_at=? WHERE card_id=?",
                 (interval, streak, ease, int(grade == "wrong"), db.sql_time(at + timedelta(days=interval)), card_id))
    review_id = conn.execute(
        """INSERT INTO review_log(card_id, reviewed_at, my_answer, grade, interval_before, interval_after, ease_before, ease_after)
           VALUES (?,?,?,?,?,?,?,?)""",
        (card_id, db.sql_time(at), my_answer, grade, card["interval_days"], interval, card["ease"], ease)).lastrowid
    log = dict(conn.execute(f"SELECT {REVIEW_COLUMNS} FROM review_log WHERE review_id=?", (review_id,)).fetchone())
    return {"card": get(conn, card_id), "review": log}


def reviews(conn: sqlite3.Connection, card_id: int) -> list[dict[str, Any]]:
    get(conn, card_id)
    return db.rows(conn.execute(f"SELECT {REVIEW_COLUMNS} FROM review_log WHERE card_id=? ORDER BY reviewed_at DESC, review_id DESC",
                                (card_id,)))


# ---- 统计与导出 -------------------------------------------------------------

def week_starts(weeks: int = 12) -> list[str]:
    today = datetime.now().astimezone().date()
    monday = today - timedelta(days=today.weekday())
    return [(monday - timedelta(weeks=n)).isoformat() for n in range(weeks - 1, -1, -1)]


WEEK = "date({col}, 'localtime', 'weekday 0', '-6 days')"


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    current = now()
    totals = dict(conn.execute(
        """SELECT (SELECT COUNT(*) FROM conversation) AS conversations, (SELECT COUNT(*) FROM message) AS messages,
                  (SELECT COUNT(*) FROM card WHERE status <> 'dismissed') AS cards,
                  (SELECT COUNT(*) FROM card WHERE status = 'active') AS active,
                  (SELECT COUNT(*) FROM card WHERE status = 'active' AND due_at <= ?) AS due,
                  (SELECT COUNT(*) FROM review_log JOIN card USING (card_id) WHERE status <> 'dismissed') AS reviews,
                  (SELECT ROUND(AVG(grade = 'correct') * 100) FROM review_log JOIN card USING (card_id)
                   WHERE status <> 'dismissed') AS correct_rate""", (current,)).fetchone())
    by_point = db.rows(conn.execute("SELECT * FROM point_progress ORDER BY course_id, point_id"))
    by_platform = db.rows(conn.execute(
        """SELECT s.platform, COUNT(*) AS conversations FROM conversation c JOIN source s ON s.source_id = c.source_id
           GROUP BY s.platform ORDER BY conversations DESC, s.platform"""))
    starts = week_starts()
    weeks = {w: {"week_start": w, "new_cards": 0, "reviews": 0, "correct": 0} for w in starts}
    for r in conn.execute(f"""SELECT {WEEK.format(col='created_at')} AS w, COUNT(*) FROM card
                              WHERE status <> 'dismissed' AND date(created_at, 'localtime') >= ? GROUP BY w""", (starts[0],)):
        if r[0] in weeks:
            weeks[r[0]]["new_cards"] = r[1]
    for r in conn.execute(f"""SELECT {WEEK.format(col='reviewed_at')} AS w, COUNT(*), SUM(grade = 'correct')
                              FROM review_log JOIN card USING (card_id)
                              WHERE status <> 'dismissed' AND date(reviewed_at, 'localtime') >= ? GROUP BY w""", (starts[0],)):
        if r[0] in weeks:
            weeks[r[0]]["reviews"], weeks[r[0]]["correct"] = r[1], r[2] or 0
    return {"totals": totals, "by_point": by_point, "by_platform": by_platform, "by_week": [weeks[w] for w in starts]}


def export_csv(conn: sqlite3.Connection) -> str:
    out = io.StringIO()
    out.write("﻿")  # Excel 认 BOM 才按 UTF-8 打开
    writer = csv.writer(out)
    writer.writerow(["卡片编号", "课程", "知识点", "提问", "回答", "卡在哪", "结果", "来源", "下次复习", "间隔天数", "连续答对", "答错次数"])
    ids = [r[0] for r in conn.execute("SELECT card_id FROM card WHERE status='active' ORDER BY course_id, point_id, card_id")]
    for c in fetch(conn, ids):
        writer.writerow([c["card_id"], c["course_name"] or "", c["point_name"] or "", c["front"], c["back"], c["stuck"] or "",
                         OUTCOME_LABEL[c["outcome"]], c["conversation_title"] or "老师补充", c["due_at"] or "",
                         c["interval_days"], c["streak"], c["lapses"]])
    return out.getvalue()


def export_stats_md(conn: sqlite3.Connection) -> str:
    s = stats(conn)
    t = s["totals"]
    rate = "—" if t["correct_rate"] is None else f"{t['correct_rate']:.0f}%"
    lines = ["# 学习统计", "", f"导出时间：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}", "",
             "| 会话 | 消息 | 卡片 | 复习中 | 到期 | 复习次数 | 答对率 |", "| --- | --- | --- | --- | --- | --- | --- |",
             f"| {t['conversations']} | {t['messages']} | {t['cards']} | {t['active']} | {t['due']} | {t['reviews']} | {rate} |",
             "", "## 知识点", "", "| 课程 | 知识点 | 会话 | 卡片 | 没懂 | AI 答错 | 到期 | 复习 | 答对率 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for p in s["by_point"]:
        if not (p["conversations"] or p["cards"] or p["reviews"]):
            continue
        rate = "—" if p["correct_rate"] is None else f"{p['correct_rate']:.0f}%"
        lines.append(f"| {p['course_name']} | {p['point_name']} | {p['conversations']} | {p['cards']} | {p['stuck_cards']} | "
                     f"{p['ai_wrong_cards']} | {p['due_cards']} | {p['reviews']} | {rate} |")
    lines += ["", "## 每周", "", "| 周 | 新卡 | 复习 | 答对 |", "| --- | --- | --- | --- |"]
    lines += [f"| {w['week_start']} | {w['new_cards']} | {w['reviews']} | {w['correct']} |" for w in s["by_week"]]
    lines += ["", "## 来源", "", "| 平台 | 会话 |", "| --- | --- |"]
    lines += [f"| {p['platform']} | {p['conversations']} |" for p in s["by_platform"]]
    return "\n".join(lines) + "\n"
