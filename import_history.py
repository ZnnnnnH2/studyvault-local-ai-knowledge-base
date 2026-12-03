"""Stable message identities, import batches and evidence attached to source files."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from pathlib import PurePosixPath
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
import import_delta


def filename(path):
    return PurePosixPath(str(path).replace(chr(92), "/")).name


def batch_context(label):
    return {"batch_token": uuid.uuid4().hex, "batch_label": label}


def add_item(db, owner, conversation, parsed):
    token = parsed.get("batch_token") or uuid.uuid4().hex
    name = filename(parsed["path"])
    db.execute("INSERT OR IGNORE INTO import_batch(owner_id,token,label) VALUES(?,?,?)",
               (owner, token, parsed.get("batch_label") or name))
    batch = db.execute("SELECT batch_id FROM import_batch WHERE owner_id=? AND token=?", (owner, token)).fetchone()[0]
    branch = json.dumps(parsed["branch"], ensure_ascii=False, separators=(",", ":")) if parsed.get("branch") else None
    item = db.execute("""INSERT INTO import_item(batch_id,conversation_id,file_name,branch_json) VALUES(?,?,?,?)
                         ON CONFLICT(batch_id,conversation_id,file_name) DO UPDATE SET branch_json=excluded.branch_json
                         RETURNING item_id""", (batch, conversation, name, branch)).fetchone()[0]
    if parsed.get("inferred_tip"):
        db.execute("""INSERT INTO import_inferred_path(item_id,tip_key) VALUES(?,?)
                   ON CONFLICT(item_id) DO UPDATE SET tip_key=excluded.tip_key""",(item,parsed["inferred_tip"]))
    elif branch:
        db.execute("DELETE FROM import_inferred_path WHERE item_id=?",(item,))
    return item, batch


def record_existing(db, owner, conversation, parsed, *, newly_created=False):
    item, _ = add_item(db, owner, conversation, parsed)
    db.execute("INSERT OR IGNORE INTO message_origin SELECT ?,message_id FROM message WHERE conversation_id=?", (item, conversation))
    if newly_created:
        import_delta.save_snapshot(db,item,conversation)


def initialize(db):
    # Old databases recorded one import_job per conversation. Its file is known,
    # while the boundaries of a multi-file upload cannot be reconstructed.
    rows = db.execute("""SELECT c.owner_id,c.conversation_id,j.file_name,j.created_at,j.import_job_id
                         FROM conversation c JOIN import_job j USING(import_job_id)
                         WHERE NOT EXISTS (SELECT 1 FROM import_item i WHERE i.conversation_id=c.conversation_id)""").fetchall()
    for row in rows:
        context = {"path": row["file_name"], "batch_token": f"legacy-{row['import_job_id']}",
                   "batch_label": f"历史导入 · {filename(row['file_name'])}"}
        record_existing(db, row["owner_id"], row["conversation_id"], context)
        db.execute("UPDATE import_batch SET created_at=? WHERE token=? AND owner_id=?",
                   (row["created_at"], context["batch_token"], row["owner_id"]))


def linear_match(old, new, *, require_unique=False):
    """Return the IDs for a contained export or an overlapping continuation in O(n + m)."""
    if not old:
        return [None] * len(new)
    dated = all(r["created_at"] for r in old) and all(r.get("created_at") for r in new)
    def key(row):
        return (row["speaker"], row["content"], row["created_at"] if dated else None)
    pattern = list(map(key, new))
    if not pattern:
        return []
    failure = [0] * len(pattern)
    prefix = 0
    for i in range(1, len(pattern)):
        while prefix and pattern[i] != pattern[prefix]:
            prefix = failure[prefix - 1]
        if pattern[i] == pattern[prefix]:
            prefix += 1
        failure[i] = prefix
    matched = 0
    occurrences = [0] * (len(pattern)+1) if require_unique else None
    full_end = None
    for i, row in enumerate(old):
        value = key(row)
        while matched and value != pattern[matched]:
            matched = failure[matched - 1]
        if value == pattern[matched]:
            matched += 1
        if occurrences is not None:
            occurrences[matched] += 1
        if matched == len(pattern):
            if not require_unique:
                return [r["message_id"] for r in old[i + 1 - matched:i + 1]]
            if full_end is not None:
                return None
            full_end = i + 1
            matched = failure[matched-1]
    if full_end is not None:
        return [r["message_id"] for r in old[full_end-len(pattern):full_end]]
    if matched:
        if occurrences is not None:
            # Count shorter matching prefixes which ended at the same places.
            for length in range(len(pattern),0,-1):
                occurrences[failure[length-1]] += occurrences[length]
            if occurrences[matched]>1:
                return None
        return [r["message_id"] for r in old[-matched:]] + [None] * (len(new) - matched)
    if dated:
        try:
            if min(datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) for r in new) > max(
                datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) for r in old
            ):
                return [None] * len(new)
        except (TypeError, ValueError):
            pass
    return None


def anchored_match(old, messages, positions):
    # An old file can have IDs for only part of a conversation. Align the new
    # contiguous export against all of its already-known anchors, even if the
    # same text occurs twice elsewhere in the library.
    offsets={i-positions[r["external_key"]]+1 for i,r in enumerate(old) if r["external_key"] in positions}
    if len(offsets)!=1 or min(offsets)<0:
        return None
    start=offsets.pop()
    ids=[]
    for i,message in enumerate(messages,start):
        if i>=len(old):
            ids.append(None)
            continue
        row=old[i]
        if row["speaker"]!=message["speaker"] or row["content"]!=message["content"]:
            return None
        if row["external_key"] and row["external_key"]!=message.get("external_key"):
            return None
        if not row["external_key"] and row["created_at"] and message.get("created_at") and row["created_at"]!=message["created_at"]:
            return None
        ids.append(row["message_id"])
    return ids


def latest_branch_item(db, conversation, *, outside_selection=False):
    # Items identify a file within a batch and can be updated more than once.
    # Receipts order the actual commits. Earlier databases only recorded items.
    remaining = " AND i.batch_id NOT IN selected_batch" if outside_selection else ""
    return db.execute("""SELECT i.item_id,i.batch_id,
                  (SELECT MAX(receipt_id) FROM import_receipt WHERE item_id=i.item_id) AS last_write
                  FROM import_item i JOIN conversation c USING(conversation_id)
                  JOIN import_batch b ON b.batch_id=i.batch_id AND b.owner_id=c.owner_id
                  WHERE i.conversation_id=? AND i.branch_json IS NOT NULL""" + remaining +
                  " ORDER BY last_write DESC,i.item_id DESC LIMIT 1",(conversation,)).fetchone()


def source_state(db,conversation,parsed):
    if "source_archived" not in parsed:
        return None
    last = None
    if conversation is not None:
        last = db.execute("""SELECT s.archived FROM import_item i CROSS JOIN import_receipt p
            CROSS JOIN import_receipt_chatgpt_state s WHERE i.conversation_id=? AND p.item_id=i.item_id
            AND s.receipt_id=p.receipt_id ORDER BY p.receipt_id DESC LIMIT 1""",(conversation,)).fetchone()
    return {"previous":bool(last[0]) if last else None,"reported":parsed["source_archived"]}


def plan(db, conversation, parsed):
    messages = parsed["messages"]
    keys = [m.get("external_key") for m in messages]
    positions = {}
    for position,key in enumerate(keys,1):
        if key and key in positions:
            raise import_delta.IdentityConflict("同一会话中出现重复的原始消息标识，请核对导出文件",position,
                                                previous_position=positions[key])
        if key:
            positions[key] = position
    observed = source_state(db,conversation,parsed)
    if conversation is None:
        return {"status": "NEW", "ids": [None] * len(messages), "source_state":observed}
    by_identity = bool(positions) and len(positions)==len(messages) and db.execute(
        "SELECT 1 FROM imported_message_key WHERE conversation_id=? LIMIT 1",(conversation,)).fetchone() is not None
    old = None
    missing_old_keys = False
    if by_identity:
        # A two-turn Agent export must not read the text of a whole semester.
        # Drive the composite identity index from the incoming IDs. This also
        # handles large exports without relying on SQLite's bind-count limit.
        matching = db.execute("""SELECT m.message_id,m.speaker,m.content,k.external_key
                  FROM json_each(?) AS input CROSS JOIN imported_message_key k CROSS JOIN message m
                  WHERE k.conversation_id=? AND k.external_key=input.value AND m.message_id=k.message_id
                    AND m.conversation_id=k.conversation_id""",(json.dumps(keys),conversation))
        known = {r["external_key"]:r for r in matching}
        # When all requested IDs already match, the indexed lookup above is sufficient.
        # If the old export was fully keyed, different IDs safely identify new turns.
        if len(known)<len(positions):
            missing_old_keys=db.execute("""SELECT (SELECT COUNT(*) FROM message WHERE conversation_id=:cid)>
                    (SELECT COUNT(*) FROM imported_message_key WHERE conversation_id=:cid)""",{"cid":conversation}).fetchone()[0]
    if not by_identity or missing_old_keys:
        old = db.execute("""SELECT m.message_id,m.speaker,m.content,m.created_at,k.external_key
                            FROM message m LEFT JOIN imported_message_key k ON k.message_id=m.message_id AND k.conversation_id=m.conversation_id
                            WHERE m.conversation_id=? ORDER BY m.seq_no""", (conversation,)).fetchall()
        known = {r["external_key"]: r for r in old if r["external_key"]}
    for key,position in positions.items():
        row = known.get(key)
        msg = messages[position-1]
        if row and (row["speaker"],row["content"]) != (msg["speaker"],msg["content"]):
            raise import_delta.IdentityConflict("已有消息的原始标识相同但角色或正文不同，请核对导出版本",position,
                                                message_id=row["message_id"])
    if old is None:
        ids = [known[key]["message_id"] if key in known else None for key in keys]
    elif by_identity and any(key in known for key in positions):
        ids = anchored_match(old,messages,positions)
    else:
        ids = linear_match(old,messages,require_unique=any(key not in known for key in positions))
    alignment_position = None
    if ids is not None and known and old is not None:
        keyed_rows = {row["message_id"]:key for key,row in known.items()}
        for position,(key,mid) in enumerate(zip(keys,ids),1):
            if key and ((key in known and known[key]["message_id"] != mid) or
                        (mid in keyed_rows and keyed_rows[mid] != key)):
                # Repeated text can match a different copy. The positional
                # match must never supersede a stable ID on either side.
                ids = None
                alignment_position = position
                break
    if by_identity and old is not None and ids is None:
        unkeyed={(r["speaker"],r["content"]) for r in old if not r["external_key"]}
        possible=next((i for i,m in enumerate(messages,1) if m["external_key"] not in known and
                       (m["speaker"],m["content"]) in unkeyed),None)
        if possible is None:
            ids=[known[key]["message_id"] if key in known else None for key in keys]
    manual = False
    if ids is None:
        anchors = [known[key]["message_id"] if key in known else None for key in keys]
        if parsed.get("append_without_overlap"):
            ids = anchors
            manual = True
        else:
            return {"status":"DUPLICATE","ids":[],"needs_alignment":True,"anchor_ids":anchors,
                    "alignment_position":alignment_position}
    new_identities = [i for i,(key,mid) in enumerate(zip(keys,ids),1) if key and mid is not None and key not in known]
    new_models = missing_models(db,ids,messages)
    has_changes = None in ids or bool(new_identities) or bool(new_models) or (observed and observed["previous"]!=observed["reported"])
    if not has_changes and parsed.get("branch"):
        latest = latest_branch_item(db,conversation)
        snapshot = db.execute("SELECT branch_json FROM import_item WHERE item_id=?",(latest["item_id"],)).fetchone() if latest else None
        # Old receipts preserve the original exporter's object order. Compare
        # graph semantics so reordered JSON alone never creates a new batch.
        def graph(nodes):
            return {n["key"]:(n["parent"],bool(n["active"]),n["speaker"]) for n in nodes}
        has_changes = not snapshot or graph(json.loads(snapshot[0])) != graph(parsed["branch"])
    return {"status":"UPDATE" if has_changes else "DUPLICATE","ids":ids,"manual":manual,
            "new_identities":new_identities,"new_models":new_models,"source_state":observed}


def write_messages(db, owner, conversation, parsed, ids, mode, new_identities=(),new_models=None,source_state=None):
    before = import_delta.branch_before(db,conversation) if parsed.get("branch") and mode != "CREATE" else {}
    item, batch = add_item(db, owner, conversation, parsed)
    seq = db.execute("SELECT COALESCE(MAX(seq_no),0) FROM message WHERE conversation_id=?", (conversation,)).fetchone()[0]
    needed = {mid for mid in ids if mid is not None}
    needed.update(mid for mid,active,_ in before.values() if active)
    seqs = dict(db.execute("""SELECT m.message_id,m.seq_no FROM json_each(?) AS input CROSS JOIN message m
                              WHERE m.message_id=input.value AND m.conversation_id=?""",
                           (json.dumps(list(needed)),conversation))) if needed else {}
    positions = []
    for msg, mid in zip(parsed["messages"], ids):
        if mid is None:
            seq += 1
            mid = db.execute("INSERT INTO message(conversation_id,seq_no,speaker,content,created_at) VALUES(?,?,?,?,?)",
                             (conversation, seq, msg["speaker"], msg["content"], msg.get("created_at"))).lastrowid
            seqs[mid] = seq
        positions.append((mid,seqs[mid]))
        if msg.get("external_key"):
            db.execute("INSERT OR IGNORE INTO imported_message_key VALUES(?,?,?)", (conversation, msg["external_key"], mid))
        save_model(db, mid, msg)
        db.execute("INSERT OR IGNORE INTO message_origin VALUES(?,?)", (item, mid))
    if parsed.get("branch"):
        sync_branch(db, conversation, parsed["branch"])
    receipt = import_delta.save_receipt(db,item,mode,import_delta.changes(parsed,ids,before),positions,seqs,new_identities,new_models)
    if parsed.get("archive_name"):
        db.execute("INSERT INTO import_receipt_archive VALUES(?,?,?,?)",
                   (receipt,parsed["archive_name"],parsed["member_name"],parsed["upload_position"]))
    if source_state is not None:
        db.execute("INSERT INTO import_receipt_chatgpt_state VALUES(?,?,?)",(receipt,source_state["reported"],source_state["previous"]))
    return batch, receipt


def sync_branch(db, conversation, nodes):
    keys = dict(db.execute("SELECT external_key,message_id FROM imported_message_key WHERE conversation_id=?", (conversation,)))
    by_key = {n["key"]: n for n in nodes}
    inherited = {}
    links = []
    for key in by_key:
        pending, seen = [], set()
        while key in by_key and key not in inherited:
            if key in seen:
                raise ValueError("导出的对话分支存在循环，请核对原始文件")
            seen.add(key)
            pending.append(key)
            key = by_key[key]["parent"]
        depth, question = inherited.get(key, (0, None))
        for key in reversed(pending):
            node = by_key[key]
            depth += 1
            mid = keys.get(key)
            parent = keys.get(node["parent"])
            if mid:
                links.append((mid, parent, question, depth, node["active"]))
                if node["speaker"] == "user":
                    question = mid
            inherited[key] = (depth, question)
    db.execute("UPDATE imported_branch_link SET active=0 WHERE message_id IN (SELECT message_id FROM message WHERE conversation_id=?)", (conversation,))
    db.executemany("""INSERT INTO imported_branch_link(message_id,parent_id,question_id,depth,active) VALUES(?,?,?,?,?)
                    ON CONFLICT(message_id) DO UPDATE SET parent_id=excluded.parent_id,question_id=excluded.question_id,depth=excluded.depth,active=excluded.active""", links)


def path_query(db, conversation, focus_message_id, path_message_id=None):
    anchor = path_message_id if path_message_id is not None else focus_message_id
    args = {"cid":conversation, "anchor":anchor, "focus":focus_message_id}
    if anchor is not None:
        target = db.execute("""SELECT COALESCE(l.active,1) FROM message m LEFT JOIN imported_branch_link l USING(message_id)
                               WHERE m.conversation_id=? AND m.message_id=?""", (conversation, anchor)).fetchone()
        if not target:
            raise HTTPException(404, "这条来源消息已移除或不属于当前会话")
        if not target[0]:
            return """WITH RECURSIVE ancestors(mid) AS (
                   SELECT :anchor UNION SELECT l.parent_id FROM imported_branch_link l JOIN ancestors a ON l.message_id=a.mid WHERE l.parent_id IS NOT NULL),
                   continuation(mid) AS (
                   SELECT :anchor UNION SELECT child.message_id FROM continuation path JOIN imported_branch_link child ON child.parent_id=path.mid
                   WHERE NOT EXISTS(SELECT 1 FROM imported_branch_link sibling WHERE sibling.parent_id=path.mid AND sibling.message_id<>child.message_id)),
                   chain(mid) AS (SELECT mid FROM ancestors UNION SELECT mid FROM continuation),
                   visible AS (SELECT m.message_id,l.depth AS path_order,l.active AS is_main_path FROM chain
                   JOIN message m ON m.message_id=chain.mid JOIN imported_branch_link l USING(message_id)
                   WHERE m.conversation_id=:cid) """, args, anchor
    return """WITH visible AS (SELECT message_id,path_order,1 AS is_main_path FROM active_chat_message WHERE conversation_id=:cid) """, args, None


def reading_path(db, conversation, focus_message_id):
    sql, args, _ = path_query(db,conversation,focus_message_id)
    return db.execute(sql + """SELECT m.*,v.path_order,v.is_main_path FROM visible v JOIN message m USING(message_id)
                             ORDER BY v.path_order,m.message_id""", args)


def reading_window(db, conversation, focus_message_id, limit, path_message_id=None, start=None):
    sql, args, anchor = path_query(db, conversation, focus_message_id, path_message_id)
    if limit is None:
        if focus_message_id is not None and not db.execute(sql+"SELECT 1 FROM visible WHERE message_id=:focus",args).fetchone():
            raise HTTPException(404, "这条消息不属于选中的阅读路径")
        rows = db.execute(sql+"""SELECT m.*,v.path_order,v.is_main_path FROM visible v JOIN message m USING(message_id)
                               ORDER BY v.path_order,m.message_id""",args).fetchall()
        return rows, {"total":len(rows),"start":0,"limit":None,"previous_message_id":None,"next_message_id":None,"path_message_id":anchor}
    if limit < 1:
        raise HTTPException(400, "每段至少显示一条消息")
    args.update(size=limit, start=max(start or 0,0))
    page = db.execute(sql + """, positions AS (
              SELECT v.*,row_number() OVER (ORDER BY path_order,message_id)-1 AS pos FROM visible v),
            extent AS (SELECT count(*) AS total,max(CASE WHEN message_id=:focus THEN pos END) AS target FROM positions),
            bounds AS (SELECT total,target,(CASE WHEN :focus IS NULL THEN min(:start,max(total-1,0))
                                                ELSE coalesce(target,0) END / :size) * :size AS first FROM extent)
            SELECT bounds.*,p.message_id,p.pos,p.path_order,p.is_main_path FROM bounds LEFT JOIN positions p
              ON p.pos BETWEEN first AND first+:size-1 OR p.pos IN (first-:size,first+:size) ORDER BY p.pos""",args).fetchall()
    first = page[0]["first"]
    if focus_message_id is not None and page[0]["target"] is None:
        raise HTTPException(404, "这条消息不属于选中的阅读路径")
    meta = {"total":page[0]["total"], "start":first,"limit":limit,"path_message_id":anchor,"previous_message_id":None,"next_message_id":None}
    included = []
    for item in page:
        if item["pos"] is None:
            continue
        if item["pos"] < first:
            meta["previous_message_id"] = item["message_id"]
        elif item["pos"] >= first + limit:
            meta["next_message_id"] = item["message_id"]
        else:
            included.append(item)
    mids = json.dumps([r["message_id"] for r in included])
    full = {row["message_id"]:dict(row) for row in db.execute("SELECT * FROM message WHERE message_id IN (SELECT value FROM json_each(?))",(mids,))}
    rows = [{**full[r["message_id"]], "path_order":r["path_order"],"is_main_path":r["is_main_path"]} for r in included]
    return rows, meta


def reported_model(msg):
    model = msg.get("model_name")
    if msg["speaker"] == "assistant" and isinstance(model, str) and model.strip():
        return model.strip()[:200]
    return None


def missing_models(db,ids,messages):
    reported = [(position,mid,model) for position,(mid,msg) in enumerate(zip(ids,messages),1)
                if mid is not None and (model:=reported_model(msg))]
    if not reported:
        return {}
    existing = dict(db.execute("""SELECT m.message_id,m.model_name FROM json_each(?) input
                                 CROSS JOIN message_model m ON m.message_id=input.value""",
                               (json.dumps([mid for _,mid,_ in reported]),)))
    additions = {}
    for position,mid,model in reported:
        if mid not in existing:
            additions[position]=model
        elif existing[mid]!=model:
            raise import_delta.IdentityConflict("已匹配的回答具有不同的来源模型，请核对导出版本",position,message_id=mid)
    return additions


def save_model(db, mid, msg):
    if model:=reported_model(msg):
        db.execute("INSERT OR IGNORE INTO message_model(message_id,model_name) VALUES(?,?)", (mid, model))


class BatchSelection(BaseModel):
    batch_ids: list[int] = Field(min_length=1, max_length=200)


class ArchiveSelection(BatchSelection):
    archived: bool


class DeleteSelection(BatchSelection):
    confirmation: str


def select_batches(db, owner, ids):
    ids = sorted(set(ids))
    db.execute("CREATE TEMP TABLE selected_batch(batch_id INTEGER PRIMARY KEY)")
    db.executemany("INSERT INTO selected_batch VALUES(?)", [(i,) for i in ids])
    found = db.execute("SELECT COUNT(*) FROM import_batch JOIN selected_batch USING(batch_id) WHERE owner_id=?", (owner,)).fetchone()[0]
    if found != len(ids):
        raise HTTPException(404, "批次不存在或不属于当前用户")
    return ids


def deletion_impact(db, owner, ids):
    ids = select_batches(db, owner, ids)
    db.execute("""CREATE TEMP TABLE removed_conversation AS
        SELECT DISTINCT c.conversation_id FROM selected_batch s JOIN import_item i USING(batch_id) JOIN conversation c USING(conversation_id)
        WHERE c.owner_id=? AND NOT EXISTS (SELECT 1 FROM import_item other WHERE other.conversation_id=i.conversation_id AND other.batch_id NOT IN selected_batch)""", (owner,))
    db.execute("""CREATE TEMP TABLE removed_message AS
        SELECT m.message_id FROM message m WHERE m.conversation_id IN removed_conversation
        UNION SELECT o.message_id FROM selected_batch s JOIN import_item i USING(batch_id) JOIN message_origin o USING(item_id)
        JOIN message m ON m.message_id=o.message_id AND m.conversation_id=i.conversation_id
        JOIN conversation c ON c.conversation_id=m.conversation_id
        WHERE c.owner_id=? AND NOT EXISTS (SELECT 1 FROM message_origin kept JOIN import_item ki USING(item_id)
                                          WHERE kept.message_id=o.message_id AND ki.batch_id NOT IN selected_batch)""", (owner,))
    db.execute("""CREATE TEMP TABLE branch_fallback(conversation_id INTEGER PRIMARY KEY,old_item INTEGER,
                  old_write INTEGER,new_item INTEGER,new_write INTEGER)""")
    selected = set(ids)
    possible = db.execute("""SELECT DISTINCT i.conversation_id FROM import_item i JOIN selected_batch USING(batch_id)
              JOIN conversation c USING(conversation_id) WHERE c.owner_id=? AND i.branch_json IS NOT NULL
              AND i.conversation_id NOT IN removed_conversation""",(owner,))
    for (cid,) in possible:
        current=latest_branch_item(db,cid)
        if current is None or current["batch_id"] not in selected:
            continue
        following=latest_branch_item(db,cid,outside_selection=True)
        db.execute("INSERT INTO branch_fallback VALUES(?,?,?,?,?)",
                   (cid,current["item_id"],current["last_write"] or 0,following["item_id"] if following else None,
                    (following["last_write"] or 0) if following else 0))
    metrics = {
        "conversations": "SELECT conversation_id FROM removed_conversation ORDER BY 1",
        "messages": "SELECT message_id FROM removed_message ORDER BY 1",
        "annotations": "SELECT annotation_id FROM annotation WHERE message_id IN removed_message ORDER BY 1",
        "cards": "SELECT review_card_id FROM review_card WHERE message_id IN removed_message ORDER BY 1",
        "review_logs": "SELECT review_log_id FROM review_log WHERE review_card_id IN (SELECT review_card_id FROM review_card WHERE message_id IN removed_message) ORDER BY 1",
        "comparisons": "SELECT comparison_id FROM answer_comparison WHERE answer_a IN removed_message OR answer_b IN removed_message ORDER BY comparison_id",
        "folder_entries": "SELECT folder_id,message_id FROM topic_folder_message WHERE message_id IN removed_message ORDER BY folder_id,message_id",
        "rehearsal_entries": """SELECT rowid,position,card_id FROM rehearsal_item WHERE card_id IN
                                (SELECT review_card_id FROM review_card WHERE message_id IN removed_message) ORDER BY rowid""",
        "source_items": "SELECT item_id FROM import_item WHERE batch_id IN selected_batch ORDER BY 1",
        "writes": """SELECT p.receipt_id FROM import_receipt p JOIN import_item i USING(item_id)
                     WHERE i.batch_id IN selected_batch ORDER BY 1""",
        "branch_fallbacks": "SELECT conversation_id,old_item,old_write,coalesce(new_item,0),new_write FROM branch_fallback ORDER BY 1",
        "shared_messages": """SELECT DISTINCT o.message_id FROM message_origin o JOIN import_item i USING(item_id)
                               JOIN message m ON m.message_id=o.message_id AND m.conversation_id=i.conversation_id
                               JOIN conversation c ON c.conversation_id=m.conversation_id
                               JOIN import_batch b ON b.batch_id=i.batch_id AND b.owner_id=c.owner_id
                               WHERE i.batch_id IN selected_batch AND o.message_id NOT IN removed_message ORDER BY 1""",
    }
    digest = hashlib.sha256(json.dumps(ids).encode())
    result = {"batch_ids": ids}
    for name, sql in metrics.items():
        digest.update(name.encode())
        result[name] = 0
        for row in db.execute(sql):
            for column in row:
                digest.update(column.to_bytes(8, "big", signed=True))
            result[name] += 1
    result["confirmation"] = digest.hexdigest()
    result["branch_examples"] = [dict(row) for row in db.execute("""SELECT f.conversation_id,c.title,i.file_name,i.batch_id
        FROM branch_fallback f JOIN conversation c USING(conversation_id) LEFT JOIN import_item i ON i.item_id=f.new_item
        ORDER BY f.conversation_id LIMIT 5""")]
    return result


def create_router(backend):
    router = APIRouter(prefix="/api/history")
    owner = backend.DEMO_USER_ID

    def owned_batch(db, batch_id):
        row = db.execute("SELECT batch_id,label,created_at,archived FROM import_batch WHERE batch_id=? AND owner_id=?", (batch_id, owner)).fetchone()
        if not row:
            raise HTTPException(404, "导入批次不存在")
        return row

    # A re-export may repeat a message in several files within the same batch.
    # Collapse source links before counting or paging derived learning records.
    origins = """WITH origins AS (
        SELECT DISTINCT m.message_id FROM import_item i JOIN message_origin o USING(item_id)
        JOIN message m ON m.message_id=o.message_id AND m.conversation_id=i.conversation_id
        JOIN conversation c ON c.conversation_id=m.conversation_id
        WHERE i.batch_id=:batch AND c.owner_id=:owner
          AND (:cid IS NULL OR m.conversation_id=:cid)) """

    @router.get("/batches")
    def batches(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                q: str = Query("", max_length=180), archived: bool | None = None):
        query = q.strip()
        where = " WHERE b.owner_id=:owner"
        args = {"owner": owner, "q": query, "offset": offset, "limit": limit, "archived": archived}
        if archived is not None:
            where += " AND b.archived=:archived"
        if query:
            where += """ AND (CAST(b.batch_id AS TEXT)=ltrim(:q,'#') OR instr(lower(b.label),lower(:q))>0
                    OR instr(b.created_at,:q)>0 OR EXISTS (SELECT 1 FROM import_item i JOIN conversation c USING(conversation_id)
                       WHERE i.batch_id=b.batch_id AND c.owner_id=:owner
                       AND (instr(lower(i.file_name),lower(:q))>0 OR instr(lower(c.title),lower(:q))>0)))"""
        with backend.connect() as db:
            rows = db.execute("""SELECT b.batch_id,b.label,b.created_at,b.archived,
                            (SELECT COUNT(DISTINCT i.conversation_id) FROM import_item i JOIN conversation c USING(conversation_id)
                                WHERE i.batch_id=b.batch_id AND c.owner_id=:owner) AS conversations,
                            (SELECT COUNT(DISTINCT CASE WHEN ar.receipt_id IS NULL THEN 'file:'||i.file_name
                                      ELSE 'upload:'||ar.upload_position||':'||ar.member_name END)
                                FROM import_item i JOIN conversation c USING(conversation_id)
                                LEFT JOIN import_receipt p USING(item_id) LEFT JOIN import_receipt_archive ar USING(receipt_id)
                                WHERE i.batch_id=b.batch_id AND c.owner_id=:owner) AS files,
                            (SELECT COUNT(DISTINCT CASE WHEN ar.receipt_id IS NULL THEN 'file:'||i.file_name
                                      ELSE 'upload:'||ar.upload_position END) FROM import_item i JOIN conversation c USING(conversation_id)
                                LEFT JOIN import_receipt p USING(item_id) LEFT JOIN import_receipt_archive ar USING(receipt_id)
                                WHERE i.batch_id=b.batch_id AND c.owner_id=:owner) AS uploads,
                            (SELECT MIN(i.file_name) FROM import_item i JOIN conversation c USING(conversation_id)
                                WHERE i.batch_id=b.batch_id AND c.owner_id=:owner) AS first_file,
                            (SELECT COUNT(DISTINCT o.message_id) FROM import_item i JOIN conversation c USING(conversation_id)
                                JOIN message_origin o USING(item_id) JOIN message m ON m.message_id=o.message_id AND m.conversation_id=i.conversation_id
                                WHERE i.batch_id=b.batch_id AND c.owner_id=:owner) AS messages
                            FROM import_batch b""" + where + " ORDER BY b.batch_id DESC LIMIT :limit OFFSET :offset", args)
            return {"items": [dict(r) for r in rows], "total": db.execute("SELECT COUNT(*) FROM import_batch b" + where, args).fetchone()[0]}

    @router.get("/batches/{batch_id}")
    def batch_detail(batch_id: int, limit: int = Query(40, ge=1, le=100), offset: int = Query(0, ge=0)):
        with backend.connect() as db:
            batch = owned_batch(db, batch_id)
            where = " FROM import_item i JOIN conversation c USING(conversation_id) WHERE i.batch_id=? AND c.owner_id=?"
            rows = db.execute("""SELECT i.item_id,c.conversation_id,c.title,i.file_name,
                  (SELECT COUNT(*) FROM message_origin o JOIN message m USING(message_id)
                     WHERE o.item_id=i.item_id AND m.conversation_id=i.conversation_id) AS messages,
                  (SELECT COUNT(*) FROM annotation a JOIN message_origin o USING(message_id) JOIN message m USING(message_id)
                     WHERE o.item_id=i.item_id AND a.author_id=c.owner_id AND m.conversation_id=c.conversation_id) AS annotations,
                  (SELECT COUNT(*) FROM review_card r JOIN message_origin o USING(message_id) JOIN message m USING(message_id)
                     WHERE o.item_id=i.item_id AND r.owner_id=c.owner_id AND m.conversation_id=c.conversation_id) AS cards """ +
                  where + " ORDER BY i.item_id LIMIT ? OFFSET ?", (batch_id, owner, limit, offset))
            summary = db.execute(origins + """
                    SELECT (SELECT COUNT(*) FROM origins) AS messages,
                    (SELECT COUNT(*) FROM annotation JOIN origins USING(message_id) WHERE author_id=:owner) AS annotations,
                    (SELECT COUNT(*) FROM review_card JOIN origins USING(message_id) WHERE owner_id=:owner) AS cards,
                    (SELECT COUNT(*) FROM import_receipt p JOIN import_item i USING(item_id)
                     JOIN conversation c USING(conversation_id) WHERE i.batch_id=:batch AND c.owner_id=:owner) AS writes""",
                    {"owner": owner, "cid": None, "batch": batch_id}).fetchone()
            counts = dict(summary)
            writes = counts.pop("writes")
            return {**dict(batch), "summary":counts, "writes":writes, "items": [dict(r) for r in rows],
                    "total": db.execute("SELECT COUNT(*)" + where, (batch_id, owner)).fetchone()[0]}

    @router.get("/batches/{batch_id}/records")
    def batch_records(batch_id: int, kind: Literal["annotations", "cards"], conversation_id: int | None = None,
                      q: str = Query("", max_length=180), limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
        with backend.connect() as db:
            batch = owned_batch(db, batch_id)
            if kind == "annotations":
                fields = "a.annotation_id AS id,a.content AS text,a.annotation_type AS type,a.is_resolved"
                source = " FROM origins o JOIN annotation a USING(message_id)"
                predicate = "a.author_id=:owner"
                content = "a.content"
            else:
                fields = "r.review_card_id AS id,r.question AS text,r.status AS type,r.due_at"
                source = " FROM origins o JOIN review_card r USING(message_id)"
                predicate = "r.owner_id=:owner"
                content = "r.question"
            source += " JOIN message m USING(message_id) JOIN conversation c USING(conversation_id) WHERE " + predicate
            args = {"owner": owner, "batch": batch_id, "cid": conversation_id, "q": q.strip(), "limit": limit, "offset": offset}
            if args["q"]:
                source += " AND (instr(lower(" + content + "),lower(:q)) OR instr(lower(c.title),lower(:q)))"
            data = db.execute(origins + "SELECT " + fields + ",m.message_id,m.seq_no,c.title,c.conversation_id" +
                              source + " ORDER BY id DESC LIMIT :limit OFFSET :offset", args)
            total = db.execute(origins + "SELECT COUNT(*)" + source, args).fetchone()[0]
            return {"batch": dict(batch), "items": [dict(row) for row in data], "total": total}

    @router.get("/items/{item_id}/changes")
    def import_changes(item_id:int,receipt_id:int | None=None,
                       category:Literal["","ADDED","MATCHED","RETAINED","BRANCH","IDENTITY","MODEL","SOURCE"]="",
                       offset:int=Query(0,ge=0),limit:int=Query(18,ge=1,le=60),focus_message_id:int | None=None):
        with backend.connect() as db:
            db.execute("BEGIN")
            return import_delta.item_page(db,owner,item_id,receipt_id,category,offset,limit,focus_message_id)

    @router.get("/messages/{message_id}/sources")
    def message_sources(message_id:int,offset:int=Query(0,ge=0),limit:int=Query(16,ge=1,le=60)):
        with backend.connect() as db:
            db.execute("BEGIN")
            return import_delta.message_sources(db,owner,message_id,offset,limit)

    @router.get("/batches/{batch_id}/changes")
    def batch_changes(batch_id:int,category:Literal["","ADDED","MATCHED","RETAINED","BRANCH","IDENTITY","MODEL","SOURCE","STATE"]="",
                      q:str=Query("",max_length=180),offset:int=Query(0,ge=0),limit:int=Query(16,ge=1,le=80)):
        with backend.connect() as db:
            db.execute("BEGIN")
            owned_batch(db,batch_id)
            return import_delta.batch_page(db,owner,batch_id,category,q,offset,limit)

    @router.get("/receipts/{receipt_id}/changes")
    def receipt_changes(receipt_id:int,category:Literal["","ADDED","MATCHED","RETAINED","BRANCH","IDENTITY","MODEL","SOURCE"]="",
                        offset:int=Query(0,ge=0),limit:int=Query(18,ge=1,le=60)):
        with backend.connect() as db:
            db.execute("BEGIN")
            receipt = db.execute("SELECT item_id FROM import_receipt WHERE receipt_id=?",(receipt_id,)).fetchone()
            if not receipt:
                raise HTTPException(404,"这份写入记录已移除")
            return import_delta.item_page(db,owner,receipt[0],receipt_id,category,offset,limit)

    @router.get("/cards/{card_id}")
    def card_history(card_id: int):
        with backend.connect() as db:
            row = db.execute("""SELECT r.review_card_id,r.question,m.message_id,m.seq_no,m.content AS message,c.conversation_id,c.title,s.platform_name,
                         ro.review_card_id IS NOT NULL AS from_annotation,a.annotation_id,a.annotation_type,a.content AS annotation
                         FROM review_card r JOIN message m USING(message_id) JOIN conversation c USING(conversation_id) JOIN conversation_source s USING(source_id)
                         LEFT JOIN review_origin ro USING(review_card_id) LEFT JOIN annotation a ON a.annotation_id=ro.annotation_id
                           AND a.author_id=r.owner_id AND a.message_id=r.message_id
                         WHERE r.review_card_id=? AND r.owner_id=? AND c.owner_id=?""", (card_id, owner, owner)).fetchone()
            if not row:
                raise HTTPException(404, "复习卡不存在")
            origins = db.execute("""SELECT b.batch_id,b.label,b.created_at,b.archived,i.file_name FROM message_origin o
                          JOIN import_item i USING(item_id) JOIN import_batch b USING(batch_id)
                          WHERE o.message_id=? AND i.conversation_id=? AND b.owner_id=?
                          ORDER BY b.batch_id,i.item_id""", (row["message_id"], row["conversation_id"], owner))
            return {**dict(row), "origins": [dict(r) for r in origins]}

    @router.get("/branches/{conversation_id}")
    def branches(conversation_id: int, compact: bool = False):
        with backend.connect() as db:
            if not db.execute("SELECT 1 FROM conversation WHERE conversation_id=? AND owner_id=?", (conversation_id, owner)).fetchone():
                raise HTTPException(404, "会话不存在")
            snapshot = latest_branch_item(db,conversation_id)
            content = "substr(m.content,1,72)" if compact else "m.content"
            if snapshot:
                inferred=db.execute("SELECT tip_key FROM import_inferred_path WHERE item_id=?",(snapshot["item_id"],)).fetchone()
                metadata={"inferred_tip":inferred[0]} if inferred else {}
                links = db.execute(f"""SELECT k.external_key AS key,pk.external_key AS parent,l.active,m.speaker,{content} AS content,
                                           length(m.content) AS length,m.message_id,m.seq_no
                                    FROM message m JOIN imported_message_key k USING(message_id) JOIN imported_branch_link l USING(message_id)
                                    LEFT JOIN imported_message_key pk ON pk.message_id=l.parent_id
                                    WHERE m.conversation_id=? ORDER BY l.depth,m.seq_no""", (conversation_id,)).fetchall()
                if links:
                    return {"type": "export",**metadata,"nodes": [{**dict(row), "active": bool(row["active"])} for row in links]}
            messages = db.execute(f"""SELECT m.message_id,m.seq_no,{content} AS content,length(m.content) AS length,m.speaker,k.external_key FROM message m
                                   LEFT JOIN imported_message_key k USING(message_id) WHERE m.conversation_id=? ORDER BY m.seq_no""", (conversation_id,)).fetchall()
            if snapshot:
                nodes = json.loads(db.execute("SELECT branch_json FROM import_item WHERE item_id=?",(snapshot["item_id"],)).fetchone()[0])
                saved = {r["external_key"]: r for r in messages if r["external_key"]}
                for node in nodes:
                    if node["key"] in saved:
                        row = saved[node["key"]]
                        node.update(message_id=row["message_id"], content=row["content"], length=row["length"], seq_no=row["seq_no"])
                return {"type": "export",**metadata,"nodes": nodes}
            return {"type": "linear", "nodes": [
                {"key": str(r["message_id"]), "parent": str(messages[i-1]["message_id"]) if i else None, "active": True,
                 "speaker": r["speaker"], "message_id": r["message_id"], "content": r["content"], "length":r["length"], "seq_no": r["seq_no"]}
                for i, r in enumerate(messages)]}

    @router.get("/branches/{conversation_id}/messages/{message_id}")
    def branch_message(conversation_id: int, message_id: int):
        with backend.connect() as db:
            row = db.execute("""SELECT m.message_id,m.content,m.seq_no FROM message m JOIN conversation c USING(conversation_id)
                                WHERE m.message_id=? AND c.conversation_id=? AND c.owner_id=?""",
                                (message_id,conversation_id,owner)).fetchone()
            if not row:
                raise HTTPException(404, "这条来源消息已移除或不属于当前会话")
            return dict(row)

    @router.post("/archive")
    def archive(payload: ArchiveSelection):
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            ids = select_batches(db, owner, payload.batch_ids)
            db.execute("UPDATE import_batch SET archived=? WHERE batch_id IN selected_batch", (payload.archived,))
            return {"batch_ids": ids, "archived": payload.archived}

    @router.post("/delete-preview")
    def preview_delete(payload: BatchSelection):
        with backend.connect() as db:
            db.execute("BEGIN")
            return deletion_impact(db, owner, payload.batch_ids)

    @router.post("/delete")
    def delete(payload: DeleteSelection):
        with backend.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            impact = deletion_impact(db, owner, payload.batch_ids)
            if payload.confirmation != impact["confirmation"]:
                raise HTTPException(409, "删除范围已变化，请重新预览影响")
            db.execute("DELETE FROM message WHERE message_id IN removed_message")
            db.execute("DELETE FROM conversation WHERE conversation_id IN removed_conversation")
            db.execute("DELETE FROM import_batch WHERE batch_id IN selected_batch")
            for item in db.execute("SELECT conversation_id,new_item FROM branch_fallback"):
                cid = item["conversation_id"]
                if item["new_item"] is not None:
                    snapshot = db.execute("SELECT branch_json FROM import_item WHERE item_id=?",(item["new_item"],)).fetchone()
                    sync_branch(db,cid,json.loads(snapshot[0]))
                else:
                    db.execute("DELETE FROM imported_branch_link WHERE message_id IN (SELECT message_id FROM message WHERE conversation_id=?)", (cid,))
            db.execute("INSERT INTO audit_log(actor_id,operation,table_name,after_data) VALUES(?,'DELETE_BATCH','import_batch',?)",
                       (owner, json.dumps({k: v for k, v in impact.items() if k not in {"confirmation","branch_examples"}})))
            return impact
    return router
