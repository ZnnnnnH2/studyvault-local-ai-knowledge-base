"""Measure a local ZIP preview, select three sources and verify their original member names."""
import argparse
import gc
import json
import sys
import tempfile
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import app
import chatgpt_archive
from import_scale_check import export


def write_archive(path,chats,turns,words):
    size = 0
    with ZipFile(path,'w',ZIP_DEFLATED,compresslevel=1) as archive:
        for part in range(3):
            with archive.open(f'conversations-{part+1:03}.json','w') as target:
                target.write(b'[')
                size+=2
                for chat_number in range(chats):
                    chat=json.loads(export(part,1,turns))[0]
                    chat['conversation_id']=f'zip-{part}-{chat_number}'
                    chat['title']=f'事务隔离 · 第 {part+1} 组第 {chat_number+1} 题'
                    for turn,node in enumerate(chat['mapping'].values()):
                        node['message']['content']['parts']=[f'会话 {chat_number} 消息 {turn}。'+
                            ('并发事务读取课程成绩时，需要判断可重复读的快照范围。\n'*words)]
                    record=json.dumps(chat,ensure_ascii=False,separators=(',',':')).encode()
                    if chat_number:
                        target.write(b',')
                        size+=1
                    target.write(record)
                    size+=len(record)
                target.write(b']')
        with archive.open('files/lecture-assets.dat','w') as target:
            for _ in range(48):
                target.write(b'0'*(512*1024))
        archive.writestr('user.json',b'{"account":"skipped"}')
    return size


def measure(chats,turns,words):
    with tempfile.TemporaryDirectory(prefix='studyvault-zip-scale-') as temp:
        folder=Path(temp)
        path=folder/'期末导出.zip'
        size=write_archive(path,chats,turns,words)
        assert size<chatgpt_archive.MAX_BATCH_BYTES
        with patch.object(app,'DB_PATH',folder/'personal.db'),TestClient(app.app) as client:
            gc.collect()
            spool_files=set()
            write=chatgpt_archive.store_parsed
            def record_path(stream,parsed):
                spool_files.add(Path(stream.name))
                return write(stream,parsed)
            with patch.object(chatgpt_archive,'store_parsed',record_path),ThreadPoolExecutor(1) as pool,path.open('rb') as source:
                tracemalloc.start()
                began=time.perf_counter()
                job=pool.submit(client.post,'/api/import/preview',files=[('files',(path.name,source))],data={'page_size':'12'})
                probes=[]
                while not job.done():
                    t=time.perf_counter()
                    client.get('/api/summary').raise_for_status()
                    probes.append(time.perf_counter()-t)
                    time.sleep(.05)
                response=job.result()
                elapsed=time.perf_counter()-began
                retained,peak=tracemalloc.get_traced_memory()
                tracemalloc.stop()
            response.raise_for_status()
            result=response.json()
            assert result['total']==chats*3 and len(result['candidates'])==12
            assert result['archives'][0]=={'name':path.name,'members':3,'ignored_files':2,'conversation_bytes':size}
            assert len(spool_files)==1
            spool=spool_files.pop()
            stored=spool.stat().st_size
            selected=[0,chats,chats*3-1]
            for index in selected:
                details=client.get(f"/api/import/previews/{result['token']}/candidates/{index}/changes").json()
                assert details['counts']['ADDED']==turns
            response=client.post('/api/import/tasks',json={'preview_token':result['token'],'selected':selected})
            response.raise_for_status()
            tid=response.json()['task_id']
            deadline=time.monotonic()+30
            while time.monotonic()<deadline:
                state=client.get('/api/import/tasks/'+tid).json()
                if state['status']=='completed':
                    break
                time.sleep(.02)
            assert (state['status'],state['imported'],state['added_messages'])==('completed',3,3*turns)
            assert not spool.exists()
            for part,row in enumerate(state['results'],1):
                receipt=client.get(f"/api/history/receipts/{row['receipt_id']}/changes").json()
                assert receipt['member_name']==f'conversations-{part:03}.json' and receipt['archive_name']==path.name
            with app.connect() as db:
                assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
                assert not db.execute('PRAGMA foreign_key_check').fetchall()
            return {'archive_bytes':path.stat().st_size,'conversation_bytes':size,'ignored_attachment_bytes':24*1024**2,
                    'projected_bytes_in_temporary_file':stored,'temporary_file_released':True,'conversations':result['total'],
                    'messages':result['total']*turns,'visible_candidates':12,'imported_messages':3*turns,
                    'preview_seconds':round(elapsed,3),'peak_python_bytes':peak,'retained_python_bytes':retained,
                    'concurrent_summary_requests':len(probes),'max_summary_ms':round(max(probes)*1000,2)}


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--chats-per-shard',type=int,default=90)
    cli.add_argument('--turns',type=int,default=12)
    cli.add_argument('--words',type=int,default=70,help='repeated lines per synthetic message')
    args=cli.parse_args()
    assert args.chats_per_shard>=4 and args.turns>=2 and args.words>=1
    print(json.dumps(measure(args.chats_per_shard,args.turns,args.words),indent=2))
