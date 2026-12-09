"""小组共性问题：把成员同步过来的错题按知识点汇总，找出多人共同卡住的地方。

汇总只看数量和成员是否已弄懂，不显示是谁：
- 每个知识点有几名成员还卡着、几名已经全部弄懂，各类错题各几条；
- 同一知识点下，不同成员说法相近的疑问或 AI 答错聚成一簇，簇里标出涉及几个人；
- 在两名以上成员那里出现过的 AI 答错单独列出，提醒全组别再被同一个错误带偏。

相近的判断不调用模型：把文字切成相邻两字（字符二元组），按在全组文字里出现的频率加权，
去掉“学生指出”“你说得对”“为什么”这类套话和虚词，常见的字组权重很低，
再算加权重叠系数：两句共同的字组占较短那句的比例。
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

SIMILAR = 0.25
KIND_LABEL = {"question": "疑问", "correction": "AI 答错", "card": "常错卡"}
# Labels written by the error book or the import check, not by the student.
TEMPLATE = re.compile(r"(?:^|\n)(?:你|AI|AI ?更正|其他成员发现)[:：]|学生指出[:：]|AI ?随后承认[:：]|AI ?在后面自己更正[:：]|对话结束时还没弄懂[:：]|"
                      r"这段对话里 ?\d+ ?次说没懂，最后一次[:：]|错误[:：]|正确[:：]|〔[^〕]{1,8}已隐去〕|"
                      # Courtesy and question words carry no topic.
                      r"你说得对|您说得对|说得没错|你是对的|抱歉|对不起|我(?:之前|前面|刚才)说错了|"
                      r"为什么|是什么|怎么|能不能|可以吗|是不是|还是|有点|其实|吗|呢|吧|啊")


def fold(value: str | None) -> str:
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", value or "").casefold())


def topic_key(course: str, point: str | None) -> str:
    """Members spell names slightly differently ("SQL 与查询" / "sql与查询"); group on the folded form."""
    return fold(course) + "/" + (fold(point) or "-")


def grams(text: str) -> set[str]:
    body = fold(TEMPLATE.sub(" ", text))
    return {body[i:i + 2] for i in range(len(body) - 1)} or ({body} if body else set())


def gram_weights(texts: list[set[str]]) -> dict[str, float]:
    """Down-weight pairs that appear everywhere; with few texts the frequencies say nothing, so weigh equally."""
    df = Counter(g for text in texts for g in text)
    if len(texts) < 10:
        return {g: 1.0 for g in df}
    return {g: math.log(1 + len(texts) / n) for g, n in df.items()}


def clusters(items: list[dict[str, Any]], weight: dict[str, float]) -> list[list[dict[str, Any]]]:
    """Single-link grouping inside one topic: union-find over pairs above the similarity bar."""
    parent = list(range(len(items)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i]["grams"], items[j]["grams"]
            # Weighted overlap coefficient: a short question inside a longer one still counts.
            smaller = min(sum(weight[g] for g in a), sum(weight[g] for g in b))
            if smaller and sum(weight[g] for g in a & b) / smaller >= SIMILAR:
                parent[root(i)] = root(j)
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for i, item in enumerate(items):
        groups[root(i)].append(item)
    return list(groups.values())


def describe(group: list[dict[str, Any]], reader: int) -> dict[str, Any]:
    members = {i["member_id"] for i in group}
    open_members = {i["member_id"] for i in group if not i["resolved"]}
    # Representative: the open item most similar to the rest, shortest on ties.
    pool = [i for i in group if not i["resolved"]] or group
    best = max(pool, key=lambda i: (sum(len(i["grams"] & j["grams"]) for j in group), -len(i["content"])))
    others = []
    for item in sorted(group, key=lambda i: len(i["content"])):
        if item is not best and fold(item["content"]) != fold(best["content"]) and \
                all(fold(item["content"]) != fold(o) for o in others):
            others.append(item["content"])
    kinds = Counter(i["kind"] for i in group)
    return {"text": best["content"], "kinds": dict(kinds), "family": "correction" if kinds.get("correction") else "question",
            "members": len(members), "open_members": len(open_members), "items": len(group),
            "mine": reader in members, "variants": others[:2]}


TOPICS = """
WITH scoped AS (
    SELECT i.* FROM shared_issue i JOIN group_member m ON m.member_id = i.member_id
    WHERE m.group_id = :group AND (:course IS NULL OR i.course = :course)
), per_member AS (
    SELECT topic_key, member_id, COUNT(*) AS items, SUM(resolved = 0) AS open_items,
           SUM(kind = 'question') AS question, SUM(kind = 'correction') AS correction, SUM(kind = 'card') AS card
    FROM scoped GROUP BY topic_key, member_id
)
SELECT p.topic_key,
       (SELECT s.course FROM scoped s WHERE s.topic_key = p.topic_key GROUP BY s.course ORDER BY COUNT(*) DESC, s.course LIMIT 1) AS course,
       (SELECT s.point FROM scoped s WHERE s.topic_key = p.topic_key GROUP BY s.point ORDER BY COUNT(*) DESC, s.point LIMIT 1) AS point,
       COUNT(*) AS members, SUM(p.open_items > 0) AS stuck, SUM(p.open_items = 0) AS cleared,
       SUM(p.question) AS question, SUM(p.correction) AS correction, SUM(p.card) AS card,
       SUM(p.items) AS items, SUM(p.open_items) AS open_items,
       MAX(CASE WHEN p.member_id = :reader THEN CASE WHEN p.open_items > 0 THEN 2 ELSE 1 END ELSE 0 END) AS me
FROM per_member p
GROUP BY p.topic_key
ORDER BY stuck DESC, open_items DESC, members DESC, course, point
"""


def summary(db, group_id: int, reader: int, course: str | None = None) -> dict[str, Any]:
    args = {"group": group_id, "course": course, "reader": reader}
    topics = [dict(r) for r in db.execute(TOPICS, args)]
    rows = [dict(r) for r in db.execute(
        """SELECT i.topic_key, i.kind, i.content, i.resolved, i.member_id FROM shared_issue i
           JOIN group_member m ON m.member_id = i.member_id
           WHERE m.group_id = :group AND (:course IS NULL OR i.course = :course) AND i.content IS NOT NULL
           ORDER BY i.issue_id""", args)]
    for row in rows:
        row["grams"] = grams(row["content"])
    weight = gram_weights([row["grams"] for row in rows])
    by_topic: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        family = "correction" if row["kind"] == "correction" else "question"
        by_topic[(row["topic_key"], family)].append(row)
    shared_errors = []
    for topic in topics:
        found = []
        for family in ("question", "correction"):
            found += [describe(g, reader) for g in clusters(by_topic.get((topic["topic_key"], family), []), weight)]
        found.sort(key=lambda c: (-c["members"], -c["open_members"], -c["items"], c["text"]))
        topic["common"] = sum(c["members"] >= 2 for c in found)
        topic["clusters"] = found[:8]
        topic["more_clusters"] = max(0, len(found) - 8)
        topic["me"] = {2: "stuck", 1: "cleared"}.get(topic["me"])
        shared_errors += [{**c, "course": topic["course"], "point": topic["point"]}
                          for c in found if c["family"] == "correction" and c["members"] >= 2]
    shared_errors.sort(key=lambda c: (-c["members"], -c["open_members"], c["text"]))
    group = db.execute("""SELECT COUNT(*) AS members, SUM(active) AS active FROM group_member WHERE group_id=?""",
                       (group_id,)).fetchone()
    synced = db.execute("""SELECT COUNT(*) AS synced, MAX(s.synced_at) AS last FROM member_issue_sync s
                           JOIN group_member m USING(member_id) WHERE m.group_id=?""", (group_id,)).fetchone()
    mine = db.execute("SELECT synced_at, item_count FROM member_issue_sync WHERE member_id=?", (reader,)).fetchone()
    courses = [dict(r) for r in db.execute(
        """SELECT i.course, COUNT(DISTINCT i.member_id) AS members, COUNT(*) AS items FROM shared_issue i
           JOIN group_member m USING(member_id) WHERE m.group_id=? GROUP BY i.course ORDER BY members DESC, items DESC, i.course""",
        (group_id,))]
    revision = db.execute("SELECT revision, revision_key FROM study_group WHERE group_id=?", (group_id,)).fetchone()
    return {
        "course": course, "courses": courses, **dict(revision),
        "members": group["active"] or 0, "synced_members": synced["synced"], "last_synced_at": synced["last"],
        "my_sync": dict(mine) if mine else None,
        "totals": {"topics": len(topics), "items": sum(t["items"] for t in topics),
                   "open": sum(t["open_items"] for t in topics),
                   "shared_topics": sum(t["stuck"] >= 2 for t in topics),
                   "shared_errors": len(shared_errors)},
        "topics": topics, "shared_errors": shared_errors[:20],
    }


def markdown(group_name: str, data: dict[str, Any]) -> str:
    """A report a teacher or study lead can read without opening the app."""
    t = data["totals"]
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [f"# {group_name} · 共性问题汇总", "",
             f"生成于 {stamp}。{data['members']} 名成员中 {data['synced_members']} 人同步了错题本，"
             f"共 {t['items']} 条错题（仍未解决 {t['open']} 条），涉及 {t['topics']} 个知识点。"
             + (f"范围：{data['course']}。" if data["course"] else ""),
             "", "以下按知识点汇总，只统计人数，不列出成员。“卡住”指该成员在这个知识点下还有没弄懂的条目。", ""]
    shared = [x for x in data["topics"] if x["stuck"] >= 2]
    lines += ["## 多人卡住的知识点", ""]
    if shared:
        lines += ["| 知识点 | 课程 | 卡住 | 已弄懂 | 疑问 | AI 答错 | 常错卡 |", "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        lines += [f"| {x['point'] or '未归类'} | {x['course']} | {x['stuck']} 人 | {x['cleared']} 人 | {x['question']} | "
                  f"{x['correction']} | {x['card']} |" for x in shared]
    else:
        lines.append("目前没有两人以上同时卡住的知识点。")
    lines += ["", "## 大家问得最多的问题", ""]
    asked = [(x, c) for x in data["topics"] for c in x["clusters"] if c["family"] == "question" and c["members"] >= 2]
    asked.sort(key=lambda p: (-p[1]["members"], -p[1]["open_members"]))
    if asked:
        for topic, c in asked[:15]:
            lines.append(f"- **{c['members']} 人**（{c['open_members']} 人仍没懂）· {topic['point'] or '未归类'}：{c['text']}")
            lines += [f"  - 另一种问法：{v}" for v in c["variants"]]
    else:
        lines.append("目前没有两人以上问过的相近问题。")
    lines += ["", "## AI 在多人那里说错的地方", ""]
    if data["shared_errors"]:
        for c in data["shared_errors"]:
            lines.append(f"- **{c['members']} 人**遇到 · {c['point'] or '未归类'}（{c['course']}）：{c['text']}")
    else:
        lines.append("目前没有两人以上遇到的同一处 AI 错误。")
    lines += ["", "## 全部知识点", "", "| 知识点 | 课程 | 涉及 | 卡住 | 未解决条目 |", "| --- | --- | ---: | ---: | ---: |"]
    lines += [f"| {x['point'] or '未归类'} | {x['course']} | {x['members']} 人 | {x['stuck']} 人 | {x['open_items']} |"
              for x in data["topics"]]
    lines += ["", "> 数据来自成员各自确认后同步的错题本。同步前，个人库会自动隐去姓名、学号、邮箱、手机号等，"
              "成员也可以只同步数量、不带文字。"]
    return "\n".join(lines) + "\n"
