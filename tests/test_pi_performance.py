"""Run with python -m unittest tests.test_pi_performance without GPIO."""
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from pi_controller import gpio_relay as gpio, rfid_listener as listener


class PiTests(unittest.TestCase):
    def test_schema(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        for sql in sorted((Path(__file__).resolve().parents[1] / 'migrations').glob('*.sql')):
            db.executescript(sql.read_text(encoding='utf8'))
        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_strongest_sample(self):
        with patch.object(listener, '_active_detections', {}), \
             patch.object(listener.api_client, 'record_detection', return_value={'id':1}) as record, \
             patch.object(listener.api_client, 'report_rssi_peak') as report, \
             patch.object(listener.threading, 'Timer'):
            listener._handle_tag_detected('A', -60)
            listener._handle_tag_detected('A', -44)
            listener._handle_tag_detected('A', -51)
            listener._finish_rssi_window('A', listener._active_detections['A'])
            record.assert_called_once()
            report.assert_called_once_with(1, -44)

    def test_no_simulated_activation_time(self):
        for device in ('dry-run', gpio._UNAVAILABLE):
            with patch.object(gpio, '_get_relay', return_value=device), \
                 patch.object(gpio, '_warned_unavailable', False), \
                 patch.object(listener, '_active_detections', {}), \
                 patch.object(listener.api_client, 'record_detection', return_value={'id':2,'alarm_activated':True}), \
                 patch.object(listener.threading, 'Thread') as worker, patch.object(listener.threading, 'Timer'):
                listener._handle_tag_detected('B')
                worker.assert_not_called()

    def test_rapid_dismissal(self):
        device = Mock()
        with patch.object(gpio, '_get_relay', return_value=device), \
             patch.object(listener.api_client, 'get_alarm_status', return_value=False):
            listener._set_relay(True)
            listener._sync_once()
            device.off.assert_called_once()

    def test_old_poll_cannot_silence_new_alarm(self):
        device = Mock()
        def old_poll():
            listener._set_relay(True)
            return False
        with patch.object(gpio, '_get_relay', return_value=device), \
             patch.object(listener.api_client, 'get_alarm_status', side_effect=old_poll):
            listener._sync_once()
            device.off.assert_not_called()

    def test_indexed_lookup_and_dates(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('CREATE TABLE assets(rfid_id TEXT,deleted_at TEXT); CREATE TABLE transactions(status TEXT,due_date TEXT);')
        db.executescript((Path(__file__).resolve().parents[1]/'migrations/0063_pi_lookup_indexes.sql').read_text())
        sql = 'SELECT rfid_id FROM assets WHERE UPPER(rfid_id)=UPPER(?) AND deleted_at IS NULL'
        db.executemany('INSERT INTO assets VALUES (?,?)', [('aB',None),('Ab','2026-01-01')])
        self.assertEqual(db.execute(sql, ('AB',)).fetchall(), [('aB',)])
        self.assertIn('idx_assets_active_rfid_upper',str(db.execute('EXPLAIN QUERY PLAN '+sql,('ab',)).fetchall()))
        for time in ['2024-02-28 23:59:59','2024-02-29 00:00:00','2024-02-29 23:59:59','2024-03-01 00:00:00']:
            self.assertEqual(*db.execute("SELECT date(?)='2024-02-29', ? >= '2024-02-29' AND ? < date('2024-02-29','+1 day')",(time,)*3).fetchone())

    def test_skip_unchanged_rssi(self):
        with patch.object(listener.api_client, 'report_rssi_peak') as report:
            listener._report_peak_if_available(dict(event_id=1, peak=-40, initial=-40))
            report.assert_not_called()

    def test_sessions_are_thread_local(self):
        import threading
        from pi_controller.api_client import _session
        first = _session()
        self.assertIs(first, _session())
        other = []
        t = threading.Thread(target=lambda: other.append(_session()))
        t.start()
        t.join()
        self.assertIsNot(first, other[0])

    def test_dashboard_loan_totals(self):
        import ast
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root/'services/dashboard_service.py').read_text(encoding='utf8'))
        sql = next(n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                   and isinstance(n.value, str) and 'AS overdue' in n.value)
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE transactions(status TEXT,due_date TEXT)')
        db.executemany('INSERT INTO transactions VALUES (?,?)',
                       [('borrowed','2000-01-01'),('borrowed',None),('returned','2000-01-01')])
        self.assertEqual(db.execute(sql).fetchone(), (2,1))

    def test_competing_return(self):
        import ast
        source = Path(__file__).resolve().parents[1]/'services/transaction_service.py'
        tree = ast.parse(source.read_text(encoding='utf8'))
        fn = next(n for n in tree.body if getattr(n,'name','')=='_finalize_return')
        sql = next(n.value for n in ast.walk(fn) if isinstance(n,ast.Constant)
                   and isinstance(n.value,str) and 'UPDATE transactions' in n.value)
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("CREATE TABLE transactions(id,status,time_in,returned_by_staff_id,return_remarks,condition_in); INSERT INTO transactions(id,status) VALUES(1,'borrowed');")
        for staff, expected in [(1,1),(2,0)]:
            self.assertEqual(db.execute(sql,(staff,'','functional',1)).rowcount,expected)
