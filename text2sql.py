"""Text2SQL（DESIGN §3.7）：自然语言问题 → SQL → 只读执行。

两种生成方式：
- baseline：零样本，把整库表结构放进提示词，让模型直接写一条查询。
- c3：照 C3-SQL（Dong et al., 2023）的三步：
    1. Clear Prompting：先做 schema linking（选表 → 选列），只把相关的表和列给生成那一步；
    2. Calibration with Hints：在提示词前面加一组固定的纠偏规则；
    3. Consistency：高温采样多条候选，各自执行，按执行结果投票取多数。

只读的几道关：语句校验（单条 SELECT/WITH，不含写操作关键字）、``mode=ro`` 连接加 ``PRAGMA query_only``、
授权器只放行读（班级令牌所在的 group_membership 不让读）、进度回调限步、最多返回 200 行。
没有配置模型时用内置模板回答常见问题。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import llm

ROW_LIMIT = 200
PROGRESS_STEPS = 500          # 每 1000 条虚拟机指令回调一次，超过这么多次就中止
DENIED_TABLES = {"group_membership"}

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|truncate|attach|detach|pragma|vacuum|reindex|analyze|"
    r"trigger|grant|revoke|commit|rollback|savepoint|begin|release)\b", re.IGNORECASE)
_READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}

# 表结构：baseline 的整库提示词和 C3 的聚焦提示词都由它生成，列名和 schema.sql 一致。
STRUCTURED_SCHEMA: dict[str, tuple[list[str], str]] = {
    "course": (["course_id", "course_name"], "课程"),
    "knowledge_point": (["point_id", "course_id", "point_name"], "知识点，每个属于一门课"),
    "source": (["source_id", "platform"], "来源平台：'ChatGPT'/'Codex'/'Claude Code'/'DeepSeek'/'Gemini CLI'/'Pi'"),
    "import_batch": (["batch_id", "file_name", "imported_at", "added", "updated", "skipped"],
                     "一次导入；added 新建会话数，updated 续上新消息的会话数，skipped 跳过数"),
    "conversation": (["conversation_id", "source_id", "batch_id", "external_id", "title", "started_at", "course_id",
                      "point_id", "analyzed_at"],
                     "和 AI 的一段会话；course_id/point_id 可能为 NULL（还没归类）；analyzed_at 为 NULL 表示还没分析"),
    "message": (["message_id", "conversation_id", "batch_id", "seq_no", "speaker", "content", "created_at"],
                "消息；speaker 取 'user'（学生）或 'assistant'（AI）；seq_no 从 1 开始"),
    "tag": (["tag_id", "tag_name"], "标签"),
    "conversation_tag": (["conversation_id", "tag_id", "origin"],
                         "会话和标签多对多；origin 取 'manual'（手动加的）或 'analysis'（分析抽出的关键词）"),
    "annotation": (["annotation_id", "message_id", "kind", "content", "author", "created_at", "updated_at"],
                   "消息上的批注；kind 取 'note' 笔记、'question' 疑问、'correction' 纠错；author 取 'me' 或 'teacher'（老师勘误）"),
    "card": (["card_id", "conversation_id", "question_message_id", "answer_message_id", "course_id", "point_id",
              "front", "back", "stuck", "outcome", "origin", "status", "due_at", "interval_days", "ease", "streak",
              "lapses", "uploaded_at", "created_at", "notice_key"],
             "复习卡；front 学生的提问，back AI 的回答，stuck 卡在哪；outcome 取 'understood' 弄懂了、'stuck' 没懂、"
             "'ai_wrong' AI 答错；origin 取 'analysis'/'manual'/'teacher'；status 取 'pending' 待确认、'active' 复习中、"
             "'dismissed' 已删除；due_at <= datetime('now') 且 status='active' 表示到期；streak 连续答对次数，lapses 累计答错次数，"
             "ease 越低越难；uploaded_at 非空表示已上传给老师"),
    "review_log": (["review_id", "card_id", "reviewed_at", "my_answer", "grade", "interval_before", "interval_after",
                    "ease_before", "ease_after"], "每次复习的记录；grade 取 'correct' 或 'wrong'"),
    "card_change": (["change_id", "card_id", "notice_key", "annotation_id", "applied_at", "undone_at"],
                    "老师勘误改过的卡；undone_at 为 NULL 表示修改仍然生效"),
    "point_progress": (["course_id", "course_name", "point_id", "point_name", "conversations", "cards", "stuck_cards",
                        "ai_wrong_cards", "due_cards", "reviews", "correct_rate"],
                       "视图：每个知识点的会话数、复习中的卡数、没懂和 AI 答错的卡数、到期卡数、复习次数、答对率（0–100）"),
}

FOREIGN_KEYS = [
    ("knowledge_point.course_id", "course.course_id"),
    ("conversation.source_id", "source.source_id"),
    ("conversation.batch_id", "import_batch.batch_id"),
    ("conversation.course_id", "course.course_id"),
    ("conversation.point_id", "knowledge_point.point_id"),
    ("message.conversation_id", "conversation.conversation_id"),
    ("conversation_tag.conversation_id", "conversation.conversation_id"),
    ("conversation_tag.tag_id", "tag.tag_id"),
    ("annotation.message_id", "message.message_id"),
    ("card.conversation_id", "conversation.conversation_id"),
    ("card.question_message_id", "message.message_id"),
    ("card.answer_message_id", "message.message_id"),
    ("card.course_id", "course.course_id"),
    ("card.point_id", "knowledge_point.point_id"),
    ("review_log.card_id", "card.card_id"),
    ("card_change.card_id", "card.card_id"),
]

CONVENTIONS = (
    "约定：时间列都是 UTC 文本 'YYYY-MM-DD HH:MM:SS'，可以直接和 datetime('now', '-7 days') 这类表达式比较；"
    "按本地日期分组用 date(列, 'localtime')。说到“卡片”“复习卡”时默认只算 status='active' 的卡，"
    "除非问题提到待确认或已删除。")

CALIBRATION_HINTS = (
    "写 SQL 时遵守下面的规则：\n"
    "1. 只选问题要求的列；问“多少/几个”时用 COUNT(...)，不要把被计数的列也选出来。\n"
    "2. 需要跨表时优先用 LEFT JOIN，把过滤条件放进 ON 子句，免得因为 NULL 丢行。\n"
    "3. 不要无必要地用 DISTINCT、GROUP BY 或子查询。\n"
    "4. 按知识点统计卡片、到期、答对率时优先用 point_progress 视图。\n"
    "5. 列名必须来自给出的表结构，不要编造。\n"
    "6. 只输出一条 SELECT 查询，不要解释、不要分号、不要 Markdown 代码块。")


def build_schema_text(tables: list[str] | None = None, columns: dict[str, list[str]] | None = None) -> str:
    """给模型看的表结构。tables 为 None 时给整库，否则只给这些表（和 columns 里挑出的列）。"""
    names = [t for t in (tables if tables is not None else STRUCTURED_SCHEMA) if t in STRUCTURED_SCHEMA]
    lines = []
    for name in names:
        all_cols, note = STRUCTURED_SCHEMA[name]
        wanted = (columns or {}).get(name)
        shown = [c for c in all_cols if c in wanted] if wanted else all_cols
        lines.append(f"{name}({', '.join(shown or all_cols)}) — {note}")
    fks = [f"{a} → {b}" for a, b in FOREIGN_KEYS if a.split(".")[0] in names and b.split(".")[0] in names]
    text = "表：\n" + "\n".join(lines)
    if fks:
        text += "\n\n外键：\n" + "\n".join(fks)
    return text + "\n\n" + CONVENTIONS


SCHEMA_PROMPT = build_schema_text()

# ---- 离线模板 -------------------------------------------------------------
FALLBACK_TEMPLATES: list[tuple[list[str], str]] = [
    (["AI 答错", "AI答错", "AI 错", "答错的知识点"],
     "SELECT course_name AS 课程, point_name AS 知识点, ai_wrong_cards AS AI答错卡数 FROM point_progress "
     "WHERE ai_wrong_cards > 0 ORDER BY ai_wrong_cards DESC, point_id"),
    (["没懂", "卡在", "卡住"],
     "SELECT course_name AS 课程, point_name AS 知识点, stuck_cards AS 没懂卡数 FROM point_progress "
     "WHERE stuck_cards > 0 ORDER BY stuck_cards DESC, point_id"),
    (["到期"],
     "SELECT co.course_name AS 课程, COUNT(*) AS 到期卡数 FROM card ca LEFT JOIN course co ON co.course_id = ca.course_id "
     "WHERE ca.status = 'active' AND ca.due_at <= datetime('now') GROUP BY ca.course_id ORDER BY 到期卡数 DESC"),
    (["答对", "正确率", "复习"],
     "SELECT grade AS 评分, COUNT(*) AS 次数 FROM review_log GROUP BY grade ORDER BY grade"),
    (["知识点"],
     "SELECT course_name AS 课程, point_name AS 知识点, conversations AS 会话数, cards AS 卡片数 FROM point_progress "
     "ORDER BY conversations DESC, cards DESC, point_id"),
    (["课程", "每门"],
     "SELECT co.course_name AS 课程, COUNT(DISTINCT c.conversation_id) AS 会话数, "
     "(SELECT COUNT(*) FROM card ca WHERE ca.course_id = co.course_id AND ca.status = 'active') AS 卡片数 "
     "FROM course co LEFT JOIN conversation c ON c.course_id = co.course_id GROUP BY co.course_id ORDER BY 会话数 DESC"),
    (["来源", "平台"],
     "SELECT s.platform AS 平台, COUNT(c.conversation_id) AS 会话数 FROM source s "
     "LEFT JOIN conversation c ON c.source_id = s.source_id GROUP BY s.source_id ORDER BY 会话数 DESC"),
    (["标签", "关键词"],
     "SELECT t.tag_name AS 标签, COUNT(*) AS 会话数 FROM tag t JOIN conversation_tag ct ON ct.tag_id = t.tag_id "
     "GROUP BY t.tag_id ORDER BY 会话数 DESC, t.tag_name LIMIT 20"),
    (["批注", "笔记", "疑问", "纠错"],
     "SELECT kind AS 类型, author AS 作者, COUNT(*) AS 数量 FROM annotation GROUP BY kind, author ORDER BY 数量 DESC"),
    (["导入", "批次"],
     "SELECT file_name AS 文件, imported_at AS 导入时间, added AS 新建, updated AS 续上, skipped AS 跳过 "
     "FROM import_batch ORDER BY imported_at DESC"),
    (["最近", "最新"],
     "SELECT title AS 标题, started_at AS 开始时间 FROM conversation ORDER BY started_at DESC LIMIT 10"),
    (["会话", "消息"],
     "SELECT (SELECT COUNT(*) FROM conversation) AS 会话数, (SELECT COUNT(*) FROM message) AS 消息数"),
]


def fallback_sql(question: str) -> str | None:
    lowered = question.lower()
    for keywords, sql in FALLBACK_TEMPLATES:
        if any(word.lower() in lowered for word in keywords):
            return sql
    return None


# ---- 校验与只读执行 ---------------------------------------------------------

def validate_sql(sql: str) -> str:
    cleaned = (sql or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    cleaned = cleaned.rstrip(";").strip()
    if not cleaned:
        raise ValueError("生成的 SQL 为空，请换个问法")
    if ";" in cleaned:
        raise ValueError("只能执行一条查询，请换个问法")
    head = cleaned.lstrip("(").lower()
    if not (head.startswith("select") or head.startswith("with")):
        raise ValueError("只能执行 SELECT 或 WITH 查询")
    if _FORBIDDEN.search(cleaned):
        raise ValueError("查询不能修改数据，请换个问法")
    return cleaned


def _authorizer(action: int, arg1: str | None, *_rest: Any) -> int:
    if action == sqlite3.SQLITE_READ and arg1 in DENIED_TABLES:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK if action in _READ_ACTIONS else sqlite3.SQLITE_DENY


def run_readonly(db_path: Path | str, sql: str, limit: int = ROW_LIMIT) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        steps = {"n": 0}

        def guard() -> int:
            steps["n"] += 1
            return int(steps["n"] > PROGRESS_STEPS)

        conn.set_progress_handler(guard, 1000)
        conn.set_authorizer(_authorizer)
        try:
            cursor = conn.execute(sql)
            fetched = cursor.fetchmany(limit + 1)   # 有些计算在取行时才做，限步也可能在这里触发
        except sqlite3.DatabaseError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_AUTH or "not authorized" in str(exc):
                raise ValueError("不能查询这部分数据，请换个问法") from exc
            if "interrupt" in str(exc).lower():
                raise ValueError("查询太复杂，已停止，请缩小范围") from exc
            raise ValueError(f"SQL 执行失败：{exc}") from exc
        columns = [d[0] for d in cursor.description] if cursor.description else []
        return {"columns": columns, "rows": [list(r) for r in fetched[:limit]], "truncated": len(fetched) > limit}
    finally:
        conn.close()


def result_signature(result: dict[str, Any]) -> str:
    """执行结果的指纹：忽略列名、行序和列序，比较值的多重集合。投票和评测都用它。"""
    bag = Counter(tuple(sorted("" if v is None else str(v) for v in row)) for row in result.get("rows", []))
    return json.dumps(sorted(bag.items()), ensure_ascii=False)


# ---- 生成 -----------------------------------------------------------------
GENERATION_ERRORS = (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, AttributeError)


def generate_baseline(question: str, cfg: dict[str, Any]) -> str:
    system = ("你是只读 SQL 生成助手，面向 SQLite 数据库。只输出一条 SELECT 查询，不要解释、不要 Markdown、不要分号。\n\n"
              + SCHEMA_PROMPT)
    return llm.chat([{"role": "system", "content": system}, {"role": "user", "content": question}], cfg)


def recall_tables(question: str, cfg: dict[str, Any]) -> list[str]:
    """C3 选表：从全部表里挑出回答问题要用的表。"""
    catalog = "\n".join(f"- {name}: {note}" for name, (_cols, note) in STRUCTURED_SCHEMA.items())
    user = (f"表清单：\n{catalog}\n\n问题：{question}\n\n"
            '只返回一个 JSON 数组，元素是相关表名（最多 6 个，按相关度排序），例如 ["card","course"]。')
    try:
        data = llm.extract_json(llm.chat([{"role": "system", "content": "你是数据库表结构分析助手。"},
                                          {"role": "user", "content": user}], cfg))
        tables = [t for t in data if isinstance(t, str) and t in STRUCTURED_SCHEMA]
        return tables or list(STRUCTURED_SCHEMA)
    except GENERATION_ERRORS:
        return list(STRUCTURED_SCHEMA)


def recall_columns(question: str, tables: list[str], cfg: dict[str, Any]) -> dict[str, list[str]] | None:
    """C3 选列：在选中的表里挑出相关列。"""
    detail = "\n".join(f"- {t}({', '.join(STRUCTURED_SCHEMA[t][0])})" for t in tables)
    user = (f"表和列：\n{detail}\n\n问题：{question}\n\n"
            '只返回一个 JSON 对象，键是表名，值是相关列名数组，例如 {"card":["course_id","outcome"]}。外键列一并保留。')
    try:
        data = llm.extract_json(llm.chat([{"role": "system", "content": "你是数据库表结构分析助手。"},
                                          {"role": "user", "content": user}], cfg))
        columns = {t: [c for c in cols if c in STRUCTURED_SCHEMA[t][0]] for t, cols in data.items() if t in tables}
        return {t: cols for t, cols in columns.items() if cols} or None
    except GENERATION_ERRORS:
        return None


def generate_candidates(question: str, schema_text: str, cfg: dict[str, Any], samples: int,
                        temperature: float = 0.7) -> list[str]:
    """C3 一致性：高温独立采样多条候选，只留通过校验的。"""
    system = "你是只读 SQL 生成助手，面向 SQLite 数据库。\n\n" + CALIBRATION_HINTS + "\n\n相关表结构：\n" + schema_text
    messages = [{"role": "system", "content": system}, {"role": "user", "content": question}]

    def one(_: int) -> str | None:
        try:
            return validate_sql(llm.chat(messages, cfg, temperature=temperature))
        except GENERATION_ERRORS:
            return None

    n = max(1, samples)
    with ThreadPoolExecutor(max_workers=n) as pool:
        return [sql for sql in pool.map(one, range(n)) if sql]


def vote_candidates(candidates: list[str], db_path: Path | str) -> dict[str, Any]:
    """逐条执行候选，按结果指纹投票，取票最多的；平票时取先出现的。"""
    buckets: dict[str, dict[str, Any]] = {}
    tally: Counter[str] = Counter()
    for sql in candidates:
        try:
            result = run_readonly(db_path, sql)
        except ValueError:
            continue
        sig = result_signature(result)
        tally[sig] += 1
        buckets.setdefault(sig, {"sql": sql, "result": result})
    if not tally:
        raise ValueError("生成的 SQL 都执行失败，请换个问法")
    best, votes = tally.most_common(1)[0]
    return {**buckets[best], "votes": votes, "valid": sum(tally.values()), "tally": [c for _, c in tally.most_common()]}


def generate_c3(question: str, cfg: dict[str, Any], db_path: Path | str) -> dict[str, Any]:
    tables = recall_tables(question, cfg)
    columns = recall_columns(question, tables, cfg)
    candidates = generate_candidates(question, build_schema_text(tables, columns), cfg, cfg["samples"])
    if not candidates:
        raise ValueError("没能生成有效的 SQL，请换个问法")
    voted = vote_candidates(candidates, db_path)
    return {**voted["result"], "sql": voted["sql"],
            "c3": {"linked_tables": tables, "linked_columns": columns or {}, "samples": cfg["samples"],
                   "candidates": len(candidates), "valid": voted["valid"], "votes": voted["votes"], "tally": voted["tally"]}}


def schema_info() -> dict[str, Any]:
    cfg = llm.config()
    return {"schema": SCHEMA_PROMPT, "model": cfg["model"] if cfg["api_key"] else None}


def answer(question: str, method: str, db_path: Path | str) -> dict[str, Any]:
    """回答一个问题，返回 §3.7 的结构。问题答不了抛 ValueError；模型连不上而且没有模板时抛 URLError。"""
    question = (question or "").strip()
    if not question:
        raise ValueError("请输入问题")
    cfg = llm.config()
    started = time.monotonic()

    def fallback(reason: BaseException | None = None) -> dict[str, Any]:
        raw = fallback_sql(question)
        if raw is None:
            if reason is not None:
                raise reason
            raise ValueError("没有配置模型，内置模板也答不了这个问题，请换个问法")
        sql = validate_sql(raw)
        return {**run_readonly(db_path, sql), "sql": sql, "method": "fallback", "model": None, "c3": None}

    if not cfg["api_key"]:
        result = fallback()
    else:
        try:
            if method == "c3":
                result = {**generate_c3(question, cfg, db_path), "method": "c3", "model": cfg["model"]}
            else:
                sql = validate_sql(generate_baseline(question, cfg))
                result = {**run_readonly(db_path, sql), "sql": sql, "method": "baseline", "model": cfg["model"], "c3": None}
        except (urllib.error.URLError, TimeoutError) as exc:
            result = fallback(exc)
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return {k: result[k] for k in ("sql", "columns", "rows", "truncated", "method", "model", "elapsed_ms", "c3")}
