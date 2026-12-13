"""小组勘误与学情简报（小组服务一侧）。

勘误是组里核实过的一条 AI 错误说法：知识点、错误说法、正确说法、依据。
任何成员都能提交；提交人自动算一票“同意”，再有一名成员同意，或者小组创建者（通常是助教或组长）同意，
就成为“已确认”。有人提出异议且异议票不少于同意票时，显示为“有争议”。状态不存，由视图按投票算出。

成员拿到已确认的勘误后在自己电脑上回扫个人库，只把数量报回来：几处回答、几条笔记、几张复习卡、是否已修订。
小组这边看不到是哪段会话。

简报把共性问题汇总和勘误合在一页里，给老师或助教看：卡住人数最多的知识点、
影响人数最多的 AI 错误、还没人整理成勘误的多人 AI 答错。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import Header, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints

import group_insights

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class ErratumIn(BaseModel):
    course: Short
    point: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    wrong_claim: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=200)]
    correct_claim: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=400)]
    basis: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


class Vote(BaseModel):
    verdict: Literal["agree", "dispute"]


class ScanReport(BaseModel):
    answers: int = Field(ge=0, le=10000)
    notes: int = Field(0, ge=0, le=10000)
    cards: int = Field(0, ge=0, le=10000)
    fixed: bool = False


DDL = """
CREATE TABLE IF NOT EXISTS erratum (
    erratum_id INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL REFERENCES study_group ON DELETE CASCADE,
    erratum_key TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    author_id INTEGER NOT NULL REFERENCES group_member ON DELETE CASCADE,
    course TEXT NOT NULL,
    point TEXT,
    topic_key TEXT NOT NULL,
    claim_key TEXT NOT NULL,
    wrong_claim TEXT NOT NULL CHECK(length(wrong_claim) BETWEEN 4 AND 200),
    correct_claim TEXT NOT NULL CHECK(length(correct_claim) BETWEEN 4 AND 400),
    basis TEXT CHECK(basis IS NULL OR length(basis) <= 200),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    withdrawn_at TEXT
);
-- 同一知识点下同一句错误说法只留一条（撤回的不算），重复提交改为投同意票。
CREATE UNIQUE INDEX IF NOT EXISTS erratum_live_claim ON erratum(group_id, topic_key, claim_key) WHERE withdrawn_at IS NULL;
CREATE TABLE IF NOT EXISTS erratum_vote (
    erratum_id INTEGER NOT NULL REFERENCES erratum ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES group_member ON DELETE CASCADE,
    verdict TEXT NOT NULL CHECK(verdict IN ('agree','dispute')),
    voted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(erratum_id, member_id)
);
-- 回扫结果只有数量。每名成员对每条勘误一行，重扫覆盖。
CREATE TABLE IF NOT EXISTS erratum_report (
    erratum_id INTEGER NOT NULL REFERENCES erratum ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES group_member ON DELETE CASCADE,
    answers INTEGER NOT NULL CHECK(answers >= 0),
    notes INTEGER NOT NULL DEFAULT 0 CHECK(notes >= 0),
    cards INTEGER NOT NULL DEFAULT 0 CHECK(cards >= 0),
    fixed INTEGER NOT NULL DEFAULT 0 CHECK(fixed IN (0,1)),
    reported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(erratum_id, member_id)
);
DROP VIEW IF EXISTS erratum_state;
CREATE VIEW erratum_state AS
WITH votes AS (
    SELECT v.erratum_id,
           SUM(v.verdict = 'agree') AS agree,
           SUM(v.verdict = 'dispute') AS dispute,
           MAX(v.verdict = 'agree' AND m.role = 'owner') AS owner_agrees
    FROM erratum_vote v JOIN group_member m ON m.member_id = v.member_id AND m.active = 1
    GROUP BY v.erratum_id
), hits AS (
    SELECT erratum_id, COUNT(*) AS reported, SUM(answers > 0) AS hit_members,
           SUM(answers) AS answers, SUM(notes) AS notes, SUM(cards) AS cards,
           SUM(answers > 0 AND fixed = 1) AS fixed_members
    FROM erratum_report GROUP BY erratum_id
)
SELECT e.*, COALESCE(v.agree, 0) AS agree, COALESCE(v.dispute, 0) AS dispute,
       CASE WHEN e.withdrawn_at IS NOT NULL THEN 'withdrawn'
            WHEN COALESCE(v.dispute, 0) > 0 AND v.dispute >= COALESCE(v.agree, 0) THEN 'disputed'
            WHEN (COALESCE(v.agree, 0) >= 2 OR v.owner_agrees) AND COALESCE(v.agree, 0) > COALESCE(v.dispute, 0) THEN 'confirmed'
            ELSE 'pending' END AS status,
       COALESCE(h.reported, 0) AS reported, COALESCE(h.hit_members, 0) AS hit_members,
       COALESCE(h.answers, 0) AS hit_answers, COALESCE(h.notes, 0) AS hit_notes,
       COALESCE(h.cards, 0) AS hit_cards, COALESCE(h.fixed_members, 0) AS fixed_members
FROM erratum e LEFT JOIN votes v USING(erratum_id) LEFT JOIN hits h USING(erratum_id);
"""

PUBLIC = ("erratum_key", "course", "point", "wrong_claim", "correct_claim", "basis", "created_at", "status",
          "agree", "dispute", "reported", "hit_members", "hit_answers", "hit_notes", "hit_cards", "fixed_members")


def migrate(db) -> None:
    """Older group databases have no roles: the first member of each group created it."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(group_member)")}
    if "role" not in columns:
        db.execute("ALTER TABLE group_member ADD COLUMN role TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('owner','member'))")
        db.execute("""UPDATE group_member SET role='owner' WHERE member_id IN
                      (SELECT MIN(member_id) FROM group_member GROUP BY group_id)""")
    db.executescript(DDL)


def claim_key(text: str) -> str:
    return group_insights.fold(text)[:200]


def rows(db, group_id: int, reader: int, where: str = "", args: tuple = ()) -> list[dict[str, Any]]:
    out = []
    for r in db.execute(f"""SELECT s.*, (s.author_id = ?) AS mine, v.verdict AS my_vote,
                                   rep.answers AS my_answers, rep.fixed AS my_fixed
                            FROM erratum_state s
                            LEFT JOIN erratum_vote v ON v.erratum_id = s.erratum_id AND v.member_id = ?
                            LEFT JOIN erratum_report rep ON rep.erratum_id = s.erratum_id AND rep.member_id = ?
                            WHERE s.group_id = ? AND s.withdrawn_at IS NULL {where}
                            ORDER BY s.status = 'confirmed' DESC, s.hit_members DESC, s.agree DESC, s.erratum_id DESC""",
                         (reader, reader, reader, group_id, *args)):
        item = {k: r[k] for k in PUBLIC}
        item.update(mine=bool(r["mine"]), my_vote=r["my_vote"],
                    my_report=None if r["my_answers"] is None else {"answers": r["my_answers"], "fixed": bool(r["my_fixed"])})
        out.append(item)
    return out


def brief(db, group_id: int, reader: int, days: int, course: str | None) -> dict[str, Any]:
    data = group_insights.summary(db, group_id, reader, course)
    errata = [e for e in rows(db, group_id, reader) if not course or e["course"] == course]
    confirmed = [e for e in errata if e["status"] == "confirmed"]
    confirmed.sort(key=lambda e: (-e["hit_members"], -e["agree"], -e["hit_cards"]))
    covered_topics = {group_insights.topic_key(e["course"], e["point"]) for e in errata}
    # Multi-member AI errors nobody has turned into an erratum yet: the TA's to-do list.
    untriaged = [c for c in data["shared_errors"] if group_insights.topic_key(c["course"], c["point"]) not in covered_topics]
    recent = db.execute("""SELECT COUNT(*) AS items, COUNT(DISTINCT i.member_id) AS members FROM shared_issue i
                           JOIN group_member m USING(member_id)
                           WHERE m.group_id = ? AND i.synced_at >= datetime('now', ?) AND (? IS NULL OR i.course = ?)""",
                        (group_id, f"-{days} days", course, course)).fetchone()
    stuck = [t for t in data["topics"] if t["stuck"] >= 1][:3]
    return {
        "days": days, "course": course, "members": data["members"], "synced_members": data["synced_members"],
        "recent": dict(recent), "errata": len(errata),
        "top_stuck": [{k: t[k] for k in ("course", "point", "stuck", "cleared", "question", "correction", "card")}
                      | {"example": next((c["text"] for c in t["clusters"] if c["family"] == "question"), None)} for t in stuck],
        "top_errata": confirmed[:3],
        "pending_errata": [e for e in errata if e["status"] in ("pending", "disputed")],
        "untriaged": untriaged[:5],
    }


def brief_markdown(name: str, b: dict[str, Any]) -> str:
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    scope = f"{b['course']} · " if b["course"] else ""
    lines = [f"# {name} · 学情简报（{stamp}）", "",
             f"{scope}{b['members']} 名成员中 {b['synced_members']} 人同步了错题本；"
             f"近 {b['days']} 天有 {b['recent']['members']} 人更新，共 {b['recent']['items']} 条。只统计人数，不列出成员。", "",
             "## 卡住人数最多的知识点", ""]
    if b["top_stuck"]:
        for i, t in enumerate(b["top_stuck"], 1):
            lines.append(f"{i}. **{t['point'] or '未归类'}**（{t['course']}）：{t['stuck']} 人未掌握，{t['cleared']} 人已掌握")
            if t["example"]:
                lines.append(f"   - 典型问题：{group_insights.TEMPLATE.sub('', t['example']).strip()}")
    else:
        lines.append("暂无。")
    lines += ["", "## AI 最常说错的地方（已确认的勘误）", ""]
    if b["top_errata"]:
        for i, e in enumerate(b["top_errata"], 1):
            hit = f"{e['hit_members']} 人的 AI 回答里有这句" if e["hit_members"] else "回扫中"
            lines += [f"{i}. **{e['point'] or e['course']}**：{hit}，{e['hit_cards']} 张复习卡受影响，{e['fixed_members']} 人已修订",
                      f"   - 错误：{e['wrong_claim']}", f"   - 正确：{e['correct_claim']}"]
            if e["basis"]:
                lines.append(f"   - 依据：{e['basis']}")
    else:
        lines.append("暂无已确认的勘误。")
    if b["untriaged"]:
        lines += ["", "## 多人遇到、还没整理成勘误的 AI 答错", ""]
        lines += [f"- {c['members']} 人 · {c['point'] or '未归类'}：{c['text']}" for c in b["untriaged"]]
    lines += ["", "> 勘误由成员提交、组内确认；回扫在每个成员自己的电脑上进行，只上报数量。"]
    return "\n".join(lines) + "\n"


def register(app, database, member, mark_changed) -> None:
    @app.get("/groups/{group_id}/errata")
    def list_errata(group_id: int, authorization: str = Header("")):
        with database() as db:
            db.execute("BEGIN")
            reader = member(db, group_id, authorization)
            return {"items": rows(db, group_id, reader)}

    @app.post("/groups/{group_id}/errata")
    def create_erratum(group_id: int, payload: ErratumIn, authorization: str = Header("")):
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            author = member(db, group_id, authorization)
            topic, key = group_insights.topic_key(payload.course, payload.point), claim_key(payload.wrong_claim)
            if len(key) < 4:
                raise HTTPException(422, "错误说法太短，请写出完整的一句话")
            existing = db.execute("""SELECT erratum_id, erratum_key FROM erratum
                                     WHERE group_id=? AND topic_key=? AND claim_key=? AND withdrawn_at IS NULL""",
                                  (group_id, topic, key)).fetchone()
            if existing:
                erratum_id, erratum_key, created = existing["erratum_id"], existing["erratum_key"], False
            else:
                row = db.execute("""INSERT INTO erratum(group_id,author_id,course,point,topic_key,claim_key,wrong_claim,correct_claim,basis)
                                    VALUES(?,?,?,?,?,?,?,?,?) RETURNING erratum_id, erratum_key""",
                                 (group_id, author, payload.course, payload.point or None, topic, key,
                                  payload.wrong_claim, payload.correct_claim, payload.basis or None)).fetchone()
                erratum_id, erratum_key, created = row["erratum_id"], row["erratum_key"], True
            db.execute("""INSERT INTO erratum_vote(erratum_id,member_id,verdict) VALUES(?,?,'agree')
                          ON CONFLICT(erratum_id,member_id) DO UPDATE SET verdict='agree', voted_at=CURRENT_TIMESTAMP""",
                       (erratum_id, author))
            mark_changed(db, group_id)
            item = rows(db, group_id, author, "AND s.erratum_id = ?", (erratum_id,))[0]
            return {**item, "created": created, "erratum_key": erratum_key}

    def own_erratum(db, group_id: int, key: str):
        row = db.execute("SELECT erratum_id, author_id FROM erratum WHERE group_id=? AND erratum_key=? AND withdrawn_at IS NULL",
                         (group_id, key)).fetchone()
        if not row:
            raise HTTPException(404, "勘误已撤回或不在这个小组")
        return row

    @app.post("/groups/{group_id}/errata/{key}/vote")
    def vote(group_id: int, key: str, payload: Vote, authorization: str = Header("")):
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            voter = member(db, group_id, authorization)
            row = own_erratum(db, group_id, key)
            db.execute("""INSERT INTO erratum_vote(erratum_id,member_id,verdict) VALUES(?,?,?)
                          ON CONFLICT(erratum_id,member_id) DO UPDATE SET verdict=excluded.verdict, voted_at=CURRENT_TIMESTAMP""",
                       (row["erratum_id"], voter, payload.verdict))
            mark_changed(db, group_id)
            return rows(db, group_id, voter, "AND s.erratum_id = ?", (row["erratum_id"],))[0]

    @app.post("/groups/{group_id}/errata/{key}/withdraw")
    def withdraw_erratum(group_id: int, key: str, authorization: str = Header("")):
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = member(db, group_id, authorization)
            row = own_erratum(db, group_id, key)
            role = db.execute("SELECT role FROM group_member WHERE member_id=?", (actor,)).fetchone()["role"]
            if row["author_id"] != actor and role != "owner":
                raise HTTPException(403, "只有提交人或小组创建者可以撤回勘误")
            db.execute("UPDATE erratum SET withdrawn_at=CURRENT_TIMESTAMP WHERE erratum_id=?", (row["erratum_id"],))
            mark_changed(db, group_id)
            return {"withdrawn": True}

    @app.post("/groups/{group_id}/errata/{key}/report")
    def report(group_id: int, key: str, payload: ScanReport, authorization: str = Header("")):
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            reporter = member(db, group_id, authorization)
            row = own_erratum(db, group_id, key)
            db.execute("""INSERT INTO erratum_report(erratum_id,member_id,answers,notes,cards,fixed) VALUES(?,?,?,?,?,?)
                          ON CONFLICT(erratum_id,member_id) DO UPDATE SET answers=excluded.answers, notes=excluded.notes,
                          cards=excluded.cards, fixed=excluded.fixed, reported_at=CURRENT_TIMESTAMP""",
                       (row["erratum_id"], reporter, payload.answers, payload.notes, payload.cards, int(payload.fixed)))
            mark_changed(db, group_id)
            return rows(db, group_id, reporter, "AND s.erratum_id = ?", (row["erratum_id"],))[0]

    @app.get("/groups/{group_id}/brief")
    def get_brief(group_id: int, authorization: str = Header(""), days: int = Query(7, ge=1, le=120),
                  course: str = Query("", max_length=60)):
        with database() as db:
            db.execute("BEGIN")
            reader = member(db, group_id, authorization)
            data = brief(db, group_id, reader, days, course.strip() or None)
            data["group"] = db.execute("SELECT name FROM study_group WHERE group_id=?", (group_id,)).fetchone()["name"]
            data["role"] = db.execute("SELECT role FROM group_member WHERE member_id=?", (reader,)).fetchone()["role"]
            return data

    @app.get("/groups/{group_id}/brief/report")
    def brief_report(group_id: int, authorization: str = Header(""), days: int = Query(7, ge=1, le=120),
                     course: str = Query("", max_length=60)):
        with database() as db:
            db.execute("BEGIN")
            reader = member(db, group_id, authorization)
            data = brief(db, group_id, reader, days, course.strip() or None)
            name = db.execute("SELECT name FROM study_group WHERE group_id=?", (group_id,)).fetchone()["name"]
        return {"filename": f"group-{group_id}-brief.md", "markdown": brief_markdown(name, data)}
