"""导入后分析（DESIGN §3.3）：每段会话问一次模型，找出值得复习的提问，写成待确认的卡。

分三步，免得模型请求期间一直占着数据库写锁：
- prepare(conn, ids)：读出要分析的会话；
- run(jobs)：不碰数据库，最多 8 段并发请求模型，单段失败改用本机规则；
- save(conn, results)：写回课程、知识点、标签和待确认卡。
analyze(conn, ids) 把三步连起来，测试和命令行用。
"""
from __future__ import annotations

import json
import re
import sqlite3
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cards
import db
import library
import llm
import privacy

DEFAULT_LIMIT = 20
WORKERS = 8
MAX_FINDINGS = 3
PROMPT_BUDGET = 30_000           # 发给模型的对话正文总字数上限
CAPS = [(1500, 3000), (800, 1600), (400, 800)]   # 每条消息的字数上限（学生, AI），超预算时逐级收紧

COURSE_RULES = [
    ("数据库系统概论", ["数据库", "sql", "postgres", "sqlite", "mysql", "关系模型", "关系代数", "事务", "外键", "索引", "范式", "b+树", "隔离级别"]),
    ("操作系统", ["进程", "线程", "调度", "页表", "虚拟内存", "缺页", "信号量", "互斥锁", "操作系统", "文件系统", "inode", "死锁"]),
    ("机器学习与数据分析", ["机器学习", "深度学习", "pytorch", "过拟合", "正则化", "梯度下降", "训练集", "交叉验证", "数据分析", "决策树"]),
    ("程序设计与工程实践", ["python", "typescript", "javascript", "api", "单元测试", "git", "代码", "编程", "调试"]),
]

# ---- 本机规则 ---------------------------------------------------------------
CODE_BLOCK = re.compile(r"```.*?(?:```|\Z)", re.S)
INLINE_CODE = re.compile(r"`([^`\n]{1,200})`")
PUSHBACK = re.compile(
    r"不对|不是这样|不太对|错了|说错|有误|有问题|矛盾|反例|真的吗|确定吗|好像不是|好像不对|我记得|"
    r"课本|书上|教材|讲义|老师(?:说|讲|上课)|可是|但(?:是)?(?:我|书|课本|老师|教材)|不应该|怎么会|难道|"
    r"骗我|胡说|瞎说|乱说|胡扯|你(?:到底)?在说(?:什么|啥)|你说的是(?:什么|啥)|哪里有|哪来的")
ADMIT = re.compile(
    r"你说得对|您说得对|你说的对|说得没错|你是对的|抱歉|对不起|致歉|"
    r"更正|纠正|修正(?:一下|如下|前面|之前)|"
    r"我(?:之前|刚才|前面|上面|上一条|先前)(?:的)?.{0,14}?(?:错|不准确|不对|有误|说反|不严谨|混淆)|"
    r"是我.{0,6}(?:错|疏忽|搞混|说反)|确实.{0,8}(?:错|不对|有误|不准确|说反)|说法有误|表述有误")
# 要指回前面说过的话：“修正一下这个文件”是改代码，不是认错。
SELF_CORRECT = re.compile(
    r"(?:这条|这点|这里|这句)?我(?:之前|前面|上面|刚才|刚刚|先前)(?:的)?(?:说法|回答|解释|判断|结论)?.{0,10}?(?:说错|讲错|写错|有误|不准确|不严谨|说反)|"
    r"(?<!顺手)(?:纠正|修正|更正)(?:一下)?(?:我)?(?:前面|刚才|之前|上面|先前)(?:的)?(?:判断|说法|结论|口径|回答|解释)")
CONDITIONAL = re.compile(r"若|如果|假如|要是|一旦|万一")
CONFUSED = re.compile(
    r"还是(?:不|没)(?:太|怎么)?(?:懂|明白|理解|清楚|会)|没(?:太|怎么|完全)?(?:懂|明白|理解|想通|搞懂|看懂|搞明白)|"
    r"不太(?:懂|明白|理解|清楚)|不(?:懂|理解|明白)(?:为什么|的是|这里|这一步)|卡在|想不通|搞不(?:清|懂|明白)|"
    r"绕晕|看不懂|看不明白|听不懂|一头雾水|还有(?:一点|个|一个)?(?:疑问|地方不懂|问题没)|"
    r"(?:有点|还是|还|很)(?:有点)?(?:绕|卡|懵|晕|乱|糊涂)|(?:我|还是)(?:有点)?卡住|我卡的是|懵了|"
    r"不知道(?:为什么|怎么|该怎么)|为什么还是|还是(?:报错|不行|不对)|不会(?:做|写|算)|做不出来|"
    r"能(?:不能)?再(?:解释|讲|说)一?[下遍次]|再(?:详细|具体)(?:一点|些)?(?:解释|讲|说)")
MARKUP = re.compile(r"\*\*|__|^\s*(?:>|[-*]|\d+\.)\s+|^#+\s*", re.M)
SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]?")
USER_SCAN_CHARS = 600
ADMIT_SCAN_CHARS = 320


def plain(text: str, limit: int) -> str:
    """去掉代码块、拆开行内代码，只看开头一段人写的话。"""
    return INLINE_CODE.sub(r"\1", CODE_BLOCK.sub(" ", text or ""))[:limit]


def sentence_at(text: str, match: re.Match, limit: int = 120) -> str:
    pieces = list(SENTENCE.finditer(text))
    for n, piece in enumerate(pieces):
        if piece.start() <= match.start() < piece.end():
            sentence = piece.group().strip()
            for extra in pieces[n + 1:]:     # “不对吧？”太短，接上后面的话
                if len(sentence) >= 18:
                    break
                sentence += extra.group().strip()
            break
    else:
        sentence = text[max(0, match.start() - 40): match.end() + 60]
    sentence = re.sub(r"\s+", " ", MARKUP.sub("", sentence)).strip(" ，,；;：:")
    return sentence if len(sentence) <= limit else sentence[:limit - 1] + "…"


def guess_course(text: str) -> str | None:
    lowered = text.lower()
    for course, terms in COURSE_RULES:
        if any(term in lowered for term in terms):
            return course
    return None


def rule_findings(messages: list[dict]) -> list[dict]:
    """messages 要有 seq_no、speaker、content。返回 findings，格式同模型输出。"""
    found: dict[int, dict] = {}

    def prev(i: int, speaker: str) -> int | None:
        return next((j for j in range(i - 1, -1, -1) if messages[j]["speaker"] == speaker), None)

    def add(q: int | None, a: int | None, stuck: str | None, outcome: str) -> None:
        if q is None or a is None:
            return
        key = messages[q]["seq_no"]
        if key in found and found[key]["outcome"] == "ai_wrong":
            return
        found[key] = {"question_seq": key, "answer_seq": messages[a]["seq_no"], "stuck": stuck, "outcome": outcome}

    # AI 答错：学生反驳、AI 接着承认；或者 AI 在后面主动更正。
    for i, msg in enumerate(messages):
        if msg["speaker"] != "assistant":
            continue
        user = messages[i + 1] if i + 1 < len(messages) and messages[i + 1]["speaker"] == "user" else None
        reply = messages[i + 2] if user and i + 2 < len(messages) and messages[i + 2]["speaker"] == "assistant" else None
        if user and reply:
            said = plain(user["content"], USER_SCAN_CHARS)
            push = PUSHBACK.search(said)
            if push and ADMIT.search(plain(reply["content"], ADMIT_SCAN_CHARS)):
                add(prev(i, "user"), i, sentence_at(said, push), "ai_wrong")
                continue
        later = reply or (messages[i + 1] if i + 1 < len(messages) and messages[i + 1]["speaker"] == "assistant" else None)
        if later:
            opening = plain(later["content"], ADMIT_SCAN_CHARS)
            own = SELF_CORRECT.search(opening)
            if own and not CONDITIONAL.search(sentence_at(opening, own, 180)):
                add(prev(i, "user"), i, None, "ai_wrong")

    # 没懂：AI 答过之后学生还说没懂，记在学生没看懂的那条回答上。
    for i, msg in enumerate(messages):
        if msg["speaker"] != "user":
            continue
        said = plain(msg["content"], USER_SCAN_CHARS)
        hit = CONFUSED.search(said)
        answer = prev(i, "assistant")
        if not hit or answer is None:
            continue
        question = prev(answer, "user")
        while question is not None and CONFUSED.search(plain(messages[question]["content"], USER_SCAN_CHARS)) \
                and prev(question, "user") is not None:
            question = prev(question, "user")   # 往前找到最初那个提问
        if question is not None and messages[question]["seq_no"] not in found:
            add(question, answer, sentence_at(said, hit), "stuck")

    ranked = sorted(found.values(), key=lambda f: (f["outcome"] != "ai_wrong", f["question_seq"]))[:MAX_FINDINGS]
    if not ranked:
        first_q = next((i for i, m in enumerate(messages) if m["speaker"] == "user"), None)
        first_a = next((i for i, m in enumerate(messages) if m["speaker"] == "assistant" and first_q is not None and i > first_q), None)
        if first_q is not None and first_a is not None:
            ranked = [{"question_seq": messages[first_q]["seq_no"], "answer_seq": messages[first_a]["seq_no"],
                       "stuck": None, "outcome": "understood"}]
    return sorted(ranked, key=lambda f: f["question_seq"])


def rule_result(job: dict) -> dict:
    text = job["title"] + "\n" + "\n".join(m["content"][:2000] for m in job["messages"] if m["speaker"] == "user")
    return {"course": guess_course(text), "point": None, "tags": [], "findings": rule_findings(job["messages"])}


# ---- 模型 -----------------------------------------------------------------
SYSTEM_PROMPT = """你帮一名大学生整理他和 AI 的学习对话。读完对话，只输出一个 JSON 对象，不要输出任何其他文字、解释或代码块标记。

格式：
{"course": "课程名", "point": "知识点名", "tags": ["关键词"], "findings": [{"question_seq": 1, "answer_seq": 2, "stuck": "一句话", "outcome": "stuck"}]}

规则：
1. course 必须从给出的课程列表里原样选一个；都不相关时填 null。
2. point 优先从所选课程的知识点里原样选；都不合适时写一个新的知识点名，不超过 20 字；course 为 null 时 point 也填 null。
3. tags 给 3 到 6 个关键词，每个不超过 10 个字，用对话里出现的术语，不要写课程名。
4. findings 最多 3 条，每条是一个值得复习的提问。question_seq 是学生提问那条消息的编号，answer_seq 是回答它的 AI 消息的编号；两个编号都必须是对话里真实存在的，学生提问在前，AI 回答在后。
5. outcome 只能是三个值之一：understood（学生弄懂了）、stuck（到对话结束学生还没懂）、ai_wrong（这条 AI 回答有错：学生指出后 AI 承认，或 AI 自己改口，或你能确定它错了）。ai_wrong 时 answer_seq 指向答错的那条回答，不是改正后的回答。
6. stuck 用学生的口吻写一句话，说清卡在哪个具体概念或步骤，不超过 40 字，例如"我分不清可重复读和串行化各挡住了哪种异常"。outcome 为 understood 时 stuck 填 null。
7. 只依据对话内容，不要编造。闲聊或与学习无关的对话，findings 给空数组 []。"""


def clip(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    head = cap * 2 // 3
    tail = cap - head
    return f"{text[:head]}\n……（中间省略 {len(text) - cap} 字）……\n{text[-tail:]}"


def transcript(messages: list[dict], terms: list[str] | None = None) -> str:
    """脱敏、截断后的对话正文，每条前面标 [seq_no]。"""
    clean = [(m["seq_no"], "学生" if m["speaker"] == "user" else "AI", privacy.redact(m["content"], terms)[0]) for m in messages]
    for user_cap, ai_cap in CAPS:
        lines = [f"[{seq}] {who}：{clip(text, user_cap if who == '学生' else ai_cap)}" for seq, who, text in clean]
        if sum(len(line) for line in lines) <= PROMPT_BUDGET:
            return "\n\n".join(lines)
    # 还是太长：保留开头和结尾，中间整条省略。
    head, tail, used = [], [], 0
    lo, hi = 0, len(lines) - 1
    while lo <= hi:
        take = lines[lo] if len(head) <= len(tail) else lines[hi]
        if used + len(take) > PROMPT_BUDGET:
            break
        used += len(take)
        if len(head) <= len(tail):
            head.append(take)
            lo += 1
        else:
            tail.insert(0, take)
            hi -= 1
    gap = [f"（中间省略第 {clean[lo][0]} 到 {clean[hi][0]} 条消息）"] if lo <= hi else []
    return "\n\n".join(head + gap + tail)


def user_prompt(job: dict, terms: list[str] | None = None) -> str:
    catalog = "\n".join(f"- {course}：{'、'.join(points) if points else '（暂无知识点）'}" for course, points in job["courses"].items())
    title = privacy.redact(job["title"], terms)[0]
    return f"课程和知识点：\n{catalog}\n\n会话标题：{title}\n\n对话：\n{transcript(job['messages'], terms)}"


def parse_llm(raw: str, job: dict) -> dict:
    """校验模型输出；结构不对就抛 ValueError，由调用方改用规则。"""
    data = llm.extract_json(raw)
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("模型输出缺少 findings")
    course = data.get("course") if data.get("course") in job["courses"] else None
    point = data.get("point")
    point = point.strip() if course and isinstance(point, str) and 0 < len(point.strip()) <= 20 else None
    tags: list[str] = []
    for tag in data.get("tags") or []:
        tag = library.clean_tag(str(tag)) if isinstance(tag, (str, int, float)) else ""
        if tag and tag.lower() not in (t.lower() for t in tags):
            tags.append(tag)
    by_seq = {m["seq_no"]: m for m in job["messages"]}
    findings, seen = [], set()
    for f in data["findings"]:
        if not isinstance(f, dict):
            continue
        try:
            q, a = int(f.get("question_seq")), int(f.get("answer_seq") or 0)
        except (TypeError, ValueError):
            continue
        if q in seen or by_seq.get(q, {}).get("speaker") != "user":
            continue
        if by_seq.get(a, {}).get("speaker") != "assistant" or a < q:
            a = next((m["seq_no"] for m in job["messages"] if m["seq_no"] > q and m["speaker"] == "assistant"), None)
            if a is None:
                continue
        stuck = f.get("stuck").strip()[:cards.STUCK_LIMIT] if isinstance(f.get("stuck"), str) and f["stuck"].strip() else None
        outcome = f.get("outcome") if f.get("outcome") in cards.OUTCOMES else ("stuck" if stuck else "understood")
        findings.append({"question_seq": q, "answer_seq": a, "stuck": stuck, "outcome": outcome})
        seen.add(q)
        if len(findings) == MAX_FINDINGS:
            break
    return {"course": course, "point": point, "tags": tags[:6], "findings": findings}


def failure(exc: BaseException) -> str:
    if isinstance(exc, json.JSONDecodeError):
        return "模型输出不是有效的 JSON"
    if isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)):
        return f"模型请求失败：{exc}"[:200]
    if isinstance(exc, ValueError):
        return f"模型输出无法使用：{exc}"[:200]
    return f"{type(exc).__name__}: {exc}"[:200]


def analyze_one(job: dict, use_llm: bool, terms: list[str] | None = None) -> dict:
    if use_llm:
        try:
            raw = llm.chat([{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_prompt(job, terms)}])
            return {**parse_llm(raw, job), "conversation_id": job["conversation_id"], "source": "llm", "error": None}
        except Exception as exc:  # noqa: BLE001 — 任何失败都改用规则
            error = failure(exc)
    else:
        error = None
    return {**rule_result(job), "conversation_id": job["conversation_id"], "source": "rules", "error": error}


# ---- 三步 -----------------------------------------------------------------

def course_catalog(conn: sqlite3.Connection) -> dict[str, list[str]]:
    return {c["course_name"]: [p["point_name"] for p in c["points"]] for c in library.list_courses(conn)}


def prepare(conn: sqlite3.Connection, conversation_ids: list[int] | None = None) -> list[dict]:
    if conversation_ids is None:
        ids = [r[0] for r in conn.execute(
            """SELECT conversation_id FROM conversation WHERE analyzed_at IS NULL
               ORDER BY started_at IS NULL, started_at DESC, conversation_id DESC LIMIT ?""", (DEFAULT_LIMIT,))]
    else:
        ids = list(dict.fromkeys(int(i) for i in conversation_ids))
    catalog = course_catalog(conn)
    jobs = []
    for conversation_id in ids:
        row = conn.execute("SELECT title FROM conversation WHERE conversation_id=?", (conversation_id,)).fetchone()
        if not row:
            continue
        messages = db.rows(conn.execute(
            "SELECT message_id, seq_no, speaker, content FROM message WHERE conversation_id=? ORDER BY seq_no", (conversation_id,)))
        jobs.append({"conversation_id": conversation_id, "title": row["title"], "messages": messages, "courses": catalog})
    return jobs


def run(jobs: list[dict]) -> list[dict]:
    use_llm = llm.enabled()
    terms = privacy.load_local_terms()
    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=min(WORKERS, len(jobs))) as pool:
        results = list(pool.map(lambda job: analyze_one(job, use_llm, terms), jobs))
    for result, job in zip(results, jobs):
        result["messages"] = {m["seq_no"]: m for m in job["messages"]}
    return results


def save(conn: sqlite3.Connection, results: list[dict]) -> dict[str, Any]:
    cfg = llm.config()
    enabled = bool(cfg["api_key"])
    added_total, items = 0, []
    for res in results:
        conversation_id = res["conversation_id"]
        row = conn.execute("SELECT title, course_id, point_id FROM conversation WHERE conversation_id=?", (conversation_id,)).fetchone()
        if not row:
            continue
        course_id, point_id = row["course_id"], row["point_id"]
        if res["course"]:
            new_course = conn.execute("SELECT course_id FROM course WHERE course_name=?", (res["course"],)).fetchone()
            if new_course:
                if res["point"]:
                    point_id = library.ensure_point(conn, new_course[0], res["point"])
                elif new_course[0] != course_id or res["source"] == "llm":
                    point_id = None
                course_id = new_course[0]
        conn.execute("UPDATE conversation SET course_id=?, point_id=?, analyzed_at=? WHERE conversation_id=?",
                     (course_id, point_id, db.sql_time(), conversation_id))
        conn.execute("DELETE FROM conversation_tag WHERE conversation_id=? AND origin='analysis'", (conversation_id,))
        for tag in res["tags"]:
            library.add_tag(conn, conversation_id, tag, origin="analysis")
        conn.execute("DELETE FROM tag WHERE NOT EXISTS (SELECT 1 FROM conversation_tag ct WHERE ct.tag_id = tag.tag_id)")
        conn.execute("DELETE FROM card WHERE conversation_id=? AND origin='analysis' AND status='pending'", (conversation_id,))
        new_ids = []
        for f in res["findings"]:
            question, answer = res["messages"].get(f["question_seq"]), res["messages"].get(f["answer_seq"])
            if not question or not answer:
                continue
            if conn.execute("SELECT 1 FROM card WHERE question_message_id=? AND origin='analysis'", (question["message_id"],)).fetchone():
                continue
            if conn.execute("SELECT COUNT(*) FROM message WHERE message_id IN (?, ?)",
                            (question["message_id"], answer["message_id"])).fetchone()[0] != 2:
                continue   # 分析期间消息被撤销导入删掉了
            new_ids.append(cards.create(
                conn, conversation_id=conversation_id, question_message_id=question["message_id"],
                answer_message_id=answer["message_id"], course_id=course_id, point_id=point_id,
                front=question["content"], back=answer["content"], stuck=f["stuck"], outcome=f["outcome"],
                origin="analysis", status="pending"))
        added_total += len(new_ids)
        names = conn.execute(
            """SELECT co.course_name, kp.point_name FROM conversation c LEFT JOIN course co ON co.course_id = c.course_id
               LEFT JOIN knowledge_point kp ON kp.point_id = c.point_id WHERE c.conversation_id=?""", (conversation_id,)).fetchone()
        tags = [r[0] for r in conn.execute(
            """SELECT t.tag_name FROM conversation_tag ct JOIN tag t ON t.tag_id = ct.tag_id
               WHERE ct.conversation_id=? ORDER BY t.tag_name""", (conversation_id,))]
        items.append({"conversation_id": conversation_id, "title": row["title"], "course_name": names["course_name"],
                      "point_name": names["point_name"], "tags": tags, "cards": cards.fetch(conn, new_ids),
                      "source": res["source"], "error": res["error"]})
    return {"source": "llm" if enabled else "rules", "model": cfg["model"] if enabled else None,
            "cards_added": added_total, "items": items}


def analyze(conn: sqlite3.Connection, conversation_ids: list[int] | None = None) -> dict[str, Any]:
    return save(conn, run(prepare(conn, conversation_ids)))
