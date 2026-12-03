"""Archive a local StudyVault checkout and verify its files and SQLite snapshots."""
import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATABASES = {"studyvault.db", "studyvault-group.db"}
TRANSIENT = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}


def files_to_save(root):
    files = {}
    for directory, children, names in os.walk(root):
        children[:] = [name for name in children if name not in TRANSIENT]
        for name in names:
            path = Path(directory)/name
            relative = path.relative_to(root).as_posix()
            if (name.endswith((".pyc",".pyo")) or
                any(relative == db+suffix for db in DATABASES for suffix in ("-wal","-shm","-journal"))):
                continue
            if not path.resolve().is_relative_to(root):
                raise ValueError(f"Project file resolves outside the source directory: {relative}")
            files[relative] = path
    return files


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source,"sha256").hexdigest()


def check_database(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError(f"Integrity check failed for {path.name}")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError(f"Foreign-key check failed for {path.name}")
        counts = {}
        for name in ("conversation","message","annotation","review_card","review_log","exam_plan","study_group","group_member","shared_entry"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone():
                counts[name] = db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        return counts


def make_archive(root, destination):
    root, destination = root.resolve(), destination.resolve()
    if destination.is_relative_to(root):
        raise ValueError("Choose a destination outside the project directory")
    destination.mkdir(parents=True, exist_ok=True)
    started = datetime.now().astimezone()
    target = destination/f"StudyVault-{started:%Y%m%d-%H%M%S}.zip"
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=destination) as scratch:
        work = Path(scratch)
        temporary = work/target.name
        originals = files_to_save(root)
        expected, databases = {}, {}
        with zipfile.ZipFile(temporary,"x",compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
            for relative, original in sorted(originals.items()):
                source = original
                if relative in DATABASES:
                    source = work/relative
                    with closing(sqlite3.connect(original.as_uri()+"?mode=ro",uri=True)) as live, closing(sqlite3.connect(source)) as snapshot:
                        live.backup(snapshot)
                    databases[relative] = check_database(source)
                expected[relative] = sha256(source)
                archive.write(source,relative)
        restored = work/"restored"
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() or set(archive.namelist()) != set(expected):
                raise RuntimeError("ZIP directory or CRC check failed")
            archive.extractall(restored)
        for relative, fingerprint in expected.items():
            if sha256(restored/relative) != fingerprint:
                raise RuntimeError(f"Extracted file does not match its source: {relative}")
        for relative, counts in databases.items():
            if check_database(restored/relative) != counts:
                raise RuntimeError(f"Extracted database does not match its snapshot: {relative}")
        if set(files_to_save(root)) != set(originals) or any(sha256(originals[n])!=v for n,v in expected.items() if n not in databases):
            raise RuntimeError("Project files changed during backup; retry after pending edits finish")
        fingerprint = sha256(temporary)
        temporary.rename(target)
    return {"archive":str(target),"sha256":fingerprint,"bytes":target.stat().st_size,"files":len(expected),
            "started_at":started.isoformat(),"verified_at":datetime.now().astimezone().isoformat(),"databases":databases}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination",type=Path,help="Output directory outside the checkout")
    args=parser.parse_args()
    print(json.dumps(make_archive(ROOT,args.destination),ensure_ascii=False,indent=2))
