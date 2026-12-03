"""Measure scoped literal search on the project's replicated course messages."""
import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app
from benchmark_knowledge import backup, replicate
from folder_messages import MEMBERS, VISIBLE


def run(args):
    original=app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-folder-lookup-scale-") as tmp:
            directory=Path(tmp)
            app.DB_PATH=directory/"synthetic.sqlite3"
            if args.from_fixture:
                backup(args.from_fixture,app.DB_PATH)
            else:
                app.restore_bundled()
                replicate(directory,args.copies)
            with TestClient(app.app) as client:
                with app.connect() as db:
                    fid=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'综合复习合集','综合复习合集')").lastrowid
                    db.execute("INSERT INTO topic_folder_message(folder_id,message_id) SELECT ?,message_id FROM message",(fid,))
                    course=db.execute("SELECT course_id FROM course WHERE course_code='DB'").fetchone()[0]
                    total=db.execute("SELECT COUNT(*) FROM topic_folder_message WHERE folder_id=?", (fid,)).fetchone()[0]
                    plan=[r["detail"] for r in db.execute("EXPLAIN QUERY PLAN SELECT m.message_id "+MEMBERS+VISIBLE+
                          " ORDER BY fm.added_at DESC,fm.message_id DESC LIMIT 12",(fid,app.DEMO_USER_ID))]
                queries={"all":{}, "rare":{"q":"icp 条件下推"}, "one_char":{"q":"锁"}, "course":{"course_id":course},
                         "course_and_term":{"q":"索引","course_id":course}, "missing":{"q":"这个专有词不存在于样例资料"}}
                result={"collected_messages":total,"rounds":args.rounds,"order_query_plan":plan,"queries":{}}
                for key,params in queries.items():
                    times=[]
                    for _ in range(args.rounds):
                        start=time.perf_counter()
                        response=client.get(f"/api/knowledge/folders/{fid}",params={"limit":12,**params})
                        response.raise_for_status()
                        times.append(round((time.perf_counter()-start)*1000,2))
                    result["queries"][key]={"total":response.json()["total"],"median_ms":statistics.median(times),"times_ms":times}
                return result
    finally:
        app.DB_PATH=original


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copies",type=int,default=20,choices=range(1,101),metavar="1..100")
    parser.add_argument("--from-fixture",type=Path)
    parser.add_argument("--rounds",type=int,default=7,choices=range(1,22),metavar="1..21")
    print(json.dumps(run(parser.parse_args()),ensure_ascii=False,indent=2))
