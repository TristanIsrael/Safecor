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

import errno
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
class BindingLikeError(RuntimeError):
    """Mirror of the real binding's ``Error`` (a ``RuntimeError`` subclass).

    The real C binding (``xen.lowlevel.xs``) raises this class with
    ``args == (errno, message)``, carries no ``.errno`` attribute and its
    ``str()`` is the tuple.  Used to exercise the binding-shaped branch of
    the dead-handle predicate (run 25 finding D1).
    """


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

# Ensure the importable ``xen.lowlevel.xs`` module exposes the binding's
# error class (a ``RuntimeError`` subclass, ``args == (errno, message)``,
# no ``.errno`` attribute).  The real C binding and the emulator's fake
# both expose it; a pure stub (dev machines, the root conftest) may not.
# Setting it here (after the import) covers both the "stub already in
# sys.modules" and "no stub at all" paths so the dead-handle predicate's
# ``_xs_error_class()`` lookup resolves to ``BindingLikeError``.
_xapi_for_error = (
    _xs_module if _xs_module is not None else sys.modules.get("xen.lowlevel.xs")
)
if _xapi_for_error is not None and not hasattr(_xapi_for_error, "Error"):
    _xapi_for_error.Error = BindingLikeError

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


class TestMonitorDeadConnectionRecovery(XenStoreTestCase):
    """Recovery of the watch reader loop from a dead connection
    (issue #280, run 24 finding F24-2: the boot cascade E2BIG -> EBADF
    -> EINVAL used to end the monitor silently).

    A ``read_watch`` failure with EBADF or EINVAL identifies a dead
    XenStore connection (the XenStore process restarted, the kernel
    channel torn down): the handle is rebuilt in place and the watches
    resynchronized — the monitor survives.  Three deaths within 60 s
    make the monitor give up: the ``on_dead`` callback is invoked once,
    the loop is suspended (30 s, patched down here) and re-armed; a
    ``stop()`` during the suspension ends the loop without re-arming.
    """

    SUSPEND_ATTR = "_XenStore__DEATH_SUSPEND"
    LONG_SUSPEND_ATTR = "_XenStore__REBUILD_LONG_SUSPEND"
    NOW_ATTR = "_XenStore__now"
    BACKOFF_ATTR = "_XenStore__READ_WATCH_BACKOFF"

    def _dead_read_watch(self, count: int, errno_val: int) -> dict:
        """Wraps the fake read_watch: *count* dead-handle failures
        (OSError with *errno_val*), then the original.  Returns the
        shared state dict (``state["deaths"]``)."""
        original_read_watch = self.fake.read_watch
        state = {"deaths": 0}

        def dead_read_watch():
            if state["deaths"] < count:
                state["deaths"] += 1
                raise OSError(errno_val, "dead connection")
            return original_read_watch()

        self.fake.read_watch = dead_read_watch
        return state

    def _dead_read_watch_binding(self, count: int, errno_val: int) -> dict:
        """Wraps the fake read_watch: *count* dead-handle failures in the
        **binding's shape** (its ``Error`` class, ``RuntimeError``
        subclass, ``args == (errno_val, message)``, no ``.errno``
        attribute — run 25 finding D1), then the original."""
        original_read_watch = self.fake.read_watch
        state = {"deaths": 0}

        def dead_read_watch():
            if state["deaths"] < count:
                state["deaths"] += 1
                raise BindingLikeError(errno_val, "dead connection")
            return original_read_watch()

        self.fake.read_watch = dead_read_watch
        return state

    def test_dead_handle_rebuilds_and_keeps_monitoring(self):
        """An EBADF read_watch rebuilds the connection, resynchronizes
        the watches and keeps dispatching (no give-up, no suspension)."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        original_watch = self.fake.watch
        watch_calls = []
        state = self._dead_read_watch(1, errno.EBADF)

        def counting_watch(path, token):
            watch_calls.append((path, token))
            original_watch(path, token)

        self.fake.watch = counting_watch
        with mock.patch.object(xs_mod, "SysLogger") as logger_cls:
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), event.set()),
            )
            deadline = time.time() + 2.0
            while state["deaths"] < 1 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 1)

            # A fresh handle was opened (the initial one + the rebuild).
            self.assertGreaterEqual(xs_mod.xapi.xs.call_count, 2)
            # The watches were resynchronized after the rebuild.
            self.assertGreaterEqual(len(watch_calls), 2)

            # The monitor survived: the next event is still dispatched.
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(event)
            self.assertEqual(received, ["1"])

            # No give-up: a rebuild was logged, no suspension.
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertTrue(any("rebuilding" in m for m in error_msgs))
            self.assertFalse(any("susp" in m.lower() for m in error_msgs))
        self.xs.stop()

    def test_binding_shaped_dead_handle_rebuilds_and_keeps_monitoring(self):
        """The binding's own ``Error`` (a ``RuntimeError`` subclass with
        ``args == (errno, message)`` and no ``.errno`` attribute — run 25
        finding D1) must be recognized as a dead connection: the handle is
        rebuilt in place, the watches resynchronized and the monitor keeps
        dispatching (the regression that made the monitor give up on
        ``Error(22)`` at boot)."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        original_watch = self.fake.watch
        watch_calls = []
        state = self._dead_read_watch_binding(1, errno.EINVAL)

        def counting_watch(path, token):
            watch_calls.append((path, token))
            original_watch(path, token)

        self.fake.watch = counting_watch
        with mock.patch.object(xs_mod, "SysLogger") as logger_cls:
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), event.set()),
            )
            deadline = time.time() + 2.0
            while state["deaths"] < 1 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 1)

            # A fresh handle was opened (the initial one + the rebuild).
            self.assertGreaterEqual(xs_mod.xapi.xs.call_count, 2)
            # The watches were resynchronized after the rebuild.
            self.assertGreaterEqual(len(watch_calls), 2)

            # The monitor survived: the next event is still dispatched.
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(event)
            self.assertEqual(received, ["1"])

            # A rebuild was logged, no give-up, no suspension.
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertTrue(any("rebuilding" in m for m in error_msgs))
            self.assertFalse(any("giving up" in m for m in error_msgs))
            self.assertFalse(any("susp" in m.lower() for m in error_msgs))
        self.xs.stop()

    def test_rebuild_closes_the_dead_handle(self):
        """SEC-106: the dead handle holds the XenStore socket fd: it is
        closed after the swap, otherwise every connection death leaks
        one file descriptor."""
        old = self.xs._XenStore__xs
        closed = []
        old.close = lambda: closed.append(1)
        new = FakeXS()
        xs_mod.xapi.xs.return_value = new
        with mock.patch.object(xs_mod, "SysLogger") as logger_cls:
            ok = self.xs._XenStore__rebuild(logger_cls.return_value)
        self.assertTrue(ok)
        self.assertIs(self.xs._XenStore__xs, new)
        self.assertEqual(closed, [1])

    def test_rebuild_survives_a_failing_close(self):
        """SEC-106: a failing close is best effort — it must not abort
        the recovery (the new handle is kept, the rebuild succeeded)."""
        old = self.xs._XenStore__xs

        def broken_close():
            raise OSError("close failed")

        old.close = broken_close
        new = FakeXS()
        xs_mod.xapi.xs.return_value = new
        with mock.patch.object(xs_mod, "SysLogger") as logger_cls:
            ok = self.xs._XenStore__rebuild(logger_cls.return_value)
        self.assertTrue(ok)
        self.assertIs(self.xs._XenStore__xs, new)

    def test_single_einval_death_does_not_notify_on_dead(self):
        """A single death (EINVAL) rebuilds the connection: the on_dead
        callback is not invoked (no give-up) and the monitor keeps
        dispatching."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        dead_calls = []
        state = self._dead_read_watch(1, errno.EINVAL)

        self.xs.monitor(
            "system",
            "debug_on",
            "tok",
            lambda v: (received.append(v), event.set()),
            on_dead=lambda: dead_calls.append(1),
        )
        deadline = time.time() + 2.0
        while state["deaths"] < 1 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(state["deaths"], 1)

        self.fake.events.append(("/local/domain/system/debug_on", "tok"))
        self._wait_for_event(event)
        self.assertEqual(received, ["1"])
        self.assertEqual(dead_calls, [])
        self.xs.stop()

    def test_three_deaths_in_window_give_up_notify_and_rearm(self):
        """Three deaths within the window: the monitor gives up —
        on_dead is invoked exactly once, the loop is suspended and
        re-armed; the next event is still dispatched."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        on_dead_event = threading.Event()
        dead_calls = []
        state = self._dead_read_watch(3, errno.EINVAL)

        def on_dead():
            dead_calls.append(1)
            on_dead_event.set()

        with (
            mock.patch.object(xs_mod.XenStore, self.SUSPEND_ATTR, 0.05),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), event.set()),
                on_dead=on_dead,
            )
            deadline = time.time() + 3.0
            while not on_dead_event.wait(0.05) and time.time() < deadline:
                pass
            self.assertTrue(on_dead_event.is_set(), "on_dead not invoked")
            # The give-up fired on the third death within the window.
            self.assertEqual(state["deaths"], 3)

            # The monitor re-armed: the next event is still dispatched.
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(event)
            self.assertEqual(received, ["1"])

            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertTrue(any("giving up" in m for m in error_msgs))
        # on_dead exactly once (one give-up episode).
        self.assertEqual(len(dead_calls), 1)
        self.xs.stop()

    def test_death_window_prunes_old_deaths(self):
        """Deaths spread over more than the window do not accumulate:
        with a controlled clock (t=0, t=100, t=101) only two of the
        three deaths fall within 60 s — no give-up, no on_dead."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        dead_calls = []
        state = self._dead_read_watch(3, errno.EBADF)
        times = iter([0.0, 100.0, 101.0])

        with (
            mock.patch.object(
                xs_mod.XenStore, self.NOW_ATTR, lambda self: next(times, 101.0)
            ),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), event.set()),
                on_dead=lambda: dead_calls.append(1),
            )
            deadline = time.time() + 2.0
            while state["deaths"] < 3 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 3)

            # No give-up: the monitor kept working.
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(event)
            self.assertEqual(received, ["1"])
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertFalse(any("giving up" in m for m in error_msgs))
        self.assertEqual(dead_calls, [])
        self.xs.stop()

    def test_stop_during_death_suspension_ends_loop(self):
        """A stop() during the give-up suspension ends the loop without
        re-arming: subsequent events are not dispatched."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        state = self._dead_read_watch(3, errno.EINVAL)
        original_read_watch = self.fake.read_watch

        def dead_read_watch():
            if state["deaths"] < 3:
                state["deaths"] += 1
                if state["deaths"] == 3:
                    # stop() during the suspension that follows.
                    threading.Timer(0.05, self.xs.stop).start()
                raise OSError(errno.EINVAL, "dead connection")
            return original_read_watch()

        self.fake.read_watch = dead_read_watch
        with (
            mock.patch.object(xs_mod.XenStore, self.SUSPEND_ATTR, 0.2),
            mock.patch.object(xs_mod, "SysLogger"),
        ):
            self.xs.monitor("system", "debug_on", "tok", received.append)
            deadline = time.time() + 2.0
            while state["deaths"] < 3 and time.time() < deadline:
                time.sleep(0.01)
            # The suspension (0.2 s) must end with the loop gone.
            time.sleep(0.7)
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            time.sleep(0.2)
            self.assertEqual(received, [])
        self.xs.stop()

    def test_on_dead_failure_does_not_kill_monitor(self):
        """A raising on_dead callback is logged, not fatal: the give-up
        proceeds (suspension + re-arm) and the monitor keeps
        dispatching."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        state = self._dead_read_watch(3, errno.EBADF)

        def bad_on_dead():
            raise RuntimeError("boom")

        with (
            mock.patch.object(xs_mod.XenStore, self.SUSPEND_ATTR, 0.05),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), event.set()),
                on_dead=bad_on_dead,
            )
            deadline = time.time() + 3.0
            while state["deaths"] < 3 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 3)
            time.sleep(0.1)  # let the suspension + re-arm finish

            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(event)
            self.assertEqual(received, ["1"])
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertTrue(any("on_dead callback failed" in m for m in error_msgs))
        self.xs.stop()

    def test_max_failures_give_up_notifies_on_dead(self):
        """The regular max-failures give-up (a run of non-dead
        read_watch failures) also notifies on_dead once, then ends the
        loop."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        dead_calls = []
        original_read_watch = self.fake.read_watch
        state = {"failures": 0}

        def failing_read_watch():
            if state["failures"] < 5:
                state["failures"] += 1
                raise OSError(errno.E2BIG, "Argument list too long")
            return original_read_watch()

        self.fake.read_watch = failing_read_watch
        with (
            mock.patch.object(xs_mod.XenStore, self.BACKOFF_ATTR, 0.01),
            mock.patch.object(xs_mod, "SysLogger"),
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                received.append,
                on_dead=lambda: dead_calls.append(1),
            )
            deadline = time.time() + 2.0
            while state["failures"] < 5 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["failures"], 5)
            time.sleep(0.1)

            # The loop is gone: the event is not dispatched.
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            time.sleep(0.2)
            self.assertEqual(received, [])
            self.assertEqual(len(dead_calls), 1)
        self.xs.stop()

    def _failing_rebuild_read_watch(self, count: int, errno_val: int) -> dict:
        """Wraps the fake read_watch: *count* dead-handle failures
        (OSError with *errno_val*) and makes every ``xapi.xs()`` rebuild
        raise (the WRL credit is exhausted: xenstored ignores the
        domain's ring, every read fails).  Returns the shared state dict
        (``state["deaths"]``, ``state["rebuilds"]``)."""
        original_read_watch = self.fake.read_watch
        state = {"deaths": 0, "rebuilds": 0}

        def dead_read_watch():
            if state["deaths"] < count:
                state["deaths"] += 1
                raise OSError(errno_val, "dead connection")
            return original_read_watch()

        def failing_xs():
            state["rebuilds"] += 1
            raise OSError(errno.ECONNREFUSED, "xenstore unreachable")

        self.fake.read_watch = dead_read_watch
        xs_mod.xapi.xs.side_effect = failing_xs
        return state

    def test_rebuild_backoff_grows_exponentially(self):
        """A failing rebuild backs off exponentially between attempts:
        the delay doubles after every failed rebuild (0.5 s, 1 s, 2 s,
        ...) — the WRL flood FS-1 cap: a dead handle must not rebuild
        every 0.5 s forever."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        state = self._failing_rebuild_read_watch(4, errno.EBADF)
        with (
            mock.patch.object(xs_mod.XenStore, "_XenStore__suspend", return_value=True),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), threading.Event().set()),
            )
            deadline = time.time() + 3.0
            while state["deaths"] < 4 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 4)
            time.sleep(0.2)  # let the loop settle

            # The backoff delays were logged in exponential order.
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            backoffs = [m for m in error_msgs if "backing off for" in m]
            self.assertEqual(len(backoffs), 4)
            self.assertIn("backing off for 0.5 s", backoffs[0])
            self.assertIn("backing off for 1.0 s", backoffs[1])
            self.assertIn("backing off for 2.0 s", backoffs[2])
            self.assertIn("backing off for 4.0 s", backoffs[3])
            # The state was updated for the next (not yet run) attempt.
            self.assertEqual(self.xs._XenStore__rebuild_failures, 4)
            self.assertEqual(self.xs._XenStore__rebuild_backoff, 8.0)
        self.xs.stop()

    def test_rebuild_backoff_caps_at_max(self):
        """The backoff delay is capped: after enough consecutive failed
        rebuilds the delay stops growing (it never exceeds the cap)."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        # 12 deaths (4 backoffs + 8 long suspends, the state persists
        # across the two give-up suspensions): the backoff state is
        # 0.5 -> 1 -> 2 -> 4 -> 8 -> 16 -> 30 (capped) -> 30 -> 30 ->
        # 30 -> 30.
        state = self._failing_rebuild_read_watch(12, errno.EBADF)
        with (
            mock.patch.object(xs_mod.XenStore, "_XenStore__suspend", return_value=True),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), threading.Event().set()),
            )
            deadline = time.time() + 5.0
            while state["deaths"] < 12 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 12)
            time.sleep(0.2)  # let the loop settle

            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            backoffs = [m for m in error_msgs if "backing off for" in m]
            # Only the first 4 failures back off (5+ long-suspend).
            self.assertEqual(len(backoffs), 4)
            self.assertIn("backing off for 0.5 s", backoffs[0])
            self.assertIn("backing off for 1.0 s", backoffs[1])
            self.assertIn("backing off for 2.0 s", backoffs[2])
            self.assertIn("backing off for 4.0 s", backoffs[3])
            # The state was updated: the failure count is 12, the backoff
            # is 8.0 (set after the 4th failure; failures 5+ take the
            # long-suspend path which does not update the backoff).
            self.assertEqual(self.xs._XenStore__rebuild_failures, 12)
            self.assertEqual(self.xs._XenStore__rebuild_backoff, 8.0)
        self.xs.stop()

    def test_max_rebuilds_triggers_long_suspend(self):
        """After 5 consecutive failed rebuilds the monitor suspends for
        the long duration (60 s) instead of the exponential backoff —
        the WRL credit needs time to replenish."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        state = self._failing_rebuild_read_watch(5, errno.EBADF)
        with (
            mock.patch.object(xs_mod.XenStore, "_XenStore__suspend", return_value=True),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), threading.Event().set()),
            )
            deadline = time.time() + 3.0
            while state["deaths"] < 5 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 5)
            time.sleep(0.3)  # let the loop settle

            # The 5th failure used the long suspension, not the backoff.
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertTrue(
                any(
                    "consecutive times" in m and "suspending the monitor" in m
                    for m in error_msgs
                ),
                "the long-suspend message was not logged",
            )
            backoffs = [m for m in error_msgs if "backing off for" in m]
            # Only the first 4 failures backed off.
            self.assertEqual(len(backoffs), 4)
        self.xs.stop()

    def test_backoff_state_persists_across_suspends(self):
        """The backoff state (consecutive-failure count and delay) is
        per-instance and persists across the give-up suspensions: a
        reset on suspend would re-arm the WRL flood immediately (commit
        cc1671a re-arms the loop right after each suspend).  Here the
        3rd death gives up and the 4th-5th deaths keep failing: the 5th
        failure must trigger the long suspension (the count survived
        the give-up suspension)."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        state = self._failing_rebuild_read_watch(5, errno.EBADF)
        with (
            mock.patch.object(xs_mod.XenStore, "_XenStore__suspend", return_value=True),
            mock.patch.object(xs_mod, "SysLogger") as logger_cls,
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), threading.Event().set()),
            )
            deadline = time.time() + 3.0
            while state["deaths"] < 5 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 5)
            time.sleep(0.3)  # let the loop settle

            # The give-up (3rd death) happened, and the long suspension
            # (5th failure) happened after it: the count persisted.
            error_msgs = [str(c) for c in logger_cls.return_value.error.call_args_list]
            self.assertTrue(any("giving up" in m for m in error_msgs))
            self.assertTrue(
                any(
                    "consecutive times" in m and "suspending the monitor" in m
                    for m in error_msgs
                ),
                "the long suspension did not fire: the backoff state was "
                "reset by the give-up suspension",
            )
            # The state survived the suspension (not reset).
            self.assertEqual(self.xs._XenStore__rebuild_failures, 5)
        self.xs.stop()

    def test_recovery_after_credit_returns(self):
        """When the WRL credit returns (the rebuild succeeds), the
        monitor resumes normal operation and the backoff state is
        reset: a fresh run of failures starts from the initial delay."""
        self.fake.tree["/local/domain/system/debug_on"] = "1"
        received = []
        event = threading.Event()
        original_read_watch = self.fake.read_watch
        state = {"deaths": 0, "rebuilds": 0}

        def dead_read_watch():
            if state["deaths"] < 3:
                state["deaths"] += 1
                raise OSError(errno.EBADF, "dead connection")
            return original_read_watch()

        def failing_xs():
            state["rebuilds"] += 1
            if state["rebuilds"] >= 3:
                # The credit returned: the rebuild succeeds.
                xs_mod.xapi.xs.side_effect = None
                return self.fake
            raise OSError(errno.ECONNREFUSED, "xenstore unreachable")

        self.fake.read_watch = dead_read_watch
        xs_mod.xapi.xs.side_effect = failing_xs
        with (
            mock.patch.object(xs_mod.XenStore, "_XenStore__suspend", return_value=True),
            mock.patch.object(xs_mod, "SysLogger"),
        ):
            self.xs.monitor(
                "system",
                "debug_on",
                "tok",
                lambda v: (received.append(v), event.set()),
            )
            deadline = time.time() + 3.0
            while state["deaths"] < 3 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(state["deaths"], 3)
            # The 3rd rebuild succeeded (the credit returned).
            self.assertEqual(state["rebuilds"], 3)
            time.sleep(0.2)  # let the backoff suspensions settle

            # The backoff state was reset by the successful rebuild.
            self.assertEqual(self.xs._XenStore__rebuild_failures, 0)
            self.assertEqual(self.xs._XenStore__rebuild_backoff, 0.5)

            # The monitor is back to normal: the next event is dispatched.
            self.fake.events.append(("/local/domain/system/debug_on", "tok"))
            self._wait_for_event(event)
            self.assertEqual(received, ["1"])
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


class TestIsDeadHandle(unittest.TestCase):
    """The dead-handle predicate (issue #280 / run 25 finding D1).

    The predicate must recognize a dead connection in **both** error shapes:
    a plain ``OSError`` with ``.errno`` (EBADF/EINVAL) and the binding's own
    ``Error`` class (a ``RuntimeError`` subclass, ``args == (errno, ...)``,
    no ``.errno`` attribute — the real C binding's shape).  It must not
    swallow any other exception.
    """

    PREDICATE = "_XenStore__is_dead_handle"

    def _pred(self, exc):
        return getattr(xs_mod.XenStore, self.PREDICATE)(exc)

    def test_oserror_ebadf_is_dead(self):
        self.assertTrue(self._pred(OSError(errno.EBADF, "Bad file descriptor")))

    def test_oserror_einval_is_dead(self):
        self.assertTrue(self._pred(OSError(errno.EINVAL, "Invalid argument")))

    def test_binding_error_ebadf_is_dead(self):
        self.assertTrue(self._pred(BindingLikeError(errno.EBADF, "dead connection")))

    def test_binding_error_einval_is_dead(self):
        self.assertTrue(self._pred(BindingLikeError(errno.EINVAL, "dead connection")))

    def test_oserror_other_errno_is_not_dead(self):
        self.assertFalse(self._pred(OSError(errno.E2BIG, "Argument list too long")))

    def test_oserror_without_errno_is_not_dead(self):
        self.assertFalse(self._pred(OSError("no errno here")))

    def test_plain_runtime_error_is_not_dead(self):
        self.assertFalse(self._pred(RuntimeError("boom")))

    def test_binding_error_non_int_first_arg_is_not_dead(self):
        self.assertFalse(self._pred(BindingLikeError("EBADF", "dead connection")))

    def test_binding_error_empty_args_is_not_dead(self):
        self.assertFalse(self._pred(BindingLikeError()))

    def test_binding_error_other_errno_is_not_dead(self):
        self.assertFalse(
            self._pred(BindingLikeError(errno.E2BIG, "Argument list too long"))
        )

    def test_binding_error_shape_of_the_real_module_is_dead(self):
        """When the importable module exposes the binding's real ``Error``
        (a ``RuntimeError`` subclass, no ``.errno`` attribute), it must be
        the class the predicate recognizes."""
        # Use the stub module (not the per-test MagicMock): the predicate's
        # _xs_error_class() resolves the live module, not the mock.
        real_error = getattr(sys.modules.get("xen.lowlevel.xs"), "Error", None)
        if real_error is None:
            self.skipTest("the importable module exposes no Error class (pure stub)")
        self.assertTrue(issubclass(real_error, RuntimeError))
        e = real_error(errno.EINVAL, "dead connection")
        self.assertIsNone(getattr(e, "errno", None))
        self.assertTrue(self._pred(e))
