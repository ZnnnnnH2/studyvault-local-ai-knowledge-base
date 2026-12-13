"""STEP 5 模型的三处用法：导入后抽关键词和疑点，助教把多人误答整理成勘误草稿，学生端侧栏计数。

- 学生端发给模型前先走 privacy.redact；勘误草稿只发送已同步到小组的那一句记录。
- 没配密钥或调用失败时退回本机规则。
- 模型的结果只进待确认：疑点写 mistake_candidate (PROPOSED)，知识点写 conversation_point (PROPOSED)，
  勘误草稿填进表单，由助教改完再提交。
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import group_insights
import mistake_detect
import privacy
import selfcheck
import study_share
import text2sql
from vocabulary import ensure_point, find_point

NOISE_TERMS = [
    "你好", "请问", "请问一下", "谢谢", "感谢", "好的", "明白了", "收到", "帮我看看",
    "再问一下", "能不能", "可以吗", "哈哈", "不好意思", "麻烦", "顺便问下", "老师好",
    "写得很好", "总结一下", "继续", "展开说说", "换个说法",
]

DOMAIN_HINTS = [
    "SQL", "SQL-92", "InnoDB", "MySQL", "MVCC", "ACID", "2PL", "BCNF", "3NF", "2NF", "1NF",
    "WAL", "UNDO", "REDO", "B+树", "B+ 树", "索引", "最左前缀", "复合索引", "聚簇索引",
    "事务", "隔离级别", "可重复读", "可串行化", "读已提交", "脏读", "不可重复读", "幻读",
    "死锁", "等待图", "两阶段锁", "封锁", "外键", "主键", "唯一键", "范式", "函数依赖",
    "无损连接", "保持函数依赖", "关系代数", "除运算", "自然连接", "外连接", "子查询",
    "NOT IN", "NOT EXISTS", "NULL", "UNKNOWN", "视图", "触发器", "存储过程", "事务日志",
    "检查点", "查询优化", "执行计划", "选择率", "连接顺序", "哈希连接", "归并连接",
]

IMPORT_ANALYZE_PROMPT = """下面是已脱敏的课程学习对话。逐段给出：
1. kept_keywords：3-6 个课程关键词；filtered_noise：对话里的寒暄和没有内容的词。
2. course、point：从下方目录里选最匹配的课程和知识点，尽量用已有名称。
3. findings：AI 回答和教材或标准不符的位置（type="CORRECTION"），以及对话结束时提问的人还没弄懂的位置（type="QUESTION"）；没有就给空数组。每条写 seq_no、原因 reason、存进笔记的一句话 suggestion。

可选课程与已有知识点：
{catalog}

待分析对话：
{conversations}

只输出 JSON，不要别的内容：
{{
  "items": [
    {{
      "conversation_id": 1,
      "course": "数据库系统概论",
      "point": "事务与并发",
      "kept_keywords": ["可重复读", "幻读", "SQL-92"],
      "filtered_noise": ["请问一下", "谢谢"],
      "findings": [
        {{
          "type": "CORRECTION",
          "seq_no": 2,
          "reason": "把 MySQL InnoDB 避免幻读的做法说成了 SQL 标准",
          "suggestion": "SQL 标准中可重复读允许幻读，避免幻读是 MySQL InnoDB 的实现。"
        }}
      ]
    }}
  ]
}}"""


ERRATUM_DRAFT_PROMPT = """学习小组里有 {members} 名同学在错题本里记下了同一处 AI 回答错误。下面是同步到小组的记录，没有聊天原文。

课程：{course}
知识点：{point}
记录：
{text}

整理成一条勘误。只输出 JSON，不要别的内容：
{{"wrong_claim": "AI 的错误说法，尽量用记录里的原话，200 字以内",
  "correct_claim": "按教材的正确说法，一两句，400 字以内",
  "basis": "教材章节或标准条款，拿不准就留空字符串"}}"""


def _local_keywords(text: str, point_name: str | None = None) -> tuple[list[str], list[str]]:
    """Deterministic keyword extraction & conversational noise filtering."""
    lower = text.lower()
    kept: list[str] = []
    if point_name and point_name not in kept:
        kept.append(point_name)
    for term in DOMAIN_HINTS:
        if term.lower() in lower and term not in kept:
            kept.append(term)
        if len(kept) >= 6:
            break
    if len(kept) < 3:
        for token in re.findall(r"[A-Za-z][A-Za-z0-9_+.-]{1,18}|[\u4e00-\u9fff]{2,6}", text):
            if token in NOISE_TERMS or token in kept:
                continue
            if len(token) >= 2 and token not in {"可以", "什么", "为什么", "怎么", "一个", "这个", "那个", "一下", "如果", "因为", "所以", "就是", "不是", "没有"}:
                kept.append(token)
            if len(kept) >= 5:
                break
    noise = [n for n in NOISE_TERMS if n in text][:5]
    return kept[:6], noise


def _rule_wrong_claim(text: str) -> str:
    """Take the AI's claim out of a synced one-line record such as 「AI 说「…」，不对…」."""
    raw = group_insights.TEMPLATE.sub("", text or "").strip()
    raw = re.sub(r"^AI (?:说|误答)「?", "", raw)
    return re.split(r"」|，不对|；正确|\n", raw)[0].strip()[:200]


class ImportAnalyzeIn(BaseModel):
    conversation_ids: list[int] | None = Field(None, max_length=20)
    limit: int = Field(5, ge=1, le=10)
    apply_candidates: bool = True
    use_llm: bool = True


class ErratumDraftIn(BaseModel):
    course: str = Field(..., min_length=1, max_length=60)
    point: str | None = Field(None, max_length=60)
    text: str = Field(..., min_length=1, max_length=400)
    members: int = Field(1, ge=1, le=1000)
    use_llm: bool = True
    membership_key: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


def create_router(sv: Any) -> APIRouter:
    router = APIRouter()
    owner = sv.DEMO_USER_ID

    def catalog(db) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for row in db.execute(
            "SELECT co.course_name, kp.point_name FROM course co "
            "LEFT JOIN knowledge_point kp ON kp.course_id = co.course_id ORDER BY co.course_id, kp.point_id"
        ):
            result.setdefault(row[0], [])
            if row[1]:
                result[row[0]].append(row[1])
        return result

    @router.get("/api/workbench")
    def workbench() -> dict[str, Any]:
        """Lightweight metrics for the student 4-step workflow rail and portal header."""
        with sv.connect() as db:
            convs = db.execute("SELECT COUNT(*) FROM conversation WHERE owner_id=?", (owner,)).fetchone()[0]
            cand = mistake_detect.counts(db, owner)
            open_mistakes = db.execute(
                """SELECT COUNT(*) FROM annotation a JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
                   WHERE a.author_id=? AND c.owner_id=? AND a.annotation_type IN ('QUESTION','CORRECTION') AND a.is_resolved=0""",
                (owner, owner),
            ).fetchone()[0]
            due_cards = db.execute(
                "SELECT COUNT(*) FROM review_card WHERE owner_id=? AND status='ACTIVE' AND due_at <= datetime('now')",
                (owner,),
            ).fetchone()[0]
            sc = selfcheck.points(db, owner)
            sc_counts = {s: sum(p["state"] == s for p in sc) for s in ("owed", "relapsed", "checking", "cleared")}
            latest_batch = db.execute(
                "SELECT label, created_at FROM import_batch WHERE owner_id=? ORDER BY batch_id DESC LIMIT 1",
                (owner,),
            ).fetchone()
            fixed_count = db.execute(
                "SELECT COUNT(DISTINCT erratum_key) FROM erratum_fix WHERE owner_id=? AND undone_at IS NULL",
                (owner,),
            ).fetchone()[0]
            membership = db.execute(
                "SELECT membership_id, group_id, name, alias, member_token FROM local_group_membership WHERE owner_id=? AND server=? ORDER BY membership_id LIMIT 1",
                (owner, study_share.group_url()),
            ).fetchone()
        confirmed_errata = 0
        pending_errata = 0
        if membership:
            try:
                data = study_share.group_request(
                    f"/groups/{membership['group_id']}/errata", token=membership["member_token"]
                )
                confirmed_errata = sum(1 for e in data.get("items", []) if e.get("status") == "confirmed")
                pending_errata = sum(1 for e in data.get("items", []) if e.get("status") in ("pending", "disputed"))
            except HTTPException:
                pass
        cfg = text2sql.llm_config()
        return {
            "conversations": convs,
            "pending_candidates": cand["proposed"],
            "open_mistakes": open_mistakes,
            "due_cards": due_cards,
            "selfcheck": sc_counts,
            "confirmed_errata": confirmed_errata,
            "pending_errata": pending_errata,
            "fixed_errata": fixed_count,
            "latest_import": dict(latest_batch) if latest_batch else None,
            "group_name": membership["name"] if membership else None,
            "llm": {"enabled": bool(cfg["api_key"]), "model": cfg["model"] if cfg["api_key"] else None},
        }

    @router.post("/api/ai/import-analyze")
    def import_analyze(payload: ImportAnalyzeIn | None = None) -> dict[str, Any]:
        req = payload or ImportAnalyzeIn()
        terms = privacy.load_local_terms()
        with sv.connect() as db:
            courses = catalog(db)
            if req.conversation_ids:
                placeholders = ",".join("?" * len(req.conversation_ids))
                conv_rows = db.execute(
                    f"""SELECT c.conversation_id, c.title, c.summary, c.course_id, co.course_name, kp.point_name
                        FROM conversation c JOIN course co USING(course_id)
                        LEFT JOIN effective_conversation_point ecp ON ecp.conversation_id = c.conversation_id
                        LEFT JOIN knowledge_point kp ON kp.point_id = ecp.point_id
                        WHERE c.owner_id=? AND c.conversation_id IN ({placeholders})
                        ORDER BY c.conversation_id DESC""",
                    (owner, *req.conversation_ids),
                ).fetchall()
            else:
                conv_rows = db.execute(
                    """SELECT c.conversation_id, c.title, c.summary, c.course_id, co.course_name, kp.point_name
                       FROM conversation c JOIN course co USING(course_id)
                       LEFT JOIN effective_conversation_point ecp ON ecp.conversation_id = c.conversation_id
                       LEFT JOIN knowledge_point kp ON kp.point_id = ecp.point_id
                       WHERE c.owner_id=?
                       ORDER BY c.conversation_id DESC LIMIT ?""",
                    (owner, req.limit),
                ).fetchall()
            if not conv_rows:
                return {
                    "source": "rule", "model": None,
                    "summary": {"conversations": 0, "kept_keywords": 0, "filtered_noise": 0,
                                "extracted_findings": 0, "added_candidates": 0, "added_points": 0},
                    "global_keywords": [], "global_noise": [], "items": [],
                }
            bundles = []
            for row in conv_rows:
                msgs = [dict(r) for r in db.execute(
                    """SELECT m.message_id, m.seq_no, m.speaker, m.content
                       FROM active_chat_message m WHERE m.conversation_id=? ORDER BY m.path_order, m.seq_no""",
                    (row["conversation_id"],),
                ).fetchall()]
                redacted_lines = []
                used = 0
                for m in msgs:
                    clean_text = privacy.redact(m["content"], terms)[0]
                    snippet = f"[#{m['seq_no']} {'学生' if m['speaker'] == 'user' else 'AI'}] {clean_text}"[: max(120, 1000 - used)]
                    redacted_lines.append(snippet)
                    used += len(snippet)
                    if used >= 1100:
                        break
                bundles.append({
                    **dict(row),
                    "messages": msgs,
                    "seq_map": {m["seq_no"]: m["message_id"] for m in msgs},
                    "excerpt": "\n".join(redacted_lines),
                })

        cfg = text2sql.llm_config()
        llm_items: dict[int, dict[str, Any]] = {}
        source = "rule"
        fallback_reason = None

        if req.use_llm and cfg["api_key"]:
            catalog_text = "\n".join(f"- {name}：{'、'.join(pts) or '（暂无）'}" for name, pts in courses.items())
            conv_blocks = "\n\n".join(
                f"=== conversation_id={b['conversation_id']} | 标题：{b['title']} | 当前课程：{b['course_name']} ===\n{b['excerpt']}"
                for b in bundles
            )
            prompt = IMPORT_ANALYZE_PROMPT.format(catalog=catalog_text, conversations=conv_blocks)
            try:
                raw = text2sql._chat([{"role": "user", "content": prompt}], cfg, temperature=0.0)
                parsed = text2sql._extract_json(raw)
                for entry in parsed.get("items", []):
                    if isinstance(entry, dict) and entry.get("conversation_id") is not None:
                        llm_items[int(entry["conversation_id"])] = entry
                if llm_items:
                    source = "llm"
            except Exception as exc:  # noqa: BLE001
                fallback_reason = str(exc)[:180]

        items_out: list[dict[str, Any]] = []
        kw_counter: Counter[str] = Counter()
        noise_counter: Counter[str] = Counter()
        added_candidates = 0
        added_points = 0

        with sv.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            noted = {(r[0], r[1]) for r in db.execute(
                """SELECT a.message_id, a.annotation_type FROM annotation a
                   JOIN message m USING(message_id) JOIN conversation c USING(conversation_id)
                   WHERE a.author_id=? AND c.owner_id=? AND a.annotation_type IN ('QUESTION','CORRECTION')""",
                (owner, owner),
            )}
            for b in bundles:
                cid = b["conversation_id"]
                ai = llm_items.get(cid)
                rule_cands = mistake_detect.detect(b["messages"])
                full_text = b["title"] + " " + " ".join(m["content"][:500] for m in b["messages"][:6])
                local_kw, local_noise = _local_keywords(full_text, b["point_name"])

                if ai:
                    kept_kw = [str(k).strip()[:24] for k in (ai.get("kept_keywords") or []) if str(k).strip()][:6] or local_kw
                    filtered_noise = [str(n).strip()[:20] for n in (ai.get("filtered_noise") or []) if str(n).strip()][:6] or local_noise
                    point_name = str(ai.get("point") or b["point_name"] or "").strip()[:24] or None
                    raw_findings = ai.get("findings") or []
                else:
                    kept_kw, filtered_noise = local_kw, local_noise
                    point_name = b["point_name"]
                    raw_findings = [
                        {"type": rc["annotation_type"], "message_id": rc["message_id"],
                         "reason": rc["evidence"], "suggestion": rc["suggestion"]}
                        for rc in rule_cands
                    ]

                for k in kept_kw:
                    kw_counter[k] += 1
                for n in filtered_noise:
                    noise_counter[n] += 1

                if req.apply_candidates and point_name and source == "llm":
                    found_pt = find_point(db, b["course_id"], point_name)
                    resolved_name = found_pt["point_name"] if found_pt else point_name
                    point_id = ensure_point(db, b["course_id"], resolved_name)
                    inserted_pt = db.execute(
                        """INSERT OR IGNORE INTO conversation_point(conversation_id, point_id, confidence, source, status, evidence)
                           VALUES(?, ?, 0.85, 'llm', 'PROPOSED', ?)""",
                        (cid, point_id, ("导入分析 · " + "、".join(kept_kw))[:300]),
                    ).rowcount
                    added_points += inserted_pt
                    point_name = resolved_name

                findings_out = []
                for f in raw_findings[:3]:
                    if not isinstance(f, dict):
                        continue
                    kind = "CORRECTION" if str(f.get("type", "")).upper() == "CORRECTION" else "QUESTION"
                    mid = f.get("message_id")
                    if not mid:
                        seq_no = f.get("seq_no")
                        try:
                            mid = b["seq_map"].get(int(seq_no))
                        except (TypeError, ValueError):
                            mid = None
                    if not mid:
                        target_speaker = "assistant" if kind == "CORRECTION" else "user"
                        fallback_msg = next((m for m in b["messages"] if m["speaker"] == target_speaker), b["messages"][-1] if b["messages"] else None)
                        mid = fallback_msg["message_id"] if fallback_msg else None
                    if not mid:
                        continue
                    reason = str(f.get("reason") or "").strip()[:300]
                    suggestion = str(f.get("suggestion") or reason).strip()[:500]
                    if not suggestion:
                        continue
                    inserted_cand = False
                    if req.apply_candidates and (mid, kind) not in noted:
                        rule_name = "ai_extracted" if source == "llm" else "rule_extracted"
                        ev_text = (reason or suggestion)[:400]
                        sug_text = suggestion[:600]
                        try:
                            cur = db.execute(
                                """INSERT INTO mistake_candidate(owner_id, message_id, annotation_type, rule, evidence, suggestion)
                                   VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(owner_id, message_id, annotation_type) DO NOTHING""",
                                (owner, mid, kind, rule_name, ev_text, sug_text),
                            )
                        except sqlite3.IntegrityError:
                            # Older SQLite DBs created before ai_extracted was added to the CHECK constraint
                            compat_rule = "self_corrected" if kind == "CORRECTION" else "ends_confused"
                            cur = db.execute(
                                """INSERT INTO mistake_candidate(owner_id, message_id, annotation_type, rule, evidence, suggestion)
                                   VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(owner_id, message_id, annotation_type) DO NOTHING""",
                                (owner, mid, kind, compat_rule, ev_text, sug_text),
                            )
                        if cur.rowcount:
                            added_candidates += 1
                            inserted_cand = True
                    seq = next((m["seq_no"] for m in b["messages"] if m["message_id"] == mid), 1)
                    findings_out.append({
                        "annotation_type": kind,
                        "message_id": mid,
                        "seq_no": seq,
                        "reason": reason,
                        "suggestion": suggestion,
                        "added": inserted_cand,
                    })

                items_out.append({
                    "conversation_id": cid,
                    "title": b["title"],
                    "course_name": b["course_name"],
                    "point_name": point_name or "待归类",
                    "message_count": len(b["messages"]),
                    "kept_keywords": kept_kw,
                    "filtered_noise": filtered_noise,
                    "findings": findings_out,
                })

        return {
            "source": source,
            "model": cfg["model"] if source == "llm" else None,
            "fallback_reason": fallback_reason,
            "summary": {
                "conversations": len(items_out),
                "kept_keywords": sum(len(i["kept_keywords"]) for i in items_out),
                "filtered_noise": sum(len(i["filtered_noise"]) for i in items_out),
                "extracted_findings": sum(len(i["findings"]) for i in items_out),
                "added_candidates": added_candidates,
                "added_points": added_points,
            },
            "global_keywords": [{"term": k, "count": v} for k, v in kw_counter.most_common(14)],
            "global_noise": [k for k, _ in noise_counter.most_common(10)],
            "items": items_out,
        }

    @router.post("/api/study/groups/{mid}/errata/draft")
    def erratum_draft(mid: int, payload: ErratumDraftIn) -> dict[str, Any]:
        """Fill the erratum form from one shared AI-error record. Only the synced one-line record leaves this machine."""
        with sv.connect() as db:
            row = db.execute(
                "SELECT * FROM local_group_membership WHERE membership_id=? AND owner_id=? AND server=?",
                (mid, owner, study_share.group_url()),
            ).fetchone()
        if not row:
            raise HTTPException(404, "非该小组成员")
        if payload.membership_key and study_share.membership_identity(row) != payload.membership_key:
            raise HTTPException(409, {"code": "GROUP_CHANGED", "message": "小组成员身份已变更，请刷新重试"})

        draft = {"course": payload.course, "point": payload.point or "",
                 "wrong_claim": _rule_wrong_claim(payload.text), "correct_claim": "", "basis": ""}
        cfg = text2sql.llm_config()
        if not (payload.use_llm and cfg["api_key"]):
            return {**draft, "source": "rule", "model": None}
        prompt = ERRATUM_DRAFT_PROMPT.format(members=payload.members, course=payload.course,
                                             point=payload.point or "未归类", text=payload.text)
        try:
            parsed = text2sql._extract_json(text2sql._chat([{"role": "user", "content": prompt}], cfg, temperature=0.0))
        except Exception as exc:  # noqa: BLE001
            return {**draft, "source": "rule", "model": None, "fallback_reason": str(exc)[:180]}
        limits = {"wrong_claim": 200, "correct_claim": 400, "basis": 200}
        for key, limit in limits.items():
            value = str(parsed.get(key) or "").strip()[:limit]
            if value:
                draft[key] = value
        return {**draft, "source": "llm", "model": cfg["model"]}

    return router
