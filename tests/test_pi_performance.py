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
