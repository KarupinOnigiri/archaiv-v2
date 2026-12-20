"""Offline release snapshot and restore rehearsal. Never overwrite a live tree."""
import argparse
from contextlib import closing
import filecmp
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
UPLOADS = Path("static/uploads")


def copy_uploads(source, dest):
    if source.is_symlink():
        raise ValueError("Expected an uploads directory, found a link")
    dest.mkdir(parents=True)
    if not source.exists():
        return
    for item in source.rglob("*"):
        if item.is_symlink():
            raise ValueError("Upload links must be backed up separately")
        target = dest / item.relative_to(source)
        if item.is_dir():
            target.mkdir(exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            if not filecmp.cmp(item, target, shallow=False):
                raise ValueError("Upload copy differs from original")
        else:
            raise ValueError("Unexpected upload entry")


def prepare(action, destination, source, backup, revision=None):
    destination = destination.resolve()
    source = source.resolve()
    if destination == source or source in destination.parents or destination.exists():
        raise ValueError("Use a new destination outside the source tree")
    with TemporaryDirectory(dir=destination.parent) as tmp:
        tree = Path(tmp) / "release"
        tree.mkdir(mode=0o700)
        db_dir = tree / "instance"
        db_dir.mkdir()
        db = db_dir / "toolroom.db"
        if action == "snapshot":
            backup.backup_database(db_dir).rename(db)
            (tree / "revision.txt").write_text(revision + "\n", encoding="ascii")
        else:
            original = source / "instance/toolroom.db"
            if original.is_symlink() or not original.is_file() or not (source / UPLOADS).is_dir():
                raise ValueError("Expected a complete snapshot")
            if any(Path(str(original) + suffix).exists() for suffix in ("-wal", "-journal")):
                raise ValueError("Snapshot contains live database sidecars")
            shutil.copy2(original, db)
            shutil.copy2(source / "revision.txt", tree / "revision.txt")
        backup.verify_database(db)
        if action == "stage":
            # A restored snapshot must never reactivate an old login cookie.
            with closing(backup.sqlite3.connect(str(db))) as connection:
                backup._unlock(connection)
                connection.execute("DELETE FROM sessions")
                connection.commit()
            backup.verify_database(db)
        copy_uploads(source / UPLOADS, tree / UPLOADS)
        tree.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["snapshot", "stage"])
    parser.add_argument("destination", type=Path)
    parser.add_argument("--source", type=Path, help="Existing snapshot for stage")
    args = parser.parse_args()
    if (args.action == "stage") != bool(args.source):
        parser.error("Only stage needs --source")
    if ROOT in args.destination.resolve().parents:
        parser.error("Keep snapshots outside the application")
    load_dotenv(ROOT / ".env")
    sys.path.insert(0, str(ROOT))
    import backup_db
    revision = None
    if args.action == "snapshot":
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    prepare(args.action, args.destination, args.source or ROOT, backup_db, revision)
    print("Verified database and copied uploads. Keep both .env files separately.")


if __name__ == "__main__":
    main()
