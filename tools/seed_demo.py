"""生成公网演示用的数据库：班级服务 + 助教 + 小张、小王、小胡。小林、小周、小吴只在班级里出现（上传和回执）。

全程走真实代码：导入 → 分析（STEP 5，结果缓存在 demo/.analysis_cache）→ 确认 → 复习 → 上传 → 老师下发勘误和补充卡 → 学生应用。
最后把各表的时间改回会话发生的日期，统计页才有按周的历史。

    uv run python tools/seed_demo.py                 # 生成 demo/snapshot/{server,ta,zhang,wang,hu}.db
    uv run python tools/seed_demo.py --rules         # 不调模型，分析用规则（测试用）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TZ = ZoneInfo("Asia/Shanghai")
SERVER_URL = "http://127.0.0.1:8766"
CLASS_NAME = "数据库系统概论 2026 秋"
ALIAS = {"zhang": "小张", "wang": "小王", "hu": "小胡", "lin": "小林", "zhou": "小周", "wu": "小吴"}
KEPT = ("zhang", "wang", "hu")            # 有自己演示入口的学生
TODAY = datetime(2026, 12, 13, 9, 0, tzinfo=TZ)
# 每天打开复习的概率
DILIGENCE = {"zhang": .85, "wang": .6, "hu": .35, "lin": .5, "zhou": .5, "wu": .4}
CORRECT = {"understood": .8, "stuck": .5, "ai_wrong": .65}

ERRATUM = {
    "point": "事务与并发",
    # 助教把小王那段 AI 回答里的原话压成核心的一句：几个同学的 AI 措辞不同，核心这句才对得上各自的卡
    "wrong_claim": "可重复读隔离级别下不会出现幻读",
    "body": "SQL 标准在可重复读（REPEATABLE READ）级别下允许幻读，只有可串行化（SERIALIZABLE）才禁止幻读。"
            "MySQL InnoDB 在可重复读下用 MVCC 快照读和临键锁（next-key lock）避免了大部分幻读，"
            "这是 InnoDB 的实现，不是标准的规定；同一事务里先快照读、再当前读（如 SELECT … FOR UPDATE），仍然可能看到新插入的行。",
    "basis": "SQL-92 标准隔离级别与三种读现象对照表",
}
SUPPLEMENT = {
    "point": "规范化与模式设计",
    "front": "3NF 和 BCNF 差在哪？什么样的关系满足 3NF 却不满足 BCNF？",
    "body": "BCNF：每个非平凡函数依赖 X→Y，X 都是超码。\n\n"
            "3NF：每个非平凡函数依赖 X→Y，要么 X 是超码，要么 Y 的每个属性都是主属性（属于某个候选码）。\n\n"
            "所以 3NF 多放过了一种情况：决定因素不是超码，但被决定的是主属性。\n\n"
            "例：选课(学生, 课程, 教师)，每位教师只教一门课，每门课可以有多位教师，每个学生每门课只跟一位教师。\n"
            "- 函数依赖：(学生, 课程)→教师，教师→课程\n"
            "- 候选码：(学生, 课程) 和 (学生, 教师)，三个属性都是主属性\n"
            "- 教师→课程：教师不是超码，但课程是主属性，所以满足 3NF\n"
            "- 同一个依赖违反 BCNF\n\n"
            "BCNF 一定是 3NF，反过来不成立。",
    "basis": "教材第 6 章 规范化",
}


def utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(TZ)


class Demo:
    def __init__(self, out: Path, use_llm: bool, cache: Path, kept=KEPT, in_process_server: bool = True):
        self.out, self.use_llm, self.cache = out, use_llm, cache
        self.tmp = Path(tempfile.mkdtemp(prefix="sv-seed-"))
        self.paths = {who: (out if who in kept else self.tmp) / f"{who}.db" for who in ALIAS}
        self.paths["ta"] = out / "ta.db"
        os.environ["STUDYVAULT_SERVER_DB"] = str(out / "server.db")
        if not use_llm:
            os.environ["STUDYVAULT_LLM_API_KEY"] = ""
            os.environ.pop("STEP_API_KEY", None)
            os.environ.pop("step_key", None)
            os.environ.pop("DEEPSEEK_API_KEY", None)
        import app, db, group, server
        from fastapi.testclient import TestClient
        self.db, self.group = db, group
        self.server = TestClient(server.app)
        self.client = TestClient(app.app)

        def transport(method, url, payload, token, timeout):
            parts = urlsplit(url)
            r = self.server.request(method, parts.path + (f"?{parts.query}" if parts.query else ""), json=payload,
                                    headers={"Authorization": f"Bearer {token}"} if token else {})
            return r.status_code, r.json()

        if in_process_server:      # 否则用 group 默认的 HTTP，连真正在跑的班级服务
            group.transport = transport
        self.rng = random.Random(20261213)

    # ---- 工具 ----------------------------------------------------------------
    def as_(self, who: str):
        os.environ["STUDYVAULT_DB"] = str(self.paths[who])
        if not self.paths[who].exists():
            import library
            self.db.init_db(self.paths[who])
            with self.db.connect() as conn:
                library.seed(conn)
        return self.client

    def ok(self, response, status: int = 200):
        if response.status_code != status:
            raise RuntimeError(f"{response.request.method} {response.request.url}: {response.status_code} {response.text[:400]}")
        return response.json()

    def conn(self, who: str):
        self.as_(who)
        return self.db.connect()

    def server_sql(self, sql: str, args=()) -> None:
        import sqlite3
        with sqlite3.connect(os.environ["STUDYVAULT_SERVER_DB"]) as conn:
            conn.execute(sql, args)

    # ---- 步骤 ----------------------------------------------------------------
    def join(self) -> None:
        made = self.ok(self.as_("ta").post("/api/group/create",
                                           json={"name": CLASS_NAME, "alias": "助教", "server_url": SERVER_URL}))
        for who in ALIAS:
            self.ok(self.as_(who).post("/api/group/join", json={"invite_code": made["invite_code"], "alias": ALIAS[who],
                                                                "server_url": SERVER_URL}))
        self.server_sql("UPDATE class_group SET created_at = ?", (utc(datetime(2026, 10, 28, 15, tzinfo=TZ)),))
        self.server_sql("UPDATE member SET joined_at = ?", (utc(datetime(2026, 10, 29, 20, tzinfo=TZ)),))

    def import_and_analyze(self, who: str, convs: list[dict]) -> None:
        import library
        # 按周分批：ChatGPT 导出是一个文件，其余是本机扫描。
        weeks: dict[tuple, list[dict]] = defaultdict(list)
        for c in sorted(convs, key=lambda c: c["started_at"]):
            start = parse_time(c["started_at"])
            monday = (start - timedelta(days=start.weekday())).date()
            weeks[(monday, c["platform"] == "ChatGPT")].append(c)
        held_back = set()
        if who == "hu":   # 小胡最近两段会话导入了还没分析，演示时现场点分析
            normal = [c for c in sorted(convs, key=lambda c: c["started_at"]) if not c.get("planted")]
            held_back = {c["external_id"] for c in normal[-2:]}
        for (monday, chatgpt), group in sorted(weeks.items()):
            last = max(parse_time(c["started_at"]) for c in group) + timedelta(hours=2)
            name = f"chatgpt-export-{last:%Y-%m-%d}.zip" if chatgpt else "本机扫描"
            with self.conn(who) as conn:
                result = library.store_conversations(conn, [self.normalized(c) for c in group], name)
                conn.execute("UPDATE import_batch SET imported_at=? WHERE batch_id=?", (utc(last), result["batch_id"]))
                ids = [cid for cid, ext in conn.execute(
                    "SELECT conversation_id, external_id FROM conversation WHERE batch_id=?", (result["batch_id"],))
                    if ext not in held_back]
            self.analyze(who, ids, last)

    @staticmethod
    def normalized(c: dict) -> dict:
        return {"platform": c["platform"], "external_id": c["external_id"], "title": c["title"],
                "started_at": c["started_at"], "messages": c["messages"]}

    def analyze(self, who: str, ids: list[int], when: datetime) -> None:
        import analysis, privacy
        if not ids:
            return
        with self.conn(who) as conn:
            jobs = analysis.prepare(conn, ids)
            externals = dict(conn.execute(
                f"SELECT conversation_id, external_id FROM conversation WHERE conversation_id IN ({','.join('?' * len(ids))})", ids))
        terms = privacy.load_local_terms()

        def one(job):
            key = hashlib.sha256(json.dumps([externals[job["conversation_id"]], self.use_llm,
                                             [m["content"] for m in job["messages"]]], ensure_ascii=False).encode()).hexdigest()[:24]
            path = self.cache / f"{key}.json"
            if path.exists():
                result = json.loads(path.read_text(encoding="utf-8"))
            else:
                result = analysis.analyze_one(job, self.use_llm, terms)
                if result["source"] == "llm" or not self.use_llm:
                    path.write_text(json.dumps({k: v for k, v in result.items() if k != "conversation_id"},
                                               ensure_ascii=False), encoding="utf-8")
                else:
                    print(f"  {who} {externals[job['conversation_id']]} 模型失败，用规则：{result['error']}", flush=True)
            result["conversation_id"] = job["conversation_id"]
            result["messages"] = {m["seq_no"]: m for m in job["messages"]}
            return result

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(one, jobs))
        with self.conn(who) as conn:
            analysis.save(conn, results)
            marks = ",".join("?" * len(ids))
            conn.execute(f"UPDATE conversation SET analyzed_at=? WHERE conversation_id IN ({marks})", [utc(when), *ids])
            conn.execute(f"UPDATE card SET created_at=? WHERE conversation_id IN ({marks})", [utc(when), *ids])

    def confirm_and_review(self, who: str) -> None:
        import cards
        with self.conn(who) as conn:
            pending = conn.execute(
                "SELECT card_id, created_at, outcome FROM card WHERE status='pending' ORDER BY created_at").fetchall()
            # 小胡最后一批分析出来的卡留着待确认
            last_batch = pending[-1]["created_at"] if pending else None
            for card in pending:
                if who == "hu" and card["created_at"] == last_batch:
                    continue
                if card["outcome"] == "understood" and self.rng.random() < .08:
                    conn.execute("UPDATE card SET status='dismissed' WHERE card_id=?", (card["card_id"],))
                    continue
                created = datetime.strptime(card["created_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                conn.execute("UPDATE card SET status='active', due_at=? WHERE card_id=?",
                             (utc(created + timedelta(hours=self.rng.randint(1, 20))), card["card_id"]))
            day = datetime(2026, 11, 2, 21, tzinfo=TZ)
            while day < TODAY:
                if self.rng.random() < DILIGENCE[who]:
                    due = conn.execute("SELECT card_id, outcome FROM card WHERE status='active' AND due_at <= ? ORDER BY due_at",
                                       (utc(day),)).fetchall()
                    for n, card in enumerate(due):
                        grade = "correct" if self.rng.random() < CORRECT[card["outcome"]] else "wrong"
                        cards.review(conn, card["card_id"], grade, at=day + timedelta(minutes=2 * n))
                day += timedelta(days=1)

    def upload(self, who: str) -> None:
        with self.conn(who) as conn:
            ids = [r[0] for r in conn.execute(
                """SELECT ca.card_id FROM card ca JOIN course co ON co.course_id = ca.course_id
                   WHERE ca.status='active' AND co.course_name='数据库系统概论'""")]
            created = dict(conn.execute("SELECT card_id, created_at FROM card"))
            keys = dict(conn.execute("SELECT card_id, card_key FROM card"))
        if not ids:
            return
        self.ok(self.as_(who).post("/api/group/upload", json={"card_ids": ids}))
        with self.conn(who) as conn:
            for card_id in ids:
                when = datetime.strptime(created[card_id], "%Y-%m-%d %H:%M:%S") + timedelta(hours=self.rng.randint(2, 30))
                stamp = when.strftime("%Y-%m-%d %H:%M:%S")
                if stamp > utc(TODAY):
                    stamp = utc(TODAY - timedelta(hours=3))
                conn.execute("UPDATE card SET uploaded_at=? WHERE card_id=?", (stamp, card_id))
                self.server_sql("UPDATE uploaded_card SET uploaded_at=? WHERE card_key=?", (stamp, keys[card_id]))

    def teacher(self, corpus: list[dict]) -> None:
        ta = self.as_("ta")
        uploads = self.ok(ta.get("/api/teacher/uploads", params={"size": 100, "point": ERRATUM["point"]}))["items"]
        source = next((u for u in uploads if u["alias"] == "小王" and u["outcome"] == "ai_wrong"), None)
        notice = self.ok(ta.post("/api/teacher/notices", json={
            "kind": "erratum", "course": "数据库系统概论", "point": ERRATUM["point"], "wrong_claim": ERRATUM["wrong_claim"],
            "body": ERRATUM["body"], "basis": ERRATUM["basis"], "upload_id": source and source["upload_id"]}))
        self.server_sql("UPDATE notice SET created_at=? WHERE notice_key=?", (utc(datetime(2026, 12, 10, 16, tzinfo=TZ)), notice["notice_key"]))
        # 小王、小周、小吴当天就改了；小胡还没看
        applied = {}
        for who in ("wang", "zhou", "wu"):
            client = self.as_(who)
            matches = self.ok(client.post(f"/api/group/notices/{notice['notice_key']}/preview"))["matches"]
            if matches:
                applied[who] = self.ok(client.post(f"/api/group/notices/{notice['notice_key']}/apply", json={}))["changed"]
        self.server_sql("UPDATE notice_receipt SET seen_at=?, applied_at=CASE WHEN applied_at IS NULL THEN NULL ELSE ? END "
                        "WHERE notice_id=(SELECT notice_id FROM notice WHERE notice_key=?) AND seen_at IS NOT NULL",
                        (utc(datetime(2026, 12, 10, 21, tzinfo=TZ)), utc(datetime(2026, 12, 10, 21, 5, tzinfo=TZ)), notice["notice_key"]))
        for who in ("wang", "zhou", "wu"):
            with self.conn(who) as conn:
                conn.execute("UPDATE card_change SET applied_at=? WHERE notice_key=?",
                             (utc(datetime(2026, 12, 10, 21, 5, tzinfo=TZ)), notice["notice_key"]))
        hu = self.as_("hu")
        hu_matches = self.ok(hu.post(f"/api/group/notices/{notice['notice_key']}/preview"))["matches"]
        # preview 会登记“已查看”，演示时小胡这条应当是新的
        self.server_sql("UPDATE notice_receipt SET seen_at=NULL WHERE member_id=(SELECT member_id FROM member WHERE alias='小胡')")
        self.report["erratum"] = {"applied": applied, "hu_matches": len(hu_matches)}
        self.supplement()

    def supplement(self) -> None:
        """助教看到规范化下面没懂的卡，给全班发一张补充卡；小王、小周当晚加入复习，小胡还没看。"""
        ta = self.as_("ta")
        stuck = [u for u in self.ok(ta.get("/api/teacher/uploads", params={"size": 100, "point": SUPPLEMENT["point"]}))["items"]
                 if u["outcome"] in ("stuck", "ai_wrong")]
        notice = self.ok(ta.post("/api/teacher/notices", json={
            "kind": "supplement", "course": "数据库系统概论", "point": SUPPLEMENT["point"], "front": SUPPLEMENT["front"],
            "body": SUPPLEMENT["body"], "basis": SUPPLEMENT["basis"], "upload_id": stuck[0]["upload_id"] if stuck else None}))
        key, sent, added = notice["notice_key"], datetime(2026, 12, 11, 15, tzinfo=TZ), datetime(2026, 12, 11, 22, tzinfo=TZ)
        self.server_sql("UPDATE notice SET created_at=? WHERE notice_key=?", (utc(sent), key))
        for who in ("wang", "zhou"):
            self.ok(self.as_(who).post(f"/api/group/notices/{key}/apply"))
            with self.conn(who) as conn:
                conn.execute("UPDATE card SET created_at=?, due_at=? WHERE notice_key=?", (utc(added), utc(added), key))
        self.server_sql("UPDATE notice_receipt SET seen_at=?, applied_at=? "
                        "WHERE notice_id=(SELECT notice_id FROM notice WHERE notice_key=?) AND applied_at IS NOT NULL",
                        (utc(added), utc(added), key))
        self.report["supplement"] = {"from_upload_of": stuck[0]["alias"] if stuck else None, "added": ["小王", "小周"]}

    def run(self, corpus_path: Path) -> dict:
        self.report: dict = {}
        corpus = [json.loads(line) for line in corpus_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        by_owner = defaultdict(list)
        for c in corpus:
            by_owner[c["owner"]].append(c)
        self.join()
        for who in ALIAS:
            print(f"{ALIAS[who]}：导入、分析 {len(by_owner[who])} 段会话", flush=True)
            self.import_and_analyze(who, by_owner[who])
            self.confirm_and_review(who)
            self.upload(who)
        self.teacher(corpus)
        for who in [*KEPT, "ta"]:
            with self.conn(who) as conn:
                row = conn.execute(
                    """SELECT (SELECT COUNT(*) FROM conversation), (SELECT COUNT(*) FROM card WHERE status='pending'),
                              (SELECT COUNT(*) FROM card WHERE status='active'), (SELECT COUNT(*) FROM review_log),
                              (SELECT COUNT(*) FROM card WHERE status='active' AND due_at <= ?)""", (utc(TODAY),)).fetchone()
                self.report[who] = dict(zip(["conversations", "pending", "active", "reviews", "due"], tuple(row)))
        return self.report

    def finish(self) -> None:
        import sqlite3
        for path in [*(self.paths[w] for w in (*KEPT, "ta")), Path(os.environ["STUDYVAULT_SERVER_DB"])]:
            conn = sqlite3.connect(path, timeout=30)
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.close()
            for extra in (Path(f"{path}-wal"), Path(f"{path}-shm")):
                extra.unlink(missing_ok=True)
        shutil.rmtree(self.tmp, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, default=ROOT / "staging" / "demo_corpus.jsonl")
    parser.add_argument("--out", type=Path, default=ROOT / "demo" / "snapshot")
    parser.add_argument("--cache", type=Path, default=ROOT / "demo" / ".analysis_cache")
    parser.add_argument("--rules", action="store_true", help="不调模型")
    args = parser.parse_args()
    if args.out.exists():
        shutil.rmtree(args.out)
    args.out.mkdir(parents=True)
    args.cache.mkdir(parents=True, exist_ok=True)
    demo = Demo(args.out, not args.rules, args.cache)
    report = demo.run(args.corpus)
    demo.finish()
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
