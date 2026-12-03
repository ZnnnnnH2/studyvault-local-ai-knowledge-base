"""Read a consistent personal database snapshot while other windows can write."""
import sqlite3
from contextlib import closing

from fastapi import HTTPException


def read_current(backend, read, stale_message):
    for _ in range(2):
        with closing(sqlite3.connect(backend.DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            with backend.DATA_LOCK:
                db.execute("BEGIN")
                db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
                version = db.execute("PRAGMA data_version").fetchone()[0]
            result = read(db)
            db.commit()
            with backend.DATA_LOCK:
                if db.execute("PRAGMA data_version").fetchone()[0] == version:
                    return result
    raise HTTPException(409, stale_message)
