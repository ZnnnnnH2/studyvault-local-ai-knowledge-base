"""Evaluate direct-source retrieval and abstention on a frozen synthetic library."""
import argparse
import hashlib
import json
import math
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from knowledge_search import MODEL

MANIFEST = ROOT / "staging/structured_manifest_final.jsonl"
LABELS = ROOT / "eval/knowledge_relevance_cases.jsonl"
LEGACY = ROOT / "eval/knowledge_search_cases.jsonl"


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def load_cases(split):
    titles = [row["title"] for row in read_lines(MANIFEST)]
    cases = [{**row, "expected_titles": [titles[i - 1] for i in row["relevant"]]}
             for row in read_lines(LABELS)]
    for i, case in enumerate(read_lines(LEGACY), 1):
        cases.append({**case, "id": f"L{i:02d}", "split": "legacy"})
    return [case for case in cases if split == "all" or case["split"] == split]


def index(client, fixture):
    if fixture:
        with app.connect() as db:
            content = dict(db.execute("SELECT message_id,content FROM message"))
            with closing(sqlite3.connect(fixture.resolve().as_uri() + "?mode=ro", uri=True)) as src:
                rows = src.execute("""SELECT message_id,content,vector FROM message
                    JOIN message_embedding USING(message_id) WHERE model=? AND message_id<=?""",
                                   (MODEL, max(content)))
                data = [(mid, MODEL, blob) for mid, text, blob in rows if content.get(mid) == text]
            if len(data) != len(content):
                raise ValueError("现有向量库与冻结语料的消息标识、原文或模型不一致")
            db.executemany("INSERT INTO message_embedding VALUES(?,?,?)", data)
    else:
        while True:
            response = client.post("/api/knowledge/index")
            response.raise_for_status()
            result = response.json()
            if result["indexed"] >= result["total"]:
                break
    response = client.get("/api/knowledge/index")
    response.raise_for_status()
    data = response.json()
    if data["indexed"] != data["total"]:
        raise ValueError("向量索引未覆盖全部消息")
    return data["indexed"]


def evaluate(client, cases, mode):
    path = "/api/conversations" if mode == "keyword" else "/api/knowledge/search"
    results = []
    for case in cases:
        start = time.perf_counter()
        response = client.get(path, params={"q": case["query"], "limit": 5})
        elapsed = (time.perf_counter() - start) * 1000
        response.raise_for_status()
        result = response.json()
        if mode == "vector" and result.get("retrieval") != "vector+lexical":
            raise ValueError("本机模型没有参与这次检索")
        top = [row["title"] for row in result["items"]]
        rank = next((index for index, title in enumerate(top, 1) if title in case["expected_titles"]), None)
        results.append({"id": case["id"], "split": case["split"], "query": case["query"],
                        "criterion": case["criterion"], "expected_titles": case["expected_titles"],
                        "top_5": top, "rank_at_5": rank, "total": result["total"],
                        "elapsed_ms": round(elapsed, 1)})
    return results


def metrics(rows):
    positives = [r for r in rows if r["expected_titles"]]
    negatives = [r for r in rows if not r["expected_titles"]]
    times = sorted(r["elapsed_ms"] for r in rows)
    return {
        "positives": len(positives), "hit_1": sum(r["rank_at_5"] == 1 for r in positives),
        "hit_5": sum(r["rank_at_5"] is not None for r in positives),
        "mrr_5": round(sum(1 / r["rank_at_5"] for r in positives if r["rank_at_5"]) / len(positives), 4)
        if positives else None,
        "unanswerable": len(negatives), "empty": sum(r["total"] == 0 for r in negatives),
        "unrelated_returned": sum(r["total"] for r in negatives),
        "median_ms": round(statistics.median(times), 1),
        "p95_ms": times[math.ceil(len(times) * .95) - 1],
    }


def run(split, local_model, fixture):
    cases = load_cases(split)
    result = {"corpus_sha256": hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
              "labels_sha256": hashlib.sha256(LABELS.read_bytes()).hexdigest(), "modes": {}}
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-relevance-") as directory:
            app.DB_PATH = Path(directory) / "synthetic.sqlite3"
            counts = app.restore_bundled()["counts"]
            result.update(conversations=counts["conversation"], messages=counts["message"])
            with TestClient(app.app) as client:
                modes = ["keyword", "offline"] + (["vector"] if local_model or fixture else [])
                for mode in modes:
                    if mode == "vector":
                        result["model"] = MODEL
                        result["indexed"] = index(client, fixture)
                    rows = evaluate(client, cases, mode)
                    result["modes"][mode] = {
                        "metrics": {group: metrics([r for r in rows if r["split"] == group])
                                    for group in dict.fromkeys(r["split"] for r in rows)},
                        "cases": rows,
                    }
    finally:
        app.DB_PATH = original
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "holdout", "legacy", "all"), default="all")
    parser.add_argument("--local-model", action="store_true", help="在临时数据库中构建实际 bge-m3 索引并测量")
    parser.add_argument("--vector-fixture", type=Path, help="只读复用同模型、同消息标识及原文的已有向量")
    parser.add_argument("--output", type=Path, help="写出逐题原始结果，包含标注、前五名和耗时")
    parser.add_argument("--blind-holdout", action="store_true", help="终端隐藏留出集结果，供调参前封存基线")
    args = parser.parse_args()
    result = run(args.split, args.local_model, args.vector_fixture)
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, mode in result["modes"].items():
        for group, values in mode["metrics"].items():
            if group != "holdout" or not args.blind_holdout:
                print(name, group, json.dumps(values, ensure_ascii=False))
