"""Optional pooled Flask workload. Run python -m pytest -q -s tests/soak_workflows.py.

Timings include Python allocation tracing and local test-client overhead.
Use the samples for diagnostics, never as hardware response measurements.
"""
from concurrent.futures import ThreadPoolExecutor
import gc
from statistics import median
from threading import Barrier
from time import perf_counter
import tracemalloc

import database
from tests.conftest import login_as


def test_repeated_table_reads(client, conn, admin_id, in_charge_id, tool_keeper_id,
                              member_id, monkeypatch):
    conn.executemany("INSERT INTO assets(asset_id,name,barcode_id) VALUES (?,?,?)",
                     ((f"T{i}", f"Tool {i}", f"B{i}") for i in range(10000)))
    conn.execute("""INSERT INTO transactions(asset_id,member_id,status,time_in)
                    SELECT id, ?, 'returned', datetime('now','localtime') FROM assets""", (member_id,))
    conn.commit()
    browsers = []
    for index, staff in enumerate((admin_id, in_charge_id, tool_keeper_id), start=1):
        browser = client.application.test_client()
        # Distinct staff devices on a LAN, each with its own client address.
        browser.environ_base["REMOTE_ADDR"] = f"192.0.2.{index}"
        login_as(browser, conn, staff)
        browsers.append(browser)

    # Use the same thread-local connection lifetime as a Waitress worker.
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    paths = ("/api/v1/transactions/table", "/api/v1/transactions/table?offset=20&status=returned",
             "/api/v1/assets")
    samples = []

    def snapshot():
        gc.collect()
        samples.append(tracemalloc.get_traced_memory())

    sync = Barrier(len(browsers), action=snapshot, timeout=60)

    def read(browser):
        times = {path: [] for path in paths}
        try:
            for i in range(120):
                path = paths[i % len(paths)]
                start = perf_counter()
                with browser.get(path) as reply:
                    assert reply.status_code == 200, (path, reply.status_code)
                    assert b"Tool " in reply.data
                if i >= 12:
                    times[path].append(1000 * (perf_counter() - start))
                if i in (11, 59, 119):
                    sync.wait()
            return times
        except Exception:
            sync.abort()
            raise
        finally:
            if getattr(database._pool, "conn", None) is not None:
                database._pool.conn.close()
                database._pool.conn = None

    tracemalloc.start()
    try:
        with ThreadPoolExecutor(max_workers=len(browsers)) as workers:
            results = list(workers.map(read, browsers))
    finally:
        tracemalloc.stop()
    for path in paths:
        print(path, "median ms", round(median(t for result in results for t in result[path]), 2))
    print("Python current/peak bytes at 36, 180, 360 requests", samples)
    assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] == 10000
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()
