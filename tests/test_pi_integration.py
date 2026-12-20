import io
import zipfile
from unittest.mock import Mock

import pytest
import requests
from openpyxl import load_workbook

import app
import database
from pi_controller import api_client
from services import monitoring_service, stats_service
from tests.test_monitoring_trends import enable_monitoring, insert_event


def test_replay_preserves_first_measurement(conn):
    payload = dict(rfid_tag_scanned="trial", client_detected_at_ms=25, delivery_id="a" * 32)
    first, error = monitoring_service.record_rfid_event(conn, server_processed_at_ms=30, **payload)
    assert not error
    second, error = monitoring_service.record_rfid_event(conn, server_processed_at_ms=90, **payload)
    assert not error and second == first
    assert [row[0] for row in conn.execute("SELECT server_processed_at_ms FROM rfid_events")] == [30]


@pytest.mark.parametrize("failure", [408, 429, requests.Timeout()])
def test_retry_keeps_delivery_id(monkeypatch, failure):
    client = Mock()
    monkeypatch.setattr(api_client, "_session", lambda: client)
    monkeypatch.setattr(api_client.config, "RFID_LISTENER_KEY", "test")
    monkeypatch.setattr(api_client.time, "sleep", lambda delay: None)
    success = Mock(status_code=200)
    success.json.return_value = {"id": 1}
    if isinstance(failure, int):
        failure = Mock(status_code=failure, headers={})
    client.post.side_effect = [failure, success]
    assert api_client.record_detection("trial", 42) == {"id": 1}
    first, second = client.post.call_args_list
    assert first.kwargs["headers"]["X-RFID-Delivery-ID"]
    assert first == second


def test_timing_pages_and_full_range_stats(as_admin, conn):
    enable_monitoring(conn)
    for i in range(212):
        insert_event(conn, "authorized", "2026-01-01 08:00:00")
    conn.execute("UPDATE rfid_events SET client_detected_at_ms=100, server_processed_at_ms=id+100")
    conn.commit()
    client, *_ = as_admin
    url = "/api/v1/monitoring/trends"
    full = client.get(url).get_json()["rfid_response_timing"]
    paged = client.get(url + "?timing_page=2&timing_size=25").get_json()["rfid_response_timing"]
    assert paged["events"] == full["events"][:200]
    assert paged["rows"] == full["events"][25:50]
    assert paged["total"] == 212
    assert paged["ack_response"] == full["ack_response"]
    last = client.get(url + "?timing_page=9&timing_size=25&page_only=1").get_json()
    assert last["events"] == full["events"][200:]
    assert client.get(url + "?timing_page=-1").status_code == 400


def test_worker_rollback_preserves_nested_writes(fresh_db, monkeypatch):
    # Exercise the production pool against the disposable fixture database.
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    conn = database.get_db_connection()
    def fail():
        conn.execute("INSERT INTO app_settings(key, value) VALUES('trial', 'temporary')")
        nested = database.get_db_connection()
        assert nested.execute("SELECT value FROM app_settings WHERE key='trial'").fetchone()[0] == "temporary"
        raise RuntimeError("simulated failure")

    try:
        with pytest.raises(RuntimeError):
            app.run_scheduled_job(fail)
        assert not conn.in_transaction
        assert conn.execute("SELECT value FROM app_settings WHERE key='trial'").fetchone() is None
    finally:
        database._pool.conn.close()
        database._pool.conn = None


def test_report_exports():
    section = ("test", "Tools", ["Name", "Count"], [["Pi, é", 0], ["Other", None]])
    with zipfile.ZipFile(io.BytesIO(stats_service.export_zip_bytes([section]))) as archive:
        assert archive.read("Tools.csv") == stats_service.export_single_csv_bytes(section)
    book = load_workbook(io.BytesIO(stats_service.export_workbook_bytes([section])))
    assert book.active.freeze_panes == "A2"
    assert book.active["A1"].font.bold
    assert list(book.active.values) == [("Name", "Count"), ("Pi, é", 0), ("Other", None)]
    book.close()


def test_background_poll_does_not_extend_session(as_admin, conn):
    enable_monitoring(conn)
    client, *_ = as_admin
    conn.execute("UPDATE sessions SET last_active_at=datetime('now','localtime','-1 minute')")
    conn.commit()
    previous = conn.execute("SELECT last_active_at FROM sessions").fetchone()[0]
    url = "/api/v1/monitoring/table"
    response = client.get(url, headers={"X-Monitoring-Poll": "1"})
    assert response.status_code == 200
    assert "monitoringCounts" in response.headers["HX-Trigger"]
    assert conn.execute("SELECT last_active_at FROM sessions").fetchone()[0] == previous
    assert client.get(url).status_code == 200
    assert conn.execute("SELECT last_active_at FROM sessions").fetchone()[0] > previous


def test_queued_detection_preserves_first_read_and_peak(monkeypatch):
    from queue import Queue
    from pi_controller import rfid_listener as listener

    jobs = Queue(1)
    deadlines = Queue(1)
    telemetry = Queue(1)
    monkeypatch.setattr(listener, "_active_detections", {})
    monkeypatch.setattr(listener, "_deadlines", deadlines)
    monkeypatch.setattr(listener, "_telemetry", telemetry)
    record = Mock(return_value={"id": 18})
    monkeypatch.setattr(api_client, "record_detection", record)
    listener._handle_tag_detected("A", -61, jobs=jobs)
    listener._handle_tag_detected("A", -41, jobs=jobs)
    function, args = jobs.get_nowait()
    function(*args)
    assert jobs.empty()
    assert record.call_args.kwargs["rssi_dbm"] == -61
    assert record.call_args.kwargs["client_detected_at_ms"] == args[1]
    _, args = deadlines.get_nowait()
    listener._finish_rssi_window(*args)
    function, args = telemetry.get_nowait()
    report = Mock()
    monkeypatch.setattr(api_client, "report_rssi_peak", report)
    function(*args)
    report.assert_called_once_with(18, -41)


def test_monitoring_partial_skips_shell_queries(as_admin, conn, monkeypatch):
    enable_monitoring(conn)
    client, *_ = as_admin

    def unexpected(*args, **kwargs):
        raise AssertionError("Page-only query ran during a log refresh")

    for name in ("get_notification_bell_context", "get_pending_approvals_count",
                 "get_open_feedback_count", "get_alarm_status", "get_maintenance_badge_counts"):
        monkeypatch.setattr("app." + name, unexpected)
    response = client.get("/api/v1/monitoring/table", headers={"X-Monitoring-Poll": "1"})
    assert response.status_code == 200
    assert "monitoringCounts" in response.headers["HX-Trigger"]
