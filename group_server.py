"""Run the shared library separately from each member's private StudyVault database."""
import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated, Literal

import group_errata
import group_insights

from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
ShareText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]
Secret = Annotated[str, StringConstraints(min_length=32, max_length=128)]


class CreateGroup(BaseModel):
    name: Name
    alias: Name
    invite: Secret | None = None
    member_token: Secret | None = None


class JoinGroup(BaseModel):
    invite: str = Field(min_length=8, max_length=100)
    alias: Name
    member_token: Secret | None = None


class SharedBatch(BaseModel):
    entries: list[ShareText] = Field(min_length=1, max_length=12)
    request_id: str | None = Field(None,pattern=r"^[0-9a-f]{32}$")


class EntryVersion(BaseModel):
    version: int = Field(ge=1)
    entry_key: str | None = Field(None,pattern=r"^[0-9a-f]{32}$")


class Replacement(EntryVersion):
    content: ShareText


class IssueIn(BaseModel):
    issue_key: str = Field(pattern=r"^[0-9a-f]{32}$")
    kind: Literal["question", "correction", "card"]
    course: Name
    point: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)] | None = None
    resolved: bool = False


class IssueSync(BaseModel):
    items: list[IssueIn] = Field(max_length=3000)


DDL = """
CREATE TABLE IF NOT EXISTS study_group (
    group_id INTEGER PRIMARY KEY, name TEXT NOT NULL, invite_hash TEXT NOT NULL UNIQUE,
    revision INTEGER NOT NULL DEFAULT 0, revision_key TEXT
);
CREATE TABLE IF NOT EXISTS group_member (
    member_id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES study_group ON DELETE CASCADE,
    alias TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
CREATE INDEX IF NOT EXISTS group_member_group ON group_member(group_id);
CREATE TABLE IF NOT EXISTS shared_entry (
    entry_id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL REFERENCES group_member ON DELETE CASCADE,
    content TEXT NOT NULL, fingerprint TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    version INTEGER NOT NULL DEFAULT 1, updated_at TEXT,
    UNIQUE(member_id, fingerprint)
);
CREATE TABLE IF NOT EXISTS shared_entry_identity (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT REFERENCES shared_entry(entry_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    entry_key TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16))))
);
CREATE TRIGGER IF NOT EXISTS shared_entry_assign_identity AFTER INSERT ON shared_entry BEGIN
    INSERT OR IGNORE INTO shared_entry_identity(entry_id) VALUES(NEW.entry_id);
END;
-- 共性问题：成员同步过来的错题本条目。只有课程名、知识点名、类型、经本人核对的一句话
-- 和是否已弄懂，没有会话标题、原文或个人库里的编号。issue_key 是成员个人库按自己的密钥
-- 算出的不透明编号，用来在下次同步时对齐同一条错题。
CREATE TABLE IF NOT EXISTS shared_issue (
    issue_id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES group_member ON DELETE CASCADE,
    issue_key TEXT NOT NULL CHECK(length(issue_key)=32),
    kind TEXT NOT NULL CHECK(kind IN ('question','correction','card')),
    course TEXT NOT NULL,
    point TEXT,
    topic_key TEXT NOT NULL,
    content TEXT CHECK(content IS NULL OR length(content) BETWEEN 1 AND 400),
    resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1)),
    synced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(member_id, issue_key)
);
CREATE INDEX IF NOT EXISTS shared_issue_topic ON shared_issue(topic_key, member_id);
CREATE TABLE IF NOT EXISTS member_issue_sync (
    member_id INTEGER PRIMARY KEY REFERENCES group_member ON DELETE CASCADE,
    synced_at TEXT NOT NULL, item_count INTEGER NOT NULL CHECK(item_count >= 0)
);
CREATE TABLE IF NOT EXISTS shared_publication_request (
    member_id INTEGER NOT NULL REFERENCES group_member ON DELETE CASCADE,
    request_key TEXT NOT NULL, payload_hash TEXT NOT NULL, entry_keys_json TEXT NOT NULL,
    PRIMARY KEY(member_id,request_key)
);
"""


@contextmanager
def database():
    path = Path(os.getenv("STUDYVAULT_GROUP_DB", Path(__file__).resolve().parent / "studyvault-group.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app):
    with database() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(DDL)
        additions = {
            "study_group": {"revision":"INTEGER NOT NULL DEFAULT 0","revision_key":"TEXT"},
            "group_member": {"active":"INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))"},
            "shared_entry": {"version":"INTEGER NOT NULL DEFAULT 1","updated_at":"TEXT"},
        }
        for table, columns in additions.items():
            existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            for column, definition in columns.items():
                if column not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        db.execute("""INSERT OR IGNORE INTO shared_entry_identity(entry_id)
                      SELECT entry_id FROM shared_entry WHERE entry_id NOT IN (SELECT entry_id FROM shared_entry_identity)""")
        db.execute("UPDATE study_group SET revision_key=lower(hex(randomblob(16))) WHERE revision_key IS NULL")
        group_errata.migrate(db)
    yield


app = FastAPI(title="StudyVault 小组知识库", lifespan=lifespan)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def mark_changed(db, group_id):
    db.execute("UPDATE study_group SET revision=revision+1,revision_key=lower(hex(randomblob(16))) WHERE group_id=?", (group_id,))


def add_member(db, group_id, name, alias, invite, token):
    token = token or secrets.token_urlsafe(32)
    # The first member created the group (often the TA or study lead); their agreement confirms an erratum.
    first = not db.execute("SELECT 1 FROM group_member WHERE group_id=?", (group_id,)).fetchone()
    added = db.execute("""INSERT INTO group_member(group_id,alias,token_hash,role) VALUES(?,?,?,?)
                  ON CONFLICT(token_hash) DO NOTHING""", (group_id, alias, digest(token), "owner" if first else "member")).rowcount
    member_row = db.execute("SELECT group_id,alias FROM group_member WHERE token_hash=?", (digest(token),)).fetchone()
    if member_row["group_id"] != group_id:
        raise HTTPException(409, "成员身份与小组不匹配")
    resumed = db.execute("UPDATE group_member SET active=1 WHERE group_id=? AND token_hash=? AND active=0",
                         (group_id, digest(token))).rowcount
    if added or resumed:
        mark_changed(db, group_id)
    return {"group_id": group_id, "name": name, "invite": invite, "alias": member_row["alias"], "token": token}


def member(db, group_id, authorization, require_active=True):
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "请先加入这个小组")
    row = db.execute("SELECT member_id,active FROM group_member WHERE group_id=? AND token_hash=?",
                     (group_id, digest(authorization[7:]))).fetchone()
    if not row or (require_active and not row["active"]):
        raise HTTPException(403, "成员身份与小组不匹配")
    return row[0]


group_errata.register(app, lambda: database(), lambda *a, **k: member(*a, **k), lambda *a: mark_changed(*a))


@app.get("/health")
def health():
    return {"service": "studyvault-group"}


@app.post("/groups")
def create(payload: CreateGroup):
    invite = payload.invite or secrets.token_urlsafe(24)
    with database() as db:
        db.execute("INSERT INTO study_group(name,invite_hash) VALUES(?,?) ON CONFLICT(invite_hash) DO NOTHING",
                   (payload.name, digest(invite)))
        group = db.execute("SELECT group_id,name FROM study_group WHERE invite_hash=?", (digest(invite),)).fetchone()
        return add_member(db, group["group_id"], group["name"], payload.alias, invite, payload.member_token)


@app.post("/groups/join")
def join(payload: JoinGroup):
    with database() as db:
        row = db.execute("SELECT group_id,name FROM study_group WHERE invite_hash=?", (digest(payload.invite),)).fetchone()
        if not row:
            raise HTTPException(404, "邀请码无效，请向组内成员确认")
        return add_member(db, row["group_id"], row["name"], payload.alias, payload.invite, payload.member_token)


@app.get("/groups/{group_id}/entries")
def list_entries(group_id: int, authorization: str = Header(""), q: str = Query("", max_length=160),
                 limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    with database() as db:
        db.execute("BEGIN")
        reader = member(db, group_id, authorization)
        revision = db.execute("SELECT revision,revision_key FROM study_group WHERE group_id=?", (group_id,)).fetchone()
        members = db.execute("SELECT COUNT(*) FROM group_member WHERE group_id=? AND active=1", (group_id,)).fetchone()[0]
        source = """ FROM shared_entry e JOIN shared_entry_identity k ON k.entry_id=e.entry_id
                     JOIN group_member m ON m.member_id=e.member_id
                     WHERE m.group_id=? AND (instr(lower(e.content),lower(?)) OR instr(lower(m.alias),lower(?)))"""
        args = (group_id, q.strip(), q.strip())
        total = db.execute("SELECT COUNT(*)" + source, args).fetchone()[0]
        rows = db.execute("SELECT e.entry_id,k.entry_key,m.alias,e.content,e.version,e.created_at,e.updated_at,(m.member_id=?) AS mine" + source +
                          " ORDER BY e.entry_id DESC LIMIT ? OFFSET ?", (reader, *args, limit, offset))
        return {"members":members,"total":total,**dict(revision),"items":[dict(r) for r in rows]}


@app.get("/groups/{group_id}/activity")
def activity(group_id: int, authorization: str = Header("")):
    with database() as db:
        member(db, group_id, authorization)
        return dict(db.execute("SELECT revision,revision_key FROM study_group WHERE group_id=?", (group_id,)).fetchone())


@app.get("/groups/{group_id}/entries/{entry_id}")
def entry(group_id: int, entry_id: int, authorization: str = Header(""), entry_key: str | None = Query(None,pattern=r"^[0-9a-f]{32}$")):
    with database() as db:
        reader = member(db, group_id, authorization)
        row = db.execute("""SELECT e.entry_id,k.entry_key,e.version,e.content,m.alias,e.created_at,e.updated_at,m.member_id=? AS mine
                            FROM shared_entry e JOIN shared_entry_identity k USING(entry_id) JOIN group_member m USING(member_id)
                            WHERE m.group_id=? AND e.entry_id=?""", (reader,group_id,entry_id)).fetchone()
        if not row:
            raise HTTPException(404, "分享的条目已撤回或不在这个小组")
        check_entry_key(row,entry_key)
        return dict(row)


def check_entry_key(row,expected):
    if expected and row["entry_key"] != expected:
        raise HTTPException(409,{"code":"ENTRY_REPLACED","message":"分享的条目已更换，请刷新后重新选择"})


@app.post("/groups/{group_id}/entries")
def publish(group_id: int, payload: SharedBatch, authorization: str = Header("")):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        member_id = member(db, group_id, authorization)
        payload_hash=digest(json.dumps(payload.entries,ensure_ascii=False))
        if payload.request_id:
            prior=db.execute("SELECT payload_hash,entry_keys_json FROM shared_publication_request WHERE member_id=? AND request_key=?",
                             (member_id,payload.request_id)).fetchone()
            if prior:
                if prior["payload_hash"]!=payload_hash:
                    raise HTTPException(409,"这次请求已用过，请重新分享")
                keys=json.loads(prior["entry_keys_json"])
                placeholders=",".join("?" for _ in keys)
                active=db.execute(f"""SELECT COUNT(*) FROM shared_entry e JOIN shared_entry_identity k USING(entry_id)
                                     WHERE e.member_id=? AND k.entry_key IN ({placeholders})""",(member_id,*keys)).fetchone()[0]
                return {"added":0,"duplicates":len(payload.entries),"replayed":True,"active":active,"withdrawn":len(keys)-active}
        inserted,keys=0,[]
        for value in payload.entries:
            fingerprint=digest(value)
            existing=db.execute("""SELECT k.entry_key FROM shared_entry e JOIN shared_entry_identity k USING(entry_id)
                                   WHERE e.member_id=? AND e.fingerprint=?""",(member_id,fingerprint)).fetchone()
            if existing:
                keys.append(existing["entry_key"])
                continue
            identity=db.execute("INSERT INTO shared_entry_identity DEFAULT VALUES RETURNING entry_id,entry_key").fetchone()
            db.execute("INSERT INTO shared_entry(entry_id,member_id,content,fingerprint) VALUES(?,?,?,?)",
                       (identity["entry_id"],member_id,value,fingerprint))
            keys.append(identity["entry_key"]);inserted+=1
        if inserted:
            mark_changed(db, group_id)
        if payload.request_id:
            db.execute("INSERT INTO shared_publication_request(member_id,request_key,payload_hash,entry_keys_json) VALUES(?,?,?,?)",
                       (member_id,payload.request_id,payload_hash,json.dumps(sorted(set(keys)))))
        return {"added": inserted, "duplicates": len(payload.entries) - inserted}


@app.post("/groups/{group_id}/leave")
def leave(group_id: int, authorization: str = Header("")):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        member_id = member(db, group_id, authorization, require_active=False)
        if db.execute("UPDATE group_member SET active=0 WHERE member_id=? AND active=1", (member_id,)).rowcount:
            mark_changed(db, group_id)
    return {"left": True}


@app.post("/groups/{group_id}/entries/{entry_id}/withdraw")
def withdraw(group_id: int, entry_id: int, payload: EntryVersion | None = None, authorization: str = Header("")):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        member_id = member(db, group_id, authorization)
        current = db.execute("""SELECT e.version,k.entry_key FROM shared_entry e JOIN shared_entry_identity k USING(entry_id)
                                WHERE e.entry_id=? AND e.member_id=?""", (entry_id,member_id)).fetchone()
        if current and payload:
            check_entry_key(current,payload.entry_key)
        if current and current["version"] != (payload.version if payload else 1):
            raise HTTPException(409, "分享的条目已更新，请查看最新内容后再撤回")
        removed = db.execute("DELETE FROM shared_entry WHERE entry_id=? AND member_id=?", (entry_id, member_id)).rowcount
        if removed:
            mark_changed(db, group_id)
    return {"removed": removed}


@app.post("/groups/{group_id}/entries/{entry_id}/replace")
def replace(group_id: int, entry_id: int, payload: Replacement, authorization: str = Header("")):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        member_id = member(db, group_id, authorization)
        current = db.execute("""SELECT e.version,e.fingerprint,k.entry_key FROM shared_entry e JOIN shared_entry_identity k USING(entry_id)
                                WHERE e.entry_id=? AND e.member_id=?""",
                             (entry_id,member_id)).fetchone()
        if not current:
            raise HTTPException(404, "分享的条目已撤回或不能替换")
        check_entry_key(current,payload.entry_key)
        fingerprint = digest(payload.content)
        if current["fingerprint"] == fingerprint:
            return {"version":current["version"],"changed":False}
        if current["version"] != payload.version:
            raise HTTPException(409, "条目已在其他窗口更新，请查看最新版本")
        try:
            db.execute("""UPDATE shared_entry SET content=?,fingerprint=?,version=version+1,updated_at=CURRENT_TIMESTAMP
                          WHERE entry_id=? AND member_id=?""", (payload.content,fingerprint,entry_id,member_id))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "你已在组内分享过相同内容") from exc
        mark_changed(db, group_id)
        return {"version":current["version"]+1,"changed":True}


@app.post("/groups/{group_id}/issues/sync")
def sync_issues(group_id: int, payload: IssueSync, authorization: str = Header("")):
    """Mirror one member's error book: add new items, update changed ones, drop the ones they removed."""
    keys = [item.issue_key for item in payload.items]
    if len(set(keys)) != len(keys):
        raise HTTPException(400, "同步内容里有重复编号")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        member_id = member(db, group_id, authorization)
        current = {r["issue_key"]: dict(r) for r in db.execute(
            "SELECT issue_key,kind,course,point,content,resolved FROM shared_issue WHERE member_id=?", (member_id,))}
        added = updated = 0
        for item in payload.items:
            row = (item.kind, item.course, item.point or None, item.content, int(item.resolved))
            old = current.pop(item.issue_key, None)
            if old is None:
                db.execute("""INSERT INTO shared_issue(member_id,issue_key,kind,course,point,topic_key,content,resolved)
                              VALUES(?,?,?,?,?,?,?,?)""",
                           (member_id, item.issue_key, *row[:3], group_insights.topic_key(item.course, item.point), *row[3:]))
                added += 1
            elif (old["kind"], old["course"], old["point"], old["content"], old["resolved"]) != row:
                db.execute("""UPDATE shared_issue SET kind=?,course=?,point=?,topic_key=?,content=?,resolved=?,synced_at=CURRENT_TIMESTAMP
                              WHERE member_id=? AND issue_key=?""",
                           (*row[:3], group_insights.topic_key(item.course, item.point), *row[3:], member_id, item.issue_key))
                updated += 1
        for stale in current:
            db.execute("DELETE FROM shared_issue WHERE member_id=? AND issue_key=?", (member_id, stale))
        db.execute("""INSERT INTO member_issue_sync(member_id,synced_at,item_count) VALUES(?,CURRENT_TIMESTAMP,?)
                      ON CONFLICT(member_id) DO UPDATE SET synced_at=excluded.synced_at,item_count=excluded.item_count""",
                   (member_id, len(payload.items)))
        if added or updated or current:
            mark_changed(db, group_id)
        return {"added": added, "updated": updated, "removed": len(current),
                "unchanged": len(payload.items) - added - updated}


@app.get("/groups/{group_id}/issues/summary")
def issue_summary(group_id: int, authorization: str = Header(""), course: str = Query("", max_length=60)):
    with database() as db:
        db.execute("BEGIN")
        reader = member(db, group_id, authorization)
        return group_insights.summary(db, group_id, reader, course.strip() or None)


@app.get("/groups/{group_id}/issues/report")
def issue_report(group_id: int, authorization: str = Header(""), course: str = Query("", max_length=60)):
    with database() as db:
        db.execute("BEGIN")
        reader = member(db, group_id, authorization)
        data = group_insights.summary(db, group_id, reader, course.strip() or None)
        name = db.execute("SELECT name FROM study_group WHERE group_id=?", (group_id,)).fetchone()[0]
    return {"filename": f"group-{group_id}-common-issues.md", "markdown": group_insights.markdown(name, data)}
