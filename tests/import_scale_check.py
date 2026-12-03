"""Measure multi-file preview, import and provenance on an isolated, repeatable medium-size export."""
import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app


def export(file_index, count, length):
    chats = []
    for i in range(count):
        identity = f"scale-{file_index:02}-{i:03}"
        mapping = {}
        for turn in range(length):
            key = f"n{turn}"
            mapping[key] = {"parent": f"n{turn-1}" if turn else None,
                "children": [f"n{turn+1}"] if turn + 1 < length else [],
                "message": {"author": {"role": "assistant" if turn % 2 else "user"},
                    "content": {"content_type": "text", "parts": [f"课程练习 {identity} 第 {turn+1} 条：复习数据库约束与索引。"]},
                    "create_time": 1750000000 + turn, "metadata": {}}}
        chats.append({"conversation_id": identity, "title": f"数据库练习 {identity}", "current_node": f"n{length-1}", "mapping": mapping})
    return json.dumps(chats, ensure_ascii=False, separators=(",", ":")).encode()


def measure(client, files, expected, compact):
    preview_start = time.perf_counter()
    preview = client.post("/api/import/preview", files=files, data={"page_size": "24"} if compact else {})
    preview.raise_for_status()
    preview_elapsed = time.perf_counter() - preview_start
    body = preview.json()
    selected = body.get("default_selected", [item["index"] for item in body["candidates"]])
    assert len(selected) == expected, (len(selected), expected)
    start = time.perf_counter()
    status = client.post("/api/import/tasks", json={"preview_token": body["token"], "selected": selected})
    status.raise_for_status()
    task = status.json()["task_id"]
    poll_sizes, poll_times = [], []
    while time.perf_counter() - start < 240:
        poll_start = time.perf_counter()
        result = client.get("/api/import/tasks/" + task, params={"compact": True} if compact else {})
        result.raise_for_status()
        poll_times.append(time.perf_counter() - poll_start)
        poll_sizes.append(len(result.content))
        state = result.json()
        if state["status"] == "completed":
            break
        time.sleep(.08)
    assert state["status"] == "completed" and state["imported"] == expected and state["failed"] == 0, state
    return {"files": len(files), "conversations": expected, "preview_seconds": round(preview_elapsed, 3),
            "preview_bytes": len(preview.content), "visible_candidates":len(body["candidates"]),
            "write_seconds": round(time.perf_counter()-start, 3), "polls": len(poll_times),
            "max_poll_bytes": max(poll_sizes), "median_poll_ms": round(1000 * statistics.median(poll_times), 1)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--files", type=int, default=8)
    parser.add_argument("--chats", type=int, default=32)
    parser.add_argument("--turns", type=int, default=36)
    args = parser.parse_args()
    assert 1 <= args.files <= 20 and args.chats >= 1 and args.turns >= 2
    files = [("files", (f"week-{i:02}.json", export(i, args.chats, args.turns))) for i in range(args.files)]
    with tempfile.TemporaryDirectory(prefix="studyvault-scale-") as workspace:
        with patch.object(app, "DB_PATH", Path(workspace) / "test.sqlite3"), TestClient(app.app) as client:
            result = measure(client, files, args.files * args.chats, args.compact)
            with app.connect() as db:
                assert db.execute("SELECT COUNT(*) FROM message").fetchone()[0] == args.files * args.chats * args.turns
                assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert not db.execute("PRAGMA foreign_key_check").fetchall()
            result["messages"] = args.files * args.chats * args.turns
            result["db_mib"] = round(app.DB_PATH.stat().st_size / (1024**2), 2)
            result["compact"] = args.compact
            print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
