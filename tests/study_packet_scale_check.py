"""Real localhost HTTP measurements while a large synthetic Markdown packet is generated."""
import argparse
import asyncio
import hashlib
import io
import json
import random
import statistics
import tempfile
import threading
import time
import tracemalloc
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

import httpx

from browser_check import app,serve
import study_packet


def seed(count,words):
    rng=random.Random(202612)
    terms="外键 主键 索引 快照 事务 隔离 投影 选择 连接 并发 锁 关系 范式 分组 依赖 存储 候选码 原子性 持久性 完整性".split()
    messages=[{"speaker":"assistant" if i%2 else "user","content":f"第 {i+1} 条数据库摘录。"+' '.join(rng.choices(terms,k=words)),
               "created_at":None,"external_key":f"packet-{i}"} for i in range(count)]
    parsed={"path":"synthetic-packet.jsonl","source_id":"packet-scale","title":"课程复习摘录","started_at":None,"messages":messages}
    cid=app.import_parsed(parsed,"Codex")["conversation_id"]
    with app.connect() as db:
        fid=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'大夹回归样本','packet-scale')").lastrowid
        db.execute("INSERT INTO topic_folder_message(folder_id,message_id) SELECT ?,message_id FROM message WHERE conversation_id=?",(fid,cid))
        db.execute("""INSERT INTO annotation(message_id,author_id,annotation_type,content)
                     SELECT message_id,1,'NOTE','合成笔记' FROM message WHERE conversation_id=? AND seq_no%50=0""",(cid,))
        db.execute("""INSERT INTO review_card(message_id,owner_id,question,answer,due_at)
                     SELECT message_id,1,'回忆候选键','满足最小性的超键',CURRENT_TIMESTAMP FROM message WHERE conversation_id=? AND seq_no%80=0""",(cid,))
    return fid


def verify(body,expected,counts):
    digest=hashlib.sha256()
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert len(archive.infolist())==counts["files"]
        for member in archive.infolist():
            text=archive.read(member)
            digest.update(member.filename.encode()+b"\0"+len(text).to_bytes(8,"big"))
            digest.update(text)
    assert digest.hexdigest()==expected


def measure(client,endpoint,body):
    started,finished=threading.Event(),threading.Event()
    real=study_packet.collect
    def observe(*args,**kwargs):
        started.set()
        try:
            return real(*args,**kwargs)
        finally:
            finished.set()
    with patch.object(study_packet,"collect",observe),ThreadPoolExecutor(max_workers=2) as pool:
        t=time.perf_counter()
        request=pool.submit(client.post,endpoint,json=body)
        assert started.wait(10)
        waits,early=[],0
        while not finished.is_set():
            mark=time.perf_counter()
            response=client.get("/api/summary")
            response.raise_for_status()
            waits.append(1000*(time.perf_counter()-mark))
            early+=not finished.is_set()
            time.sleep(.015)
        response=request.result(timeout=120)
        duration=time.perf_counter()-t
        response.raise_for_status()
    return response,{"seconds":round(duration,3),"probes":len(waits),"completed_during_collect":early,
                     "max_probe_ms":round(max(waits,default=0),2),"median_probe_ms":round(statistics.median(waits),2) if waits else 0}


async def close_during_render(url,endpoint,body):
    """Cut the real HTTP connection after the worker formats its first selected message."""
    started,release,finished=threading.Event(),threading.Event(),threading.Event()
    events=[]
    calls=0
    real_quote,real_collect=study_packet.quote_body,study_packet.collect
    def quote(text):
        nonlocal calls
        calls+=1
        if calls==1:
            started.set()
            if not release.wait(8):
                raise TimeoutError("未释放取消连接测试")
        return real_quote(text)
    def collect(db,owner,folder,options,archive=None,stopped=None):
        events.append(stopped)
        try:
            return real_collect(db,owner,folder,options,archive,stopped)
        finally:
            finished.set()
    with patch.object(study_packet,"collect",collect),patch.object(study_packet,"quote_body",quote):
        async with httpx.AsyncClient(base_url=url,trust_env=False,timeout=30) as client:
            pending=asyncio.create_task(client.post(endpoint,json=body))
            try:
                assert await asyncio.to_thread(started.wait,5)
                pending.cancel()
                with suppress(asyncio.CancelledError):
                    await pending
                assert await asyncio.to_thread(events[0].wait,3),"服务端未观察到真实 HTTP 断开"
            finally:
                release.set()
            assert await asyncio.to_thread(finished.wait,5),"导出任务仍占用数据库快照"
    assert calls==1,calls
    return {"formatted_messages":calls,"worker_stopped":True}


def run(count,words,responsive,anki=False):
    with tempfile.TemporaryDirectory(prefix="studyvault-packet-scale-") as tmp,serve(Path(tmp)/"demo.db") as url:
        folder=seed(count,words)
        if anki:
            with app.connect() as db:
                db.execute("""INSERT INTO review_card(message_id,owner_id,question,answer,due_at)
                    SELECT m.message_id,1,'怎样复核第 '||m.seq_no||' 条？',m.content,CURRENT_TIMESTAMP
                    FROM topic_folder_message fm JOIN message m USING(message_id) WHERE fm.folder_id=?
                    ON CONFLICT(owner_id,message_id) DO NOTHING""",(folder,))
        with httpx.Client(base_url=url,trust_env=False,timeout=120) as client:
            api=f"/api/study-packets/{folder}"
            options={"sources":True,"cards":True,"notes":True}
            if anki:
                options["anki"]=True
            preview,first=measure(client,api+"/preview",options)
            result=preview.json()
            assert result["counts"]["messages"]==count and result["counts"]["sources"]==count
            if anki:
                assert result["counts"]["anki_cards"]==count
            download,second=measure(client,api+"/download",dict(**options,expected=result["fingerprint"]))
            verify(download.content,result["fingerprint"],result["counts"])
            if responsive:
                assert first["completed_during_collect"] and second["completed_during_collect"],(first,second)
            cancelled={kind:asyncio.run(close_during_render(url,api+"/"+kind,body)) for kind,body in
                       [("preview",{}),("download",{"expected":result["fingerprint"]})]}
            return {"message_count":count,"anki_cards":result["counts"].get("anki_cards",0),"zip_bytes":len(download.content),
                    "uncompressed_bytes":result["counts"]["bytes"],
                    "content_sha256":result["fingerprint"],"preview":first,"download":second,"cancelled":cancelled}


def measure_attachments(count,words):
    with tempfile.TemporaryDirectory(prefix="studyvault-packet-memory-") as temp,serve(Path(temp)/"fixture.db"):
        folder=seed(count,words)
        attachment="检查主外键约束并比较事务隔离等级。"*250
        with app.connect() as db:
            db.execute("""INSERT INTO annotation(message_id,author_id,annotation_type,content)
                          SELECT message_id,1,'NOTE',? FROM message""",(attachment,))
            db.execute("""INSERT INTO review_card(message_id,owner_id,question,answer,due_at)
                          SELECT message_id,1,'复习问题',?,'2000-01-01' FROM message WHERE 1
                          ON CONFLICT(owner_id,message_id) DO UPDATE SET answer=excluded.answer""",(attachment,))
        tracemalloc.start()
        try:
            with study_packet.packet_snapshot(app,threading.Event()) as db:
                result=study_packet.collect(db,1,folder,study_packet.PacketOptions(notes=True,cards=True,sources=True))
            peak=tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert result["counts"]["cards"]==result["counts"]["messages"]==count
        if count==3000 and words==8:
            assert result["fingerprint"]=="162662fefa8f5749ac4c0a5e81a11b6bee1536a4eb66b5da9d0f96bbdf9553bb"
        return {"message_count":count,"characters_per_long_attachment":len(attachment),"peak_python_bytes":peak,
                "markdown_bytes":result["counts"]["bytes"],"content_sha256":result["fingerprint"]}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages",type=int,default=6000)
    parser.add_argument("--words",type=int,default=180)
    parser.add_argument("--expect-responsive",action="store_true")
    parser.add_argument("--attachment-memory",action="store_true",help="Measure a preview with a long note and card on every message")
    parser.add_argument("--anki",action="store_true",help="Create one review card per selected message and include both Anki files")
    args=parser.parse_args()
    result=measure_attachments(args.messages,args.words) if args.attachment_memory else run(args.messages,args.words,args.expect_responsive,args.anki)
    print(json.dumps(result,indent=2))
