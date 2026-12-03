"""Exercise scoped QA through its HTTP API on a fixed Chinese classroom fixture."""
import argparse
import hashlib
import inspect
import json
import re
import sys
import tempfile
import time
import unicodedata
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
import app
import study_share


def normalized(value):
    return re.sub(r"\s+","",unicodedata.normalize("NFKC",value)).lower()


def contains_fact(text,names):
    return any(normalized(name) in normalized(text) for name in names)


def evaluate(client, data, ids, case, model):
    key,split,question,scope,facts=case
    start=time.perf_counter()
    response=client.post('/api/study/ask',json={'question':question,'model':model,
        'sources':[{'kind':'material','id':ids[name]} for name in scope]})
    response.raise_for_status()
    result=response.json()
    latency=round(time.perf_counter()-start,3)
    citations=[]
    inverse={value:name for name,value in ids.items()}
    for i,c in enumerate(result['citations']):
        source=inverse[c['id']]
        location=client.get('/api/study/turns/'+str(result['turn_id'])+'/citations/'+str(i),
                            params={'turn_key':result['turn_key']})
        location.raise_for_status()
        match=location.json().get('match',{})
        assert c['kind']=='material' and source in scope
        assert match.get('exact')==c['quote'] and data['materials'][source][1][match['start']:match['end']]==c['quote']
        citations.append(dict(number=i+1,source=source,quote=c['quote']))
    lines=[]
    for line in result['answer'].splitlines():
        if not line.strip():
            continue
        indices=[int(n) for n in re.findall(r"\[(\d+)\]",line)]
        assert all(1<=i<=len(citations) for i in indices)
        lines.append((line,indices))
    checks=[]
    for origin,*variants in facts:
        support={c['number'] for c in citations if c['source']==origin and contains_fact(c['quote'],variants)}
        checks.append(dict(source=origin,variants=variants,retrieved=bool(support),
            cited_fact=any(contains_fact(line,variants) and support.intersection(indices) for line,indices in lines)))
    return dict(id=key,split=split,question=question,scope=scope,facts=checks,answerable=bool(facts),
        mode=result['mode'],answer=result['answer'],notice=result.get('notice',''),citations=citations,seconds=latency)


def run(args):
    fixture=Path(__file__).with_name('qa_grounding_cases.json')
    data=json.loads(fixture.read_text('utf-8'))
    funcs=(study_share.retrieve,study_share.answer_question)
    logic=''.join(inspect.getsource(f) for f in funcs)
    if hasattr(study_share,'checked_claim_text'):
        logic+=inspect.getsource(study_share.checked_claim_text)+study_share.QA_INSTRUCTIONS
    digest=hashlib.sha256(logic.encode()).hexdigest()
    stamp=lambda:datetime.now(timezone.utc).isoformat()
    report=dict(started=stamp(),fixture=hashlib.sha256(fixture.read_bytes()).hexdigest(),functions=digest,
                model=args.model or 'excerpts',rows=[])
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='studyvault-qa-eval-') as temp,patch.object(app,'DB_PATH',Path(temp)/'fixture.db'):
        with TestClient(app.app) as client:
            if args.model:
                models=client.get('/api/study/models').json()['models']
                if args.model not in models:
                    raise RuntimeError('指定的本机模型尚未就绪：'+args.model)
            ids={}
            for name,(title,content) in data['materials'].items():
                r=client.post('/api/study/materials',json={'title':title,'content':content})
                r.raise_for_status()
                ids[name]=r.json()['id']
            for case in data['cases']:
                if args.split!='all' and case[1]!=args.split:
                    continue
                row=evaluate(client,data,ids,case,args.model)
                report['rows'].append(row)
                report['updated']=stamp()
                temp_out=args.output.with_suffix('.partial')
                temp_out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n','utf-8')
                temp_out.replace(args.output)
                print(case[0],str(row['seconds'])+'s',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',default='')
    parser.add_argument('--split',choices=['dev','holdout','all'],default='all')
    parser.add_argument('--output',type=Path,required=True)
    run(parser.parse_args())
