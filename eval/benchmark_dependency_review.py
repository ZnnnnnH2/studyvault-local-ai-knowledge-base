"""Measure full and paged FD reports and revision-only checks on synthetic vocabulary."""
import argparse
import json
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app


def measure(client, url, params, rounds, memory):
    durations = []
    for _ in range(rounds):
        start = time.perf_counter()
        response = client.get(url, params=params)
        response.raise_for_status()
        durations.append(round((time.perf_counter()-start)*1000, 2))
    body = response.json()
    result = {"bytes": len(response.content), "median_ms": statistics.median(durations),
              "times_ms": durations, "returned_groups": len(body.get("conflicts", []))}
    if memory:
        tracemalloc.start()
        try:
            client.get(url, params=params).raise_for_status()
            result["python_peak_mib"] = round(tracemalloc.get_traced_memory()[1]/(1024*1024), 2)
        finally:
            tracemalloc.stop()
    return result


def run(args):
    old_path = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-fd-scale-") as directory:
            app.DB_PATH = Path(directory)/"benchmark.sqlite3"
            with TestClient(app.app) as client:
                with app.connect() as db:
                    courses = [r[0] for r in db.execute("SELECT course_id FROM course ORDER BY course_id LIMIT 2")]
                    db.execute("DELETE FROM knowledge_point")
                    db.executemany("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)",
                                   ((course, f"跨课程概念{i:06d}") for i in range(args.groups) for course in courses))
                    db.executemany("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)",
                                   ((courses[0], f"独立术语{i:06d}") for i in range(args.unique)))
                path = "/api/knowledge/dependencies"
                cases = {"legacy_all": (path, {}), "first_page": (path, {"limit": 8}),
                         "last_page": (path, {"limit": 8, "offset": args.groups}), "revision": (path + "/revision", {})}
                return {"sample_rows": args.groups*2+args.unique, "conflict_groups": args.groups,
                        "requests": {key: measure(client, url, params, args.rounds, args.memory)
                                     for key, (url, params) in cases.items()}}
    finally:
        app.DB_PATH = old_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", type=int, default=800)
    parser.add_argument("--unique", type=int, default=0)
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--memory", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.groups <= 100000 or not 0 <= args.unique <= 100000 or not 1 <= args.rounds <= 21:
        parser.error("groups must be 1..100000, unique 0..100000, rounds 1..21")
    print(json.dumps(run(args), ensure_ascii=False, indent=2))
