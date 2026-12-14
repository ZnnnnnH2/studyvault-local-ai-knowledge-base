"""班级：学生加入、上传复习卡、收下发并在本机改卡；老师的操作转发给班级服务（server.py）。

和班级服务的通信都经过 `transport`，测试里换成进程内的 TestClient。
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, StringConstraints

import db
import llm
import privacy

router = APIRouter()

DEFAULT_SERVER_URL = "http://127.0.0.1:8766"
TIMEOUT = 10
COUNT_TIMEOUT = 2
NO_COURSE = "未分类"

# ---- 和班级服务通信 -----------------------------------------------------------


def _urllib_transport(method: str, url: str, payload: Any, token: str | None, timeout: float) -> tuple[int, Any]:
    """发一个 JSON 请求，返回 (状态码, 解析后的 JSON)。连不上时抛 OSError。"""
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(8_000_000)
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read(64_000)
    try:
        return status, json.loads(raw or b"null")
    except ValueError:
        return status, None


transport = _urllib_transport


def call(member: dict[str, Any] | None, method: str, path: str, payload: Any = None, *,
         params: dict[str, Any] | None = None, server_url: str | None = None, timeout: float = TIMEOUT) -> Any:
    base = (server_url or member["server_url"]).rstrip("/")
    query = {k: v for k, v in (params or {}).items() if v not in (None, "")}
    url = base + path + ("?" + urlencode(query) if query else "")
    try:
        status, data = transport(method, url, payload, member["token"] if member else None, timeout)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "连不上班级服务，请检查服务地址后重试") from exc
    if status >= 500:
        raise HTTPException(502, "班级服务出错了，请稍后重试")
    if status >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        raise HTTPException(status, detail if isinstance(detail, str) else "班级服务拒绝了请求，请稍后重试")
    return data


def _try_call(*args, **kwargs) -> bool:
    try:
        call(*args, **kwargs)
        return True
    except HTTPException:
        return False


# ---- 本机的班级身份 ------------------------------------------------------------

def _row(conn) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM group_membership WHERE membership_id = 1").fetchone()
    return dict(row) if row else None


def membership(conn) -> dict[str, Any] | None:
    row = _row(conn)
    if not row:
        return None
    return {k: row[k] for k in ("group_id", "group_name", "alias", "role", "invite_code", "server_url", "joined_at")}


def _require(role: str | None = None) -> dict[str, Any]:
    with db.connect() as conn:
        row = _row(conn)
    if not row:
        raise HTTPException(400, "还没有加入班级，请先加入")
    if role == "teacher" and row["role"] != "teacher":
        raise HTTPException(403, "只有老师能用这个功能")
    if role == "student" and row["role"] != "student":
        raise HTTPException(403, "只有学生能用这个功能")
    return row


def _server_url(value: str | None) -> str:
    url = (value or os.getenv("STUDYVAULT_SERVER_URL") or DEFAULT_SERVER_URL).strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+", url):
        raise HTTPException(400, "服务地址要以 http:// 或 https:// 开头")
    return url


Alias = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]


class JoinIn(BaseModel):
    invite_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    alias: Alias
    server_url: str | None = Field(None, max_length=300)


class CreateIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    alias: Alias
    server_url: str | None = Field(None, max_length=300)


def _save(server_url: str, data: dict[str, Any], invite_code: str | None) -> dict[str, Any]:
    with db.connect() as conn:
        if _row(conn):
            raise HTTPException(409, "已经加入了一个班级，请先退出")
        conn.execute("""INSERT INTO group_membership(membership_id, server_url, group_id, group_name, alias, role, token, invite_code)
                        VALUES (1, ?, ?, ?, ?, ?, ?, ?)""",
                     (server_url, data["group_id"], data["name"], data["alias"], data["role"], data["token"], invite_code))
        return membership(conn)


def _not_joined() -> None:
    with db.connect() as conn:
        if _row(conn):
            raise HTTPException(409, "已经加入了一个班级，请先退出")


@router.post("/api/group/join")
def join(payload: JoinIn) -> dict[str, Any]:
    _not_joined()
    url = _server_url(payload.server_url)
    data = call(None, "POST", "/groups/join", {"invite_code": payload.invite_code, "alias": payload.alias}, server_url=url)
    return _save(url, data, None)


@router.post("/api/group/create")
def create(payload: CreateIn) -> dict[str, Any]:
    _not_joined()
    url = _server_url(payload.server_url)
    data = call(None, "POST", "/groups", {"name": payload.name, "alias": payload.alias}, server_url=url)
    return _save(url, data, data["invite_code"])


@router.get("/api/group")
def get_group() -> dict[str, Any] | None:
    with db.connect() as conn:
        return membership(conn)


@router.delete("/api/group")
def leave() -> dict[str, Any]:
    with db.connect() as conn:
        left = conn.execute("DELETE FROM group_membership").rowcount
    return {"left": left}


# ---- 上传 -------------------------------------------------------------------

class CardIds(BaseModel):
    card_ids: list[int] = Field(min_length=1, max_length=200)


UPLOAD_ROWS = """
SELECT c.card_id, c.card_key, c.front, c.back, c.stuck, c.outcome, c.status,
       co.course_name, kp.point_name, COALESCE(q.created_at, cv.started_at) AS asked_at
FROM card c
LEFT JOIN course co ON co.course_id = c.course_id
LEFT JOIN knowledge_point kp ON kp.point_id = c.point_id
LEFT JOIN message q ON q.message_id = c.question_message_id
LEFT JOIN conversation cv ON cv.conversation_id = c.conversation_id
WHERE c.card_id IN ({})
"""


def _upload_items(card_ids: list[int]) -> list[dict[str, Any]]:
    ids = list(dict.fromkeys(card_ids))
    with db.connect() as conn:
        found = {r["card_id"]: r for r in conn.execute(UPLOAD_ROWS.format(",".join("?" * len(ids))), ids)}
    if len(found) < len(ids):
        raise HTTPException(404, "有卡片不存在，请刷新后重选")
    if any(r["status"] != "active" for r in found.values()):
        raise HTTPException(400, "只能上传复习中的卡片，请先确认待确认的卡")
    terms = privacy.load_local_terms()
    items = []
    for cid in ids:
        r = found[cid]
        hidden: list[str] = []
        texts = {}
        for field, value, limit in (("question", r["front"], 1000), ("answer", r["back"], 8000), ("stuck", r["stuck"], 500)):
            if not value:
                texts[field] = None
                continue
            clean, kinds = privacy.redact(value, terms)
            hidden += kinds
            texts[field] = clean[:limit]
        items.append({"card_id": cid, "card_key": r["card_key"], "course": r["course_name"] or NO_COURSE,
                      "point": r["point_name"], **texts, "outcome": r["outcome"], "asked_at": r["asked_at"],
                      "hidden": list(dict.fromkeys(hidden))})
    return items


@router.post("/api/group/upload/preview")
def upload_preview(payload: CardIds) -> dict[str, Any]:
    _require("student")
    items = _upload_items(payload.card_ids)
    return {"items": [{k: v for k, v in item.items() if k != "asked_at"} for item in items]}


@router.post("/api/group/upload")
def upload(payload: CardIds) -> dict[str, Any]:
    member = _require("student")
    items = _upload_items(payload.card_ids)
    cards = [{k: item[k] for k in ("card_key", "course", "point", "question", "answer", "stuck", "outcome", "asked_at")}
             for item in items]
    result = call(member, "POST", "/uploads", {"cards": cards})
    now = db.sql_time()
    with db.connect() as conn:
        conn.executemany("UPDATE card SET uploaded_at = ? WHERE card_id = ?", [(now, i["card_id"]) for i in items])
    return {"uploaded": result.get("uploaded", len(items))}


@router.post("/api/group/upload/withdraw")
def withdraw(payload: CardIds) -> dict[str, Any]:
    """从班级服务删掉这些卡的上传；老师已经发出的下发不受影响。没上传过的卡跳过。"""
    member = _require("student")
    ids = list(dict.fromkeys(payload.card_ids))
    with db.connect() as conn:
        rows = conn.execute(f"SELECT card_id, card_key FROM card WHERE uploaded_at IS NOT NULL AND card_id IN "
                            f"({','.join('?' * len(ids))})", ids).fetchall()
    done = []
    try:
        for row in rows:
            try:
                call(member, "DELETE", f"/uploads/{row['card_key']}")
            except HTTPException as exc:
                if exc.status_code != 404:     # 404：班级服务那边已经没有了，本机也照样标成未上传
                    raise
            done.append(row["card_id"])
    finally:                                   # 中途出错时，已经撤回的照样记下
        with db.connect() as conn:
            conn.executemany("UPDATE card SET uploaded_at = NULL WHERE card_id = ?", [(i,) for i in done])
    return {"withdrawn": len(done)}


# ---- 勘误匹配 -----------------------------------------------------------------

SENTENCE_BAR = 0.6      # 错误说法的字符二元组有多少落在回答的某一句里
SAME_TOPIC_BAR = 0.45   # 卡片就在这条勘误的知识点下时放低一些
# 否定词。不过/不同/不少/不断/不仅/不但/不管/不论 不算。
NEGATION = re.compile(r"并不|不(?![过同少断仅但管论])|没有|没|无法|未必|并非")
CLAUSE = re.compile(r"[，,；;：:]")
# 意思相反的词：句子里有反义词却没有原词，说的就是反话。
ANTONYMS = [("之前", "之后"), ("以前", "以后"), ("增加", "减少"), ("提高", "降低"), ("共享", "独立"),
            ("允许", "禁止"), ("保留", "去掉")]
# 说某个说法是错的句子是在讨论它，不是在说它。
REFUTE = re.compile(r"误解|误区|说法(?:是|有)?错|是错(?:的|误)|(?:并)?不(?:对|正确|成立|准确)|说错|更正|纠正")
CODE_BLOCK = re.compile(r"```.*?(?:```|\Z)", re.S)
INLINE_CODE = re.compile(r"`([^`\n]{1,200})`")
MARKUP = re.compile(r"\*\*|__|^\s*(?:>|[-*]|\d+\.)\s+|^#+\s*", re.M)
SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]?")


def fold(value: str | None) -> str:
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", value or "").casefold())


def grams(text: str) -> set[str]:
    body = fold(text)
    return {body[i:i + 2] for i in range(len(body) - 1)} or ({body} if body else set())


def claim_grams(text: str) -> set[str]:
    return grams(NEGATION.sub("", text))


def negations(text: str) -> int:
    return len(NEGATION.findall(text))


def sentences(content: str, limit: int = 8000) -> list[str]:
    text = INLINE_CODE.sub(r"\1", CODE_BLOCK.sub(" ", content or ""))[:limit]
    text = MARKUP.sub("", text)
    return [" ".join(p.group().split()) for p in SENTENCE.finditer(text) if p.group().strip()]


def best_sentence(content: str, wrong_text: str) -> tuple[float, str] | None:
    """回答里说了这条错误说法的那一句：(重合率, 原句)。

    重合率按连续一到三个分句算，后面补的理由不拉低分数；分句里的否定词个数要和错误说法一样，
    否则是在否定它（“不能防止幻读”对“可以防止幻读”）。
    """
    wrong = claim_grams(wrong_text)
    if len(wrong) < 3:
        return None
    wrong_neg = negations(wrong_text)
    best: tuple[float, str] | None = None
    for sentence in sentences(content):
        if len(sentence) < 4 or sentence.count("|") >= 2 or REFUTE.search(sentence):
            continue
        if any((a in wrong_text and b in sentence and a not in sentence) or
               (b in wrong_text and a in sentence and b not in sentence) for a, b in ANTONYMS):
            continue
        clauses = [c for c in CLAUSE.split(sentence) if c.strip()]
        score = 0.0
        for start in range(len(clauses)):
            for end in range(start + 1, min(start + 3, len(clauses)) + 1):
                run = "，".join(clauses[start:end])
                if negations(run) == wrong_neg:
                    score = max(score, len(wrong & claim_grams(run)) / len(wrong))
        if score and (not best or score > best[0]):
            best = (score, sentence if len(sentence) <= 300 else sentence[:299] + "…")
    return best


CANDIDATES = """
SELECT c.card_id, c.back, m.content AS answer, co.course_name, kp.point_name
FROM card c
LEFT JOIN message m ON m.message_id = c.answer_message_id
LEFT JOIN course co ON co.course_id = c.course_id
LEFT JOIN knowledge_point kp ON kp.point_id = c.point_id
WHERE c.status IN ('active', 'pending')
"""


def match_cards(conn, notice: dict[str, Any]) -> list[dict[str, Any]]:
    """本机 active 和 pending 的卡里，背面或 AI 回答原文说了这条错误说法的：[{card_id, sentence, score}]。"""
    wrong = notice.get("wrong_claim") or ""
    topic = (fold(notice.get("course")), fold(notice.get("point"))) if notice.get("point") else None
    hits = []
    for row in conn.execute(CANDIDATES):
        found = None
        for text in (row["back"], row["answer"]):
            hit = best_sentence(text or "", wrong)
            if hit and (not found or hit[0] > found[0]):
                found = hit
        if not found:
            continue
        same_topic = topic is not None and (fold(row["course_name"]), fold(row["point_name"])) == topic
        if found[0] >= (SAME_TOPIC_BAR if same_topic else SENTENCE_BAR):
            hits.append({"card_id": row["card_id"], "sentence": found[1], "score": round(found[0], 2)})
    hits.sort(key=lambda h: (-h["score"], h["card_id"]))
    return hits


# ---- 下发 -------------------------------------------------------------------

def _local_state(conn, notice: dict[str, Any]) -> tuple[str, int]:
    key = notice["notice_key"]
    if notice["kind"] == "supplement":
        if conn.execute("SELECT 1 FROM card WHERE notice_key = ?", (key,)).fetchone():
            return "applied", 1
        return ("no_match", 0) if notice.get("applied_at") else ("new", 0)
    total, live = conn.execute("""SELECT COUNT(*), COUNT(*) FILTER (WHERE undone_at IS NULL)
                                  FROM card_change WHERE notice_key = ?""", (key,)).fetchone()
    if live:
        return "applied", live
    if total:
        return "undone", 0
    return ("no_match", 0) if notice.get("applied_at") else ("new", 0)


NOTICE_FIELDS = ("notice_key", "kind", "course", "point", "wrong_claim", "front", "body", "basis", "author", "created_at")


def _notices(member: dict[str, Any], timeout: float = TIMEOUT) -> list[dict[str, Any]]:
    items = call(member, "GET", "/notices", timeout=timeout)["items"]
    with db.connect() as conn:
        out = []
        for n in items:
            state, changed = _local_state(conn, n)
            out.append({**{k: n.get(k) for k in NOTICE_FIELDS}, "state": state, "cards_changed": changed})
    return out


def new_notice_count() -> int | None:
    """还没处理的下发数；没加入班级或连不上班级服务时为 None。"""
    try:
        with db.connect() as conn:
            member = _row(conn)
        if not member or member["role"] != "student":
            return None
        return sum(n["state"] == "new" for n in _notices(member, COUNT_TIMEOUT))
    except Exception:  # noqa: BLE001 - 侧栏数字拿不到就不显示
        return None


@router.get("/api/group/notices")
def list_notices() -> dict[str, Any]:
    return {"items": _notices(_require("student"))}


def _notice(member: dict[str, Any], key: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise HTTPException(404, "这条下发不存在，请刷新后重试")
    return call(member, "GET", f"/notices/{key}")


def _fetch_cards(conn, ids: list[int]) -> dict[int, dict[str, Any]]:
    import cards
    return {c["card_id"]: c for c in cards.fetch(conn, ids)} if ids else {}


def notice_back(notice: dict[str, Any]) -> str:
    back = notice["body"].strip()
    if notice.get("basis"):
        back += f"\n\n依据：{notice['basis'].strip()}"
    return back[:8000]


def correction_note(notice: dict[str, Any]) -> str:
    text = f"AI 说「{notice['wrong_claim'].strip()}」不对。正确：{notice['body'].strip()}"
    if notice.get("basis"):
        text += ("" if text[-1] in "。！？.!?" else "。") + f"依据：{notice['basis'].strip()}"
    return text if len(text) <= 2000 else text[:1999] + "…"


@router.post("/api/group/notices/{key}/preview")
def preview_notice(key: str) -> dict[str, Any]:
    notice = _notice(_require("student"), key)
    if notice["kind"] == "supplement":
        return {"card": {"front": notice["front"], "back": notice_back(notice),
                         "course": notice["course"], "point": notice["point"]}}
    with db.connect() as conn:
        hits = match_cards(conn, notice)
        found = _fetch_cards(conn, [h["card_id"] for h in hits])
    return {"matches": [{"card": found[h["card_id"]], "sentence": h["sentence"], "score": h["score"]}
                        for h in hits if h["card_id"] in found]}


class ApplyIn(BaseModel):
    card_ids: list[int] | None = Field(None, max_length=500)


def _live_count(conn, key: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM card_change WHERE notice_key = ? AND undone_at IS NULL", (key,)).fetchone()[0]


def _apply_change(conn, card_id: int, notice: dict[str, Any]) -> None:
    import library
    card = conn.execute("SELECT * FROM card WHERE card_id = ?", (card_id,)).fetchone()
    annotation_id = None
    if card["answer_message_id"]:
        annotation_id = library.add_annotation(conn, card["answer_message_id"], "correction",
                                               correction_note(notice), author="teacher")
    conn.execute("""INSERT INTO card_change(card_id, notice_key, annotation_id, back_before, outcome_before, status_before,
                                            due_before, interval_before, ease_before, streak_before)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                 (card_id, notice["notice_key"], annotation_id, card["back"], card["outcome"], card["status"],
                  card["due_at"], card["interval_days"], card["ease"], card["streak"]))
    conn.execute("""UPDATE card SET back = ?, outcome = 'ai_wrong', status = 'active', due_at = ?, interval_days = 0, streak = 0
                    WHERE card_id = ?""", (notice_back(notice), db.sql_time(), card_id))


def _topic_ids(conn, course: str | None, point: str | None) -> tuple[int | None, int | None]:
    """按名字找本机的课程和知识点，没有就建。"""
    course = (course or "").strip()
    if not course or course == NO_COURSE:
        return None, None
    row = conn.execute("SELECT course_id FROM course WHERE lower(course_name) = lower(?)", (course,)).fetchone()
    course_id = row[0] if row else conn.execute("INSERT INTO course(course_name) VALUES (?)", (course,)).lastrowid
    point = (point or "").strip()
    if not point:
        return course_id, None
    row = conn.execute("SELECT point_id FROM knowledge_point WHERE course_id = ? AND lower(point_name) = lower(?)",
                       (course_id, point)).fetchone()
    point_id = row[0] if row else conn.execute("INSERT INTO knowledge_point(course_id, point_name) VALUES (?, ?)",
                                               (course_id, point)).lastrowid
    return course_id, point_id


@router.post("/api/group/notices/{key}/apply")
def apply_notice(key: str, payload: ApplyIn | None = None) -> dict[str, Any]:
    member = _require("student")
    notice = _notice(member, key)
    chosen = payload.card_ids if payload else None
    if notice["kind"] == "supplement":
        import cards
        with db.connect() as conn:
            if conn.execute("SELECT 1 FROM card WHERE notice_key = ?", (key,)).fetchone():
                raise HTTPException(409, "这张补充卡已经加过了")
            course_id, point_id = _topic_ids(conn, notice["course"], notice["point"])
            cards.create(conn, front=notice["front"][:1000], back=notice_back(notice), stuck=None,
                         outcome="understood", origin="teacher", notice_key=key, status="active",
                         course_id=course_id, point_id=point_id)
        _try_call(member, "POST", f"/notices/{key}/receipt", {"applied": True, "cards_changed": 1})
        return {"changed": 1}
    with db.connect() as conn:
        matched = [h["card_id"] for h in match_cards(conn, notice)]
        chosen = matched if chosen is None else list(dict.fromkeys(chosen))
        if set(chosen) - set(matched):
            raise HTTPException(409, "所选卡片和这条勘误对不上，请重新预览")
        live = {r[0] for r in conn.execute("SELECT card_id FROM card_change WHERE notice_key = ? AND undone_at IS NULL", (key,))}
        todo = [cid for cid in chosen if cid not in live]
        for cid in todo:
            _apply_change(conn, cid, notice)
        total = _live_count(conn, key)
    _try_call(member, "POST", f"/notices/{key}/receipt", {"applied": True, "cards_changed": total})
    return {"changed": len(todo)}


@router.post("/api/group/changes/{change_id}/undo")
def undo_change(change_id: int) -> dict[str, Any]:
    with db.connect() as conn:
        change = conn.execute("SELECT * FROM card_change WHERE change_id = ?", (change_id,)).fetchone()
        if not change:
            raise HTTPException(404, "这条修改不存在，请刷新后重试")
        if change["undone_at"]:
            raise HTTPException(409, "这条修改已经撤销过了")
        conn.execute("""UPDATE card SET back = ?, outcome = ?, status = ?, due_at = ?, interval_days = ?, ease = ?, streak = ?
                        WHERE card_id = ?""",
                     (change["back_before"], change["outcome_before"], change["status_before"], change["due_before"],
                      change["interval_before"], change["ease_before"], change["streak_before"], change["card_id"]))
        if change["annotation_id"]:
            conn.execute("DELETE FROM annotation WHERE annotation_id = ?", (change["annotation_id"],))
        conn.execute("UPDATE card_change SET undone_at = ? WHERE change_id = ?", (db.sql_time(), change_id))
        live = _live_count(conn, change["notice_key"])
        card = _fetch_cards(conn, [change["card_id"]])[change["card_id"]]
        member = _row(conn)
    if member and member["role"] == "student":
        _try_call(member, "POST", f"/notices/{change['notice_key']}/receipt", {"applied": live > 0, "cards_changed": live})
    return {"card": card}


# ---- 老师 -------------------------------------------------------------------

_uploads_seen: dict[tuple[str, int], str] = {}   # 老师上次打开上传列表的时间，进程内记


def teacher_counts() -> dict[str, Any]:
    """{"new_uploads": n}：上次打开上传列表以来的新上传，没打开过就算最近 7 天。连不上时 n 为 None。"""
    with db.connect() as conn:
        member = _row(conn)
    if not member or member["role"] != "teacher":
        return {"new_uploads": None}
    since = _uploads_seen.get((member["server_url"], member["group_id"])) or \
        db.sql_time(datetime.now(timezone.utc) - timedelta(days=7))
    try:
        data = call(member, "GET", "/uploads", params={"since": since, "size": 1}, timeout=COUNT_TIMEOUT)
    except HTTPException:
        return {"new_uploads": None}
    return {"new_uploads": data["total"]}


@router.get("/api/teacher/summary")
def teacher_summary(course: str | None = None) -> dict[str, Any]:
    return call(_require("teacher"), "GET", "/summary", params={"course": course})


@router.get("/api/teacher/uploads")
def teacher_uploads(course: str | None = None, point: str | None = None,
                    outcome: Literal["understood", "stuck", "ai_wrong"] | None = None, member_id: int | None = None,
                    page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    member = _require("teacher")
    data = call(member, "GET", "/uploads", params={"course": course, "point": point, "outcome": outcome,
                                                   "member_id": member_id, "page": page, "size": size})
    _uploads_seen[(member["server_url"], member["group_id"])] = db.sql_time()
    return data


@router.get("/api/teacher/members")
def teacher_members() -> list[dict[str, Any]]:
    return call(_require("teacher"), "GET", "/members")


# ---- 全班提问归类 -------------------------------------------------------------

QUESTION_LIMIT = 300   # 一次最多归类最近这么多张上传
_question_groups: dict[tuple[str, int, str], dict[str, Any]] = {}   # (服务地址, 班级, 课程) -> 上次的归类


def _questions_file() -> Path:
    """归类结果另存在本机库旁边的 <库名>.questions.json，重启后还在。"""
    path = db.db_path()
    return path.with_name(path.stem + ".questions.json")


def _saved_questions() -> dict[str, Any]:
    try:
        return json.loads(_questions_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _get_questions(key: tuple[str, int, str]) -> dict[str, Any] | None:
    if key not in _question_groups:
        saved = _saved_questions().get("\t".join(map(str, key)))
        if not saved:
            return None
        _question_groups[key] = saved
    return _question_groups[key]


def _put_questions(key: tuple[str, int, str], result: dict[str, Any]) -> None:
    _question_groups[key] = result
    saved = _saved_questions()
    saved["\t".join(map(str, key))] = result
    target = _questions_file()
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)

GROUP_PROMPT = """下面是一个班的学生上传的复习卡，课程是「{course}」。每行一张，格式：编号｜知识点｜卡在哪｜提问。

把在问同一件事的提问归成一类：措辞不同，但想弄清的是同一个概念、同一个区别或同一类题，就算一类。
只有一张卡的也单独成一类。每个编号只放进一个类。文字里不要用英文双引号，要引用就用「」。

只输出 JSON，不要别的内容：
{{"groups": [{{"title": "这一类在问什么，一句话，用学生的说法，30 字以内",
              "stuck": "这一类学生共同卡在哪，一两句；看不出来就给空字符串",
              "ids": [编号, ...]}}]}}

{lines}"""


def _one_line(text: str | None, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _all_uploads(member: dict[str, Any], course: str | None) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        data = call(member, "GET", "/uploads", params={"course": course, "page": page, "size": 100})
        items += data["items"]
        if len(items) >= min(data["total"], QUESTION_LIMIT) or not data["items"]:
            return items[:QUESTION_LIMIT], data["total"]
        page += 1


def _question_group(title: str, stuck: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    points = list(dict.fromkeys(i["point"] or NO_COURSE for i in items))
    return {"title": title, "stuck": stuck, "course": items[0]["course"], "points": points,
            "students": len({i["member_id"] for i in items}), "questions": len(items),
            "stuck_cards": sum(i["outcome"] == "stuck" for i in items),
            "ai_wrong": sum(i["outcome"] == "ai_wrong" for i in items),
            "items": [{k: i.get(k) for k in ("upload_id", "member_id", "alias", "course", "point", "question", "answer",
                                              "stuck", "outcome", "asked_at", "uploaded_at", "notices")} for i in items]}


def _rule_groups(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """没有模型时按知识点分。"""
    by_point: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_point.setdefault(item["point"] or NO_COURSE, []).append(item)
    return [_question_group(point, "", rows) for point, rows in by_point.items()]


def _llm_groups(course: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    lines = "\n".join(f"{n}｜{i['point'] or NO_COURSE}｜{_one_line(i['stuck'], 80)}｜{_one_line(i['question'], 160)}"
                      for n, i in enumerate(items, 1))
    messages = [{"role": "user", "content": GROUP_PROMPT.format(course=course, lines=lines)}]
    for attempt in range(2):   # 回复偶尔不是合法 JSON（比如文字里带了没转义的引号），再要一次
        try:
            parsed = llm.extract_json(llm.chat(messages))
            raw = parsed.get("groups") if isinstance(parsed, dict) else None
            if not isinstance(raw, list):
                raise ValueError("模型没有返回 groups")
            break
        except ValueError:
            if attempt:
                raise
    used: set[int] = set()
    groups = []
    for g in raw:
        if not isinstance(g, dict):
            continue
        ids = []
        for value in g.get("ids") or []:
            try:
                n = int(value)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= len(items) and n not in used:
                used.add(n)
                ids.append(n)
        if ids:
            title = _one_line(g.get("title"), 60) or _one_line(items[ids[0] - 1]["question"], 30)
            groups.append(_question_group(title, _one_line(g.get("stuck"), 300), [items[n - 1] for n in ids]))
    for n, item in enumerate(items, 1):   # 模型漏掉的卡各自成一类
        if n not in used:
            groups.append(_question_group(_one_line(item["question"], 30), "", [item]))
    return groups


def _group_course(course: str, items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str, str | None]:
    """返回 (类, 来源, 模型失败的原因)。模型出错就按知识点分。"""
    if not llm.enabled():
        return _rule_groups(items), "rule", None
    try:
        return _llm_groups(course, items), "llm", None
    except Exception as exc:  # noqa: BLE001
        return _rule_groups(items), "rule", f"{type(exc).__name__}: {exc}"[:200]


def _question_key(member: dict[str, Any], course: str | None) -> tuple[str, int, str]:
    return member["server_url"], member["group_id"], course or ""


class QuestionsIn(BaseModel):
    course: str | None = Field(None, max_length=60)


@router.get("/api/teacher/questions")
def teacher_questions(course: str | None = None) -> dict[str, Any]:
    """上次的归类；之后上传或撤回过卡片时 stale 为真。没归类过时 result 为 null。"""
    member = _require("teacher")
    cached = _get_questions(_question_key(member, course))
    if not cached:
        return {"result": None, "stale": False}
    items, _ = _all_uploads(member, course)
    return {"result": cached, "stale": sorted(i["upload_id"] for i in items) != cached["upload_ids"]}


@router.post("/api/teacher/questions")
def teacher_group_questions(payload: QuestionsIn) -> dict[str, Any]:
    """把全班上传的提问按“在问同一件事”归类，每门课一次模型调用。"""
    from concurrent.futures import ThreadPoolExecutor
    member = _require("teacher")
    items, total = _all_uploads(member, payload.course)
    by_course: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_course.setdefault(item["course"], []).append(item)
    with ThreadPoolExecutor(max_workers=4) as pool:
        done = list(pool.map(lambda kv: _group_course(*kv), by_course.items()))
    groups = [g for gs, _, _ in done for g in gs]
    groups.sort(key=lambda g: (-g["students"], -g["questions"], -(g["stuck_cards"] + g["ai_wrong"])))
    sources = {source for _, source, _ in done}
    errors = [error for _, _, error in done if error]
    result = {"course": payload.course, "groups": groups, "uploads": len(items), "total": total,
              "upload_ids": sorted(i["upload_id"] for i in items),
              "source": "rule" if sources == {"rule"} else "llm" if sources <= {"llm"} else "partial",
              "model": llm.config()["model"] if "llm" in sources else None,
              "error": errors[0] if errors else None, "created_at": db.sql_time()}
    _put_questions(_question_key(member, payload.course), result)
    return {"result": result, "stale": False}


DRAFT_PROMPT = """下面是一名学生上传的复习卡：学生的提问和 AI 的回答。

课程：{course}
知识点：{point}
提问：
{question}

AI 回答：
{answer}

找出 AI 回答里最主要的一处错误，写成一条勘误。只输出 JSON，不要别的内容：
{{"wrong_claim": "AI 的错误说法，照抄回答里的原句，300 字以内；回答没有错就给空字符串",
  "body": "按教材的正确说法，一两句",
  "basis": "教材章节或标准条款，拿不准就给空字符串"}}"""


def rule_wrong_claim(answer: str) -> str:
    for sentence in sentences(answer):
        claim = sentence.strip().rstrip("。！？!?").strip()
        if len(claim) >= 4:
            return claim[:300]
    return ""


class DraftIn(BaseModel):
    upload_id: int


@router.post("/api/teacher/draft")
def teacher_draft(payload: DraftIn) -> dict[str, Any]:
    member = _require("teacher")
    found = call(member, "GET", "/uploads", params={"upload_id": payload.upload_id, "size": 1})["items"]
    if not found:
        raise HTTPException(404, "这张上传的卡不存在，请刷新后重试")
    card = found[0]
    draft = {"wrong_claim": rule_wrong_claim(card["answer"]), "body": "", "basis": "", "source": "rule", "model": None}
    if not llm.enabled():
        return draft
    prompt = DRAFT_PROMPT.format(course=card["course"], point=card["point"] or "未填", question=card["question"],
                                 answer=card["answer"])
    try:
        parsed = llm.extract_json(llm.chat([{"role": "user", "content": prompt}]))
        if not isinstance(parsed, dict):
            raise ValueError("模型没有返回 JSON 对象")
    except Exception:  # noqa: BLE001 - 模型出错就用规则草稿
        return draft
    for field, limit in (("wrong_claim", 300), ("body", 4000), ("basis", 200)):
        value = str(parsed.get(field) or "").strip()[:limit]
        if value:
            draft[field] = value
    return {**draft, "source": "llm", "model": llm.config()["model"]}


class NoticeIn(BaseModel):
    kind: Literal["erratum", "supplement"]
    course: str = Field(max_length=60)
    point: str | None = Field(None, max_length=60)
    wrong_claim: str | None = Field(None, max_length=300)
    front: str | None = Field(None, max_length=1000)
    body: str = Field(max_length=4000)
    basis: str | None = Field(None, max_length=200)
    upload_id: int | None = None
    member_ids: list[int] | None = Field(None, max_length=1000)


@router.post("/api/teacher/notices")
def teacher_create_notice(payload: NoticeIn) -> dict[str, Any]:
    return call(_require("teacher"), "POST", "/notices", payload.model_dump(exclude_none=True))


@router.get("/api/teacher/notices")
def teacher_notices() -> dict[str, Any]:
    return call(_require("teacher"), "GET", "/notices")


@router.get("/api/teacher/notices/{key}")
def teacher_notice(key: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise HTTPException(404, "这条下发不存在，请刷新后重试")
    return call(_require("teacher"), "GET", f"/notices/{key}")


def _cell(value: Any) -> str:
    return " ".join(str("" if value is None else value).split()).replace("|", "\\|")


KIND = {"erratum": "勘误", "supplement": "补充"}


@router.get("/api/teacher/export.md", response_class=PlainTextResponse)
def teacher_export(course: str | None = None) -> PlainTextResponse:
    member = _require("teacher")
    summary = call(member, "GET", "/summary", params={"course": course})
    notices = call(member, "GET", "/notices")["items"]
    if course:
        notices = [n for n in notices if n["course"] == course]
    t, m = summary["totals"], summary["members"]
    lines = [f"# {summary['group']['name']}" + (f"：{course}" if course else ""), "",
             f"学生 {m['students']} 人，上传过 {m['uploaded']} 人；卡片 {t['cards']} 张，没懂 {t['stuck']} 张，AI 答错 {t['ai_wrong']} 张。",
             "", "## 知识点", ""]
    if summary["points"]:
        lines += ["| 课程 | 知识点 | 学生 | 卡片 | 没懂 | AI 答错 | 下发 | 最近上传 |", "|---|---|---|---|---|---|---|---|"]
        lines += [f"| {_cell(p['course'])} | {_cell(p['point'] or NO_COURSE)} | {p['students']} | {p['cards']} | {p['stuck']} | "
                  f"{p['ai_wrong']} | {p['notices']} | {_cell(p['last_upload'])} |" for p in summary["points"]]
    else:
        lines.append("暂无上传")
    grouped = _question_groups.get(_question_key(member, course))
    lines += ["", "## 全班提问", ""]
    if grouped and grouped["groups"]:
        lines.append(f"{grouped['uploads']} 张卡，{_cell(grouped['created_at'])} 归类。")
        lines += ["", "| 问题 | 知识点 | 学生 | 提问 | 没懂 | AI 答错 | 卡在哪 |", "|---|---|---|---|---|---|---|"]
        lines += [f"| {_cell(g['title'])} | {_cell('、'.join(g['points']))} | {g['students']} | {g['questions']} | "
                  f"{g['stuck_cards']} | {g['ai_wrong']} | {_cell(g['stuck'])} |" for g in grouped["groups"]]
    else:
        lines.append("还没归类")
    lines += ["", "## 下发记录", ""]
    if notices:
        lines += ["| 时间 | 类型 | 课程 | 知识点 | 内容 | 收件 | 已查看 | 已处理 | 改卡 |", "|---|---|---|---|---|---|---|---|---|"]
        for n in notices:
            content = f"AI 说「{n['wrong_claim']}」不对。正确：{n['body']}" if n["kind"] == "erratum" else f"{n['front']}：{n['body']}"
            lines.append(f"| {_cell(n['created_at'])} | {KIND[n['kind']]} | {_cell(n['course'])} | {_cell(n['point'])} | "
                         f"{_cell(content)} | {n['recipients']} | {n['seen']} | {n['applied']} | {n['cards_changed']} |")
    else:
        lines.append("暂无下发")
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="class-summary.md"'})
