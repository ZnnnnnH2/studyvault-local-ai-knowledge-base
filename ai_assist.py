"""STEP 5 AI 辅助模块：导入后抽取与关键词过滤、面向教师/助教的智能教学提醒、学生操作台摘要。

设计原则：
1. 隐私边界不变：学生端发给模型前先走 privacy.redact；教师/助教端只发送小组级聚合统计与匿名摘要，
   绝不发送任何学生的原始对话内容或身份昵称。
2. 离线可兜底：未配置大模型密钥或网络超时时，平滑退回本机规则抽取与关键词过滤，保证演示与单测稳健。
3. 人工最终决定：抽取出的候选进入 mistake_candidate (PROPOSED) 与 conversation_point (PROPOSED)，
   教师提醒生成的勘误草稿由助教确认后才正式发布。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException, Query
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

IMPORT_ANALYZE_PROMPT = """请分析以下已脱敏的课程学习对话，以平实、简洁的陈述风格输出结果（避免公文套话，也不要过度口语化）：
1. 关键词与噪声分离：提取 3-6 个课程关键词（kept_keywords），列出对话中的寒暄/无实质内容词（filtered_noise），给出有效信息占比 signal_score（0-100 整数）。
2. 归类与摘要：从下方课程和知识点目录中选择最匹配的 course 和 point（优先复用已有名称），用一句简洁的话概括核心讨论内容（ai_summary，35 字以内）。
3. 疑点筛查：识别对话中「AI 回答与教材/标准不符或明显错误」（type="CORRECTION"）以及「对话结束时提问者仍未理解」（type="QUESTION"）的位置；若无则返回空数组。每条需注明 seq_no、简明原因 reason 和可直接入库的笔记文本 suggestion。
若该问题具有共性教学风险，在 teaching_signal 中用一句话说明；否则留空字符串。

可选课程与已有知识点：
{catalog}

待分析对话：
{conversations}

只输出合法 JSON，不要附加其他说明：
{{
  "items": [
    {{
      "conversation_id": 1,
      "course": "数据库系统概论",
      "point": "事务与并发",
      "signal_score": 88,
      "kept_keywords": ["可重复读", "幻读", "SQL-92"],
      "filtered_noise": ["请问一下", "谢谢"],
      "ai_summary": "辨析可重复读在 SQL 标准与 MySQL InnoDB 中的幻读行为差异。",
      "teaching_signal": "易将 MySQL InnoDB 实现当作 SQL 标准定义",
      "findings": [
        {{
          "type": "CORRECTION",
          "seq_no": 2,
          "reason": "将 MySQL InnoDB 避免幻读的实现说成了 SQL 标准要求",
          "suggestion": "SQL 标准中可重复读允许幻读，避免幻读是 MySQL InnoDB 的具体实现。"
        }}
      ]
    }}
  ]
}}"""

TEACHER_ALERTS_PROMPT = """请根据以下学习小组的匿名汇总数据（仅包含人数统计、高频卡点与勘误摘要，不含学生原话及昵称），为授课教师与助教生成课前提醒。
行文风格要求：平实、克制、直接陈述事实，像认真整理教研简报的人。禁止公文黑话（如“赋能”“闭环”“反哺”“抓手”“口径预警”），也禁止过度口语化或指导界面操作（如“顺嘴提一嘴”“点右边”“帮着写”“中招”）。

小组汇总数据：
{payload}

要求：
1. 生成 3-4 条课前提醒（alerts），按紧急程度排序（high / medium / watch）。
2. category 仅从 ["AI 答错", "高频卡点", "待确认勘误", "修订跟进"] 中选择。
3. 每条包含：简明标题 title（18 字内）、事实说明 detail（55 字内，语句完整）、影响范围 affected（如 "3 人未掌握"）、处理建议 suggested_action（一句具体可执行的教学或审核建议）。
4. 若某条提醒对应“多人遇到同一 AI 错误且尚未建立勘误”，补充 erratum_draft（含 course, point, wrong_claim, correct_claim, basis）；其余情况 erratum_draft 为 null。
5. 提取 4-7 个近期高频卡点词放入 focus_keywords，并撰写一段 60-90 字的 lecture_brief 作为课前 2-3 分钟的讲评提要。

只输出合法 JSON：
{{
  "lecture_brief": "...",
  "focus_keywords": ["可重复读与幻读", "NOT IN 与 NULL"],
  "alerts": [
    {{
      "priority": "high",
      "category": "AI 答错",
      "title": "...",
      "detail": "...",
      "affected": "...",
      "suggested_action": "...",
      "erratum_draft": {{
        "course": "数据库系统概论",
        "point": "...",
        "wrong_claim": "...",
        "correct_claim": "...",
        "basis": "..."
      }}
    }}
  ]
}}"""

_ALERT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
ALERT_CACHE_TTL = 600.0


def _local_keywords(text: str, point_name: str | None = None) -> tuple[list[str], list[str], int]:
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
    score = min(98, max(35, 52 + len(kept) * 8 - len(noise) * 4))
    return kept[:6], noise, score


def _fallback_teacher_alerts(brief_data: dict[str, Any], summary_data: dict[str, Any]) -> dict[str, Any]:
    """Deterministic teaching alerts synthesized from group aggregates when offline."""
    alerts: list[dict[str, Any]] = []
    focus_keywords: list[str] = []

    for c in brief_data.get("untriaged", [])[:2]:
        point = c.get("point") or "未归类"
        if point not in focus_keywords:
            focus_keywords.append(point)
        raw_text = group_insights.TEMPLATE.sub("", c.get("text") or "").strip()
        wrong = raw_text.replace("AI 说「", "").split("」")[0][:120]
        alerts.append({
            "priority": "high",
            "category": "AI 答错",
            "title": f"{point}：多人遇到相似 AI 错误",
            "detail": f"已有 {c['members']} 名成员标记此处 AI 答错，尚未整理为小组勘误。",
            "affected": f"{c['members']} 人遇到 · 未立勘误",
            "suggested_action": "核对教材后整理为勘误，供全组回扫排查。",
            "erratum_draft": {
                "course": c.get("course") or "数据库系统概论",
                "point": point,
                "wrong_claim": wrong if len(wrong) >= 4 else f"{point}相关表述与教材口径不符",
                "correct_claim": "",
                "basis": "教材对应章节",
            },
        })

    for e in brief_data.get("pending_errata", [])[:2]:
        point = e.get("point") or e.get("course")
        if point and point not in focus_keywords:
            focus_keywords.append(point)
        alerts.append({
            "priority": "high",
            "category": "待确认勘误",
            "title": f"{point}：有待确认勘误",
            "detail": f"成员提交了关于「{e['wrong_claim'][:32]}」的勘误，等待核对确认。",
            "affected": f"{e['agree']} 人同意 · 待确认",
            "suggested_action": "对照教材确认后，成员即可回扫本机会话。",
            "erratum_draft": None,
        })

    for t in brief_data.get("top_stuck", [])[:2]:
        point = t.get("point") or "未归类"
        if point not in focus_keywords:
            focus_keywords.append(point)
        alerts.append({
            "priority": "medium" if t.get("stuck", 0) >= 2 else "watch",
            "category": "高频卡点",
            "title": f"{point}：未掌握人数最多",
            "detail": f"{t['stuck']} 人未掌握（疑问 {t['question']} 条、AI 答错 {t['correction']} 条、常错卡 {t['card']} 张）。",
            "affected": f"{t['stuck']} 人未掌握 · {t['cleared']} 人已掌握",
            "suggested_action": "课前结合典型例题集中讲评。",
            "erratum_draft": None,
        })

    for e in brief_data.get("top_errata", [])[:1]:
        unfixed = max(0, e.get("hit_members", 0) - e.get("fixed_members", 0))
        point = e.get("point") or e.get("course")
        if point and point not in focus_keywords:
            focus_keywords.append(point)
        if unfixed > 0:
            alerts.append({
                "priority": "watch",
                "category": "修订跟进",
                "title": f"{point}：部分成员尚未修订",
                "detail": f"已确认勘误命中 {e['hit_members']} 名成员的历史回答，目前 {e['fixed_members']} 人已完成修订。",
                "affected": f"{e['hit_members']} 人受影响 · {unfixed} 人未修订",
                "suggested_action": "提醒受影响成员执行回扫并更新对应复习卡。",
                "erratum_draft": None,
            })

    if not alerts:
        alerts.append({
            "priority": "watch",
            "category": "学情平稳",
            "title": "近期暂无异常集中卡点",
            "detail": "待更多成员同步错题本后，系统将自动汇总高频卡点与共性 AI 错误。",
            "affected": f"已同步 {brief_data.get('synced_members', 0)}/{brief_data.get('members', 0)} 人",
            "suggested_action": "可提醒成员定期同步错题本。",
            "erratum_draft": None,
        })

    top_names = "、".join(t["point"] for t in brief_data.get("top_stuck", [])[:3] if t.get("point")) or "近期章节"
    brief_line = (
        f"近 {brief_data.get('days', 7)} 天，小组 {brief_data.get('members', 0)} 人中已有 {brief_data.get('synced_members', 0)} 人同步错题本。"
        f"当前卡点集中在「{top_names}」，建议课前针对教材定义与常见 AI 混淆点做简短辨析，并提醒受影响同学回扫修订复习卡。"
    )
    return {
        "source": "rule",
        "model": None,
        "lecture_brief": brief_line,
        "focus_keywords": focus_keywords[:6] or ["事务与并发", "索引优化", "SQL 空值语义"],
        "alerts": alerts[:4],
    }


class ImportAnalyzeIn(BaseModel):
    conversation_ids: list[int] | None = Field(None, max_length=20)
    limit: int = Field(5, ge=1, le=10)
    apply_candidates: bool = True
    use_llm: bool = True


class TeacherAlertsIn(BaseModel):
    days: int = Field(7, ge=1, le=120)
    course: str = Field("", max_length=60)
    force: bool = False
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
                local_kw, local_noise, local_score = _local_keywords(full_text, b["point_name"])

                if ai:
                    kept_kw = [str(k).strip()[:24] for k in (ai.get("kept_keywords") or []) if str(k).strip()][:6] or local_kw
                    filtered_noise = [str(n).strip()[:20] for n in (ai.get("filtered_noise") or []) if str(n).strip()][:6] or local_noise
                    try:
                        signal_score = max(0, min(100, int(ai.get("signal_score", local_score))))
                    except (TypeError, ValueError):
                        signal_score = local_score
                    point_name = str(ai.get("point") or b["point_name"] or "").strip()[:24] or None
                    ai_summary = str(ai.get("ai_summary") or b["summary"] or "").strip()[:140]
                    teaching_signal = str(ai.get("teaching_signal") or "").strip()[:120]
                    raw_findings = ai.get("findings") or []
                else:
                    kept_kw, filtered_noise, signal_score = local_kw, local_noise, local_score
                    point_name = b["point_name"]
                    ai_summary = (b["summary"] or f"包含 {len(b['messages'])} 条消息的学习对话")[:140]
                    teaching_signal = ""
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
                        (cid, point_id, f"导入分析：{ai_summary}"[:300]),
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
                    "signal_score": signal_score,
                    "kept_keywords": kept_kw,
                    "filtered_noise": filtered_noise,
                    "ai_summary": ai_summary,
                    "teaching_signal": teaching_signal,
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

    @router.post("/api/study/groups/{mid}/errata/ai-alerts")
    def teacher_alerts(mid: int, payload: TeacherAlertsIn | None = None) -> dict[str, Any]:
        req = payload or TeacherAlertsIn()
        with sv.connect() as db:
            row = db.execute(
                "SELECT * FROM local_group_membership WHERE membership_id=? AND owner_id=? AND server=?",
                (mid, owner, study_share.group_url()),
            ).fetchone()
        if not row:
            raise HTTPException(404, "你不是这个小组的成员")
        group = dict(row)
        if req.membership_key and study_share.membership_identity(row) != req.membership_key:
            raise HTTPException(409, {"code": "GROUP_CHANGED", "message": "小组成员身份已变化，请刷新后重试"})

        query = study_share.parse.urlencode({"days": req.days, "course": req.course})
        brief_data = study_share.group_request(f"/groups/{group['group_id']}/brief?{query}", token=group["member_token"])
        summary_query = study_share.parse.urlencode({"course": req.course}) if req.course else ""
        summary_data = study_share.group_request(
            f"/groups/{group['group_id']}/issues/summary" + (f"?{summary_query}" if summary_query else ""),
            token=group["member_token"],
        )

        # Fingerprint only aggregated group statistics (never raw private messages).
        agg_payload = {
            "group": brief_data.get("group"),
            "days": brief_data.get("days"),
            "members": brief_data.get("members"),
            "synced_members": brief_data.get("synced_members"),
            "top_stuck": brief_data.get("top_stuck", []),
            "top_errata": [
                {k: e[k] for k in ("course", "point", "wrong_claim", "correct_claim", "hit_members", "hit_cards", "fixed_members")}
                for e in brief_data.get("top_errata", [])
            ],
            "pending_errata": [
                {k: e[k] for k in ("course", "point", "wrong_claim", "correct_claim", "agree", "dispute", "status")}
                for e in brief_data.get("pending_errata", [])
            ],
            "untriaged": brief_data.get("untriaged", []),
            "totals": summary_data.get("totals", {}),
        }
        cache_key = hashlib.sha256(json.dumps(agg_payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        now = time.monotonic()
        if not req.force and cache_key in _ALERT_CACHE:
            ts, cached = _ALERT_CACHE[cache_key]
            if now - ts < ALERT_CACHE_TTL:
                return {**cached, "cached": True}

        cfg = text2sql.llm_config()
        if req.use_llm and cfg["api_key"]:
            try:
                prompt = TEACHER_ALERTS_PROMPT.format(payload=json.dumps(agg_payload, ensure_ascii=False, indent=2))
                raw = text2sql._chat([{"role": "user", "content": prompt}], cfg, temperature=0.1)
                parsed = text2sql._extract_json(raw)
                alerts = [a for a in (parsed.get("alerts") or []) if isinstance(a, dict) and a.get("title")][:4]
                if alerts:
                    result = {
                        "source": "llm",
                        "model": cfg["model"],
                        "cached": False,
                        "lecture_brief": str(parsed.get("lecture_brief") or "").strip(),
                        "focus_keywords": [str(k).strip() for k in (parsed.get("focus_keywords") or []) if str(k).strip()][:8],
                        "alerts": alerts,
                    }
                    _ALERT_CACHE[cache_key] = (now, result)
                    return result
            except Exception as exc:  # noqa: BLE001
                fb = _fallback_teacher_alerts(brief_data, summary_data)
                fb["fallback_reason"] = str(exc)[:180]
                return {**fb, "cached": False}

        fb = _fallback_teacher_alerts(brief_data, summary_data)
        return {**fb, "cached": False}

    return router
