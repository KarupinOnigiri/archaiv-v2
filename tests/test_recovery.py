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


def test_stage_snapshot_outside_instance(isolated, tmp_path, conn, asset_id):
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
    finally:
        db.close()
    with pytest.raises(ValueError):
        prepare("stage", restored, snapshot, backup_db)
    (snapshot / "instance/toolroom.db").write_bytes(b"damaged")
    with pytest.raises(database.sqlite3.Error):
        prepare("stage", tmp_path / "failed", snapshot, backup_db)
    assert not (tmp_path / "failed").exists()
