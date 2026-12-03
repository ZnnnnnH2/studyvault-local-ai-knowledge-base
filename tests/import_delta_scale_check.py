"""Measure review latency for a long real-format import using a temporary database."""
import argparse
import json
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from import_scale_check import app,TestClient


def make_file(total):
    records=[{"type":"session_meta","payload":{"id":"delta-size-benchmark"}}]
    records.extend({"type":"response_item","payload":{"role":"assistant" if n%2 else "user","id":f"m{n}",
        "content":f"数据库讨论第 {n+1} 条。"+"比较事务快照、主外键与多表连接。"*10}} for n in range(total))
    return "\n".join(json.dumps(r,ensure_ascii=False,separators=(",",":")) for r in records).encode()


def measure(action,rounds):
    elapsed=[]
    for _ in range(rounds):
        start=time.perf_counter()
        output=action()
        elapsed.append(1000*(time.perf_counter()-start))
    return output,{"median_ms":round(statistics.median(elapsed),2),"max_ms":round(max(elapsed),2)}


def run(count,amount,rounds):
    with tempfile.TemporaryDirectory(prefix="studyvault-diff-scale-") as tmp,patch.object(app,"DB_PATH",Path(tmp)/"db.sqlite3"),TestClient(app.app) as client:
        before=Path(tmp)/"baseline.jsonl"
        before.write_bytes(make_file(count))
        first=app.import_export_file(before,"Codex")[0]
        complete=make_file(count+amount)
        preview=client.post("/api/import/preview",data={"page_size":"24"},files={"files":("extension.jsonl",complete)})
        preview.raise_for_status()
        token=preview.json()["token"]
        route=f"/api/import/previews/{token}/candidates/0/changes"
        results={"existing_messages":count,"appended":amount,"rounds":rounds}
        def fetch(url,params):
            result=client.get(url,params=params)
            result.raise_for_status()
            return result
        page,results["first_preview_detail"]=measure(lambda:fetch(route,{"category":"ADDED","limit":18}),1)
        assert page.json()["counts"]["MATCHED"]==count
        page,results["preview_page"]=measure(lambda:fetch(route,{"category":"MATCHED","limit":18,"offset":count-18}),rounds)
        assert page.json()["items"][0]["seq_no"]==count-17
        results["preview_page"]["bytes"]=len(page.content)
        parsed=app.parse_file(before,"Codex")[0]
        parsed["messages"]=parsed["messages"][-2:]
        with app.connect() as db:
            tiny,results["two_known_ids"]=measure(lambda:app.import_history.plan(db,first["conversation_id"],parsed),rounds)
            assert tiny["status"]=="DUPLICATE" and len(tiny["ids"])==2
        path=Path(tmp)/"extension.jsonl"
        path.write_bytes(complete)
        updated,results["commit_extension"]=measure(lambda:app.import_export_file(path,"Codex")[0],1)
        history=f"/api/history/receipts/{updated['receipt_id']}/changes"
        saved,results["history_page"]=measure(lambda:fetch(history,{"category":"ADDED","limit":18}),rounds)
        assert saved.json()["total"]==amount and saved.json()["counts"]["MATCHED"]==count
        results["history_page"]["bytes"]=len(saved.content)
        selected=saved.json()["items"][0]["message_id"]
        event,results["message_timeline"]=measure(lambda:fetch(f"/api/history/messages/{selected}/sources",{}),rounds)
        assert event.json()["source_batches"]==1
        with app.connect() as db:
            assert db.execute("SELECT count(*) FROM import_receipt_row").fetchone()[0]==count*2+amount
            assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return results


def shared_hidden_parents(count,rounds):
    """Many visible sibling responses share a long, filtered tool transcript."""
    question={"author":{"role":"user"},"content":{"content_type":"text","parts":["数据库"]},"metadata":{}}
    mapping={"root":{"parent":None,"message":question}}
    for i in range(count):
        mapping[f"h{i}"]={"parent":f"h{i-1}" if i else "root","message":None}
    for i in range(count):
        mapping[f"a{i}"]={"parent":f"h{count-1}","message":{"author":{"role":"assistant"},
                          "content":{"content_type":"text","parts":["课堂回答"]},"metadata":{}}}
    tree={"mapping":mapping,"current_node":"a0"}
    (messages,nodes),timing=measure(lambda:app.chatgpt_tree(tree),rounds)
    assert len(messages)==2 and len(nodes)==count+1
    assert all(n["parent"]=="root" for n in nodes if n["key"]!="root")
    assert [n["key"] for n in nodes]==[n["key"] for n in app.chatgpt_tree({**tree,"mapping":dict(reversed(mapping.items()))})[1]]
    return {"shared_hidden_parents":count,"visible_answers":count,"projection":timing}


if __name__=="__main__":
    args=argparse.ArgumentParser()
    args.add_argument("--messages",type=int,default=12000)
    args.add_argument("--append",type=int,default=300)
    args.add_argument("--rounds",type=int,default=9)
    args.add_argument("--shared-hidden-parents",type=int,help="Measure visible-parent projection on a shared hidden chain")
    opts=args.parse_args()
    result=shared_hidden_parents(opts.shared_hidden_parents,opts.rounds) if opts.shared_hidden_parents else run(opts.messages,opts.append,opts.rounds)
    print(json.dumps(result,indent=2))
