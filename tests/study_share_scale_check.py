"""Measure the source picker, scoped evidence and privacy review on generated local data."""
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
from support import write_bundle


def seed(db):
    template = db.execute("SELECT owner_id,course_id,source_id,import_job_id FROM conversation LIMIT 1").fetchone()
    first = db.execute("SELECT MAX(conversation_id)+1 FROM conversation").fetchone()[0]
    db.executemany("""INSERT INTO conversation(conversation_id,owner_id,course_id,source_id,import_job_id,
                     source_conversation_id,title) VALUES(?,?,?,?,?,?,?)""",
                   ((first+i, *template, f"scale-{i}", f"课程讨论 {i}") for i in range(1000)))
    db.executemany("INSERT INTO message(conversation_id,seq_no,speaker,content) VALUES(?,?,'assistant',?)",
                   ((first+i, j+1, "合成复习记录。" * 22 + ("幻读测试关键词" if j==18 else "事务。"))
                    for i in range(1000) for j in range(20)))
    db.executemany("INSERT INTO study_material(owner_id,title,content) VALUES(1,?,?)",
                   ((f"普通讲义 {i}", "课程单元。" * 80 + "关系模型。") for i in range(3000)))
    long_ids = []
    for i in range(32):
        body = ("这里记录本次复习内容，按主题阅读对应讲义。\n" * 7000)[:149900]
        body += f"\n校验无损分解时，第 {i} 份说明补充了本例的验证条件。"
        long_ids.append(db.execute("INSERT INTO study_material(owner_id,title,content) VALUES(1,?,?)",
                                   (f"长讲义 {i}", body)).lastrowid)
    privacy = " ".join(f"学习记录 a{i}@example.org" for i in range(5000))
    privacy_id = db.execute("INSERT INTO study_material(owner_id,title,content) VALUES(1,?,?)",
                            ("合成隐私样本",privacy)).lastrowid
    return long_ids, privacy_id


def measure(request, verify, repetitions=3):
    durations = []
    for _ in range(repetitions):
        start = time.perf_counter()
        response = request()
        response.raise_for_status()
        data = response.json()
        durations.append((time.perf_counter()-start)*1000)
        verify(data)
    return {"median_ms": round(statistics.median(durations),1), "bytes": len(response.content)}


def main():
    with tempfile.TemporaryDirectory(prefix="studyvault-source-scale-") as folder:
        root = Path(folder)
        with patch.object(app,"DB_PATH",root/"personal.db"):
            app.restore_bundled(*write_bundle(root))
            with app.connect() as db:
                long_ids, privacy_id = seed(db)
            with TestClient(app.app) as client:
                def check_catalog(data):
                    assert data["total"] == 1000 and len(data["items"]) == 8
                    assert all("幻读测试关键词" in i["snippet"] for i in data["items"])
                def check_answer(data):
                    assert len({c["id"] for c in data["citations"]}) == 5
                    assert all(c["id"] in long_ids and "无损分解" in c["quote"] for c in data["citations"])
                def check_review(data):
                    assert data["pending"] == 5000 and not data["ready"]
                entry = {"kind":"material","id":privacy_id,"scope":"whole"}
                cached = client.post("/api/study/preview",json={"entries":[entry],"known":{}}).json()["items"][0]["basis"]
                print(json.dumps({
                    "conversation_count": 1000, "generated_messages": 20000,
                    "material_count": 3033, "selected_long_sources": 32,
                    "body_search": measure(lambda: client.get("/api/study/sources", params={
                        "kind":"conversation","q":"幻读测试关键词","limit":8,"offset":504}), check_catalog),
                    "long_evidence": measure(lambda: client.post("/api/study/ask",json={
                        "question":"校验无损分解", "sources":[{"kind":"material","id":i} for i in long_ids]}),check_answer),
                    "privacy_5000": measure(lambda: client.post("/api/study/preview",json={
                        "entries":[entry]}),check_review),
                    "privacy_5000_recheck": measure(lambda: client.post("/api/study/preview",json={
                        "entries":[entry],"known":{f"material:{privacy_id}":cached}}),check_review)
                }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
