"""End-to-end test of the sys-usb controller entry point signal handling.

Runs the packaged entry script in a subprocess with a stub ``safecor``
module (PYTHONPATH takes precedence over the installed package), sends
SIGTERM — what the initd graceful stop does — and verifies that the
controller is stopped gracefully and the process exits cleanly.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
ENTRY_SCRIPT = (
    REPO_ROOT
    / "setup"
    / "packages"
    / "safecor"
    / "safecor-sys-usb"
    / "safecor-sys-usb-controller.py"
)

# Stub safecor module: replaces the real library and records the lifecycle
# calls in marker files (the directory is passed via SAFCOR_STUB_MARKER_DIR).
STUB_SAFECOR = """
import os
from pathlib import Path


def _marker(name):
    return Path(os.environ["SAFCOR_STUB_MARKER_DIR"]) / name


class MqttFactory:
    @staticmethod
    def create_mqtt_client_domu(domain):
        return object()


class SysUsbController:
    def __init__(self, mqtt_client):
        self.mqtt_client = mqtt_client

    def start(self):
        _marker("started").write_text("started")

    def stop(self):
        _marker("stop-called").write_text("stop-called")
"""


class TestSysUsbEntrypointSigterm(unittest.TestCase):
    """SIGTERM triggers a graceful stop of the controller."""

    def test_sigterm_stops_controller_and_exits_cleanly(self):
        self.assertTrue(ENTRY_SCRIPT.is_file(), f"missing entry script: {ENTRY_SCRIPT}")
        with tempfile.TemporaryDirectory() as tmp:
            stub_dir = Path(tmp) / "stub"
            stub_dir.mkdir()
            (stub_dir / "safecor.py").write_text(STUB_SAFECOR)

            env = dict(os.environ)
            env["PYTHONPATH"] = str(stub_dir)
            env["SAFCOR_STUB_MARKER_DIR"] = tmp

            proc = subprocess.Popen(
                [sys.executable, str(ENTRY_SCRIPT)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                started = Path(tmp) / "started"
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and not started.exists():
                    time.sleep(0.05)
                self.assertTrue(started.exists(), "entry script did not start")

                # The SIGTERM handler is registered right after start()
                # returns: give the script a moment to reach it.
                time.sleep(0.5)

                proc.send_signal(signal.SIGTERM)
                try:
                    returncode = proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    self.fail("entry script did not exit after SIGTERM")
                self.assertEqual(returncode, 0, "entry script exited with an error")
                self.assertTrue(
                    (Path(tmp) / "stop-called").exists(),
                    "controller stop() was not called on SIGTERM",
                )
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    unittest.main()
