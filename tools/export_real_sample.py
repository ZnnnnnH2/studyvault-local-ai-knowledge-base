"""把挑出来的几段真实会话导出成仓库里的快照，导出时整份脱敏。

    uv run python tools/export_real_sample.py SPEC.json --review REVIEW.md
    uv run python tools/export_real_sample.py SPEC.json --out staging/real_sample

SPEC.json 放在仓库外（里面是本机路径），是一个列表，每项：

    {"path": "...jsonl", "platform": "Claude Code", "keep": [[0, 20]],   # 保留的消息区间，左闭右开，可省略
     "remove": [[3, "要删的原文"], [5, "从这句开始删到消息末尾", "to_end"],
                [7, "从这句开始", "through", "删到这句为止"]],   # 下标按 keep 之后计，可省略
     "course": "机器学习与数据分析", "title": "...", "summary": "...", "tags": [...], "knowledge_points": [...],
     "annotation": {"intent": "...", "topics": [...], "key_points": [...], "unresolved_questions": [...],
                    "action_items": [...], "quality": "有效", "confidence": "high"}}

--review 只写一份脱敏后的全文供人工逐条核对，不写快照。
remove 用来删掉会话里涉及未发表研究的句子或段落，删掉的地方留下“〔个人研究内容已删去〕”。
导出的 source_id 是原会话 ID 的哈希，时间只保留到分钟，标题和摘要由人工撰写。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
import privacy  # noqa: E402


REMOVED = "〔个人研究内容已删去〕"


def minute(value: str | None) -> str | None:
    return value[:16] + ":00Z" if value and len(value) >= 16 else value


def build(item: dict, terms: list[str], counts: Counter) -> tuple[dict, dict]:
    parsed = app.parse_conversation(Path(item["path"]), item["platform"])
    messages = parsed["messages"]
    if item.get("keep"):
        messages = [m for a, b in item["keep"] for m in messages[a:b]]
    contents = [m["content"] for m in messages]
    for index, text, *mode in item.get("remove", []):
        content = contents[index]
        if content.count(text) != 1:
            raise ValueError(f"第 {index} 条消息里要删的文字应出现且只出现一次：{text[:30]}")
        start = content.index(text)
        if mode == ["to_end"]:
            end = len(content)
        elif mode[:1] == ["through"]:
            end = content.index(mode[1], start) + len(mode[1])
        else:
            end = start + len(text)
        contents[index] = content[:start] + REMOVED + content[end:]
    out = []
    for m, content in zip(messages, contents):
        text, labels = privacy.redact(content, terms)
        counts.update(labels)
        out.append({"speaker": m["speaker"], "content": text, "created_at": minute(m.get("created_at"))})
    source_id = "real-" + hashlib.sha256(parsed["source_id"].encode()).hexdigest()[:12]
    row = {"platform": item["platform"], "source_id": source_id, "course": item["course"], "title": item["title"],
           "started_at": minute(out[0]["created_at"]), "summary": item["summary"], "messages": out,
           "message_count": len(out), "user_message_count": sum(m["speaker"] == "user" for m in out),
           "assistant_message_count": sum(m["speaker"] == "assistant" for m in out),
           "tags": item["tags"], "knowledge_points": item["knowledge_points"]}
    note = {"platform": item["platform"], "source_id": source_id, "summary_manual": item["summary"], **item["annotation"]}
    return row, note


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("spec", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--review", type=Path, help="写出脱敏后的全文供人工核对")
    group.add_argument("--out", type=Path, help="快照前缀，写出 PREFIX_manifest.jsonl 和 PREFIX_annotations.jsonl")
    args = parser.parse_args()
    terms = privacy.load_local_terms()
    counts: Counter = Counter()
    rows, notes = zip(*(build(item, terms, counts) for item in json.loads(args.spec.read_text(encoding="utf-8"))))
    if args.review:
        parts = []
        for row in rows:
            parts.append(f"# {row['title']}（{row['platform']}，{row['message_count']} 条）\n")
            parts += [f"## [{i}] {m['speaker']}\n\n{m['content']}\n" for i, m in enumerate(row["messages"])]
        args.review.write_text("\n".join(parts), encoding="utf-8")
    else:
        lines = lambda items: "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items)  # noqa: E731
        Path(f"{args.out}_manifest.jsonl").write_text(lines(rows), encoding="utf-8")
        Path(f"{args.out}_annotations.jsonl").write_text(lines(notes), encoding="utf-8")
    print("已隐去：" + ("，".join(f"{k} {v}" for k, v in counts.most_common()) or "无"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
