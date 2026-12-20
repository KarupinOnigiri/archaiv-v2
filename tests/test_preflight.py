from types import SimpleNamespace
from tools import pi_preflight


def test_file_checks_do_not_print_secrets_or_change_config(tmp_path, monkeypatch):
    controller = tmp_path / "controller"
    controller.mkdir()
    (tmp_path / "static").mkdir()
    (tmp_path / "instance").mkdir()
    (tmp_path / "instance/toolroom.db").write_bytes(b"placeholder")
    monkeypatch.setattr(pi_preflight.shutil, "disk_usage", lambda p: SimpleNamespace(free=2**34))
    web, reader = tmp_path / ".env", controller / ".env"
    web.write_text("SECRET_KEY=private-example\nRFID_LISTENER_KEY=test-only\n")
    reader.write_text("RFID_LISTENER_KEY=test-only\nHID_DEVICE_NAME=example\n")
    for path in (web, reader):
        path.chmod(0o600)
    assert not pi_preflight.check(tmp_path, controller)
    reader.write_text("RFID_LISTENER_KEY=other-example\nDRY_RUN=1\nALARM_RELAY_GPIO_PIN=18\nAPP_BASE_URL=invalid")
    before = reader.read_bytes()
    issues = " ".join(pi_preflight.check(tmp_path, controller))
    for label in ("BCM 17", "RFID_LISTENER_KEY", "DRY_RUN", "APP_BASE_URL", "USB"):
        assert label in issues
    assert "other-example" not in issues and "private-example" not in issues
    assert reader.read_bytes() == before
