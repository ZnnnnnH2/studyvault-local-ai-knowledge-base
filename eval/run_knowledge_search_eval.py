"""Rank paraphrases against the bundled corpus, with a separate held-out set.

Run with --local-model to build the complete temporary bge-m3 index and score
the same cases. Pass --json for machine-readable per-case evidence.
"""
import argparse
import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app

CASES = [json.loads(line) for line in Path(__file__).with_name("knowledge_search_cases.jsonl")
         .read_text(encoding="utf-8").splitlines() if line.strip()]


def metrics(rows):
    ranks = [row["first_relevant_rank"] for row in rows]
    times = sorted(row["elapsed_ms"] for row in rows)
    return {"queries":len(rows), "hit_at_5":sum(r is not None for r in ranks)/len(ranks),
            "mrr_at_5":sum(1/r for r in ranks if r)/len(ranks), "p50_ms":round(statistics.median(times),1),
            "p95_ms":times[math.ceil(.95*len(times))-1]}


def evaluate(client, path, vector=False):
    rows = []
    for case in CASES:
        started = time.perf_counter()
        response = client.get(path, params={"q":case["query"],"limit":5})
        elapsed = round(1000*(time.perf_counter()-started),1)
        response.raise_for_status()
        result = response.json()
        if vector and result.get("retrieval") != "vector+lexical":
            raise RuntimeError("本次请求未执行本机向量检索")
        titles = [item["title"] for item in result["items"]]
        rank = next((i for i, title in enumerate(titles,1) if title in case["expected_titles"]), None)
        rows.append({**case,"top_5":titles,"first_relevant_rank":rank,"elapsed_ms":elapsed})
    return {"all":metrics(rows), "development":metrics([r for r in rows if r["split"]=="开发"]),
            "held_out":metrics([r for r in rows if r["split"]=="留出"]),"cases":rows}


def run(local_model):
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-retrieval-eval-") as tmp:
            app.DB_PATH = Path(tmp)/"demo.sqlite3"
            counts = app.restore_bundled()["counts"]
            with app.connect() as db:
                titles = {r[0] for r in db.execute("SELECT title FROM conversation WHERE owner_id=?", (app.DEMO_USER_ID,))}
                missing = {t for case in CASES for t in case["expected_titles"]} - titles
                if missing:
                    raise ValueError(f"演示语料中缺少标注标题 {sorted(missing)}")
            with TestClient(app.app) as client:
                result = {"conversations":counts["conversation"],"messages":counts["message"],"queries":len(CASES),
                          "keyword":evaluate(client,"/api/conversations"),
                          "concept_lexical":evaluate(client,"/api/knowledge/search")}
                if local_model:
                    started = time.perf_counter()
                    previous = -1
                    while True:
                        response=client.post("/api/knowledge/index")
                        response.raise_for_status()
                        status=response.json()
                        if status["indexed"]>=status["total"]:
                            break
                        if status["indexed"] <= previous:
                            raise RuntimeError("索引未向前推进，无法评估完整语料")
                        previous = status["indexed"]
                    result["indexed_messages"] = status["indexed"]
                    result["index_time_seconds"] = round(time.perf_counter()-started,2)
                    result["vector_hybrid"] = evaluate(client,"/api/knowledge/search",vector=True)
                return result
    finally:
        app.DB_PATH = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-model",action="store_true")
    parser.add_argument("--json",action="store_true")
    args = parser.parse_args()
    results = run(args.local_model)
    if args.json:
        print(json.dumps(results,ensure_ascii=False,indent=2))
    else:
        print(f"{results['queries']} queries, {results['conversations']} conversations, {results['messages']} messages")
        for name in ("keyword","concept_lexical","vector_hybrid"):
            if name in results:
                data = results[name]
                print(f"{name}  Hit@5={data['all']['hit_at_5']:.3f}  MRR@5={data['all']['mrr_at_5']:.3f}  "
                      f"ranks={[r['first_relevant_rank'] for r in data['cases']]}")
