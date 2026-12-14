"""把各平台导出的聊天记录解析成统一的结构，不碰数据库。

每段会话解析成 {"platform", "external_id", "title", "started_at", "messages": [{"speaker", "content", "created_at"}]}。
支持 ChatGPT 网页导出（conversations.json 或整个 ZIP），以及本机 Codex、Claude Code、Pi、DeepSeek、Gemini CLI 的会话文件。
ChatGPT 的消息是一棵树（改问题、重新生成都会分叉），这里只取当前显示的那条路径。
"""
from __future__ import annotations

import codecs
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from zipfile import BadZipFile, ZipFile

import privacy

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
SOURCE_ROOTS = {
    "Codex": Path(os.getenv("CODEX_DATA_ROOT", Path.home() / ".codex")),
    "Claude Code": Path(os.getenv("CLAUDE_DATA_ROOT", Path.home() / ".claude")),
    "Pi": Path(os.getenv("PI_DATA_ROOT", Path.home() / ".pi" / "agent" / "sessions")),
    "DeepSeek": Path(os.getenv("DEEPSEEK_DATA_ROOT", Path.home() / ".dsh" / "sessions")),
    "Gemini CLI": Path(os.getenv("GEMINI_DATA_ROOT", Path.home() / ".gemini" / "tmp")),
}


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
    """密码、密钥这类凭据在导入时就去掉；姓名、学号等个人信息留到上传时再隐去（见 privacy.py）。"""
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
        raise ValueError(f"{Path(source_name or path.name).name} 里没有可导入的消息")
    return normalized(platform, str(source_id), title, started, messages)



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




def normalized(platform: str, external_id: str, title: str, started_at: str | None, messages: list[dict]) -> dict[str, Any]:
    title = re.sub(r"\s+", " ", redact_sensitive(title or "")).strip()[:200] or "未命名会话"
    return {"platform": platform, "external_id": external_id, "title": title, "started_at": started_at,
            "messages": [{"speaker": m["speaker"], "content": m["content"], "created_at": m.get("created_at")} for m in messages]}


def is_chatgpt_export(payload: Any) -> bool:
    items = payload if isinstance(payload, list) else [payload]
    return any(isinstance(item, dict) and isinstance(item.get("mapping"), dict) for item in items)


def parse_chatgpt_payload(payload: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """一份 conversations.json 里的全部会话。坏掉的单段会话记进 errors，不影响其他会话。"""
    conversations, errors = [], []
    for pos, item in enumerate(payload if isinstance(payload, list) else [payload], 1):
        if not isinstance(item, dict) or not isinstance(item.get("mapping"), dict):
            errors.append(f"第 {pos} 段会话缺少消息树")
            continue
        try:
            messages, _nodes, _tip = project_chatgpt_tree(item)
        except ChatTreeError as exc:
            errors.append(f"第 {pos} 段会话{exc}")
            continue
        if not messages:
            continue
        external_id = str(item.get("conversation_id") or item.get("id") or "")
        if not external_id:
            errors.append(f"第 {pos} 段会话缺少编号")
            continue
        created = item.get("create_time")
        started = (datetime.fromtimestamp(created, timezone.utc).isoformat() if isinstance(created, (int, float))
                   else messages[0].get("created_at"))
        title = (item.get("title") or "").strip() or messages[0]["content"][:60]
        conversations.append(normalized("ChatGPT", external_id, title, started, messages))
    return conversations, errors


def guess_platform(name: str, payload: Any = None) -> str:
    """按文件名和内容猜来源平台。"""
    lowered = name.lower()
    if payload is not None and is_chatgpt_export(payload):
        return "ChatGPT"
    if lowered.endswith((".zst", ".zstd")):
        return "DeepSeek"
    if "gemini" in lowered or (isinstance(payload, dict) and isinstance(payload.get("messages"), list) and "sessionId" in payload):
        return "Gemini CLI"
    if "rollout-" in lowered or "codex" in lowered:
        return "Codex"
    return "Claude Code"


def parse_upload(path: Path, name: str, platform: str = "auto") -> tuple[list[dict[str, Any]], list[str]]:
    """解析一个上传的文件，返回 (会话列表, 出错说明列表)。

    ZIP 只认 ChatGPT 导出包里的 conversations*.json；.json 先看是不是 ChatGPT 导出；
    其余按 Agent 会话文件处理。
    """
    if path.stat().st_size > MAX_UPLOAD_BYTES:
        raise ValueError(f"{name} 超过 100 MiB")
    if name.lower().endswith(".zip"):
        try:
            archive = ZipFile(path)
        except BadZipFile as exc:
            raise ValueError(f"{name} 无法打开，请检查下载是否完整") from exc
        conversations, errors = [], []
        with archive:
            members = [e for e in archive.infolist()
                       if re.fullmatch(r"(?:.*/)?conversations(?:[-_]\d+)?\.json", e.filename, re.I)]
            if not members:
                raise ValueError(f"{name} 里没有 conversations.json")
            if sum(e.file_size for e in members) > MAX_UPLOAD_BYTES:
                raise ValueError(f"{name} 解压后超过 100 MiB")
            for entry in sorted(members, key=lambda e: e.filename):
                try:
                    payload = json.loads(archive.read(entry).decode("utf-8-sig", "replace"))
                except ValueError as exc:
                    errors.append(f"{entry.filename} 不是有效的 JSON")
                    continue
                found, bad = parse_chatgpt_payload(payload)
                conversations += found
                errors += bad
        return conversations, errors
    if name.lower().endswith(".json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        except ValueError as exc:
            raise ValueError(f"{name} 不是有效的 JSON") from exc
        if platform in ("auto", "ChatGPT") and is_chatgpt_export(payload):
            return parse_chatgpt_payload(payload)
        if platform == "ChatGPT":
            raise ValueError(f"{name} 不是 ChatGPT 导出的 conversations.json")
        if platform == "auto":
            platform = guess_platform(name, payload)
    elif platform == "auto":
        platform = guess_platform(name)
    return [parse_conversation(path, platform, name)], []


def scan_local() -> tuple[list[dict[str, Any]], list[str]]:
    """扫描本机各 Agent 工具的会话目录。"""
    conversations, errors = [], []
    for path, platform in source_files():
        try:
            conversations.append(parse_conversation(path, platform))
        except (ValueError, RuntimeError, OSError) as exc:
            errors.append(str(exc))
    return conversations, errors
