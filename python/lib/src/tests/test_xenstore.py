"""Unit tests for the XenStore class.

The Xen Python bindings (``xen.lowlevel.xs``) are only available where Xen
is installed (Dom0 / DomUs).  When they are missing, an in-memory stub is
injected in ``sys.modules`` so the class can be imported, and every test
patches ``_xenstore.xapi`` with an in-memory fake implementing the small
API surface used by the class (``xs``, ``read``, ``ls``, ``write``,
``transaction_start``/``transaction_end``, ``watch``, ``read_watch``).

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import sys
import threading
import time
import types
import unittest
from inspect import isclass
from unittest import mock

# True when a usable ``xen.lowlevel.xs`` module is importable: the real Xen
# bindings (Dom0 / DomUs) or the emulator's in-memory fake.  A pure import
# stub (installed by the root conftest before this module is imported, or
# below) exposes ``xs`` as a bare lambda with no API surface and does not
# count.  The API surface guard test (TestBindingApiSurface) runs only
# when this is True.
try:
    import xen.lowlevel.xs as _xs_module  # noqa: F401
except ImportError:
    _xs_module = None
    # Make ``import xen.lowlevel.xs`` succeed when the real bindings are not
    # installed (dev machines without Xen): the per-test patch of
    # ``_xenstore.xapi`` never uses this stub, it only satisfies the module
    # import.  (Same pattern as MOCK_LIBVIRT for the libvirt helper tests.)
    _xen_pkg = types.ModuleType("xen")
    _lowlevel_pkg = types.ModuleType("xen.lowlevel")
    _xs_stub = types.ModuleType("xen.lowlevel.xs")
    _xs_stub.xs = lambda: None  # replaced per test
    _lowlevel_pkg.xs = _xs_stub
    _xen_pkg.lowlevel = _lowlevel_pkg
    sys.modules["xen"] = _xen_pkg
    sys.modules["xen.lowlevel"] = _lowlevel_pkg
    sys.modules["xen.lowlevel.xs"] = _xs_stub

BINDINGS_AVAILABLE = _xs_module is not None and isclass(getattr(_xs_module, "xs", None))

import safecor._xenstore as xs_mod  # noqa: E402


class FakeXS:
    """In-memory fake of a ``xen.lowlevel.xs.xs()`` handle."""

    def __init__(self):
        self.tree = {}
        self.watches = {}
        self.events = []
        self.fail_write = False
        self.read_watch_count = 0

    def transaction_start(self):
        return 1

    def transaction_end(self, txn, abort=False):
        return 0

    def read(self, txn, path):
        val = self.tree.get(path)
        return None if val is None else val.encode()

    def ls(self, txn, path):
        prefix = path.rstrip("/") + "/"
        children = {
            key[len(prefix) :].split("/", 1)[0]
            for key in self.tree
            if key.startswith(prefix)
        }
        return sorted(children) or None

    def write(self, txn, path, value):
        if "//" in path:
            raise OSError("invalid path")
        if self.fail_write:
            raise OSError("fake write failure")
        self.tree[path] = value

    def watch(self, path, token):
        self.watches[(path, token)] = True

    def read_watch(self):
        # Block (polling the queue) like the real read_watch until an event
        # arrives; the reader thread is a daemon.
        while True:
            if self.events:
                self.read_watch_count += 1
                return self.events.pop(0)
            time.sleep(0.01)


class XenStoreTestCase(unittest.TestCase):
    """Base class: builds a XenStore over an in-memory fake tree."""

    def setUp(self):
        self.fake = FakeXS()
        patcher = mock.patch.object(
            xs_mod, "xapi", mock.MagicMock(xs=mock.MagicMock(return_value=self.fake))
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.xs = xs_mod.XenStore()

    def _wait_for_event(self, event, timeout=2.0):
        self.assertTrue(event.wait(timeout), "monitor callback not fired in time")


class TestReadPath(XenStoreTestCase):
    """read_path: raw absolute-path reads."""

    def test_read_path_present(self):
        self.fake.tree["/local/domain/system/domids/sys-usb"] = "3"
        self.assertEqual(self.xs.read_path("/local/domain/system/domids/sys-usb"), "3")

    def test_read_path_absent(self):
        self.assertIsNone(self.xs.read_path("/local/domain/system/domids/none"))

    def test_read_path_empty_value(self):
        self.fake.tree["/local/domain/system/empty"] = ""
        self.assertEqual(self.xs.read_path("/local/domain/system/empty"), "")


class TestRead(XenStoreTestCase):
    """read: domain-resolved reads (__get_domain_id)."""

    def test_read_system_domain(self):
        self.fake.tree["/local/domain/system/screen_size"] = "1280,720"
        self.assertEqual(self.xs.read("system", "screen_size"), "1280,720")

    def test_read_domain_resolved_via_domid_cache(self):
        self.fake.tree["/local/domain/system/domids/sys-usb"] = "3"
        self.fake.tree["/local/domain/3/name"] = "sys-usb"
        self.assertEqual(self.xs.read("sys-usb", "name"), "sys-usb")

    def test_read_unknown_domain(self):
        # No cache entry → dom_id "" → invalid path → None.
        self.assertIsNone(self.xs.read("nonexistent", "name"))

    def test_read_cache_entry_not_present(self):
        # Known domain name but no cache entry yet.
        self.fake.tree["/local/domain/system/domids"] = ""
        self.assertIsNone(self.xs.read("sys-usb", "name"))


class TestWrite(XenStoreTestCase):
    """write: domain-resolved transactional writes."""

    def test_write_success(self):
        ok = self.xs.write("system", "domids/app1", "7")
        self.assertTrue(ok)
        self.assertEqual(self.fake.tree["/local/domain/system/domids/app1"], "7")

    def test_write_failure(self):
        self.fake.fail_write = True
        ok = self.xs.write("system", "domids/app1", "7")
        self.assertFalse(ok)
        self.assertNotIn("/local/domain/system/domids/app1", self.fake.tree)

    def test_write_unknown_domain(self):
        # No cache entry → invalid path → the write fails.
        ok = self.xs.write("nonexistent", "domids/app1", "7")
        self.assertFalse(ok)


class TestReadChildren(XenStoreTestCase):
    """read_children: equivalent of xenstore-ls."""

    def test_read_children(self):
        self.fake.tree["/local/domain/0/name"] = "Dom0"
        self.fake.tree["/local/domain/1/name"] = "sys-usb"
        self.fake.tree["/local/domain/system/domids/sys-usb"] = "1"
        self.assertEqual(self.xs.read_children("/local/domain"), ["0", "1", "system"])

    def test_read_children_nested(self):
        self.fake.tree["/local/domain/system/domids/sys-usb"] = "1"
        self.fake.tree["/local/domain/system/domids/app1"] = "2"
        self.assertEqual(
            self.xs.read_children("/local/domain/system/domids"), ["app1", "sys-usb"]
        )

    def test_read_children_absent(self):
        self.assertEqual(self.xs.read_children("/local/domain/42"), [])


class TestMonitor(XenStoreTestCase):
    """monitor: watch lifecycle (creation, change, deletion)."""

    def test_monitor_value_change(self):
        self.fake.tree["/local/domain/system/screen_size"] = "100,200"
        received = []
        event = threading.Event()

        def callback(value):
            received.append(value)
            event.set()

        self.xs.monitor("system", "screen_size", "tok", callback)
        # The key exists: the watch is on the key itself.
        self.assertIn(("/local/domain/system/screen_size", "tok"), self.fake.watches)

        self.fake.tree["/local/domain/system/screen_size"] = "100,300"
        self.fake.events.append(("/local/domain/system/screen_size", "tok"))
        self._wait_for_event(event)
        self.assertEqual(received, ["100,300"])
        self.xs.stop()

    def test_monitor_absent_key_fires_on_creation(self):
        # The key does not exist yet: the watch is on the parent directory.
        received = []
        event = threading.Event()

        def callback(value):
            received.append(value)
            event.set()

        self.xs.monitor("system", "domids/app1", "tok", callback)
        self.assertIn(("/local/domain/system/domids", "tok"), self.fake.watches)
        self.assertNotIn(("/local/domain/system/domids/app1", "tok"), self.fake.watches)

        # The key appears → the parent watch fires.
        self.fake.tree["/local/domain/system/domids/app1"] = "7"
        self.fake.events.append(("/local/domain/system/domids", "tok"))
        self._wait_for_event(event)
        self.assertEqual(received, ["7"])
        # Re-synchronized: the watch is now on the key itself.
        self.assertIn(("/local/domain/system/domids/app1", "tok"), self.fake.watches)
        self.xs.stop()

    def test_monitor_deleted_key_keeps_watching(self):
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()

        def callback(value):
            received.append(value)
            event.set()

        self.xs.monitor("system", "debug_on", "tok", callback)

        # The key is deleted → the callback gets None and the watch is
        # re-attached to the parent (the node's watch died with the node).
        del self.fake.tree["/local/domain/system/debug_on"]
        self.fake.events.append(("/local/domain/system/debug_on", "tok"))
        self._wait_for_event(event)
        self.assertEqual(received, [None])
        self.assertIn(("/local/domain/system", "tok"), self.fake.watches)
        # The thread is still alive (monitoring continues).
        self.assertTrue(self.xs._XenStore__can_run)
        self.xs.stop()

    def test_monitor_callback_error_keeps_thread(self):
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        done = threading.Event()
        original_read_watch = self.fake.read_watch

        def counting_read_watch():
            result = original_read_watch()
            if self.fake.read_watch_count >= 2:
                done.set()
            return result

        self.fake.read_watch = counting_read_watch

        def bad_callback(value):
            raise RuntimeError("boom")

        self.xs.monitor("system", "debug_on", "tok", bad_callback)
        self.fake.events.append(("/local/domain/system/debug_on", "tok"))
        self.fake.events.append(("/local/domain/system/debug_on", "tok"))
        # A raising callback must not kill the reader thread: the second
        # event is still consumed.
        self._wait_for_event(done)
        self.xs.stop()

    def test_monitor_stop_prevents_dispatch(self):
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        self.xs.monitor("system", "debug_on", "tok", received.append)
        self.xs.stop()
        time.sleep(0.1)
        self.fake.events.append(("/local/domain/system/debug_on", "tok"))
        time.sleep(0.2)
        self.assertEqual(received, [])


class TestMonitorResilience(XenStoreTestCase):
    """Resilience of the watch reader loop (issue #279).

    A failing ``read_watch`` is logged with its error detail, the watches
    are resynchronized and the loop retries after a short backoff (it gives
    up only after a run of consecutive failures or on ``stop()``); a failing
    dispatch or watch resynchronization is reported at error level once per
    token (then debug level at most) and the monitoring continues.
    """

    BACKOFF_ATTR = "_XenStore__READ_WATCH_BACKOFF"

    def test_read_watch_failure_recovers_and_logs_once(self):
        """A transient read_watch failure is logged once at error level,
        the watches are resynchronized and the next event is still
        dispatched (the loop survives)."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        original_read_watch = self.fake.read_watch
        original_watch = self.fake.watch
        watch_calls = []
        state = {"failures": 0}

        def failing_read_watch():
            if state["failures"] < 1:
                state["failures"] += 1
                raise OSError(7, "Argument list too long")
            return original_read_watch()

        def counting_watch(path, token):
            watch_calls.append((path, token))
            original_watch(path, token)

        self.fake.read_watch = failing_read_watch
        self.fake.watch = counting_watch

        with (
            mock.patch.object(xs_mod.XenStore, self.BACKOFF_ATTR, 0.01),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), event.set()),
            )
            # Wait for the read_watch failure to be handled.
            deadline = time.time() + 2.0
            while state["failures"] < 1 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["failures"], 1)

            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(event)
            self.assertEqual(received, ["1"])

            # One error log for the read_watch failure (with the detail).
            self.assertEqual(logger_cls.return_value.error.call_count, 1)
            self.assertIn(
                "read_watch", str(logger_cls.return_value.error.call_args_list[0])
            )
            # The watches were resynchronized after the failure (the initial
            # sync plus at least one resync).
            self.assertGreaterEqual(len(watch_calls), 2)
        self.xs.stop()

    def test_repeated_dispatch_error_logged_once_per_token(self):
        """A callback that keeps failing for the same token is reported at
        error level only once (subsequent failures at debug level); the loop
        survives and a later success lifts the error suppression."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        state = {"calls": 0}

        def flaky_callback(value):
            state["calls"] += 1
            if state["calls"] <= 2:
                raise RuntimeError("boom")

        with mock.patch.object(xs_mod, "SysLogger") as logger_cls:
            self.xs.monitor("system", "debug_on", "tok", flaky_callback)
            for _ in range(3):
                self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            deadline = time.time() + 2.0
            while state["calls"] < 3 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["calls"], 3)

            # Exactly one error line for the two failing dispatches.
            self.assertEqual(logger_cls.return_value.error.call_count, 1)
            self.assertIn(
                "Monitoring error",
                str(logger_cls.return_value.error.call_args_list[0]),
            )
            self.assertGreaterEqual(logger_cls.return_value.debug.call_count, 1)
            # The successful dispatch cleared the suppression state.
            self.assertEqual(self.xs._XenStore__tokens_in_error, set())
        self.xs.stop()

    def test_read_watch_gives_up_after_consecutive_failures(self):
        """Five consecutive read_watch failures end the loop with a
        'giving up' error (the connection is considered dead): subsequent
        events are no longer dispatched."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        original_read_watch = self.fake.read_watch
        state = {"failures": 0}

        def failing_read_watch():
            if state["failures"] < 5:
                state["failures"] += 1
                raise OSError(7, "Argument list too long")
            return original_read_watch()

        self.fake.read_watch = failing_read_watch
        with (
            mock.patch.object(xs_mod.XenStore, self.BACKOFF_ATTR, 0.01),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor("system", "debug_on", "tok", received.append)
            deadline = time.time() + 2.0
            while state["failures"] < 5 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["failures"], 5)

            # The loop has given up: a new event is not dispatched.
            time.sleep(0.1)
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            time.sleep(0.3)
            self.assertEqual(received, [])
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertTrue(any("giving up" in m for m in error_msgs))
        self.xs.stop()

    def test_stop_during_read_watch_failure_ends_loop(self):
        """A stop() while a read_watch failure is handled ends the loop
        quietly: the single failure is logged once, with no 'giving up'."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []

        def stopping_read_watch():
            self.xs.stop()
            raise OSError(7, "Argument list too long")

        self.fake.read_watch = stopping_read_watch
        with (
            mock.patch.object(xs_mod.XenStore, self.BACKOFF_ATTR, 0.01),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor("system", "debug_on", "tok", received.append)
            deadline = time.time() + 2.0
            while (
                logger_cls.return_value.error.call_count < 1 and time.time() < deadline
            ):
                time.sleep(0.01)
            time.sleep(0.1)

            # The loop is gone: the event is not dispatched.
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            time.sleep(0.2)
            self.assertEqual(received, [])
            self.assertEqual(logger_cls.return_value.error.call_count, 1)
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertFalse(any("giving up" in m for m in error_msgs))
        self.xs.stop()

    def test_watch_failure_logged_once_and_loop_survives(self):
        """A watch registration failure (e.g. a missing tell permission) is
        reported at error level once per token, the callback is skipped
        (the resync failed before it) and the loop keeps consuming events."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        original_watch = self.fake.watch
        original_read_watch = self.fake.read_watch
        done = threading.Event()
        watch_state = {"calls": 0}

        def flaky_watch(path, token):
            watch_state["calls"] += 1
            if watch_state["calls"] >= 2:
                raise OSError("fake tell permission denied")
            original_watch(path, token)

        def counting_read_watch():
            result = original_read_watch()
            if self.fake.read_watch_count >= 3:
                done.set()
            return result

        self.fake.watch = flaky_watch
        self.fake.read_watch = counting_read_watch
        with mock.patch.object(xs_mod, "SysLogger") as logger_cls:
            self.xs.monitor("system", "debug_on", "tok", received.append)
            for _ in range(3):
                self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(done)

            # The callback was skipped (the watch resync failed before it)
            # but the loop consumed every event.
            self.assertEqual(received, [])
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertEqual(len(error_msgs), 1)
            self.assertIn("Reattaching the watch failed", error_msgs[0])
            # The suppression state is set for the failing token.
            self.assertEqual(self.xs._XenStore__tokens_in_error, {"tok"})
        self.xs.stop()


@unittest.skipUnless(
    BINDINGS_AVAILABLE,
    "xen.lowlevel.xs bindings (or the emulator fake) are not available",
)
class TestBindingApiSurface(unittest.TestCase):
    """The importable ``xen.lowlevel.xs`` must expose every method that
    the ``XenStore`` class calls.

    This guard prevents the in-memory fakes (this test module, the
    emulator) from drifting away from the real binding's API surface:
    run 20 failed on hardware because ``read_dir`` only existed on the
    fakes, while the binding method is ``ls``.  The class (not an
    instance) is checked: the methods are part of the class's API
    surface and no XenStore connection is needed.  Skipped on machines
    with neither the real bindings nor the emulator fake (only the
    import stub is present there).
    """

    USED_METHODS = (
        "read",
        "ls",
        "write",
        "watch",
        "read_watch",
        "transaction_start",
        "transaction_end",
    )

    def test_binding_exposes_methods_used_by_xenstore(self):
        missing = [m for m in self.USED_METHODS if not hasattr(xs_mod.xapi.xs, m)]
        self.assertEqual(
            missing,
            [],
            f"xen.lowlevel.xs is missing methods used by XenStore: {missing}",
        )
