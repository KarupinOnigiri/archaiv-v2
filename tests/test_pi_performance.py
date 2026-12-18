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
