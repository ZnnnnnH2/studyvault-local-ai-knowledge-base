"""Explain an import against its baseline and retain the decisions made at commit."""
from __future__ import annotations

from typing import NamedTuple
from fastapi import HTTPException


class IdentityConflict(ValueError):
    def __init__(self, message, position, *, previous_position=None, message_id=None):
        super().__init__(message)
        self.position = position
        self.previous_position = previous_position
        self.message_id = message_id


class Change(NamedTuple):
    position: int | None
    message_id: int | None
    outcome: str
    before_main: int | None
    after_main: int | None
    parent_changed: bool


def branch_before(db, conversation):
    if conversation is None:
        return {}
    return {r["external_key"]: (r["message_id"],r["active"],r["parent_key"]) for r in db.execute("""
        SELECT k.external_key,m.message_id,l.active,p.external_key AS parent_key
        FROM message m JOIN imported_message_key k USING(message_id) JOIN imported_branch_link l USING(message_id)
        LEFT JOIN imported_message_key p ON p.message_id=l.parent_id WHERE m.conversation_id=?""",(conversation,))}


def changes(parsed, ids, before, unresolved=False):
    nodes = {n["key"]:n for n in parsed.get("branch",())}
    for i, message in enumerate(parsed["messages"], 1):
        key = message.get("external_key")
        old, new = before.get(key), nodes.get(key)
        mid = ids[i-1] if ids else None
        outcome = "MATCHED" if mid is not None else "UNALIGNED" if unresolved else "ADDED"
        yield Change(i,mid,outcome,old[1] if old else None,int(new["active"]) if new else None,
                     bool(old and new and old[2] != new["parent"]))
    # An omitted node stays in the library. sync_branch only moves its old
    # active path into the alternatives. It is not a message from this file.
    if nodes:
        for key,(mid,active,_) in before.items():
            if active and key not in nodes:
                yield Change(None,mid,"RETAINED",1,0,False)


def branch_changed(row):
    return bool(row.parent_changed or
                (row.before_main is not None and row.after_main is not None and row.before_main != row.after_main) or
                (row.before_main is None and row.after_main == 0))


def save_receipt(db, item, mode, rows, positions, seqs, new_identities=(),new_models=None):
    receipt = db.execute("INSERT INTO import_receipt(item_id,mode) VALUES(?,?)",(item,mode)).lastrowid
    def records():
        for ordinal, row in enumerate(rows,1):
            mid, seq = positions[row.position-1] if row.position is not None else (row.message_id,seqs[row.message_id])
            yield receipt,ordinal,row.position,mid,seq,row.outcome,row.before_main,row.after_main,int(row.parent_changed)
    db.executemany("""INSERT INTO import_receipt_row(receipt_id,ordinal,file_position,message_id,seq_at_import,
                   outcome,before_main,after_main,parent_changed) VALUES(?,?,?,?,?,?,?,?,?)""",records())
    db.executemany("INSERT INTO import_receipt_identity(receipt_id,ordinal) VALUES(?,?)",
                   ((receipt,position) for position in new_identities))
    if new_models:
        db.executemany("INSERT INTO import_receipt_model(receipt_id,ordinal,model_name) VALUES(?,?,?)",
                       ((receipt,position,model) for position,model in new_models.items()))
    return receipt


def save_snapshot(db,item,conversation):
    receipt = db.execute("INSERT INTO import_receipt(item_id,mode) VALUES(?,'SNAPSHOT')",(item,)).lastrowid
    db.execute("""INSERT INTO import_receipt_row(receipt_id,ordinal,file_position,message_id,seq_at_import,outcome,parent_changed)
                 SELECT ?,seq_no,seq_no,message_id,seq_no,'ADDED',0 FROM message WHERE conversation_id=?""",(receipt,conversation))


def small_message(message):
    if not message:
        return None
    text = message["content"]
    return {"speaker":message["speaker"],"excerpt":text[:220],"length":len(text)}


def conflict_detail(db, conversation, parsed, error):
    incoming = parsed["messages"][error.position-1]
    if error.previous_position:
        previous = parsed["messages"][error.previous_position-1]
        previous_seq = None
    else:
        previous = db.execute("""SELECT m.speaker,m.content,m.seq_no,model.model_name FROM message m
                  LEFT JOIN message_model model USING(message_id) WHERE m.conversation_id=? AND m.message_id=?""",
                              (conversation,error.message_id)).fetchone()
        previous_seq = previous["seq_no"] if previous else None
    current, other = small_message(incoming), small_message(previous)
    for source,detail in ((incoming,current),(previous,other)):
        if source and detail and "model_name" in source.keys() and isinstance(source["model_name"],str):
            detail["model_name"]=source["model_name"].strip()[:200]
    diff = None
    if previous and previous["content"] != incoming["content"]:
        a, b = previous["content"], incoming["content"]
        same = next((i for i, (left,right) in enumerate(zip(a,b)) if left != right),min(len(a),len(b)))
        start = max(0,same-32)
        diff = {"character":same+1,"context_start":start+1,"before":a[start:same+64],"after":b[start:same+64]}
    return {"position":error.position,"previous_position":error.previous_position,"message_id":error.message_id,
            "previous_seq":previous_seq,"before":other,"after":current,"difference":diff,"reason":str(error)}


def preview_basis(db,conversation,parsed,plan):
    result = {"conversation_id":conversation,"ids":plan.get("anchor_ids",plan["ids"]),
              "unresolved":bool(plan.get("needs_alignment")),"alignment_position":plan.get("alignment_position")}
    if plan.get("new_identities"):
        result["new_identities"]=frozenset(plan["new_identities"])
    if plan.get("new_models"):
        result["new_models"]=plan["new_models"]
    if parsed.get("branch") and conversation is not None:
        result["before"] = branch_before(db,conversation)
    if result["unresolved"]:
        tail = db.execute("""SELECT message_id,seq_no,speaker,substr(content,1,160) AS excerpt,length(content) AS length
                             FROM message WHERE conversation_id=? ORDER BY seq_no DESC LIMIT 3""",(conversation,)).fetchall()
        result["tail"] = [dict(row) for row in reversed(tail)]
    return result


def preview_index(parsed,basis):
    if not parsed.get("branch"):
        ids = basis["ids"]
        positions = range(len(parsed["messages"]))
        count = sum(mid is not None for mid in ids)
        groups = {"":positions,"BRANCH":()}
        if basis.get("new_identities"):
            groups["IDENTITY"]=[position-1 for position in sorted(basis["new_identities"])]
        if basis.get("new_models"):
            groups["MODEL"]=[position-1 for position in basis["new_models"]]
        pending = "UNALIGNED" if basis["unresolved"] else "ADDED"
        if count:
            groups["MATCHED"] = positions if count==len(positions) else [i for i,mid in enumerate(ids) if mid is not None]
        if count<len(positions):
            groups[pending] = positions if count==0 else [i for i,mid in enumerate(ids) if mid is None]
        return groups
    groups = {"BRANCH":[],"":[]}
    for row in changes(parsed,basis["ids"],basis.get("before",{}),basis["unresolved"]):
        groups[""].append(row)
        groups.setdefault(row.outcome,[]).append(row)
        if branch_changed(row):
            groups["BRANCH"].append(row)
        if row.position in basis.get("new_identities",()):
            groups.setdefault("IDENTITY",[]).append(row)
        if row.position in basis.get("new_models",()):
            groups.setdefault("MODEL",[]).append(row)
    return groups


def preview_page(db,parsed,basis,groups,category,offset,limit):
    conversation = basis["conversation_id"]
    if basis.get("conflict"):
        return {"phase":"PREVIEW","conflict":basis["conflict"],"conversation_id":conversation,"items":[],
                "total":0,"counts":{},"offset":0}
    counts = {key:len(rows) for key,rows in groups.items() if key}
    visible = groups.get(category,())
    selected = visible[offset:offset+limit]
    if not parsed.get("branch"):
        pending = "UNALIGNED" if basis["unresolved"] else "ADDED"
        ids = basis["ids"]
        selected = [Change(i+1,ids[i],"MATCHED" if ids[i] is not None else pending,None,None,False) for i in selected]
    mids = [r.message_id for r in selected if r.message_id is not None]
    saved = {}
    if mids:
        slots = ",".join("?" for _ in mids)
        saved = {r["message_id"]:r for r in db.execute(f"""SELECT message_id,seq_no,speaker,substr(content,1,220) AS content,
                         length(content) AS length FROM message WHERE conversation_id=? AND message_id IN ({slots})""",
                         [conversation,*mids])}
    result = []
    for r in selected:
        existing = saved.get(r.message_id)
        msg = parsed["messages"][r.position-1] if r.position is not None else existing
        record = {**r._asdict(),"seq_no":existing["seq_no"] if existing else None,"message_id":r.message_id if existing else None}
        record["identity_added"] = r.position in basis.get("new_identities",())
        record["model_added"] = basis.get("new_models",{}).get(r.position)
        record.update(small_message(msg) or {})
        if msg is existing and existing is not None:
            record["length"] = existing["length"]
        result.append(record)
    return {"phase":"PREVIEW","conversation_id":conversation,"items":result,"total":len(visible),"counts":counts,
            "offset":offset,"tail":basis.get("tail",[]),"alignment_position":basis.get("alignment_position")}


BRANCH_SQL = """(r.parent_changed=1 OR (r.before_main IS NOT NULL AND r.after_main IS NOT NULL
                 AND r.before_main<>r.after_main) OR (r.before_main IS NULL AND r.after_main=0))"""


def item_page(db,owner,item_id,receipt_id,category,offset,limit,focus_message_id=None):
    item = db.execute("""SELECT i.item_id,i.batch_id,i.file_name,c.conversation_id,c.title,s.platform_name platform
             FROM import_item i JOIN import_batch b USING(batch_id) JOIN conversation c USING(conversation_id)
             JOIN conversation_source s ON s.source_id=c.source_id
             WHERE i.item_id=? AND b.owner_id=? AND c.owner_id=?""",(item_id,owner,owner)).fetchone()
    if not item:
        raise HTTPException(404,"找不到这个导入项")
    receipts = [dict(r) for r in db.execute("""SELECT receipt_id,mode,created_at FROM import_receipt
                              WHERE item_id=? ORDER BY receipt_id DESC""",(item_id,))]
    response = {**dict(item),"receipts":receipts,"offset":offset}
    if receipt_id is None and receipts:
        receipt_id = receipts[0]["receipt_id"]
    if receipt_id is not None and not any(r["receipt_id"]==receipt_id for r in receipts):
        raise HTTPException(404,"本导入项没有这份写入记录")
    if receipt_id is not None:
        archive = db.execute("SELECT archive_name,member_name,upload_position FROM import_receipt_archive WHERE receipt_id=?",(receipt_id,)).fetchone()
        if archive:
            response.update(dict(archive))
        state = db.execute("SELECT archived,previous_archived FROM import_receipt_chatgpt_state WHERE receipt_id=?",(receipt_id,)).fetchone()
        if state:
            response["source_state"]={"reported":bool(state[0]),"previous":bool(state[1]) if state[1] is not None else None}
    if not receipts:
        params = (item_id,item["conversation_id"])
        source = """FROM message_origin o JOIN message m USING(message_id) WHERE o.item_id=? AND m.conversation_id=?"""
        if focus_message_id is not None:
            target = db.execute("SELECT m.seq_no "+source+" AND m.message_id=?",(*params,focus_message_id)).fetchone()
            if not target or category not in {"","SOURCE"}:
                raise HTTPException(404,"这条消息不在当前来源范围内")
            prior = db.execute("SELECT COUNT(*) "+source+" AND m.seq_no<?",(*params,target[0])).fetchone()[0]
            response["offset"] = offset = prior//limit*limit
        n = db.execute("SELECT COUNT(*) "+source,params).fetchone()[0]
        rows = db.execute("""SELECT m.message_id,m.seq_no,m.speaker,substr(m.content,1,220) AS excerpt,
              length(m.content) AS length,'SOURCE' AS outcome """ + source + " ORDER BY m.seq_no LIMIT ? OFFSET ?",
              (*params,limit,offset)) if category in {"","SOURCE"} else ()
        return {**response,"phase":"LEGACY","items":[dict(r) for r in rows],"counts":{"SOURCE":n},"total":n if category in {"","SOURCE"} else 0}
    counts = {r[0]:r[1] for r in db.execute("SELECT outcome,COUNT(*) FROM import_receipt_row WHERE receipt_id=? GROUP BY outcome",(receipt_id,))}
    total = sum(counts.values())
    identities=db.execute("SELECT COUNT(*) FROM import_receipt_identity WHERE receipt_id=?",(receipt_id,)).fetchone()[0]
    if identities:
        counts["IDENTITY"]=identities
    models=db.execute("SELECT COUNT(*) FROM import_receipt_model WHERE receipt_id=?",(receipt_id,)).fetchone()[0]
    if models:
        counts["MODEL"]=models
    counts["BRANCH"] = db.execute("""SELECT COUNT(*) FROM import_receipt_row r INDEXED BY idx_receipt_branch_change
                                    WHERE receipt_id=? AND """+BRANCH_SQL,(receipt_id,)).fetchone()[0]
    evidence={"IDENTITY":"import_receipt_identity","MODEL":"import_receipt_model"}.get(category)
    source = f""" FROM {evidence} k CROSS JOIN import_receipt_row r
                 ON r.receipt_id=k.receipt_id AND r.ordinal=k.ordinal""" if evidence else " FROM import_receipt_row r"
    source += """ LEFT JOIN message m ON m.message_id=r.message_id AND m.conversation_id=?
                  WHERE r.receipt_id=?"""
    params = [item["conversation_id"],receipt_id]
    if category:
        if category=="BRANCH":
            source += " AND "+BRANCH_SQL
        elif not evidence:
            source += " AND r.outcome=?"
            params.append(category)
        total = counts.get(category,0)
    if focus_message_id is not None:
        target = db.execute("SELECT r.ordinal"+source+" AND m.message_id=?",[*params,focus_message_id]).fetchone()
        if not target:
            raise HTTPException(404,"这条消息不在该次写入与筛选范围内")
        prior = db.execute("SELECT COUNT(*)"+source+" AND r.ordinal<?",[*params,target[0]]).fetchone()[0] if category else target[0]-1
        response["offset"] = offset = prior//limit*limit
    rows = db.execute("""SELECT r.file_position AS position,m.message_id,r.seq_at_import AS seq_no,r.outcome,r.before_main,
                       r.after_main,r.parent_changed,m.speaker,substr(m.content,1,220) AS excerpt,length(m.content) AS length,
                       EXISTS(SELECT 1 FROM import_receipt_identity k WHERE k.receipt_id=r.receipt_id AND k.ordinal=r.ordinal) AS identity_added,
                       (SELECT model_name FROM import_receipt_model k WHERE k.receipt_id=r.receipt_id AND k.ordinal=r.ordinal) AS model_added""" +
                      source+" ORDER BY r.ordinal LIMIT ? OFFSET ?",[*params,limit,offset])
    return {**response,"phase":"COMMITTED","receipt_id":receipt_id,"counts":counts,"total":total,"items":[dict(r) for r in rows]}


def batch_page(db,owner,batch_id,category,query,offset,limit):
    # One group per write. Two same-named files can write to the same import_item
    # in a task, yet their decisions and selection targets remain distinct.
    base = """WITH changes AS (
      SELECT i.item_id,i.file_name,c.title,c.conversation_id,p.receipt_id,p.mode,
      SUM(CASE WHEN r.outcome='ADDED' THEN 1 ELSE 0 END) AS added,
      SUM(CASE WHEN r.outcome='MATCHED' THEN 1 ELSE 0 END) AS matched,
      SUM(CASE WHEN r.outcome='RETAINED' THEN 1 ELSE 0 END) AS retained,
      (SELECT count(*) FROM import_receipt_identity k WHERE k.receipt_id=p.receipt_id) AS identities,
      (SELECT count(*) FROM import_receipt_model k WHERE k.receipt_id=p.receipt_id) AS models,
      EXISTS(SELECT 1 FROM import_receipt_chatgpt_state s WHERE s.receipt_id=p.receipt_id
             AND s.archived IS NOT s.previous_archived) AS state_changes,
      SUM(CASE WHEN """+BRANCH_SQL+""" THEN 1 ELSE 0 END) AS branch,
      CASE WHEN p.receipt_id IS NULL THEN 1 ELSE 0 END AS legacy
      FROM import_item i JOIN conversation c USING(conversation_id) JOIN import_batch b USING(batch_id)
      LEFT JOIN import_receipt p USING(item_id) LEFT JOIN import_receipt_row r USING(receipt_id)
      WHERE b.batch_id=:batch AND b.owner_id=:owner AND c.owner_id=:owner
      GROUP BY i.item_id,p.receipt_id) """
    where = """(instr(lower(file_name),lower(:q))>0 OR instr(lower(title),lower(:q))>0)
               AND (CASE :category WHEN 'ADDED' THEN added WHEN 'MATCHED' THEN matched WHEN 'BRANCH' THEN branch
                    WHEN 'RETAINED' THEN retained WHEN 'IDENTITY' THEN identities WHEN 'MODEL' THEN models
                    WHEN 'STATE' THEN state_changes WHEN 'SOURCE' THEN legacy ELSE 1 END)>0"""
    args = {"batch":batch_id,"owner":owner,"category":category,"q":query.strip(),"limit":limit,"offset":offset}
    totals = db.execute(base+"""SELECT COUNT(receipt_id) AS writes,COALESCE(SUM(legacy),0) AS legacy,
      COALESCE(SUM(added),0) AS added,COALESCE(SUM(matched),0) AS matched,COALESCE(SUM(retained),0) AS retained,
      COALESCE(SUM(branch),0) AS branch,COALESCE(SUM(identities),0) AS identities,COALESCE(SUM(models),0) AS models,
      COALESCE(SUM(state_changes),0) AS state_changes,
      COUNT(CASE WHEN """+where+" THEN 1 END) AS total FROM changes",args).fetchone()
    rows = db.execute(base+"SELECT * FROM changes WHERE "+where+" ORDER BY item_id,receipt_id LIMIT :limit OFFSET :offset",args)
    return {"batch_id":batch_id,"summary":dict(totals),"items":[dict(row) for row in rows],"total":totals["total"],"offset":offset}


def message_sources(db,owner,message_id,offset,limit):
    message = db.execute("""SELECT m.message_id,m.seq_no,m.conversation_id,m.speaker,substr(m.content,1,160) AS excerpt,
        c.title,c.source_conversation_id,s.platform_name AS platform,k.external_key,mm.model_name
        FROM message m JOIN conversation c USING(conversation_id) JOIN conversation_source s USING(source_id)
        LEFT JOIN imported_message_key k ON k.message_id=m.message_id AND k.conversation_id=c.conversation_id
        LEFT JOIN message_model mm ON mm.message_id=m.message_id
        WHERE m.message_id=? AND c.owner_id=?""",(message_id,owner)).fetchone()
    if not message:
        raise HTTPException(404,"找不到这条来源消息")
    # A branch transition for an omitted message is an event, but the file
    # does not acquire a source link merely because the current path changed.
    events = """WITH events AS (
        SELECT i.item_id,i.file_name,b.batch_id,b.label,b.archived,p.receipt_id,p.created_at,r.file_position,
               r.outcome,r.before_main,r.after_main,r.parent_changed,
               EXISTS(SELECT 1 FROM import_receipt_identity k WHERE k.receipt_id=r.receipt_id AND k.ordinal=r.ordinal) AS identity_added,
               (SELECT model_name FROM import_receipt_model k WHERE k.receipt_id=r.receipt_id AND k.ordinal=r.ordinal) AS model_added
        FROM import_receipt_row r JOIN import_receipt p USING(receipt_id) JOIN import_item i USING(item_id)
        JOIN import_batch b USING(batch_id)
        WHERE r.message_id=:mid AND i.conversation_id=:cid AND b.owner_id=:owner
        UNION ALL SELECT i.item_id,i.file_name,b.batch_id,b.label,b.archived,NULL,b.created_at,NULL,'SOURCE',NULL,NULL,0,0,NULL
        FROM message_origin o JOIN import_item i USING(item_id) JOIN import_batch b USING(batch_id)
        WHERE o.message_id=:mid AND i.conversation_id=:cid AND b.owner_id=:owner AND NOT EXISTS (
            SELECT 1 FROM import_receipt p JOIN import_receipt_row r USING(receipt_id)
            WHERE p.item_id=i.item_id AND r.message_id=:mid AND r.outcome IN ('ADDED','MATCHED'))) """
    args = {"cid":message["conversation_id"],"mid":message_id,"owner":owner,"offset":offset,"limit":limit}
    totals = db.execute(events+"""SELECT COUNT(*) AS total,
                       COUNT(DISTINCT CASE WHEN outcome<>'RETAINED' THEN item_id END) AS source_items,
                       COUNT(DISTINCT CASE WHEN outcome<>'RETAINED' THEN CASE WHEN a.receipt_id IS NULL THEN 'item:'||item_id
                           ELSE 'zip:'||batch_id||':'||a.upload_position||':'||a.member_name END END) AS source_documents,
                       COUNT(DISTINCT CASE WHEN outcome<>'RETAINED' THEN batch_id END) AS source_batches
                       FROM events LEFT JOIN import_receipt_archive a USING(receipt_id)""",args).fetchone()
    rows = db.execute(events+"""SELECT e.*,a.archive_name,a.member_name,a.upload_position,s.archived AS source_archived FROM events e
                       LEFT JOIN import_receipt_archive a USING(receipt_id)
                       LEFT JOIN import_receipt_chatgpt_state s USING(receipt_id)
                       ORDER BY e.created_at,e.receipt_id,e.batch_id,e.item_id LIMIT :limit OFFSET :offset""",args)
    return {"message":dict(message),**dict(totals),"offset":offset,"items":[dict(row) for row in rows]}
