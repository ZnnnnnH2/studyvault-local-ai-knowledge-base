"""Text2SQL 评测：比较 baseline 和 C3-SQL 的执行准确率（execution accuracy）。

每道题先在只读连接上执行标准 SQL 得到标准结果，再分别用 baseline、C3 生成 SQL 并执行，
按结果指纹（忽略列名、行序、列序的值多重集合）和标准结果比对。生成出错、没通过只读校验、
结果不一致都算错。

评测库：默认在临时目录里用固定随机种子造一个合成学期库（build_eval_db）：40 段会话、
分析结果、复习卡、复习记录、批注、标签和一条老师勘误。也可以用 --db 指定已有数据库（只读使用）。
时间都相对于运行时刻生成，所以“最近 7 天”“到期”这类题每次都有答案。

题目分两档：basic（单表计数为主）和 learner（学生会问的：多表连接、时间窗口、比例、反连接）。

用法（需要配置模型密钥，会真实调用模型）：
    PYTHONPATH=. python eval/run_text2sql_eval.py
    PYTHONPATH=. python eval/run_text2sql_eval.py --only 1,5,10
    PYTHONPATH=. python eval/run_text2sql_eval.py --check     # 只建库并执行标准 SQL，不调用模型
STUDYVAULT_T2S_SAMPLES 调 C3 采样条数（默认 5），STUDYVAULT_EVAL_WORKERS 调外层并发数。
结果写入 eval/text2sql_eval_result.md，逐题明细写入 eval/text2sql_eval_detail.jsonl。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
import library  # noqa: E402
import llm  # noqa: E402
import text2sql as t  # noqa: E402

CASES = [json.loads(line) for line in (ROOT / "eval" / "text2sql_cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
OUT = ROOT / "eval" / "text2sql_eval_result.md"
DETAIL = ROOT / "eval" / "text2sql_eval_detail.jsonl"
METHODS = ["baseline", "c3"]

# (课程, 知识点, 标题, 提问, 回答)。全部是编的。
TOPICS = [
    ("数据库系统概论", "事务与并发", "可重复读和幻读", "可重复读为什么还会幻读？", "可重复读只锁住读过的行，新插入的行不受影响。"),
    ("数据库系统概论", "事务与并发", "两阶段锁协议", "两阶段锁为什么能保证可串行化？", "所有加锁在解锁之前完成，冲突操作的先后顺序就固定了。"),
    ("数据库系统概论", "索引与查询优化", "联合索引最左前缀", "联合索引 (a,b) 查 b 能用上吗？", "一般用不上，除非优化器做索引跳跃扫描。"),
    ("数据库系统概论", "索引与查询优化", "B+ 树索引为什么矮", "B+ 树为什么比二叉树适合做索引？", "一个结点存很多键，树高很小，磁盘读取次数少。"),
    ("数据库系统概论", "规范化与模式设计", "第三范式和传递依赖", "第三范式消除哪种依赖？", "消除非主属性对码的传递函数依赖。"),
    ("数据库系统概论", "SQL 与查询", "GROUP BY 和 HAVING", "WHERE 和 HAVING 有什么区别？", "WHERE 在分组前过滤行，HAVING 在分组后过滤组。"),
    ("数据库系统概论", "数据库完整性", "外键级联删除", "ON DELETE CASCADE 会删掉什么？", "删除被引用的行时，引用它的行一起删除。"),
    ("数据库系统概论", "故障恢复", "WAL 和检查点", "检查点有什么用？", "检查点之前的日志在恢复时可以跳过，恢复更快。"),
    ("操作系统", "内存管理", "TLB 未命中", "TLB 未命中以后发生什么？", "查页表，把结果填进 TLB，再重新访问。"),
    ("操作系统", "同步与死锁", "银行家算法", "银行家算法怎么判断安全状态？", "找一个能让所有进程依次完成的顺序。"),
    ("操作系统", "进程与线程", "fork 之后的内存", "fork 之后父子进程共享内存吗？", "写时复制，写之前共享物理页。"),
    ("操作系统", "CPU 调度", "时间片轮转", "时间片太小会怎样？", "上下文切换的开销占比变大。"),
    ("机器学习与数据分析", "过拟合与正则化", "L1 和 L2 正则", "L1 为什么会产生稀疏解？", "L1 的等值线在坐标轴上有尖角，最优点容易落在轴上。"),
    ("机器学习与数据分析", "模型评估与调优", "交叉验证", "k 折交叉验证的 k 怎么选？", "常用 5 或 10，数据少时用留一法。"),
    ("程序设计与工程实践", "Git 与协作", "rebase 和 merge", "rebase 和 merge 有什么区别？", "rebase 改写提交历史，merge 保留分叉并生成合并提交。"),
    ("程序设计与工程实践", "Python 与调试", "可变默认参数", "为什么默认参数不能用列表？", "默认值只在定义函数时求值一次，多次调用共用同一个列表。"),
]
PLATFORMS = ["ChatGPT", "ChatGPT", "ChatGPT", "Codex", "Claude Code", "DeepSeek"]


def build_eval_db(path: Path, seed: int = 7) -> None:
    os.environ["STUDYVAULT_DB"] = str(path)
    db.init_db(path)
    rng = random.Random(seed)
    now = datetime.now(timezone.utc)
    ago = lambda days, hours=0: db.sql_time(now - timedelta(days=days, hours=hours))  # noqa: E731
    with db.connect(path) as conn:
        library.seed(conn)
        convs = []
        for n in range(40):
            course, point, title, question, answer = TOPICS[n % len(TOPICS)]
            if n >= len(TOPICS):
                title = f"{title}（{n // len(TOPICS) + 1}）"
            turns = [("user", question), ("assistant", answer)]
            for k in range(rng.randint(0, 2)):
                turns += [("user", f"{question} 能举个例子吗？第 {k + 1} 次追问" + "。" * rng.randint(0, 40)),
                          ("assistant", f"例子 {k + 1}：{answer}")]
            started = now - timedelta(days=rng.randint(0, 120), hours=rng.randint(0, 23))
            convs.append({"platform": PLATFORMS[n % len(PLATFORMS)], "external_id": f"eval-{n}", "title": title,
                          "started_at": started.isoformat(),
                          "messages": [{"speaker": s, "content": c, "created_at": started.isoformat()} for s, c in turns],
                          "_course": course, "_point": point})
        for start in (0, 20):
            library.store_conversations(conn, convs[start:start + 20], f"eval-{start}.json")
        courses = {r[1]: r[0] for r in conn.execute("SELECT course_id, course_name FROM course")}
        tags = ["隔离级别", "锁", "索引", "范式", "页表", "正则化", "git", "调试"]
        for n, (cid, conv) in enumerate(zip(range(1, 41), convs)):
            if n % 7 == 6:
                continue                      # 六段左右留着没分析
            course_id = courses[conv["_course"]]
            point_id = library.ensure_point(conn, course_id, conv["_point"]) if n % 5 else None
            conn.execute("UPDATE conversation SET course_id=?, point_id=?, analyzed_at=? WHERE conversation_id=?",
                         (course_id, point_id, ago(rng.randint(0, 30)), cid))
            for tag in rng.sample(tags, rng.randint(0, 2)) + (["索引"] if "索引" in conv["title"] else []):
                library.add_tag(conn, cid, tag, origin=rng.choice(["manual", "analysis"]))
            msgs = conn.execute("SELECT message_id, speaker, content FROM message WHERE conversation_id=? ORDER BY seq_no",
                                (cid,)).fetchall()
            pairs = [(msgs[i], msgs[i + 1]) for i in range(0, len(msgs) - 1, 2)]
            for q, a in pairs[:rng.randint(1, 2)]:
                status = rng.choices(["active", "pending", "dismissed"], [6, 3, 1])[0]
                outcome = rng.choices(["understood", "stuck", "ai_wrong"], [4, 3, 2])[0]
                stuck = None if outcome == "understood" or rng.random() < 0.3 else f"我没弄清{conv['_point']}里的这一步"
                card = {"due_at": None, "interval_days": 0, "ease": 2.5, "streak": 0, "lapses": 0}
                card_id = conn.execute(
                    """INSERT INTO card(conversation_id, question_message_id, answer_message_id, course_id, point_id, front, back,
                       stuck, outcome, origin, status, due_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (cid, q["message_id"], a["message_id"], course_id, point_id, q["content"], a["content"], stuck, outcome,
                     "analysis", status, ago(0) if status == "active" else None, ago(rng.randint(0, 60)))).lastrowid
                if status != "active":
                    continue
                interval, streak, ease, lapses = 0, 0, 2.5, 0
                for r in range(rng.randint(0, 5)):
                    grade = rng.choices(["correct", "wrong"], [3, 1])[0]
                    if grade == "wrong":
                        new = (1, 0, round(max(1.3, ease - 0.2), 2))
                        lapses += 1
                    else:
                        s = streak + 1
                        new = (3 if s == 1 else max(interval + 1, round(interval * ease)), s, ease)
                    conn.execute("""INSERT INTO review_log(card_id, reviewed_at, grade, interval_before, interval_after,
                                    ease_before, ease_after) VALUES (?,?,?,?,?,?,?)""",
                                 (card_id, ago(rng.randint(0, 40) - r, rng.randint(0, 23)), grade, interval, new[0], ease, new[2]))
                    interval, streak, ease = new
                card.update(due_at=ago(rng.randint(-20, 10)), interval_days=interval, ease=ease, streak=streak, lapses=lapses)
                conn.execute("UPDATE card SET due_at=?, interval_days=?, ease=?, streak=?, lapses=?, uploaded_at=? WHERE card_id=?",
                             (card["due_at"], interval, ease, streak, lapses, ago(rng.randint(0, 10)) if rng.random() < 0.3 else None,
                              card_id))
            for m in msgs:
                if rng.random() < 0.15:
                    kind = rng.choice(["note", "question", "correction"])
                    conn.execute("INSERT INTO annotation(message_id, kind, content, created_at) VALUES (?,?,?,?)",
                                 (m["message_id"], kind, f"评测批注 {m['message_id']}", ago(rng.randint(0, 20))))
        # 一条老师勘误：改两张 AI 答错的卡，其中一张撤销了。
        notice = "e" * 32
        wrong = conn.execute("SELECT card_id, answer_message_id, back, outcome, status, due_at, interval_days, ease, streak "
                             "FROM card WHERE outcome='ai_wrong' AND status='active' ORDER BY card_id LIMIT 2").fetchall()
        for k, c in enumerate(wrong):
            note = conn.execute("INSERT INTO annotation(message_id, kind, content, author) VALUES (?,?,?,'teacher')",
                                (c["answer_message_id"], "correction", "AI 说的不对。正确：见课本。")).lastrowid
            conn.execute("""INSERT INTO card_change(card_id, notice_key, annotation_id, back_before, outcome_before, status_before,
                            due_before, interval_before, ease_before, streak_before, undone_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                         (c["card_id"], notice, note, c["back"], c["outcome"], c["status"], c["due_at"], c["interval_days"],
                          c["ease"], c["streak"], ago(1) if k else None))


def predict(method: str, question: str, cfg: dict, db_path: Path) -> dict:
    """返回 {sql, result, error, c3, seconds}。任何失败都算答错。"""
    started = time.time()
    try:
        if method == "baseline":
            sql = t.validate_sql(t.generate_baseline(question, cfg))
            out = {"sql": sql, "result": t.run_readonly(db_path, sql), "error": "", "c3": None}
        else:
            result = t.generate_c3(question, cfg, db_path)
            out = {"sql": result["sql"], "result": result, "error": "", "c3": result.get("c3")}
    except Exception as exc:  # noqa: BLE001
        out = {"sql": "", "result": None, "error": f"{type(exc).__name__}: {exc}", "c3": None}
    out["seconds"] = round(time.time() - started, 1)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, help="用已有数据库（只读）代替合成评测库")
    parser.add_argument("--only", help="只跑这些题号，逗号分隔")
    parser.add_argument("--check", action="store_true", help="只执行标准 SQL，检查题目，不调用模型")
    args = parser.parse_args()

    cases = CASES
    if args.only:
        wanted = {int(x) for x in args.only.split(",")}
        cases = [c for c in CASES if c["id"] in wanted]
    if args.db:
        db_path, db_label = args.db.resolve(), args.db.name
    else:
        db_path = Path(tempfile.mkdtemp(prefix="t2s-eval-")) / "eval.db"
        build_eval_db(db_path)
        db_label = "合成学期库（40 段会话 + 卡片、复习、批注、勘误，固定随机种子）"

    golds = {}
    for case in cases:
        gold = t.run_readonly(db_path, case["gold_sql"])
        golds[case["id"]] = (gold, t.result_signature(gold))
    if args.check:
        for case in cases:
            rows = golds[case["id"]][0]["rows"]
            print(f"[{case['id']:>2}] {len(rows):>3} 行  {rows[:3]}  {case['question']}")
        return 0

    cfg = llm.config()
    if not cfg["api_key"]:
        print("没有配置模型密钥，评测需要真实模型，退出。")
        return 1
    print(f"数据库：{db_label}")
    print(f"模型：{cfg['model']} · C3 采样数：{cfg['samples']} · 用例：{len(cases)}\n")

    tiers = sorted({c.get("tier", "basic") for c in cases}, key=["basic", "learner"].index)
    tier_score = {(tier, m): 0 for tier in tiers for m in METHODS}
    score = {m: 0 for m in METHODS}
    seconds = {m: 0.0 for m in METHODS}
    lines = {case["id"]: {"id": case["id"], "tier": case.get("tier", "basic"), "question": case["question"],
                          "gold_sql": case["gold_sql"], "gold_rows": golds[case["id"]][0]["rows"][:5]} for case in cases}
    jobs = [(case, method) for case in cases for method in METHODS]
    workers = int(os.getenv("STUDYVAULT_EVAL_WORKERS", str(len(jobs))))
    wall = time.time()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(predict, method, case["question"], cfg, db_path): (case, method) for case, method in jobs}
        for future in as_completed(futures):
            case, method = futures[future]
            pred = future.result()
            ok = bool(pred["result"]) and not pred["error"] and t.result_signature(pred["result"]) == golds[case["id"]][1]
            score[method] += ok
            tier_score[(case.get("tier", "basic"), method)] += ok
            seconds[method] += pred["seconds"]
            lines[case["id"]][method] = {"ok": ok, "sql": pred["sql"], "error": pred["error"], "seconds": pred["seconds"],
                                         "rows": pred["result"]["rows"][:5] if pred["result"] else None, "c3": pred["c3"]}
            print(f"[{case['id']:>2}] {method:>8} {'对' if ok else '错'} {pred['seconds']:>5.1f}s  {case['question']}", flush=True)
    wall = time.time() - wall
    rows = [lines[case["id"]] for case in cases]
    n = len(cases)
    for method in METHODS:
        print(f"{method:>8}: {score[method]}/{n} = {score[method] / n:.1%} · 平均 {seconds[method] / n:.1f} 秒/题")

    with DETAIL.open("w", encoding="utf-8") as fh:
        for line in rows:
            fh.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")

    def votes(line: dict) -> str:
        c3 = line["c3"]["c3"]
        return f"{c3['votes']}/{c3['valid']}（{' / '.join(map(str, c3['tally']))}）" if c3 else "—"

    md = ["# Text2SQL 执行准确率：baseline 和 C3-SQL\n",
          f"- 数据库：{db_label} · 模型：`{cfg['model']}` · C3 采样数：{cfg['samples']} · 用例数：{n}",
          "- 指标：execution accuracy（生成 SQL 的执行结果和标准 SQL 一致，忽略列名、行序、列序）",
          f"- 运行时间：{time.strftime('%Y-%m-%d %H:%M')}，并发跑完共 {wall:.0f} 秒；逐题 SQL 和 C3 诊断见 `eval/text2sql_eval_detail.jsonl`\n",
          "| 方法 | 正确 | 准确率 | 平均耗时 |", "| --- | --- | --- | --- |"]
    md += [f"| {m} | {score[m]}/{n} | {score[m] / n:.1%} | {seconds[m] / n:.1f} 秒/题 |" for m in METHODS]
    md += ["\n### 分档\n", "| 档 | 题数 | " + " | ".join(METHODS) + " |", "| --- | --- | " + " | ".join("---" for _ in METHODS) + " |"]
    for tier in tiers:
        size = sum(c.get("tier", "basic") == tier for c in cases)
        md.append(f"| {tier} | {size} | " + " | ".join(f"{tier_score[(tier, m)]}/{size}" for m in METHODS) + " |")
    md += ["\n## 逐题结果\n", "| # | 档 | 问题 | baseline | C3 | C3 胜出票 / 可执行（分组） | C3 选的表 |",
           "| --- | --- | --- | --- | --- | --- | --- |"]
    for line in rows:
        tables = ", ".join((line["c3"]["c3"] or {}).get("linked_tables", [])) or "—"
        md.append(f"| {line['id']} | {line['tier']} | {line['question']} | {'对' if line['baseline']['ok'] else '错'} | "
                  f"{'对' if line['c3']['ok'] else '错'} | {votes(line)} | {tables} |")
    OUT.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\n已写入 {OUT.relative_to(ROOT)} 和 {DETAIL.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
