"""Read-only checks for a configured server. No imports of app or controller."""
import argparse
from importlib.util import find_spec
import math
import os
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def check(root, controller):
    issues = []

    def settings(path):
        if not path.is_file():
            issues.append(f"Missing {path.name} under {path.parent.name}")
            return {}
        if os.name == "posix" and path.stat().st_mode & 0o077:
            issues.append(f"Restrict {path.parent.name}/{path.name} to its owner")
        try:
            return {k: v or "" for k, v in dotenv_values(path).items()}
        except (OSError, UnicodeError):
            issues.append(f"Cannot read configuration under {path.parent.name}")
            return {}

    web = settings(root / ".env")
    reader = settings(controller / ".env")
    if not web.get("SECRET_KEY", "").strip():
        issues.append("Set SECRET_KEY")
    if web.get("FLASK_DEBUG", "0").lower() not in ("0", "no", "false", "off"):
        issues.append("Turn off FLASK_DEBUG")
    if web.get("TOOLROOM_TESTING") == "1":
        issues.append("Disable TOOLROOM_TESTING for deployment")
    if web.get("DB_ENCRYPTION_KEY") and not find_spec("sqlcipher3"):
        issues.append("Missing SQLCipher driver in the web environment")
    if not web.get("RFID_LISTENER_KEY", "").strip() or web.get("RFID_LISTENER_KEY") != reader.get("RFID_LISTENER_KEY"):
        issues.append("Set matching RFID_LISTENER_KEY values")
    if reader.get("DRY_RUN", "0").lower() not in ("0", "no", "false", "off"):
        issues.append("Disable DRY_RUN for physical validation")
    if reader.get("ALARM_RELAY_GPIO_PIN", "17").strip() != "17":
        issues.append("Check relay wiring against confirmed BCM 17 before starting")
    if not (reader.get("HID_DEVICE_NAME", "").strip() or reader.get("NET_DEVICE_IP", "").strip()):
        issues.append("Configure a USB HID reader or network reader")
    for name, default in (("ALARM_SYNC_POLL_SECONDS", "3"), ("NET_PROBE_TIMEOUT_SECONDS", "2"),
                          ("DEDUP_COOLDOWN_SECONDS", "1")):
        try:
            value = float(reader.get(name, default))
            if not math.isfinite(value) or value <= 0:
                raise ValueError()
        except ValueError:
            issues.append(f"Review {name}")
    try:
        web_port = int(web.get("FLASK_PORT", "5000"))
        if not 0 < web_port <= 65535 or not 0 < int(reader.get("NET_DEVICE_PORT", "49152")) <= 65535:
            raise ValueError()
        url = urlsplit(reader.get("APP_BASE_URL", "http://127.0.0.1:5000"))
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
            raise ValueError()
        if url.hostname in ("localhost", "127.0.0.1", "::1") and url.scheme == "http" and (url.port or 80) != web_port:
            issues.append("Local listener URL and web port differ. Verify any proxy.")
    except ValueError:
        issues.append("Check APP_BASE_URL and configured ports")
    directory = Path(web.get("TOOLROOM_INSTANCE_DIR") or "instance")
    if not directory.is_absolute():
        directory = root / directory
    db = directory / "toolroom.db"
    if not db.is_file() or not db.stat().st_size:
        issues.append("Expected an initialized database")
    elif shutil.disk_usage(directory).free < max(1024**3, 2 * db.stat().st_size):
        issues.append("Low database volume space. Check capacity before migration.")
    for folder in [directory, root / "static/uploads", root / "backups"]:
        if not os.access(folder if folder.exists() else folder.parent, os.W_OK):
            issues.append(f"Check service write permission for {folder.name}")
    return issues


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller", type=Path, default=ROOT / "pi_controller")
    arguments = parser.parse_args()
    problems = check(ROOT, arguments.controller)
    for problem in problems:
        print("CHECK", problem)
    if problems:
        raise SystemExit(1)
    print("File configuration passed. Verify service overrides and physical connections separately.")
