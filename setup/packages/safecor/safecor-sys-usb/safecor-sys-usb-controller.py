"""Entry point for the sys-usb Domain controller: manages USB storage passthrough and MQTT notifications.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import contextlib
import os
import signal
import sys
import threading
import traceback
from datetime import datetime

from safecor import MqttFactory, SysUsbController

# Local persistent log of the controller process itself (created and owned by
# the controller initd). stdout/stderr and any uncaught exception traceback
# are redirected here so a silent death can be diagnosed on the appliance
# (observation only, issue #290; every step below is best effort and never
# fatal for the controller).
CONTROLLER_LOG = "/var/log/safecor/sys-usb-controller.log"

# Append-mode handle of the controller log (None if unavailable; output then
# falls back to the inherited stdout/stderr).
_log_file = None


def _timestamp():
    """Return the current local time as an ISO-8601 string."""
    return datetime.now().isoformat(timespec="seconds")


def _write_log(message):
    """Write a message to the controller log (best effort, never raises).

    Suppressing every exception is intentional: logging instrumentation
    must never break the controller, and the fallback path (the inherited
    stderr) must not raise either.
    """
    with contextlib.suppress(Exception):
        if _log_file is not None:
            _log_file.write(message)
        else:
            sys.stderr.write(message)


def _make_excepthook(previous_hook):
    """Wrap an excepthook so the traceback is logged before the default handling.

    The previous (default) hook still runs afterwards so nothing is
    suppressed.
    """

    def hook(exc_type, exc_value, exc_tb):
        _write_log(
            f"{_timestamp()} uncaught exception in main thread:\n"
            + "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        )
        previous_hook(exc_type, exc_value, exc_tb)

    return hook


def _make_thread_excepthook(previous_hook):
    """Wrap threading.excepthook so thread tracebacks include the thread name."""

    def hook(args):
        thread_name = args.thread.name if args.thread is not None else "?"
        _write_log(
            f"{_timestamp()} uncaught exception in thread {thread_name!r}:\n"
            + "".join(
                traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback
                )
            )
        )
        previous_hook(args)

    return hook


def _setup_logging():
    """Redirect stdout/stderr to the controller log and install the exception hooks.

    Observation-only instrumentation: any failure (missing file, permission)
    silently falls back to the inherited stdout/stderr so the controller
    always starts. The log file is pre-created by the controller initd.
    """
    global _log_file
    try:
        _log_file = open(CONTROLLER_LOG, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - kept open for the process lifetime
    except OSError:
        return
    with contextlib.suppress(OSError):
        os.dup2(_log_file.fileno(), 1)
        os.dup2(_log_file.fileno(), 2)
    sys.excepthook = _make_excepthook(sys.excepthook)
    threading.excepthook = _make_thread_excepthook(threading.excepthook)


if __name__ == "__main__":
    _setup_logging()
    _write_log(f"{_timestamp()} sys-usb controller started (pid {os.getpid()})\n")

    mqtt_client = MqttFactory.create_mqtt_client_domu("sys-usb")

    lock = threading.Event()

    c = SysUsbController(mqtt_client)
    c.start()

    def _on_sigterm(signum, frame):
        """SIGTERM handler (initd graceful stop).

        stop() publishes the components OFF state on their retained topics
        (so consumers never see a stale READY after a restart) and stops the
        direct-mount SFTP channels; releasing the lock lets the main thread
        return so the process exits cleanly (the MQTT network loop thread is
        a daemon thread).
        """
        c.stop()
        lock.set()

    signal.signal(signal.SIGTERM, _on_sigterm)

    lock.wait()

    _write_log(f"{_timestamp()} sys-usb controller stopped (pid {os.getpid()})\n")
