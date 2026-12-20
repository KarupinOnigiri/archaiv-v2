"""Local read-only measurements. No shell, extra daemon or network probes."""
import shutil
import time
from pathlib import Path

import database
from services.backup_service import get_last_backup_at

PROC = Path("/proc")
SYS = Path("/sys")
GIB = 1024 ** 3


def _ticks():
    fields = (PROC / "stat").read_text().splitlines()[0].split()
    ticks = list(map(int, fields[1:9]))  # guest time is included in user/nice
    return sum(ticks), ticks[3] + ticks[4]


def cpu():
    total, idle = _ticks()
    time.sleep(0.1)
    end, idle_end = _ticks()
    if end > total:
        return f"{100 * (1 - (idle_end - idle) / (end - total)):.0f}%"


def memory():
    fields = {line.split(':')[0]: int(line.split()[1])
              for line in (PROC / "meminfo").read_text().splitlines()
              if line.startswith(("MemTotal:", "MemAvailable:"))}
    available = fields["MemAvailable"]
    return f"{(fields['MemTotal'] - available) / 1048576:.2f} GiB used · {available / 1048576:.2f} GiB available"


def ethernet():
    links = []
    for device in sorted((SYS / "class/net").iterdir()):
        if device.name.startswith(("eth", "en")) and not (device / "wireless").exists():
            state = (device / "operstate").read_text().strip()
            links.append(f"{device.name} · {state}")
    return ", ".join(links)


def storage():
    usage = shutil.disk_usage(Path(database.DB_PATH).parent)
    text = f"{usage.used / GIB:.1f} GiB used · {usage.free / GIB:.1f} GiB free"
    if usage.free < max(GIB, usage.total // 20):
        return "Low space · " + text
    return text


def wal_size():
    try:
        size = Path(str(database.DB_PATH) + "-wal").stat().st_size
    except FileNotFoundError:
        size = 0
    return f"{size / 1048576:.2f} MiB"


def temperature():
    for zone in sorted((SYS / "class/thermal").glob("thermal_zone*")):
        if "cpu" in (zone / "type").read_text().lower():
            return f"{int((zone / 'temp').read_text()) / 1000:.1f} °C"


def uptime():
    minutes = int(float((PROC / "uptime").read_text().split()[0])) // 60
    return f"{minutes // 1440}d {minutes // 60 % 24}h {minutes % 60}m"


def snapshot(deadline):
    rows = {}
    for label, measure in (
        ("CPU usage", cpu), ("CPU temperature", temperature), ("Memory", memory),
        ("Database volume", storage), ("Uptime", uptime), ("Ethernet link", ethernet),
        ("Write-ahead log", wal_size),
        ("Database file", lambda: f"{Path(database.DB_PATH).stat().st_size / 1048576:.2f} MiB"),
    ):
        try:
            value = measure()
        except (OSError, ValueError, KeyError, IndexError):
            value = None
        rows[label] = value or "Unavailable"
    now = time.monotonic()
    rows["RFID reader"] = ("Connected" if deadline > now else
                           "Disconnected" if -deadline > now else "Unavailable")
    last = get_last_backup_at()
    rows["Last successful backup"] = last.strftime("%b %d, %Y %I:%M %p") if last else "None recorded"
    return rows
