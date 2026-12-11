"""勘误回扫、派生影响和一键修订（个人库一侧）。

1. 回扫：拿小组确认的一条 AI 错误说法，在本机自己的 AI 回答里逐句比对，找出说了这句话的回答。
   比对不调用模型：把错误说法切成相邻两字，看某一句回答覆盖了其中多少；
   同时和正确说法比一次，并检查否定词，避免把“2PL 并不能防止死锁”这种纠正当成命中。
2. 影响范围：从命中的回答出发，沿 lineage_edge（全部来自已有外键）递归走到由它派生的批注、复习卡、专题夹，
   往上找到它是哪一批导入的。复习卡还会算出按这条错误答案答对过几次。
3. 修订：一个事务里给回答加 AI 答错批注，把受影响复习卡的答案后面写上正确说法、重新排期，
   专题夹和你的批注标记来源有误。每一处原值记在 erratum_fix_change，可以整体撤销。

发往小组的只有勘误本身（先过隐私规则）和回扫的数量，不发会话、原文或个人库编号。
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

import group_insights
import mistake_detect
import privacy
import study_share

SENTENCE_BAR = 0.6      # share of the claim's character pairs one sentence of the answer must contain
SAME_TOPIC_BAR = 0.45   # a lower bar when the answer is filed under the erratum's own knowledge point
# Negation words. 不过/不同/不少/不断/不仅/不但/不管/不论 are not negations.
NEGATION = re.compile(r"并不|不(?![过同少断仅但管论])|没有|没|无法|未必|并非")
FIX_PREFIX = "小组勘误："


def claim_grams(text: str) -> set[str]:
    return group_insights.grams(NEGATION.sub("", text))


def negations(text: str) -> int:
    return len(NEGATION.findall(text))


CLAUSE = re.compile(r"[，,；;：:]")
# Words that flip a claim. A sentence that has the opposite word and not the claim's own word says the reverse.
ANTONYMS = [("之前", "之后"), ("以前", "以后"), ("增加", "减少"), ("提高", "降低"), ("共享", "独立"), ("允许", "禁止"), ("保留", "去掉")]
# A sentence that calls something a mistake is discussing the claim, not making it.
REFUTE = re.compile(r"误解|误区|说法(?:是|有)?错|是错(?:的|误)|(?:并)?不(?:对|正确|成立|准确)|说错|更正|纠正")


def best_sentence(content: str, wrong: set[str], wrong_neg: int, wrong_text: str = "") -> tuple[float, str, str] | None:
    """The sentence of an answer that states the wrong claim: (coverage, sentence, sentence with its neighbours).

    Coverage and negation are measured on runs of one to three consecutive clauses, so a reason added after the
    claim ("……，因为释放锁之后不能再加锁") does not count against it. A run whose number of negations has the
    other parity ("不一定不会增加" against "一定不会增加") refutes the claim rather than stating it.
    """
    text = mistake_detect.MARKUP.sub("", mistake_detect.plain(content, 6000))
    sentences = [" ".join(p.group().split()) for p in mistake_detect.SENTENCE.finditer(text)]
    best: tuple[float, str, str] | None = None
    for i, sentence in enumerate(sentences):
        if len(sentence) < 4 or sentence.count("|") >= 2 or REFUTE.search(sentence):
            continue
        if any(a in wrong_text and b in sentence and a not in sentence or b in wrong_text and a in sentence and b not in sentence
               for a, b in ANTONYMS):
            continue
        clauses = [c for c in CLAUSE.split(sentence) if c.strip()]
        score = 0.0
        for start in range(len(clauses)):
            for end in range(start + 1, min(start + 3, len(clauses)) + 1):
                run = "，".join(clauses[start:end])
                if negations(run) % 2 == wrong_neg % 2:
                    score = max(score, len(wrong & claim_grams(run)) / len(wrong))
        if best and score <= best[0] or not score:
            continue
        context = " ".join(sentences[max(0, i - 1):i + 2])
        best = (score, sentence if len(sentence) <= 200 else sentence[:199] + "…", context[:600])
    return best


CONFIRM_PROMPT = """你在核对学生的 AI 学习记录。小组确认过一条 AI 常说错的话：
错误说法：{wrong}
正确说法：{right}

下面是若干段 AI 回答的摘录，每段有编号。判断每段摘录是否【肯定地】表达了上面的错误说法（意思相同即可，措辞不必一样）。
只是提到、否定、纠正或反问这个说法，都不算。

{items}

只输出 JSON：{{"results": [{{"id": 编号, "asserts": true 或 false}}]}}"""


def confirm(hits: list[dict[str, Any]], erratum: dict[str, Any], config: dict[str, Any]) -> None:
    """Optional second pass: ask the model whether each shortlisted excerpt really states the wrong claim.

    Only the excerpt (a few sentences, after the privacy rules) and the erratum are sent, never whole conversations.
    """
    import text2sql
    terms = privacy.load_local_terms()
    items = "\n\n".join(f"[{i}] {privacy.redact(h['context'], terms)[0]}" for i, h in enumerate(hits, 1))
    reply = text2sql._chat([{"role": "user", "content": CONFIRM_PROMPT.format(
        wrong=erratum["wrong_claim"], right=erratum["correct_claim"], items=items)}], config)
    verdict = {r.get("id"): bool(r.get("asserts")) for r in text2sql._extract_json(reply).get("results", [])}
    for i, h in enumerate(hits, 1):
        h["confirmed"] = verdict.get(i)


ANSWERS = """
SELECT m.message_id, m.seq_no, m.content, c.conversation_id, c.title, c.started_at, co.course_name, kp.point_name,
       EXISTS (SELECT 1 FROM annotation a WHERE a.message_id = m.message_id AND a.author_id = c.owner_id
               AND a.annotation_type = 'CORRECTION') AS flagged
FROM active_chat_message m
JOIN conversation c ON c.conversation_id = m.conversation_id
JOIN course co ON co.course_id = c.course_id
LEFT JOIN effective_conversation_point ecp ON ecp.conversation_id = c.conversation_id
LEFT JOIN knowledge_point kp ON kp.point_id = ecp.point_id
WHERE c.owner_id = ? AND m.speaker = 'assistant'
"""


def scan(db, owner: int, erratum: dict[str, Any], limit: int = 20) -> list[dict[str, Any]]:
    wrong = claim_grams(erratum["wrong_claim"])
    if len(wrong) < 3:
        return []
    wrong_neg = negations(erratum["wrong_claim"])
    topic = group_insights.topic_key(erratum["course"], erratum.get("point"))
    course = group_insights.fold(erratum["course"])
    hits, seen = [], set()
    for row in db.execute(ANSWERS, (owner,)):
        if row["message_id"] in seen or group_insights.fold(row["course_name"]) != course:
            continue
        same_topic = group_insights.topic_key(row["course_name"], row["point_name"]) == topic
        found = best_sentence(row["content"], wrong, wrong_neg, erratum["wrong_claim"])
        if not found or found[0] < (SAME_TOPIC_BAR if same_topic else SENTENCE_BAR):
            continue
        seen.add(row["message_id"])
        hits.append({"message_id": row["message_id"], "conversation_id": row["conversation_id"], "seq_no": row["seq_no"],
                     "title": row["title"], "started_at": row["started_at"], "point": row["point_name"],
                     "excerpt": found[1], "context": found[2], "score": round(found[0], 2),
                     "flagged": bool(row["flagged"]), "confirmed": None})
    hits.sort(key=lambda h: (-h["score"], h["started_at"] or ""))
    return hits[:limit]


DOWNSTREAM = """
WITH RECURSIVE walk(node_type, node_id, depth) AS (
    SELECT 'message', ?, 0
    UNION
    SELECT e.dst_type, e.dst_id, w.depth + 1
    FROM walk w JOIN lineage_edge e ON e.src_type = w.node_type AND e.src_id = w.node_id
    WHERE w.depth < 6
)
SELECT node_type, node_id, MIN(depth) AS depth FROM walk WHERE depth > 0 GROUP BY node_type, node_id
"""


def lineage(db, owner: int, message_id: int) -> dict[str, Any]:
    """Where an answer came from and everything in the library derived from it."""
    head = db.execute("""SELECT m.message_id, m.seq_no, m.created_at, c.conversation_id, c.title, c.started_at, co.course_name,
                                COALESCE(cs.is_favorite, 0) AS favorite
                         FROM message m JOIN conversation c USING(conversation_id) JOIN course co USING(course_id)
                         LEFT JOIN conversation_state cs ON cs.conversation_id = c.conversation_id AND cs.owner_id = c.owner_id
                         WHERE m.message_id = ? AND c.owner_id = ?""", (message_id, owner)).fetchone()
    if not head:
        raise HTTPException(404, "这条 AI 回答不在你的库里")
    batch = db.execute("""SELECT b.batch_id, b.label, b.created_at, i.file_name FROM message_origin o
                          JOIN import_item i USING(item_id) JOIN import_batch b USING(batch_id)
                          WHERE o.message_id = ? AND b.owner_id = ? ORDER BY b.created_at LIMIT 1""",
                       (message_id, owner)).fetchone()
    if not batch:   # Restored and older imports link the conversation, not each message.
        batch = db.execute("""SELECT b.batch_id, b.label, b.created_at, i.file_name FROM import_item i JOIN import_batch b USING(batch_id)
                              WHERE i.conversation_id = ? AND b.owner_id = ? ORDER BY b.created_at LIMIT 1""",
                           (head["conversation_id"], owner)).fetchone()
    nodes = [dict(r) for r in db.execute(DOWNSTREAM, (message_id,))]
    ids = {t: [n["node_id"] for n in nodes if n["node_type"] == t] for t in ("annotation", "review_card", "topic_folder")}

    def fetch(sql: str, key: str) -> list[dict[str, Any]]:
        if not ids[key]:
            return []
        return [dict(r) for r in db.execute(sql.format(",".join("?" * len(ids[key]))), (*ids[key], owner))]

    notes = fetch("""SELECT annotation_id, annotation_type, content, is_resolved, created_at FROM annotation
                     WHERE annotation_id IN ({}) AND author_id = ? ORDER BY created_at""", "annotation")
    cards = fetch("""SELECT r.review_card_id, r.question, r.answer, r.status, r.review_count, r.due_at, r.last_reviewed_at,
                            (SELECT COUNT(*) FROM review_log l WHERE l.review_card_id = r.review_card_id AND l.grade = 'correct') AS correct,
                            (SELECT COUNT(*) FROM review_log l WHERE l.review_card_id = r.review_card_id) AS reviews,
                            (SELECT MIN(l.reviewed_at) FROM review_log l WHERE l.review_card_id = r.review_card_id) AS first_reviewed_at
                     FROM review_card r WHERE r.review_card_id IN ({}) AND r.owner_id = ? ORDER BY r.review_card_id""", "review_card")
    folders = fetch("""SELECT folder_id, name FROM topic_folder WHERE folder_id IN ({}) AND owner_id = ? ORDER BY name""", "topic_folder")
    fix = db.execute("""SELECT fix_id, erratum_key, applied_at FROM erratum_fix
                        WHERE owner_id = ? AND message_id = ? AND undone_at IS NULL ORDER BY fix_id DESC LIMIT 1""",
                     (owner, message_id)).fetchone()
    return {"message": dict(head), "batch": dict(batch) if batch else None,
            "notes": [n for n in notes if not n["content"].startswith(FIX_PREFIX)],
            "cards": cards, "folders": folders, "fix": dict(fix) if fix else None,
            "counts": {"notes": sum(not n["content"].startswith(FIX_PREFIX) for n in notes), "cards": len(cards),
                       "folders": len(folders), "correct_reviews": sum(c["correct"] for c in cards)}}


def apply_fix(db, sv, owner: int, erratum: dict[str, Any], message_id: int) -> dict[str, Any]:
    """One transaction: mark the answer, rewrite and reschedule its cards, flag notes and folders; keep the old values."""
    graph = lineage(db, owner, message_id)
    if graph["fix"] and graph["fix"]["erratum_key"] == erratum["erratum_key"]:
        raise HTTPException(409, "这条回答已按这条勘误修订过")
    fix_id = db.execute("""INSERT INTO erratum_fix(owner_id, erratum_key, message_id, wrong_claim, correct_claim)
                           VALUES(?,?,?,?,?) RETURNING fix_id""",
                        (owner, erratum["erratum_key"], message_id, erratum["wrong_claim"], erratum["correct_claim"])).fetchone()[0]
    note = f"{FIX_PREFIX}AI 说「{erratum['wrong_claim']}」，不对。正确：{erratum['correct_claim']}"
    if erratum.get("basis"):
        note += f"（依据：{erratum['basis']}）"
    annotation_id = db.execute("""INSERT INTO annotation(message_id, author_id, annotation_type, content) VALUES(?,?,'CORRECTION',?)
                                  RETURNING annotation_id""", (message_id, owner, note)).fetchone()[0]
    changes = [(fix_id, "annotation", annotation_id, "added", None)]
    for card in graph["cards"]:
        if card["status"] == "COMPLETED":
            continue
        before = {k: card[k] for k in ("answer", "status", "due_at", "review_count")}
        before["interval_days"], before["ease_factor"] = db.execute(
            "SELECT interval_days, ease_factor FROM review_card WHERE review_card_id = ?", (card["review_card_id"],)).fetchone()
        answer = card["answer"].rstrip() + f"\n\n〔{FIX_PREFIX.rstrip('：')}〕不是「{erratum['wrong_claim']}」。正确：{erratum['correct_claim']}"
        # Remembered the wrong version: learn it again from the start.
        db.execute("""UPDATE review_card SET answer = ?, status = 'ACTIVE', due_at = datetime('now'), interval_days = 1, review_count = 0
                      WHERE review_card_id = ? AND owner_id = ?""", (answer, card["review_card_id"], owner))
        changes.append((fix_id, "review_card", card["review_card_id"], "rewritten", json.dumps(before, ensure_ascii=False)))
    for n in graph["notes"]:
        changes.append((fix_id, "annotation", n["annotation_id"], "flagged", None))
    for f in graph["folders"]:
        changes.append((fix_id, "topic_folder", f["folder_id"], "flagged", None))
    db.executemany("INSERT INTO erratum_fix_change(fix_id, object_type, object_id, action, before_json) VALUES(?,?,?,?,?)", changes)
    db.execute("""INSERT INTO audit_log(actor_id, operation, table_name, record_id, after_data) VALUES(?,?,?,?,?)""",
               (owner, "ERRATUM_FIX", "erratum_fix", fix_id,
                json.dumps({"message_id": message_id, "erratum_key": erratum["erratum_key"],
                            "cards": len(changes) - 1 - len(graph["notes"]) - len(graph["folders"])}, ensure_ascii=False)))
    return {"fix_id": fix_id, "annotation_id": annotation_id,
            "cards": sum(c[1] == "review_card" for c in changes), "notes": len(graph["notes"]), "folders": len(graph["folders"])}


def undo_fix(db, owner: int, fix_id: int) -> dict[str, Any]:
    fix = db.execute("SELECT * FROM erratum_fix WHERE fix_id = ? AND owner_id = ?", (fix_id, owner)).fetchone()
    if not fix:
        raise HTTPException(404, "修订记录不存在")
    if fix["undone_at"]:
        raise HTTPException(409, "这次修订已撤销")
    restored = 0
    for change in db.execute("SELECT * FROM erratum_fix_change WHERE fix_id = ?", (fix_id,)).fetchall():
        if change["object_type"] == "annotation" and change["action"] == "added":
            db.execute("DELETE FROM annotation WHERE annotation_id = ? AND author_id = ?", (change["object_id"], owner))
        elif change["object_type"] == "review_card" and change["before_json"]:
            b = json.loads(change["before_json"])
            # Reviews done after the fix stay in review_log; only the card's own fields go back.
            db.execute("""UPDATE review_card SET answer = ?, status = ?, due_at = ?, review_count = ?, interval_days = ?, ease_factor = ?
                          WHERE review_card_id = ? AND owner_id = ?""",
                       (b["answer"], b["status"], b["due_at"], b["review_count"], b["interval_days"], b["ease_factor"],
                        change["object_id"], owner))
            restored += 1
    db.execute("UPDATE erratum_fix SET undone_at = CURRENT_TIMESTAMP WHERE fix_id = ?", (fix_id,))
    db.execute("INSERT INTO audit_log(actor_id, operation, table_name, record_id) VALUES(?,?,?,?)",
               (owner, "ERRATUM_UNDO", "erratum_fix", fix_id))
    return {"fix_id": fix_id, "undone": True, "cards": restored}


class ErratumDraft(BaseModel):
    course: str = Field(min_length=1, max_length=60)
    point: str | None = Field(None, max_length=60)
    wrong_claim: str = Field(min_length=4, max_length=200)
    correct_claim: str = Field(min_length=4, max_length=400)
    basis: str | None = Field(None, max_length=200)
    membership_key: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class VoteIn(BaseModel):
    verdict: Literal["agree", "dispute"]
    membership_key: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class FixIn(BaseModel):
    message_ids: list[int] = Field(min_length=1, max_length=50)
    report: bool = True
    membership_key: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


def create_router(sv: Any) -> APIRouter:
    router = APIRouter(prefix="/api/study/groups/{mid}/errata")
    owner = sv.DEMO_USER_ID

    def membership(mid: int, expected: str | None) -> dict[str, Any]:
        with sv.connect() as db:
            row = db.execute("SELECT * FROM local_group_membership WHERE membership_id=? AND owner_id=? AND server=?",
                             (mid, owner, study_share.group_url())).fetchone()
        if not row:
            raise HTTPException(404, "你不是这个小组的成员")
        if expected and study_share.membership_identity(row) != expected:
            raise HTTPException(409, {"code": "GROUP_CHANGED", "message": "小组成员身份已变化，请刷新后重试"})
        return dict(row)

    def group_path(group: dict[str, Any], suffix: str = "") -> str:
        return f"/groups/{group['group_id']}/errata{suffix}"

    def find(group: dict[str, Any], key: str) -> dict[str, Any]:
        items = study_share.group_request(group_path(group), token=group["member_token"])["items"]
        item = next((e for e in items if e["erratum_key"] == key), None)
        if not item:
            raise HTTPException(404, "勘误已撤回或不在这个小组")
        return item

    def local_state(items: list[dict[str, Any]]) -> None:
        with sv.connect() as db:
            for item in items:
                item["fixed_here"] = db.execute("""SELECT COUNT(*) FROM erratum_fix WHERE owner_id=? AND erratum_key=?
                                                   AND undone_at IS NULL""", (owner, item["erratum_key"])).fetchone()[0]

    @router.get("")
    def list_errata(mid: int, membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        group = membership(mid, membership_key)
        data = study_share.group_request(group_path(group), token=group["member_token"])
        local_state(data["items"])
        return {**data, "group": group["name"], "alias": group["alias"]}

    @router.post("")
    def submit(mid: int, payload: ErratumDraft) -> dict[str, Any]:
        group = membership(mid, payload.membership_key)
        terms = privacy.load_local_terms()
        body, hidden = {}, []
        for field in ("course", "point", "wrong_claim", "correct_claim", "basis"):
            value = getattr(payload, field)
            if value and field not in ("course", "point"):
                value, kinds = privacy.redact(" ".join(value.split()), terms)
                hidden += kinds
            body[field] = value
        result = study_share.group_request(group_path(group), body, group["member_token"])
        return {**result, "hidden": sorted(set(hidden))}

    @router.post("/{key}/vote")
    def vote(mid: int, key: str, payload: VoteIn) -> dict[str, Any]:
        group = membership(mid, payload.membership_key)
        return study_share.group_request(group_path(group, f"/{key}/vote"), {"verdict": payload.verdict}, group["member_token"])

    @router.post("/{key}/withdraw")
    def withdraw(mid: int, key: str, membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        group = membership(mid, membership_key)
        return study_share.group_request(group_path(group, f"/{key}/withdraw"), {}, group["member_token"])

    @router.get("/{key}/scan")
    def run_scan(mid: int, key: str, report: bool = True, verify: bool = False,
                 membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        group = membership(mid, membership_key)
        erratum = find(group, key)
        with sv.connect() as db:
            hits = scan(db, owner, erratum)
        verified = False
        if verify and hits:
            import text2sql
            config = text2sql.llm_config()
            if not config["api_key"]:
                raise HTTPException(503, "没有配置大模型密钥，无法核对；可以先按规则结果逐条查看")
            try:
                confirm(hits, erratum, config)
            except (OSError, ValueError, KeyError) as exc:
                raise HTTPException(502, "核对失败，请稍后重试") from exc
            verified = True
        with sv.connect() as db:
            for hit in hits:
                hit["lineage"] = lineage(db, owner, hit["message_id"])
        kept = [h for h in hits if h["confirmed"] is not False]
        counts = {"answers": len(kept), "notes": sum(h["lineage"]["counts"]["notes"] for h in kept),
                  "cards": sum(h["lineage"]["counts"]["cards"] for h in kept),
                  "folders": sum(h["lineage"]["counts"]["folders"] for h in kept),
                  "correct_reviews": sum(h["lineage"]["counts"]["correct_reviews"] for h in kept)}
        fixed = bool(kept) and all(h["lineage"]["fix"] for h in kept)
        if report and erratum["status"] == "confirmed":
            study_share.group_request(group_path(group, f"/{key}/report"),
                                      {"answers": counts["answers"], "notes": counts["notes"], "cards": counts["cards"], "fixed": fixed},
                                      group["member_token"])
        return {"erratum": erratum, "items": hits, "counts": counts, "fixed": fixed, "verified": verified}

    @router.post("/{key}/fix")
    def fix(mid: int, key: str, payload: FixIn) -> dict[str, Any]:
        group = membership(mid, payload.membership_key)
        erratum = find(group, key)
        if erratum["status"] != "confirmed":
            raise HTTPException(409, "勘误还没有确认，确认后才能修订")
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            hits = {h["message_id"] for h in scan(db, owner, erratum, limit=200)}
            stray = [m for m in payload.message_ids if m not in hits]
            if stray:
                raise HTTPException(409, "所选回答和勘误对不上，请重新回扫")
            done = [apply_fix(db, sv, owner, erratum, m) for m in payload.message_ids]
            fixed = [r[0] for r in db.execute("SELECT message_id FROM erratum_fix WHERE owner_id=? AND erratum_key=? AND undone_at IS NULL",
                                              (owner, key))]
            graphs = [lineage(db, owner, m) for m in fixed]
        counts = {"answers": len(fixed), "notes": sum(g["counts"]["notes"] for g in graphs),
                  "cards": sum(g["counts"]["cards"] for g in graphs)}
        if payload.report:
            study_share.group_request(group_path(group, f"/{key}/report"), {**counts, "fixed": True}, group["member_token"])
        return {"items": done, "counts": counts}

    @router.post("/fixes/{fix_id}/undo")
    def undo(mid: int, fix_id: int, membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        membership(mid, membership_key)
        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return undo_fix(db, owner, fix_id)

    @router.get("/brief")
    def brief(mid: int, days: int = Query(7, ge=1, le=120), course: str = Query("", max_length=60),
              membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        group = membership(mid, membership_key)
        query = study_share.parse.urlencode({"days": days, "course": course})
        return study_share.group_request(f"/groups/{group['group_id']}/brief?{query}", token=group["member_token"])

    @router.get("/brief/report")
    def brief_report(mid: int, days: int = Query(7, ge=1, le=120), course: str = Query("", max_length=60),
                     membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")):
        from fastapi.responses import Response
        group = membership(mid, membership_key)
        query = study_share.parse.urlencode({"days": days, "course": course})
        data = study_share.group_request(f"/groups/{group['group_id']}/brief/report?{query}", token=group["member_token"])
        return Response(data["markdown"], media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename={data['filename']}"})

    return router
