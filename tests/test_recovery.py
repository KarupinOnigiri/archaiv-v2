"""Real online backups, always confined to a disposable database and directory."""
import subprocess
import sys

import pytest

import backup_db
import database
from services import staff_service


@pytest.fixture
def isolated(conn, monkeypatch, tmp_path):
    monkeypatch.setattr(backup_db, "DB_PATH", database.DB_PATH)
    monkeypatch.setattr(backup_db, "DEFAULT_BACKUP_DIR", str(tmp_path / "copies"))
    return tmp_path / "copies"


def test_wal_snapshot_and_retention(isolated, asset_id, conn):
    marker = isolated / "toolroom_personal.db"
    isolated.mkdir()
    marker.write_bytes(b"unmanaged")
    old = backup_db.backup_database(isolated, 1)
    conn.execute("UPDATE assets SET name='After snapshot' WHERE id=?", (asset_id,))
    conn.commit()
    new = backup_db.backup_database(isolated, 1)
    assert not old.exists() and marker.exists()
    assert staff_service.list_backups()[0]["name"] == new.name
    assert staff_service.resolve_backup_path(new.name)[0] == str(new)
    backup_db.verify_database(new)
    db = database.sqlite3.connect(str(new))
    try:
        assert db.execute("SELECT name FROM assets WHERE id=?", (asset_id,)).fetchone()[0] == "After snapshot"
    finally:
        db.close()


def test_failed_verification_never_prunes(isolated, monkeypatch):
    good = backup_db.backup_database(isolated, 1)

    def fail(path):
        raise ValueError("Invalid copy")

    monkeypatch.setattr(backup_db, "verify_database", fail)
    with pytest.raises(SystemExit):
        backup_db.backup_database(isolated, 1)
    assert list(isolated.iterdir()) == [good]


def test_reject_corrupt_or_empty(tmp_path):
    path = tmp_path / "invalid.db"
    for data in (b"", b"damaged"):
        path.write_bytes(data)
        with pytest.raises((ValueError, database.sqlite3.Error)):
            backup_db.verify_database(path)


def test_stage_snapshot_outside_instance(isolated, tmp_path, conn, asset_id, as_admin):
    from tools.recovery import prepare
    root = tmp_path / "release"
    photo = root / "static/uploads/assets/photo.png"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"example")
    (root / ".env").write_text("PRIVATE=example")
    snapshot, restored = tmp_path / "snapshot", tmp_path / "restored"
    prepare("snapshot", snapshot, root, backup_db, "123abc")
    photo.write_bytes(b"edited")
    conn.execute("UPDATE assets SET name='Later' WHERE id=?", (asset_id,))
    conn.commit()
    prepare("stage", restored, snapshot, backup_db)
    assert (restored / "static/uploads/assets/photo.png").read_bytes() == b"example"
    assert not (restored / ".env").exists()
    db = database.sqlite3.connect(str(restored / "instance/toolroom.db"))
    try:
        assert db.execute("SELECT name FROM assets WHERE id=?", (asset_id,)).fetchone()[0] != "Later"
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
    finally:
        db.close()
    with pytest.raises(ValueError):
        prepare("stage", restored, snapshot, backup_db)
    (snapshot / "instance/toolroom.db").write_bytes(b"damaged")
    with pytest.raises(database.sqlite3.Error):
        prepare("stage", tmp_path / "failed", snapshot, backup_db)
    assert not (tmp_path / "failed").exists()


def test_upgrade_rehearsal_preserves_pre_phase_data(conn, asset_id, member_id):
    # Simulate the previous schema by undoing only the three additive indexes.
    for name in ("idx_active_tag_suffix", "idx_transactions_member_time", "idx_transactions_asset_time"):
        conn.execute("DROP INDEX " + name)
    conn.execute("DELETE FROM schema_migrations WHERE filename >= '0068'")
    conn.execute("INSERT INTO transactions(asset_id,member_id) VALUES (?,?)", (asset_id, member_id))
    conn.execute("INSERT INTO rfid_events(rfid_tag_scanned,classification) VALUES ('demo','authorized')")
    conn.commit()
    database.init_db()
    database.init_db()
    assert conn.execute("SELECT asset_id,member_id FROM transactions").fetchone()[:] == (asset_id, member_id)
    assert conn.execute("SELECT rfid_tag_scanned FROM rfid_events").fetchone()[0] == "demo"
    assert conn.execute("PRAGMA foreign_key_check").fetchone() is None
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()[0] == 0


def test_crash_during_loan_and_interrupted_restore(isolated, tmp_path, conn, asset_id, member_id,
                                                    monkeypatch):
    from tools import recovery

    # Exit a separate SQLite writer mid-loan without rollback or cleanup.
    writer = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA foreign_keys=ON")
db.execute("UPDATE assets SET status='borrowed' WHERE id=?", (sys.argv[2],))
db.execute("INSERT INTO transactions(asset_id,member_id) VALUES (?,?)", sys.argv[2:])
os._exit(23)
"""
    result = subprocess.run([sys.executable, "-c", writer, str(database.DB_PATH),
                             str(asset_id), str(member_id)], timeout=15)
    assert result.returncode == 23
    assert conn.execute("SELECT status FROM assets WHERE id=?", (asset_id,)).fetchone()[0] == "available"
    assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] == 0
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    source, snapshot, stage = (tmp_path / name for name in ("source", "copy", "stage"))
    source.mkdir()
    recovery.prepare("snapshot", snapshot, source, backup_db, "test")

    def interrupted(*args):
        raise OSError("simulated disk full")

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "copy_uploads", interrupted)
        with pytest.raises(OSError, match="disk full"):
            recovery.prepare("stage", stage, snapshot, backup_db)
    assert not stage.exists()
    recovery.prepare("stage", stage, snapshot, backup_db)
    backup_db.verify_database(stage / "instance/toolroom.db")
