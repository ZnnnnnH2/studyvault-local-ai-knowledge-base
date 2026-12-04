"""把自己的错题本同步到小组，读取小组的共性问题汇总。

同步的单位是错题本里的一条错题（疑问、AI 答错、答错过的卡），只发这些字段：
课程名、知识点名、类型、一句话内容、是否已弄懂，以及一个不透明编号。
不发会话标题、原消息、个人库里的编号。一句话内容在本机先过隐私规则：
凭据、姓名、学号、邮箱、手机号、身份证号一律隐去；也可以选“只同步数量”，内容留空。

预览和同步分两步：预览返回将要发送的全部条目和一个回执；同步时个人库重新生成同一份列表，
回执对不上（错题本在这期间变了）就要求重新预览。每次同步是整体对齐：
小组里这名成员的条目会变成这次发送的列表，弄懂了的条目状态随之更新，删掉的也会移除。
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

import errorbook
import group_insights
import mistake_detect
import study_share

KIND_LABEL = {"question": "疑问", "correction": "AI 答错", "card": "常错卡"}


RECHECK_BAR = 0.3   # share of the finding's character pairs that must reappear in my AI answer


class RecheckFlag(BaseModel):
    message_id: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=400)
    members: int = Field(ge=1, le=500)
    membership_key: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


def closest_sentence(content: str, phrasings: list[set[str]], limit: int = 180) -> str:
    """The sentence of my AI answer that says most of what the group flagged: that is what the student should check."""
    text = mistake_detect.MARKUP.sub("", mistake_detect.plain(content, 4000))
    best, best_score = "", -1.0
    for piece in mistake_detect.SENTENCE.finditer(text):
        sentence = " ".join(piece.group().split())
        g = group_insights.grams(sentence)
        if len(g) < 4 or sentence.count("|") >= 2:      # markdown table rows are not claims
            continue
        score = max(len(p & g) / (len(p) * len(g)) ** .5 for p in phrasings)
        if score > best_score:
            best, best_score = sentence, score
    best = best or " ".join(text.split())
    return best if len(best) <= limit else best[:limit - 1] + "…"


def recheck_matches(db, owner: int, findings: list[dict[str, Any]], per_finding: int = 2) -> tuple[list[dict[str, Any]], int]:
    """Look for the group's AI errors in my own answers on the same knowledge point."""
    rows = [dict(r) for r in db.execute("""
        SELECT m.message_id, m.seq_no, m.content, c.conversation_id, c.title, co.course_name, kp.point_name
        FROM active_chat_message m
        JOIN conversation c ON c.conversation_id = m.conversation_id
        JOIN course co ON co.course_id = c.course_id
        LEFT JOIN effective_conversation_point ecp ON ecp.conversation_id = c.conversation_id
        LEFT JOIN knowledge_point kp ON kp.point_id = ecp.point_id
        WHERE c.owner_id = ? AND m.speaker = 'assistant'
          AND NOT EXISTS (SELECT 1 FROM annotation a WHERE a.message_id = m.message_id AND a.author_id = c.owner_id
                          AND a.annotation_type = 'CORRECTION')
          AND NOT EXISTS (SELECT 1 FROM mistake_candidate mc WHERE mc.message_id = m.message_id AND mc.owner_id = c.owner_id
                          AND mc.annotation_type = 'CORRECTION')""", (owner,))]
    by_topic: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        row["grams"] = group_insights.grams(mistake_detect.plain(row["content"], 2000))
        by_topic.setdefault(group_insights.topic_key(row["course_name"], row["point_name"]), []).append(row)
    out = []
    for finding in findings:
        # Each phrasing is scored on its own, so one long note does not dilute a short, precise one.
        phrasings = [g for g in (group_insights.grams(t) for t in [finding["text"], *finding.get("variants", [])]) if len(g) >= 4]
        if not phrasings:
            continue
        scored = []
        for row in by_topic.get(group_insights.topic_key(finding["course"], finding["point"]), []):
            score = max(len(g & row["grams"]) / len(g) for g in phrasings)
            if score >= RECHECK_BAR:
                scored.append((score, row))
        scored.sort(key=lambda p: -p[0])
        # Keep only answers close to the best one: the rest of the topic merely shares its vocabulary.
        scored = [p for p in scored if p[0] >= scored[0][0] * 0.8] if scored else []
        matches = [{"message_id": r["message_id"], "conversation_id": r["conversation_id"], "seq_no": r["seq_no"],
                    "title": r["title"], "excerpt": closest_sentence(r["content"], phrasings), "score": round(score, 2)}
                   for score, r in scored[:per_finding]]
        if matches:
            out.append({**{k: finding[k] for k in ("text", "members", "open_members", "course", "point")}, "matches": matches})
    return out, len(rows)


class SyncRequest(BaseModel):
    mode: Literal["text", "count"] = "text"
    exclude: list[str] = Field(default_factory=list, max_length=3000)
    receipt: str = Field(pattern=r"^[0-9a-f]{64}$")
    membership_key: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


def redact(text: str, scrub) -> tuple[str, list[str]]:
    """Hide credentials and personal identifiers; report which kinds were hidden."""
    labels: list[str] = []
    cleaned = scrub(text)
    if cleaned != text:
        labels.append("凭据")
    scan = cleaned.translate(study_share.PRIVACY_FOLD)
    spans: list[tuple[int, int, str]] = []
    for label, pattern in study_share.PRIVACY_PATTERNS:
        for match in pattern.finditer(scan):
            start, end = match.span(1)
            if not any(a < end and start < b for a, b, _ in spans):
                spans.append((start, end, label))
    for start, end, label in sorted(spans, reverse=True):
        cleaned = cleaned[:start] + f"〔{label}已隐去〕" + cleaned[end:]
        labels.append(label)
    return cleaned, sorted(set(labels), key=labels.index)


def outgoing(db, sv, owner: int, membership: dict[str, Any], mode: str) -> list[dict[str, Any]]:
    secret = db.execute("SELECT secret FROM group_client_identity WHERE owner_id=?", (owner,)).fetchone()
    if not secret:
        raise HTTPException(409, "当前个人库还没有小组身份，请先创建或加入小组")
    items = []
    for row in errorbook.collect_items(db, owner):
        # Opaque, stable per group: the group can match a re-sync but learns nothing about local IDs.
        seed = json.dumps(["issue", membership["server"], membership["group_id"], row["kind"], row["id"], row["point_id"]])
        key = hmac.new(bytes.fromhex(secret[0]), seed.encode(), hashlib.sha256).hexdigest()[:32]
        content, hidden = redact(" ".join(row["content"].split())[:400], sv.redact_sensitive) if mode == "text" else (None, [])
        items.append({"issue_key": key, "kind": row["kind"], "course": row["course_name"][:60],
                      "point": (row["point_name"] or None) and row["point_name"][:60],
                      "content": content[:400] if content else None, "resolved": row["is_resolved"], "hidden": hidden})
    items.sort(key=lambda i: (i["course"], i["point"] or "", i["kind"], i["issue_key"]))
    return items


def receipt(items: list[dict[str, Any]], membership: dict[str, Any], mode: str) -> str:
    body = json.dumps([study_share.membership_identity(membership), mode, items], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def create_router(sv: Any) -> APIRouter:
    router = APIRouter(prefix="/api/study/groups/{mid}/issues")
    owner = sv.DEMO_USER_ID

    def membership(db, mid: int, expected: str | None) -> dict[str, Any]:
        row = db.execute("SELECT * FROM local_group_membership WHERE membership_id=? AND owner_id=? AND server=?",
                         (mid, owner, study_share.group_url())).fetchone()
        if not row:
            raise HTTPException(404, "当前个人库未加入该小组")
        if expected and study_share.membership_identity(row) != expected:
            raise HTTPException(409, {"code": "GROUP_CHANGED", "message": "当前个人库的小组成员关系已改变，请刷新并核对目标小组。"})
        return dict(row)

    @router.get("/preview")
    def preview(mid: int, mode: Literal["text", "count"] = "text",
                membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
            items = outgoing(db, sv, owner, group, mode)
        kinds = {k: sum(i["kind"] == k for i in items) for k in KIND_LABEL}
        return {"group": group["name"], "alias": group["alias"], "mode": mode, "items": items,
                "counts": {**kinds, "total": len(items), "open": sum(not i["resolved"] for i in items),
                           "hidden": sum(bool(i["hidden"]) for i in items)},
                "receipt": receipt(items, group, mode)}

    @router.post("/sync")
    def sync(mid: int, payload: SyncRequest) -> dict[str, Any]:
        with sv.connect() as db:
            group = membership(db, mid, payload.membership_key)
            items = outgoing(db, sv, owner, group, payload.mode)
        if receipt(items, group, payload.mode) != payload.receipt:
            raise HTTPException(409, {"code": "ISSUES_CHANGED", "message": "错题本在预览之后有变化，请重新预览再同步。"})
        skip = set(payload.exclude)
        chosen = [{k: v for k, v in i.items() if k != "hidden"} for i in items if i["issue_key"] not in skip]
        result = study_share.group_request(f"/groups/{group['group_id']}/issues/sync", {"items": chosen},
                                           group["member_token"])
        return {**result, "sent": len(chosen), "skipped": len(items) - len(chosen)}

    @router.get("/summary")
    def summary(mid: int, course: str = Query("", max_length=60),
                membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        query = "?course=" + study_share.parse.quote(course) if course else ""
        data = study_share.group_request(f"/groups/{group['group_id']}/issues/summary{query}", token=group["member_token"])
        return {**data, "group": group["name"], "alias": group["alias"]}

    @router.get("/recheck")
    def recheck(mid: int, membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        """AI errors other members found, matched against my own unflagged answers on the same point."""
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        data = study_share.group_request(f"/groups/{group['group_id']}/issues/summary", token=group["member_token"])
        findings = [{**c, "course": t["course"], "point": t["point"]} for t in data["topics"] for c in t["clusters"]
                    if c["family"] == "correction" and not c["mine"]]
        with sv.connect() as db:
            matches, checked = recheck_matches(db, owner, findings)
        return {"findings": len(findings), "checked_answers": checked, "items": matches}

    @router.post("/recheck/flag")
    def flag(mid: int, payload: RecheckFlag) -> dict[str, Any]:
        with sv.connect() as db:
            membership(db, mid, payload.membership_key)
            db.execute("BEGIN IMMEDIATE")
            ok = db.execute("""SELECT 1 FROM message m JOIN conversation c USING(conversation_id)
                               WHERE m.message_id=? AND c.owner_id=? AND m.speaker='assistant'""", (payload.message_id, owner)).fetchone()
            if not ok:
                raise HTTPException(404, "这条 AI 回答不在当前个人库")
            text = " ".join(payload.text.split())
            db.execute("""INSERT INTO mistake_candidate(owner_id,message_id,annotation_type,rule,evidence,suggestion)
                          VALUES(?,?,'CORRECTION','group_recheck',?,?) ON CONFLICT(owner_id,message_id,annotation_type) DO NOTHING""",
                       (owner, payload.message_id, f"小组里 {payload.members} 人发现过：{text}"[:400],
                        f"小组里有人发现 AI 在这个知识点说错过，这条回答可能也有同样的问题：{text}"[:600]))
            row = db.execute("SELECT candidate_id,status FROM mistake_candidate WHERE owner_id=? AND message_id=? AND annotation_type='CORRECTION'",
                             (owner, payload.message_id)).fetchone()
            return {**dict(row), **mistake_detect.counts(db, owner)}

    @router.get("/report")
    def report(mid: int, course: str = Query("", max_length=60),
               membership_key: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")) -> Response:
        with sv.connect() as db:
            group = membership(db, mid, membership_key)
        query = "?course=" + study_share.parse.quote(course) if course else ""
        data = study_share.group_request(f"/groups/{group['group_id']}/issues/report{query}", token=group["member_token"])
        return Response(data["markdown"], media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename={data['filename']}"})

    return router
