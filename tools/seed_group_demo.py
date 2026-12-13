"""搭一个可以直接演示的学习小组：助教和三个虚构的学生（小张、小王、小胡），各自一个个人库，同步到同一个小组。

数据全部是合成的：
- 小张（“我”）：附带的 90 段演示对话和一学期模拟学习记录（与 ``app.py --demo`` 相同）；
- 小王、小胡：``staging/classmates_corpus_raw.jsonl`` 里的对话
  （``staging/generate_classmates_corpus.py`` 生成，推理模型核查过）。语料按三种说话风格生成，
  风格名是小林、小周、小吴；小林和小周两种风格的对话归小王，小吴的归小胡，见 ``CAST``。

每个人都走真实流程：导入会话 → 导入体检（规则找出待确认的错题）→ 本人加入错题本或忽略 → 掌握一部分 →
加入小组 → 预览后同步错题本。小胡有几处 AI 说错了却没发现，体检找不到；
用他的库打开小组页点“回查你的会话”，能借别人的发现把它们找出来。

    uv run python tools/seed_group_demo.py            # 写到 demo/group/（已在 .gitignore 里）
    uv run python tools/seed_group_demo.py --force    # 删掉旧的演示库重来

小组服务在种数据期间临时跑在 127.0.0.1:8766，所以这时不能有别的服务占着这个端口。
完成后按打印出的命令启动三个服务即可演示。不会碰 studyvault.db。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import random
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "demo" / "group"
GROUP_URL = "http://127.0.0.1:8766"

# Every DB path is fixed before app is imported, so nothing can touch the real library.
os.environ["STUDYVAULT_DB"] = str(OUT / "_unused.db")
os.environ["STUDYVAULT_GROUP_URL"] = GROUP_URL
os.environ["STUDYVAULT_GROUP_DB"] = str(OUT / "group.db")

import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
import group_server  # noqa: E402

_spec = importlib.util.spec_from_file_location("classmates", ROOT / "staging" / "generate_classmates_corpus.py")
classmates = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(classmates)

# Corpus speaking style → demo student. Where 小林 and 小周 asked about the same topic, 小王 keeps 小林's conversation.
CAST = {"小林": "小王", "小周": "小王", "小吴": "小胡"}
MEMBERS = {"小王": "wang", "小胡": "hu"}
ME_ALIAS = "小张"
TA_ALIAS = "助教"   # creates the group, so their agreement confirms an erratum; their library is empty
# Topics a classmate has since cleared up (their item is marked 已掌握).
RESOLVED = {("小王", "除运算到底在求什么：选了全部课程的学生"), ("小王", "3NF 和 BCNF 的区别"),
            ("小王", "复合索引的最左前缀原则"), ("小胡", "系统崩溃后哪些事务 UNDO、哪些 REDO")}
# 小王 writes their own note for AI errors instead of keeping the suggested text.
OWN_WORDS = {"小王"}


def cast(plan: list[dict]) -> dict[str, dict]:
    """The classmates' conversation specs by id, with ``member`` set to the demo student (see ``CAST``)."""
    specs, seen = {}, set()
    for spec in sorted(plan, key=lambda s: s["member"] != "小林"):
        who = CAST[spec["member"]]
        if (who, spec["topic"]) not in seen:
            seen.add((who, spec["topic"]))
            specs[spec["id"]] = {**spec, "member": who, "style": spec["member"]}
    return specs


@contextmanager
def group_service():
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", 8766))
        except OSError as exc:
            raise SystemExit("127.0.0.1:8766 被占用了：先停掉正在运行的小组服务再种演示数据") from exc
        server = uvicorn.Server(uvicorn.Config(group_server.app, log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        deadline = time.monotonic() + 10
        while not server.started:
            if not worker.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("小组服务没有启动")
            time.sleep(.02)
        try:
            yield
        finally:
            server.should_exit = True
            worker.join(10)


def bundle(rows: list[dict], specs: dict[str, dict], folder: Path) -> tuple[Path, Path]:
    """Same record shape as generate_demo_corpus.assemble(), dated inside each topic's syllabus window."""
    rng = random.Random(20261204)
    manifest, annotations = [], []
    for row in rows:
        spec = specs[row["id"]]
        start = datetime.fromisoformat(f"2026-{spec['window'][0]}T00:00:00+00:00")
        end = datetime.fromisoformat(f"2026-{spec['window'][1]}T00:00:00+00:00")
        began = (start + (end - start) * rng.uniform(.2, .8)).replace(hour=rng.choice([2, 3, 6, 11, 12, 13, 14]), minute=rng.randrange(60))
        moment, messages = began, []
        for message in row["messages"]:
            messages.append({"speaker": message["speaker"], "content": message["content"].strip(),
                             "created_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ")})
            moment += timedelta(minutes=rng.randint(1, 6))
        platform = rng.choice(["ChatGPT", "DeepSeek"])
        source_id = f"{platform.lower()}-{row['id']}"
        manifest.append({
            "platform": platform, "source_id": source_id, "course": spec["course"], "title": row["title"].strip(),
            "started_at": began.strftime("%Y-%m-%dT%H:%M:%SZ"), "summary": row["summary"].strip(), "messages": messages,
            "tags": list(dict.fromkeys(t.strip() for t in row["tags"] if t.strip()))[:3] or [spec["point"]],
            "knowledge_points": [spec["point"]], "message_count": len(messages),
            "user_message_count": sum(m["speaker"] == "user" for m in messages),
            "assistant_message_count": sum(m["speaker"] == "assistant" for m in messages)})
        annotations.append({
            "platform": platform, "source_id": source_id, "summary_manual": row["summary"].strip(), "intent": row["intent"],
            "topics": row.get("topics") or [], "key_points": row.get("key_points") or [],
            "unresolved_questions": row.get("unresolved_questions") or [], "action_items": row.get("action_items") or [],
            "quality": "有效", "confidence": "medium"})
    paths = folder / "manifest.jsonl", folder / "annotations.jsonl"
    for path, records in zip(paths, (manifest, annotations)):
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
    return paths


def all_candidates(client: TestClient) -> list[dict]:
    items, offset = [], 0
    while True:
        page = client.get("/api/mistakes/candidates", params={"limit": 100, "offset": offset}).json()
        items += page["items"]
        offset += 100
        if offset >= page["total"]:
            return items


def triage(client: TestClient, alias: str | None, rows_by_source: dict[str, tuple[dict, dict]]) -> dict[str, int]:
    """Decide each proposal the way the student would: planted error or real confusion → keep, else → 忽略."""
    tally = {"confirmed": 0, "rejected": 0, "resolved": 0}
    for cand in all_candidates(client):
        with app.connect() as db:
            source = db.execute("""SELECT c.source_conversation_id FROM conversation c WHERE c.conversation_id=?""",
                                (cand["conversation_id"],)).fetchone()[0]
        row, spec = rows_by_source.get(source, (None, None))
        if cand["annotation_type"] == "CORRECTION":
            keep = spec["kind"] == "error" and cand["seq_no"] == row.get("wrong_seq")
            content = f"AI 误答「{spec['error']}」；正确：{row['correction'].strip()}" if keep and alias in OWN_WORDS else None
        else:
            keep, content = spec["kind"] == "confused", None
        if keep:
            result = client.post(f"/api/mistakes/candidates/{cand['candidate_id']}/confirm", json={"content": content} if content else None)
            result.raise_for_status()
            tally["confirmed"] += 1
            if spec and (alias, spec["topic"]) in RESOLVED:
                client.patch(f"/api/annotations/{result.json()['annotation_id']}", json={"is_resolved": True}).raise_for_status()
                tally["resolved"] += 1
        else:
            client.post(f"/api/mistakes/candidates/{cand['candidate_id']}/reject").raise_for_status()
            tally["rejected"] += 1
    return tally


def sync(client: TestClient, membership_id: int) -> dict:
    preview = client.get(f"/api/study/groups/{membership_id}/issues/preview").json()
    result = client.post(f"/api/study/groups/{membership_id}/issues/sync", json={"mode": "text", "receipt": preview["receipt"]})
    result.raise_for_status()
    return result.json()


ERRATA = {
    # 小王 submits this one on camera (the recorder types it); the seed leaves it out.
    "幻读": {"course": "数据库系统概论", "point": "事务与并发", "wrong_claim": "按 SQL 标准，可重复读隔离级别下不会出现幻读",
             "correct_claim": "SQL 标准下可重复读允许幻读，仅可串行化禁止；MySQL InnoDB 的无幻读属于具体实现。",
             "basis": "教材第 11 章 · SQL-92 隔离级别"},
    "NOT IN": {"course": "数据库系统概论", "point": "SQL 与查询", "wrong_claim": "NOT IN 子查询结果里含有 NULL 时，结果和 NOT EXISTS 完全一样",
               "correct_claim": "子查询含 NULL 时，NOT IN 比较结果为 UNKNOWN 导致查不出任何行；NOT EXISTS 不受 NULL 影响。",
               "basis": "教材第 3 章 · 空值处理"},
    "最左前缀": {"course": "数据库系统概论", "point": "索引与查询优化", "wrong_claim": "建了复合索引 (a, b) 之后，只写 WHERE b = ? 也能利用最左前缀走这个索引",
                "correct_claim": "最左前缀须从索引首列 a 开始，仅写 WHERE b = ? 通常无法利用 (a, b) 索引查找。",
                "basis": "教材第 7 章 · 索引"},
}
# What 小胡 built on top of the answers he never questioned: (topic, note, card question, card answer, correct reviews).
DERIVED = [
    ("隔离级别和幻读", "重点：可重复读（RR）可同时避免脏读、不可重复读和幻读。", "可重复读隔离级别能防止哪些读异常？",
     "脏读、不可重复读、幻读都能防止。", 5),
    ("两阶段锁协议和死锁", "结论：2PL 释放锁后不能再加锁，不会出现循环等待，因此无死锁。", "两阶段锁协议能不能避免死锁？为什么？",
     "能。事务释放锁之后不能再申请新锁，不会形成循环等待，所以 2PL 保证不会发生死锁。", 3),
]

SELFCHECK_ANSWERS = {
    ("关系模型与关系代数", "pass"): "关系是集合，投影 π 会自动去重；除运算 R÷S 可拆成 π(R) 减去不满足全称条件的元组，常用于查询“选修了全部课程”的学生。",
    ("关系模型与关系代数", "fail"): "投影和 SQL SELECT 一样，除运算只记得要做笛卡尔积，具体怎么相减写不完整。",
    ("SQL 与查询", "pass"): "WHERE 在 GROUP BY 之前过滤行，HAVING 在分组后过滤聚合结果；子查询含 NULL 时 NOT IN 会返回 UNKNOWN 导致结果为空，应改用 NOT EXISTS。",
    ("SQL 与查询", "fail"): "HAVING 可以放聚合条件，但 NOT IN 遇到 NULL 的行为记混了，以为和 NOT EXISTS 一样。",
    ("数据库完整性", "pass"): "实体完整性要求主键非空且唯一；参照完整性要求外键取值要么为空，要么等于被参照表的主键或唯一键，删除父表记录时可设 RESTRICT 或 CASCADE。",
    ("数据库完整性", "fail"): "记得外键关联父表主键，但不确定能不能引用唯一键，也不确定外键本身是否允许 NULL。",
    ("规范化与模式设计", "pass"): "3NF 消除了非主属性对码的传递依赖，但允许主属性对非超码的依赖；BCNF 要求所有非平凡函数依赖的决定因素都是超码。分解时 3NF 总能同时保证无损连接和保持函数依赖。",
    ("规范化与模式设计", "fail"): "3NF 是消除传递依赖，BCNF 更严格，但判断什么时候不能保持函数依赖没答上来。",
    ("索引与查询优化", "pass"): "B+ 树数据集中在叶子节点且链表相连，适合范围查询；复合索引 (a, b) 遵循最左前缀原则，仅按 b 过滤通常无法走索引查找，且等值列与范围列的顺序会影响索引利用率。",
    ("索引与查询优化", "fail"): "知道 B+ 树矮胖能减少磁盘 I/O，但复合索引里范围条件后面的列还能不能走索引记不清了。",
    ("事务与并发", "pass"): "SQL 标准下可重复读允许幻读，只有可串行化才禁止；两阶段锁（2PL）保证冲突可串行化但不避免死锁，解决死锁需借助超时或等待图检测。",
    ("事务与并发", "fail"): "记得隔离级别有四种，但可重复读能不能防幻读以及 2PL 能不能防死锁答混了。",
    ("故障恢复", "pass"): "遵循 WAL（先写日志）；系统崩溃后扫描日志，对已提交事务执行 REDO，对未提交事务执行 UNDO，检查点可缩短恢复时回溯日志的长度。",
    ("故障恢复", "fail"): "知道需要 REDO 和 UNDO，但检查点之前已提交的事务要不要重做没分清。",
}


def as_member(slug: str):
    return patch.object(app, "DB_PATH", OUT / f"{slug}.db")


def membership(client: TestClient) -> int:
    return client.get("/api/study/groups").json()["items"][0]["membership_id"]


def seed_derived(client: TestClient, raw: dict, specs: dict) -> dict:
    """小胡 kept notes, made cards, filed the answers and reviewed the cards, all built on the AI's wrong answers."""
    done = {}
    with app.connect() as db:
        rows = {r["source_conversation_id"].split("-", 1)[1]: dict(r) for r in db.execute(
            "SELECT conversation_id, source_conversation_id, started_at FROM conversation")}
    folder = None
    for topic, note, question, answer, correct in DERIVED:
        key = next(k for k, s in specs.items() if s["member"] == "小胡" and s["topic"] == topic)
        conv = rows[key]
        with app.connect() as db:
            mid = db.execute("SELECT message_id FROM message WHERE conversation_id=? AND seq_no=?",
                             (conv["conversation_id"], raw[key]["wrong_seq"])).fetchone()[0]
        nid = client.post("/api/annotations", json={"message_id": mid, "annotation_type": "IMPORTANT", "content": note}).json()["annotation_id"]
        card = client.post("/api/reviews", json={"message_id": mid, "question": question, "answer": answer,
                                                 "source_annotation_id": nid}).json()
        start = datetime.fromisoformat(conv["started_at"].replace("Z", "+00:00"))
        with app.connect() as db:
            for gap in (1, 3, 8, 16, 30)[:correct]:
                at = min(start + timedelta(days=gap, hours=9), datetime.now(start.tzinfo) - timedelta(hours=2))
                row = db.execute("SELECT * FROM review_card WHERE review_card_id=?", (card["review_card_id"],)).fetchone()
                app.apply_review(db, row, "correct", at)
            if folder is None:
                folder = db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(?,?,?) RETURNING folder_id",
                                    (app.DEMO_USER_ID, "期末必背", "期末必背")).fetchone()[0]
            db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)", (folder, mid))
            db.execute("""INSERT INTO conversation_state(owner_id,conversation_id,is_favorite) VALUES(?,?,1)
                          ON CONFLICT(owner_id,conversation_id) DO UPDATE SET is_favorite=1""", (app.DEMO_USER_ID, conv["conversation_id"]))
        done[topic] = {"message_id": mid, "card": card["review_card_id"], "correct_reviews": correct}
    return done


def seed_errata(client: TestClient, raw: dict, specs: dict) -> dict:
    """Errata at the state the demo starts from.

    The TA has confirmed NOT IN and 最左前缀; 小张 and 小王 have scanned them (小王 also fixed theirs).
    幻读 is not submitted yet: on camera 小王 submits it, the TA agrees, and 小胡 scans and fixes it.
    """
    keys, out = {}, {}
    with as_member("hu"):
        out["小胡派生"] = seed_derived(client, raw, specs)
    with as_member("ta"):
        mid = membership(client)
        for name in ("NOT IN", "最左前缀"):
            keys[name] = client.post(f"/api/study/groups/{mid}/errata", json=ERRATA[name]).json()["erratum_key"]
    for slug in ("me", "wang"):
        with as_member(slug):
            mid = membership(client)
            for name in ("NOT IN", "最左前缀"):
                scan = client.get(f"/api/study/groups/{mid}/errata/{keys[name]}/scan").json()
                out.setdefault(name, {})[slug] = scan["counts"]["answers"]
                if slug == "wang" and scan["items"]:
                    # 小王 read the hits and fixes only the answer that really says it (the others restate the correction).
                    best = max(scan["items"], key=lambda h: h["score"])
                    client.post(f"/api/study/groups/{mid}/errata/{keys[name]}/fix",
                                json={"message_ids": [best["message_id"]]}).raise_for_status()
    out["keys"] = keys
    return out


def seed_selfcheck() -> dict:
    """小张's closed-book history: one point cleared, one asked AI again after passing, one half way."""
    import selfcheck
    with app.connect() as db:
        points = selfcheck.points(db, app.DEMO_USER_ID, "数据库系统概论")
        plan = {"cleared": [(2, "pass"), (4, "pass")], "relapsed": [(-3, "pass")], "checking": [(1, "fail"), (2, "pass")]}
        picked = {}
        for state, attempts in plan.items():
            # Only points last asked about a week ago or more, so every attempt lies in the past.
            point = next(p for p in points if p["point_id"] not in picked.values() and p["conversations"] >= 2
                         and datetime.fromisoformat(p["last_ai_at"].replace("Z", "+00:00")) < datetime.now().astimezone() - timedelta(days=7))
            prompt = selfcheck.next_prompt(db, app.DEMO_USER_ID, point["point_id"])
            last = datetime.fromisoformat(point["last_ai_at"].replace("Z", "+00:00"))
            for gap, outcome in attempts:
                at = app.sql_time(last + timedelta(days=gap, hours=3))
                answer = SELFCHECK_ANSWERS.get(
                    (point["point_name"], outcome),
                    f"按教材要点整理了{point['point_name']}的核心定义与边界条件。"
                    if outcome == "pass"
                    else f"{point['point_name']}的边界条件记混，需要对照原文复盘。",
                )
                db.execute("""INSERT INTO closed_book_attempt(owner_id,point_id,prompt_message_id,answer,outcome,started_at,graded_at)
                              VALUES(?,?,?,?,?,?,?)""", (app.DEMO_USER_ID, point["point_id"], prompt["message_id"],
                                                         answer, outcome, at, at))
            picked[state] = point["point_id"]
        return {s: next(p["point_name"] for p in points if p["point_id"] == pid) for s, pid in picked.items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="删除 demo/group/ 里旧的演示库后重建")
    args = parser.parse_args()
    raw = classmates.load()
    specs = cast(classmates.plan())
    missing = [k for k in specs if not raw.get(k, {}).get("verified")]
    if missing:
        raise SystemExit(f"同学语料还缺 {len(missing)} 段核查通过的对话：先运行 staging/generate_classmates_corpus.py")
    OUT.mkdir(parents=True, exist_ok=True)
    targets = [OUT / "group.db", OUT / "ta.db", OUT / "me.db", *(OUT / f"{slug}.db" for slug in MEMBERS.values())]
    if any(p.exists() for p in targets):
        if not args.force:
            raise SystemExit(f"{OUT} 里已有演示库；加 --force 重建")
        for path in OUT.glob("*.db*"):
            path.unlink()

    report = {}
    with group_service(), TestClient(app.app) as client, tempfile.TemporaryDirectory() as tmp:
        with patch.object(app, "DB_PATH", OUT / "ta.db"):
            app.init_db()
            client.post("/api/study/groups", json={"name": "数据库期末互助组", "alias": TA_ALIAS}).raise_for_status()
            invite = client.get("/api/study/groups").json()["items"][0]["invite"]
        people = [(ME_ALIAS, "me")] + list(MEMBERS.items())
        for alias, slug in people:
            with patch.object(app, "DB_PATH", OUT / f"{slug}.db"):
                if slug == "me":
                    app.restore_bundled()
                    app.seed_demo_activity()
                    by_source = {}
                else:
                    rows = [raw[k] for k, s in specs.items() if s["member"] == alias]
                    folder = Path(tmp) / slug
                    folder.mkdir()
                    app.restore_bundled(*bundle(rows, specs, folder))
                    with app.connect() as db:
                        sources = {r[0] for r in db.execute("SELECT source_conversation_id FROM conversation")}
                    by_source = {s: (raw[s.split("-", 1)[1]], specs[s.split("-", 1)[1]]) for s in sources}
                scan = client.post("/api/mistakes/scan", json={}).json()
                # 小张's proposals stay open: the presenter confirms them live in the 错题本 inbox.
                tally = triage(client, alias, by_source) if slug != "me" else {"confirmed": 0, "rejected": 0, "resolved": 0}
                member = client.post("/api/study/groups/join", json={"invite": invite, "alias": alias}).json()
                synced = sync(client, member["membership_id"])
                report[alias] = {"conversations": scan["conversations"], "proposed": scan["added"], **tally, "synced": synced["sent"]}
                if slug == "hu":
                    recheck = client.get(f"/api/study/groups/{member['membership_id']}/issues/recheck").json()
                    report[alias]["recheck_hits"] = len(recheck["items"])
        report["勘误"] = seed_errata(client, raw, specs)
        with patch.object(app, "DB_PATH", OUT / "me.db"):
            report["闭卷验证"] = seed_selfcheck()
        # 小张 opens the group again after everyone synced: the shared view everyone sees.
        with patch.object(app, "DB_PATH", OUT / "me.db"):
            mid = client.get("/api/study/groups").json()["items"][0]["membership_id"]
            summary = client.get(f"/api/study/groups/{mid}/issues/summary", params={"course": "数据库系统概论"}).json()
    for path in OUT.glob("_unused.db*"):   # created by the app's startup hook before any patch applies
        path.unlink()
    print(json.dumps({"members": report, "group_totals": summary["totals"],
                      "top_topics": [(t["point"], t["stuck"], t["cleared"]) for t in summary["topics"][:5]]}, ensure_ascii=False, indent=2))
    print(f"""
演示库已写到 {OUT.relative_to(ROOT)}/。分终端启动：
  STUDYVAULT_GROUP_DB=demo/group/group.db uv run uvicorn group_server:app --host 127.0.0.1 --port 8766
  STUDYVAULT_DB=demo/group/me.db   uv run uvicorn app:app --host 127.0.0.1 --port 8765   # 小张（我）：闭卷验证
  STUDYVAULT_DB=demo/group/wang.db uv run uvicorn app:app --host 127.0.0.1 --port 8767   # 小王：提交幻读勘误
  STUDYVAULT_DB=demo/group/hu.db   uv run uvicorn app:app --host 127.0.0.1 --port 8768   # 小胡：回扫幻读勘误、修订
  STUDYVAULT_DB=demo/group/ta.db   uv run uvicorn app:app --host 127.0.0.1 --port 8769   # 助教：学情简报、确认勘误
或者一次启动全部（公网演示用的同一个脚本）：uv run python deploy/run_demo.py
""")


if __name__ == "__main__":
    main()
