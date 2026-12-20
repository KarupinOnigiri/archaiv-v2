import time
from services import system_health as health


def test_admin_snapshot_does_not_extend_session(as_admin, conn):
    client, *_ = as_admin
    conn.execute("UPDATE sessions SET last_active_at=datetime('now','localtime','-1 minute')")
    conn.commit()
    before = conn.execute("SELECT last_active_at FROM sessions").fetchone()[0]
    response = client.get("/api/v1/system-health")
    assert response.status_code == 200 and response.cache_control.no_store
    assert b"Database volume" in response.data
    assert conn.execute("SELECT last_active_at FROM sessions").fetchone()[0] == before


def test_non_admin_cannot_view(as_in_charge):
    client, *_ = as_in_charge
    assert client.get("/api/v1/system-health").status_code == 403
    assert b"health-dialog" not in client.get("/system").data


def test_linux_metrics(conn, monkeypatch, tmp_path):
    monkeypatch.setattr(health, "PROC", tmp_path)
    monkeypatch.setattr(health, "SYS", tmp_path)
    (tmp_path / "meminfo").write_text("MemTotal: 8388608 kB\nMemAvailable: 6291456 kB")
    (tmp_path / "uptime").write_text("90061.25 0")
    zone = tmp_path / "class/thermal/thermal_zone0"
    zone.mkdir(parents=True)
    (zone / "type").write_text("cpu-thermal")
    (zone / "temp").write_text("47000")
    net = tmp_path / "class/net/eth0"
    net.mkdir(parents=True)
    (net / "operstate").write_text("up")
    ticks = iter([(200, 120), (300, 195)])
    monkeypatch.setattr(health, "_ticks", lambda: next(ticks))
    rows = health.snapshot(time.monotonic() + 10)
    assert rows["RFID reader"] == "Connected"
    assert rows["CPU usage"] == "25%"
    assert rows["CPU temperature"] == "47.0 °C"
    assert rows["Ethernet link"] == "eth0 · up"
    assert rows["Uptime"] == "1d 1h 1m"
    assert rows["Memory"].startswith("2.00 GiB used")


def test_low_storage_warning_and_wal_size(monkeypatch, tmp_path):
    from types import SimpleNamespace
    usage = SimpleNamespace(total=100 * health.GIB, free=2 * health.GIB, used=98 * health.GIB)
    monkeypatch.setattr(health.shutil, "disk_usage", lambda path: usage)
    monkeypatch.setattr(health.database, "DB_PATH", str(tmp_path / "synthetic.db"))
    assert health.storage().startswith("Low space")
    assert health.wal_size() == "0.00 MiB"
    (tmp_path / "synthetic.db-wal").write_bytes(bytes(1048576))
    assert health.wal_size() == "1.00 MiB"


def test_online_staff_poll_does_not_extend_session(as_admin, conn):
    client, *_ = as_admin
    conn.execute("UPDATE sessions SET last_active_at=datetime('now','localtime','-1 minute')")
    conn.commit()
    before = conn.execute("SELECT last_active_at FROM sessions").fetchone()[0]
    assert client.get("/api/v1/staff/online").status_code == 200
    assert conn.execute("SELECT last_active_at FROM sessions").fetchone()[0] == before
