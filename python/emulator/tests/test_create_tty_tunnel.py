"""Unit tests for the sys-usb debug tty tunnel hook.

The hook (``setup/packages/safecor/safecor-sys-usb/create-tty-tunnel.sh``)
bridges a serial port to the vchan tty socket in a supervised loop and
tears the tunnel down on device removal. Like the mdev storage hook it
must match processes with a plain, regex-free /proc scan (no
process-kill applet) — issue #279.

The tests run the real script under ``/bin/sh`` (POSIX) so they pass on
both macOS and Linux. Per test workspace:

- a PATH shim directory with executable stubs for ``xenstore-read``
  (configurable value / return code) and ``setsid`` (records the tunnel
  marker — its last argument — and exits immediately, so no real tunnel
  loop is spawned), plus a ``pkill`` canary that records its invocation
  and exits 99 — asserted never invoked in every case;
- a fake proc tree (``PROC_DIR``) with static NUL-separated command
  lines; the fake pids are not real processes, so the script's kill
  attempts fail ESRCH and are reported on stderr — the assertions parse
  the pid sets from the captured output (both outcomes are logged);
- ``DEVNAME`` is a temporary regular file, so the ``-e`` existence check
  passes without touching /dev.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    REPO_ROOT
    / "setup"
    / "packages"
    / "safecor"
    / "safecor-sys-usb"
    / "create-tty-tunnel.sh"
)

if not SCRIPT.exists():
    pytest.skip(
        f"tty tunnel hook not found at {SCRIPT} (repo layout changed?), skipping",
        allow_module_level=True,
    )

# PATH shim stubs. ``xenstore-read`` and ``setsid`` are recorded; the
# recorded lines are "name arg1 arg2 ... " in $INVOCATIONS (the setsid
# loop text is multi-line, so only its marker argument is recorded).
XENSTORE_READ_STUB = r"""
{
    printf 'xenstore-read %s' "$1"
    printf '\n'
} >> "$INVOCATIONS"
if [ -f "$SHIM_STATE/xenstore.rc" ]; then
    exit "$(cat "$SHIM_STATE/xenstore.rc")"
fi
if [ -f "$SHIM_STATE/xenstore.value" ]; then
    cat "$SHIM_STATE/xenstore.value"
    exit 0
fi
echo 1
exit 0
"""

SETSID_STUB = r"""
for last in "$@"; do :; done
printf '%s' "$last" > "$SHIM_STATE/setsid.marker"
exit 0
"""

# Canary: must never be invoked by the hook.
PKILL_STUB = r"""
{
    printf 'pkill'
    for a in "$@"; do printf ' %s' "$a"; done
    printf '\n'
} >> "$INVOCATIONS"
exit 99
"""


@pytest.fixture
def ws(tmp_path):
    """Per-test workspace: PATH shims, empty proc tree, fake device node."""
    shim = tmp_path / "shim"
    shim.mkdir()
    for name, body in (
        ("xenstore-read", XENSTORE_READ_STUB),
        ("setsid", SETSID_STUB),
        ("pkill", PKILL_STUB),
    ):
        stub = shim / name
        stub.write_text("#!/bin/sh\n" + body)
        stub.chmod(0o755)

    state = tmp_path / "state"
    state.mkdir()
    invocations = state / "invocations"
    invocations.write_bytes(b"")

    proc = tmp_path / "proc"
    proc.mkdir()

    device = tmp_path / "ttyUSB0"
    device.write_text("")
    other_device = tmp_path / "ttyUSB1"
    other_device.write_text("")

    return {
        "shim": shim,
        "state": state,
        "invocations": invocations,
        "proc": proc,
        "device": device,
        "other_device": other_device,
    }


def _marker(dev):
    return f"safecor-tty-tunnel {dev}"


def _loop_argv(dev):
    """argv of the supervised loop: ``sh -c <loop> <marker>`` — the
    marker is the script's TUNNEL_MARKER, carried as the last argument."""
    return [
        b"sh",
        b"-c",
        b"while true; do sleep 2; done",
        _marker(dev).encode(),
    ]


def _socat_argv(dev):
    """argv of the socat bridge for the given device."""
    return [
        b"socat",
        f"{dev},raw,echo=0,b115200".encode(),
        b"UNIX-CONNECT:/var/run/safecor/tty.sock",
    ]


def _write_procs(proc_dir, pids):
    """Write the fake proc tree (NUL-separated cmdlines) for the given
    {pid: argv} map."""
    for pid, argv in pids.items():
        d = proc_dir / pid
        d.mkdir(parents=True)
        (d / "cmdline").write_bytes(b"\x00".join(argv) + b"\x00")


def run_hook(ws, action, dev=None, procs=None):
    """Run the real hook script under /bin/sh; return the result."""
    if procs is not None:
        _write_procs(ws["proc"], procs)
    env = {
        "PATH": f"{ws['shim']}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "ACTION": action,
        "DEVNAME": str(dev if dev is not None else ws["device"]),
        "PROC_DIR": str(ws["proc"]),
        "SHIM_STATE": str(ws["state"]),
        "INVOCATIONS": str(ws["invocations"]),
    }
    return subprocess.run(
        ["/bin/sh", str(SCRIPT)],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def invocations(ws):
    """Return the (name, [args]) list recorded by the PATH shims."""
    calls = []
    for line in ws["invocations"].read_text().splitlines():
        if not line.strip():
            continue
        parts = line.split(" ")
        calls.append((parts[0], parts[1:]))
    return calls


def output_of(result):
    return result.stdout + result.stderr


def marker_file(ws):
    """The setsid stub records the tunnel marker (its last argument) in a
    dedicated state file: the marker contains a space, so it cannot go
    through the space-separated invocations log."""
    return ws["state"] / "setsid.marker"


def wait_for_marker(ws, timeout=2.0):
    """The setsid stub runs in the background of the hook; give it a
    bounded time to record the marker."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if marker_file(ws).exists():
            return
        time.sleep(0.05)


def test_remove_kills_tunnel_and_bridge_only(ws):
    procs = {
        "99101": _loop_argv(str(ws["device"])),
        "99102": _socat_argv(str(ws["device"])),
        # Other device: must never be matched.
        "99103": _loop_argv(str(ws["other_device"])),
        "99104": _socat_argv(str(ws["other_device"])),
        # Unrelated process.
        "99105": [b"python3", b"/usr/lib/safecor/safecor-sys-usb-controller.py"],
    }

    result = run_hook(ws, "remove", procs=procs)
    assert result.returncode == 0
    assert "Destroying existing tunnel" in result.stdout

    out = output_of(result)
    for pid in ("99101", "99102"):
        assert f"SIGTERM {pid}" in out
        assert f"SIGKILL {pid}" in out
    for pid in ("99103", "99104", "99105"):
        assert pid not in out, f"unrelated process {pid} was signalled"

    # No process-kill applet is used anywhere.
    assert "pkill" not in [name for name, _ in invocations(ws)]


def test_add_aborts_when_tunnel_exists(ws):
    procs = {"99101": _loop_argv(str(ws["device"]))}

    result = run_hook(ws, "add", procs=procs)
    assert result.returncode == 0
    assert "A tunnel already exists" in result.stdout

    out = output_of(result)
    assert "SIGTERM" not in out
    assert not marker_file(ws).exists()
    assert "pkill" not in [name for name, _ in invocations(ws)]


def test_add_kills_leftover_bridge_and_starts_loop(ws):
    # A leftover socat bridge from a previous boot, no tunnel loop.
    procs = {"99102": _socat_argv(str(ws["device"]))}

    result = run_hook(ws, "add", procs=procs)
    assert result.returncode == 0
    assert "Creating a tunnel" in result.stdout

    # The leftover bridge was torn down.
    assert "SIGTERM 99102" in output_of(result)

    # Exactly one loop was started, with this device's marker.
    wait_for_marker(ws)
    assert marker_file(ws).read_text() == _marker(str(ws["device"]))
    assert "pkill" not in [name for name, _ in invocations(ws)]


def test_add_without_device_fails_loudly(ws):
    missing = ws["state"] / "missing-device"

    result = run_hook(ws, "add", dev=missing, procs={})
    assert result.returncode == 1
    assert "does not exist" in result.stdout
    assert not marker_file(ws).exists()


def test_debug_off_aborts(ws):
    (ws["state"] / "xenstore.value").write_text("0\n")
    procs = {"99101": _loop_argv(str(ws["device"]))}

    result = run_hook(ws, "add", procs=procs)
    assert result.returncode == 0
    assert "Debug is explicitely disabled. Aborting." in result.stdout
    out = output_of(result)
    assert "SIGTERM" not in out
    assert not marker_file(ws).exists()


def test_missing_debug_key_aborts(ws):
    (ws["state"] / "xenstore.rc").write_text("1\n")
    procs = {"99101": _loop_argv(str(ws["device"]))}

    result = run_hook(ws, "add", procs=procs)
    assert result.returncode == 0
    assert "Missing debug key in the xenstore" in result.stdout
    out = output_of(result)
    assert "SIGTERM" not in out
    assert not marker_file(ws).exists()
