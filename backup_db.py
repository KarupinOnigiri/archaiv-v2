"""Backs up toolroom.db via SQLite's online backup API, not a plain file copy (WAL splits state across sidecar files).

Usage:
    python backup_db.py                  # backs up to ./backups
    python backup_db.py /mnt/usb/backups  # backs up to a mounted USB drive

Runs automatically every 30 min via services/backup_service.py; see DEPLOYMENT.md for standalone scheduling.
"""

import os
import sys
import re
import tempfile
from contextlib import closing
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).with_name(".env"))

from datetime import datetime

# Sourced from database.py, not stdlib - a mismatched driver would silently produce an unencrypted backup.
from database import DB_PATH, DB_ENCRYPTION_KEY, sqlite3, harden_backup_file

ROOT_DIR = os.path.abspath(os.path.dirname(__file__))
# Isolate laptop demos and test instances from production retention.
DEFAULT_BACKUP_DIR = os.path.join(
    os.path.dirname(DB_PATH) if os.environ.get("TOOLROOM_TESTING") == "1" else ROOT_DIR,
    "backups",
)

# Backups to keep before pruning oldest; only ever deletes toolroom_*.db files it wrote itself.
KEEP_LAST_N = 5


BACKUP_NAME = re.compile(r"toolroom_\d{8}_\d{6}(?:_\d{6})?\.db")


def _unlock(conn):
    if DB_ENCRYPTION_KEY:
        conn.execute(f"PRAGMA key = '{DB_ENCRYPTION_KEY}'")


def verify_database(path):
    """Open an existing database without creating it or starting the app."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        _unlock(db)
        if db.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok":
            raise ValueError("Database integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Broken database references")
        for table in ("assets", "members", "staff", "transactions", "schema_migrations"):
            db.execute(f"SELECT id FROM {table} LIMIT 0" if table != "schema_migrations"
                       else "SELECT filename FROM schema_migrations LIMIT 0")


def backup_database(backup_dir=DEFAULT_BACKUP_DIR, keep_last_n=KEEP_LAST_N):
    directory = Path(backup_dir)
    try:
        if not Path(DB_PATH).is_file() or keep_last_n < 1:
            raise ValueError("Missing source database or invalid retention count")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = directory / datetime.now().strftime("toolroom_%Y%m%d_%H%M%S_%f.db")
        # Stage on the destination volume. Readers never see an unfinished backup.
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            temp = Path(staging) / "snapshot.db"
            with closing(sqlite3.connect(Path(DB_PATH).resolve().as_uri() + "?mode=ro", uri=True)) as src, \
                    closing(sqlite3.connect(str(temp))) as dst:
                _unlock(src)
                _unlock(dst)
                src.backup(dst, pages=256)
                dst.execute("PRAGMA journal_mode=DELETE")
            verify_database(temp)
            harden_backup_file(str(temp))
            if target.exists():
                raise FileExistsError("Backup name already exists")
            os.replace(temp, target)
        print(f"Backup written to {target}")
        _prune_old_backups(directory, keep_last_n)
        return target
    except Exception as exc:
        print(f"ERROR: backup failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1) from exc


def _prune_old_backups(backup_dir, keep_last_n):
    backups = sorted(path for path in Path(backup_dir).iterdir()
                     if BACKUP_NAME.fullmatch(path.name) and not path.is_symlink() and path.is_file())
    for path in backups[:-keep_last_n]:
        path.unlink()
        print(f"Pruned old backup: {path.name}")


if __name__ == "__main__":
    dest = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BACKUP_DIR
    backup_database(dest)
