"""Compare ordering on the fixed development positives through the real search API."""
import argparse
import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from run_knowledge_relevance_eval import app, index, load_cases


def search(client, query):
    reply = client.get("/api/knowledge/search", params={"q": query, "limit": 100})
    reply.raise_for_status()
    result = reply.json()
    if result["total"] > len(result["items"]):
        raise ValueError("排序对照应在随附的 90 会话语料上读取全部主要候选")
    return result["items"]


def compare(fixture):
    cases = [c for c in load_cases("development") if c["expected_titles"]]
    original = app.DB_PATH
    report = {key: [] for key in ("best_vector", "rrf_60", "conversation")}
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-rankers-") as temporary:
            app.DB_PATH = Path(temporary) / "synthetic.sqlite3"
            app.restore_bundled()
            with TestClient(app.app) as client:
                lexical = {
                    case["id"]: {row["conversation_id"]: i for i, row in enumerate(search(client, case["query"]), 1)}
                    for case in cases
                }
                index(client, fixture)
                for case in cases:
                    results = search(client, case["query"])
                    dense = sorted(results, key=lambda r: max(s["cosine"] for s in r["ranking_evidence"]["supporting_messages"]),
                                   reverse=True)
                    dense_ranks = {row["conversation_id"]: i for i, row in enumerate(dense, 1)}
                    term_ranks = lexical[case["id"]]
                    def rrf(row):
                        cid = row["conversation_id"]
                        return 1 / (60 + dense_ranks[cid]) + (1 / (60 + term_ranks[cid]) if cid in term_ranks else 0)
                    for name, ordered in (("best_vector", dense), ("rrf_60", sorted(results, key=rrf, reverse=True)),
                                          ("conversation", results)):
                        rank = next((i for i, r in enumerate(ordered[:5], 1) if r["title"] in case["expected_titles"]), None)
                        report[name].append({"id": case["id"], "rank_at_5": rank})
    finally:
        app.DB_PATH = original
    return {name: {"hit_5": sum(r["rank_at_5"] is not None for r in rows),
                   "mrr_5": round(sum(1 / r["rank_at_5"] for r in rows if r["rank_at_5"]) / len(rows), 4),
                   "cases": rows} for name, rows in report.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vector-fixture", type=Path, help="可选同模型同原文的合成消息向量库，默认在临时数据库建索引")
    args = parser.parse_args()
    print(json.dumps(compare(args.vector_fixture), ensure_ascii=False, indent=2))
