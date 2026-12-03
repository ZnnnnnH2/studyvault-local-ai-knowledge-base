"""Saved material-Q&A turns, with an immutable source selection on every reply path."""
import hashlib
import json

from fastapi import APIRouter, HTTPException, Query


IDENTITY_FIELDS = ("owner_id", "request_key", "request_hash", "created_at", "sources_json", "response_json")


def turn_identity(row):
    return hashlib.sha256(json.dumps([row[f] for f in IDENTITY_FIELDS], ensure_ascii=False).encode()).hexdigest()


def outline(db, rows, fields):
    items, missing = [], []
    for row in rows:
        key = row["turn_key"]
        if key is None:
            key = turn_identity(row)
            missing.append((row["turn_id"],key))
        items.append(dict({f:row[f] for f in fields},turn_key=key))
    db.executemany("INSERT OR IGNORE INTO study_turn_identity(turn_id,turn_key) VALUES(?,?)",missing)
    return items


def get_turn(db, owner, turn_id, expected=None):
    row = db.execute("SELECT * FROM qa_turn WHERE owner_id=? AND turn_id=?", (owner, turn_id)).fetchone()
    if not row:
        raise HTTPException(404, "该问答节点不存在")
    if expected and turn_identity(row) != expected:
        raise HTTPException(409, {"code":"TURN_REPLACED","message":"个人库中的问答记录已更换，请重新打开问答历史"})
    return row


def request_hash(payload):
    scope = sorted({(s.kind, s.id) for s in payload.sources})
    values = [payload.parent_turn_id, payload.question.strip(), payload.model, scope]
    if payload.parent_turn_key or any(s.source_key for s in payload.sources):
        values.extend([payload.parent_turn_key, sorted({(s.kind,s.id,s.source_key or "") for s in payload.sources})])
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def result(row):
    sources = [{k:s[k] for k in ("kind","id","title","source_key") if k in s} for s in json.loads(row["sources_json"])]
    return {**json.loads(row["response_json"]), "turn_id": row["turn_id"], "root_id": row["root_id"] or row["turn_id"],
            "turn_key":turn_identity(row),"parent_turn_id": row["parent_id"], "question": row["question"], "sources": sources}


def previous_request(db, owner, payload, digest):
    row = db.execute("SELECT * FROM qa_turn WHERE owner_id=? AND request_key=?", (owner, payload.request_id)).fetchone()
    if row and row["request_hash"] != digest:
        raise HTTPException(409, "此请求已用于其他问题")
    return result(row) if row else None


def snapshot_source(db, kind, source):
    if kind == "conversation":
        # Stable across ordinary continuation imports and title edits.
        identity = list(db.execute("SELECT source_id,source_conversation_id FROM conversation WHERE conversation_id=?", (source["id"],)).fetchone())
    else:
        identity = (source["title"], source["content"], source["conversation_id"], source["message_id"])
    return {"kind": kind, "id": source["id"], "title": source["title"],
            "fingerprint": hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()}


def lineage(db, owner, payload, current_sources):
    if payload.parent_turn_id is None:
        return None, []
    parent = get_turn(db, owner, payload.parent_turn_id, payload.parent_turn_key)
    saved = {(s["kind"], s["id"]): s for s in json.loads(parent["sources_json"])}
    if {(s["kind"], s["id"]) for s in current_sources} != set(saved):
        raise HTTPException(409, "来源范围已改变，请按新选资料另起问答")
    for s in current_sources:
        before = saved[(s["kind"], s["id"])]
        if not before.get("source_key"):
            raise HTTPException(409, "这条旧回答缺少来源身份，请重新勾选资料另起问答")
        if before["source_key"] != s.get("source_key"):
            raise HTTPException(409, "原资料已移除，请选择当前资料另起问答")
        if before.get("fingerprint",s["fingerprint"]) != s["fingerprint"]:
            raise HTTPException(409, "部分来源内容已更改，请按当前资料另起问答")
    # A short path of earlier questions resolves follow-up references. Answers are
    # always grounded anew in the selected material; siblings are never included.
    root = parent["root_id"] or parent["turn_id"]
    path = db.execute("""WITH RECURSIVE path(turn_id,parent_id,question,hops) AS (
                   SELECT turn_id,parent_id,question,1 FROM qa_turn WHERE owner_id=? AND turn_id=?
                   UNION ALL SELECT q.turn_id,q.parent_id,q.question,path.hops+1 FROM qa_turn q
                    JOIN path ON path.parent_id=q.turn_id WHERE q.owner_id=? AND (q.root_id=? OR q.turn_id=?) AND path.hops<3)
                   SELECT question FROM path ORDER BY hops DESC""", (owner,parent["turn_id"],owner,root,root))
    return root, [row[0] for row in path]


def save(db, owner, payload, digest, root, sources, answer):
    cached = previous_request(db, owner, payload, digest)
    if cached:
        return cached
    if payload.parent_turn_id is not None:
        get_turn(db, owner, payload.parent_turn_id, payload.parent_turn_key)
    turn = db.execute("""INSERT INTO qa_turn(owner_id,root_id,parent_id,request_key,request_hash,question,sources_json,response_json)
                         VALUES(?,?,?,?,?,?,?,?) RETURNING *""",
                      (owner, root, payload.parent_turn_id, payload.request_id, digest, payload.question.strip(),
                       json.dumps(sources, ensure_ascii=False), json.dumps(answer, ensure_ascii=False))).fetchone()
    answer = result(turn)
    db.execute("INSERT INTO study_turn_identity(turn_id,turn_key) VALUES(?,?)",(turn["turn_id"],answer["turn_key"]))
    return answer


def create_router(backend):
    router = APIRouter()
    owner = backend.DEMO_USER_ID
    # Only uncached historical nodes need their potentially large source/answer JSON.
    outline_columns = ", ".join(f"CASE WHEN guard.turn_key IS NULL THEN q.{f} END AS {f}"
                                for f in IDENTITY_FIELDS if f != "created_at")
    outline_columns += ", q.turn_id,q.parent_id,q.question,q.created_at,guard.turn_key"
    outline_join = "FROM qa_turn q LEFT JOIN study_turn_identity guard USING(turn_id)"

    @router.get("/threads")
    def threads(offset: int = Query(0, ge=0), limit: int = Query(12, ge=1, le=100)):
        with backend.connect() as db:
            rows = db.execute(f"""SELECT {outline_columns},
                                  (SELECT COUNT(*)+1 FROM qa_turn WHERE owner_id=q.owner_id AND root_id=q.turn_id) AS turns,
                                  COALESCE((SELECT MAX(turn_id) FROM qa_turn WHERE owner_id=q.owner_id AND root_id=q.turn_id), q.turn_id) AS last_turn
                              {outline_join} WHERE q.owner_id=? AND q.parent_id IS NULL ORDER BY last_turn DESC LIMIT ? OFFSET ?""", (owner, limit, offset))
            fields = ("turn_id","question","created_at","turns","last_turn")
            return {"items": outline(db,rows,fields),
                    "total": db.execute("SELECT COUNT(*) FROM qa_turn WHERE owner_id=? AND parent_id IS NULL", (owner,)).fetchone()[0]}

    @router.get("/threads/{root_id}")
    def branch(root_id: int, turn_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$"), compact: bool = False):
        with backend.connect() as db:
            root = get_turn(db, owner, root_id, turn_key)
            if root["parent_id"] is not None:
                raise HTTPException(404, "问答根节点不存在")
            total = 1+db.execute("SELECT COUNT(*) FROM qa_turn WHERE owner_id=? AND root_id=?",(owner,root_id)).fetchone()[0]
            if compact and total>40:
                return {"root_id":root_id,"nodes":[],"total":total,"browse":True}
            rows = db.execute(f"""SELECT {outline_columns} {outline_join} WHERE q.owner_id=?
                               AND (q.turn_id=? OR q.root_id=?) ORDER BY q.turn_id""", (owner, root_id, root_id))
            fields = ("turn_id","parent_id","question","created_at")
            return {"root_id":root_id,"nodes":outline(db,rows,fields),"total":total}

    @router.get("/threads/{root_id}/browse")
    def browse(root_id: int, turn_key: str = Query(pattern=r"^[0-9a-f]{64}$"),
               focus: int | None = Query(None,gt=0), focus_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$"),
               q: str = Query("",max_length=160), offset: int = Query(0,ge=0), limit: int = Query(20,ge=1,le=50)):
        query = q.strip()
        with backend.connect() as db:
            root = get_turn(db,owner,root_id,turn_key)
            if root["parent_id"] is not None:
                raise HTTPException(404,"问答根节点不存在")
            if (focus is None) != (focus_key is None):
                raise HTTPException(422,"请选择带有身份标识的问题")
            node = get_turn(db,owner,focus,focus_key) if focus else root
            if (node["root_id"] or node["turn_id"]) != root_id:
                raise HTTPException(404,"该问题不在本次问答树内")
            fields = ("turn_id","parent_id","question","created_at")
            def brief(row):
                return dict({f:row[f] for f in fields},turn_key=turn_identity(row)) if row else None
            parent = db.execute("""SELECT * FROM qa_turn WHERE owner_id=? AND turn_id=? AND (turn_id=? OR root_id=?)""",
                                (owner,node["parent_id"],root_id,root_id)).fetchone() if node["parent_id"] is not None else None
            if query:
                where = "q.owner_id=? AND (q.turn_id=? OR q.root_id=?) AND instr(lower(q.question),lower(?))"
                args = (owner,root_id,root_id,query)
            else:
                where = "q.owner_id=? AND q.root_id=? AND q.parent_id=?"
                args = (owner,root_id,node["turn_id"])
            total = db.execute("SELECT COUNT(*) FROM qa_turn q WHERE "+where,args).fetchone()[0]
            rows = db.execute(f"""SELECT {outline_columns},
                       (SELECT COUNT(*) FROM qa_turn child WHERE child.owner_id=q.owner_id AND child.parent_id=q.turn_id) AS children,
                       previous.question AS parent_question
                       {outline_join} LEFT JOIN qa_turn previous ON previous.turn_id=q.parent_id AND previous.owner_id=q.owner_id
                              AND (previous.turn_id=q.root_id OR previous.root_id=q.root_id)
                       WHERE {where} ORDER BY q.turn_id LIMIT ? OFFSET ?""",(*args,limit,offset))
            return {"focus":brief(node),"parent":brief(parent),"items":outline(db,rows,(*fields,"children","parent_question")),
                    "total":total,"offset":offset,"limit":limit}

    @router.get("/turns/{turn_id}")
    def turn(turn_id: int, turn_key: str | None = Query(None,pattern=r"^[0-9a-f]{64}$")):
        with backend.connect() as db:
            return result(get_turn(db, owner, turn_id, turn_key))
    return router
