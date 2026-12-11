"""勘误回扫的命中率：用演示语料里预埋的 22 处 AI 错误说法当标准答案。

每处错误说法写两种勘误：
- 原句：生成语料时给 AI 的那句错误说法（相当于助教直接摘抄了 AI 的原话，上限）；
- 转述：助教自己写的一句话，用词和 AI 的原话不同（本文件里手写，写的时候没看对话正文）。

标准答案：每段预埋错误的会话里，第 wrong_seq 条消息（一定是 AI 回答）。其他回答若被命中算误报，误报逐条列出，便于人工判断
（有些误报其实是同一段会话里 AI 又重复了一遍错误说法）。

库：“我”的 90 段演示会话（app.py --demo），以及小林、小周、小吴三人的会话（tools/seed_group_demo.py）。
都在临时目录里重建，不碰 studyvault.db 或 demo/group/。

    uv run python eval/run_errata_eval.py      # 写 eval/errata_scan_result.md
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="errata-eval-"))
os.environ["STUDYVAULT_DB"] = str(TMP / "_unused.db")

import app  # noqa: E402
import errata  # noqa: E402


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


corpus = load("generate_demo_corpus", ROOT / "staging" / "generate_demo_corpus.py")
classmates = load("generate_classmates_corpus", ROOT / "staging" / "generate_classmates_corpus.py")

# topic → (转述的错误说法, 正确说法)
PARAPHRASE = {
    "投影运算会不会保留重复元组": ("投影会保留重复元组", "关系代数投影结果是集合，会去掉重复元组"),
    "WHERE 和 HAVING 的区别与执行顺序": ("HAVING 先于 GROUP BY 执行", "HAVING 在 GROUP BY 之后执行，对分组结果过滤"),
    "LEFT JOIN 的右表条件放 ON 还是 WHERE": ("LEFT JOIN 右表条件放 ON 和放 WHERE 效果相同", "放 WHERE 会把补 NULL 的行滤掉，相当于变成内连接"),
    "COUNT(*) 和 COUNT(列名) 的区别": ("COUNT(列名) 也统计 NULL", "COUNT(列名) 不统计该列为 NULL 的行，COUNT(*) 才统计所有行"),
    "NOT IN 遇到 NULL 为什么查不出结果": ("子查询有 NULL 时 NOT IN 和 NOT EXISTS 结果相同", "子查询结果含 NULL 时 NOT IN 返回空，NOT EXISTS 不受影响"),
    "主键、唯一约束和实体完整性": ("唯一约束也不允许 NULL", "唯一约束允许 NULL，主键才要求非空"),
    "3NF 和 BCNF 的区别": ("满足 3NF 就一定满足 BCNF", "BCNF 比 3NF 更严格，满足 BCNF 一定满足 3NF，反过来不成立"),
    "复合索引的最左前缀原则": ("只查 b 也能用上复合索引 (a,b)", "最左前缀要求从 a 开始，只有 WHERE b=? 用不上 (a,b) 的索引查找"),
    "隔离级别和幻读": ("可重复读隔离级别不会出现幻读", "SQL 标准中可重复读仍可能出现幻读，可串行化才能避免"),
    "两阶段锁协议和死锁": ("两阶段锁能防止死锁", "两阶段锁保证可串行化，但不能避免死锁"),
    "WAL 先写日志原则": ("WAL 先写数据页再写日志", "WAL 要求先把日志写到稳定存储，再写数据页"),
    "进程和线程的区别": ("线程各有独立地址空间", "同一进程的线程共享地址空间，各自只有独立的栈和寄存器"),
    "短作业优先调度会不会饥饿": ("非抢占 SJF 不会饥饿", "SJF 可能让长作业一直等待而饥饿"),
    "信号量的 P、V 操作": ("信号量初值为 0 时第一个 P 操作不阻塞", "初值为 0 时执行 P 操作会使值变为负数，进程被阻塞"),
    "FIFO 页面置换和 Belady 异常": ("FIFO 增加页框后缺页次数一定不增加", "FIFO 存在 Belady 异常，增加页框缺页次数可能反而增加"),
    "精确率和召回率的关系": ("精确率提高时召回率也提高", "精确率和召回率通常此消彼长"),
    "L1 和 L2 正则化谁更容易得到稀疏解": ("L2 比 L1 更容易得到稀疏解", "L1 正则化更容易产生稀疏解"),
    "学习率怎么选": ("学习率越大越好", "学习率过大会震荡甚至发散"),
    "随机森林里的特征随机": ("随机森林每次分裂使用全部特征", "随机森林每次分裂只从随机抽取的部分特征里选"),
    "git rebase 和 merge": ("rebase 不会改写历史", "rebase 会改写提交历史，不要对已推送的公共分支 rebase"),
    "可变默认参数的坑": ("默认参数每次调用都会重新创建", "默认参数只在函数定义时创建一次"),
    "is 和 == 的区别": ("is 和 == 完全等价", "is 比较是否为同一对象，== 比较值是否相等"),
}


def build() -> tuple[dict[str, Path], dict[tuple[str, int], str]]:
    """Rebuild the four libraries; return their paths and the planted (db, message_id) → topic map."""
    specs = {s["id"]: s for s in corpus.specs()}
    mates = {s["id"]: s for s in classmates.plan()}
    raw_me = {r["id"]: r for r in (json.loads(l) for l in (ROOT / "staging" / "demo_corpus_raw.jsonl").open(encoding="utf-8"))}
    raw_cm = classmates.load()
    seed = load("seed_group_demo", ROOT / "tools" / "seed_group_demo.py")
    paths, planted = {}, {}
    for who in ("我", "小林", "小周", "小吴"):
        path = TMP / f"{who}.db"
        with patch.object(app, "DB_PATH", path):
            app.init_db()
            if who == "我":
                app.restore_bundled()
            else:
                folder = TMP / who
                folder.mkdir()
                rows = [raw_cm[k] for k, s in mates.items() if s["member"] == who]
                app.restore_bundled(*seed.bundle(rows, mates, folder))
            with app.connect() as db:
                for cid, source in db.execute("SELECT conversation_id, source_conversation_id FROM conversation"):
                    key = source.split("-", 1)[1]
                    spec, raw = (specs.get(key), raw_me.get(key)) if who == "我" else (mates.get(key), raw_cm.get(key))
                    if not spec or not spec.get("error") or not raw or not raw.get("wrong_seq"):
                        continue
                    if who != "我" and spec["kind"] not in ("error", "unnoticed"):
                        continue
                    if who == "我" and spec["kind"] != "error":
                        continue
                    # wrong_seq counts every message of the dialogue from 1, the same numbering as message.seq_no.
                    row = db.execute("SELECT message_id, speaker FROM message WHERE conversation_id=? AND seq_no=?",
                                     (cid, raw["wrong_seq"])).fetchone()
                    assert row and row[1] == "assistant", (who, source)
                    planted[(who, row[0])] = spec["topic"]
        paths[who] = path
    return paths, planted


def main() -> None:
    import text2sql
    from concurrent.futures import ThreadPoolExecutor
    text2sql._load_env_local()
    config = text2sql.llm_config()
    paths, planted = build()
    errors = {s["topic"]: s for s in corpus.specs() if s["error"]}
    stages = ["规则"] + (["规则 + 模型核对"] if config["api_key"] else [])
    out = {}
    for wording in ("原句", "转述"):
        jobs = []
        for topic, spec in errors.items():
            wrong, right = (spec["error"], PARAPHRASE[topic][1]) if wording == "原句" else PARAPHRASE[topic]
            erratum = {"course": spec["course"], "point": spec["point"], "wrong_claim": wrong, "correct_claim": right}
            for who, path in paths.items():
                with patch.object(app, "DB_PATH", path), app.connect() as db:
                    hits = errata.scan(db, app.DEMO_USER_ID, erratum, limit=1000)
                jobs.append((topic, who, wrong, erratum, hits))
        if config["api_key"]:
            with ThreadPoolExecutor(32) as pool:
                list(pool.map(lambda j: j[4] and errata.confirm(j[4], j[3], config), jobs))
        for stage in stages:
            tp = fp = fn = 0
            misses, false = [], []
            for topic, who, wrong, erratum, hits in jobs:
                if stage != "规则":
                    hits = [h for h in hits if h["confirmed"]]
                gold = {m for (w, m), t in planted.items() if w == who and t == topic}
                got = {h["message_id"] for h in hits}
                tp += len(gold & got)
                fn += len(gold - got)
                misses += [f"{who} · {topic}" for _ in gold - got]
                false += [f"{who} · 勘误「{wrong}」→ 《{h['title']}》第 {h['seq_no']} 条：{h['excerpt']}"
                          for h in hits if h["message_id"] not in gold]
                fp = len(false)
            out[f"{wording} · {stage}"] = {"tp": tp, "fp": fp, "fn": fn, "misses": misses, "false": false}
    lines = ["# 勘误回扫评测", "",
             f"标准答案：演示语料里预埋的 {len(errors)} 处 AI 错误说法，分布在 4 个人的库里共 {len(planted)} 条 AI 回答。"
             "第一步是本机规则（不调用模型）；第二步可选，把规则选出的句子连同前后句交给 DeepSeek 判断是否肯定地说了错误说法。", "",
             "| 勘误写法 · 步骤 | 命中 | 漏掉 | 误报 | 召回率 | 精确率 |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for wording, r in out.items():
        recall = r["tp"] / max(1, r["tp"] + r["fn"])
        precision = r["tp"] / max(1, r["tp"] + r["fp"])
        lines.append(f"| {wording} | {r['tp']} | {r['fn']} | {r['fp']} | {recall:.0%} | {precision:.0%} |")
    for wording, r in out.items():
        lines += ["", f"## {wording}：漏掉的", ""] + ([f"- {m}" for m in r["misses"]] or ["无"])
        lines += ["", f"## {wording}：误报（需人工看是否其实也说了错误说法）", ""] + ([f"- {m}" for m in r["false"]] or ["无"])
    target = ROOT / "eval" / "errata_scan_result.md"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:8]))


if __name__ == "__main__":
    main()
