"""Measure one large synthetic Q&A tree, including a cold legacy cache and key invalidation."""
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import app
from support import write_bundle


def main():
    with tempfile.TemporaryDirectory(prefix="studyvault-qa-tree-") as directory:
        root=Path(directory)
        with patch.object(app,"DB_PATH",root/"history.db"), TestClient(app.app) as client:
            app.restore_bundled(*write_bundle(root))
            response=json.dumps({"answer":"事务"*1000,"citations":[{"quote":"外键"*125,"prefix":"测"*30,"suffix":"试"*30}]*5},ensure_ascii=False)
            sources=json.dumps([{"kind":"material","id":1,"title":"期末复习","source_key":"0"*32}]*15,ensure_ascii=False)
            def node(i):
                parent=None if i==1 else 1
                return (1,parent,parent,str(i),"f"*64,f"问题 {i}",sources,response)
            with app.connect() as db:
                db.executemany("""INSERT INTO qa_turn(owner_id,root_id,parent_id,request_key,request_hash,question,sources_json,response_json)
                                  VALUES(?,?,?,?,?,?,?,?)""",(node(i) for i in range(1,5001)))
            runs=[]
            for _ in range(5):
                begin=time.perf_counter()
                result=client.get("/api/study/threads/1")
                result.raise_for_status()
                runs.append(round(1000*(time.perf_counter()-begin),1))
                nodes=result.json()["nodes"]
                assert len(nodes)==5000 and len({r["turn_key"] for r in nodes})==5000
            root_key=nodes[0]["turn_key"]
            compact=client.get("/api/study/threads/1",params={"turn_key":root_key,"compact":True}).json()
            assert compact["browse"] and compact["total"]==5000 and not compact["nodes"]
            src="/api/study/threads/1/browse"
            pages=[]
            for _ in range(5):
                begin=time.perf_counter()
                page=client.get(src,params={"turn_key":root_key,"offset":4980})
                assert page.is_success and page.json()["items"][-1]["turn_id"]==5000
                pages.append(1000*(time.perf_counter()-begin))
            search=client.get(src,params={"turn_key":root_key,"q":"问题 4999"}).json()
            assert search["total"]==1 and search["items"][0]["turn_id"]==4999
            last=nodes[-1]
            with app.connect() as db:
                assert db.execute("SELECT COUNT(*) FROM study_turn_identity").fetchone()[0]==5000
                db.execute("UPDATE qa_turn SET question='勘误',response_json=? WHERE turn_id=?",
                           (json.dumps({"answer":"更新后的合成证据","citations":[]}),last["turn_id"]))
            path=f"/api/study/turns/{last['turn_id']}"
            assert client.get(path,params={"turn_key":last["turn_key"]}).status_code==409
            latest=client.get("/api/study/threads/1").json()["nodes"][-1]
            assert latest["turn_key"]!=last["turn_key"] and client.get(path,params={"turn_key":latest["turn_key"]}).is_success
            print(json.dumps({"turns":len(nodes),"outline_bytes":len(result.content),"cold_ms":runs[0],
                              "warm_median_ms":round(statistics.median(runs[1:]),1),
                              "last_page_ms":round(statistics.median(pages),1),"last_page_bytes":len(page.content)}))


if __name__=="__main__":
    main()
