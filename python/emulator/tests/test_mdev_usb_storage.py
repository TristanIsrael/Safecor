"""Unit tests for the sys-usb USB storage mdev hook.

The hook (``setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh``)
must self-heal stale SFTP mounts after a USB replug: it kills the sandboxed
sftp sessions with an exact, regex-free /proc scan (no process-kill
applet), unmounts with kill-first retry, and reports every mount/umount
failure loudly. See ``docs/plans/mdev-replug-selfheal/design-note.md``
(section 5.1) for the full test specification.

The tests run the real script under ``/bin/sh`` (POSIX) so they pass on
both macOS and Linux. Per test workspace:

- a PATH shim directory with executable stubs for ``mount``/``umount``/
  ``rmdir``/``id`` (they append their argv to an invocations file and
  support configurable return codes) and a ``pkill`` canary that records
  its invocation and exits 99 — asserted never invoked in every case;
- a fake proc tree (``PROC_DIR``) with static NUL-separated command lines;
  the fake pids are not real processes, so the script's kill attempts
  fail ESRCH and are logged as ``failed (exited?)`` — the assertions
  therefore parse the pid sets and ordering from the script log;
- a fake mounts file (``MOUNTS_FILE``), a hermetic mount root
  (``MOUNT_ROOT``) and a temporary log file (``LOG_FILENAME``).
"""

import os
import re
import shutil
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
    / "mdev-usb-storage.sh"
)

if not SCRIPT.exists():
    pytest.skip(
        f"mdev hook not found at {SCRIPT} (repo layout changed?), skipping",
        allow_module_level=True,
    )

UID = "12345"
DEVICE = "/dev/sda1"
LABEL = "TESTDISK"

# Pids the kill must target: the sandbox launcher (99001), the sandbox
# monitor (99002), the RO session (99010) and the sftp-server (99003).
KILLED = {"99001", "99002", "99003", "99010"}
# Pids that must never be matched (socat listener, controller, vchan
# proxy, other bind root, wrong binary name, wrong argv prefix).
NEVER = {"99004", "99005", "99006", "99007", "99008", "99009"}

BWRAP_RW = [
    b"/usr/bin/bwrap",
    b"--tmpfs",
    b"/",
    b"--dir",
    b"/media/usb",
    b"--bind",
    b"/media/usb",
    b"/media/usb",
    b"--chdir",
    b"/media/usb",
    b"--",
    b"/bin/setpriv",
    b"--reuid",
    b"12345",
    b"--regid",
    b"2000",
    b"--clear-groups",
    b"--no-new-privs",
    b"/usr/lib/ssh/sftp-server",
    b"-u",
    b"077",
]
BWRAP_RO = BWRAP_RW[:5] + [b"--ro-bind", b"/media/usb", b"/media/usb"] + BWRAP_RW[8:]

FAKE_PROCS = {
    "99001": BWRAP_RW,
    "99002": BWRAP_RW,
    "99010": BWRAP_RO,
    "99003": [b"/usr/lib/ssh/sftp-server", b"-u", b"077"],
    "99004": [
        b"socat",
        b"UNIX-LISTEN:/var/run/safecor/direct-mount/vchan-x.sock,fork",
        b"EXEC:/usr/lib/safecor/tmp/sandbox-x",
    ],
    "99005": [b"python3", b"/usr/lib/safecor/safecor-sys-usb-controller.py"],
    "99006": [
        b"/usr/bin/vchan-socket-proxy",
        b"-m",
        b"server",
        b"5",
        b"/local/domain/system/vchan/x/sftp",
        b"/var/run/safecor/direct-mount/vchan-x.sock",
    ],
    "99007": [
        b"/usr/bin/bwrap",
        b"--tmpfs",
        b"/",
        b"--dir",
        b"/other",
        b"--bind",
        b"/other",
        b"/other",
    ],
    "99008": [b"/usr/bin/fakebwrap", b"--tmpfs", b"/", b"--dir", b"/media/usb"],
    "99009": [b"/usr/bin/bwrap", b"--ro-bind", b"/etc", b"/etc"],
}

# PATH shim stubs. They are written verbatim (raw strings): each stub
# records its full argv on one space-joined line in $INVOCATIONS.
STUB_RECORD = r"""
{
    printf '%s' __NAME__
    for a in "$@"; do printf ' %s' "$a"; done
    printf '\n'
} >> "$INVOCATIONS"
"""

STUBS = {
    "mount": STUB_RECORD.replace("__NAME__", "mount")
    + r"""
if [ -f "$SHIM_STATE/mount.rc" ]; then
    rc=$(cat "$SHIM_STATE/mount.rc")
else
    rc=0
fi
if [ "$rc" -ne 0 ]; then
    echo "mount: mounting $3 on $4 failed: Device busy" >&2
fi
exit "$rc"
""",
    "umount": STUB_RECORD.replace("__NAME__", "umount")
    + r"""
counter="$SHIM_STATE/umount.busy"
if [ -f "$counter" ]; then
    n=$(cat "$counter")
    if [ "$n" -gt 0 ]; then
        echo $((n - 1)) > "$counter"
        echo "umount: $1: device busy" >&2
        exit 32
    fi
fi
exit 0
""",
    "rmdir": STUB_RECORD.replace("__NAME__", "rmdir") + "exit 0\n",
    "id": STUB_RECORD.replace("__NAME__", "id") + 'echo "$MOUNT_UID"\n',
    # Canary: must never be invoked by the hook.
    "pkill": STUB_RECORD.replace("__NAME__", "pkill") + "exit 99\n",
}


@pytest.fixture
def ws(tmp_path):
    """Per-test workspace: PATH shims, fake proc tree, fake mounts state."""
    shim = tmp_path / "shim"
    shim.mkdir()
    for name, body in STUBS.items():
        stub = shim / name
        stub.write_text("#!/bin/sh\n" + body)
        stub.chmod(0o755)

    state = tmp_path / "state"
    state.mkdir()
    invocations = state / "invocations"
    invocations.write_bytes(b"")

    proc = tmp_path / "proc"
    proc.mkdir()
    _write_procs(proc, set(FAKE_PROCS))

    mounts_file = tmp_path / "mounts"
    mounts_file.write_text("")
    mount_root = tmp_path / "media"
    mount_root.mkdir()
    log_file = tmp_path / "udev.log"
    log_file.write_text("")

    return {
        "shim": shim,
        "state": state,
        "invocations": invocations,
        "proc": proc,
        "mounts_file": mounts_file,
        "mount_root": mount_root,
        "log_file": log_file,
        "point": f"{mount_root}/{LABEL}",
    }


def _write_procs(proc_dir, pids):
    """Write the fake proc tree (NUL-separated cmdlines) for the given pids."""
    for pid, argv in FAKE_PROCS.items():
        if pid not in pids:
            continue
        d = proc_dir / pid
        d.mkdir(parents=True)
        (d / "cmdline").write_bytes(b"\x00".join(argv) + b"\x00")


def run_hook(ws, **env_overrides):
    """Run the real hook script under /bin/sh; return (result, elapsed)."""
    env = {
        "PATH": f"{ws['shim']}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "ACTION": "add",
        "DEVNAME": DEVICE,
        "ID_FS_TYPE": "vfat",
        "ID_FS_LABEL_ENC": LABEL,
        "PROC_DIR": str(ws["proc"]),
        "MOUNTS_FILE": str(ws["mounts_file"]),
        "MOUNT_ROOT": str(ws["mount_root"]),
        "LOG_FILENAME": str(ws["log_file"]),
        "SHIM_STATE": str(ws["state"]),
        "INVOCATIONS": str(ws["invocations"]),
        "MOUNT_UID": UID,
    }
    env.update(env_overrides)
    start = time.monotonic()
    result = subprocess.run(
        ["/bin/sh", str(SCRIPT)],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, time.monotonic() - start


def invocations(ws):
    """Return the (name, [args]) list recorded by the PATH shims."""
    calls = []
    for line in ws["invocations"].read_text().splitlines():
        if not line.strip():
            continue
        parts = line.split(" ")
        calls.append((parts[0], parts[1:]))
    return calls


def lines_of(ws):
    return ws["log_file"].read_text().splitlines()


def killed_pids(lines, signal):
    """Pid set the script signalled (both outcomes are logged: a direct
    success or ``failed (exited?)`` — the fake pids are not real)."""
    return set(re.findall(rf"refresh: {signal} (\d+)", "\n".join(lines)))


def term_round_indexes(lines):
    return [i for i, line in enumerate(lines) if line.startswith("refresh: SIGTERM")]


def test_add_fresh_mounts_and_refreshes(ws):
    result, _ = run_hook(ws)
    assert result.returncode == 0

    lines = lines_of(ws)
    assert [["-o", f"uid={UID},gid=2000,umask=007", DEVICE, ws["point"]]] == [
        args for name, args in invocations(ws) if name == "mount"
    ]
    assert f"mount {DEVICE} on {ws['point']}: success" in lines

    # The refresh kill targets exactly the session processes.
    assert killed_pids(lines, "SIGTERM") == KILLED
    assert killed_pids(lines, "SIGKILL") == KILLED
    assert NEVER.isdisjoint(
        killed_pids(lines, "SIGTERM") | killed_pids(lines, "SIGKILL")
    )

    # The final refresh kill runs after the mount.
    mount_idx = lines.index(f"mount {DEVICE} on {ws['point']}: success")
    assert max(term_round_indexes(lines)) > mount_idx

    # No process-kill applet is used anywhere.
    assert "pkill" not in [name for name, _ in invocations(ws)]


def test_add_stale_mount_cleans_up_first(ws):
    ws["mounts_file"].write_text(f"sda1 {ws['point']} vfat rw,relatime 0 0\n")
    (ws["state"] / "umount.busy").write_text("1\n")

    result, _ = run_hook(ws)
    assert result.returncode == 0

    lines = lines_of(ws)
    stale_idx = [i for i, line in enumerate(lines) if "stale mount" in line]
    assert stale_idx, "stale cleanup not logged"

    umount_idx = [
        i
        for i, line in enumerate(lines)
        if re.match(r"umount .*: (attempt \d/3 failed|success \(attempt \d\))", line)
    ]
    assert umount_idx, "no umount attempt logged"

    # Order: stale detection, stale umount, then the fresh mount.
    mount_idx = lines.index(f"mount {DEVICE} on {ws['point']}: success")
    assert stale_idx[0] < umount_idx[0] < mount_idx

    # One EBUSY then success: two umount invocations.
    assert len([args for name, args in invocations(ws) if name == "umount"]) == 2

    # A re-kill before the successful retry.
    fail_idx = next(i for i, line in enumerate(lines) if "attempt 1/3 failed" in line)
    ok_idx = next(i for i, line in enumerate(lines) if "success (attempt 2)" in line)
    assert any(fail_idx < t < ok_idx for t in term_round_indexes(lines))


def test_remove_kill_before_umount_with_retry(ws):
    (ws["state"] / "umount.busy").write_text("2\n")

    result, _ = run_hook(ws, ACTION="remove")
    assert result.returncode == 0

    lines = lines_of(ws)
    assert f"Umounting {ws['point']}" in lines
    assert f"umount {ws['point']}: attempt 1/3 failed (rc=32)" in lines
    assert f"umount {ws['point']}: attempt 2/3 failed (rc=32)" in lines
    assert f"umount {ws['point']}: success (attempt 3)" in lines
    assert f"rmdir {ws['point']}: success" in lines

    calls = invocations(ws)
    assert len([args for name, args in calls if name == "umount"]) == 3
    assert [args for name, args in calls if name == "rmdir"] == [[ws["point"]]]
    assert not [args for name, args in calls if name == "mount"]

    # A kill round before each umount attempt (kill-first ordering).
    attempt_idx = [
        i for i, line in enumerate(lines) if re.search(r"attempt \d/3", line)
    ]
    terms = term_round_indexes(lines)
    for n, idx in enumerate(attempt_idx):
        prev = attempt_idx[n - 1] if n else -1
        assert any(prev < t < idx for t in terms), (
            f"no kill round before attempt {n + 1}"
        )

    # umount before rmdir.
    um_ok_idx = next(i for i, line in enumerate(lines) if "success (attempt 3)" in line)
    rmdir_idx = next(
        i for i, line in enumerate(lines) if line.startswith(f"rmdir {ws['point']}")
    )
    assert um_ok_idx < rmdir_idx


def test_remove_umount_persistent_failure(ws):
    (ws["state"] / "umount.busy").write_text("99\n")

    result, _ = run_hook(ws, ACTION="remove")
    # The event is "handled": rc 0, the retry is the kernel's next uevent.
    assert result.returncode == 0

    lines = lines_of(ws)
    assert lines.count(f"umount {ws['point']}: attempt 1/3 failed (rc=32)") == 1
    assert lines.count(f"umount {ws['point']}: attempt 2/3 failed (rc=32)") == 1
    assert lines.count(f"umount {ws['point']}: attempt 3/3 failed (rc=32)") == 1
    assert any(
        f"ERROR: umount {ws['point']} failed after 3 attempts" in line for line in lines
    ), "the persistent umount failure must be logged loudly"
    assert f"rmdir {ws['point']} skipped (umount failed)" in lines

    calls = invocations(ws)
    assert len([args for name, args in calls if name == "umount"]) == 3
    assert not [args for name, args in calls if name == "rmdir"]
    assert not [args for name, args in calls if name == "mount"]


def test_add_mount_failure_is_loud(ws):
    (ws["state"] / "mount.rc").write_text("32\n")

    result, _ = run_hook(ws)
    assert result.returncode == 0

    lines = lines_of(ws)
    assert any(
        f"ERROR: mount {DEVICE} on {ws['point']} failed (rc=32)" in line
        for line in lines
    ), "the mount failure must be logged loudly"
    assert not any(
        f"mount {DEVICE} on {ws['point']}: success" in line for line in lines
    )

    # The refresh kill still runs after a failed mount.
    assert killed_pids(lines, "SIGTERM") == KILLED


def test_change_mounts_when_fs_present(ws):
    result, _ = run_hook(ws, ACTION="change", ID_FS_TYPE="vfat")
    assert result.returncode == 0

    lines = lines_of(ws)
    assert [["-o", f"uid={UID},gid=2000,umask=007", DEVICE, ws["point"]]] == [
        args for name, args in invocations(ws) if name == "mount"
    ]
    assert f"mount {DEVICE} on {ws['point']}: success" in lines
    assert killed_pids(lines, "SIGTERM") == KILLED


def test_change_noop_when_fs_empty(ws):
    result, _ = run_hook(ws, ACTION="change", ID_FS_TYPE="")
    assert result.returncode == 0

    calls = invocations(ws)
    assert not [name for name, _ in calls if name in ("mount", "umount", "rmdir")]

    # Only the refresh kill runs.
    lines = lines_of(ws)
    assert killed_pids(lines, "SIGTERM") == KILLED


def test_no_session_is_instant(ws):
    # Empty proc tree: no sandboxed session at all.
    for d in ws["proc"].iterdir():
        shutil.rmtree(d)

    result, elapsed = run_hook(ws)
    assert result.returncode == 0
    # The common path has no sleep: it must stay cheap.
    assert elapsed < 2.0

    lines = lines_of(ws)
    assert "refresh: no sftp session to terminate" in lines
    assert killed_pids(lines, "SIGTERM") == set()
    # The add branch itself still worked.
    assert f"mount {DEVICE} on {ws['point']}: success" in lines


@pytest.mark.parametrize(
    "label_enc",
    [
        "../../../../etc",  # path traversal (16 chars fits ext4's label)
        "a/b",  # embedded slash
        "..",  # parent reference
        "a\\nb",  # a newline after the %b decode
    ],
    ids=["traversal", "slash", "parent", "newline"],
)
def test_crafted_label_is_contained_under_mount_root(ws, label_enc):
    """A crafted (attacker-controlled) volume label must never let the
    root mount operations escape MOUNT_ROOT (SEC-001, issue #279)."""
    result, _ = run_hook(ws, ID_FS_LABEL_ENC=label_enc)
    assert result.returncode == 0

    lines = lines_of(ws)
    point = f"{ws['mount_root']}/NONAME"
    assert [["-o", f"uid={UID},gid=2000,umask=007", DEVICE, point]] == [
        args for name, args in invocations(ws) if name == "mount"
    ]
    assert f"mount {DEVICE} on {point}: success" in lines

    # No operation may reference a path outside the hermetic mount root.
    assert not any("/etc" in line for line in lines)
    assert any("unsafe volume label rejected" in line for line in lines)
