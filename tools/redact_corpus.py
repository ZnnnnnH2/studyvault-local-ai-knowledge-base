"""发布语料前的脱敏和检查。

    # 脱敏：读会话快照（每行一段会话，messages 里是 speaker/content），写出脱敏后的副本
    uv run python tools/redact_corpus.py redact IN.jsonl OUT.jsonl

    # 检查：扫描文件，凭据、个人信息或本机词表命中时列出位置并以 1 退出
    uv run python tools/redact_corpus.py check staging/*.jsonl docs/*.md

两步都会读本机词表 .private_terms.local（被 .gitignore 排除，每行一个词，
写真实姓名、学校、主机名、项目代号这类规则认不出的词）。词表本身不能提交。
检查只打印命中的种类、文件和行号，不打印命中的原文。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import privacy  # noqa: E402

TEXT_FIELDS = ("title", "summary")


def redact_row(row: dict, terms: list[str], counts: Counter) -> dict:
    def clean(text: str) -> str:
        out, labels = privacy.redact(text, terms)
        counts.update(labels)
        return out
    row = dict(row)
    for field in TEXT_FIELDS:
        if isinstance(row.get(field), str):
            row[field] = clean(row[field])
    row["messages"] = [{**m, "content": clean(m["content"])} for m in row.get("messages", [])]
    return row


def redact_file(src: Path, dst: Path, terms: list[str]) -> Counter:
    counts: Counter = Counter()
    rows = [json.loads(line) for line in src.read_text(encoding="utf-8").splitlines() if line.strip()]
    dst.write_text("".join(json.dumps(redact_row(r, terms, counts), ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return counts


def findings(text: str, terms: list[str]) -> list[tuple[int, str]]:
    """(line number, kind) for every leftover secret, identifier or local term."""
    hits = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if privacy.scrub_credentials(line) != line:
            hits.append((line_no, "凭据"))
        hits += [(line_no, label) for _, _, label in privacy.personal_spans(line)]
        lowered = line.lower()
        hits += [(line_no, "本机词表") for term in terms if term.lower() in lowered]
    return hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("redact")
    r.add_argument("src", type=Path)
    r.add_argument("dst", type=Path)
    c = sub.add_parser("check")
    c.add_argument("paths", nargs="+", type=Path)
    c.add_argument("--allow", action="append", default=[], help="允许出现的种类，例如 --allow 邮箱")
    parser.add_argument("--terms", type=Path, help="本机词表路径，默认 .private_terms.local")
    args = parser.parse_args(argv)
    terms = privacy.load_local_terms(args.terms)
    if not terms:
        print("提示：没有本机词表，真实姓名、学校这类词只能靠人工检查", file=sys.stderr)
    if args.command == "redact":
        counts = redact_file(args.src, args.dst, terms)
        print("已隐去：" + ("，".join(f"{k} {v}" for k, v in counts.most_common()) or "无"))
        return 0
    bad = 0
    for path in args.paths:
        if not path.is_file():
            continue
        hits = [(n, kind) for n, kind in findings(path.read_text(encoding="utf-8", errors="replace"), terms)
                if kind not in args.allow]
        for n, kind in hits:
            print(f"{path}:{n}\t{kind}")
        bad += len(hits)
    print(f"共 {bad} 处" if bad else "未发现", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
