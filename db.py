"""学生端数据库连接、建表和公用的时间函数。"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

BASE_DIR = Path(__file__).resolve().parent
SCHEMA = (BASE_DIR / "schema.sql").read_text(encoding="utf-8")
PLATFORMS = ("ChatGPT", "Codex", "Claude Code", "DeepSeek", "Gemini CLI", "Pi")
# 写操作串行，免得两个请求同时开写事务时有一个拿到 SQLITE_BUSY。
WRITE_LOCK = threading.RLock()


def db_path() -> Path:
    return Path(os.getenv("STUDYVAULT_DB", BASE_DIR / "data" / "studyvault.db"))


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """一个连接一个事务：正常结束提交，出错回滚。"""
    with WRITE_LOCK:
        conn = sqlite3.connect(path or db_path(), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()


def init_db(path: Path | None = None) -> None:
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with connect(target) as conn:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT OR IGNORE INTO source(platform) VALUES (?)", [(p,) for p in PLATFORMS])


def sql_time(moment: datetime | None = None) -> str:
    """和 SQLite datetime('now') 一样的 UTC 文本格式，存进去的时间可以直接按文本比较。"""
    moment = moment or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def rows(cursor: sqlite3.Cursor) -> list[dict]:
    return [dict(r) for r in cursor.fetchall()]
