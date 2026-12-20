"""Physical transports replaced by fakes. No GPIO, USB or LAN access."""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pi_controller import hid_tag_reader as hid, net_tag_reader as net, reader_state, api_client
from tests.test_pi_controller_rcp_protocol import _spec_tag_response_frame


class StopReading(Exception):
    pass


def test_usb_replug_discards_partial_tag_and_closes_handles(monkeypatch):
    monkeypatch.setattr(hid.config, "DRY_RUN", False)
    monkeypatch.setattr(hid.config, "HID_DEVICE_NAME", "antenna")
    keyboard, probe, first, second = [Mock() for _ in range(4)]
    keyboard.name = "keyboard"
    probe.name = first.name = second.name = "antenna"
    codes = SimpleNamespace(EV_KEY=1, KEY={1: "KEY_A", 2: "KEY_B", 3: "KEY_ENTER"})
    devices = Mock(side_effect=[OSError(), keyboard, probe, first, second])
    fake = SimpleNamespace(ecodes=codes, InputDevice=devices, list_devices=lambda: ["one", "two", "three"])
    monkeypatch.setitem(sys.modules, "evdev", fake)
    assert hid.is_device_present()
    def keys(*values):
        for value in values:
            yield SimpleNamespace(type=1, value=1, code=value)
    first.read_loop.return_value = keys(1)
    second.read_loop.return_value = keys(2, 3)
    received = []
    def finish(tag, signal):
        assert reader_state.connected.is_set()
        received.append((tag, signal))
        raise StopReading
    monkeypatch.setattr(hid.time, "sleep", Mock(side_effect=[None, AssertionError()]))
    with pytest.raises(StopReading):
        hid.read_tags(finish)
    assert received == [("B", None)]
    for device in (keyboard, probe, first, second):
        device.close.assert_called_once()
    assert not reader_state.connected.is_set()


def test_network_reconnect_keeps_frame_and_rssi(monkeypatch):
    monkeypatch.setattr(net.config, "DRY_RUN", False)
    monkeypatch.setattr(net.config, "NET_DEVICE_IP", "unused")
    a, b = Mock(), Mock()
    frame = _spec_tag_response_frame()
    a.recv.side_effect = [frame[:9], b""]
    b.recv.side_effect = [net.socket.timeout(), frame[:8], frame[8:]]
    monkeypatch.setattr(net.socket, "create_connection", Mock(side_effect=[a, b]))
    def disconnected(delay):
        assert not reader_state.connected.is_set()
    monkeypatch.setattr(net.time, "sleep", disconnected)
    callback = Mock(side_effect=StopReading)
    with pytest.raises(StopReading):
        net.read_tags(callback)
    callback.assert_called_once_with("E2003411B802011383258566", -55)
    a.close.assert_called_once()
    b.close.assert_called_once()
    assert not reader_state.connected.is_set()


def test_card_failure_does_not_log_id_or_response(monkeypatch, caplog):
    client = Mock()
    client.post.return_value = Mock(status_code=500, text="private response")
    monkeypatch.setattr(api_client, "_session", lambda: client)
    monkeypatch.setattr(api_client.config, "RFID_LISTENER_KEY", "test")
    api_client.deactivate_alarm("example-card-id")
    assert "500" in caplog.text
    assert "example-card-id" not in caplog.text and "private response" not in caplog.text
