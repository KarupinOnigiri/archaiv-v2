"""Real online backups, always confined to a disposable database and directory."""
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
