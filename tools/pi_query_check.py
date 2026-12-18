"""Synthetic database only. No connection to toolroom.db or physical readers."""
from pathlib import Path
from statistics import median
from time import perf_counter_ns
import sqlite3


def main():
    database = sqlite3.connect(':memory:')
    try:
        database.execute('CREATE TABLE assets(id INTEGER PRIMARY KEY, asset_id TEXT, status TEXT, rfid_id TEXT UNIQUE, deleted_at TEXT)')
        database.execute('CREATE INDEX idx_assets_deleted_at ON assets(deleted_at)')
        database.execute('CREATE TABLE transactions(status TEXT, due_date TEXT)')
        database.executemany("INSERT INTO assets VALUES(?, ?, 'available', ?, NULL)",
                             ((i, str(i), f'TAG{i}') for i in range(10000)))
        query = 'SELECT id, asset_id, status FROM assets WHERE UPPER(rfid_id)=UPPER(?) AND deleted_at IS NULL'
        params = ('tag9999',)
        for label in ('before','after'):
            if label == 'after':
                migration = Path(__file__).resolve().parents[1]/'migrations/0063_pi_lookup_indexes.sql'
                database.executescript(migration.read_text())
            timings = []
            for _ in range(101):
                start = perf_counter_ns()
                row = database.execute(query,params).fetchone()
                timings.append((perf_counter_ns()-start)/1000)
                assert row == (9999,'9999','available')
            print(label, 'median microseconds', median(timings[1:]),
                  database.execute('EXPLAIN QUERY PLAN '+query, params).fetchone()[3])
    finally:
        database.close()


if __name__ == '__main__':
    main()
