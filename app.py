"""StudyVault 学生端（也是老师端，STUDYVAULT_PORTAL=teacher）。接口见 docs/DESIGN.md §3。

这里只做参数校验和事务边界，逻辑在 library、analysis、cards、text2sql 里；班级接口在 group.py。
"""
from __future__ import annotations

import inspect
import json
import logging
import os
import re
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

import analysis
import cards
import db
import importers
import library
import llm
import text2sql

log = logging.getLogger("studyvault")
STATIC = db.BASE_DIR / "static"
MAX_FILES = 20
CHUNK = 1024 * 1024

try:
    import group
except Exception as exc:  # noqa: BLE001 — 班级模块坏了也要能启动
    log.warning("班级模块没有加载：%s", exc)
    group = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    with db.connect() as conn:
        library.seed(conn)
    yield


app = FastAPI(title="StudyVault", lifespan=lifespan)

if group is not None and getattr(group, "router", None) is not None:
    try:
        app.include_router(group.router)
    except Exception as exc:  # noqa: BLE001
        log.warning("班级接口没有挂上：%s", exc)

if STATIC.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---- 错误 -----------------------------------------------------------------
DEFAULT_DETAILS = {404: "接口不存在", 405: "不支持这种请求方式"}
FIELD_NAMES = {"page": "页码", "size": "每页条数", "files": "文件", "question": "问题", "name": "名称", "content": "内容",
               "card_ids": "卡片", "conversation_ids": "会话", "grade": "评分", "kind": "批注类型", "method": "方式",
               "message_id": "消息", "title": "标题", "outcome": "结果", "status": "状态",
               "alias": "昵称", "invite_code": "邀请码", "server_url": "班级服务地址", "upload_id": "上传记录",
               "wrong_claim": "AI 的错误说法", "front": "正面", "back": "背面", "body": "正文", "basis": "依据",
               "member_ids": "学生", "course": "课程", "point": "知识点", "course_id": "课程", "point_id": "知识点",
               "my_answer": "我的答案", "stuck": "卡在哪", "platform": "平台"}


@app.exception_handler(StarletteHTTPException)
async def http_error(_request, exc: StarletteHTTPException):
    detail = exc.detail
    if not isinstance(detail, str) or not re.search(r"[一-鿿]", detail):
        detail = DEFAULT_DETAILS.get(exc.status_code, "请求没有完成，请稍后重试")
    return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def validation_error(_request, exc: RequestValidationError):
    loc = next((e.get("loc") for e in exc.errors() if e.get("loc")), ())
    field = next((str(p) for p in reversed(loc) if isinstance(p, str) and p not in ("body", "query", "path", "form")), "")
    name = FIELD_NAMES.get(field, field)
    detail = f"{name}填写有误，请检查后重试" if name else "请求内容有误，请检查后重试"
    return JSONResponse({"detail": detail}, status_code=422)


@app.exception_handler(sqlite3.IntegrityError)
async def integrity_error(_request, exc: sqlite3.IntegrityError):
    message = str(exc)
    detail = message if re.search(r"[一-鿿]", message) else "数据有冲突，请刷新后重试"
    return JSONResponse({"detail": detail}, status_code=409)


# ---- 页面与身份 -------------------------------------------------------------

@app.get("/", include_in_schema=False)
def index():
    page = STATIC / "index.html"
    if not page.exists():
        raise HTTPException(404, "页面文件缺失，请检查 static 目录")
    return FileResponse(page)


def portal() -> str:
    return "teacher" if os.getenv("STUDYVAULT_PORTAL", "student").strip().lower() == "teacher" else "student"


def group_call(name: str, conn: sqlite3.Connection | None = None, default: Any = None) -> Any:
    """调用 group.py 里的函数；模块不在或者出错时返回 default。"""
    fn = getattr(group, name, None) if group is not None else None
    if fn is None:
        return default
    try:
        return fn(conn) if conn is not None and inspect.signature(fn).parameters else fn()
    except Exception as exc:  # noqa: BLE001
        log.warning("group.%s 出错：%s", name, exc)
        return default


def demo_info() -> dict[str, Any] | None:
    raw, current = os.getenv("STUDYVAULT_DEMO_ROLES"), os.getenv("STUDYVAULT_DEMO_SLUG")
    if not raw or not current:
        return None
    try:
        roles = [{"slug": str(r["slug"]), "name": str(r["name"])} for r in json.loads(raw)]
    except (ValueError, TypeError, KeyError):
        return None
    return {"current": current, "roles": roles}


@app.get("/api/me")
def me() -> dict[str, Any]:
    cfg = llm.config()
    demo = demo_info()
    with db.connect() as conn:
        membership = group_call("membership", conn)
        if portal() == "student":
            row = conn.execute(
                """SELECT (SELECT COUNT(*) FROM conversation) AS conversations,
                          (SELECT COUNT(*) FROM conversation WHERE analyzed_at IS NULL) AS unanalyzed,
                          (SELECT COUNT(*) FROM card WHERE status='pending') AS pending_cards,
                          (SELECT COUNT(*) FROM card WHERE status='active' AND due_at <= ?) AS due_cards""",
                (db.sql_time(),)).fetchone()
            counts: dict[str, Any] = dict(row)
    if portal() == "student":
        counts["new_notices"] = group_call("new_notice_count")
    else:
        counts = {"new_uploads": None, **(group_call("teacher_counts", default=None) or {})}
    if demo:
        name = next((r["name"] for r in demo["roles"] if r["slug"] == demo["current"]), None)
    else:
        name = None
    name = name or (membership or {}).get("alias") or ("老师" if portal() == "teacher" else "我")
    group_view = None
    if membership:
        group_view = {k: membership.get(k) for k in ("group_name", "alias", "role", "invite_code")}
    return {"portal": portal(), "name": name,
            "llm": {"enabled": bool(cfg["api_key"]), "model": cfg["model"] if cfg["api_key"] else None},
            "group": group_view, "counts": counts, "demo": demo}


# ---- 导入 -----------------------------------------------------------------

def save_upload(upload: UploadFile, target: Path) -> None:
    size = 0
    with target.open("wb") as out:
        while chunk := upload.file.read(CHUNK):
            size += len(chunk)
            if size > importers.MAX_UPLOAD_BYTES:
                raise ValueError(f"{Path(upload.filename or '文件').name} 超过 100 MiB")
            out.write(chunk)


@app.post("/api/import")
def import_files(files: list[UploadFile] = File(...), platform: str = Form("auto")) -> dict[str, Any]:
    if platform != "auto" and platform not in db.PLATFORMS:
        raise HTTPException(422, "不支持这个平台，请重新选择")
    if not files:
        raise HTTPException(422, "请选择要导入的文件")
    if len(files) > MAX_FILES:
        raise HTTPException(422, f"一次最多导入 {MAX_FILES} 个文件")
    conversations, errors, names = [], [], []
    with tempfile.TemporaryDirectory(prefix="sv-import-") as tmp:
        for n, upload in enumerate(files):
            name = Path(upload.filename or f"文件{n + 1}").name
            names.append(name)
            target = Path(tmp) / f"{n}{Path(name).suffix}"
            try:
                save_upload(upload, target)
                found, bad = importers.parse_upload(target, name, platform)
            except (ValueError, RuntimeError, OSError) as exc:
                errors.append(str(exc))
                continue
            conversations += found
            errors += bad
    file_name = names[0] if len(names) == 1 else f"{names[0]} 等 {len(names)} 个文件"
    with db.connect() as conn:
        return library.store_conversations(conn, conversations, file_name, errors)


@app.post("/api/import/scan")
def import_scan() -> dict[str, Any]:
    conversations, errors = importers.scan_local()
    with db.connect() as conn:
        return library.store_conversations(conn, conversations, "本机扫描", errors)


@app.get("/api/batches")
def batches(page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    with db.connect() as conn:
        return library.list_batches(conn, page, size)


@app.delete("/api/batches/{batch_id}")
def delete_batch(batch_id: int) -> dict[str, int]:
    with db.connect() as conn:
        return library.delete_batch(conn, batch_id)


# ---- 分析 -----------------------------------------------------------------

class AnalyzeBody(BaseModel):
    conversation_ids: list[int] | None = Field(None, max_length=50)


@app.post("/api/analyze")
def analyze(body: AnalyzeBody | None = None) -> dict[str, Any]:
    ids = body.conversation_ids if body else None
    with db.connect() as conn:
        jobs = analysis.prepare(conn, ids)
    results = analysis.run(jobs)          # 请求模型期间不占数据库
    with db.connect() as conn:
        return analysis.save(conn, results)


# ---- 会话库 ---------------------------------------------------------------

@app.get("/api/conversations")
def conversations(q: str | None = Query(None, max_length=200), course_id: int | None = None, point_id: int | None = None,
                  tag_id: int | None = None, platform: str | None = None, analyzed: int | None = Query(None, ge=0, le=1),
                  page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    with db.connect() as conn:
        return library.list_conversations(conn, q, course_id, point_id, tag_id, platform, analyzed, page, size)


@app.get("/api/conversations/{conversation_id}")
def conversation(conversation_id: int) -> dict[str, Any]:
    with db.connect() as conn:
        return library.get_conversation(conn, conversation_id)


class ConversationPatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    course_id: int | None = None
    point_id: int | None = None


@app.patch("/api/conversations/{conversation_id}")
def patch_conversation(conversation_id: int, body: ConversationPatch) -> dict[str, Any]:
    with db.connect() as conn:
        return library.update_conversation(conn, conversation_id, body.model_dump(exclude_unset=True))


class NameBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@app.post("/api/conversations/{conversation_id}/tags")
def add_tag(conversation_id: int, body: NameBody) -> dict[str, Any]:
    with db.connect() as conn:
        return library.add_tag(conn, conversation_id, body.name)


@app.delete("/api/conversations/{conversation_id}/tags/{tag_id}")
def remove_tag(conversation_id: int, tag_id: int) -> dict[str, int]:
    with db.connect() as conn:
        return library.remove_tag(conn, conversation_id, tag_id)


@app.get("/api/courses")
def courses() -> list[dict[str, Any]]:
    with db.connect() as conn:
        return library.list_courses(conn)


@app.post("/api/courses")
def add_course(body: NameBody) -> dict[str, Any]:
    with db.connect() as conn:
        return library.add_course(conn, body.name)


@app.post("/api/courses/{course_id}/points")
def add_point(course_id: int, body: NameBody) -> dict[str, Any]:
    with db.connect() as conn:
        return library.add_point(conn, course_id, body.name)


@app.get("/api/tags")
def tags() -> list[dict[str, Any]]:
    with db.connect() as conn:
        return library.list_tags(conn)


@app.get("/api/sources")
def sources() -> list[dict[str, Any]]:
    with db.connect() as conn:
        return library.list_sources(conn)


class AnnotationBody(BaseModel):
    message_id: int
    kind: Literal["note", "question", "correction"]
    content: str = Field(min_length=1, max_length=2000)


class AnnotationPatch(BaseModel):
    kind: Literal["note", "question", "correction"] | None = None
    content: str | None = Field(None, min_length=1, max_length=2000)


@app.post("/api/annotations")
def add_annotation(body: AnnotationBody) -> dict[str, Any]:
    with db.connect() as conn:
        return library.get_annotation(conn, library.add_annotation(conn, body.message_id, body.kind, body.content))


@app.patch("/api/annotations/{annotation_id}")
def patch_annotation(annotation_id: int, body: AnnotationPatch) -> dict[str, Any]:
    with db.connect() as conn:
        return library.update_annotation(conn, annotation_id, body.kind, body.content)


@app.delete("/api/annotations/{annotation_id}")
def delete_annotation(annotation_id: int) -> dict[str, int]:
    with db.connect() as conn:
        return library.delete_annotation(conn, annotation_id)


# ---- 复习卡 ---------------------------------------------------------------
Outcome = Literal["understood", "stuck", "ai_wrong"]


@app.get("/api/cards")
def list_cards(status: Literal["pending", "active", "dismissed"] | None = None, due: int | None = Query(None, ge=0, le=1),
               outcome: Outcome | None = None, course_id: int | None = None, point_id: int | None = None,
               uploaded: int | None = Query(None, ge=0, le=1), origin: Literal["analysis", "manual", "teacher"] | None = None,
               q: str | None = Query(None, max_length=200), page: int = Query(1, ge=1),
               size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    with db.connect() as conn:
        return cards.list_cards(conn, status, due, outcome, course_id, point_id, uploaded, origin, q, page, size)


class CardCreate(BaseModel):
    message_id: int
    front: str | None = Field(None, max_length=1000)
    back: str | None = Field(None, max_length=8000)
    stuck: str | None = Field(None, max_length=500)
    outcome: Outcome | None = None


@app.post("/api/cards")
def create_card(body: CardCreate) -> dict[str, Any]:
    with db.connect() as conn:
        return cards.create_manual(conn, body.message_id, body.front, body.back, body.stuck, body.outcome)


class CardPatch(BaseModel):
    front: str | None = Field(None, min_length=1, max_length=1000)
    back: str | None = Field(None, min_length=1, max_length=8000)
    stuck: str | None = Field(None, max_length=500)
    outcome: Outcome | None = None
    course_id: int | None = None
    point_id: int | None = None
    status: Literal["pending", "active", "dismissed"] | None = None


@app.patch("/api/cards/{card_id}")
def patch_card(card_id: int, body: CardPatch) -> dict[str, Any]:
    with db.connect() as conn:
        return cards.update(conn, card_id, body.model_dump(exclude_unset=True))


class CardIds(BaseModel):
    card_ids: list[int] = Field(max_length=1000)


@app.post("/api/cards/confirm")
def confirm_cards(body: CardIds) -> dict[str, int]:
    with db.connect() as conn:
        return cards.confirm(conn, body.card_ids)


@app.post("/api/cards/dismiss")
def dismiss_cards(body: CardIds) -> dict[str, int]:
    with db.connect() as conn:
        return cards.dismiss(conn, body.card_ids)


@app.get("/api/review/next")
def review_next(course_id: int | None = None) -> dict[str, Any]:
    with db.connect() as conn:
        return cards.review_next(conn, course_id)


class ReviewBody(BaseModel):
    grade: Literal["correct", "wrong"]
    my_answer: str | None = Field(None, max_length=4000)


@app.post("/api/cards/{card_id}/review")
def review_card(card_id: int, body: ReviewBody) -> dict[str, Any]:
    with db.connect() as conn:
        return cards.review(conn, card_id, body.grade, body.my_answer)


@app.get("/api/cards/{card_id}/reviews")
def card_reviews(card_id: int) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return cards.reviews(conn, card_id)


# ---- 统计与导出 -------------------------------------------------------------

@app.get("/api/stats")
def stats() -> dict[str, Any]:
    with db.connect() as conn:
        return cards.stats(conn)


@app.get("/api/export/cards.csv")
def export_cards() -> Response:
    with db.connect() as conn:
        body = cards.export_csv(conn)
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="studyvault-cards.csv"'})


@app.get("/api/export/stats.md")
def export_stats() -> Response:
    with db.connect() as conn:
        body = cards.export_stats_md(conn)
    return Response(body, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="studyvault-stats.md"'})


# ---- Text2SQL -------------------------------------------------------------

@app.get("/api/text2sql/schema")
def text2sql_schema() -> dict[str, Any]:
    return text2sql.schema_info()


class Text2SQLBody(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    method: Literal["baseline", "c3"] = "c3"


@app.post("/api/text2sql")
def text2sql_query(body: Text2SQLBody) -> dict[str, Any]:
    try:
        return text2sql.answer(body.question, body.method, db.db_path())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, TimeoutError) as exc:
        raise HTTPException(502, "模型请求失败，请稍后重试") from exc
