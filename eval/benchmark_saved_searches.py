"""Measure saved definition management separately from executing the live query on synthetic study data."""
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
from benchmark_knowledge import build

PATH='/api/knowledge/saved-searches'


def measure(call,rounds):
    values=[]
    for _ in range(rounds):
        start=time.perf_counter()
        result=call()
        values.append(round((time.perf_counter()-start)*1000,2))
    return {'times_ms':values,'median_ms':statistics.median(values),'response_bytes':len(result.content),
            'total':result.json().get('total')}


def benchmark(copies,definitions,rounds):
    original=app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix='studyvault-saved-search-scale-') as directory:
            temp=Path(directory);app.DB_PATH=temp/'benchmark.db'
            build(temp,copies,False)
            with app.connect() as db:
                rows=((f'demo-{i:07}',f'课程练习 {i:07}',f'课程练习 {i:07}') for i in range(definitions-1))
                db.executemany("""INSERT INTO saved_library_search(search_id,owner_id,name,name_key,q) VALUES(?,1,?,?,'SQL')""",rows)
                counts={table:db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0] for table in ('conversation','message')}
            with TestClient(app.app) as client:
                response=client.post(PATH,json={'name':'课堂外键','criteria':{'q':'外键','course_id':1}})
                response.raise_for_status();key=response.json()['search_id']
                def get(endpoint,params=None):
                    response=client.get(endpoint,params=params or {})
                    response.raise_for_status()
                    return response
                def execute(criteria):
                    params={k:v for k,v in criteria.items() if k!='search_mode' and v not in (None,'',False)}
                    return get('/api/conversations',params)
                stored=get(PATH+'/'+key).json()['criteria']
                def reopen():
                    return execute(get(PATH+'/'+key).json()['criteria'])
                calls={
                    'recent_page':lambda:get(PATH,{'sort':'updated','limit':10}),
                    'name_page':lambda:get(PATH,{'sort':'name','limit':10}),
                    'last_name_page':lambda:get(PATH,{'sort':'name','limit':10,'offset':max(0,definitions-10)}),
                    'find_specific_name':lambda:get(PATH,{'q':'课堂外键'}),
                    'read_definition':lambda:get(PATH+'/'+key),
                    'current_results':lambda:execute(stored),
                    'read_and_execute':reopen,
                }
                measured={k:measure(fn,rounds) for k,fn in calls.items()}
                assert measured['recent_page']['total']==definitions
                assert measured['find_specific_name']['total']==1
                assert measured['read_and_execute']['total']==measured['current_results']['total']>0
                return {'corpus_copies':copies,**counts,'definitions':definitions,'rounds':rounds,'measurements':measured}
    finally:
        app.DB_PATH=original


if __name__=='__main__':
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument('--copies',type=int,choices=range(1,101),metavar='1..100',default=20)
    args.add_argument('--definitions',type=int,choices=range(1,100001),metavar='1..100000',default=5000)
    args.add_argument('--rounds',type=int,choices=range(1,21),metavar='1..20',default=7)
    a=args.parse_args()
    print(json.dumps(benchmark(a.copies,a.definitions,a.rounds),ensure_ascii=False,indent=2))
