"""Measure exact canonical/alias lookups on a temporary synthetic vocabulary."""
import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app


def run(terms, rounds):
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-vocabulary-assoc-scale-") as temporary:
            app.DB_PATH = Path(temporary) / "synthetic.sqlite3"
            app.restore_bundled()
            n_tags, n_points = terms // 2, terms - terms // 2
            with app.connect() as db:
                course, cid = db.execute("SELECT course_id,conversation_id FROM conversation ORDER BY conversation_id LIMIT 1").fetchone()
                db.executemany("INSERT INTO tag(owner_id,tag_name) VALUES(?,?)",
                               ((app.DEMO_USER_ID, f"合成分类{i:06}") for i in range(n_tags)))
                db.executemany("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)",
                               ((course, f"合成知识点{i:06}") for i in range(n_points)))
                db.execute("""INSERT INTO tag_alias(owner_id,alias_name,tag_id)
                    SELECT owner_id,'旧名'||tag_name,tag_id FROM tag WHERE tag_name LIKE '合成分类%'""")
                db.execute("""INSERT INTO knowledge_point_alias(course_id,alias_name,point_id)
                    SELECT course_id,'旧名'||point_name,point_id FROM knowledge_point WHERE point_name LIKE '合成知识点%'""")
                label = f"合成分类{n_tags-1:06}"
                tag = db.execute("SELECT tag_id FROM tag WHERE tag_name=?", (label,)).fetchone()[0]
                db.execute("INSERT INTO conversation_tag VALUES(?,?)", (cid, tag))
                counts = {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                          for name in ("tag", "knowledge_point", "tag_alias", "knowledge_point_alias")}
            timings = {}
            with TestClient(app.app) as client:
                for name, query, limit in (("absent", "音乐史上的赋格曲", 0), ("canonical", label, 0),
                                           ("alias", "旧名" + label, 0), ("alias_page", "旧名" + label, 8)):
                    samples = []
                    for _ in range(rounds):
                        start = time.perf_counter()
                        response = client.post("/api/knowledge/term-associations", json={"criteria": {"q": query}, "limit": limit})
                        response.raise_for_status()
                        samples.append(round((time.perf_counter() - start) * 1000, 1))
                    data = response.json()
                    if data["total"] != (0 if name == "absent" else 1):
                        raise AssertionError(f"基准结果不符合预期 {name}")
                    timings[name] = {"median_ms": statistics.median(samples), "samples_ms": samples,
                                     "terms": data["term_count"], "conversations": data["total"]}
            return {"fixture_added_terms": terms, "counts": counts, "rounds": rounds, "measurements": timings}
    finally:
        app.DB_PATH = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terms", type=int, default=10000, help="新增标签、知识点合计数量，每项另建一个别名")
    parser.add_argument("--rounds", type=int, choices=range(1, 21), default=7, metavar="1..20")
    args = parser.parse_args()
    if not 2 <= args.terms <= 250000:
        parser.error("--terms 范围为 2 至 250000")
    print(json.dumps(run(args.terms, args.rounds), ensure_ascii=False, indent=2))
