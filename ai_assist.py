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

IMPORT_ANALYZE_PROMPT = """你在为高校数据库课程学习系统 StudyVault 做“导入后 AI 辅助处理”。
下面有若干段学生刚导入的 AI 学习对话摘录（已脱敏）。请完成三项任务：
1. 关键词过滤：提取 3-6 个高价值学科关键词（kept_keywords），并列出应过滤掉的寒暄/水话/无效口语词（filtered_noise），给出学习信号分 signal_score（0-100 整数）。
2. 知识点抽取：从可选课程与知识点里挑选最匹配的 course 和 point（优先原样复用已有知识点名），并用一句话总结这段对话（ai_summary，35 字以内）。
3. 疑点与口径偏差抽取：判断对话中是否存在“AI 回答与教材/课程考纲口径偏差或错误”（type="CORRECTION"）或“学生到最后仍未完全消化的问题”（type="QUESTION"）。没有就返回空数组。每条必须标注对应消息编号 seq_no、简短原因 reason、以及给学生的建议笔记 suggestion。

可选课程与已有知识点：
{catalog}

待处理对话：
{conversations}

只输出合法 JSON，不要输出多余说明：
{{
  "items": [
    {{
      "conversation_id": 1,
      "course": "数据库系统概论",
      "point": "事务与并发",
      "signal_score": 88,
      "kept_keywords": ["可重复读", "幻读", "SQL-92"],
      "filtered_noise": ["请问一下", "谢谢"],
      "ai_summary": "讨论可重复读隔离级别在 SQL 标准与 MySQL 中的幻读差异。",
      "teaching_signal": "学生在 SQL-92 标准与 InnoDB 工程实现口径上容易混淆",
      "findings": [
        {{
          "type": "CORRECTION",
          "seq_no": 2,
          "reason": "AI 将 MySQL InnoDB 行为说成了 SQL 标准定义",
          "suggestion": "AI 把 InnoDB 防止幻读说成了 SQL 标准，课本 SQL-92 中可重复读允许幻读。"
        }}
      ]
    }}
  ]
}}"""

TEACHER_ALERTS_PROMPT = """你是高校课程助教与主讲教师的智能教研助手（模型：STEP 5）。
下面是一个学习小组的匿名学情聚合数据（仅包含人数、共性知识点、已确认勘误和待整理的 AI 答错，不包含任何学生原始对话或姓名）。
请为教师/助教生成结构化的【教学提醒】与【课前讲评提要】，帮助老师在下次课用 3-5 分钟精准讲清高频卡点和 AI 口径偏差。

小组学情数据：
{payload}

要求：
1. 生成 3-4 条高价值提醒（alerts），按优先级排序（high / medium / watch）。
2. category 仅从 ["口径偏差", "共性卡点", "待核实勘误", "课堂讲评"] 中选择。
3. 每条提醒给出简洁、专业、克制的 title（20字内）、detail（60字内）、affected（如 "3 人未掌握"）、suggested_action（具体可执行的教学或勘误动作）。
4. 如果某条提醒对应“多人遇到但尚未整理成勘误的 AI 答错”或明显的 AI 口径偏差，请附上可直接发布给全组回扫的 erratum_draft（包含 course, point, wrong_claim, correct_claim, basis）；否则 erratum_draft 设为 null。
5. 提取 4-8 个本期最需要教师关注的 focus_keywords，以及一段 60-90 字的 lecture_brief（可直接放进课前讲评）。

只输出合法 JSON：
{{
  "lecture_brief": "...",
  "focus_keywords": ["可重复读与幻读", "NOT IN 与 NULL"],
  "alerts": [
    {{
      "priority": "high",
      "category": "口径偏差",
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
            "category": "口径偏差",
            "title": f"「{point}」出现多人 AI 答错待整理",
            "detail": f"已有 {c['members']} 名同学在不同对话中标记该处 AI 说法有误，建议尽快确认考纲口径并发布勘误。",
            "affected": f"{c['members']} 人遇到 · 未发勘误",
            "suggested_action": "一键整理成全组勘误，通知成员在本机回扫受影响的笔记与复习卡。",
            "erratum_draft": {
                "course": c.get("course") or "数据库系统概论",
                "point": point,
                "wrong_claim": wrong if len(wrong) >= 4 else f"{point}相关表述与教材口径不一致",
                "correct_claim": "",
                "basis": "课程教材对应章节",
            },
        })

    for e in brief_data.get("pending_errata", [])[:2]:
        point = e.get("point") or e.get("course")
        if point and point not in focus_keywords:
            focus_keywords.append(point)
        alerts.append({
            "priority": "high",
            "category": "待核实勘误",
            "title": f"待确认勘误：{point}",
            "detail": f"同学提交了关于「{e['wrong_claim'][:36]}」的口径核对请求，正等待助教确认。",
            "affected": f"{e['agree']} 票同意 · 待助教确认",
            "suggested_action": "核对教材与考试口径后点击同意，触发全组本机血缘回扫。",
            "erratum_draft": None,
        })

    for t in brief_data.get("top_stuck", [])[:2]:
        point = t.get("point") or "未归类"
        if point not in focus_keywords:
            focus_keywords.append(point)
        alerts.append({
            "priority": "medium" if t.get("stuck", 0) >= 2 else "watch",
            "category": "共性卡点",
            "title": f"高频卡点：{point}",
            "detail": f"本组有 {t['stuck']} 人尚未掌握（疑问 {t['question']}、AI 答错 {t['correction']}、常错卡 {t['card']}）。",
            "affected": f"{t['stuck']} 人未掌握 · {t['cleared']} 人已掌握",
            "suggested_action": "建议在下一次习题课用 3 分钟结合反例拆解，并布置 1 道闭卷手写题。",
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
                "category": "课堂讲评",
                "title": f"「{point}」仍有成员未完成修订",
                "detail": f"已确认勘误命中 {e['hit_members']} 人的 AI 记录，目前 {e['fixed_members']} 人已完成本机修订。",
                "affected": f"{e['hit_members']} 人受影响 · {unfixed} 人待修订",
                "suggested_action": "课前提醒同学在学生操作台执行回扫修订，避免继续背诵旧复习卡。",
                "erratum_draft": None,
            })

    if not alerts:
        alerts.append({
            "priority": "watch",
            "category": "课堂讲评",
            "title": "当前学情平稳，等待更多同步数据",
            "detail": "随着成员导入对话并同步错题摘要，系统将自动聚合高频卡点与 AI 口径冲突。",
            "affected": f"{brief_data.get('synced_members', 0)}/{brief_data.get('members', 0)} 人已同步",
            "suggested_action": "可引导同学完成导入与闭卷验证后同步错题本。",
            "erratum_draft": None,
        })

    top_names = "、".join(t["point"] for t in brief_data.get("top_stuck", [])[:3] if t.get("point")) or "核心章节"
    brief_line = (
        f"近 {brief_data.get('days', 7)} 天共 {brief_data.get('synced_members', 0)}/{brief_data.get('members', 0)} 名成员同步了错题摘要。"
        f"高频卡点集中在「{top_names}」，建议课前优先澄清 AI 工程习惯与教材考纲口径差异，并督促受影响成员完成本机回扫修订。"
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
                        (cid, point_id, f"STEP 5 导入抽取：{ai_summary}"[:300]),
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
