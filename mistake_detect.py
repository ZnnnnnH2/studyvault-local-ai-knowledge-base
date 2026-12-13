"""体检：从导入的对话里找出错题候选，交给学生确认。

错题本原本只读学生亲手记下的疑问、纠错和答错过的卡。刚导入几百段对话时，这些都还没有，
错题本是空的。体检用几条本机规则，在对话里找学生自己留下的信号：

- ``pushback_admitted``：学生反驳（"不对""课本上说""有反例"），紧接着 AI 承认说错
  （"你说得对""抱歉，我之前说错了"）。被反驳的那条 AI 回答记为"AI 答错"候选。
- ``self_corrected``：AI 在下一条回答里主动更正自己（"更正一下，我前面说错了"），
  没有学生反驳也算。
- ``ends_confused``：对话最后一条学生消息还在说"还是没懂""卡在……"。记为"疑问"候选。
- ``repeated_confusion``：同一段对话里学生两次以上说没懂，最后一次记为"疑问"候选。

规则只读消息正文，不联网，不调用模型。候选写进 ``mistake_candidate``，状态为
PROPOSED；学生确认后才写成批注进入错题本，拒绝的候选保留，下次体检不会再提。
已经有同类批注的消息不再提候选。
"""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints

CODE_BLOCK = re.compile(r"```.*?(?:```|\Z)", re.S)
INLINE_CODE = re.compile(r"`([^`\n]{1,200})`")
PUSHBACK = re.compile(
    r"不对|不是这样|不太对|错了|说错|有误|有问题|矛盾|反例|真的吗|确定吗|好像不是|好像不对|我记得|"
    r"课本|书上|教材|讲义|老师(?:说|讲|上课)|可是|但(?:是)?(?:我|书|课本|老师|教材)|不应该|怎么会|难道|"
    # 真实会话里更常见的是直接质问：“你是在骗我吧”“你到底在说什么”
    r"骗我|胡说|瞎说|乱说|胡扯|你(?:到底)?在说(?:什么|啥)|你说的是(?:什么|啥)|哪里有|哪来的")
ADMIT = re.compile(
    r"你说得对|您说得对|你说的对|说得没错|你是对的|抱歉|对不起|致歉|"
    r"更正|纠正|修正(?:一下|如下|前面|之前)|"
    r"我(?:之前|刚才|前面|上面|上一条|先前)(?:的)?.{0,14}?(?:错|不准确|不对|有误|说反|不严谨|混淆)|"
    r"是我.{0,6}(?:错|疏忽|搞混|说反)|确实.{0,8}(?:错|不对|有误|不准确|说反)|说法有误|表述有误")
# Must point back at something said earlier: "修正一下这个文件" is a code edit, not an admission.
SELF_CORRECT = re.compile(
    r"(?:这条|这点|这里|这句)?我(?:之前|前面|上面|刚才|刚刚|先前)(?:的)?(?:说法|回答|解释|判断|结论)?.{0,10}?(?:说错|讲错|写错|有误|不准确|不严谨|说反)|"
    r"(?<!顺手)(?:纠正|修正|更正)(?:一下)?(?:我)?(?:前面|刚才|之前|上面|先前)(?:的)?(?:判断|说法|结论|口径|回答|解释)")
CONDITIONAL = re.compile(r"若|如果|假如|要是|一旦|万一")
CONFUSED = re.compile(
    r"还是(?:不|没)(?:太|怎么)?(?:懂|明白|理解|清楚|会)|没(?:太|怎么|完全)?(?:懂|明白|理解|想通|搞懂|看懂)|"
    r"不太(?:懂|明白|理解|清楚)|不(?:懂|理解|明白)(?:为什么|的是|这里|这一步)|卡在|想不通|搞不(?:清|懂)|"
    r"绕晕|看不懂|一头雾水|还有(?:一点|个|一个)?(?:疑问|地方不懂|问题没)|"
    r"(?:有点|还是|还|很)(?:有点)?(?:绕|卡|懵|晕|乱)|(?:我|还是)(?:有点)?卡住|我卡的是|懵了")
MARKUP = re.compile(r"\*\*|__|^\s*(?:>|[-*]|\d+\.)\s+|^#+\s*", re.M)   # markdown emphasis, quotes, bullets, headings
SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]?")
USER_SCAN_CHARS = 600      # pushback and confusion are stated up front; long pastes are logs or code
ADMIT_SCAN_CHARS = 320     # an admission opens the reply


def plain(text: str, limit: int) -> str:
    """Prose a person typed: drop code blocks, unwrap inline code (`S`, `NOT IN`), keep the opening part."""
    return INLINE_CODE.sub(r"\1", CODE_BLOCK.sub(" ", text or ""))[:limit]


def sentence_at(text: str, match: re.Match, limit: int = 140) -> str:
    pieces = list(SENTENCE.finditer(text))
    for n, piece in enumerate(pieces):
        if piece.start() <= match.start() < piece.end():
            sentence = piece.group().strip()
            # "不对吧？" alone says nothing about what was wrong: take the sentences that follow.
            for extra in pieces[n + 1:]:
                if len(sentence) >= 18:
                    break
                sentence += extra.group().strip()
            break
    else:
        sentence = text[max(0, match.start() - 40): match.end() + 60]
    sentence = re.sub(r"\s+", " ", MARKUP.sub("", sentence)).strip(" ，,；;：:")
    return sentence if len(sentence) <= limit else sentence[:limit - 1] + "…"


def detect(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return candidates for one conversation's visible path, in reading order.

    ``messages`` need ``message_id``, ``speaker`` ('user'/'assistant') and ``content``.
    """
    found: dict[tuple[int, str], dict[str, Any]] = {}

    def add(message_id: int, kind: str, rule: str, evidence: str, suggestion: str) -> None:
        found.setdefault((message_id, kind), {"message_id": message_id, "annotation_type": kind, "rule": rule,
                                              "evidence": evidence[:400], "suggestion": suggestion[:600]})

    for i, msg in enumerate(messages):
        if msg["speaker"] != "assistant":
            continue
        reply = messages[i + 2] if i + 2 < len(messages) and messages[i + 2]["speaker"] == "assistant" else None
        user = messages[i + 1] if i + 1 < len(messages) and messages[i + 1]["speaker"] == "user" else None
        if user and reply:
            said = plain(user["content"], USER_SCAN_CHARS)
            push = PUSHBACK.search(said)
            answer = plain(reply["content"], ADMIT_SCAN_CHARS)
            admit = ADMIT.search(answer)
            if push and admit:
                evidence = sentence_at(said, push)
                fix = sentence_at(answer, admit, 180)
                add(msg["message_id"], "CORRECTION", "pushback_admitted", evidence,
                    f"你：{evidence}\nAI：{fix}")
                continue
        follow = messages[i + 1] if i + 1 < len(messages) and messages[i + 1]["speaker"] == "assistant" else None
        for later in (reply, follow):
            if later:
                opening = plain(later["content"], ADMIT_SCAN_CHARS)
                own = SELF_CORRECT.search(opening)
                fix = sentence_at(opening, own, 180) if own else ""
                if own and not CONDITIONAL.search(fix):
                    add(msg["message_id"], "CORRECTION", "self_corrected", fix, f"AI 更正：{fix}")
                    break

    confused = [(m, CONFUSED.search(plain(m["content"], USER_SCAN_CHARS)))
                for m in messages if m["speaker"] == "user"]
    confused = [(m, hit) for m, hit in confused if hit]
    users = [m for m in messages if m["speaker"] == "user"]
    if users and confused and confused[-1][0] is users[-1]:
        last, hit = confused[-1]
        evidence = sentence_at(plain(last["content"], USER_SCAN_CHARS), hit)
        add(last["message_id"], "QUESTION", "ends_confused", evidence, evidence)
    elif len(confused) >= 2:
        last, hit = confused[-1]
        evidence = sentence_at(plain(last["content"], USER_SCAN_CHARS), hit)
        add(last["message_id"], "QUESTION", "repeated_confusion", evidence, evidence)
    order = {m["message_id"]: n for n, m in enumerate(messages)}
    return sorted(found.values(), key=lambda c: order[c["message_id"]])


# Notes written by earlier versions carried long boilerplate labels; shorten them in place.
LEGACY_LABELS = [
    (re.compile(r"^学生指出："), "你："),
    (re.compile(r"\nAI 随后承认："), "\nAI："),
    (re.compile(r"^AI 在后面自己更正："), "AI 更正："),
    (re.compile(r"^对话结束时还没弄懂："), ""),
    (re.compile(r"^这段对话里 ?\d+ ?次说没懂，最后一次："), ""),
    (re.compile(r"^小组里有人发现 AI 在这个知识点说错过，这条回答可能也有同样的问题："), "其他成员发现："),
]
LEGACY_LIKE = ("学生指出：%", "AI 在后面自己更正：%", "对话结束时还没弄懂：%", "这段对话里%次说没懂，最后一次：%", "小组里有人发现 AI%")


def shorten_legacy(text: str) -> str:
    for pattern, label in LEGACY_LABELS:
        text = pattern.sub(label, text, count=1)
    return text


def migrate_legacy_labels(db) -> int:
    """Rewrite old-style candidate suggestions and confirmed notes. Safe to run on every start."""
    changed = 0
    for table, key, column in (("mistake_candidate", "candidate_id", "suggestion"), ("annotation", "annotation_id", "content")):
        where = " OR ".join(f"{column} LIKE ?" for _ in LEGACY_LIKE)
        for row_id, text in db.execute(f"SELECT {key}, {column} FROM {table} WHERE {where}", LEGACY_LIKE).fetchall():
            new = shorten_legacy(text)
            if new != text:
                db.execute(f"UPDATE {table} SET {column}=? WHERE {key}=?", (new, row_id))
                changed += 1
    return changed


PATH = """SELECT m.message_id, m.speaker, m.content FROM active_chat_message m
          WHERE m.conversation_id=? ORDER BY m.path_order, m.seq_no"""


def scan(db, owner_id: int, conversation_ids: list[int] | None = None) -> dict[str, Any]:
    """Propose candidates for the owner's conversations. Idempotent: decided ones stay decided."""
    if conversation_ids is None:
        conversation_ids = [r[0] for r in db.execute(
            "SELECT conversation_id FROM conversation WHERE owner_id=? ORDER BY conversation_id", (owner_id,))]
    noted = {(r[0], r[1]) for r in db.execute(
        """SELECT a.message_id, a.annotation_type FROM annotation a JOIN message m USING(message_id)
           JOIN conversation c USING(conversation_id)
           WHERE a.author_id=? AND c.owner_id=a.author_id AND a.annotation_type IN ('QUESTION','CORRECTION')""",
        (owner_id,))}
    added = {"QUESTION": 0, "CORRECTION": 0}
    messages = 0
    for conversation_id in conversation_ids:
        path = [dict(r) for r in db.execute(PATH, (conversation_id,))]
        messages += len(path)
        for cand in detect(path):
            if (cand["message_id"], cand["annotation_type"]) in noted:
                continue
            cur = db.execute(
                """INSERT INTO mistake_candidate(owner_id,message_id,annotation_type,rule,evidence,suggestion)
                   VALUES(?,?,?,?,?,?) ON CONFLICT(owner_id,message_id,annotation_type) DO NOTHING""",
                (owner_id, cand["message_id"], cand["annotation_type"], cand["rule"], cand["evidence"], cand["suggestion"]))
            added[cand["annotation_type"]] += cur.rowcount
    return {"conversations": len(conversation_ids), "messages": messages,
            "added": sum(added.values()), "added_question": added["QUESTION"], "added_correction": added["CORRECTION"],
            **counts(db, owner_id)}


# A proposal whose message already carries the same kind of note is shown as handled, not pending.
OPEN_FILTER = """NOT EXISTS (SELECT 1 FROM annotation a WHERE a.message_id=mc.message_id
                 AND a.author_id=mc.owner_id AND a.annotation_type=mc.annotation_type)"""


def counts(db, owner_id: int) -> dict[str, Any]:
    row = db.execute(f"""SELECT
            SUM(status='PROPOSED' AND {OPEN_FILTER}) AS proposed,
            SUM(status='CONFIRMED') AS confirmed, SUM(status='REJECTED') AS rejected
        FROM mistake_candidate mc WHERE owner_id=?""", (owner_id,)).fetchone()
    proposed, confirmed, rejected = (row["proposed"] or 0, row["confirmed"] or 0, row["rejected"] or 0)
    decided = confirmed + rejected
    return {"proposed": proposed, "confirmed": confirmed, "rejected": rejected,
            "confirm_rate": round(confirmed / decided, 3) if decided else None}


LIST = f"""
SELECT mc.candidate_id, mc.annotation_type, mc.rule, mc.evidence, mc.suggestion, mc.status,
       mc.annotation_id, mc.detected_at, mc.decided_at,
       m.message_id, m.seq_no, m.speaker, substr(m.content, 1, 260) AS excerpt, length(m.content) AS length,
       c.conversation_id, c.title, co.course_id, co.course_name, kp.point_name, s.platform_name
FROM mistake_candidate mc
JOIN message m ON m.message_id = mc.message_id
JOIN conversation c ON c.conversation_id = m.conversation_id AND c.owner_id = mc.owner_id
JOIN course co ON co.course_id = c.course_id
JOIN conversation_source s ON s.source_id = c.source_id
LEFT JOIN effective_conversation_point ecp ON ecp.conversation_id = c.conversation_id
LEFT JOIN knowledge_point kp ON kp.point_id = ecp.point_id
WHERE mc.owner_id = ? AND mc.status = ? AND (mc.status != 'PROPOSED' OR {OPEN_FILTER})
"""

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class Confirm(BaseModel):
    content: Text | None = None


class ScanRequest(BaseModel):
    conversation_ids: list[int] | None = Field(None, max_length=5000)


def confirm(db, owner_id: int, candidate_id: int, content: str | None = None) -> dict[str, Any]:
    row = db.execute("SELECT * FROM mistake_candidate WHERE candidate_id=? AND owner_id=?",
                     (candidate_id, owner_id)).fetchone()
    if not row:
        raise HTTPException(404, "待确认的错题不存在")
    if row["status"] == "CONFIRMED":
        return {"candidate_id": candidate_id, "annotation_id": row["annotation_id"], "status": "CONFIRMED"}
    if row["status"] != "PROPOSED":
        raise HTTPException(409, "这条已标为不是错题，请先撤销")
    existing = db.execute("""SELECT annotation_id FROM annotation WHERE message_id=? AND author_id=? AND annotation_type=?
                             ORDER BY annotation_id LIMIT 1""", (row["message_id"], owner_id, row["annotation_type"])).fetchone()
    if existing and db.execute("SELECT 1 FROM mistake_candidate WHERE annotation_id=?", (existing[0],)).fetchone() is None:
        annotation_id = existing[0]
    else:
        annotation_id = db.execute(
            "INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,?,?,?) RETURNING annotation_id",
            (row["message_id"], owner_id, row["annotation_type"], content or row["suggestion"])).fetchone()[0]
    db.execute("""UPDATE mistake_candidate SET status='CONFIRMED', annotation_id=?, decided_at=CURRENT_TIMESTAMP
                  WHERE candidate_id=?""", (annotation_id, candidate_id))
    return {"candidate_id": candidate_id, "annotation_id": annotation_id, "status": "CONFIRMED"}


def create_router(sv: Any) -> APIRouter:
    router = APIRouter(prefix="/api/mistakes")
    owner = sv.DEMO_USER_ID

    @router.post("/scan")
    def run_scan(payload: ScanRequest | None = None) -> dict[str, Any]:
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            ids = payload.conversation_ids if payload else None
            if ids is not None:
                ids = [r[0] for r in db.execute(
                    f"SELECT conversation_id FROM conversation WHERE owner_id=? AND conversation_id IN ({','.join('?' * len(ids))})",
                    (owner, *ids))] if ids else []
            return scan(db, owner, ids)

    @router.get("/candidates")
    def candidates(status: Literal["PROPOSED", "CONFIRMED", "REJECTED"] = "PROPOSED",
                   kind: Literal["QUESTION", "CORRECTION"] | None = None, course_id: int | None = None,
                   limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        sql, args = LIST, [owner, status]
        if kind:
            sql += " AND mc.annotation_type = ?"
            args.append(kind)
        if course_id:
            sql += " AND c.course_id = ?"
            args.append(course_id)
        with sv.connect() as db:
            total = db.execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]
            rows = [dict(r) for r in db.execute(sql + " ORDER BY mc.annotation_type DESC, c.conversation_id, m.seq_no LIMIT ? OFFSET ?",
                                                (*args, limit, offset))]
            return {"total": total, "items": rows, **counts(db, owner)}

    @router.post("/candidates/{candidate_id}/confirm")
    def confirm_candidate(candidate_id: int, payload: Confirm | None = None) -> dict[str, Any]:
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            result = confirm(db, owner, candidate_id, payload.content if payload else None)
            return {**result, **counts(db, owner)}

    @router.post("/candidates/{candidate_id}/reject")
    def reject_candidate(candidate_id: int) -> dict[str, Any]:
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""UPDATE mistake_candidate SET status='REJECTED', decided_at=CURRENT_TIMESTAMP
                                    WHERE candidate_id=? AND owner_id=? AND status='PROPOSED'""", (candidate_id, owner)).rowcount
            if not changed and not db.execute("SELECT 1 FROM mistake_candidate WHERE candidate_id=? AND owner_id=? AND status='REJECTED'",
                                              (candidate_id, owner)).fetchone():
                raise HTTPException(409, "只有待确认的错题可以标为不是")
            return {"candidate_id": candidate_id, "status": "REJECTED", **counts(db, owner)}

    @router.post("/candidates/{candidate_id}/reopen")
    def reopen_candidate(candidate_id: int) -> dict[str, Any]:
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("""UPDATE mistake_candidate SET status='PROPOSED', decided_at=NULL
                                 WHERE candidate_id=? AND owner_id=? AND status='REJECTED'""", (candidate_id, owner)).rowcount:
                raise HTTPException(409, "只有标为不是的错题可以撤销")
            return {"candidate_id": candidate_id, "status": "PROPOSED", **counts(db, owner)}

    return router
