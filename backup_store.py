"""Reconstruct a private StudyVault database from validated user data and current application DDL."""
from contextlib import ExitStack,closing,contextmanager
from datetime import datetime,timezone
from pathlib import Path
import re
import sqlite3
import hashlib


# Shared by pending imports and remote membership requests in the personal service.
_database_generations = {}


def database_key(database):
    path = str(database.resolve())
    return f"{path}::{_database_generations.get(path, 0)}"


def advance_generation(database):
    """Called under the personal service's replacement lock after a successful restore."""
    path = str(database.resolve())
    previous = database_key(database)
    _database_generations[path] = _database_generations.get(path, 0) + 1
    return previous


# These tables identify the original course-project format. Later tables were additive.
REQUIRED = {"app_role","app_user","course","knowledge_point","conversation_source","import_job","conversation",
            "conversation_annotation","message","tag","conversation_tag","conversation_point","annotation","review_card","audit_log"}


SAFETY_NAME = re.compile(r"^(\d{8}T\d{12}Z)-([a-f0-9]{32})\.sqlite3$")


def safety_folder(database):
    database = Path(database).resolve()
    return database.parent/"backups"/(database.name+".snapshots")


def new_safety_path(database,identity):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return safety_folder(database)/f"{stamp}-{identity}.sqlite3"


def safety_files(database,identity=None):
    folder = safety_folder(database)
    if not folder.is_dir():
        return
    pattern = f"*-{identity}.sqlite3" if identity else "*.sqlite3"
    for path in folder.glob(pattern):
        match = SAFETY_NAME.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            try:
                created = datetime.strptime(match[1],"%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            yield path,match[2],created


def latest_safety(database):
    latest = max(safety_files(database),key=lambda entry:entry[0].name,default=None)
    if not latest:
        return None
    path,identity,created = latest
    return {"id":identity,"created_at":created.isoformat(),"bytes":path.stat().st_size,
            "download_url":f"/api/backup/safety/{identity}"}


def find_safety(database,identity,legacy=False):
    if not re.fullmatch(r"[a-f0-9]{32}",identity):
        return None
    match = next(safety_files(database,identity),None)
    if match:
        return match[0]
    # Old UUID-only files have no database identity. Previous direct download
    # links stay valid; those files are never listed as this database's latest.
    prior = Path(database).resolve().parent/"backups"/f"{identity}.sqlite3"
    return prior if legacy and prior.is_file() and not prior.is_symlink() else None


def table_types(db):
    return {row[1]:row[2] for row in db.execute("PRAGMA main.table_list") if not row[1].startswith("sqlite_")}


@contextmanager
def live_snapshot(backend):
    """Pin live WAL contents before another request can replace this personal DB."""
    with ExitStack() as stack:
        with backend.DATA_LOCK:
            db=stack.enter_context(closing(sqlite3.connect(backend.DB_PATH.resolve().as_uri()+"?mode=ro",uri=True)))
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        yield db


def learning_signatures(db):
    """Compare user work during a restore, including edits that preserve row counts."""
    transient={"user_preference","message_embedding","dependency_revision","study_turn_identity","study_source_identity",
               "group_client_identity","study_material_request"}
    result={}
    def quoted(name):
        return '"'+name.replace('"','""')+'"'
    for table,kind in table_types(db).items():
        if kind!="table" or table in transient:
            continue
        name=quoted(table)
        columns=list(db.execute(f"PRAGMA main.table_info({name})"))
        keys=[quoted(col[1]) for col in sorted(columns,key=lambda c:c[5]) if col[5]]
        fields=[quoted(col[1]) for col in columns]
        condition=""
        if table=="conversation_state":
            fields=['"owner_id"','"conversation_id"','"is_favorite"']
            condition=" WHERE is_favorite=1"
        # SQLite prepares JSON in C. A BLOB has its own representation, even
        # in files where an old importer stored bytes in a text column.
        sql_fields=[f"CASE WHEN typeof({f})='blob' THEN json_object('blob',hex({f})) ELSE {f} END" for f in fields]
        query=f"SELECT CAST(json_array({','.join(sql_fields)}) AS BLOB) FROM main.{name}{condition} ORDER BY {','.join(keys) or 'rowid'}"
        digest=hashlib.sha256()
        for (record,) in db.execute(query):
            digest.update(record)
            digest.update(b"\n")
        result[table]=digest.digest()
    return result


def columns(db, table):
    rows = list(db.execute(f'PRAGMA main.table_xinfo("{table}")'))
    if any(r[6] for r in rows):
        raise ValueError(f"备份表包含不兼容的列：{table}")
    return [(r[1],r[2]) for r in rows]


def copy_sequences(source, target):
    if not source.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        return
    incrementing = {r[0] for r in target.execute("SELECT name FROM sqlite_master WHERE type='table' AND instr(upper(sql),'AUTOINCREMENT')")}
    for table, seq in source.execute("SELECT name,seq FROM sqlite_sequence"):
        if table not in incrementing:
            continue
        if not isinstance(seq,int) or seq < 0:
            raise ValueError("备份中的自动编号记录无效")
        updated = target.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name=?", (seq,table))
        if not updated.rowcount:
            target.execute("INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)", (table,seq))


def prepare(backend, uploaded, prepared):
    with uploaded.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\x00":
            raise ValueError("这个文件不是完整的 SQLite 备份")
    with closing(sqlite3.connect(uploaded.as_uri() + "?mode=ro&immutable=1", uri=True)) as src, closing(sqlite3.connect(prepared)) as dst:
        src.execute("PRAGMA trusted_schema=OFF")
        src.execute("PRAGMA query_only=ON")
        dst.executescript(backend.SCHEMA)
        expected, actual = table_types(dst), table_types(src)
        if not REQUIRED.issubset(actual):
            raise ValueError("不是 StudyVault 的备份文件")
        for name, type_ in actual.items():
            # The first release used standalone FTS5, whose content shadow table
            # no longer exists in the external-content index. Neither is copied.
            if name == "message_fts_content" and type_ == "shadow":
                continue
            if name == "review_event" and type_ == "table" and not src.execute("SELECT 1 FROM review_event LIMIT 1").fetchone():
                continue
            if expected.get(name) != type_:
                raise ValueError(f"备份包含不支持的对象：{name}")
        allowed = set(dst.execute("SELECT type,name FROM sqlite_master WHERE type IN ('trigger','view')"))
        if not set(src.execute("SELECT type,name FROM sqlite_master WHERE type IN ('trigger','view')")) <= allowed:
            raise ValueError("备份包含不支持的触发器或视图")
        if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or src.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("备份未通过完整性或外键检查")
        missing = set()
        with dst:
            dst.execute("BEGIN")
            dst.execute("PRAGMA defer_foreign_keys=ON")
            for table, type_ in expected.items():
                if type_ != "table" or table not in actual:
                    continue
                src_cols, wanted = columns(src,table), columns(dst,table)
                later = {name for name,_ in backend.MIGRATION_COLUMNS.get(table, [])}
                absent = {name for name,_ in wanted[len(src_cols):]}
                if src_cols != wanted[:len(src_cols)] or not absent.issubset(later):
                    raise ValueError(f"备份表结构不兼容：{table}")
                missing.update((table,name) for name in absent)
                names = ",".join(f'"{name}"' for name,_ in src_cols)
                placeholders = ",".join("?" for _ in src_cols)
                # Both identifiers and columns now match the local trusted DDL.
                # Only ordinary table rows cross the boundary. Own triggers
                # maintain FTS; source views, triggers and indexes never run on writes.
                records = src.execute(f'SELECT {names} FROM main."{table}" NOT INDEXED')
                dst.executemany(f'INSERT INTO main."{table}"({names}) VALUES({placeholders})',records)
            copy_sequences(src,dst)
            backend.backfill_legacy_values(dst,missing)
            if not dst.execute("SELECT 1 FROM app_user WHERE user_id=?", (backend.DEMO_USER_ID,)).fetchone():
                raise ValueError("备份里没有当前账户")
            if dst.execute("PRAGMA foreign_key_check").fetchone() or dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("重建后的备份未通过完整性检查")
