"""班级服务：学生上传复习卡，老师看汇总、下发勘误和补充卡，学生查看、处理后回执。

JSON 接口，身份用 `Authorization: Bearer <token>`。令牌是 32 字节随机数的十六进制，库里只存 sha256。
数据库 STUDYVAULT_SERVER_DB（默认 data/server.db），表结构见 server_schema.sql。
运行：uvicorn server:app --port 8766
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated, Any, Iterator, Literal

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

BASE_DIR = Path(__file__).resolve().parent
SCHEMA = (BASE_DIR / "server_schema.sql").read_text(encoding="utf-8")
INVITE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LOCK = threading.RLock()
_ready: set[str] = set()


def db_path() -> Path:
    return Path(os.getenv("STUDYVAULT_SERVER_DB", BASE_DIR / "data" / "server.db"))


def init_db(path: Path | None = None) -> None:
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(notice_receipt)")}
        if "fetched_at" in columns:   # 旧库：fetched_at 在学生拉列表时就填，改名后只在打开下发时填
            conn.execute("ALTER TABLE notice_receipt RENAME COLUMN fetched_at TO seen_at")
        conn.commit()
    finally:
        conn.close()
    _ready.add(str(target))


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    with LOCK:
        if str(path) not in _ready:
            init_db(path)
        conn = sqlite3.connect(path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="StudyVault 班级服务", lifespan=lifespan)


FIELD_NAMES = {"name": "班级名称", "alias": "名字", "invite_code": "邀请码", "cards": "卡片", "card_key": "卡片编号",
               "course": "课程", "point": "知识点", "question": "提问", "answer": "回答", "stuck": "卡在哪",
               "outcome": "结果", "asked_at": "提问时间", "kind": "类型", "wrong_claim": "错误说法", "front": "正面",
               "body": "正确说法", "basis": "依据", "upload_id": "上传编号", "member_ids": "收件人", "applied": "是否已处理",
               "cards_changed": "改卡数", "page": "页码", "size": "每页条数", "member_id": "成员", "since": "时间"}


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, exc: RequestValidationError) -> JSONResponse:
    loc = next((e.get("loc") for e in exc.errors() if e.get("loc")), ())
    field = next((str(p) for p in reversed(loc) if isinstance(p, str) and p not in ("body", "query", "path", "header")), "")
    name = FIELD_NAMES.get(field)
    detail = f"{name}填写有误，请检查后重试" if name else "请求内容有误，请检查后重试"
    return JSONResponse(status_code=422, content={"detail": detail})


@app.exception_handler(sqlite3.IntegrityError)
async def integrity_error(_request, exc: sqlite3.IntegrityError) -> JSONResponse:
    message = str(exc)
    detail = message if any("一" <= ch <= "鿿" for ch in message) else "内容不符合要求，请检查后重试"
    return JSONResponse(status_code=400, content={"detail": detail})


# ---- 身份 -------------------------------------------------------------------

def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_hex(32)


def new_invite(conn: sqlite3.Connection) -> str:
    while True:
        code = "".join(secrets.choice(INVITE_CHARS) for _ in range(8))
        if not conn.execute("SELECT 1 FROM class_group WHERE invite_code = ?", (code,)).fetchone():
            return code


def caller(conn: sqlite3.Connection, authorization: str, role: str | None = None) -> sqlite3.Row:
    token = authorization[7:].strip() if authorization[:7].lower() == "bearer " else ""
    row = conn.execute("""SELECT m.member_id, m.group_id, m.alias, m.role, g.name, g.invite_code
                          FROM member m JOIN class_group g USING (group_id) WHERE m.token_hash = ?""",
                       (digest(token),)).fetchone() if token else None
    if not row:
        raise HTTPException(401, "身份已失效，请重新加入班级")
    if role == "teacher" and row["role"] != "teacher":
        raise HTTPException(403, "只有老师能用这个功能")
    if role == "student" and row["role"] != "student":
        raise HTTPException(403, "只有学生能用这个功能")
    return row


Auth = Annotated[str, Header(alias="Authorization")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Alias = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
Outcome = Literal["understood", "stuck", "ai_wrong"]


class CreateIn(BaseModel):
    name: Name
    alias: Alias


class JoinIn(BaseModel):
    invite_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    alias: Alias


@app.post("/groups")
def create_group(payload: CreateIn) -> dict[str, Any]:
    token = new_token()
    with connect() as conn:
        code = new_invite(conn)
        group_id = conn.execute("INSERT INTO class_group(name, invite_code) VALUES (?, ?)",
                                (payload.name, code)).lastrowid
        member_id = conn.execute("INSERT INTO member(group_id, alias, role, token_hash) VALUES (?, ?, 'teacher', ?)",
                                 (group_id, payload.alias, digest(token))).lastrowid
    return {"group_id": group_id, "name": payload.name, "invite_code": code, "member_id": member_id,
            "alias": payload.alias, "role": "teacher", "token": token}


@app.post("/groups/join")
def join_group(payload: JoinIn) -> dict[str, Any]:
    token = new_token()
    with connect() as conn:
        group = conn.execute("SELECT group_id, name FROM class_group WHERE invite_code = ?",
                             (payload.invite_code.upper(),)).fetchone()
        if not group:
            raise HTTPException(404, "邀请码不存在，请向老师确认")
        if conn.execute("SELECT 1 FROM member WHERE group_id = ? AND alias = ?",
                        (group["group_id"], payload.alias)).fetchone():
            raise HTTPException(409, "班里已经有人用这个名字，请换一个")
        member_id = conn.execute("INSERT INTO member(group_id, alias, role, token_hash) VALUES (?, ?, 'student', ?)",
                                 (group["group_id"], payload.alias, digest(token))).lastrowid
    return {"group_id": group["group_id"], "name": group["name"], "member_id": member_id,
            "alias": payload.alias, "role": "student", "token": token}


@app.get("/me")
def me(authorization: Auth = "") -> dict[str, Any]:
    with connect() as conn:
        who = caller(conn, authorization)
    group = {"group_id": who["group_id"], "name": who["name"]}
    if who["role"] == "teacher":
        group["invite_code"] = who["invite_code"]
    return {"member_id": who["member_id"], "alias": who["alias"], "role": who["role"], "group": group}


# ---- 上传 -------------------------------------------------------------------

class CardIn(BaseModel):
    card_key: str = Field(pattern=r"^[0-9a-f]{32}$")
    course: Name
    point: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    stuck: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    outcome: Outcome
    asked_at: str | None = Field(None, max_length=40)


class UploadIn(BaseModel):
    cards: list[CardIn] = Field(min_length=1, max_length=200)


@app.post("/uploads")
def upload(payload: UploadIn, authorization: Auth = "") -> dict[str, Any]:
    with connect() as conn:
        who = caller(conn, authorization, "student")
        for c in payload.cards:
            conn.execute("""INSERT INTO uploaded_card(member_id, card_key, course, point, question, answer, stuck, outcome, asked_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(member_id, card_key) DO UPDATE SET
                              course = excluded.course, point = excluded.point, question = excluded.question,
                              answer = excluded.answer, stuck = excluded.stuck, outcome = excluded.outcome,
                              asked_at = excluded.asked_at, uploaded_at = datetime('now')""",
                         (who["member_id"], c.card_key, c.course, c.point or None, c.question, c.answer,
                          c.stuck or None, c.outcome, c.asked_at))
    return {"uploaded": len(payload.cards)}


@app.delete("/uploads/{card_key}")
def delete_upload(card_key: str, authorization: Auth = "") -> dict[str, Any]:
    with connect() as conn:
        who = caller(conn, authorization, "student")
        deleted = conn.execute("DELETE FROM uploaded_card WHERE member_id = ? AND card_key = ?",
                               (who["member_id"], card_key)).rowcount
    if not deleted:
        raise HTTPException(404, "这张卡没有上传过")
    return {"deleted": deleted}


# ---- 老师看汇总 ---------------------------------------------------------------

@app.get("/summary")
def summary(course: str | None = None, authorization: Auth = "") -> dict[str, Any]:
    course = (course or "").strip() or None
    with connect() as conn:
        who = caller(conn, authorization, "teacher")
        gid = who["group_id"]
        students = conn.execute("SELECT COUNT(*) FROM member WHERE group_id = ? AND role = 'student'", (gid,)).fetchone()[0]
        totals = conn.execute("""SELECT COUNT(*) AS cards,
                                        COUNT(*) FILTER (WHERE u.outcome = 'stuck') AS stuck,
                                        COUNT(*) FILTER (WHERE u.outcome = 'ai_wrong') AS ai_wrong,
                                        COUNT(DISTINCT u.member_id) AS uploaded
                                 FROM uploaded_card u JOIN member m USING (member_id)
                                 WHERE m.group_id = ? AND (? IS NULL OR u.course = ?)""", (gid, course, course)).fetchone()
        points = [dict(r) for r in conn.execute(
            """SELECT course, point, students, cards, stuck, ai_wrong, students_with_problems, last_upload, notices
               FROM point_summary WHERE group_id = ? AND (? IS NULL OR course = ?)
               ORDER BY students_with_problems DESC, stuck + ai_wrong DESC, cards DESC, course, point""",
            (gid, course, course))]
    return {"group": {"group_id": gid, "name": who["name"], "invite_code": who["invite_code"]},
            "members": {"students": students, "uploaded": totals["uploaded"]},
            "totals": {"cards": totals["cards"], "stuck": totals["stuck"], "ai_wrong": totals["ai_wrong"]},
            "points": points}


@app.get("/uploads")
def list_uploads(course: str | None = None, point: str | None = None, outcome: Outcome | None = None,
                 member_id: int | None = None, upload_id: int | None = None, since: str | None = None,
                 page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
                 authorization: Auth = "") -> dict[str, Any]:
    where, args = ["m.group_id = ?"], []
    for column, value in (("u.course", course), ("u.point", point), ("u.outcome", outcome),
                          ("u.member_id", member_id), ("u.upload_id", upload_id)):
        if value not in (None, ""):
            where.append(f"{column} = ?")
            args.append(value)
    if since:
        where.append("u.uploaded_at > ?")
        args.append(since)
    with connect() as conn:
        who = caller(conn, authorization, "teacher")
        args.insert(0, who["group_id"])
        source = " FROM uploaded_card u JOIN member m USING (member_id) WHERE " + " AND ".join(where)
        total = conn.execute("SELECT COUNT(*)" + source, args).fetchone()[0]
        items = [dict(r) for r in conn.execute(
            "SELECT u.upload_id, u.member_id, m.alias, u.course, u.point, u.question, u.answer, u.stuck, u.outcome,"
            " u.asked_at, u.uploaded_at" + source + " ORDER BY u.uploaded_at DESC, u.upload_id DESC LIMIT ? OFFSET ?",
            (*args, size, (page - 1) * size))]
        for item in items:
            item["notices"] = [dict(r) for r in conn.execute(
                "SELECT notice_key, kind FROM notice WHERE upload_id = ? ORDER BY notice_id", (item["upload_id"],))]
    return {"items": items, "total": total, "page": page, "size": size}


@app.get("/members")
def members(authorization: Auth = "") -> list[dict[str, Any]]:
    with connect() as conn:
        who = caller(conn, authorization, "teacher")
        return [dict(r) for r in conn.execute(
            """SELECT m.member_id, m.alias, m.role, COUNT(u.upload_id) AS uploads, MAX(u.uploaded_at) AS last_upload
               FROM member m LEFT JOIN uploaded_card u USING (member_id)
               WHERE m.group_id = ? GROUP BY m.member_id
               ORDER BY m.role = 'student', m.joined_at, m.member_id""", (who["group_id"],))]


# ---- 下发 -------------------------------------------------------------------

class NoticeIn(BaseModel):
    kind: Literal["erratum", "supplement"]
    course: Name
    point: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    wrong_claim: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    front: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    basis: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    upload_id: int | None = None
    member_ids: list[int] | None = Field(None, max_length=1000)


NOTICE_COLUMNS = """n.notice_id, n.notice_key, n.kind, n.course, n.point, n.wrong_claim, n.front, n.body, n.basis,
                    n.upload_id, a.alias AS author, n.created_at"""


def notice_json(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item.pop("notice_id", None)
    return item


@app.post("/notices")
def create_notice(payload: NoticeIn, authorization: Auth = "") -> dict[str, Any]:
    if payload.kind == "erratum" and len(payload.wrong_claim or "") < 4:
        raise HTTPException(400, "勘误要写 AI 的错误说法，至少 4 个字")
    if payload.kind == "supplement" and not payload.front:
        raise HTTPException(400, "补充卡要写正面的问题")
    with connect() as conn:
        who = caller(conn, authorization, "teacher")
        gid = who["group_id"]
        students = [r[0] for r in conn.execute("SELECT member_id FROM member WHERE group_id = ? AND role = 'student'", (gid,))]
        recipients = list(dict.fromkeys(payload.member_ids or [])) or students
        if not recipients:
            raise HTTPException(400, "班里还没有学生，请等学生加入后再下发")
        if any(m not in students for m in recipients):
            raise HTTPException(400, "收件人不是本班学生，请刷新成员列表后重选")
        if payload.upload_id is not None and not conn.execute(
                "SELECT 1 FROM uploaded_card u JOIN member m USING (member_id) WHERE u.upload_id = ? AND m.group_id = ?",
                (payload.upload_id, gid)).fetchone():
            raise HTTPException(404, "这张上传的卡不存在，请刷新后重试")
        erratum = payload.kind == "erratum"
        notice_id = conn.execute(
            """INSERT INTO notice(group_id, author_id, kind, course, point, wrong_claim, front, body, basis, upload_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (gid, who["member_id"], payload.kind, payload.course, payload.point or None,
             payload.wrong_claim if erratum else None, None if erratum else payload.front,
             payload.body, payload.basis or None, payload.upload_id)).lastrowid
        conn.executemany("INSERT INTO notice_receipt(notice_id, member_id) VALUES (?, ?)",
                         [(notice_id, m) for m in recipients])
        row = conn.execute(f"SELECT {NOTICE_COLUMNS} FROM notice n JOIN member a ON a.member_id = n.author_id "
                           "WHERE n.notice_id = ?", (notice_id,)).fetchone()
    return {**notice_json(row), "recipients": len(recipients)}


TEACHER_NOTICES = f"""
SELECT {NOTICE_COLUMNS},
       COUNT(r.member_id) AS recipients,
       COUNT(r.seen_at) AS seen,
       COUNT(r.applied_at) AS applied,
       COALESCE(SUM(r.cards_changed), 0) AS cards_changed
FROM notice n JOIN member a ON a.member_id = n.author_id
LEFT JOIN notice_receipt r ON r.notice_id = n.notice_id
WHERE n.group_id = ? {{extra}}
GROUP BY n.notice_id ORDER BY n.created_at DESC, n.notice_id DESC
"""

STUDENT_NOTICES = f"""
SELECT {NOTICE_COLUMNS}, r.seen_at, r.applied_at, r.cards_changed
FROM notice n JOIN member a ON a.member_id = n.author_id
JOIN notice_receipt r ON r.notice_id = n.notice_id AND r.member_id = ?
WHERE n.group_id = ? {{extra}}
ORDER BY n.created_at DESC, n.notice_id DESC
"""


@app.get("/notices")
def list_notices(authorization: Auth = "") -> dict[str, Any]:
    with connect() as conn:
        who = caller(conn, authorization)
        if who["role"] == "teacher":
            rows = conn.execute(TEACHER_NOTICES.format(extra=""), (who["group_id"],)).fetchall()
        else:   # 只拉列表不算看过：学生端侧栏的数字每次打开页面都会拉
            rows = conn.execute(STUDENT_NOTICES.format(extra=""), (who["member_id"], who["group_id"])).fetchall()
    return {"items": [notice_json(r) for r in rows]}


@app.get("/notices/{key}")
def get_notice(key: str, authorization: Auth = "") -> dict[str, Any]:
    with connect() as conn:
        who = caller(conn, authorization)
        if who["role"] == "teacher":
            row = conn.execute(TEACHER_NOTICES.format(extra="AND n.notice_key = ?"), (who["group_id"], key)).fetchone()
            if not row:
                raise HTTPException(404, "这条下发不存在，请刷新后重试")
            receipts = [dict(r) for r in conn.execute(
                """SELECT m.alias, r.seen_at, r.applied_at, r.cards_changed
                   FROM notice_receipt r JOIN member m USING (member_id)
                   WHERE r.notice_id = ? ORDER BY m.alias""", (row["notice_id"],))]
            return {**notice_json(row), "receipts": receipts}
        # 学生打开这条下发（看详情、预览、应用都经过这里），记为已查看
        conn.execute("""UPDATE notice_receipt SET seen_at = datetime('now') WHERE member_id = ? AND seen_at IS NULL
                        AND notice_id = (SELECT notice_id FROM notice WHERE notice_key = ?)""", (who["member_id"], key))
        row = conn.execute(STUDENT_NOTICES.format(extra="AND n.notice_key = ?"),
                           (who["member_id"], who["group_id"], key)).fetchone()
        if not row:
            raise HTTPException(404, "这条下发不存在，请刷新后重试")
        return notice_json(row)


class ReceiptIn(BaseModel):
    applied: bool
    cards_changed: int = Field(0, ge=0, le=100000)


@app.post("/notices/{key}/receipt")
def receipt(key: str, payload: ReceiptIn, authorization: Auth = "") -> dict[str, Any]:
    with connect() as conn:
        who = caller(conn, authorization, "student")
        row = conn.execute("""SELECT r.notice_id FROM notice_receipt r JOIN notice n USING (notice_id)
                              WHERE n.notice_key = ? AND r.member_id = ?""", (key, who["member_id"])).fetchone()
        if not row:
            raise HTTPException(404, "这条下发不存在，请刷新后重试")
        conn.execute("""UPDATE notice_receipt SET seen_at = COALESCE(seen_at, datetime('now')),
                               applied_at = CASE WHEN ? THEN datetime('now') END, cards_changed = ?
                        WHERE notice_id = ? AND member_id = ?""",
                     (payload.applied, payload.cards_changed if payload.applied else 0, row["notice_id"], who["member_id"]))
        out = conn.execute("SELECT seen_at, applied_at, cards_changed FROM notice_receipt WHERE notice_id = ? AND member_id = ?",
                           (row["notice_id"], who["member_id"])).fetchone()
    return {"notice_key": key, **dict(out)}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.getenv("STUDYVAULT_SERVER_HOST", "127.0.0.1"), port=int(os.getenv("STUDYVAULT_SERVER_PORT", "8766")))
