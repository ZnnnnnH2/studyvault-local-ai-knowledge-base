from __future__ import annotations

import argparse
import codecs
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Iterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import import_history
import privacy
import chatgpt_archive
import knowledge
import learning_lab
import rehearsal
import db_lab
import study_share
import study_packet
import quick_find
import study_calendar
import review_grades
from vocabulary import create_or_get_point, create_or_get_tag, ensure_point, ensure_tag, suggest_points

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("STUDYVAULT_DB", BASE_DIR / "studyvault.db"))
DEMO_USER_ID = 1
DATA_LOCK = threading.RLock()

SCHEMA = "\n".join((BASE_DIR / name).read_text(encoding="utf-8") for name in
                   ("schema.sql", "import_history_schema.sql", "knowledge_schema.sql", "study_share_schema.sql", "rehearsal_schema.sql", "errorbook_schema.sql", "errata_schema.sql", "selfcheck_schema.sql"))
# Columns added after the first release. schema.sql declares them for new databases;
# init_db() appends them to older databases, so they must stay last in each table.
MIGRATION_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "saved_library_search": [("tag_id","INTEGER REFERENCES tag(tag_id) ON DELETE SET NULL"),("tag_label","TEXT")],
    "exam_plan": [("revision", "INTEGER NOT NULL DEFAULT 1 CHECK(revision>=1)")],
    "exam_task": [("active", "INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))")],
    "import_job": [("result_code", "TEXT NOT NULL DEFAULT 'SUCCESS' CHECK(result_code IN ('SUCCESS','SKIPPED_EMPTY','SKIPPED_DUPLICATE','FAILED_PARSE'))")],
    "conversation_annotation": [
        ("source", "TEXT NOT NULL DEFAULT 'AUTO' CHECK(source IN ('AUTO','MANUAL'))"),
        ("review_status", "TEXT NOT NULL DEFAULT 'PENDING' CHECK(review_status IN ('PENDING','CONFIRMED','REVISED'))"),
    ],
    "conversation_point": [
        ("status", "TEXT NOT NULL DEFAULT 'PROPOSED' CHECK(status IN ('PROPOSED','CONFIRMED','REJECTED'))"),
        ("evidence", "TEXT"),
        ("confirmed_by", "INTEGER REFERENCES app_user(user_id) ON DELETE RESTRICT"),
        ("confirmed_at", "TEXT"),
    ],
    "review_card": [
        ("ease_factor", "REAL NOT NULL DEFAULT 2.5 CHECK(ease_factor >= 1.3)"),
        ("lapse_count", "INTEGER NOT NULL DEFAULT 0 CHECK(lapse_count >= 0)"),
    ],
    "review_log": [
        ("ease_before", "REAL"),
        ("ease_after", "REAL"),
    ],
}

SOURCE_ROOTS = {
    "Codex": Path(os.getenv("CODEX_DATA_ROOT", Path.home() / ".codex")),
    "Claude Code": Path(os.getenv("CLAUDE_DATA_ROOT", Path.home() / ".claude")),
    "Pi": Path(os.getenv("PI_DATA_ROOT", Path.home() / ".pi" / "agent" / "sessions")),
    "DeepSeek": Path(os.getenv("DEEPSEEK_DATA_ROOT", Path.home() / ".dsh" / "sessions")),
    "Gemini CLI": Path(os.getenv("GEMINI_DATA_ROOT", Path.home() / ".gemini" / "tmp")),
}

# Platforms that can be imported. The first five are scanned from local Agent folders;
# ChatGPT is a web export (conversations.json) that the user uploads or passes on the CLI.
PLATFORMS = {**{name: "local" for name in SOURCE_ROOTS}, "ChatGPT": "web_export"}

COURSES = [("DB", "数据库系统概论"), ("OS", "操作系统"), ("ML", "机器学习与数据分析"), ("ENG", "程序设计与工程实践"), ("GEN", "通用学习")]
# Seed knowledge points per course. Imports, the bundled snapshot and the LLM may add more.
KNOWLEDGE_POINTS = {
    "数据库系统概论": ["关系模型与关系代数", "SQL 与查询", "数据库完整性", "规范化与模式设计", "索引与查询优化", "事务与并发", "故障恢复"],
    "操作系统": ["进程与线程", "CPU 调度", "同步与死锁", "内存管理", "文件系统"],
    "机器学习与数据分析": ["模型评估与调优", "过拟合与正则化", "优化与梯度下降", "树模型与集成学习"],
    "程序设计与工程实践": ["软件工程与测试", "Git 与协作", "Python 与调试"],
}
COURSE_RULES = [
    ("数据库系统概论", ["数据库", "sql", "postgres", "sqlite", "关系模型", "关系代数", "事务", "外键", "索引", "范式", "b+树"]),
    ("操作系统", ["进程", "线程", "调度", "页表", "虚拟内存", "缺页", "信号量", "互斥锁", "操作系统", "文件系统", "inode"]),
    ("机器学习与数据分析", ["机器学习", "深度学习", "pytorch", "过拟合", "正则化", "梯度下降", "训练集", "交叉验证", "数据分析", "决策树"]),
    ("程序设计与工程实践", ["python", "typescript", "javascript", "api", "单元测试", "git", "代码", "编程", "调试"]),
]
# (course, point, keywords). A point is only proposed inside the course the conversation landed in.
POINT_RULES = [
    ("数据库系统概论", "关系模型与关系代数", ["关系代数", "选择运算", "投影", "笛卡尔积", "自然连接", "除运算"]),
    ("数据库系统概论", "SQL 与查询", ["sql", "select", "join", "子查询", "group by", "having", "查询"]),
    ("数据库系统概论", "数据库完整性", ["完整性", "外键", "参照完整性", "约束", "主键"]),
    ("数据库系统概论", "规范化与模式设计", ["范式", "函数依赖", "bcnf", "3nf", "模式分解", "e-r"]),
    ("数据库系统概论", "索引与查询优化", ["索引", "b+树", "执行计划", "查询优化", "explain"]),
    ("数据库系统概论", "事务与并发", ["事务", "锁", "并发", "隔离级别", "可串行化", "两阶段"]),
    ("数据库系统概论", "故障恢复", ["日志", "恢复", "检查点", "undo", "redo", "wal"]),
    ("操作系统", "进程与线程", ["进程", "线程", "fork", "上下文切换"]),
    ("操作系统", "CPU 调度", ["调度", "时间片", "轮转", "优先级", "周转时间"]),
    ("操作系统", "同步与死锁", ["信号量", "互斥", "死锁", "银行家", "临界区", "生产者"]),
    ("操作系统", "内存管理", ["页表", "分页", "虚拟内存", "缺页", "tlb", "置换"]),
    ("操作系统", "文件系统", ["文件系统", "inode", "目录", "磁盘块"]),
    ("机器学习与数据分析", "模型评估与调优", ["准确率", "召回率", "精确率", "交叉验证", "auc", "评估"]),
    ("机器学习与数据分析", "过拟合与正则化", ["过拟合", "欠拟合", "正则化", "l1", "l2", "dropout"]),
    ("机器学习与数据分析", "优化与梯度下降", ["梯度下降", "学习率", "梯度", "损失函数", "adam"]),
    ("机器学习与数据分析", "树模型与集成学习", ["决策树", "随机森林", "boosting", "bagging", "信息增益"]),
    ("程序设计与工程实践", "软件工程与测试", ["测试", "bug", "接口", "部署"]),
    ("程序设计与工程实践", "Git 与协作", ["git", "merge", "rebase", "分支", "pull request"]),
    ("程序设计与工程实践", "Python 与调试", ["python", "traceback", "调试", "异常", "断点"]),
]


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    with DATA_LOCK:
        connection = sqlite3.connect(DB_PATH)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()
        finally:
            connection.close()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def backfill_legacy_values(db, added: set[tuple[str, str]]) -> None:
    """Apply old implicit semantics only when their explicit columns first appear."""
    if ("conversation_point", "status") in added:
        db.execute("UPDATE conversation_point SET status='CONFIRMED' WHERE status='PROPOSED' AND source='rule'")
    if ("conversation_annotation", "source") in added:
        db.execute("UPDATE conversation_annotation SET source='MANUAL', review_status='CONFIRMED' WHERE source='AUTO' AND confidence IS NOT NULL")
    if ("review_card", "lapse_count") in added:
        db.execute("UPDATE review_card SET lapse_count=(SELECT COUNT(*) FROM review_log l WHERE l.review_card_id=review_card.review_card_id AND l.grade='wrong')")
    db.execute("""INSERT INTO exam_plan_calendar(plan_id) SELECT plan_id FROM exam_plan
        WHERE NOT EXISTS (SELECT 1 FROM exam_plan_calendar cal WHERE cal.plan_id=exam_plan.plan_id)""")


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        legacy_fts = db.execute("SELECT sql FROM sqlite_master WHERE name='message_fts'").fetchone()
        if legacy_fts and "content='message'" not in legacy_fts[0]:
            # Earlier builds created a standalone FTS table whose delete triggers could not work.
            for trigger in ("message_fts_ai", "message_fts_ad", "message_fts_au"):
                db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            db.execute("DROP TABLE message_fts")
        # review_event was an unreleased duplicate of review_log; drop it when it never received rows.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_event'").fetchone() and not db.execute("SELECT 1 FROM review_event LIMIT 1").fetchone():
            db.execute("DROP TABLE review_event")
        added: set[tuple[str, str]] = set()
        for table, columns in MIGRATION_COLUMNS.items():
            existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if not existing:
                continue  # fresh database: schema.sql creates the full table below
            for name, definition in columns:
                if name not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                    added.add((table, name))
        db.executescript(SCHEMA)
        backfill_legacy_values(db, added)
        mistake_detect.migrate_legacy_labels(db)
        if db.execute("SELECT COUNT(*) FROM message_fts_docsize").fetchone()[0] != db.execute("SELECT COUNT(*) FROM message").fetchone()[0]:
            db.execute("INSERT INTO message_fts(message_fts) VALUES('rebuild')")
        db.executemany("INSERT OR IGNORE INTO app_role(role_id, role_code, role_name) VALUES(?,?,?)", [(1, "STUDENT", "学生"), (2, "TEACHER", "教师"), (3, "ADMIN", "管理员")])
        db.execute("INSERT OR IGNORE INTO app_user(user_id, role_id, username, display_name) VALUES(1,1,'demo','演示学生')")
        db.executemany("INSERT OR IGNORE INTO conversation_source(platform_name, source_type) VALUES(?,?)", [("Codex", "local_jsonl"), ("Claude Code", "local_jsonl"), ("Pi", "local_jsonl"), ("DeepSeek", "local_zstd"), ("Gemini CLI", "local_json"), ("ChatGPT", "web_export")])
        legacy_deepseek = db.execute("SELECT source_id FROM conversation_source WHERE platform_name='DeepSeek' AND source_type='uploaded_file'").fetchone()
        if legacy_deepseek:
            db.execute("DELETE FROM conversation_source WHERE platform_name='DeepSeek' AND source_type='local_zstd' AND source_id NOT IN (SELECT DISTINCT source_id FROM conversation)")
            db.execute("UPDATE conversation_source SET source_type='local_zstd' WHERE source_id=?", (legacy_deepseek[0],))
        for code, name in COURSES:
            db.execute("INSERT OR IGNORE INTO course(course_code, course_name) VALUES(?,?)", (code, name))
        courses = {r["course_name"]: r["course_id"] for r in db.execute("SELECT course_id,course_name FROM course")}
        for course_name, points in KNOWLEDGE_POINTS.items():
            for point in points:
                # Resolve aliases so a renamed seed point is not recreated on the next start/restore.
                ensure_point(db, courses[course_name], point)
        knowledge.seed_outline(db)
        import_history.initialize(db)


def text_from(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        pieces = []
        for item in value:
            if isinstance(item, str):
                pieces.append(item)
            elif isinstance(item, dict) and item.get("type") in {"text", "input_text", "output_text"}:
                pieces.append(str(item.get("text", "")))
        return "\n".join(p for p in pieces if p).strip()
    if isinstance(value, dict):
        return text_from(value.get("text") or value.get("content") or "")
    return ""


INTERNAL_BLOCK = re.compile(r"(?is)<(?:recommended_plugins|environment_context|codex_internal_context|app-context|permissions instructions|send_user_message_question_reply|external_codex_apps_open_page|in-app-browser-context)(?:\s[^>]*)?>.*?</(?:recommended_plugins|environment_context|codex_internal_context|app-context|permissions instructions|send_user_message_question_reply|external_codex_apps_open_page|in-app-browser-context)>")
RUNTIME_NOISE = re.compile(r"(?i)^(?:current runtime context\.|current working directory:|the approval policy changed from|a new version of|"
                           r"\[request interrupted by user|base directory for this skill:)")
# Claude Code wraps editor context and harness notes in tags; keep what the student pointed at, drop the rest.
HARNESS_BLOCK = re.compile(r"(?is)<(system-reminder|local-command-caveat|local-command-stdout|ide_opened_file|task-notification)>.*?</\1>")
IDE_SELECTION = re.compile(r"(?is)<ide_selection>The user selected the lines? (\d+)(?: to (\d+))? from ([^<]*?):\s*(.*?)\s*"
                           r"(?:This may or may not be related to the current task\.)?</ide_selection>")

PASTE_TAG = re.compile(r"</?pasted_content[^>]*>\n?")


def ide_selection(match: re.Match) -> str:
    first, last, path, text = match.groups()
    lines = first if not last or last == first else f"{first}–{last}"
    return f"> 选中 {Path(path.strip()).name} 第 {lines} 行：{text.strip()}\n"


def redact_sensitive(text: str) -> str:
    """Credentials never enter the library; personal details stay until shared (see privacy.py)."""
    return privacy.scrub_credentials(text)


def clean_import_text(text: str) -> str:
    text = IDE_SELECTION.sub(ide_selection, HARNESS_BLOCK.sub("", INTERNAL_BLOCK.sub("", text)))
    text = PASTE_TAG.sub("", text)
    return redact_sensitive(text).strip()


def zstd_decompressed_chunks(path: Path, zstandard_module: Any, chunk_size: int = 128 * 1024) -> Iterator[bytes]:
    """Yield decompressed bytes only after every zstd frame is known to be complete.

    ``stream_reader`` silently treats a truncated frame as normal end-of-file,
    which would let an incomplete JSONL session be imported.  Feeding a
    decompressobj frame by frame exposes ``eof``; every frame must reach it
    before the file is accepted.
    """
    decompressor = zstandard_module.ZstdDecompressor()
    current = None
    frames = 0
    try:
        with path.open("rb") as stream:
            while True:
                block = stream.read(chunk_size)
                if not block:
                    break
                while block:
                    if current is None:
                        current = decompressor.decompressobj()
                    output = current.decompress(block)
                    if output:
                        yield output
                    if current.eof:
                        frames += 1
                        block = current.unused_data
                        current = None
                    else:
                        block = b""
            if current is not None:
                output = current.decompress(b"")
                if output:
                    yield output
                if not current.eof:
                    raise RuntimeError(f"压缩文件不完整：{path.name}")
                frames += 1
    except (OSError, zstandard_module.ZstdError) as exc:
        raise RuntimeError(f"解压会话失败: {path}") from exc
    if frames == 0:
        raise RuntimeError(f"压缩文件不完整：{path.name}")


def zstd_text_lines(path: Path, zstandard_module: Any) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="replace")
    pending = ""
    for chunk in zstd_decompressed_chunks(path, zstandard_module):
        pending += decoder.decode(chunk)
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            yield line
    pending += decoder.decode(b"", final=True)
    if pending:
        yield pending


def iter_records(path: Path):
    if path.suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict):
                    yield item
            return
        if isinstance(payload, dict) and isinstance(payload.get("conversations"), list):
            for item in payload["conversations"]:
                if isinstance(item, dict):
                    yield item
            return
        if isinstance(payload, dict):
            yield payload
            return
        return
    if path.suffix in {".zst", ".zstd"}:
        # Prefer the Python dependency so a system zstd CLI is not required.
        try:
            import zstandard
        except ImportError:
            zstandard = None
        if zstandard is not None:
            for line in zstd_text_lines(path, zstandard):
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    yield record
            return
        executable = shutil.which("zstd") or str(Path.home() / "scoop" / "apps" / "miniconda3" / "current" / "Library" / "bin" / "zstd.exe")
        if not Path(executable).exists() and not shutil.which("zstd"):
            raise RuntimeError(f"读取 {path.name} 需要安装 zstandard 或 zstd")
        process = subprocess.Popen([executable, "-dc", str(path)], stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        assert process.stdout is not None
        for line in process.stdout:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record
        process.stdout.close()
        if process.wait() != 0:
            raise RuntimeError(f"解压会话失败: {path}")
        return
    with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def timestamp_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
    return str(value)


def parse_conversation(path: Path, platform: str, source_name: str | None = None) -> dict[str, Any]:
    messages = []
    file_stem = Path(source_name).stem if source_name else path.stem
    source_id = file_stem
    started = None
    title = file_stem
    turn_model = None
    for record in iter_records(path):
        key = model = None
        timestamp = timestamp_text(record.get("timestamp") or record.get("time") or record.get("createdAt"))
        started = started or timestamp
        if platform == "Codex":
            if record.get("type") == "session_meta":
                source_id = record.get("payload", {}).get("session_id") or record.get("payload", {}).get("id") or source_id
            payload = record.get("payload", {})
            if record.get("type") == "turn_context":
                turn_model = payload.get("model")
            if record.get("type") != "response_item" or payload.get("role") not in {"user", "assistant"}:
                continue
            content = clean_import_text(text_from(payload.get("content")))
            speaker = payload.get("role")
            key, model = payload.get("id"), payload.get("model") or turn_model
        elif platform == "Claude Code":
            if record.get("type") not in {"user", "assistant"}:
                continue
            source_id = record.get("sessionId", source_id)
            message = record.get("message", record)
            content = clean_import_text(text_from(message.get("content")))
            speaker = message.get("role", record.get("type"))
            key, model = record.get("uuid"), message.get("model")
        elif platform == "Pi":
            if record.get("type") == "session":
                source_id = record.get("id", source_id)
            if record.get("type") != "message":
                continue
            source_id = record.get("sessionId", source_id)
            message = record.get("message", {})
            content = clean_import_text(text_from(message.get("content")))
            speaker = message.get("role")
            key, model = record.get("id"), message.get("model")
        elif platform == "Gemini CLI":
            if not isinstance(record.get("messages"), list):
                continue
            source_id = record.get("sessionId", source_id)
            for item in record["messages"]:
                speaker = {"user": "user", "gemini": "assistant"}.get(item.get("type"))
                content = clean_import_text(text_from(item.get("content")))
                if speaker and content:
                    messages.append({"speaker": speaker, "content": content, "created_at": timestamp_text(item.get("timestamp")),
                                     "external_key": item.get("id"), "model_name": item.get("model") if speaker == "assistant" else None})
                    if title == file_stem and speaker == "user":
                        title = re.sub(r"\s+", " ", content).split("\n", 1)[0][:120]
            break
        elif platform == "DeepSeek":
            if record.get("type") == "session":
                source_id = record.get("id", source_id)
                continue
            if record.get("type") == "session/title":
                title = record.get("data", {}).get("title") or title
                continue
            if record.get("type") not in {"user/message", "assistant/message"}:
                continue
            data = record.get("data", {})
            message = data.get("message", {}) if isinstance(data.get("message"), dict) else {}
            speaker = message.get("role") or ("user" if record.get("type") == "user/message" else "assistant")
            content = clean_import_text(text_from(data.get("content") or message.get("content")))
            key, model = message.get("id") or data.get("message_id"), message.get("model") or data.get("model")
        else:
            source_id = record.get("session_id") or record.get("sessionId") or record.get("id") or source_id
            message = record.get("message", record)
            content = clean_import_text(text_from(message.get("content") if isinstance(message, dict) else message))
            speaker = message.get("role") if isinstance(message, dict) else record.get("role")
        if speaker in {"user", "assistant"} and content and not RUNTIME_NOISE.search(content):
            messages.append({"speaker": speaker, "content": content, "created_at": timestamp,
                             "external_key": str(key) if key else None, "model_name": model if speaker == "assistant" else None})
            if title == file_stem and speaker == "user":
                title = re.sub(r"\s+", " ", content).split("\n", 1)[0][:120]
    if not messages:
        raise ValueError(f"{path.name} 里没有可导入的消息")
    return {"source_id": source_id, "title": redact_sensitive(title) or "未命名会话", "started_at": started, "messages": messages, "path": str(path)}


def is_chatgpt_export(payload: Any) -> bool:
    items = payload if isinstance(payload, list) else [payload]
    return any(isinstance(item, dict) and isinstance(item.get("mapping"), dict) for item in items)


class ChatTreeError(ValueError):
    """A source graph cannot be projected into valid reading paths."""


def project_chatgpt_tree(conversation: dict[str, Any]):
    """Project parent links onto visible messages independently of JSON object order."""
    mapping = conversation["mapping"]
    visible = {}
    for key, node in mapping.items():
        message = node.get("message") or {}
        role = (message.get("author") or {}).get("role")
        content = message.get("content") or {}
        metadata = message.get("metadata") or {}
        if role not in {"user", "assistant"} or metadata.get("is_visually_hidden_from_conversation"):
            continue
        if content.get("content_type") not in {"text", "multimodal_text"}:
            continue  # tool calls, code execution, browsing results, reasoning traces
        text = clean_import_text("\n".join(part for part in content.get("parts") or [] if isinstance(part, str)))
        if text:
            created = message.get("create_time")
            visible[key] = {"external_key": key, "speaker": role, "content": text,
                            "model_name": metadata.get("model_slug") if role == "assistant" else None,
                            "created_at": datetime.fromtimestamp(created, timezone.utc).isoformat() if isinstance(created, (int, float)) else None}
    if not visible:
        return [],[],None
    nearest = {key:key for key in visible}
    def visible_ancestor(key):
        pending,walked=[],set()
        while key in mapping and key not in nearest:
            if key in walked:
                raise ChatTreeError("隐藏节点的父链存在循环，请核对导出文件")
            walked.add(key)
            pending.append(key)
            key=mapping[key].get("parent")
        ancestor=nearest.get(key)
        for node in pending:
            nearest[node]=ancestor
        return ancestor
    parents={key:visible_ancestor(mapping[key].get("parent")) for key in visible}
    children={}
    for key,parent in parents.items():
        children.setdefault(parent,[]).append(key)
    # Preserve chronology for siblings with timestamps. An exporter may
    # reorder its JSON keys on every run, so use stable IDs to resolve ties.
    for siblings in children.values():
        if len(siblings)>1:
            siblings.sort(key=lambda key:(visible[key]["created_at"] is None,visible[key]["created_at"] or "",key))
    order,depths=[],{}
    stack=[(root,1) for root in reversed(children.get(None,()))]
    while stack:
        key,depth=stack.pop()
        order.append(key)
        depths[key]=depth
        stack.extend((child,depth+1) for child in reversed(children.get(key,())))
    if len(order)!=len(visible):
        raise ChatTreeError("可见消息的父链存在循环，请核对导出文件")
    tip=visible_ancestor(conversation.get("current_node"))
    inferred=None
    if tip is None:
        leaves=(key for key in order if key not in children)
        tip=max(leaves,key=lambda key:(visible[key]["created_at"] or "",depths[key],key))
        inferred=tip
    chain=[]
    while tip is not None:
        chain.append(tip)
        tip=parents[tip]
    active_keys=set(chain)
    nodes=[]
    for key in order:
        msg=visible[key]
        active=key in active_keys
        nodes.append({"key": key, "parent": parents[key],
                      "active": active, "speaker": msg["speaker"], **({} if active else {"message": msg})})
    return [visible[key] for key in reversed(chain)],nodes,inferred


def chatgpt_tree(conversation: dict[str,Any]) -> tuple[list[dict],list[dict]]:
    messages,nodes,_=project_chatgpt_tree(conversation)
    return messages,nodes


def chatgpt_thread(conversation: dict[str, Any]) -> list[dict[str, Any]]:
    return chatgpt_tree(conversation)[0]


def chatgpt_candidates(path: Path, payload: Any, include_branches: bool = True, *, first_position: int = 1):
    """Yield independent (record, error) pairs so one bad tree cannot hide its neighbours."""
    if not is_chatgpt_export(payload):
        raise ValueError(f"{path.name} 不是 ChatGPT 导出的 conversations.json")
    for pos, conversation in enumerate(payload if isinstance(payload, list) else [payload], first_position):
        try:
            messages, branch, inferred = project_chatgpt_tree(conversation)
            if not messages:
                continue
            source_id = str(conversation.get("conversation_id") or conversation.get("id") or "")
            if not source_id:
                raise ValueError("缺少会话编号")
            created = conversation.get("create_time")
            title = (conversation.get("title") or "").strip() or re.sub(r"\s+", " ", messages[0]["content"])[:120]
            parsed = {"source_id": source_id, "title": redact_sensitive(title) or "未命名会话",
                      "started_at": datetime.fromtimestamp(created, timezone.utc).isoformat() if isinstance(created, (int,float)) else messages[0]["created_at"],
                      "messages": messages, "path": str(path)}
            if isinstance(conversation.get("is_archived"),bool):
                parsed["source_archived"]=conversation["is_archived"]
            if include_branches:
                parsed["messages"] = messages + [n["message"] for n in branch if "message" in n]
                parsed["branch"] = [{k: v for k,v in n.items() if k != "message"} for n in branch]
                if inferred is not None:
                    parsed["inferred_tip"]=inferred
            yield parsed, None
        except ChatTreeError as error:
            yield None,f"第 {pos} 条会话{error}"
        except (ValueError, TypeError, KeyError, AttributeError, OSError, OverflowError) as error:
            yield None, f"第 {pos} 条会话的结构或时间无效（{type(error).__name__}）"


def parse_chatgpt_export(path: Path, include_branches: bool = False) -> list[dict[str, Any]]:
    """Parse a complete ChatGPT export; CLI imports report invalid input before writing."""
    payload = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    parsed = []
    for chat, error in chatgpt_candidates(path, payload, include_branches):
        if error:
            raise ValueError(error)
        parsed.append(chat)
    if not parsed:
        raise ValueError(f"{path.name} 里没有可导入的消息")
    return parsed


def parse_file(path: Path, platform: str, source_name: str | None = None) -> list[dict[str, Any]]:
    """Every supported source as a list of conversations (Agent files hold one, web exports many)."""
    return parse_chatgpt_export(path, include_branches=True) if platform == "ChatGPT" else [parse_conversation(path, platform, source_name)]


def guess_course(text: str) -> str:
    lowered = text.lower()
    for course, terms in COURSE_RULES:
        if any(term.lower() in lowered for term in terms):
            return course
    return "通用学习"


def ensure_course(db: sqlite3.Connection, name: str) -> int:
    row = db.execute("SELECT course_id FROM course WHERE course_name=?", (name,)).fetchone()
    if row:
        return int(row[0])
    code = next(code for code in (f"C{n}" for n in itertools.count(1)) if not db.execute("SELECT 1 FROM course WHERE course_code=?", (code,)).fetchone())
    return int(db.execute("INSERT INTO course(course_code, course_name) VALUES(?,?)", (code, name)).lastrowid)


def source_row(db: sqlite3.Connection, platform: str) -> sqlite3.Row:
    return db.execute("SELECT * FROM conversation_source WHERE platform_name=?", (platform,)).fetchone()


def import_file(path: Path, platform: str, context: dict | None = None) -> dict[str, Any]:
    parsed = parse_conversation(path, platform)
    return import_parsed({**parsed, **(context or {})}, platform)


def import_export_file(path: Path, platform: str) -> list[dict[str, Any]]:
    """Import every conversation in one file; each conversation is its own transaction."""
    context = import_history.batch_context(path.name)
    parsed_rows = chatgpt_archive.prepared(path,platform,chatgpt_candidates) if path.suffix.lower()==".zip" else parse_file(path,platform)
    return [import_parsed({**parsed, **context}, platform) for parsed in parsed_rows]


def import_parsed(parsed: dict[str, Any], platform: str) -> dict[str, Any]:
    path = Path(parsed["path"])
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        source = source_row(db, platform)
        existing = db.execute("SELECT conversation_id FROM conversation WHERE owner_id=? AND source_id=? AND source_conversation_id=?", (DEMO_USER_ID, source["source_id"], parsed["source_id"])).fetchone()
        cid = existing[0] if existing else None
        plan = import_history.plan(db, cid, parsed)
        if plan["status"] == "DUPLICATE":
            return {"status": "SKIPPED", "result_code": "SKIPPED_DUPLICATE", "path": str(path),
                    "conversation_id": cid, "messages": 0, "needs_alignment": plan.get("needs_alignment", False)}
        if existing:
            mode = "APPEND" if plan.get("manual") else "UPDATE"
            batch, receipt = import_history.write_messages(db, DEMO_USER_ID, cid, parsed, plan["ids"], mode,
                                                          plan["new_identities"],plan["new_models"],plan.get("source_state"))
            added = plan["ids"].count(None)
            db.execute("UPDATE conversation SET updated_at=? WHERE conversation_id=?", (now(), cid))
            db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,after_data) VALUES(?,?,?,?,?)",
                       (DEMO_USER_ID, "IMPORT_CONTINUATION", "conversation", cid, json.dumps({"batch_id": batch, "added": added})))
            mistake_detect.scan(db, DEMO_USER_ID, [cid])  # 体检：新接上的消息里有没有没弄懂 / AI 答错的地方
            return {"status":"SUCCESS","result_code":"UPDATED","path":str(path),"conversation_id":cid,"messages":added,
                    "new_identities":len(plan["new_identities"]),"new_models":len(plan["new_models"]),
                    **({"source_state":plan["source_state"]} if plan.get("source_state") else {}),
                    "batch_id":batch,"receipt_id":receipt}
        course_name = guess_course(parsed["title"] + " " + " ".join(m["content"] for m in parsed["messages"][:10]))
        course = db.execute("SELECT course_id FROM course WHERE course_name=?", (course_name,)).fetchone()
        job = db.execute(
            "INSERT INTO import_job(owner_id,source_id,file_name,source_conversation_id,status,result_code) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(owner_id,source_id,file_name,source_conversation_id) DO UPDATE SET "
            "status='SUCCESS',result_code='SUCCESS',error_message=NULL,total_messages=0,created_at=CURRENT_TIMESTAMP "
            "RETURNING import_job_id",
            (DEMO_USER_ID, source["source_id"], str(path), parsed["source_id"], "SUCCESS", "SUCCESS")).fetchone()
        conversation = db.execute("INSERT INTO conversation(owner_id,course_id,source_id,import_job_id,source_conversation_id,title,started_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (DEMO_USER_ID, course[0], source["source_id"], job["import_job_id"], parsed["source_id"], parsed["title"], parsed["started_at"], now()))
        conversation_id = conversation.lastrowid
        batch, receipt = import_history.write_messages(db, DEMO_USER_ID, conversation_id, parsed, plan["ids"], "CREATE",
                                                      source_state=plan.get("source_state"))
        whole = (parsed["title"] + " " + " ".join(m["content"] for m in parsed["messages"])).lower()
        for tag_name in re.findall(r"#[\w\u4e00-\u9fff-]+", whole):
            tag_id = ensure_tag(db, tag_name[1:][:50], DEMO_USER_ID)
            db.execute("INSERT OR IGNORE INTO conversation_tag VALUES(?,?)", (conversation_id, tag_id))
        for rule_course, point_name, terms in POINT_RULES:
            matched_terms = [term for term in terms if term.lower() in whole]
            if matched_terms and rule_course == course_name:
                # Resolve the rule's seed name through aliases: a renamed or merged
                # point must still receive this rule-generated link.
                point_id = ensure_point(db, course[0], point_name)
                db.execute("INSERT OR IGNORE INTO conversation_point(conversation_id,point_id,source,evidence,status) VALUES(?,?,?,?,?)", (conversation_id, point_id, "rule", json.dumps(matched_terms, ensure_ascii=False), "PROPOSED"))
        db.execute("UPDATE import_job SET total_messages=? WHERE import_job_id=?", (len(parsed["messages"]), job["import_job_id"]))
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,after_data) VALUES(?,?,?,?,?)", (DEMO_USER_ID, "IMPORT", "conversation", conversation_id, json.dumps({"source": platform, "path": str(path)}, ensure_ascii=False)))
        mistake_detect.scan(db, DEMO_USER_ID, [conversation_id])  # 体检：导入时顺手找出错题候选，等学生确认
        return {"status": "SUCCESS", "path": str(path), "conversation_id": conversation_id, "messages": len(parsed["messages"]), "batch_id": batch,"receipt_id":receipt}


def source_files() -> list[tuple[Path, str]]:
    files = {}
    for platform, root in SOURCE_ROOTS.items():
        if not root.exists():
            continue
        patterns = ["*.jsonl", "*.jsonl.zst", "*.jsonl.zstd"]
        if platform in {"DeepSeek", "Gemini CLI"}:
            patterns.append("*.json")
        for pattern in patterns:
            for path in root.rglob(pattern):
                if platform == "Codex" and not any(part in {"sessions", "archived_sessions"} for part in path.parts):
                    continue
                if platform == "Claude Code" and ("projects" not in path.parts and "transcripts" not in path.parts):
                    continue
                if platform == "Gemini CLI" and "chats" not in path.parts:
                    continue
                files[(str(path).lower(), platform)] = path
    return sorted(((path, platform) for (_, platform), path in files.items()), key=lambda item: item[0].stat().st_mtime)


def scan_and_import() -> list[dict[str, Any]]:
    def record_failure(path: Path, platform: str, result_code: str, message: str) -> None:
        with connect() as db:
            source = source_row(db, platform)
            existing = db.execute("SELECT import_job_id FROM import_job WHERE owner_id=? AND source_id=? AND file_name=? AND source_conversation_id=?", (DEMO_USER_ID, source["source_id"], str(path), path.stem)).fetchone()
            if existing:
                db.execute("UPDATE import_job SET status='FAILED',result_code=?,error_message=?,created_at=CURRENT_TIMESTAMP WHERE import_job_id=?", (result_code, message, existing[0]))
            else:
                db.execute("INSERT INTO import_job(owner_id,source_id,file_name,source_conversation_id,status,result_code,error_message) VALUES(?,?,?,?,?,?,?)", (DEMO_USER_ID, source["source_id"], str(path), path.stem, "FAILED", result_code, message))
    results = []
    context = import_history.batch_context("本机扫描")
    for path, platform in source_files():
        try:
            results.append(import_file(path, platform, context))
        except ValueError as exc:
            record_failure(path, platform, "SKIPPED_EMPTY", str(exc))
            results.append({"status": "SKIPPED", "path": str(path), "messages": 0, "result_code": "SKIPPED_EMPTY", "reason": str(exc)})
        except RuntimeError as exc:
            record_failure(path, platform, "FAILED_PARSE", str(exc))
            results.append({"status": "FAILED", "path": str(path), "messages": 0, "result_code": "FAILED_PARSE", "reason": str(exc)})
    return results


def read_bundle(manifest_path: Path, annotations_path: Path) -> tuple[list[dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """Validate both immutable snapshots before opening or changing the database."""
    def records(path: Path) -> list[dict[str, Any]]:
        result = []
        with path.open(encoding="utf-8") as stream:
            for line_no, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{path.name} 第 {line_no} 行 JSON 无效") from exc
                if not isinstance(row, dict):
                    raise ValueError(f"{path.name} 第 {line_no} 行必须是对象")
                result.append(row)
        if not result:
            raise ValueError(f"{path.name} 不能为空")
        return result

    def require(condition: bool, message: str) -> None:
        if not condition:
            raise ValueError(message)

    def string_list(value: Any) -> bool:
        return isinstance(value, list) and all(isinstance(x, str) and x.strip() for x in value) and len(set(value)) == len(value)

    def key(row: dict[str, Any]) -> tuple[str, str]:
        platform, source_id = row.get("platform"), row.get("source_id")
        require(isinstance(platform, str) and platform in PLATFORMS, "快照包含不支持的来源平台")
        require(isinstance(source_id, str) and bool(source_id.strip()), "快照的 source_id 必须是非空字符串")
        return platform, source_id

    conversations = records(manifest_path)
    seen: set[tuple[str, str]] = set()
    for row in conversations:
        identity = key(row)
        require(identity not in seen, "会话快照包含重复的来源平台与会话 ID")
        seen.add(identity)
        for field in ("title", "summary"):
            require(isinstance(row.get(field), str) and bool(row[field].strip()), f"会话的 {field} 必须是非空字符串")
        require(row.get("started_at") is None or isinstance(row["started_at"], str), "started_at 必须是字符串或 null")
        messages = row.get("messages")
        require(isinstance(messages, list) and bool(messages), "会话必须包含消息列表")
        for message in messages:
            require(isinstance(message, dict), "消息必须是对象")
            require(isinstance(message.get("speaker"), str) and message["speaker"] in {"user", "assistant", "system"}, "消息发送者无效")
            require(isinstance(message.get("content"), str) and bool(message["content"].strip()), "消息正文不能为空")
            require(message.get("created_at") is None or isinstance(message["created_at"], str), "消息时间必须是字符串或 null")
        expected = {"message_count": len(messages), "user_message_count": sum(m["speaker"] == "user" for m in messages), "assistant_message_count": sum(m["speaker"] == "assistant" for m in messages)}
        for field, count in expected.items():
            require(type(row.get(field)) is int and row[field] == count, f"会话的 {field} 与消息列表不一致")
        for field in ("tags", "knowledge_points"):
            require(string_list(row.get(field)), f"{field} 必须是不含重复项的非空字符串列表")
        require(row.get("course") is None or (isinstance(row["course"], str) and bool(row["course"].strip())), "course 必须是非空字符串或省略")

    annotations: dict[tuple[str, str], dict[str, Any]] = {}
    for row in records(annotations_path):
        identity = key(row)
        require(identity not in annotations, "标注快照包含重复的来源平台与会话 ID")
        for field in ("summary_manual", "intent"):
            require(isinstance(row.get(field), str) and bool(row[field].strip()), f"标注的 {field} 不能为空")
        for field in ("topics", "key_points", "unresolved_questions", "action_items"):
            value = row.get(field)
            require(isinstance(value, list) and all(isinstance(x, str) for x in value), f"标注的 {field} 必须是字符串列表")
        require(isinstance(row.get("quality"), str) and row["quality"] in {"有效", "混合", "低价值"}, "标注 quality 无效")
        require(isinstance(row.get("confidence"), str) and row["confidence"] in {"high", "medium", "low"}, "标注 confidence 无效")
        annotations[identity] = row
    require(seen == set(annotations), "会话与标注必须按来源平台、会话 ID 一一对应")
    return conversations, annotations


def latest_curation(db: sqlite3.Connection, conversation_id: int) -> sqlite3.Row | None:
    return db.execute("SELECT a.created_at,a.after_data,u.display_name actor_name FROM audit_log a JOIN app_user u ON u.user_id=a.actor_id WHERE a.table_name='conversation' AND a.record_id=? AND a.operation='CURATE' ORDER BY a.audit_id DESC LIMIT 1", (conversation_id,)).fetchone()


def restore_bundled(manifest_path: Path | None = None, annotations_path: Path | None = None) -> dict[str, Any]:
    """Restore missing data atomically, preserving existing user work and message IDs."""
    manifest_path = manifest_path or BASE_DIR / "staging" / "structured_manifest_final.jsonl"
    annotations_path = annotations_path or BASE_DIR / "staging" / "manual_annotations_all.jsonl"
    conversations, annotations = read_bundle(manifest_path, annotations_path)
    source_context = {**import_history.batch_context("结构化快照"), "path": str(manifest_path)}
    init_db()
    result = {"inserted": 0, "skipped": 0, "messages_added": 0, "summaries_added": 0, "annotations_added": 0, "tag_links_added": 0, "point_links_added": 0}
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        for row in conversations:
            curated_fields: set[str] = set()
            source = source_row(db, row["platform"])
            existing = db.execute("SELECT * FROM conversation WHERE owner_id=? AND source_id=? AND source_conversation_id=?", (DEMO_USER_ID, source["source_id"], row["source_id"])).fetchone()
            if existing:
                conversation_id, course_id = existing["conversation_id"], existing["course_id"]
                curation = latest_curation(db, conversation_id)
                if curation:
                    curated_fields = set(json.loads(curation["after_data"])["curated_fields"])
                stored = [(m["seq_no"], m["speaker"], m["content"], m["created_at"]) for m in db.execute("SELECT seq_no,speaker,content,created_at FROM message WHERE conversation_id=? ORDER BY seq_no", (conversation_id,))]
                expected = [(i, m["speaker"], m["content"], m.get("created_at")) for i, m in enumerate(row["messages"], 1)]
                if stored[:len(expected)] != expected:
                    raise ValueError(f"{row['platform']} 会话 {row['source_id']} 与已有数据不同，已撤销本次恢复")
                if not existing["summary"]:
                    db.execute("UPDATE conversation SET summary=? WHERE conversation_id=?", (row["summary"], conversation_id))
                    result["summaries_added"] += 1
                result["skipped"] += 1
            else:
                # Newer snapshots carry the course; older ones are re-derived with the keyword rules.
                course_name = row.get("course") or guess_course(row["title"] + " " + " ".join(m["content"] for m in row["messages"][:10]))
                course_id = ensure_course(db, course_name)
                job_id = db.execute("INSERT INTO import_job(owner_id,source_id,file_name,source_conversation_id,status,total_messages) VALUES(?,?,?,?,?,?) ON CONFLICT(owner_id,source_id,file_name,source_conversation_id) DO UPDATE SET status='SUCCESS',total_messages=excluded.total_messages RETURNING import_job_id", (DEMO_USER_ID, source["source_id"], str(manifest_path.resolve()), row["source_id"], "SUCCESS", len(row["messages"]))).fetchone()[0]
                updated = next((m.get("created_at") for m in reversed(row["messages"]) if m.get("created_at")), None) or row.get("started_at") or now()
                cursor = db.execute("INSERT INTO conversation(owner_id,course_id,source_id,import_job_id,source_conversation_id,title,summary,started_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)", (DEMO_USER_ID, course_id, source["source_id"], job_id, row["source_id"], row["title"], row["summary"], row.get("started_at"), updated))
                conversation_id = cursor.lastrowid
                db.executemany("INSERT INTO message(conversation_id,seq_no,speaker,content,created_at) VALUES(?,?,?,?,?)", [(conversation_id, seq, m["speaker"], m["content"], m.get("created_at")) for seq, m in enumerate(row["messages"], 1)])
                result["inserted"] += 1
                result["messages_added"] += len(row["messages"])
                result["summaries_added"] += 1
                import_history.record_existing(db, DEMO_USER_ID, conversation_id, source_context,newly_created=True)
            for seq, msg in enumerate(row["messages"], 1):
                if msg.get("model_name") and msg["speaker"] == "assistant":
                    mid = db.execute("SELECT message_id FROM message WHERE conversation_id=? AND seq_no=?", (conversation_id, seq)).fetchone()[0]
                    import_history.save_model(db, mid, msg)
            for name in ([] if "tags" in curated_fields else row["tags"]):
                tag_id = ensure_tag(db, name, DEMO_USER_ID)
                result["tag_links_added"] += db.execute("INSERT OR IGNORE INTO conversation_tag(conversation_id,tag_id) VALUES(?,?)", (conversation_id, tag_id)).rowcount
            for name in row["knowledge_points"]:
                point_id = ensure_point(db, course_id, name)
                result["point_links_added"] += db.execute("INSERT OR IGNORE INTO conversation_point(conversation_id,point_id,source) VALUES(?,?,?)", (conversation_id, point_id, "bundled")).rowcount
            note = annotations[(row["platform"], row["source_id"])]
            result["annotations_added"] += db.execute("INSERT OR IGNORE INTO conversation_annotation(conversation_id,summary_manual,intent,topics_json,key_points_json,unresolved_questions_json,action_items_json,quality,confidence,source,review_status) VALUES(?,?,?,?,?,?,?,?,?,'MANUAL','CONFIRMED')", (conversation_id, note["summary_manual"], note["intent"], *(json.dumps(note[field], ensure_ascii=False) for field in ("topics", "key_points", "unresolved_questions", "action_items")), note["quality"], note["confidence"])).rowcount
        result["integrity_check"] = db.execute("PRAGMA integrity_check").fetchone()[0]
        result["foreign_key_violations"] = len(db.execute("PRAGMA foreign_key_check").fetchall())
        if result["integrity_check"] != "ok" or result["foreign_key_violations"]:
            raise ValueError("数据库未通过完整性检查，已撤销本次恢复")
        result["counts"] = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("conversation", "message", "conversation_annotation", "conversation_tag", "conversation_point")}
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,after_data) VALUES(?,?,?,?)", (DEMO_USER_ID, "RESTORE_BUNDLED", "conversation", json.dumps(result, ensure_ascii=False)))
    return result


REAL_SAMPLE = BASE_DIR / "staging" / "real_sample"


def restore_real_sample() -> dict[str, Any]:
    """Add the redacted real conversations (see DATA_POLICY.md) and run the import check on them."""
    result = restore_bundled(Path(f"{REAL_SAMPLE}_manifest.jsonl"), Path(f"{REAL_SAMPLE}_annotations.jsonl"))
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        ids = [r[0] for r in db.execute("SELECT conversation_id FROM conversation WHERE owner_id=? AND source_conversation_id LIKE 'real-%'", (DEMO_USER_ID,))]
        result["check"] = mistake_detect.scan(db, DEMO_USER_ID, ids)
    return result


DEMO_ANCHOR = datetime(2026, 11, 13, 22, 0, tzinfo=timezone.utc)  # "today" of the simulated semester


def seed_demo_activity(activity_path: Path | None = None) -> dict[str, Any]:
    """Add the simulated semester of study work on top of the restored demo conversations.

    Annotations, review cards, review history, favorites and reading positions come from
    ``staging/demo_activity.jsonl``. Reviews are replayed through ``apply_review`` so every
    card and log row obeys the real scheduler. All activity is shifted forward by whole days
    so the simulated "today" lands on the real today and the due queue looks live. Runs once
    per database (an audit_log marker guards it) and only touches the demo conversations.
    """
    activity_path = activity_path or BASE_DIR / "staging" / "demo_activity.jsonl"
    rows = [json.loads(line) for line in activity_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    shift = timedelta(days=max(0, (datetime.now(timezone.utc) - DEMO_ANCHOR).days))
    at = lambda text: datetime.fromisoformat(text.replace("Z", "+00:00")) + shift
    result = {"annotations": 0, "review_cards": 0, "review_logs": 0, "favorites": 0, "reading_states": 0, "confirmed_points": 0, "shift_days": shift.days}
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM audit_log WHERE operation='SEED_DEMO'").fetchone():
            return {**result, "skipped": True}
        for row in rows:
            source = source_row(db, row["platform"])
            conversation = db.execute("SELECT conversation_id FROM conversation WHERE owner_id=? AND source_id=? AND source_conversation_id=?", (DEMO_USER_ID, source["source_id"], row["source_id"])).fetchone()
            if not conversation:
                raise ValueError(f"演示活动引用的会话 {row['source_id']} 不存在，请先恢复附带数据")
            cid = conversation[0]
            message = {r["seq_no"]: r["message_id"] for r in db.execute("SELECT seq_no,message_id FROM message WHERE conversation_id=?", (cid,))}
            for mark in row["marks"]:
                resolved = mark.get("resolved_at")
                db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content,is_resolved,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                           (message[mark["seq_no"]], DEMO_USER_ID, mark["type"], mark["content"], int(bool(resolved)), sql_time(at(mark["created_at"])), sql_time(at(resolved or mark["created_at"]))))
                result["annotations"] += 1
            for card in row["cards"]:
                created = sql_time(at(card["created_at"]))
                card_id = db.execute("INSERT INTO review_card(message_id,owner_id,question,answer,due_at,interval_days) VALUES(?,?,?,?,?,0) ON CONFLICT(owner_id,message_id) DO NOTHING RETURNING review_card_id",
                                     (message[card["seq_no"]], DEMO_USER_ID, card["question"], card["answer"], created)).fetchone()
                if not card_id:
                    continue
                result["review_cards"] += 1
                for review in card["reviews"]:
                    current = db.execute("SELECT * FROM review_card WHERE review_card_id=?", (card_id[0],)).fetchone()
                    apply_review(db, current, review["grade"], at(review["at"]))
                    result["review_logs"] += 1
            if row.get("favorite") or row.get("last_opened_at"):
                last = message.get(row.get("last_read_seq"))
                db.execute("INSERT INTO conversation_state(owner_id,conversation_id,is_favorite,last_message_id,last_opened_at) VALUES(?,?,?,?,?) ON CONFLICT(owner_id,conversation_id) DO NOTHING",
                           (DEMO_USER_ID, cid, int(bool(row.get("favorite"))), last, sql_time(at(row["last_opened_at"])) if row.get("last_opened_at") else None))
                result["favorites"] += int(bool(row.get("favorite")))
                result["reading_states"] += int(bool(row.get("last_opened_at")))
            if row.get("confirm_point"):
                result["confirmed_points"] += db.execute("UPDATE conversation_point SET status='CONFIRMED',confirmed_by=?,confirmed_at=? WHERE conversation_id=? AND status='PROPOSED'", (DEMO_USER_ID, sql_time(at(row["marks"][0]["created_at"] if row["marks"] else DEMO_ANCHOR.isoformat())), cid)).rowcount
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,after_data) VALUES(?,?,?,?)", (DEMO_USER_ID, "SEED_DEMO", "annotation", json.dumps(result, ensure_ascii=False)))
    return result


class AnnotationInput(BaseModel):
    message_id: int
    annotation_type: str
    content: str
    point_ids: list[int] | None = None


class ReviewInput(BaseModel):
    message_id: int
    question: str
    answer: str
    source_annotation_id: int | None = None


TODO_TYPES = {"QUESTION", "CORRECTION", "IMPORTANT"}


class AnnotationUpdate(BaseModel):
    content: str | None = None
    is_resolved: bool | None = None
    point_ids: list[int] | None = None


class PointDecision(BaseModel):
    status: str


class PointAssignment(BaseModel):
    point_id: int | None = None
    point_name: str | None = None
    allow_similar: bool = False
    evidence: str = ""


class TagInput(BaseModel):
    tag_id: int | None = None
    tag_name: str | None = None
    allow_similar: bool = False


class PointNoteInput(BaseModel):
    content: str


class ClassificationReview(BaseModel):
    review_status: str


class CurationInput(BaseModel):
    course_id: int | None = None
    title: str | None = None
    summary: str | None = None
    tags: list[str] | None = None
    tags_allow_similar: bool = False


app = FastAPI(title="StudyVault", version="0.1.0")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/")
def home() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/summary")
def summary() -> dict[str, Any]:
    with connect() as db:
        queries = {
            "conversations": "SELECT COUNT(*) FROM conversation WHERE owner_id=?",
            "messages": "SELECT COUNT(*) FROM message m JOIN conversation c USING(conversation_id) WHERE c.owner_id=?",
            "annotations": """SELECT COUNT(*) FROM annotation a JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
                WHERE a.author_id=c.owner_id AND c.owner_id=? AND a.is_resolved=0""",
            "open_tasks": """SELECT COUNT(*) FROM annotation a JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
                WHERE a.author_id=c.owner_id AND c.owner_id=? AND a.is_resolved=0 AND a.annotation_type IN ('QUESTION','CORRECTION','IMPORTANT')""",
            "due": """SELECT COUNT(*) FROM review_card r JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
                WHERE r.owner_id=c.owner_id AND c.owner_id=? AND r.status='ACTIVE' AND r.due_at<=CURRENT_TIMESTAMP""",
        }
        counts = {key: db.execute(query, (DEMO_USER_ID,)).fetchone()[0] for key, query in queries.items()}
        recent = [dict(row) for row in db.execute("SELECT c.conversation_id,c.title,c.updated_at,s.platform_name,co.course_name,COUNT(m.message_id) message_count FROM conversation c JOIN conversation_source s ON s.source_id=c.source_id JOIN course co ON co.course_id=c.course_id LEFT JOIN message m ON m.conversation_id=c.conversation_id WHERE c.owner_id=? GROUP BY c.conversation_id ORDER BY c.updated_at DESC LIMIT 8", (DEMO_USER_ID,))]
        today = datetime.now().date().isoformat()
        upcoming = [dict(row) for row in db.execute("""WITH next_up AS (
            SELECT p.plan_id,p.title,p.course_id,p.exam_date,co.course_name,t.task_id,t.study_date,t.chapter,t.activity,t.minutes,
                   row_number() OVER(PARTITION BY p.plan_id ORDER BY t.study_date,t.task_id) pos
            FROM exam_plan p JOIN exam_task t USING(plan_id) JOIN course co USING(course_id)
            WHERE p.owner_id=? AND p.exam_date>=? AND t.active=1 AND t.done=0)
            SELECT plan_id,title,course_id,exam_date,course_name,task_id,study_date,chapter,activity,minutes
            FROM next_up WHERE pos=1 ORDER BY study_date,exam_date,plan_id LIMIT 4""", (DEMO_USER_ID,today))]
        return {"counts": counts, "recent": recent, "today": today, "upcoming": upcoming}


@app.get("/api/courses")
def courses() -> list[dict[str, Any]]:
    with connect() as db:
        return [dict(row) for row in db.execute("SELECT course_id,course_code,course_name FROM course ORDER BY course_name")]


@app.get("/api/knowledge-points")
def knowledge_points(course_id: int | None = None, q: str = "") -> list[dict[str, Any]]:
    with connect() as db:
        if q:
            return suggest_points(db, DEMO_USER_ID, q, course_id, 200)["items"]
        if course_id is None:
            rows = db.execute("SELECT point_id,course_id,point_name FROM knowledge_point ORDER BY point_name")
        else:
            rows = db.execute("SELECT point_id,course_id,point_name FROM knowledge_point WHERE course_id=? ORDER BY point_name", (course_id,))
        return [dict(row) for row in rows]


@app.get("/api/sources")
def sources() -> list[dict[str, Any]]:
    with connect() as db:
        return [dict(row) for row in db.execute("SELECT source_id,platform_name FROM conversation_source ORDER BY platform_name")]


def fts_match(value: str) -> str:
    tokens = re.findall(r"[\w\u4e00-\u9fff]+", value, flags=re.UNICODE)
    return " AND ".join(f'"{token.replace(chr(34), "")}"' for token in tokens)


def learning_filters(where: list[str], args: list[Any], point_id: int | None = None, tag_id: int | None = None, annotation_status: str | None = None, review_status: str | None = None, classification_status: str | None = None) -> None:
    """Append knowledge-point, tag, annotation, review and classification conditions shared by list and search endpoints."""
    if point_id is not None:
        where.append("EXISTS (SELECT 1 FROM point_conversation_evidence cp WHERE cp.conversation_id=c.conversation_id AND cp.point_id=?)"); args.append(point_id)
    if tag_id is not None:
        where.append("EXISTS (SELECT 1 FROM conversation_tag ct WHERE ct.conversation_id=c.conversation_id AND ct.tag_id=?)"); args.append(tag_id)
    if annotation_status:
        where.append("EXISTS (SELECT 1 FROM annotation a JOIN message am ON am.message_id=a.message_id WHERE am.conversation_id=c.conversation_id AND a.author_id=c.owner_id AND a.is_resolved=?)"); args.append(0 if annotation_status == "open" else 1)
    if review_status == "due":
        where.append("EXISTS (SELECT 1 FROM review_card r JOIN message rm ON rm.message_id=r.message_id WHERE rm.conversation_id=c.conversation_id AND r.owner_id=? AND r.status='ACTIVE' AND r.due_at<=CURRENT_TIMESTAMP)"); args.append(DEMO_USER_ID)
    elif review_status == "active":
        where.append("EXISTS (SELECT 1 FROM review_card r JOIN message rm ON rm.message_id=r.message_id WHERE rm.conversation_id=c.conversation_id AND r.owner_id=? AND r.status='ACTIVE')"); args.append(DEMO_USER_ID)
    elif review_status == "none":
        where.append("NOT EXISTS (SELECT 1 FROM review_card r JOIN message rm ON rm.message_id=r.message_id WHERE rm.conversation_id=c.conversation_id AND r.owner_id=?)"); args.append(DEMO_USER_ID)
    if classification_status:
        where.append("EXISTS (SELECT 1 FROM conversation_point cp WHERE cp.conversation_id=c.conversation_id AND cp.status=?)"); args.append(classification_status.upper())


@app.get("/api/search")
def search(
    q: str = "", course_id: int | None = None, point_id: int | None = None,
    tag_id: int | None = None, source_id: int | None = None,
    annotation_status: str | None = Query(None, pattern="^(open|resolved)$"),
    review_status: str | None = Query(None, pattern="^(due|active|none)$"),
    classification_status: str | None = Query(None, pattern="^(proposed|confirmed|rejected)$"),
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    where = ["c.owner_id=?", "c.conversation_id NOT IN (SELECT conversation_id FROM archived_conversation)"]
    args: list[Any] = [DEMO_USER_ID]
    if course_id is not None:
        where.append("c.course_id=?"); args.append(course_id)
    if source_id is not None:
        where.append("c.source_id=?"); args.append(source_id)
    learning_filters(where, args, point_id, tag_id, annotation_status, review_status, classification_status)
    match = fts_match(q) if q else ""
    if match:
        where.append("(c.title LIKE ? OR EXISTS (SELECT 1 FROM message sm WHERE sm.conversation_id=c.conversation_id AND sm.content LIKE ?) OR EXISTS (SELECT 1 FROM message_fts WHERE message_fts.conversation_id=c.conversation_id AND message_fts MATCH ?))")
        args.extend([f"%{q}%", f"%{q}%", match])
    condition = " AND ".join(where)
    with connect() as db:
        rows = [dict(row) for row in db.execute(f"""
            SELECT c.conversation_id,c.title,c.updated_at,c.started_at,s.platform_name,co.course_name,
                   COUNT(DISTINCT m.message_id) message_count,
                   (SELECT COUNT(*) FROM annotation a JOIN message am ON am.message_id=a.message_id WHERE am.conversation_id=c.conversation_id AND a.author_id=c.owner_id AND a.is_resolved=0) unresolved_count,
                   (SELECT COUNT(*) FROM review_card r JOIN message rm ON rm.message_id=r.message_id WHERE rm.conversation_id=c.conversation_id AND r.owner_id=? AND r.status='ACTIVE' AND r.due_at<=CURRENT_TIMESTAMP) due_review_count
            FROM conversation c JOIN conversation_source s ON s.source_id=c.source_id JOIN course co ON co.course_id=c.course_id
            LEFT JOIN message m ON m.conversation_id=c.conversation_id
            WHERE {condition} GROUP BY c.conversation_id ORDER BY c.updated_at DESC LIMIT ? OFFSET ?
        """, [DEMO_USER_ID, *args, limit, offset])]
        for row in rows:
            matched = []
            if q:
                matched.append("消息内容或标题")
            if point_id:
                matched.append("知识点")
            if tag_id:
                matched.append("标签")
            if annotation_status:
                matched.append("批注状态")
            if review_status:
                matched.append("复习状态")
            if classification_status:
                matched.append("分类确认状态")
            row["matched_by"] = matched
        total = db.execute(f"SELECT COUNT(*) FROM conversation c WHERE {condition}", args).fetchone()[0]
        return {"items": rows, "total": total, "limit": limit, "offset": offset}


@app.get("/api/conversations")
def conversations(
    q: str = "", course_id: int | None = None, source_id: int | None = None,
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0), favorites_only: bool = False,
    point_id: int | None = None, tag_id: int | None = None,
    annotation_status: str | None = Query(None, pattern="^(open|resolved)$"),
    review_status: str | None = Query(None, pattern="^(due|active|none)$"),
) -> dict[str, Any]:
    args: list[Any] = [DEMO_USER_ID]
    where = ["c.owner_id=?", "c.conversation_id NOT IN (SELECT conversation_id FROM archived_conversation)"]
    if favorites_only:
        where.append("EXISTS (SELECT 1 FROM conversation_state cs WHERE cs.conversation_id=c.conversation_id AND cs.owner_id=c.owner_id AND cs.is_favorite=1)")
    if q:
        pattern = '%' + q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        where.append("(c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM message sm WHERE sm.conversation_id=c.conversation_id AND sm.content LIKE ? ESCAPE '\\'))")
        args.extend([pattern, pattern])
    if course_id:
        where.append("c.course_id=?"); args.append(course_id)
    if source_id:
        where.append("c.source_id=?"); args.append(source_id)
    learning_filters(where, args, point_id, tag_id, annotation_status, review_status)
    condition = " AND ".join(where)
    with connect() as db:
        rows = [dict(row) for row in db.execute(f"SELECT c.conversation_id,c.title,substr(c.summary,1,260) preview_summary,c.updated_at,c.started_at,s.platform_name,co.course_name,COUNT(m.message_id) message_count,(SELECT COUNT(*) FROM annotation a JOIN message am ON am.message_id=a.message_id WHERE am.conversation_id=c.conversation_id AND a.author_id=c.owner_id AND a.is_resolved=0) unresolved_count,COALESCE(cs.is_favorite,0) is_favorite,cs.last_opened_at,(SELECT seq_no FROM message WHERE message_id=cs.last_message_id) last_read_seq FROM conversation c JOIN conversation_source s ON s.source_id=c.source_id JOIN course co ON co.course_id=c.course_id LEFT JOIN message m ON m.conversation_id=c.conversation_id LEFT JOIN conversation_state cs ON cs.conversation_id=c.conversation_id AND cs.owner_id=c.owner_id WHERE {condition} GROUP BY c.conversation_id ORDER BY c.updated_at DESC,c.conversation_id DESC LIMIT ? OFFSET ?", (*args, limit, offset))]
        total = db.execute(f"SELECT COUNT(*) FROM conversation c WHERE {condition}", args).fetchone()[0]
        for row in rows:
            row.update(matched_message_id=None, match_seq_no=None, match_snippet=None)
            if q:
                match = db.execute("SELECT message_id,seq_no,content FROM message WHERE conversation_id=? AND content LIKE ? ESCAPE '\\' ORDER BY seq_no LIMIT 1", (row["conversation_id"], pattern)).fetchone()
                if match:
                    text = match["content"]
                    position = max(0, text.lower().find(q.lower()))
                    start, end = max(0, position - 65), min(len(text), position + min(len(q), 200) + 120)
                    row.update(matched_message_id=match["message_id"], match_seq_no=match["seq_no"], match_snippet=('…' if start else '') + text[start:end] + ('…' if end < len(text) else ''))
        return {"items": rows, "total": total, "limit": limit, "offset": offset}


@app.get("/api/conversations/{conversation_id}")
def conversation_detail(conversation_id: int, focus_message_id: int | None = None,
                        window_size: Annotated[int | None, Query(ge=1, le=100)] = None,
                        path_message_id: int | None = None, resume: bool = False,
                        window_start: Annotated[int | None, Query(ge=0)] = None) -> dict[str, Any]:
    with connect() as db:
        conversation = db.execute("SELECT c.*,s.platform_name,co.course_name FROM conversation c JOIN conversation_source s ON s.source_id=c.source_id JOIN course co ON co.course_id=c.course_id WHERE c.conversation_id=? AND c.owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not conversation:
            raise HTTPException(404, "会话不存在")
        reading = db.execute("SELECT is_favorite,last_message_id,last_opened_at FROM conversation_state WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if resume and not focus_message_id and window_start is None and reading:
            focus_message_id = reading["last_message_id"]
        window = None
        scope, scope_ids = "m.conversation_id=?", (conversation_id,)
        if window_size is None:
            path = import_history.reading_path(db, conversation_id, focus_message_id)
        else:
            path, window = import_history.reading_window(db, conversation_id, focus_message_id, window_size,
                                                       path_message_id, start=window_start)
            path = list(path)
            scope_ids = tuple(row["message_id"] for row in path)
            scope = "m.message_id IN (" + (",".join("?" for _ in scope_ids) or "NULL") + ")"
        annotation_points: dict[int, list[dict[str, Any]]] = {}
        for row in db.execute(
                "SELECT ap.annotation_id,kp.point_id,kp.point_name FROM annotation_point ap "
                "JOIN annotation a ON a.annotation_id=ap.annotation_id "
                "JOIN message m ON m.message_id=a.message_id "
                "JOIN knowledge_point kp ON kp.point_id=ap.point_id "
                f"WHERE {scope} AND a.author_id=? ORDER BY kp.point_name", (*scope_ids, DEMO_USER_ID)):
            annotation_points.setdefault(int(row["annotation_id"]), []).append(
                {"point_id": int(row["point_id"]), "point_name": row["point_name"]})
        annotations_by_message = {}
        for note_row in db.execute(f"""
                SELECT a.message_id,a.annotation_id,a.annotation_type,a.content,a.is_resolved,a.created_at
                FROM message m JOIN annotation a USING(message_id)
                WHERE {scope} AND a.author_id=? ORDER BY a.created_at,a.annotation_id""", (*scope_ids, DEMO_USER_ID)):
            note = dict(note_row)
            note["points"] = annotation_points.get(note["annotation_id"], [])
            annotations_by_message.setdefault(note.pop("message_id"), []).append(note)
        cards_by_message = {}
        for card_row in db.execute(f"""
                SELECT r.message_id,r.review_card_id,r.question,r.answer,r.due_at,r.interval_days,r.review_count,r.status
                FROM message m JOIN review_card r USING(message_id)
                WHERE {scope} AND r.owner_id=?""", (*scope_ids, DEMO_USER_ID)):
            card = dict(card_row)
            cards_by_message[card.pop("message_id")] = card
        messages = [{**row, "annotations": annotations_by_message.get(row["message_id"], []),
                     "review_card": cards_by_message.get(row["message_id"])}
                    for row in path]
        points = [dict(p) for p in db.execute("SELECT kp.point_id,kp.point_name,cp.status,cp.source,cp.evidence,cp.confirmed_at FROM knowledge_point kp JOIN conversation_point cp ON cp.point_id=kp.point_id WHERE cp.conversation_id=?", (conversation_id,))]
        tag_items = [dict(r) for r in db.execute("SELECT t.tag_id,t.tag_name FROM tag t JOIN conversation_tag ct ON ct.tag_id=t.tag_id WHERE ct.conversation_id=? ORDER BY t.tag_name", (conversation_id,))]
        review = db.execute("SELECT summary_manual,intent,topics_json,key_points_json,unresolved_questions_json,action_items_json,quality,confidence FROM conversation_annotation WHERE conversation_id=?", (conversation_id,)).fetchone()
        curation = latest_curation(db, conversation_id)
        return {"conversation": dict(conversation), "messages": messages, "window": window, "points": points,
                "tags": [row["tag_name"] for row in tag_items], "tag_items": tag_items,
                "manual_annotation": dict(review) if review else None, "reading_state": dict(reading) if reading else None,
                "curation": {"created_at": curation["created_at"], "actor_name": curation["actor_name"], "fields": json.loads(curation["after_data"])["curated_fields"]} if curation else None}


@app.patch("/api/conversations/{conversation_id}")
def curate_conversation(conversation_id: int, payload: CurationInput) -> dict[str, Any]:
    fields = {name for name in ("course_id", "title", "summary", "tags") if getattr(payload, name) is not None}
    if not fields:
        raise HTTPException(400, "没有要保存的修改")
    if payload.title is not None and not payload.title.strip():
        raise HTTPException(400, "标题不能为空")
    if payload.summary is not None and not payload.summary.strip():
        raise HTTPException(400, "摘要不能为空")
    tags = list(dict.fromkeys(name.strip() for name in (payload.tags or [])))
    if payload.tags is not None and any(not name for name in tags):
        raise HTTPException(400, "标签名称不能为空")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT * FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not current:
            raise HTTPException(404, "会话不存在")
        if payload.course_id is not None and not db.execute("SELECT 1 FROM course WHERE course_id=?", (payload.course_id,)).fetchone():
            raise HTTPException(400, "课程不存在")
        before = {"course_id": current["course_id"], "title": current["title"], "summary": current["summary"], "tags": [r[0] for r in db.execute("SELECT t.tag_name FROM tag t JOIN conversation_tag ct USING(tag_id) WHERE ct.conversation_id=? ORDER BY t.tag_name", (conversation_id,))]}
        old_curation = latest_curation(db, conversation_id)
        curated_fields = fields | (set(json.loads(old_curation["after_data"])["curated_fields"]) if old_curation else set())
        course_id = payload.course_id if payload.course_id is not None else current["course_id"]
        title = payload.title.strip() if payload.title is not None else current["title"]
        summary_text = payload.summary.strip() if payload.summary is not None else current["summary"]
        if course_id != current["course_id"]:
            points = db.execute("SELECT kp.point_name,cp.confidence,cp.status,cp.evidence,cp.confirmed_by,cp.confirmed_at FROM conversation_point cp JOIN knowledge_point kp USING(point_id) WHERE cp.conversation_id=?", (conversation_id,)).fetchall()
            db.execute("DELETE FROM conversation_point WHERE conversation_id=?", (conversation_id,))
            for point in points:
                point_id = ensure_point(db, course_id, point["point_name"])
                db.execute("INSERT INTO conversation_point(conversation_id,point_id,confidence,source,status,evidence,confirmed_by,confirmed_at) VALUES(?,?,?,?,?,?,?,?)", (conversation_id, point_id, point["confidence"], "manual", point["status"], point["evidence"], point["confirmed_by"], point["confirmed_at"]))
            annotation_links = db.execute(
                "SELECT ap.annotation_id,kp.point_name,ap.created_at FROM annotation_point ap "
                "JOIN annotation a ON a.annotation_id=ap.annotation_id "
                "JOIN message m ON m.message_id=a.message_id "
                "JOIN knowledge_point kp ON kp.point_id=ap.point_id "
                "WHERE m.conversation_id=? AND a.author_id=?", (conversation_id, DEMO_USER_ID)).fetchall()
            if annotation_links:
                db.execute(
                    "DELETE FROM annotation_point WHERE annotation_id IN "
                    "(SELECT annotation_id FROM annotation a JOIN message m ON m.message_id=a.message_id WHERE m.conversation_id=? AND a.author_id=?)",
                    (conversation_id, DEMO_USER_ID))
                for link in annotation_links:
                    point_id = ensure_point(db, course_id, link["point_name"])
                    db.execute("INSERT OR IGNORE INTO annotation_point(annotation_id,point_id,created_at) VALUES(?,?,?)",
                               (link["annotation_id"], point_id, link["created_at"]))
        resolved_tags: list[tuple[int, str]] = []
        if payload.tags is not None:
            for name in tags:
                try:
                    created = create_or_get_tag(db, DEMO_USER_ID, name, payload.tags_allow_similar)
                except ValueError as exc:
                    raise HTTPException(400, f"标签「{name}」无效：{exc}") from exc
                resolved_tags.append((int(created["tag_id"]), created["tag_name"]))
            resolved_tags = list(dict.fromkeys(resolved_tags))
            db.execute("DELETE FROM conversation_tag WHERE conversation_id=?", (conversation_id,))
            for tag_id, _ in resolved_tags:
                db.execute("INSERT INTO conversation_tag(conversation_id,tag_id) VALUES(?,?)", (conversation_id, tag_id))
        db.execute("UPDATE conversation SET course_id=?,title=?,summary=?,updated_at=? WHERE conversation_id=?", (course_id, title, summary_text, now(), conversation_id))
        after = {"course_id": course_id, "title": title, "summary": summary_text,
                 "tags": [name for _, name in resolved_tags] if payload.tags is not None else before["tags"],
                 "tags_allow_similar": payload.tags_allow_similar if payload.tags is not None else None,
                 "curated_fields": sorted(curated_fields)}
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,before_data,after_data) VALUES(?,?,?,?,?,?)", (DEMO_USER_ID, "CURATE", "conversation", conversation_id, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False)))
        return {"conversation_id": conversation_id, **after}


def annotation_point_rows(db: sqlite3.Connection, annotation_id: int) -> list[dict[str, Any]]:
    return [dict(row) for row in db.execute(
        "SELECT kp.point_id,kp.point_name FROM annotation_point ap "
        "JOIN knowledge_point kp ON kp.point_id=ap.point_id "
        "WHERE ap.annotation_id=? ORDER BY kp.point_name", (annotation_id,))]


def validate_annotation_points(db: sqlite3.Connection, course_id: int, point_ids: list[int] | None) -> list[int]:
    """Deduplicate and require every linked point to belong to the conversation course."""
    if not point_ids:
        return []
    unique = list(dict.fromkeys(int(point_id) for point_id in point_ids))
    placeholders = ",".join("?" for _ in unique)
    rows = db.execute(
        f"SELECT point_id FROM knowledge_point WHERE course_id=? AND point_id IN ({placeholders})",
        (course_id, *unique)).fetchall()
    found = {int(row["point_id"]) for row in rows}
    if len(found) != len(unique):
        raise HTTPException(400, "知识点不属于这门课程")
    return unique


def replace_annotation_points(db: sqlite3.Connection, annotation_id: int, point_ids: list[int]) -> None:
    db.execute("DELETE FROM annotation_point WHERE annotation_id=?", (annotation_id,))
    for point_id in point_ids:
        db.execute("INSERT OR IGNORE INTO annotation_point(annotation_id,point_id) VALUES(?,?)", (annotation_id, point_id))


@app.post("/api/annotations")
def create_annotation(payload: AnnotationInput) -> dict[str, Any]:
    if payload.annotation_type not in {"NOTE", "QUESTION", "CORRECTION", "IMPORTANT"} or not payload.content.strip():
        raise HTTPException(400, "批注类型或内容无效")
    with connect() as db:
        allowed = db.execute("SELECT c.course_id FROM message m JOIN conversation c ON c.conversation_id=m.conversation_id WHERE m.message_id=? AND c.owner_id=?", (payload.message_id, DEMO_USER_ID)).fetchone()
        if not allowed:
            raise HTTPException(403, "不能批注这条消息")
        point_ids = validate_annotation_points(db, int(allowed["course_id"]), payload.point_ids)
        row = db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,?,?,?) RETURNING annotation_id,annotation_type,content,is_resolved,created_at", (payload.message_id, DEMO_USER_ID, payload.annotation_type, payload.content.strip())).fetchone()
        replace_annotation_points(db, int(row["annotation_id"]), point_ids)
        data = dict(row)
        data["points"] = annotation_point_rows(db, int(row["annotation_id"]))
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,after_data) VALUES(?,?,?,?,?)", (DEMO_USER_ID, "CREATE", "annotation", row[0], json.dumps({**payload.model_dump(), "point_ids": point_ids}, ensure_ascii=False)))
        return data


@app.get("/api/annotations")
def list_annotations(is_resolved: bool | None = None, message_id: int | None = None) -> list[dict[str, Any]]:
    where = ["c.owner_id=?", "a.author_id=c.owner_id"]
    args: list[Any] = [DEMO_USER_ID]
    if is_resolved is not None:
        where.append("a.is_resolved=?"); args.append(int(is_resolved))
    if message_id is not None:
        where.append("a.message_id=?"); args.append(message_id)
    with connect() as db:
        rows = [dict(row) for row in db.execute(f"SELECT a.*,m.conversation_id,c.title FROM annotation a JOIN message m ON m.message_id=a.message_id JOIN conversation c ON c.conversation_id=m.conversation_id WHERE {' AND '.join(where)} ORDER BY a.updated_at DESC", args)]
        for row in rows:
            row["points"] = annotation_point_rows(db, int(row["annotation_id"]))
        return rows


@app.patch("/api/annotations/{annotation_id}")
def update_annotation(annotation_id: int, payload: AnnotationUpdate) -> dict[str, Any]:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT a.*,c.course_id FROM annotation a JOIN message m ON m.message_id=a.message_id JOIN conversation c ON c.conversation_id=m.conversation_id WHERE a.annotation_id=? AND c.owner_id=? AND a.author_id=c.owner_id", (annotation_id, DEMO_USER_ID)).fetchone()
        if not row:
            raise HTTPException(404, "批注不存在")
        if payload.is_resolved is not None and row["annotation_type"] not in TODO_TYPES:
            raise HTTPException(404, "批注不存在")
        content = payload.content.strip() if payload.content is not None else row["content"]
        if not content:
            raise HTTPException(400, "批注内容不能为空")
        old_points = annotation_point_rows(db, annotation_id)
        point_ids = None
        if payload.point_ids is not None:
            point_ids = validate_annotation_points(db, int(row["course_id"]), payload.point_ids)
        resolved = int(payload.is_resolved) if payload.is_resolved is not None else row["is_resolved"]
        updated = db.execute("UPDATE annotation SET content=?,is_resolved=?,updated_at=? WHERE annotation_id=? RETURNING *", (content, resolved, sql_time(datetime.now(timezone.utc)), annotation_id)).fetchone()
        if point_ids is not None:
            replace_annotation_points(db, annotation_id, point_ids)
        data = dict(updated)
        data["points"] = annotation_point_rows(db, annotation_id)
        before = dict(row)
        before["points"] = old_points
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,before_data,after_data) VALUES(?,?,?,?,?,?)", (DEMO_USER_ID, "UPDATE", "annotation", annotation_id, json.dumps(before, ensure_ascii=False), json.dumps(data, ensure_ascii=False)))
        return data


@app.post("/api/annotations/{annotation_id}/resolve")
def resolve_annotation(annotation_id: int) -> dict[str, Any]:
    return update_annotation(annotation_id, AnnotationUpdate(is_resolved=True))


@app.delete("/api/annotations/{annotation_id}")
def delete_annotation(annotation_id: int) -> dict[str, Any]:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT a.* FROM annotation a JOIN message m ON m.message_id=a.message_id JOIN conversation c ON c.conversation_id=m.conversation_id WHERE a.annotation_id=? AND c.owner_id=? AND a.author_id=c.owner_id", (annotation_id, DEMO_USER_ID)).fetchone()
        if not row:
            raise HTTPException(404, "批注不存在")
        db.execute("DELETE FROM annotation WHERE annotation_id=?", (annotation_id,))
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,before_data) VALUES(?,?,?,?,?)", (DEMO_USER_ID, "DELETE", "annotation", annotation_id, json.dumps(dict(row), ensure_ascii=False)))
        return {"deleted": True, "annotation_id": annotation_id}


@app.get("/api/knowledge-points/{point_id}/notes")
def knowledge_point_notes(point_id: int, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    """Message notes linked through annotation_point plus independent point_note rows."""
    message_sql = """
        SELECT 'message' AS source,a.annotation_id AS id,a.content,a.created_at,a.updated_at,
               a.is_resolved,a.annotation_type,m.message_id,m.seq_no,m.content AS message_content,
               c.conversation_id,c.title
        FROM effective_annotation_point ap
        JOIN annotation a ON a.annotation_id=ap.annotation_id
        JOIN message m ON m.message_id=a.message_id
        JOIN conversation c ON c.conversation_id=m.conversation_id
        WHERE ap.point_id=? AND c.owner_id=? AND a.author_id=c.owner_id"""
    point_sql = """
        SELECT 'point' AS source,pn.point_note_id AS id,pn.content,pn.created_at,pn.updated_at,
               NULL AS is_resolved,NULL AS annotation_type,NULL AS message_id,NULL AS seq_no,
               NULL AS message_content,NULL AS conversation_id,NULL AS title
        FROM point_note pn WHERE pn.point_id=? AND pn.author_id=?"""
    combined = f"{message_sql} UNION ALL {point_sql}"
    with connect() as db:
        point = db.execute(
            "SELECT kp.point_id,kp.point_name,kp.course_id,co.course_name FROM knowledge_point kp "
            "JOIN course co ON co.course_id=kp.course_id WHERE kp.point_id=?", (point_id,)).fetchone()
        if not point:
            raise HTTPException(404, "知识点不存在")
        params = (point_id, DEMO_USER_ID, point_id, DEMO_USER_ID)
        total = db.execute(f"SELECT COUNT(*) FROM ({combined})", params).fetchone()[0]
        rows = [dict(row) for row in db.execute(
            f"SELECT * FROM ({combined}) ORDER BY datetime(created_at) DESC,source DESC,id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset))]
        for item in rows:
            message_content = item.pop("message_content", None)
            if message_content:
                item["message_excerpt"] = message_content[:160] + ("…" if len(message_content) > 160 else "")
        return {"point": dict(point), "items": rows, "total": total, "limit": limit, "offset": offset}


@app.post("/api/knowledge-points/{point_id}/notes")
def create_point_note(point_id: int, payload: PointNoteInput) -> dict[str, Any]:
    content = payload.content.strip()
    if not content:
        raise HTTPException(400, "笔记内容不能为空")
    if len(content) > 4000:
        raise HTTPException(400, "笔记最多 4000 字")
    with connect() as db:
        if not db.execute("SELECT 1 FROM knowledge_point WHERE point_id=?", (point_id,)).fetchone():
            raise HTTPException(404, "知识点不存在")
        timestamp = now()
        row = db.execute(
            "INSERT INTO point_note(point_id,author_id,content,created_at,updated_at) VALUES(?,?,?,?,?) "
            "RETURNING point_note_id,point_id,content,created_at,updated_at",
            (point_id, DEMO_USER_ID, content, timestamp, timestamp)).fetchone()
        data = dict(row)
        data["source"] = "point"
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,after_data) VALUES(?,?,?,?,?)",
                   (DEMO_USER_ID, "CREATE", "point_note", row["point_note_id"], json.dumps(data, ensure_ascii=False)))
        return data


@app.patch("/api/point-notes/{note_id}")
def update_point_note(note_id: int, payload: PointNoteInput) -> dict[str, Any]:
    content = payload.content.strip()
    if not content:
        raise HTTPException(400, "笔记内容不能为空")
    if len(content) > 4000:
        raise HTTPException(400, "笔记最多 4000 字")
    with connect() as db:
        old = db.execute("SELECT * FROM point_note WHERE point_note_id=? AND author_id=?", (note_id, DEMO_USER_ID)).fetchone()
        if not old:
            raise HTTPException(404, "笔记不存在")
        row = db.execute(
            "UPDATE point_note SET content=?,updated_at=? WHERE point_note_id=? "
            "RETURNING point_note_id,point_id,content,created_at,updated_at", (content, now(), note_id)).fetchone()
        data = dict(row)
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,before_data,after_data) VALUES(?,?,?,?,?,?)",
                   (DEMO_USER_ID, "UPDATE", "point_note", note_id, json.dumps(dict(old), ensure_ascii=False), json.dumps(data, ensure_ascii=False)))
        return data


@app.delete("/api/point-notes/{note_id}")
def delete_point_note(note_id: int) -> dict[str, Any]:
    with connect() as db:
        old = db.execute("SELECT * FROM point_note WHERE point_note_id=? AND author_id=?", (note_id, DEMO_USER_ID)).fetchone()
        if not old:
            raise HTTPException(404, "笔记不存在")
        db.execute("DELETE FROM point_note WHERE point_note_id=?", (note_id,))
        db.execute("INSERT INTO audit_log(actor_id,operation,table_name,record_id,before_data) VALUES(?,?,?,?,?)",
                   (DEMO_USER_ID, "DELETE", "point_note", note_id, json.dumps(dict(old), ensure_ascii=False)))
        return {"deleted": True, "point_note_id": note_id}


@app.post("/api/conversations/{conversation_id}/points/{point_id}")
def decide_point(conversation_id: int, point_id: int, payload: PointDecision) -> dict[str, Any]:
    if payload.status not in {"CONFIRMED", "REJECTED"}:
        raise HTTPException(400, "状态无效")
    with connect() as db:
        allowed = db.execute("SELECT 1 FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not allowed:
            raise HTTPException(404, "会话不存在")
        point = db.execute("SELECT 1 FROM conversation_point WHERE conversation_id=? AND point_id=?", (conversation_id, point_id)).fetchone()
        if not point:
            raise HTTPException(404, "会话没有关联这个知识点")
        row = db.execute("UPDATE conversation_point SET status=?,confirmed_by=?,confirmed_at=? WHERE conversation_id=? AND point_id=? RETURNING conversation_id,point_id,status,confirmed_by,confirmed_at", (payload.status, DEMO_USER_ID, now(), conversation_id, point_id)).fetchone()
        return dict(row)


@app.delete("/api/conversations/{conversation_id}/points/{point_id}")
def remove_point(conversation_id: int, point_id: int) -> dict[str, Any]:
    with connect() as db:
        allowed = db.execute("SELECT 1 FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not allowed:
            raise HTTPException(404, "会话不存在")
        deleted = db.execute("DELETE FROM conversation_point WHERE conversation_id=? AND point_id=?", (conversation_id, point_id)).rowcount
        return {"deleted": bool(deleted), "conversation_id": conversation_id, "point_id": point_id}


@app.post("/api/conversations/{conversation_id}/points")
def add_point(conversation_id: int, payload: PointAssignment) -> dict[str, Any]:
    if (payload.point_id is None) == (payload.point_name is None):
        raise HTTPException(400, "请选择知识点或输入新名称")
    with connect() as db:
        conversation = db.execute("SELECT course_id FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not conversation:
            raise HTTPException(404, "会话不存在")
        if payload.point_id is not None:
            point = db.execute("SELECT point_id,point_name FROM knowledge_point WHERE point_id=? AND course_id=?", (payload.point_id, conversation["course_id"])).fetchone()
            if not point:
                raise HTTPException(404, "知识点不存在")
            point_id, point_name = int(point["point_id"]), point["point_name"]
            created = False
        else:
            try:
                result = create_or_get_point(db, DEMO_USER_ID, conversation["course_id"], payload.point_name, payload.allow_similar)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            point_id, point_name = int(result["point_id"]), result["point_name"]
            created = bool(result["created"])
        db.execute(
            "INSERT INTO conversation_point(conversation_id,point_id,source,evidence,status,confirmed_by,confirmed_at) "
            "VALUES(?,?, 'manual', ?, 'CONFIRMED', ?, ?) "
            "ON CONFLICT(conversation_id,point_id) DO UPDATE SET status='CONFIRMED',source='manual',"
            "confirmed_by=excluded.confirmed_by,confirmed_at=excluded.confirmed_at",
            (conversation_id, point_id, payload.evidence.strip() or None, DEMO_USER_ID, now()))
        row = dict(db.execute("SELECT conversation_id,point_id,status,source,evidence,confirmed_by,confirmed_at FROM conversation_point WHERE conversation_id=? AND point_id=?", (conversation_id, point_id)).fetchone())
        row.update(point_name=point_name, created=created, created_point=created)
        return row


@app.post("/api/conversations/{conversation_id}/tags")
def add_tag(conversation_id: int, payload: TagInput) -> dict[str, Any]:
    if (payload.tag_id is None) == (payload.tag_name is None):
        raise HTTPException(400, "请选择标签或输入新名称")
    with connect() as db:
        allowed = db.execute("SELECT 1 FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not allowed:
            raise HTTPException(404, "会话不存在")
        created = False
        if payload.tag_id is not None:
            tag = db.execute("SELECT tag_id,tag_name FROM tag WHERE tag_id=? AND owner_id=?", (payload.tag_id, DEMO_USER_ID)).fetchone()
            if not tag:
                raise HTTPException(404, "标签不存在")
            tag_id, tag_name = int(tag["tag_id"]), tag["tag_name"]
        else:
            try:
                result = create_or_get_tag(db, DEMO_USER_ID, payload.tag_name, payload.allow_similar)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            tag_id, tag_name = int(result["tag_id"]), result["tag_name"]
            created = bool(result["created"])
        db.execute("INSERT OR IGNORE INTO conversation_tag(conversation_id,tag_id) VALUES(?,?)", (conversation_id, tag_id))
        return {"conversation_id": conversation_id, "tag_id": tag_id, "tag_name": tag_name, "created": created}


@app.delete("/api/conversations/{conversation_id}/tags/{tag_id}")
def remove_tag(conversation_id: int, tag_id: int) -> dict[str, Any]:
    with connect() as db:
        allowed = db.execute("SELECT 1 FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not allowed:
            raise HTTPException(404, "会话不存在")
        db.execute("DELETE FROM conversation_tag WHERE conversation_id=? AND tag_id=?", (conversation_id, tag_id))
        return {"deleted": True, "conversation_id": conversation_id, "tag_id": tag_id}


@app.patch("/api/conversations/{conversation_id}/classification")
def review_classification(conversation_id: int, payload: ClassificationReview) -> dict[str, Any]:
    if payload.review_status not in {"PENDING", "CONFIRMED", "REVISED"}:
        raise HTTPException(400, "审核状态无效")
    with connect() as db:
        allowed = db.execute("SELECT 1 FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, DEMO_USER_ID)).fetchone()
        if not allowed:
            raise HTTPException(404, "会话不存在")
        row = db.execute("UPDATE conversation_annotation SET review_status=?,source=?,updated_at=? WHERE conversation_id=? RETURNING conversation_id,source,review_status,updated_at", (payload.review_status, "MANUAL" if payload.review_status != "PENDING" else "AUTO", now(), conversation_id)).fetchone()
        if not row:
            raise HTTPException(404, "整理记录不存在")
        return dict(row)


@app.post("/api/reviews")
def create_review(payload: ReviewInput) -> dict[str, Any]:
    if not payload.question.strip() or not payload.answer.strip():
        raise HTTPException(400, "问题和答案不能为空")
    with connect() as db:
        message = db.execute("SELECT m.content FROM message m JOIN conversation c ON c.conversation_id=m.conversation_id WHERE m.message_id=? AND c.owner_id=?", (payload.message_id, DEMO_USER_ID)).fetchone()
        if not message:
            raise HTTPException(403, "不能用这条消息生成复习卡")
        if payload.source_annotation_id is not None and not db.execute("SELECT 1 FROM annotation WHERE annotation_id=? AND message_id=? AND author_id=?", (payload.source_annotation_id, payload.message_id, DEMO_USER_ID)).fetchone():
            raise HTTPException(400, "批注不属于这条消息")
        inserted = db.execute("INSERT INTO review_card(message_id,owner_id,question,answer,due_at) VALUES(?,?,?,?,datetime('now')) ON CONFLICT(owner_id,message_id) DO NOTHING RETURNING review_card_id", (payload.message_id, DEMO_USER_ID, payload.question.strip(), payload.answer.strip())).fetchone()
        if inserted and payload.source_annotation_id is not None:
            db.execute("INSERT INTO review_origin(review_card_id,annotation_id) VALUES(?,?)", (inserted[0], payload.source_annotation_id))
        row = db.execute("SELECT * FROM review_card WHERE owner_id=? AND message_id=?", (DEMO_USER_ID, payload.message_id)).fetchone()
        return dict(row)


MIN_EASE = 1.3
MAX_INTERVAL = 365


def schedule_next(interval_days: int, streak: int, ease: float, grade: str) -> tuple[int, int, float]:
    """SM-2 with a binary grade. Returns (next interval in days, consecutive-correct streak, ease factor).

    A wrong answer brings the card back tomorrow and lowers its ease by 0.2 (floor 1.3), so a
    card you keep missing grows its intervals more slowly for the rest of its life. The first
    correct answer after a reset waits 3 days; later ones multiply the last interval by the ease.
    """
    if grade == "wrong":
        return 1, 0, round(max(MIN_EASE, ease - 0.2), 2)
    streak += 1
    interval = 3 if streak == 1 else max(interval_days + 1, round(interval_days * ease))
    return min(interval, MAX_INTERVAL), streak, ease


def sql_time(moment: datetime) -> str:
    """The format SQLite's CURRENT_TIMESTAMP uses, so stored times compare correctly as text."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def apply_review(db: sqlite3.Connection, card: sqlite3.Row, grade: str, at: datetime) -> dict[str, Any]:
    """Grade one card at ``at``: update the card and append the matching review_log row."""
    interval, streak, ease = schedule_next(card["interval_days"], card["review_count"], card["ease_factor"], grade)
    due = sql_time(at + timedelta(days=interval))
    db.execute("UPDATE review_card SET review_count=?,interval_days=?,ease_factor=?,lapse_count=lapse_count+?,due_at=?,last_reviewed_at=?,status='ACTIVE' WHERE review_card_id=?", (streak, interval, ease, int(grade == "wrong"), due, sql_time(at), card["review_card_id"]))
    log = db.execute("INSERT INTO review_log(review_card_id,reviewed_at,grade,interval_before,interval_after,streak_before,streak_after,due_before,due_after,ease_before,ease_after) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (card["review_card_id"], sql_time(at), grade, card["interval_days"], interval, card["review_count"], streak, card["due_at"], due, card["ease_factor"], ease))
    db.execute("INSERT INTO review_grade_receipt(review_log_id,lapses_before) VALUES(?,?)",(log.lastrowid,card["lapse_count"]))
    return dict(db.execute("SELECT * FROM review_card WHERE review_card_id=?", (card["review_card_id"],)).fetchone())


def owned_card(db, card_id):
    return db.execute("""SELECT r.* FROM review_card r JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
                         WHERE r.review_card_id=? AND r.owner_id=c.owner_id AND c.owner_id=?""", (card_id, DEMO_USER_ID)).fetchone()


@app.post("/api/reviews/{review_id}/complete")
def complete_review(review_id: int, grade: str = Query(..., pattern="^(correct|wrong)$"),
                    expected_log_id: Annotated[int | None, Query(ge=0)] = None,
                    expected_due: Annotated[str | None, Query(max_length=64)] = None) -> dict[str, Any]:
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        card = owned_card(db, review_id)
        if not card:
            raise HTTPException(404, "复习卡不存在")
        if expected_log_id is not None:
            latest = db.execute("SELECT COALESCE(MAX(review_log_id),0) FROM review_log WHERE review_card_id=?", (review_id,)).fetchone()[0]
            if expected_log_id != latest or (expected_due is not None and expected_due != card["due_at"]) or card["status"] != "ACTIVE":
                raise HTTPException(409, "复习卡已在别处更新，已重新加载队列")
        if card["status"] != "ACTIVE":
            raise HTTPException(400, "复习卡已暂停或已完成，请先恢复")
        return apply_review(db, card, grade, datetime.now(timezone.utc))


@app.get("/api/reviews/history")
def review_history(review_card_id: int | None = None, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    with connect() as db:
        args: list[Any] = [DEMO_USER_ID]
        where = "r.owner_id=? AND c.owner_id=r.owner_id"
        if review_card_id is not None:
            if not owned_card(db, review_card_id):
                raise HTTPException(404, "复习卡不存在")
            where += " AND r.review_card_id=?"
            args.append(review_card_id)
        joins = "FROM review_log l JOIN review_card r ON r.review_card_id=l.review_card_id JOIN message m ON m.message_id=r.message_id JOIN conversation c ON c.conversation_id=m.conversation_id"
        total = db.execute(f"SELECT COUNT(*) {joins} WHERE {where}", args).fetchone()[0]
        items = [dict(row) for row in db.execute(f"""SELECT l.*,r.question,c.conversation_id,c.title,
            (SELECT ticket FROM review_grade_receipt p WHERE p.review_log_id=l.review_log_id) grade_ticket,
            NOT EXISTS(SELECT 1 FROM review_log n WHERE n.review_card_id=r.review_card_id AND n.review_log_id>l.review_log_id) latest,
            (SELECT count(*) FROM review_grade_change g WHERE g.review_log_id=l.review_log_id) corrections
            {joins} WHERE {where} ORDER BY l.reviewed_at DESC,l.review_log_id DESC LIMIT ? OFFSET ?""", (*args, limit, offset))]
        return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get("/api/reviews/due")
def due_reviews() -> list[dict[str, Any]]:
    with connect() as db:
        return [dict(row) for row in db.execute("SELECT r.*,c.title,co.course_name "+DUE_CARDS+" ORDER BY r.due_at,r.review_card_id", (DEMO_USER_ID,))]


DUE_CARDS = """ FROM review_card r JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
    JOIN course co USING(course_id) WHERE r.owner_id=? AND c.owner_id=r.owner_id AND r.status='ACTIVE' AND r.due_at<=CURRENT_TIMESTAMP """


@app.get("/api/reviews/queue")
def review_queue(course_id: int | None = None, offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=50)):
    scope, args = DUE_CARDS, [DEMO_USER_ID]
    if course_id is not None:
        scope += " AND c.course_id=?"; args.append(course_id)
    with connect() as db:
        total = db.execute("SELECT COUNT(*)"+scope,args).fetchone()[0]
        offset = min(offset, ((max(1,total)-1)//limit)*limit)
        rows = db.execute("""SELECT r.review_card_id,r.message_id,r.question,r.answer,r.due_at,r.review_count,
                c.conversation_id,c.title,co.course_name,COALESCE((SELECT MAX(l.review_log_id) FROM review_log l
                WHERE l.review_card_id=r.review_card_id),0) last_log_id"""+scope+
                " ORDER BY r.due_at,r.review_card_id LIMIT ? OFFSET ?",(*args,limit,offset))
        return {"items":[dict(row) for row in rows],"total":total,"offset":offset,"limit":limit}


@app.get("/api/stats")
def stats() -> dict[str, Any]:
    with connect() as db:
        course = [dict(row) for row in db.execute("SELECT co.course_name,COUNT(DISTINCT c.conversation_id) conversations,COUNT(m.message_id) messages FROM course co LEFT JOIN conversation c ON c.course_id=co.course_id AND c.owner_id=? LEFT JOIN message m ON m.conversation_id=c.conversation_id GROUP BY co.course_id ORDER BY conversations DESC", (DEMO_USER_ID,))]
        source = [dict(row) for row in db.execute("SELECT s.platform_name,COUNT(c.conversation_id) conversations FROM conversation_source s LEFT JOIN conversation c ON c.source_id=s.source_id AND c.owner_id=? GROUP BY s.source_id ORDER BY conversations DESC", (DEMO_USER_ID,))]
        points, gaps = knowledge.point_statistics(db, DEMO_USER_ID)
        reviews = dict(db.execute("SELECT COUNT(*) total,COALESCE(SUM(l.grade='correct'),0) correct,COALESCE(SUM(l.grade='wrong'),0) wrong FROM review_log l JOIN review_card r ON r.review_card_id=l.review_card_id JOIN message m USING(message_id) JOIN conversation c USING(conversation_id) WHERE r.owner_id=? AND c.owner_id=r.owner_id", (DEMO_USER_ID,)).fetchone())
        return {"course": course, "source": source, "points": points, "reviews": reviews, "gaps": gaps}


@app.post("/api/import/scan")
def import_scan() -> dict[str, Any]:
    results = scan_and_import()
    return {"scanned": len(results), "imported": sum(r["status"] == "SUCCESS" for r in results), "skipped": sum(r["status"] == "SKIPPED" for r in results), "failed": sum(r["status"] == "FAILED" for r in results), "results": results}


@app.get("/api/export/conversations.json")
def export_json() -> Response:
    with connect() as db:
        rows = []
        for conversation in db.execute("SELECT c.*,s.platform_name,co.course_name FROM conversation c JOIN conversation_source s ON s.source_id=c.source_id JOIN course co ON co.course_id=c.course_id WHERE c.owner_id=? ORDER BY c.updated_at DESC", (DEMO_USER_ID,)):
            item = dict(conversation)
            item["messages"] = [dict(m) for m in db.execute("SELECT seq_no,speaker,content,created_at FROM message WHERE conversation_id=? ORDER BY seq_no", (conversation["conversation_id"],))]
            rows.append(item)
    return Response(json.dumps(rows, ensure_ascii=False, indent=2), media_type="application/json", headers={"Content-Disposition": "attachment; filename=studyvault-export.json"})


@app.get("/api/export/structured.jsonl")
def export_structured() -> FileResponse:
    path = BASE_DIR / "staging" / "structured_manifest_final.jsonl"
    if not path.exists():
        raise HTTPException(404, "还没有结构化导出文件")
    return FileResponse(path, media_type="application/x-ndjson", filename="studyvault-structured.jsonl")


@app.get("/api/export/manual-annotations.jsonl")
def export_manual_annotations() -> FileResponse:
    path = BASE_DIR / "staging" / "manual_annotations_all.jsonl"
    if not path.exists():
        raise HTTPException(404, "还没有人工标注文件")
    return FileResponse(path, media_type="application/x-ndjson", filename="studyvault-manual-annotations.jsonl")


@app.get("/api/export/course/{course_id}.md")
def export_course(course_id: int) -> Response:
    with connect() as db:
        course = db.execute("SELECT course_name FROM course WHERE course_id=?", (course_id,)).fetchone()
        if not course:
            raise HTTPException(404, "课程不存在")
        lines = [f"# {course[0]}复习资料", ""]
        for c in db.execute("SELECT conversation_id,title,updated_at FROM conversation WHERE owner_id=? AND course_id=? ORDER BY updated_at DESC", (DEMO_USER_ID, course_id)):
            lines.append(f"## {c['title']}")
            for m in db.execute("SELECT speaker,content FROM message WHERE conversation_id=? ORDER BY seq_no", (c["conversation_id"],)):
                lines.extend([f"**{m['speaker']}**", m["content"], ""])
    return Response("\n".join(lines), media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f"attachment; filename=course-{course_id}.md"})


from usability import create_router
app.include_router(create_router(sys.modules[__name__]))

from vocabulary import create_router as create_vocabulary_router
app.include_router(create_vocabulary_router(sys.modules[__name__]))

import text2sql
app.include_router(text2sql.create_router(sys.modules[__name__]))

import errorbook
app.include_router(errorbook.create_router(sys.modules[__name__]))

import classify
app.include_router(classify.create_router(sys.modules[__name__]))

import mistake_detect
app.include_router(mistake_detect.create_router(sys.modules[__name__]))

import group_issues
app.include_router(group_issues.create_router(sys.modules[__name__]))

import errata
app.include_router(errata.create_router(sys.modules[__name__]))

import ai_assist
app.include_router(ai_assist.create_router(sys.modules[__name__]))


@app.get("/api/demo")
def demo_info() -> dict[str, Any]:
    """Set only on the public demo, where each visitor picks whose library to open."""
    role = os.getenv("STUDYVAULT_DEMO_ROLE") or None
    slug = os.getenv("STUDYVAULT_DEMO_SLUG") or None
    portal = os.getenv("STUDYVAULT_DEMO_PORTAL") or ("teacher" if role == "助教" else ("student" if role else None))
    cfg = text2sql.llm_config()
    return {
        "role": role,
        "slug": slug,
        "portal": portal,
        "llm": {"enabled": bool(cfg["api_key"]), "model": cfg["model"] if cfg["api_key"] else None},
    }

import selfcheck
app.include_router(selfcheck.create_router(sys.modules[__name__]))


for feature in (knowledge, import_history, study_share, learning_lab, rehearsal, study_packet, quick_find, study_calendar, review_grades):
    app.include_router(feature.create_router(sys.modules[__name__]))
app.include_router(db_lab.create_router(sys.modules[__name__]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--init", action="store_true")
    actions.add_argument("--import-local", action="store_true")
    actions.add_argument("--restore-bundled", action="store_true", help="从附带的最终 JSONL 恢复全部会话和标注")
    actions.add_argument("--demo", action="store_true", help="恢复附带会话，并加上一学期的模拟学习记录（批注、复习卡、复习历史）")
    actions.add_argument("--real-sample", action="store_true", help="追加 5 段脱敏后的作者真实学习会话，并对它们做导入体检")
    actions.add_argument("--import-file", metavar="PATH", help="导入会话文件，例如 ChatGPT 导出的 ZIP 或 conversations.json")
    parser.add_argument("--platform", default="ChatGPT", choices=sorted(PLATFORMS), help="--import-file 的来源平台")
    args = parser.parse_args()
    try:
        if args.restore_bundled:
            output = restore_bundled()
        elif args.demo:
            output = {"restore": restore_bundled(), "activity": seed_demo_activity()}
        elif args.real_sample:
            output = restore_real_sample()
        elif args.import_file:
            init_db()
            results = import_export_file(Path(args.import_file), args.platform)
            output = {"imported": sum(r["status"] == "SUCCESS" for r in results), "skipped": sum(r["status"] == "SKIPPED" for r in results), "results": results}
        else:
            init_db()
            output = {"results": scan_and_import()} if args.import_local else {"database": str(DB_PATH), "initialized": True}
        print(json.dumps(output, ensure_ascii=False, indent=2))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"失败：{exc}\n")
