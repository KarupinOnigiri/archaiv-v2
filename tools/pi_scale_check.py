"""Run with python -m tools.pi_scale_check. Only a temporary synthetic DB is used."""
from contextlib import closing
from pathlib import Path
import gc
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
import tracemalloc

from services.scan_lookup import scan_query
from utils.validators import decimal_scan_hex_suffix


OLD = """SELECT * FROM assets WHERE
         (upper(barcode_id)=upper(?) OR upper(rfid_id)=upper(?) OR upper(rfid_id) LIKE '%' || ?)
         AND deleted_at IS NULL"""
HISTORY = "SELECT * FROM transactions WHERE member_id=? ORDER BY time_out DESC LIMIT 20"
EVENTS = "SELECT * FROM rfid_events ORDER BY detected_at DESC, id DESC LIMIT 20"


def seed(db, size):
    db.execute("PRAGMA journal_mode=WAL")
    for migration in sorted((Path(__file__).resolve().parents[1] / "migrations").glob("*.sql")):
        if migration.name != "0069_transaction_history.sql":
            db.executescript(migration.read_text(encoding="utf8"))
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("""INSERT INTO members(id, first_name, last_name, department_id, barcode_id, member_type)
                  VALUES (1,'Example','Borrower',1,'M1','trainee')""")
    db.executemany("INSERT INTO assets(asset_id, name, barcode_id, rfid_id) VALUES (?,?,?,?)",
                   ((f"A{i}", f"Tool {i}", f"B{i}", f"E200{i:06X}") for i in range(1, size + 1)))
    db.execute("""INSERT INTO transactions(asset_id, member_id, status, time_out, time_in)
                  SELECT id, 1, 'returned', datetime('2025-01-01', '+' || id || ' minutes'),
                         datetime('2025-01-02', '+' || id || ' minutes') FROM assets""")
    db.execute("""INSERT INTO rfid_events(asset_id, rfid_tag_scanned, classification, detected_at)
                  SELECT id, rfid_id, 'authorized', datetime('2025-01-01', '+' || id || ' minutes') FROM assets""")
    db.commit()
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("PRAGMA foreign_key_check").fetchone() is None


def measure(db, label, query):
    samples = []
    for _ in range(55):
        start = perf_counter_ns()
        rows = db.execute(*query).fetchall()
        samples.append((perf_counter_ns() - start) / 1000)
    plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + query[0], query[1])]
    print(label, "median us", round(median(samples[5:]), 2), "plan", plan)
    return rows


def run(db, size):
    seed(db, size)
    print("Rows per table", size)
    for code in (f"B{size}", f"E200{size:06X}", str(size)):
        previous = measure(db, "old " + code, (OLD, (code, code, decimal_scan_hex_suffix(code))))
        current = measure(db, "new " + code, scan_query(code))
        assert previous == current and current[0][0] == size
    joined = """SELECT COUNT(*) FROM transactions
                JOIN assets ON transactions.asset_id = assets.id
                JOIN members ON transactions.member_id = members.id"""
    for clause in ("", " WHERE transactions.status='returned'"):
        old_count = measure(db, "joined count" + clause, (joined + clause, ()))
        direct = measure(db, "direct count" + clause, ("SELECT COUNT(*) FROM transactions" + clause, ()))
        assert old_count == direct == [(size,)]
    queries = [scan_query(str(size)), (HISTORY, (1,)), (EVENTS, ())]
    old_rows = measure(db, "old history", queries[1])
    migration = Path(__file__).resolve().parents[1] / "migrations/0069_transaction_history.sql"
    db.executescript(migration.read_text(encoding="utf8"))
    assert old_rows == measure(db, "new history", queries[1])
    measure(db, "events", queries[2])
    tracemalloc.start()
    for i in range(1, 3001):
        db.execute(*queries[i % 3]).fetchall()
        if i in (300, 1500, 3000):
            gc.collect()
            print("Reads", i, "Python current/peak bytes", tracemalloc.get_traced_memory())
    tracemalloc.stop()


if __name__ == "__main__":
    for size in (1000, 10000):
        with TemporaryDirectory() as folder, closing(sqlite3.connect(Path(folder) / "synthetic.db")) as db:
            run(db, size)
