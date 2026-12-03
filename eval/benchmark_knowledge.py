"""Measure knowledge screens on replicated synthetic conversations, in a temporary database.

--copies 20 produces 1,800 conversations / 11,180 messages. --local-model indexes
the original 559 messages with bge-m3. Exact content copies reuse those vectors;
the timed search still scores the full enlarged collection.
"""
import argparse
import json
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app
import knowledge
import knowledge_search
from knowledge_search import MODEL


def read_corpus(name):
    return [json.loads(line) for line in (ROOT/'staging'/name).read_text(encoding='utf-8').splitlines() if line]


def replicate(directory, copies):
    conversations = read_corpus('structured_manifest_final.jsonl')
    annotations = read_corpus('manual_annotations_all.jsonl')
    manifest = directory/'copies.jsonl'
    notes = directory/'notes.jsonl'
    with manifest.open('w',encoding='utf-8') as out, notes.open('w',encoding='utf-8') as note_out:
        for batch in range(1,copies):
            for records, stream in ((conversations,out),(annotations,note_out)):
                for row in records:
                    copy = {**row,'source_id':f"{row['source_id']}/scale-{batch}"}
                    stream.write(json.dumps(copy,ensure_ascii=False)+'\n')
    if copies > 1:
        app.restore_bundled(manifest,notes)


def build(directory, copies, local_model):
    app.restore_bundled()
    if local_model:
        with TestClient(app.app) as client:
            while True:
                response = client.post('/api/knowledge/index')
                response.raise_for_status()
                status = response.json()
                if status['indexed'] == status['total']:
                    break
    replicate(directory,copies)
    with app.connect() as db:
        if local_model:
            db.execute('CREATE TEMP TABLE seed_vector(content TEXT PRIMARY KEY, vector BLOB NOT NULL)')
            db.execute('INSERT OR IGNORE INTO seed_vector SELECT m.content,e.vector FROM message_embedding e JOIN message m USING(message_id) WHERE e.model=?',(MODEL,))
            db.execute('INSERT OR IGNORE INTO message_embedding(message_id,model,vector) SELECT m.message_id,?,s.vector FROM message m JOIN seed_vector s ON s.content=m.content',(MODEL,))
        db.execute('CREATE TABLE benchmark_fixture(copies INTEGER NOT NULL)')
        db.execute('INSERT INTO benchmark_fixture VALUES(?)',(copies,))


def backup(source, target):
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as src:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst)


def measure(client, path, params, rounds):
    times = []
    for _ in range(rounds):
        start = time.perf_counter()
        response = client.get(path,params=params)
        response.raise_for_status()
        times.append(round((time.perf_counter()-start)*1000,1))
    return {'times_ms':times,'median_ms':round(statistics.median(times),1),'result':response.json()}


def peak_search_memory(client):
    tracemalloc.start()
    try:
        client.get('/api/knowledge/search',params={'q':'查询很慢，怎样找到访问路径','limit':10}).raise_for_status()
        _, peak = tracemalloc.get_traced_memory()
        return round(peak/(1024*1024),2)
    finally:
        tracemalloc.stop()


def chapter_write_wait(client, rounds):
    """Start a SQLite write as soon as an actual unassigned-page scan begins."""
    read_times, write_times = [], []
    original = knowledge.chapter_matches
    with ThreadPoolExecutor(max_workers=1) as pool:
        for _ in range(rounds):
            began = Event()
            def measure_scan(*args, **kwargs):
                began.set()
                return original(*args, **kwargs)
            with patch.object(knowledge, 'chapter_matches', side_effect=measure_scan):
                start = time.perf_counter()
                request = pool.submit(client.get, '/api/knowledge/outline/1/unassigned')
                if not began.wait(10):
                    raise TimeoutError('The chapter scan did not start')
                write_start = time.perf_counter()
                with app.connect() as db:
                    db.execute('UPDATE conversation SET summary=summary WHERE conversation_id=1')
                write_times.append(round((time.perf_counter() - write_start)*1000, 1))
                request.result().raise_for_status()
                read_times.append(round((time.perf_counter() - start)*1000, 1))
    return {'write_times_ms': write_times, 'write_median_ms': statistics.median(write_times),
            'read_times_ms': read_times, 'read_median_ms': statistics.median(read_times)}


def run(args):
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix='studyvault-scale-') as tmp:
            directory = Path(tmp)
            app.DB_PATH = directory/'benchmark.sqlite3'
            if args.from_fixture:
                backup(args.from_fixture,app.DB_PATH)
            else:
                build(directory,args.copies,args.local_model)
            with app.connect() as db:
                copies = db.execute('SELECT copies FROM benchmark_fixture').fetchone()[0]
                counts = {table:db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                          for table in ('conversation','message','message_embedding')}
            if args.save_fixture:
                # Destination must be new so this command cannot replace a personal database.
                with args.save_fixture.open('xb'):
                    pass
                backup(app.DB_PATH,args.save_fixture)
            data = {'copies':copies,'counts':counts,'measurements':{}}
            with TestClient(app.app) as client:
                def record(key,path,params=None):
                    report = measure(client,path,params or {},args.rounds)
                    result = report.pop('result')
                    if 'items' in result:
                        report['result_count'] = result['total']
                        report['sample'] = [item['conversation_id'] for item in result['items'][:3]]
                    if 'vector_scores_reused' in result:
                        report['last_request_reused_scores'] = result['vector_scores_reused']
                    data['measurements'][key] = report
                record('outline','/api/knowledge/outline')
                record('unassigned','/api/knowledge/outline/1/unassigned',{'limit':12})
                record('chapter','/api/knowledge/outline/1/5/conversations',{'limit':12})
                if args.parallel_chapter_write:
                    data['parallel_chapter_write'] = chapter_write_wait(client, args.rounds)
                record('index_status','/api/knowledge/index')
                if counts['message_embedding']:
                    record('vector','/api/knowledge/search',{'q':'查询很慢，怎样找到访问路径','limit':10})
                    record('vector_next_page','/api/knowledge/search',{'q':'查询很慢，怎样找到访问路径','limit':10,'offset':10})
                    if args.memory:
                        data['vector_transient_peak_mib'] = peak_search_memory(client)
                    if args.compare_vector_memory:
                        original_scope = knowledge_search.read_scope
                        def materialized_rows(*params):
                            items, groups = original_scope(*params)
                            return items, [(cid,list(rows)) for cid,rows in groups]
                        with patch.object(knowledge_search,'read_scope',materialized_rows):
                            data['materialized_row_peak_mib'] = peak_search_memory(client)
                with app.connect() as db:
                    db.execute('DELETE FROM message_embedding')
                record('offline','/api/knowledge/search',{'q':'查询很慢，怎样找到访问路径','limit':10})
                if args.memory:
                    data['offline_transient_peak_mib'] = peak_search_memory(client)
            return data
    finally:
        app.DB_PATH = original


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--copies',type=int,default=20,choices=range(1,101),metavar='1..100')
    parser.add_argument('--rounds',type=int,default=3,choices=range(1,11),metavar='1..10')
    parser.add_argument('--local-model',action='store_true')
    parser.add_argument('--memory',action='store_true')
    parser.add_argument('--compare-vector-memory',action='store_true')
    parser.add_argument('--parallel-chapter-write',action='store_true')
    parser.add_argument('--save-fixture',type=Path)
    parser.add_argument('--from-fixture',type=Path)
    print(json.dumps(run(parser.parse_args()),ensure_ascii=False,indent=2))
