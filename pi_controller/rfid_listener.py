"""Entry point for the tool-room headless controller.

Runs three background loops for the lifetime of the process:
  1. dual_reader.read_tags() - the fixed UHF RFID Reader Antenna at the
      monitored exit, over whichever of USB or network it's actually wired to
      (auto-detected; see dual_reader.py). The first read is POSTed immediately
      to /api/v1/rfid-events; later reads during the cooldown only update the
      local peak RSSI and trigger a best-effort follow-up after the window.
      If the app classifies the first read as unauthorized, the alarm relay is
      energized immediately without waiting for that RSSI follow-up.
  2. master_key_reader.watch_for_taps() - the HF/NFC Reader/Writer. Each
     card tap is POSTed to /api/v1/rfid-events/deactivate; only if the app
     confirms the card belongs to an active Admin or In Charge and an alarm was actually active
     does the relay get de-energized.
  3. _sync_alarm_relay() - polls the app's public /api/v1/monitoring/
     alarm-status endpoint every config.ALARM_SYNC_POLL_SECONDS and keeps
     the relay matching whatever the app currently thinks the alarm state
     is. Needed because the admin/in_charge "dismiss via password" fallback
     in the app (routes/monitoring.py's override_dismiss_alarm(), for when
     this reader itself is broken) only clears the app-side record on its
     own - without this loop the physical lamp/buzzer would keep sounding
     even after that dismissal. Loop 2 above still reacts to a real card tap
     immediately rather than waiting out the poll interval.

The web app is the single source of truth for classification and alarm
state (services/monitoring_service.py) - this script never decides
authorized/unauthorized on its own, it only reports raw detections and
raw taps, and acts on what the app tells it. That keeps the audit trail,
the confusion-matrix data, and the actual alarm behavior all coming from
one place instead of two systems that could disagree.

Run with:
    python -m pi_controller.rfid_listener
(from the project root, with pi_controller/.env configured - see
pi_controller/.env.example)
"""

import logging
import math
import sys
import threading
from queue import Queue
import time

from . import api_client, config, dual_reader, gpio_relay, master_key_reader

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pi_controller")

# Tracks the active fixed cooldown window per tag. The first read is posted
# immediately; subsequent reads only raise the local peak until the window
# closes and its best-effort update is sent.
_active_detections = {}
_active_detections_lock = threading.Lock()


def _valid_rssi_dbm(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        return None
    return float(value) if -100 <= value <= 0 else None


def _report_peak_if_available(state):
    event_id = state.get("event_id")
    peak = state.get("peak")
    if event_id is not None and peak is not None and peak != state.get("initial"):
        api_client.report_rssi_peak(event_id, peak)


def _finish_rssi_window(tag_id, state):
    with _active_detections_lock:
        if _active_detections.get(tag_id) is not state:
            return
        del _active_detections[tag_id]
    if _telemetry is None:
        _report_peak_if_available(state)
    else:
        _telemetry.put((_report_peak_if_available, (state,)))


def _run_jobs(jobs):
    while True:
        function, args = jobs.get()
        try:
            function(*args)
        except Exception:
            logger.exception("Controller job failed")
        finally:
            jobs.task_done()


def _worker_queue(name, capacity):
    jobs = Queue(maxsize=capacity)
    threading.Thread(target=_run_jobs, args=(jobs,), name=name, daemon=True).start()
    return jobs


_telemetry = None
_deadlines = None


def _expire_tag(tag_id, state):
    # One FIFO worker serves the fixed-duration windows in detection order.
    time.sleep(max(0, state["deadline"] - time.monotonic()))
    _finish_rssi_window(tag_id, state)


def _report_async(function, args):
    if _telemetry is None:
        threading.Thread(target=function, args=args, daemon=True).start()
    else:
        _telemetry.put((function, args))


def _handle_tag_detected(tag_id, rssi_dbm=None, *, jobs=None):
    # Captured before the dedup check/lock below - the "RFID acknowledgment
    # response time" measurement pairs this with the app's own
    # server_processed_at_ms (routes/monitoring.py, captured at that
    # request's entry) to measure the gap, so this needs to be the instant
    # the reader actually reported the tag, not the instant this function
    # happens to get around to calling the API further down.
    client_detected_at_ms = int(time.time() * 1000)

    now = time.monotonic()
    sample = _valid_rssi_dbm(rssi_dbm)
    expired_state = None
    with _active_detections_lock:
        active = _active_detections.get(tag_id)
        if active is not None and (
            now < active["deadline"] or active["event_id"] is None
        ):
            if sample is not None and (
                active["peak"] is None or sample > active["peak"]
            ):
                active["peak"] = sample
            return
        if active is not None:
            _active_detections.pop(tag_id, None)
            if active["timer"] is not None:
                active["timer"].cancel()
            expired_state = active

        state = {
            "event_id": None,
            "peak": sample,
            "initial": sample,
            "deadline": now + config.DEDUP_COOLDOWN_SECONDS,
            "timer": None,
        }
        _active_detections[tag_id] = state

    if expired_state is not None:
        _report_async(_report_peak_if_available, (expired_state,))

    args = (tag_id, client_detected_at_ms, sample, state)
    if jobs is None:
        _deliver(*args)
    else:
        jobs.put((_deliver, args))


def _deliver(tag_id, client_detected_at_ms, sample, state):
    try:
        _send_detection(tag_id, client_detected_at_ms, sample, state)
    except Exception:
        with _active_detections_lock:
            if _active_detections.get(tag_id) is state:
                del _active_detections[tag_id]
        raise


def _send_detection(tag_id, client_detected_at_ms, sample, state):
    logger.info(f"Tag detected: {tag_id}")
    result = api_client.record_detection(
        tag_id, client_detected_at_ms=client_detected_at_ms, rssi_dbm=sample
    )
    if result is None:
        with _active_detections_lock:
            if _active_detections.get(tag_id) is state:
                del _active_detections[tag_id]
        return

    event_id = result.get("id")
    classification = result.get("classification")
    if result.get("alarm_activated"):
        logger.warning(
            f"Tag '{tag_id}' classified {classification} - activating alarm."
        )
        timing_ms = _set_relay(True)
        # Only a successful GPIO command supplies a timestamp. Report it
        # asynchronously so telemetry latency stays off the detection path.
        if event_id is not None and timing_ms is not None:
            _report_async(api_client.report_alarm_relay_timing, (event_id, timing_ms))
    else:
        logger.info(f"Tag '{tag_id}' classified {classification} - no alarm action.")

    if event_id is None:
        with _active_detections_lock:
            if _active_detections.get(tag_id) is state:
                del _active_detections[tag_id]
        return

    with _active_detections_lock:
        if _active_detections.get(tag_id) is state:
            state["event_id"] = event_id
            delay = max(0, state["deadline"] - time.monotonic())
            if _deadlines is None:
                timer = threading.Timer(delay, _finish_rssi_window, args=(tag_id, state))
                timer.daemon = True
                state["timer"] = timer
            else:
                timer = None
        else:
            timer = None
    if _deadlines is not None:
        _deadlines.put((_expire_tag, (tag_id, state)))
    elif timer is not None:
        timer.start()


_relay_lock = threading.RLock()
_relay_revision = 0
_relay_state = None


def _set_relay(active):
    """Serialize commands. A successful on command is not a sensor measurement."""
    global _relay_revision, _relay_state
    with _relay_lock:
        _relay_revision += 1
        result = gpio_relay.activate() if active else gpio_relay.deactivate()
        _relay_state = active if result is not None else None
        return result


def _sync_once():
    with _relay_lock:
        revision = _relay_revision
    active = api_client.get_alarm_status()
    with _relay_lock:
        if (isinstance(active, bool) and revision == _relay_revision
                and active != _relay_state):
            _set_relay(active)


def _sync_alarm_relay():
    while True:
        time.sleep(config.ALARM_SYNC_POLL_SECONDS)
        _sync_once()


def _handle_master_key_tap(uid):
    logger.info(f"Master Key Card tapped: {uid}")
    result = api_client.deactivate_alarm(uid)
    if result is None:
        return

    count = result.get("deactivated_count", 0)
    if count > 0:
        logger.info(f"Cleared {count} active alarm event(s) - de-energizing relay.")
        _set_relay(False)
    else:
        logger.info("Card accepted, but no alarm was active - nothing to clear.")


def main():
    if not config.RFID_LISTENER_KEY and not config.DRY_RUN:
        logger.error(
            "RFID_LISTENER_KEY is not set. Configure pi_controller/.env before running for real."
        )
        sys.exit(1)

    logger.info(
        f"Starting tool-room controller (app: {config.APP_BASE_URL}, dry_run={config.DRY_RUN})"
    )

    global _telemetry
    global _deadlines
    _deadlines = _worker_queue("rfid-windows", 64)
    _telemetry = _worker_queue("rfid-telemetry", 64)
    detections = _worker_queue("rfid-detections", 64)

    def enqueue(tag_id, rssi_dbm=None):
        _handle_tag_detected(tag_id, rssi_dbm, jobs=detections)

    tag_thread = threading.Thread(
        target=dual_reader.read_tags,
        args=(enqueue,),
        name="uhf-reader",
        daemon=True,
    )
    key_thread = threading.Thread(
        target=master_key_reader.watch_for_taps,
        args=(_handle_master_key_tap,),
        name="master-key-reader",
        daemon=True,
    )
    sync_thread = threading.Thread(
        target=_sync_alarm_relay, name="alarm-relay-sync", daemon=True
    )

    tag_thread.start()
    key_thread.start()
    sync_thread.start()

    try:
        while True:
            time.sleep(1)
            if (
                not tag_thread.is_alive()
                or not key_thread.is_alive()
                or not sync_thread.is_alive()
            ):
                logger.error(
                    "A background thread has died unexpectedly - exiting so a service manager can restart us."
                )
                sys.exit(1)
    except KeyboardInterrupt:
        logger.info("Shutting down.")
    finally:
        gpio_relay.cleanup()


if __name__ == "__main__":
    main()
