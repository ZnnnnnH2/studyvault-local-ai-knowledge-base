"""体检规则的评测。

合成语料：``staging/demo_corpus_raw.jsonl`` 里每段对话的生成规格（``generate_demo_corpus.specs``）
记着它属于哪一类：error（AI 说错、学生指出）、confused（学到最后仍没懂）、concept、practice；
error 类还记着出错那条 AI 消息的序号 ``wrong_seq``。这是规则的真值。

注意这份真值偏乐观：生成时就要求 error 类"学生质疑、AI 承认"，规则正好在找这个信号。
所以合成语料上的成绩只说明规则在理想写法下可用，真实对话的表现另用 ``--real-db`` 抽样人工核对。

真实库（``--real-db``，只读打开）：只输出各规则的命中数量和平台分布，不输出任何原文。
加 ``--sample PATH`` 会把打码后的命中句子写到 PATH（应放在仓库外），供人工逐条判断。

    uv run python eval/run_mistake_detect_eval.py
    uv run python eval/run_mistake_detect_eval.py --real-db studyvault.db --sample %TEMP%\\detect_sample.jsonl
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import random
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mistake_detect  # noqa: E402

RAW = ROOT / "staging" / "demo_corpus_raw.jsonl"
CLASSMATES = ROOT / "staging" / "classmates_corpus_raw.jsonl"
RESULT = ROOT / "eval" / "mistake_detect_result.md"
REAL_SAMPLE = ROOT / "staging" / "real_sample_manifest.jsonl"
# Hand-labelled truth for the redacted real sample: the AI messages (1-based) a student caught and the AI admitted,
# and whether the conversation ends with the student still confused. Read every message before labelling.
REAL_TRUTH = {
    "real-2096081286ac": ([], False),   # 后训练：AI 纠正的是学生的说法，不是 AI 自己答错
    "real-c4967b1344dc": ([], False),
    "real-143a17b3d5cb": ([], False),   # 中途说“看不懂了”，后面讲懂并答对了检查题
    "real-56f9c4d9aa39": ([], False),
    "real-2990f5602f6c": ([22, 26], False),  # “你是在骗我吧”“你到底在说什么”，AI 两次承认把生成调用说成了想法
}
# Hand-written: how the rules were tuned and what the private real-data check found (counts only).
NOTES = '\n## 规则是怎么定下来的\n\n第一版规则在合成语料上找回 22/22 处 AI 答错、10/17 段没懂。漏掉的 7 段里，学生用的是“有点绕”“还是有点卡”“我卡的是”“有点懵”这类口语，于是把这些通用说法加进了规则（不含任何具体知识点的词）。因为是看过这份语料之后改的，上表的疑问找回率应当看作开发集成绩。\n\n## 在作者真实对话上的抽查\n\n作者本机的私人库有 754 段对话、37,610 条消息，几乎全是 Codex 和 Claude Code 的编程会话（不在仓库里，见 DATA_POLICY.md）。只读打开，跑同一套规则，只记数量：\n\n- 第一版规则命中 73 处。人工看打码后的命中句子，发现两类问题：一是“我把这个类型修正一下”这类改代码的话被当成 AI 认错；二是“若……我会更正之前的结论”这种条件句。把“AI 自己更正”收紧为必须回指前面说过的话，并排除条件句。\n- 收紧后命中 56 处，全部是“AI 答错”候选。其中很多是同一段会话被续接、复制后的重复副本，去重后是 18 句不同的话。逐句人工判断，18 句都是 AI 承认自己说错或学生指出 AI 做错（其中 1 句是 AI 根据新条件修正判断，算勉强成立）。\n- 没有找出“疑问”候选：编程会话里作者几乎不说“没懂”，而是直接要求重做。曾有一处“为什么会卡住？”被当成没懂，实际说的是程序卡死，已把“卡住”限定为“我卡住”“还是卡住”。\n\n这说明两件事：规则在真实对话里误报很少，但找回率没法这样估计，因为没有真值；而且作者的真实使用以编程为主，学习类对话里的“没懂”信号还需要用同学的真实导出来验证。\n'

HELD_OUT_NOTES = '\n## 留出集上的错误分析\n\n- 漏掉的 AI 答错（cm-004）：学生的质疑写成“可我还是有点懵……为什么标准说不会出现？为什么我实际跑出来会变？”，用反例追问而没说“不对”，规则只认“可是”“但我”这类转折，没认出“可我”。AI 随后的认错能匹配上。\n- 漏掉的疑问（cm-019）：学生最后一条消息连着问了几个“为什么……？”，但没说“没懂”“卡在”，对话以 AI 的回答结束。规则不把普通的“为什么”当成没懂，否则几乎每段对话都会被提出来。\n- 疑问类多出来的一条（cm-004 最后一句“这点还差一点没想通”）是真的没懂，只是这段对话的类别是 error，所以按真值算作误报。\n- 唯一真正的误报（cm-014）：学生说“但我还是卡在一点”，这是困惑而不是反驳，AI 接着说的“对”被当成了认错。\n\n没有为了这几处改规则：一改，这份语料就不再是留出集了。\n'


def specs() -> dict[str, str]:
    spec = importlib.util.spec_from_file_location("generate_demo_corpus", ROOT / "staging" / "generate_demo_corpus.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {s["id"]: s["kind"] for s in module.specs()}


def synthetic() -> dict:
    kinds = specs()
    with RAW.open(encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle]
    return score(rows, kinds)


def classmates() -> dict:
    """Held out: the classmates corpus was generated after the rules were fixed (staging/generate_classmates_corpus.py)."""
    if not CLASSMATES.exists():
        return {}
    with CLASSMATES.open(encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle]
    return score(rows, {r["id"]: r["kind"] for r in rows})


def score(rows: list[dict], kinds: dict[str, str]) -> dict:
    stats = collections.Counter()
    misses, false_alarms = [], []
    for row in rows:
        kind = kinds[row["id"]]
        messages = [{"message_id": n, "speaker": m["speaker"], "content": m["content"]}
                    for n, m in enumerate(row["messages"], start=1)]
        found = mistake_detect.detect(messages)
        corrections = {c["message_id"] for c in found if c["annotation_type"] == "CORRECTION"}
        questions = [c for c in found if c["annotation_type"] == "QUESTION"]
        stats[f"kind:{kind}"] += 1
        if kind == "unnoticed":      # the AI was wrong but nobody said so: no signal for the rules to find
            stats["unnoticed_flagged"] += int(bool(corrections))
        elif kind == "error":
            stats["correction_truth"] += 1
            if corrections:
                stats["correction_hit_conv"] += 1
                stats["correction_exact"] += int(int(row["wrong_seq"]) in corrections)
            else:
                misses.append((row["id"], "CORRECTION"))
        elif corrections:
            stats["correction_false_conv"] += 1
            false_alarms.append((row["id"], kind, "CORRECTION"))
        if kind == "confused":
            stats["question_truth"] += 1
            if questions:
                stats["question_hit_conv"] += 1
            else:
                misses.append((row["id"], "QUESTION"))
        elif questions:
            stats["question_false_conv"] += 1
            false_alarms.append((row["id"], kind, "QUESTION"))
    return {"conversations": len(rows), "stats": dict(stats), "misses": misses, "false_alarms": false_alarms}


def real_sample() -> dict:
    """The five redacted real conversations in the repo, scored against REAL_TRUTH."""
    if not REAL_SAMPLE.exists():
        return {}
    stats, found_all = collections.Counter(), []
    for line in REAL_SAMPLE.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        wrong, confused = REAL_TRUTH[row["source_id"]]
        messages = [{"message_id": n, "speaker": m["speaker"], "content": m["content"]}
                    for n, m in enumerate(row["messages"], start=1)]
        found = mistake_detect.detect(messages)
        corrections = {c["message_id"] for c in found if c["annotation_type"] == "CORRECTION"}
        stats["conversations"] += 1
        stats["messages"] += len(messages)
        stats["correction_truth"] += len(wrong)
        stats["correction_exact"] += len(corrections & set(wrong))
        stats["correction_false"] += len(corrections - set(wrong))
        stats["question_truth"] += int(confused)
        stats["question_found"] += sum(c["annotation_type"] == "QUESTION" for c in found)
        found_all += [(row["title"], c["message_id"], c["rule"]) for c in found]
    return {"stats": dict(stats), "found": found_all}


def real(path: Path, sample: Path | None, size: int) -> dict:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    has_branches = db.execute("SELECT 1 FROM sqlite_master WHERE name='active_chat_message'").fetchone()
    path_sql = mistake_detect.PATH if has_branches else \
        "SELECT message_id, speaker, content FROM message WHERE conversation_id=? ORDER BY seq_no"
    by_rule, by_platform, conversations_hit = collections.Counter(), collections.Counter(), set()
    hits = []
    conversations = db.execute("""SELECT c.conversation_id, s.platform_name FROM conversation c
                                  JOIN conversation_source s USING(source_id)""").fetchall()
    total_messages = 0
    for conv in conversations:
        messages = [dict(r) for r in db.execute(path_sql, (conv["conversation_id"],))]
        total_messages += len(messages)
        for cand in mistake_detect.detect(messages):
            by_rule[cand["rule"]] += 1
            by_platform[(conv["platform_name"], cand["annotation_type"])] += 1
            conversations_hit.add(conv["conversation_id"])
            hits.append(cand)
    if sample:
        import privacy
        terms = privacy.load_local_terms()
        random.Random(7).shuffle(hits)
        picked = []
        for cand in hits[:size]:
            text, _ = privacy.redact(cand["evidence"], terms)
            picked.append({"rule": cand["rule"], "type": cand["annotation_type"], "evidence": text, "judgement": None})
        sample.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in picked), encoding="utf-8")
    return {"conversations": len(conversations), "messages": total_messages, "conversations_hit": len(conversations_hit),
            "by_rule": dict(by_rule), "by_platform": {f"{k[0]} · {k[1]}": v for k, v in sorted(by_platform.items())}}


def pct(a: int, b: int) -> str:
    return f"{a}/{b}（{a / b:.0%}）" if b else "0/0"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-db", type=Path, help="只读打开的真实库，只统计数量")
    parser.add_argument("--sample", type=Path, help="把打码后的命中句子写到这里（放在仓库外）")
    parser.add_argument("--sample-size", type=int, default=40)
    parser.add_argument("--write", action="store_true", help="把合成语料结果写入 eval/mistake_detect_result.md")
    args = parser.parse_args()
    syn = synthetic()
    s = syn["stats"]
    print(json.dumps(syn, ensure_ascii=False, indent=1))
    held = classmates()
    if held:
        print(json.dumps({"held_out": held}, ensure_ascii=False, indent=1))
    sample = real_sample()
    if sample:
        print(json.dumps({"real_sample": sample}, ensure_ascii=False, indent=1))
    if args.real_db:
        print(json.dumps(real(args.real_db, args.sample, args.sample_size), ensure_ascii=False, indent=1))
    if args.write:
        others_c = syn["conversations"] - s.get("correction_truth", 0)
        others_q = syn["conversations"] - s.get("question_truth", 0)
        lines = [
            "# 体检规则评测（合成语料）",
            "",
            f"语料：仓库附带的 {syn['conversations']} 段合成学习对话。每段对话生成时的类别就是真值："
            f"error {s.get('kind:error', 0)} 段（AI 说错，学生指出）、confused {s.get('kind:confused', 0)} 段（学到最后仍没懂）、"
            f"concept {s.get('kind:concept', 0)} 段、practice {s.get('kind:practice', 0)} 段。",
            "",
            "| 候选类型 | 找回（对话级） | 定位到出错那条 AI 消息 | 其他对话里的误报 |",
            "| --- | ---: | ---: | ---: |",
            f"| AI 答错 | {pct(s.get('correction_hit_conv', 0), s.get('correction_truth', 0))} | "
            f"{pct(s.get('correction_exact', 0), s.get('correction_truth', 0))} | {pct(s.get('correction_false_conv', 0), others_c)} |",
            f"| 疑问 | {pct(s.get('question_hit_conv', 0), s.get('question_truth', 0))} | — | "
            f"{pct(s.get('question_false_conv', 0), others_q)} |",
            "",
            "**这组数字偏乐观。** 生成 error 类对话时，提示词要求学生质疑、AI 承认错误，规则恰好在找这两个信号。"
            "它只说明：学生在对话里留下了明确信号时，本机规则能把它找回来并定位到具体消息。"
            "学生没有发现的 AI 错误，这几条规则找不到。",
            "",
            "漏掉的对话：" + ("、".join(f"{i}（{t}）" for i, t in syn["misses"]) or "无") + "。",
            "",
            "误报的对话：" + ("、".join(f"{i}（{k} → {t}）" for i, k, t in syn["false_alarms"]) or "无") + "。",
            "",
            "复现：`uv run python eval/run_mistake_detect_eval.py --write`。",
        ]
        if held:
            h = held["stats"]
            lines += [
                "",
                "## 留出集：同学语料",
                "",
                f"小组演示用的 {held['conversations']} 段同学对话（`staging/classmates_corpus_raw.jsonl`）是在规则定下之后才生成的，"
                "规则没有为它改过一个字，所以这组数字比上表可信。三位虚构同学说话风格不同：有人直接说“课本上不是这么写的”，"
                "有人用反例追问，有人从不质疑。",
                "",
                "| 候选类型 | 找回（对话级） | 定位到出错那条 AI 消息 | 其他对话里的误报 |",
                "| --- | ---: | ---: | ---: |",
                f"| AI 答错 | {pct(h.get('correction_hit_conv', 0), h.get('correction_truth', 0))} | "
                f"{pct(h.get('correction_exact', 0), h.get('correction_truth', 0))} | "
                f"{pct(h.get('correction_false_conv', 0), held['conversations'] - h.get('correction_truth', 0) - h.get('kind:unnoticed', 0))} |",
                f"| 疑问 | {pct(h.get('question_hit_conv', 0), h.get('question_truth', 0))} | — | "
                f"{pct(h.get('question_false_conv', 0), held['conversations'] - h.get('question_truth', 0))} |",
                "",
                "漏掉的对话：" + ("、".join(f"{i}（{t}）" for i, t in held["misses"]) or "无") + "。",
                "",
                "其他对话里的候选：" + ("、".join(f"{i}（{k} → {t}）" for i, k, t in held["false_alarms"]) or "无") + "。",
                "",
                f"另有 {h.get('kind:unnoticed', 0)} 段对话里 AI 说错了、学生没发现，规则在其中 {h.get('unnoticed_flagged', 0)} 段提出了“AI 答错”候选。"
                "学生没留下信号，规则本来就找不到；这些错误要靠小组回查（见 docs/GROUP_INSIGHTS.md）。",
            ]
        if sample:
            r = sample["stats"]
            lines += [
                "",
                "## 真实样本：仓库里的 5 段脱敏真实会话",
                "",
                f"`staging/real_sample_manifest.jsonl` 是从作者本机挑出的 {r['conversations']} 段学习会话（{r['messages']} 条消息），"
                "脱敏方式见 DATA_POLICY.md。真值由人工逐条读过后标注，写在本脚本的 REAL_TRUTH 里。",
                "",
                "| 候选类型 | 真值 | 找到并定位正确 | 误报 |",
                "| --- | ---: | ---: | ---: |",
                f"| AI 答错 | {r['correction_truth']} | {r['correction_exact']} | {r['correction_false']} |",
                f"| 疑问 | {r['question_truth']} | — | {r['question_found'] - r['question_truth']} |",
                "",
                "这两处 AI 答错，原来的规则一处也没找到：学生说的是“你是在骗我吧”“哪里有想法！你到底在说什么！”，"
                "规则只认“不对”“课本上”这类说法。于是把“骗我”“你到底在说什么”这类直接质问加进了规则。"
                "加完后合成语料和留出集的成绩一字未变，作者私人库（754 段）的 AI 答错候选从 11 处变成 12 处，"
                "新增的一处人工看过，是 AI 承认自己选错了做法。因为是看过这两处之后改的规则，这一行应当看作开发集成绩。",
                "",
                "另外两种情况规则按设计不提：学生在会话中途说“从这里开始看不懂了”，后面讲懂了；AI 指出学生说法里要修正的地方。",
            ]
        RESULT.write_text("\n".join(lines) + "\n" + NOTES + HELD_OUT_NOTES, encoding="utf-8")
        print("wrote", RESULT)


if __name__ == "__main__":
    main()
