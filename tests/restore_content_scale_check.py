"""Measure live-work verification on a large synthetic backup and a concurrent reader."""
import argparse
import json
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
from browser_check import app,serve
import backup_store
from study_packet_scale_check import seed


def measured_request(client,action):
    started,finished=threading.Event(),threading.Event()
    original=backup_store.learning_signatures
    elapsed=[]
    def observe(db):
        mark=time.perf_counter()
        started.set()
        try:
            return original(db)
        finally:
            elapsed.append(round(1000*(time.perf_counter()-mark),2))
            finished.set()
    with patch.object(backup_store,"learning_signatures",observe),ThreadPoolExecutor(2) as pool:
        mark=time.perf_counter()
        pending=pool.submit(action)
        assert started.wait(90),"未进入资料核对"
        probes=[]
        while not finished.is_set():
            t=time.perf_counter()
            client.get("/api/summary").raise_for_status()
            if not finished.is_set():
                probes.append(round(1000*(time.perf_counter()-t),2))
            time.sleep(.01)
        result=pending.result(timeout=90)
    return result,{"seconds":round(time.perf_counter()-mark,3),"scan_ms":elapsed,
                   "completed_reads_during_scan":len(probes),"max_read_ms":max(probes,default=0)}


def verify(records,words):
    with tempfile.TemporaryDirectory(prefix="studyvault-restore-content-") as folder,serve(Path(folder)/"personal.db") as url:
        seed(records,words)
        with httpx.Client(base_url=url,timeout=120,trust_env=False) as client:
            blob=client.get("/api/backup").content
            preview,t_preview=measured_request(client,lambda:client.post("/api/backup/preview",files={"file":("course.db",blob)}))
            preview.raise_for_status()
            token=preview.json()["token"]
            with app.connect() as db:
                card=db.execute("SELECT review_card_id FROM review_card LIMIT 1").fetchone()[0]
            client.patch(f"/api/reviews/cards/{card}",json={"answer":"预览后另一个窗口写入的新答案"}).raise_for_status()
            replaced,t_check=measured_request(client,lambda:client.post("/api/backup/restore",json={"token":token}))
            assert replaced.status_code==409,replaced.text[:300]
            latest=replaced.json()["detail"]["preview"]
            assert "review_card" in latest["changed_since_preview"] and latest["current_counts"]["message"]==records
            assert client.get("/api/backup/safety").json()["latest"] is None
            allowed=client.post("/api/backup/restore",json={"token":latest["token"]})
            allowed.raise_for_status()
            assert allowed.json()["counts"]["message"]==records
            with app.connect() as db:
                assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok" and not db.execute("PRAGMA foreign_key_check").fetchall()
            return {"messages":records,"upload_bytes":len(blob),"preview":t_preview,"stale_confirmation":t_check,
                    "changed_tables":latest["changed_since_preview"],"renewed_confirmation":allowed.status_code}


if __name__=="__main__":
    flags=argparse.ArgumentParser(description=__doc__)
    flags.add_argument("--messages",type=int,default=12000)
    flags.add_argument("--words",type=int,default=120)
    args=flags.parse_args()
    print(json.dumps(verify(args.messages,args.words),indent=2))
