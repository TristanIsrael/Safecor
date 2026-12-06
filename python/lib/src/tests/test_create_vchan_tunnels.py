"""Tests for the Dom0-side ``create-vchan-tunnels.py`` script.

These exercise the domid cache resolution and self-healing (
``resolve_live_domid``, ``should_write_back``, ``list_domain_names`` and
``get_domid`` — resolved through the ``safecor`` library's ``XenStore``
class, no CLI subprocesses, ADR 0006), the establishment supervision policy
and its ``/proc`` probes (issue #280, round 2), and the
discovery/supervision loop of ``main()`` driven through the script's
module-level seams.

The script is not a package, so we load it dynamically via
``importlib.util.spec_from_file_location``.  On machines without Xen, the
module-level ``conftest.py`` installs a pure-Python stub of the ``xen``
bindings so the script's ``from safecor import XenStore`` import succeeds.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import importlib.util
import io
import os
import socket
import subprocess
import tempfile
import types
import unittest

# Load the script from its file path.
_SCRIPT_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "setup",
    "packages",
    "safecor",
    "safecor-core",
    "python",
    "create-vchan-tunnels.py",
)
_SPEC = importlib.util.spec_from_file_location("create_vchan_tunnels", _SCRIPT_PATH)
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

list_domain_names = _MODULE.list_domain_names
get_domid = _MODULE.get_domid
resolve_live_domid = _MODULE.resolve_live_domid
should_write_back = _MODULE.should_write_back
supervision_decision = _MODULE.supervision_decision
parse_proc_net_unix = _MODULE.parse_proc_net_unix
process_unix_socket_inodes = _MODULE.process_unix_socket_inodes
process_has_unix_client = _MODULE.process_has_unix_client
SUPERVISED_CHANNELS = _MODULE.SUPERVISED_CHANNELS
NEVER_ESTABLISHED_WARN_AFTER = _MODULE.NEVER_ESTABLISHED_WARN_AFTER
LOST_RESTART_AFTER = _MODULE.LOST_RESTART_AFTER
DOMIDS_PATH = _MODULE.XENSTORE_DOMIDS_PATH


class FakeStore:
    """In-memory fake of the ``XenStore`` class used by the script."""

    def __init__(self, tree=None, fail_children=False, fail_write=False):
        self.tree = tree or {}
        self.fail_children = fail_children
        self.fail_write = fail_write
        self.writes = []

    def read_path(self, path):
        return self.tree.get(path)

    def read_children(self, path):
        if self.fail_children:
            raise OSError("fake xenstore connection lost")
        prefix = path.rstrip("/") + "/"
        children = {
            key[len(prefix) :].split("/", 1)[0]
            for key in self.tree
            if key.startswith(prefix)
        }
        return sorted(children)

    def write(self, domain_name, key, value):
        self.writes.append((domain_name, key, value))
        if self.fail_write:
            return False
        self.tree[f"/local/domain/{domain_name}/{key}"] = value
        return True


def _store_with_domains(domids, cache=None):
    """Builds a fake store: ``/local/domain/<N>/name`` + the domid cache."""
    tree = {}
    for domid, name in domids.items():
        tree[f"/local/domain/{domid}/name"] = name
    for name, domid in (cache or {}).items():
        tree[f"{DOMIDS_PATH}/{name}"] = domid
    return FakeStore(tree)


class TestShouldWriteBack(unittest.TestCase):
    """Pure function: should the cache be updated?"""

    def test_different_values(self):
        self.assertTrue(should_write_back("1", "2"))

    def test_same_value(self):
        self.assertFalse(should_write_back("1", "1"))

    def test_old_is_empty(self):
        self.assertFalse(should_write_back("", "1"))

    def test_new_is_empty(self):
        self.assertFalse(should_write_back("1", ""))

    def test_both_empty(self):
        self.assertFalse(should_write_back("", ""))


class TestListDomainNames(unittest.TestCase):
    """List domain names from the domid cache (XenStore read_children)."""

    def test_success(self):
        store = _store_with_domains({}, cache={"sys-usb": "1", "app1": "2"})
        self.assertEqual(list_domain_names(store), ["app1", "sys-usb"])

    def test_empty(self):
        self.assertEqual(list_domain_names(FakeStore({})), [])

    def test_connection_lost_propagates(self):
        # The caller (the discovery loop) catches and retries.
        store = FakeStore(fail_children=True)
        with self.assertRaises(OSError):
            list_domain_names(store)


class TestGetDomid(unittest.TestCase):
    """Read the cached domid (XenStore read_path)."""

    def test_found(self):
        store = _store_with_domains({}, cache={"sys-usb": "3"})
        self.assertEqual(get_domid("sys-usb", store), "3")

    def test_absent(self):
        self.assertEqual(get_domid("nonexistent", FakeStore({})), "")

    def test_whitespace_stripped(self):
        store = _store_with_domains({}, cache={"sys-usb": "3\n"})
        self.assertEqual(get_domid("sys-usb", store), "3")


class TestResolveLiveDomid(unittest.TestCase):
    """Resolve the live domid from /local/domain/<N>/name (ADR 0006)."""

    def test_resolves_live_domid(self):
        """The scan finds the live domid; a correct cache is left alone."""
        store = _store_with_domains(
            {"0": "Dom0", "3": "sys-usb", "4": "sys-gui"},
            cache={"sys-usb": "3"},
        )
        self.assertEqual(resolve_live_domid("sys-usb", store), "3")
        self.assertEqual(store.writes, [])

    def test_no_match(self):
        """Domain not found in the scan → empty string."""
        store = _store_with_domains({"0": "Dom0", "3": "sys-usb"})
        self.assertEqual(resolve_live_domid("nonexistent", store), "")

    def test_write_back_on_difference(self):
        """Cache is written when the resolved domid differs from cached."""
        store = _store_with_domains(
            {"0": "Dom0", "3": "sys-usb"}, cache={"sys-usb": "1"}
        )
        self.assertEqual(resolve_live_domid("sys-usb", store), "3")
        self.assertEqual(store.writes, [("system", "domids/sys-usb", "3")])

    def test_no_write_back_without_cached_value(self):
        """No cached value yet → nothing to diff against, no write."""
        store = _store_with_domains({"0": "Dom0", "3": "sys-usb"}, cache={})
        self.assertEqual(resolve_live_domid("sys-usb", store), "3")
        self.assertEqual(store.writes, [])

    def test_write_failure_does_not_raise(self):
        """A failed write must not break the resolution."""
        store = _store_with_domains(
            {"0": "Dom0", "3": "sys-usb"}, cache={"sys-usb": "1"}
        )
        store.fail_write = True
        self.assertEqual(resolve_live_domid("sys-usb", store), "3")

    def test_connection_lost_returns_empty(self):
        """If the enumeration fails, return empty string."""
        store = FakeStore(fail_children=True)
        self.assertEqual(resolve_live_domid("sys-usb", store), "")


# ---------------------------------------------------------------------------
# Establishment supervision (issue #280, round 2): the msg and input servers
# only — the tty channel is never supervised.
# ---------------------------------------------------------------------------


def _state(started_at=0.0, ever=False, last=None, warned=False):
    """Builds a supervision state dict as tracked by the discovery loop."""
    return {
        "started_at": started_at,
        "ever_established": ever,
        "last_established_at": last,
        "warned": warned,
    }


class TestSupervisionDecision(unittest.TestCase):
    """Pure supervision policy: warn on never-established, restart on lost."""

    def test_only_supervised_channels(self):
        self.assertEqual(SUPERVISED_CHANNELS, ("msg", "input"))
        self.assertNotIn("tty", SUPERVISED_CHANNELS)

    def test_never_established_below_threshold(self):
        # Elapsed time just below the threshold: no decision.
        now = 100.0
        states = {
            ("3", "msg"): _state(started_at=now - (NEVER_ESTABLISHED_WARN_AFTER - 0.5))
        }
        self.assertEqual(supervision_decision(states, now), [])

    def test_never_established_at_threshold_warns(self):
        # Exactly at the threshold: the warning fires (>= comparison).
        now = 1000.0
        states = {("3", "msg"): _state(started_at=now - NEVER_ESTABLISHED_WARN_AFTER)}
        self.assertEqual(supervision_decision(states, now), [("warn", ("3", "msg"))])

    def test_never_established_warns_once(self):
        # The caller sets ``warned`` after logging: no second decision.
        now = 1000.0
        states = {
            ("3", "msg"): _state(started_at=0.0, warned=True),
        }
        self.assertEqual(supervision_decision(states, now), [])

    def test_established_connected_noop(self):
        now = 1000.0
        states = {("3", "msg"): _state(started_at=0.0, ever=True, last=now - 10.0)}
        self.assertEqual(supervision_decision(states, now), [])

    def test_lost_at_threshold_no_restart(self):
        # Exactly at the threshold: no restart (> comparison).
        now = 1000.0
        states = {
            ("3", "msg"): _state(
                started_at=0.0, ever=True, last=now - LOST_RESTART_AFTER
            )
        }
        self.assertEqual(supervision_decision(states, now), [])

    def test_lost_beyond_threshold_restarts(self):
        now = 1000.0
        states = {
            ("3", "msg"): _state(
                started_at=0.0, ever=True, last=now - (LOST_RESTART_AFTER + 0.001)
            )
        }
        self.assertEqual(supervision_decision(states, now), [("restart", ("3", "msg"))])

    def test_input_channel_is_supervised(self):
        now = 1000.0
        states = {
            ("3", "input"): _state(
                started_at=now - (NEVER_ESTABLISHED_WARN_AFTER + 1.0)
            )
        }
        self.assertEqual(supervision_decision(states, now), [("warn", ("3", "input"))])

    def test_tty_never_supervised(self):
        # The tty channel keeps its exact behavior: no decision, ever —
        # whether or not it was ever established.
        now = 100000.0
        states = {("3", "tty"): _state(started_at=0.0, ever=True, last=1.0)}
        self.assertEqual(supervision_decision(states, now), [])

    def test_mixed_states(self):
        now = 1000.0
        states = {
            ("3", "msg"): _state(started_at=now - (NEVER_ESTABLISHED_WARN_AFTER + 5.0)),
            ("3", "input"): _state(started_at=0.0, ever=True, last=now - 100.0),
            ("4", "msg"): _state(started_at=now - 10.0, warned=True),
            ("3", "tty"): _state(started_at=0.0, ever=True, last=1.0),
        }
        self.assertEqual(supervision_decision(states, now), [("warn", ("3", "msg"))])

    def test_ever_established_without_timestamp(self):
        # Defensive: established but no timestamp recorded — no restart.
        now = 1000.0
        states = {("3", "msg"): _state(started_at=0.0, ever=True, last=None)}
        self.assertEqual(supervision_decision(states, now), [])


class TestParseProcNetUnix(unittest.TestCase):
    """Parsing of /proc/net/unix (kernel 6.x layout, right-anchored)."""

    # Realistic sample: Num (kernel pointer, restricted) + RefCount, Protocol,
    # Flags, Type, St, Inode (decimal) + optional Path.
    SAMPLE = (
        "Num       RefCount Protocol Flags    Type St Inode Path\n"
        "00000000: 00000002 00000000 00010000 0001 01  65538 /run/systemd/private\n"
        "00000000: 00000003 00000000 00000000 0001 03   9911 "
        "/var/run/safecor/input.sock\n"
        "00000000: 00000002 00000000 00000000 0001 03   9911\n"
        "00000000: 00000002 00000000 00000000 0002 01   8123\n"
        "00000000: 00000002 00000000 00000000 0001 01      0\n"
        "garbage line without a num column\n"
    )

    def test_parses_realistic_sample(self):
        self.assertEqual(
            parse_proc_net_unix(self.SAMPLE),
            [
                (65538, "0001", "01"),  # listener (bound path)
                (9911, "0001", "03"),  # server side of a connected pair
                (9911, "0001", "03"),  # client side (anonymous, no path)
                (8123, "0002", "01"),  # datagram socket
                (0, "0001", "01"),  # anonymous listener, inode 0
            ],
        )

    def test_skips_header_and_garbage(self):
        entries = parse_proc_net_unix(self.SAMPLE)
        self.assertEqual(len(entries), 5)

    def test_path_with_spaces(self):
        # The path may contain spaces: the value columns stop at the first
        # field starting with "/" (everything after is the path).
        line = (
            "00000000: 00000002 00000000 00000000 0001 03   4321 "
            "/var/run/safecor/my sock\n"
        )
        self.assertEqual(parse_proc_net_unix(line), [(4321, "0001", "03")])

    def test_abstract_socket_path(self):
        # Abstract sockets are printed with an "@" prefix.
        line = "00000000: 00000002 00000000 00000000 0001 03   5555 @safecor\n"
        self.assertEqual(parse_proc_net_unix(line), [(5555, "0001", "03")])

    def test_hex_inode_fallback(self):
        # Older kernels print the inode in hex; the decimal parse fails and
        # the hex parse is used.
        line = "00000000: 00000002 00000000 00000000 0001 01 00000FA0\n"
        self.assertEqual(parse_proc_net_unix(line), [(4000, "0001", "01")])

    def test_too_few_value_columns_skipped(self):
        line = "00000000: 00000002 00000000\n"
        self.assertEqual(parse_proc_net_unix(line), [])

    def test_empty_text(self):
        self.assertEqual(parse_proc_net_unix(""), [])


class TestProcessUnixSocketInodes(unittest.TestCase):
    """Collection of the UNIX socket inodes of a process's fd table."""

    def test_socket_inodes_collected(self):
        with tempfile.TemporaryDirectory() as d:
            os.symlink("socket:[12345]", os.path.join(d, "3"))
            os.symlink("socket:[67890]", os.path.join(d, "4"))
            self.assertEqual(process_unix_socket_inodes(d), {12345, 67890})

    def test_non_socket_fds_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            os.symlink("/dev/xen/gntdev", os.path.join(d, "0"))
            os.symlink("pipe:[42]", os.path.join(d, "1"))
            os.symlink("socket:[111]", os.path.join(d, "2"))
            self.assertEqual(process_unix_socket_inodes(d), {111})

    def test_regular_file_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "9"), "w") as f:
                f.write("x")
            os.symlink("socket:[777]", os.path.join(d, "10"))
            self.assertEqual(process_unix_socket_inodes(d), {777})

    def test_missing_dir(self):
        self.assertEqual(process_unix_socket_inodes("/nonexistent/fd"), set())


class TestProcessHasUnixClient(unittest.TestCase):
    """Establishment check: a connected UNIX stream fd of the server."""

    def _make_proc(self, net_unix: str, fds: dict = None):
        """Builds a fake /proc tree: net/unix + <pid>/fd symlinks.

        *fds* maps ``pid (str) -> {fd name: target}``.
        """
        root = tempfile.TemporaryDirectory()
        proc = root.name
        os.makedirs(os.path.join(proc, "net"))
        with open(os.path.join(proc, "net", "unix"), "w") as f:
            f.write(net_unix)
        for pid, entries in (fds or {}).items():
            fd_dir = os.path.join(proc, str(pid), "fd")
            os.makedirs(fd_dir)
            for name, target in entries.items():
                os.symlink(target, os.path.join(fd_dir, name))
        self.addCleanup(root.cleanup)
        return proc

    NET_UNIX = (
        "Num       RefCount Protocol Flags    Type St Inode Path\n"
        "00000000: 00000002 00000000 00010000 0001 01  12345 "
        "/var/run/safecor/input.sock\n"
        "00000000: 00000002 00000000 00000000 0001 03  12345\n"
    )

    def test_connected_client_detected(self):
        proc = self._make_proc(self.NET_UNIX, {"42": {"5": "socket:[12345]"}})
        self.assertTrue(process_has_unix_client(42, proc))

    def test_listener_only_not_established(self):
        # The listening socket is state 01: not a connected client.
        net_unix = (
            "Num       RefCount Protocol Flags    Type St Inode Path\n"
            "00000000: 00000002 00000000 00010000 0001 01  12345 "
            "/var/run/safecor/input.sock\n"
        )
        proc = self._make_proc(net_unix, {"42": {"5": "socket:[12345]"}})
        self.assertFalse(process_has_unix_client(42, proc))

    def test_connected_fd_of_other_process_not_counted(self):
        proc = self._make_proc(
            self.NET_UNIX,
            {
                "42": {"5": "socket:[999]"},
                "99": {"7": "socket:[12345]"},
            },
        )
        self.assertFalse(process_has_unix_client(42, proc))
        self.assertTrue(process_has_unix_client(99, proc))

    def test_datagram_not_counted(self):
        net_unix = (
            "Num       RefCount Protocol Flags    Type St Inode Path\n"
            "00000000: 00000002 00000000 00000000 0002 03  3333\n"
        )
        proc = self._make_proc(net_unix, {"42": {"5": "socket:[3333]"}})
        self.assertFalse(process_has_unix_client(42, proc))

    def test_missing_net_unix(self):
        with tempfile.TemporaryDirectory() as proc:
            self.assertFalse(process_has_unix_client(42, proc))

    def test_missing_pid_dir(self):
        proc = self._make_proc(self.NET_UNIX, {})
        self.assertFalse(process_has_unix_client(42, proc))

    @unittest.skipUnless(os.path.exists("/proc"), "requires a Linux /proc")
    def test_real_socketpair(self):
        # End-to-end on a real /proc: a socketpair gives this process two
        # connected UNIX stream fds (state 03, same inode in net/unix).
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.assertTrue(process_has_unix_client(os.getpid()))
        finally:
            a.close()
            b.close()

    @unittest.skipUnless(os.path.exists("/proc"), "requires a Linux /proc")
    def test_real_listener_only(self):
        # After the connected fds are closed, a listening socket alone is
        # state 01: not established.
        path = os.path.join(tempfile.gettempdir(), f"safecor-test-{os.getpid()}.sock")
        try:
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(path)
            listener.listen(1)
            self.assertFalse(process_has_unix_client(os.getpid()))
        finally:
            listener.close()
            os.unlink(path)


class _FakeProc:
    """Minimal stand-in for the ``subprocess.Popen`` processes tracked by
    ``main()``."""

    _next_pid = 1000

    def __init__(self, exit_code=None, timeout_on_wait=False, terminate_raises=False):
        self.pid = _FakeProc._next_pid
        _FakeProc._next_pid += 1
        self._exit_code = exit_code
        self.timeout_on_wait = timeout_on_wait
        self.terminate_raises = terminate_raises
        self.terminated = False
        self.killed = False

    def set_exited(self, code=0):
        self._exit_code = code

    def poll(self):
        return self._exit_code

    def wait(self, timeout=None):
        if self.timeout_on_wait and self._exit_code is None:
            raise subprocess.TimeoutExpired(f"pid {self.pid}", timeout)
        return self._exit_code

    def terminate(self):
        if self.terminate_raises:
            raise OSError("fake terminate failure")
        self.terminated = True

    def kill(self):
        self.killed = True


class _LogRecorder:
    """Records the messages of the swapped-in ``SysLogger`` seam."""

    def __init__(self):
        self.messages = []

    def __call__(self, module):
        return self

    def info(self, text):
        self.messages.append(("info", text))

    def debug(self, text):
        self.messages.append(("debug", text))

    def warn(self, text):
        self.messages.append(("warn", text))

    def warning(self, text):
        self.messages.append(("warning", text))

    def error(self, text):
        self.messages.append(("error", text))

    def critical(self, text):
        self.messages.append(("critical", text))


class _StopLoop(Exception):
    """Raised from the faked ``time.sleep`` to leave ``main()``'s loop."""


class _FakeTime:
    """Shim of the ``time`` module for ``main()``: a scripted clock and a
    loop breaker that also hooks the between-iterations state changes."""

    def __init__(self, clock_values, on_iteration, iterations):
        self._values = clock_values
        self._on_iteration = on_iteration
        self._iterations = iterations
        self._clock_calls = 0
        self.sleep_calls = 0

    def time(self):
        index = min(self._clock_calls, len(self._values) - 1)
        self._clock_calls += 1
        return self._values[index]

    def sleep(self, interval):
        self.sleep_calls += 1
        if self._on_iteration is not None:
            self._on_iteration(self.sleep_calls)
        if self.sleep_calls >= self._iterations:
            raise _StopLoop


def _subprocess_shim(popen):
    """A stand-in for the ``subprocess`` module of the script under test."""
    return types.SimpleNamespace(
        Popen=popen,
        DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired,
    )


def _touch(path):
    with open(path, "w"):
        pass


class TestMainLoop(unittest.TestCase):
    """The discovery and supervision loop of ``main()`` (issue #280, T4a).

    ``main()`` is an infinite loop; it is driven for a few iterations by
    swapping its module-level seams (the XenStore factory, SysLogger,
    ``get_socket_path``, the establishment probe, the server log path, the
    ``subprocess`` and ``time`` modules) and by leaving the loop from the
    faked ``time.sleep``.  The real ``/proc`` is never read.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._logger = None

    def tearDown(self):
        self.tmp.cleanup()

    def _default_socket_path(self, channel, name):
        if channel == "msg":
            return os.path.join(self.tmp.name, f"mqtt-{name}.sock")
        if channel == "input":
            return os.path.join(self.tmp.name, "sys-usb-input.sock")
        if channel == "tty":
            return os.path.join(self.tmp.name, "sys-usb-tty.sock")
        return ""

    def _log_level(self, level):
        return [text for lvl, text in self._logger.messages if lvl == level]

    def _run_main(
        self,
        iterations,
        clock_values,
        store,
        sockets=None,
        established=None,
        popens=None,
        on_iteration=None,
    ):
        """Runs ``main()`` for *iterations* loop iterations.

        Returns the list of ``(cmd, proc)`` pairs passed to the faked
        ``Popen``.  *sockets* may force specific socket paths (including
        ``""``); *established* is the per-probe sequence returned by the
        faked establishment probe (``False`` once exhausted).
        """
        popen_calls = []
        popens = list(popens or [])

        def fake_popen(cmd, stdout=None, stderr=None):
            proc = popens.pop(0) if popens else _FakeProc()
            popen_calls.append((cmd, proc))
            return proc

        probe_seq = list(established or [])

        def probe(pid, proc="/proc"):
            return probe_seq.pop(0) if probe_seq else False

        saved = {
            "XenStore": _MODULE.XenStore,
            "SysLogger": _MODULE.SysLogger,
            "get_socket_path": _MODULE.get_socket_path,
            "process_has_unix_client": _MODULE.process_has_unix_client,
            "SERVER_LOG_PATH": _MODULE.SERVER_LOG_PATH,
            "subprocess": _MODULE.subprocess,
            "time": _MODULE.time,
        }

        def socket_path(channel, name):
            if sockets is not None and (channel, name) in sockets:
                return sockets[(channel, name)]
            return self._default_socket_path(channel, name)

        try:
            self._logger = _LogRecorder()
            _MODULE.XenStore = lambda: store
            _MODULE.SysLogger = self._logger
            _MODULE.get_socket_path = socket_path
            _MODULE.process_has_unix_client = probe
            _MODULE.SERVER_LOG_PATH = os.path.join(self.tmp.name, "servers.log")
            _MODULE.subprocess = _subprocess_shim(fake_popen)
            _MODULE.time = _FakeTime(clock_values, on_iteration, iterations)
            try:
                _MODULE.main()
            except _StopLoop:
                pass
        finally:
            for name, value in saved.items():
                setattr(_MODULE, name, value)
        return popen_calls

    def test_starts_server_for_discovered_domain(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        sock = os.path.join(self.tmp.name, "mqtt-app1.sock")
        _touch(sock)
        first = _FakeProc()
        calls = self._run_main(
            iterations=1,
            clock_values=[1000.0],
            store=store,
            popens=[first],
        )
        self.assertEqual(len(calls), 1)
        cmd, proc = calls[0]
        self.assertEqual(
            cmd,
            [
                "vchan-socket-proxy",
                "-m",
                "server",
                "2",
                "/local/domain/system/vchan/app1/msg",
                sock,
            ],
        )
        self.assertIs(proc, first)
        self.assertTrue(
            any("vchan server started" in text for text in self._log_level("info"))
        )
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "servers.log")))

    def test_no_duplicate_start_while_server_alive(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        _touch(os.path.join(self.tmp.name, "mqtt-app1.sock"))
        calls = self._run_main(
            iterations=2,
            clock_values=[1000.0, 1001.0],
            store=store,
            popens=[_FakeProc(), _FakeProc()],
        )
        self.assertEqual(len(calls), 1)

    def test_restarts_server_that_exited(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        _touch(os.path.join(self.tmp.name, "mqtt-app1.sock"))
        first = _FakeProc()
        second = _FakeProc()

        def on_iteration(n):
            if n == 1:
                first.set_exited(1)

        calls = self._run_main(
            iterations=2,
            clock_values=[1000.0, 1001.0],
            store=store,
            popens=[first, second],
            on_iteration=on_iteration,
        )
        self.assertEqual(len(calls), 2)
        self.assertIs(calls[1][1], second)
        self.assertTrue(
            any("vchan server exited" in text for text in self._log_level("error"))
        )

    def test_stops_server_when_domain_disappears(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        _touch(os.path.join(self.tmp.name, "mqtt-app1.sock"))
        first = _FakeProc()

        def on_iteration(n):
            if n == 1:
                store.tree = {}

        self._run_main(
            iterations=2,
            clock_values=[1000.0, 1001.0],
            store=store,
            popens=[first],
            on_iteration=on_iteration,
        )
        self.assertTrue(first.terminated)
        self.assertTrue(
            any("Stopping vchan server" in text for text in self._log_level("info"))
        )

    def test_warns_once_when_never_established(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        _touch(os.path.join(self.tmp.name, "mqtt-app1.sock"))
        self._run_main(
            iterations=3,
            clock_values=[1000.0, 1061.0, 1062.0],
            store=store,
            popens=[_FakeProc()],
        )
        warns = [
            text for text in self._log_level("warning") if "never established" in text
        ]
        self.assertEqual(len(warns), 1)

    def test_restarts_server_that_lost_its_client_too_long(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        _touch(os.path.join(self.tmp.name, "mqtt-app1.sock"))
        first = _FakeProc()
        second = _FakeProc()
        calls = self._run_main(
            iterations=3,
            clock_values=[1000.0, 1301.0, 1302.0],
            store=store,
            established=[True, False, False],
            popens=[first, second],
        )
        self.assertEqual(len(calls), 2)
        self.assertIs(calls[1][1], second)
        self.assertTrue(first.terminated)
        warns = [
            text for text in self._log_level("warning") if "lost its client" in text
        ]
        self.assertEqual(len(warns), 1)

    def test_no_restart_when_domain_gone_before_decision(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        _touch(os.path.join(self.tmp.name, "mqtt-app1.sock"))
        first = _FakeProc()

        def on_iteration(n):
            if n == 1:
                store.tree = {}

        calls = self._run_main(
            iterations=2,
            clock_values=[1000.0, 1301.0],
            store=store,
            established=[True, False],
            popens=[first, _FakeProc()],
            on_iteration=on_iteration,
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(first.terminated)
        self.assertEqual(
            [text for text in self._log_level("warning") if "lost its client" in text],
            [],
        )

    def test_tty_channel_is_never_supervised(self):
        store = _store_with_domains({"3": "sys-usb"}, cache={"sys-usb": "3"})
        _touch(os.path.join(self.tmp.name, "mqtt-sys-usb.sock"))
        for channel in ("input", "tty"):
            _touch(os.path.join(self.tmp.name, f"sys-usb-{channel}.sock"))
        calls = self._run_main(
            iterations=2,
            clock_values=[1000.0, 1061.0],
            store=store,
            popens=[_FakeProc(), _FakeProc(), _FakeProc()],
        )
        self.assertEqual(len(calls), 3)
        warns = [
            text for text in self._log_level("warning") if "never established" in text
        ]
        self.assertEqual(len(warns), 2)
        self.assertTrue(all("channel=tty" not in text for text in warns))

    def test_missing_msg_socket_error_logged_once(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        calls = self._run_main(
            iterations=2,
            clock_values=[1000.0, 1001.0],
            store=store,
        )
        self.assertEqual(calls, [])
        errors = [
            text for text in self._log_level("error") if "No mosquitto listener" in text
        ]
        self.assertEqual(len(errors), 1)

    def test_missing_input_socket_info_logged_once(self):
        store = _store_with_domains({"3": "sys-usb"}, cache={"sys-usb": "3"})
        _touch(os.path.join(self.tmp.name, "mqtt-sys-usb.sock"))
        _touch(os.path.join(self.tmp.name, "sys-usb-tty.sock"))
        calls = self._run_main(
            iterations=2,
            clock_values=[1000.0, 1001.0],
            store=store,
            popens=[_FakeProc(), _FakeProc()],
        )
        self.assertEqual(len(calls), 2)
        infos = [text for text in self._log_level("info") if "Socket not ready" in text]
        self.assertEqual(len(infos), 1)

    def test_unknown_socket_path_is_skipped(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        calls = self._run_main(
            iterations=1,
            clock_values=[1000.0],
            store=store,
            sockets={("msg", "app1"): ""},
        )
        self.assertEqual(calls, [])
        self.assertEqual(
            self._logger.messages, [("info", "Starting vchan tunnel manager")]
        )

    def test_iteration_failure_does_not_stop_the_loop(self):
        store = _store_with_domains({"2": "app1"}, cache={"app1": "2"})
        _touch(os.path.join(self.tmp.name, "mqtt-app1.sock"))

        def on_iteration(n):
            if n == 1:
                store.fail_children = True
            elif n == 2:
                store.fail_children = False

        calls = self._run_main(
            iterations=3,
            clock_values=[1000.0, 1001.0, 1002.0],
            store=store,
            popens=[_FakeProc()],
            on_iteration=on_iteration,
        )
        self.assertEqual(len(calls), 1)
        errors = [
            text
            for text in self._log_level("error")
            if "Discovery iteration failed" in text
        ]
        self.assertEqual(len(errors), 1)


class TestServerProcessManagement(unittest.TestCase):
    """Direct coverage of the server lifecycle helpers
    (``start_vchan_server``, ``stop_server``, ``reap_dead_servers``)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved_subprocess = _MODULE.subprocess
        self._saved_syslogger = _MODULE.SysLogger
        self._logger = _LogRecorder()
        _MODULE.SysLogger = self._logger

    def tearDown(self):
        _MODULE.subprocess = self._saved_subprocess
        _MODULE.SysLogger = self._saved_syslogger
        self.tmp.cleanup()

    def _patch_popen(self, popen):
        _MODULE.subprocess = _subprocess_shim(popen)

    def test_start_server_binary_missing(self):
        sock = os.path.join(self.tmp.name, "mqtt-app1.sock")
        _touch(sock)

        def popen(cmd, stdout=None, stderr=None):
            raise FileNotFoundError("vchan-socket-proxy")

        self._patch_popen(popen)
        with open(os.path.join(self.tmp.name, "servers.log"), "a") as server_log:
            proc = _MODULE.start_vchan_server("2", "app1", "msg", sock, server_log)
        self.assertIsNone(proc)
        self.assertTrue(
            any("binary not found" in text for lvl, text in self._logger.messages)
        )

    def test_start_server_without_socket_returns_none(self):
        def popen(cmd, stdout=None, stderr=None):
            self.fail("Popen must not be called without a socket")

        self._patch_popen(popen)
        proc = _MODULE.start_vchan_server(
            "2",
            "app1",
            "msg",
            os.path.join(self.tmp.name, "absent.sock"),
            io.StringIO(),
        )
        self.assertIsNone(proc)

    def test_stop_server_kills_on_wait_timeout(self):
        self._patch_popen(lambda *args, **kwargs: _FakeProc())
        proc = _FakeProc(timeout_on_wait=True)
        _MODULE.stop_server(proc)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)

    def test_stop_server_ignores_terminate_failure(self):
        self._patch_popen(lambda *args, **kwargs: _FakeProc())
        proc = _FakeProc(terminate_raises=True)
        _MODULE.stop_server(proc)
        self.assertFalse(proc.killed)

    def test_reap_dead_servers_removes_only_exited(self):
        alive = _FakeProc()
        dead = _FakeProc(exit_code=1)
        active = {("2", "msg"): alive, ("3", "input"): dead}
        removed = _MODULE.reap_dead_servers(active)
        self.assertEqual(removed, [("3", "input")])
        self.assertIn(("2", "msg"), active)
        self.assertNotIn(("3", "input"), active)


class TestPathHelpers(unittest.TestCase):
    """The socket and vchan path mapping of the script."""

    def test_get_socket_path(self):
        self.assertEqual(_MODULE.get_socket_path("msg", "app1"), "/tmp/mqtt-app1.sock")
        self.assertEqual(
            _MODULE.get_socket_path("input", "sys-usb"),
            "/var/run/safecor/sys-usb-input.sock",
        )
        self.assertEqual(
            _MODULE.get_socket_path("tty", "sys-usb"),
            "/var/run/safecor/sys-usb-tty.sock",
        )
        self.assertEqual(_MODULE.get_socket_path("sftp", "sys-usb"), "")

    def test_get_vchan_path(self):
        self.assertEqual(
            _MODULE.get_vchan_path("app1", "msg"),
            "/local/domain/system/vchan/app1/msg",
        )


if __name__ == "__main__":
    unittest.main()
