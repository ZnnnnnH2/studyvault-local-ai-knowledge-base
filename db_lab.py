"""Reproducible SQLite coursework experiments, using generated data in isolated databases."""
import hashlib
import json
import sqlite3
import statistics
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


class IndexExperiment(BaseModel):
    scenario: Literal["due","history"] = "due"
    rows: Literal[2000,20000,60000] = 20000
    breadth: Literal["narrow","wide"] = "narrow"


class TransactionExperiment(BaseModel):
    outcome: Literal["commit","rollback"]


INDEX_CASES = {
    "due":{
        "schema":"CREATE TABLE review_card(card_id INTEGER PRIMARY KEY,owner_id INTEGER,status TEXT,due_day INTEGER)",
        "seed":"""INSERT INTO review_card SELECT n,1+(n%19),CASE WHEN n%11=0 THEN 'SUSPENDED' ELSE 'ACTIVE' END,
                  (n*37/19)%365 FROM numbers""",
        "query":"""SELECT card_id,due_day FROM review_card
WHERE owner_id=:owner AND status='ACTIVE' AND due_day<=:day
ORDER BY due_day,card_id LIMIT 30""",
        "index":"CREATE INDEX due_by_owner ON review_card(owner_id,status,due_day)",
        "columns":["card_id","due_day"],
    },
    "history":{
        "schema":"CREATE TABLE review_log(log_id INTEGER PRIMARY KEY,card_id INTEGER,reviewed_day INTEGER,grade TEXT)",
        "seed":"""INSERT INTO review_log SELECT n,1+(n%37),(n*17/37)%365,
                  CASE WHEN n%7=0 THEN 'wrong' ELSE 'correct' END FROM numbers""",
        "query":"""SELECT reviewed_day,grade,log_id FROM review_log
WHERE card_id=:card AND reviewed_day>=:day
ORDER BY reviewed_day DESC,log_id DESC LIMIT 30""",
        "index":"CREATE INDEX card_chronology ON review_log(card_id,reviewed_day DESC,log_id DESC,grade)",
        "columns":["reviewed_day","grade","log_id"],
    },
}


TABLES = {
    "conversation":("会话","原始问答","FROM conversation WHERE owner_id=:owner"),
    "message":("消息","原始问答","FROM message JOIN conversation USING(conversation_id) WHERE owner_id=:owner"),
    "knowledge_point":("课程知识点","归类与批注","FROM knowledge_point"),
    "annotation":("消息批注","归类与批注","FROM annotation a JOIN message USING(message_id) JOIN conversation c USING(conversation_id) WHERE a.author_id=c.owner_id AND c.owner_id=:owner"),
    "annotation_point":("批注关联知识点","归类与批注","FROM annotation_point JOIN annotation a USING(annotation_id) JOIN message USING(message_id) JOIN conversation c USING(conversation_id) WHERE a.author_id=c.owner_id AND c.owner_id=:owner"),
    "mistake_candidate":("体检候选","归类与批注","FROM mistake_candidate WHERE owner_id=:owner"),
    "review_card":("复习卡","复习记录","FROM review_card r JOIN message USING(message_id) JOIN conversation c USING(conversation_id) WHERE r.owner_id=c.owner_id AND c.owner_id=:owner"),
    "review_log":("逐次评分","复习记录","FROM review_log JOIN review_card r USING(review_card_id) JOIN message USING(message_id) JOIN conversation c USING(conversation_id) WHERE r.owner_id=c.owner_id AND c.owner_id=:owner"),
    "import_batch":("导入批次","来源追踪","FROM import_batch WHERE owner_id=:owner"),
    "import_item":("批次中的会话文件","来源追踪","FROM import_item JOIN import_batch b USING(batch_id) JOIN conversation c USING(conversation_id) WHERE b.owner_id=c.owner_id AND c.owner_id=:owner"),
    "message_origin":("消息来源","来源追踪","FROM message_origin o JOIN import_item i USING(item_id) JOIN import_batch b USING(batch_id) JOIN message m USING(message_id) JOIN conversation c ON c.conversation_id=m.conversation_id AND c.conversation_id=i.conversation_id WHERE b.owner_id=c.owner_id AND c.owner_id=:owner"),
    "exam_plan":("备考计划","考试复习","FROM exam_plan WHERE owner_id=:owner"),
    "exam_task":("计划任务","考试复习","FROM exam_task JOIN exam_plan USING(plan_id) WHERE owner_id=:owner"),
    "rehearsal_round":("考前自测","考试复习","FROM rehearsal_round WHERE owner_id=:owner"),
    "rehearsal_item":("自测选题与结果","考试复习","FROM rehearsal_item JOIN rehearsal_round USING(round_id) WHERE owner_id=:owner"),
}


def inspect_table(db, owner, table):
    if table not in TABLES:
        raise HTTPException(404,"该表未收录在课程关系浏览器中")
    title,group,scope=TABLES[table]
    columns=[dict(r) for r in db.execute('SELECT name,type,"notnull" AS required,pk FROM pragma_table_info(?) ORDER BY cid',(table,))]
    keys=[dict(r) for r in db.execute('SELECT id,seq,"from" AS field,"table" AS target,"to" AS target_field,on_delete FROM pragma_foreign_key_list(?) ORDER BY id,seq',(table,))]
    for key in keys:
        if key["target_field"] is None:
            pk=db.execute("SELECT name FROM pragma_table_info(?) WHERE pk=?",(key["target"],key["seq"]+1)).fetchone()
            key["target_field"]=pk[0] if pk else None
    indices=[]
    for name,unique,origin in db.execute('SELECT name,"unique",origin FROM pragma_index_list(?) ORDER BY origin,name',(table,)):
        fields=[r[0] for r in db.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno",(name,))]
        indices.append({"name":name,"unique":bool(unique),"origin":origin,"columns":fields})
    ddl=db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]
    count=db.execute("SELECT COUNT(*) "+scope,{"owner":owner}).fetchone()[0]
    return {"name":table,"title":title,"group":group,"ddl":ddl,"row_count":count,"shared_vocabulary":table=="knowledge_point",
            "columns":columns,"foreign_keys":keys,"indexes":indices}


def query_plan(db, sql, params):
    return [{"id":row[0],"parent":row[1],"detail":row[3]} for row in db.execute("EXPLAIN QUERY PLAN "+sql,params)]


def measure(db,sql,params):
    plan=query_plan(db,sql,params)
    results=db.execute(sql,params).fetchall()
    times=[]
    for _ in range(7):
        started=time.perf_counter_ns()
        db.execute(sql,params).fetchall()
        times.append((time.perf_counter_ns()-started)/1_000_000)
    steps=0
    def count_step():
        nonlocal steps
        steps+=1
        return 0
    # Count VM instructions separately so the callback cannot inflate timing samples.
    db.set_progress_handler(count_step,1)
    try:
        db.execute(sql,params).fetchall()
    finally:
        db.set_progress_handler(None,0)
    return {"plan":plan,"median_ms":round(statistics.median(times),4),"samples":len(times),"steps":steps,
            "rows":len(results),"sha256":hashlib.sha256(json.dumps(results,separators=(',',':')).encode()).hexdigest(),
            "example":results[:5]}


def index_experiment(spec):
    case=INDEX_CASES[spec.scenario]
    params=({"owner":3,"day":20 if spec.breadth=="narrow" else 330} if spec.scenario=="due" else
            {"card":7,"day":340 if spec.breadth=="narrow" else 10})
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(case["schema"])
        db.execute("""WITH RECURSIVE numbers(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM numbers WHERE n<?)
                   """+case["seed"],(spec.rows,))
        db.execute("ANALYZE")
        baseline=measure(db,case["query"],params)
        db.execute(case["index"])
        db.execute("ANALYZE")
        indexed=measure(db,case["query"],params)
    return {"version":sqlite3.sqlite_version,"scenario":spec.scenario,"seed_rows":spec.rows,"params":params,
            "sql":case["query"],"ddl":case["index"],"columns":case["columns"],"baseline":baseline,"indexed":indexed,
            "same_results":baseline["sha256"]==indexed["sha256"]}


def transaction_experiment(outcome):
    with tempfile.TemporaryDirectory(prefix="studyvault-transaction-") as folder:
        path=Path(folder)/"example.db"
        with closing(sqlite3.connect(path,isolation_level=None)) as writer, closing(sqlite3.connect(path,isolation_level=None)) as reader:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA foreign_keys=ON")
            writer.executescript("""CREATE TABLE review_card(card_id INTEGER PRIMARY KEY,due_day INTEGER);
                CREATE TABLE review_log(log_id INTEGER PRIMARY KEY,card_id INTEGER NOT NULL REFERENCES review_card);
                INSERT INTO review_card VALUES(1,1);""")
            events=[]
            def record(label,sql,connection):
                def snapshot(db):
                    due,logs=db.execute("SELECT due_day,(SELECT COUNT(*) FROM review_log) FROM review_card WHERE card_id=1").fetchone()
                    return {"due_day":due,"logs":logs}
                events.append({"label":label,"sql":sql,"connection":connection,
                               "writer":snapshot(writer),"reader":snapshot(reader)})
            reader.execute("BEGIN")
            record("B 开始读事务并读取初始数据","BEGIN; SELECT …","B")
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE review_card SET due_day=8 WHERE card_id=1")
            record("A 暂时修改下次复习日","BEGIN IMMEDIATE; UPDATE review_card SET due_day=8 WHERE card_id=1","A")
            if outcome=="commit":
                writer.execute("INSERT INTO review_log(card_id) VALUES(1)")
                record("A 插入同一次复习的日志","INSERT INTO review_log(card_id) VALUES(1)","A")
                writer.execute("COMMIT")
                record("A 提交，B 继续原来的读事务","COMMIT","A")
            else:
                try:
                    writer.execute("INSERT INTO review_log(card_id) VALUES(999)")
                except sqlite3.IntegrityError as err:
                    record("日志引用的卡片不存在，SQLite 拒绝写入","INSERT INTO review_log(card_id) VALUES(999) → "+str(err),"A")
                    writer.execute("ROLLBACK")
                    record("应用回滚整笔复习","ROLLBACK","A")
                else:
                    raise RuntimeError("The transaction fixture did not enforce its foreign key")
            reader.execute("COMMIT")
            record("B 结束旧事务，再次读取","COMMIT; SELECT …","B")
    return {"version":sqlite3.sqlite_version,"journal_mode":"WAL","outcome":outcome,"events":events}


def create_router(backend):
    router=APIRouter(prefix="/api/db-lab")
    @router.get("/tables")
    def tables():
        return [{"name":name,"title":value[0],"group":value[1]} for name,value in TABLES.items()]

    @router.get("/tables/{name}")
    def table(name: str):
        with backend.connect() as db:
            return inspect_table(db,backend.DEMO_USER_ID,name)

    @router.post("/index")
    def run_index(spec: IndexExperiment):
        return index_experiment(spec)

    @router.post("/transaction")
    def run_transaction(spec: TransactionExperiment):
        return transaction_experiment(spec.outcome)

    return router
