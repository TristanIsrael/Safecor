"""XenStore

High-level, non-CLI access to the XenStore tree through the Xen Python
bindings (``xen.lowlevel.xs``, i.e. libxenstore).  It replaces the
``xenstore-read`` / ``xenstore-write`` / ``xenstore-ls`` subprocess calls:
no process is spawned and no ``doas`` grant is needed — the access rights
are the standard XenStore per-domain grants, set up by
``set-xenstore-permissions.sh`` (see the orchestrator component and ADR 0006).

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import errno
import time
from enum import Enum
from threading import Thread
from typing import Callable, Optional

import xen.lowlevel.xs as xapi

from . import SysLogger


def _xs_error_class():
    """The binding's own error class, or ``None`` when it is missing.

    The real C binding (``xen.lowlevel.xs.Error``) is a ``RuntimeError``
    subclass whose ``args`` are ``(errno, message)`` and which carries
    **no** ``.errno`` attribute (run 25 finding D1).  The emulator's
    fake mirrors the class shape, but a pure stub (dev machines,
    ``conftest.py``) may expose no error class at all; the predicate
    falls back to the ``OSError`` branch only in that case.

    Resolved through the live ``xapi`` module (not captured at import
    time) so that tests patching ``_xenstore.xapi`` are honored.  When
    ``xapi`` is a mock (unit tests), ``xapi.Error`` is an auto-generated
    child mock, not a type — in that case fall back to the real module
    from ``sys.modules``.
    """

    err = getattr(xapi, "Error", None)
    if isinstance(err, type):
        return err
    # The xapi module is mocked (unit tests): resolve the error class
    # from the real module in sys.modules.
    import sys

    mod = sys.modules.get("xen.lowlevel.xs")
    if mod is not None:
        err = getattr(mod, "Error", None)
        if isinstance(err, type):
            return err
    return None


class XsDomain(Enum):
    """Well-known XenStore domain aliases."""

    System = "system"
    SysUsb = "sys-usb"


class XsKey(Enum):
    """Well-known XenStore keys."""

    InputFocus = "input-focus"


class XenStore:
    """Reads, writes and watches nodes of the XenStore.

    Each instance opens its own XenStore connection (``xen.lowlevel.xs``)
    and keeps its own monitoring state: instances are independent, this
    class is **not** a singleton.

    The access rights follow the XenStore per-domain model: in Dom0 the
    whole tree is accessible; in a DomU, the domain sees its own subtree
    (``/local/domain/<own domid>``) plus whatever Dom0 grants on shared
    paths such as ``/local/domain/system`` (see
    ``set-xenstore-permissions.sh`` and ADR 0006).
    """

    #: Consecutive ``read_watch`` failures tolerated before the monitor
    #: thread gives up (the XenStore connection is considered dead).
    __READ_WATCH_MAX_FAILURES = 5
    #: Backoff (seconds) after a ``read_watch`` failure, before the watches
    #: are resynchronized and the loop retries.
    __READ_WATCH_BACKOFF = 0.5
    #: Sliding window (seconds) in which the deaths of the connection are
    #: counted before the monitor gives up and suspends itself.
    __DEATH_WINDOW = 60.0
    #: Connection deaths within the window that trigger a give-up.
    __DEATH_MAX = 3
    #: Seconds the monitor is suspended between a give-up and its re-arm
    #: (a fresh connection and a resynchronization of the watches).
    __DEATH_SUSPEND = 30.0
    #: Seconds the monitor is suspended after a run of consecutive failed
    #: rebuilds (the WRL credit is exhausted: xenstored ignores the
    #: domain's ring, every read fails and every rebuild is wasted —
    #: the loop must back off, issue #280 / WRL flood FS-1).
    __REBUILD_LONG_SUSPEND = 60.0
    #: Consecutive failed rebuilds tolerated before the long suspension
    #: (the backoff state is per-instance and persists across the
    #: give-up suspensions — a reset on suspend would re-arm the flood).
    __REBUILD_MAX_CONSECUTIVE = 5
    #: First delay (seconds) between two rebuild attempts: it doubles
    #: after every failed rebuild, capped at ``__REBUILD_BACKOFF_MAX``.
    __REBUILD_BACKOFF_START = 0.5
    #: Backoff factor between two rebuild attempts.
    __REBUILD_BACKOFF_FACTOR = 2.0
    #: Maximum delay (seconds) between two rebuild attempts.
    __REBUILD_BACKOFF_MAX = 30.0

    def __init__(self):
        self.__xs = xapi.xs()
        # Per-instance monitoring state (see monitor()):
        # token -> (callback, key_path, parent_path)
        self.__watches: dict = {}
        self.__monitoring_running = False
        self.__can_run = False
        # Give-up notification (see monitor's on_dead): invoked on the
        # reader thread when the monitor gives up — after a run of dead
        # connections (before the suspension) or when the loop ends
        # after a run of consecutive read_watch failures.
        self.__on_dead: Optional[Callable[[], None]] = None
        # Tokens whose latest error has already been reported at error
        # level: while a token is in this set, its subsequent errors are
        # logged at debug level at most (cleared on a successful dispatch).
        self.__tokens_in_error: set = set()
        # Rebuild backoff state (WRL flood FS-1): consecutive failed
        # rebuilds and the current delay between rebuild attempts.  The
        # state is per-instance and deliberately **not** reset by a
        # give-up suspension (commit cc1671a re-arms the loop right
        # after each suspend: a reset there would re-arm the flood
        # immediately).  It is reset only by a successful rebuild.
        self.__rebuild_failures = 0
        self.__rebuild_backoff = self.__REBUILD_BACKOFF_START

    def read(self, domain_name: str, key: str) -> Optional[str]:
        """Reads a key of a domain's XenStore subtree.

        The domain is resolved with ``__get_domain_id``: ``"system"``
        targets the shared system subtree (``/local/domain/system``), any
        other name is resolved through the domid cache
        (``/local/domain/system/domids/<name>``).

        Args:
            domain_name: The domain alias (see :class:`XsDomain`) or name
                (e.g. ``"sys-usb"``).
            key: The key path, relative to the domain subtree (e.g.
                ``"domids/sys-usb"`` or ``"name"``).

        Returns:
            The node value as a string, or ``None`` when the node does not
            exist, the domain cannot be resolved, or the node is not
            readable from the current domain (per-domain XenStore grants).
        """

        dom_id = self.__get_domain_id(domain_name)
        path = f"/local/domain/{dom_id}/{key}"
        return self.read_path(path)

    def read_path(self, key_path: str) -> Optional[str]:
        """Reads a XenStore node from an absolute path.

        Args:
            key_path: The absolute path of the node (e.g.
                ``"/local/domain/system/domids/sys-usb"``).

        Returns:
            The node value as a string, or ``None`` when the node does not
            exist (or is not readable from the current domain).
        """

        txn_id = self.__start_transaction()
        val = self.__xs.read(txn_id, f"{key_path}")
        self.__end_transaction(txn_id)

        if val is None:
            return None
        return val.decode()

    def read_children(self, key_path: str) -> list:
        """Lists the direct children of a XenStore node (equivalent of
        ``xenstore-ls <path>``).

        Args:
            key_path: The absolute path of the directory node (e.g.
                ``"/local/domain"``).

        Returns:
            The list of child names (strings), or an empty list when the
            node does not exist (or is not readable from the current
            domain).
        """

        txn_id = self.__start_transaction()
        children = self.__xs.ls(txn_id, f"{key_path}")
        self.__end_transaction(txn_id)

        if not children:
            return []
        # The binding may return str or bytes entries depending on the Xen
        # version; normalize to str.
        return [c.decode() if isinstance(c, bytes) else c for c in children]

    def write(self, domain_name: str, key: str, value: str) -> bool:
        """Writes a value in the XenStore.

        The domain is resolved with ``__get_domain_id`` (see :meth:`read`).

        Args:
            domain_name: The domain alias (see :class:`XsDomain`) or name.
            key: The key path, relative to the domain subtree.
            value: The value to store.

        Returns:
            ``True`` when the write was committed, ``False`` on failure
            (the error is logged in that case).
        """

        dom_id = self.__get_domain_id(domain_name)
        txn_id = self.__start_transaction()

        try:
            self.__xs.write(txn_id, f"/local/domain/{dom_id}/{key}", value)
            self.__end_transaction(txn_id, False)
            return True
        except Exception as e:
            self.__end_transaction(txn_id, True)
            SysLogger("XenStore").error(f"Could not write to the XenStore: {str(e)}")
            SysLogger("XenStore").error(
                f"domain_name={domain_name}, dom_id={dom_id}, key={key}, value={value}"
            )
            return False

    def monitor(
        self,
        domain_name: str,
        key: str,
        token: str,
        callback: Callable[[Optional[str]], None],
        on_dead: Optional[Callable[[], None]] = None,
    ) -> None:
        """Watches a key and invokes *callback* on every change.

        XenStore watches are attached to nodes, so the implementation keeps
        the watch alive across the node's whole lifetime:

        - the key exists → a watch is set on the key itself (value changes);
        - the key does not exist (yet) → a watch is set on its parent
          directory, which fires when the key is created;
        - on every event the watch is re-synchronized: the key exists →
          watch on the key; the key was deleted (a node's watch dies with
          the node) → back to the parent, so a re-creation is still caught.

        The callback receives the **current value** of the key (``str``) or
        ``None`` when the key does not exist at event time (a warning is
        logged, monitoring continues).  Note that a directory watch also
        fires when a *sibling* node changes, so the callback may be invoked
        with an unchanged value; callers that care must deduplicate.

        The callback runs in this instance's watch reader thread: keep it
        short and non-blocking.  Watch registration (``xs.watch``) may raise
        when the current domain lacks the tell permission on the node.

        The reader thread is fault-tolerant: a failing ``read_watch`` is
        logged with its error detail, the watches are resynchronized and the
        loop retries after a short backoff (it gives up only after a run of
        consecutive failures or on ``stop()``); a failing dispatch is logged
        once per token at error level and the watch of the token is
        resynchronized, so monitoring continues.

        The monitor also survives the death of its XenStore connection: a
        ``read_watch`` failure with EBADF or EINVAL (the XenStore process
        restarted, or the kernel channel was torn down — e.g. during the
        boot cascade of issue #280) rebuilds the connection in place (a
        fresh ``xs()`` handle, the watches resynchronized) and the loop
        continues.  When the connection dies 3 times within 60 s, the
        monitor gives up: *on_dead* (if given) is invoked once on the
        reader thread, the loop is suspended for 30 s and re-arms (fresh
        connection + resync); every following give-up repeats the cycle.
        A failing rebuild (the WRL credit is exhausted or the XenStore
        service is still down) backs off before the next attempt: the
        delay doubles after every failed rebuild (0.5 s, 1 s, 2 s, ...
        capped at 30 s) and after 5 consecutive failed rebuilds the
        loop is suspended for 60 s instead.  The backoff state persists
        across the give-up suspensions (a reset there would re-arm the
        WRL flood immediately, issue #280 / WRL flood FS-1) and is
        reset only by a successful rebuild or a successful ``read_watch``.
        Callers that
        own the registration can use *on_dead* to resynchronize their own
        state (and re-register on a fresh instance): the invocation runs
        on the reader thread and must be fast (flag-only).

        Args:
            domain_name: The domain alias (see :class:`XsDomain`) or name
                (see :meth:`read`).
            key: The key path, relative to the domain subtree.
            token: A unique token identifying this watch (used to dispatch
                events back to *callback*).
            callback: Invoked with the current key value (``str``) or
                ``None`` (key absent).
            on_dead: Invoked once on the reader thread when the monitor
                gives up (see above); ``None`` (the default) disables the
                notification.
        """

        key_path = f"/local/domain/{self.__get_domain_id(domain_name)}/{key}"
        parent_path = key_path.rsplit("/", 1)[0] or "/"
        self.__watches[token] = (callback, key_path, parent_path)
        if on_dead is not None:
            self.__on_dead = on_dead
        self.__sync_watches(token)

        if not self.__monitoring_running:
            self.__can_run = True
            Thread(target=self.__do_monitor, daemon=True).start()

    def monitor_domid(self, domain_name:str, token:str, callback: Callable[[Optional[int]], None]):
        key_path = f"/local/domain/system/domids/{domain_name}"
        parent_path = key_path.rsplit("/", 1)[0] or "/"
        self.__watches[token] = (callback, key_path, parent_path)
        self.__sync_watches(token)

        if not self.__monitoring_running:
            self.__can_run = True
            Thread(target=self.__do_monitor, daemon=True).start()

    def stop(self) -> None:
        """Stops the dispatch of monitoring callbacks.

        The reader thread is a daemon: it ends at the next watch event (it
        cannot be interrupted while blocked waiting for an event) or when
        the process exits.
        """

        self.__can_run = False

    def __do_monitor(self) -> None:
        """Watch reader loop (runs in this instance's own thread).

        Waits for XenStore watch events and dispatches each one to the
        registered callback with the current value of the watched key.
        A missing key is not an error: the callback is invoked with
        ``None`` and the monitoring continues.

        Failures are never silent: a failing ``read_watch`` is logged
        with its error detail, the watches are resynchronized and the
        loop retries after a short backoff (the thread gives up only
        after a run of consecutive failures or when ``stop()`` is
        called); a failing dispatch is logged once per token at error
        level (subsequent errors for the same token at debug level) and
        the watch of the token is resynchronized.  A give-up always
        notifies the ``on_dead`` callback (if any), so a caller that
        owns the registration can resynchronize its own state.

        A dead connection (a ``read_watch`` failure with EBADF or
        EINVAL) is recovered in place instead of being given up on
        (issue #280): a fresh ``xs()`` handle is opened and the watches
        are resynchronized on it.  When the connection dies 3 times
        within 60 s, the monitor gives up: the ``on_dead`` callback is
        invoked once, the loop is suspended for 30 s and re-arms (fresh
        connection + resync), repeated for every following give-up.
        A failing rebuild backs off exponentially between attempts and,
        after 5 consecutive failures, suspends the loop for 60 s
        instead (the backoff state persists across the give-up
        suspensions — see :meth:`monitor`).
        """

        self.__monitoring_running = True
        logger = SysLogger("XenStore")
        read_watch_failures = 0
        death_times: list[float] = []

        while self.__can_run:
            try:
                path, token = self.__xs.read_watch()
            except Exception as exc:
                if self.__is_dead_handle(exc):
                    # A dead connection: recover it in place (a give-up
                    # suspends the loop first).
                    read_watch_failures = 0
                    if not self.__recover_dead_handle(logger, exc, death_times):
                        break
                    continue
                read_watch_failures += 1
                if read_watch_failures >= self.__READ_WATCH_MAX_FAILURES:
                    logger.error(
                        f"XenStore read_watch failed {read_watch_failures} "
                        f"consecutive times (last error: {exc!r}); giving up "
                        f"on the monitor thread"
                    )
                    self.__notify_on_dead(logger)
                    break
                logger.error(
                    f"XenStore read_watch failed ({exc!r}); backing off and "
                    f"resynchronizing the watches"
                )
                if not self.__can_run:
                    # stop() was called while handling the failure.
                    break
                time.sleep(self.__READ_WATCH_BACKOFF)
                # Best effort: resynchronize every watch (each resync is
                # guarded, a failing one is logged, not fatal).
                self.__resync_all_watches()
                continue
            read_watch_failures = 0
            # A successful read_watch means the connection is alive and
            # the WRL credit is not exhausted: reset the rebuild backoff
            # (the consecutive-failure count and the delay).
            self.__rebuild_failures = 0
            self.__rebuild_backoff = self.__REBUILD_BACKOFF_START

            if not self.__can_run:
                # stop() was called while waiting: drop the event.
                break

            try:
                if token not in self.__watches:
                    continue
                callback, key_path, _parent_path = self.__watches[token]
                value = self.read_path(key_path)
                # Re-attach the watch to the right node (it may have died
                # with a deleted node).
                self.__sync_watches(token)
                if value is None:
                    logger.warn(f"No value found in XenStore for {key_path}")
                callback(value)
                # The token is healthy again: lift the error suppression.
                self.__tokens_in_error.discard(token)
            except Exception as exc:
                self.__log_token_error(
                    token, f"Monitoring error: {exc!r}; resynchronizing the watch"
                )
                # Best-effort resync of the watch of the failed token: a
                # failing resync is logged, not fatal.
                try:
                    self.__sync_watches(token)
                except Exception as sync_exc:
                    self.__log_token_error(
                        token, f"Resynchronizing the watch failed: {sync_exc!r}"
                    )

    @staticmethod
    def __is_dead_handle(exc: Exception) -> bool:
        """True when *exc* identifies a dead XenStore connection.

        A ``read_watch`` on a handle whose connection was lost (the
        XenStore process restarted, the kernel channel torn down) fails
        with EBADF or EINVAL; other errors (a transient E2BIG at boot,
        ...) go through the regular backoff path.

        The binding reports these errors in two shapes: as a ``RuntimeError``
        subclass, its own ``Error`` class (``args`` = ``(errno, message)``,
        no ``.errno`` attribute — run 25 finding D1) and, where it surfaces
        a plain ``OSError``, with a standard ``.errno``.  Both shapes are
        accepted; any other exception (a plain ``RuntimeError``, an
        ``OSError`` with another errno, an ``Error`` whose first argument
        is not one of the two errnos) is not a dead-handle signal.
        """

        dead_errnos = (errno.EBADF, errno.EINVAL)
        if isinstance(exc, OSError):
            return exc.errno in dead_errnos
        xs_error = _xs_error_class()
        if xs_error is not None and isinstance(exc, xs_error):
            # The binding sets the errno as the bare first argument
            # (``e.args == (errno_int, message, ...)``); require it to be
            # exactly one of the two errnos — anything else (a non-int or
            # empty ``args``) is not a dead-handle signal.
            return (
                len(exc.args) > 0
                and type(exc.args[0]) is int
                and exc.args[0] in dead_errnos
            )
        return False

    def __recover_dead_handle(
        self, logger: SysLogger, exc: Exception, death_times: list[float]
    ) -> bool:
        """Recovers from a dead connection (issue #280).

        The death is tracked in a sliding window: when 3 deaths fall
        within 60 s, the monitor gives up — the ``on_dead`` callback
        (if any) is invoked once, the loop is suspended for 30 s and the
        window is reset.  The connection is then rebuilt (a fresh
        ``xs()`` handle, the watches resynchronized).  A failing rebuild
        (the WRL credit is exhausted, or the XenStore service is still
        down) backs off before the next attempt: the delay doubles after
        every failed rebuild (0.5 s, 1 s, 2 s, ... capped at 30 s) and
        after 5 consecutive failed rebuilds the loop is suspended for
        60 s instead.  The backoff state is per-instance and persists
        across the give-up suspensions (a reset there would re-arm the
        WRL flood immediately — issue #280 / WRL flood FS-1); it is
        reset only by a successful rebuild.

        Args:
            logger: The instance's logger.
            exc: The ``read_watch`` error that identified the dead
                connection.
            death_times: The sliding window of death timestamps (pruned
                in place).

        Returns:
            True when the loop must continue, False when it must end
            (stop() during a suspension).
        """

        now = self.__now()
        logger.error(
            f"the XenStore connection is dead ({exc!r}); rebuilding it "
            f"and resynchronizing the watches"
        )
        death_times.append(now)
        cutoff = now - self.__DEATH_WINDOW
        death_times[:] = [t for t in death_times if t > cutoff]

        if len(death_times) >= self.__DEATH_MAX:
            logger.error(
                f"the XenStore connection died {len(death_times)} times in "
                f"{self.__DEATH_WINDOW:.0f} s; giving up, suspending the "
                f"monitor for {self.__DEATH_SUSPEND:.0f} s"
            )
            self.__notify_on_dead(logger)
            if not self.__suspend():
                return False
            # A re-arm starts a fresh death window.
            death_times.clear()

        if not self.__rebuild(logger):
            # The rebuild failed (the WRL credit is exhausted: xenstored
            # ignores the domain's ring, or the XenStore service is down).
            # Back off before the next attempt — the backoff state is
            # per-instance and persists across the give-up suspensions
            # (a reset on suspend would re-arm the flood immediately,
            # issue #280 / WRL flood FS-1):
            # - the delay doubles after every failed rebuild
            #   (0.5 s, 1 s, 2 s, ... capped at __REBUILD_BACKOFF_MAX);
            # - after __REBUILD_MAX_CONSECUTIVE consecutive failures the
            #   monitor suspends for __REBUILD_LONG_SUSPEND instead (the
            #   credit needs time to replenish);
            # - a successful rebuild resets the state.
            self.__rebuild_failures += 1
            if self.__rebuild_failures >= self.__REBUILD_MAX_CONSECUTIVE:
                logger.error(
                    f"the XenStore connection could not be rebuilt "
                    f"{self.__rebuild_failures} consecutive times; "
                    f"suspending the monitor for "
                    f"{self.__REBUILD_LONG_SUSPEND:.0f} s before retrying"
                )
                if not self.__suspend(self.__REBUILD_LONG_SUSPEND):
                    return False
            else:
                logger.error(
                    "the XenStore connection could not be rebuilt; "
                    f"backing off for {self.__rebuild_backoff:.1f} s "
                    f"before the next attempt"
                )
                if not self.__suspend(self.__rebuild_backoff):
                    return False
                self.__rebuild_backoff = min(
                    self.__rebuild_backoff * self.__REBUILD_BACKOFF_FACTOR,
                    self.__REBUILD_BACKOFF_MAX,
                )
        else:
            # The connection is usable again: the backoff state is reset
            # (a fresh run of failures starts from the initial delay).
            self.__rebuild_failures = 0
            self.__rebuild_backoff = self.__REBUILD_BACKOFF_START
        return True

    def __rebuild(self, logger: SysLogger) -> bool:
        """Opens a fresh XenStore connection and resynchronizes the watches.

        Runs on the reader thread: this instance's connection is owned
        by its reader (M-1), the caller of :meth:`monitor` never re-reads
        it after the reader thread started.  The dead handle is closed
        after the swap (best effort — SEC-106: it holds a socket fd).

        Args:
            logger: The instance's logger.

        Returns:
            True when the connection is usable, False when it could not
            be opened (the XenStore service is not there yet).
        """

        old = self.__xs
        try:
            self.__xs = xapi.xs()
        except Exception as exc:
            logger.error(f"opening the XenStore connection failed: {exc!r}")
            return False
        # Close the dead handle (best effort: a failing close must not
        # abort the recovery).
        try:
            old.close()
        except Exception:
            pass
        # Best effort: a failing resync is logged per token, not fatal.
        self.__resync_all_watches()
        return True

    def __suspend(self, duration: Optional[float] = None) -> bool:
        """Suspends the reader loop for *duration* seconds.

        Defaults to ``__DEATH_SUSPEND`` (the give-up suspension); the
        rebuild backoff passes its own delay (the exponential backoff
        delay or ``__REBUILD_LONG_SUSPEND``).

        The suspension is interrupted by ``stop()``: when it is called
        while the loop is suspended, the loop ends (no re-arm).

        Args:
            duration: The suspension length in seconds; ``None`` (the
                default) uses ``__DEATH_SUSPEND``.

        Returns:
            True when the loop must continue, False when ``stop()`` was
            called during the suspension.
        """

        remaining = self.__DEATH_SUSPEND if duration is None else duration
        while remaining > 0 and self.__can_run:
            time.sleep(min(0.5, remaining))
            remaining -= 0.5
        return self.__can_run

    def __notify_on_dead(self, logger: SysLogger) -> None:
        """Invokes the give-up callback (if any), guarded.

        The callback runs on the reader thread and must be fast
        (flag-only): a failure is logged, not fatal — the give-up
        proceeds either way.
        """

        if self.__on_dead is None:
            return
        try:
            self.__on_dead()
        except Exception as exc:
            logger.error(f"the monitor on_dead callback failed: {exc!r}")

    def __now(self) -> float:
        """The current time in seconds (isolated for the unit tests)."""

        return time.time()

    def __sync_watches(self, token: str) -> None:
        """(Re)attaches the watch of *token* to the right node.

        The key exists → watch on the key; the key is absent → watch on its
        parent directory (a XenStore watch cannot be set on a missing node,
        and a node's watch dies when the node is deleted).  Setting a watch
        with the same (path, token) pair is idempotent.

        A failing read or watch registration is reported with its error
        detail (error level once per token, then debug — see
        ``__log_token_error``) and re-raised: the caller decides whether to
        continue (the monitor loop guards every resynchronization call).
        """

        _callback, key_path, parent_path = self.__watches[token]
        try:
            if self.read_path(key_path) is not None:
                self.__xs.watch(key_path, token)
            else:
                self.__xs.watch(parent_path, token)
        except Exception as exc:
            self.__log_token_error(token, f"Reattaching the watch failed: {exc!r}")
            raise

    def __resync_all_watches(self) -> None:
        """Resynchronizes every registered watch (best effort).

        Each resynchronization is guarded: a failing one is logged (error
        level once per token, then debug) and the others still run.  Used
        after a ``read_watch`` failure, when the watch state on the
        connection may have been lost.
        """

        for token in list(self.__watches):
            try:
                self.__sync_watches(token)
            except Exception as exc:
                self.__log_token_error(
                    token, f"Resynchronizing the watch failed: {exc!r}"
                )

    def __log_token_error(self, token: str, message: str) -> None:
        """Logs an error about a monitored token (warn-once per token).

        The first error of a token is reported at error level; while the
        token stays in the error state, its subsequent errors are logged at
        debug level at most.  The state is cleared by a successful dispatch
        (see ``__do_monitor``), so a token that recovers and fails again is
        reported at error level again.
        """

        logger = SysLogger("XenStore")
        if token in self.__tokens_in_error:
            logger.debug(f"{message} (already reported for token {token!r})")
        else:
            self.__tokens_in_error.add(token)
            logger.error(f"{message} (token {token!r})")

    def __get_domain_id(self, domain_name: str) -> str:
        """Resolves a domain name to its XenStore path component.

        ``"system"`` maps to the shared system subtree.  Any other name is
        resolved through the domid cache at
        ``/local/domain/system/domids/<name>`` — the Dom0-maintained
        convenience cache, self-healed per ADR 0006 (the same source as the
        former ``System.get_domain_domid``).

        Args:
            domain_name: The domain name (e.g. ``"system"``, ``"sys-usb"``).

        Returns:
            The path component to use under ``/local/domain/`` (``"system"``
            or the domid as a string), or ``""`` when the domain is unknown:
            the resulting path is invalid and the operation fails
            gracefully (``None`` on read, ``False`` on write).
        """

        if domain_name == XsDomain.System.value:
            return XsDomain.System.value

        cached = self.read_path(f"/local/domain/system/domids/{domain_name}")
        return cached.strip() if cached else ""

    def __start_transaction(self) -> int:
        """Starts a transaction for reading or writing."""

        return self.__xs.transaction_start()

    def __end_transaction(self, transaction_id: int, abort: bool = False):
        """Ends a transaction after a read or a write."""

        return self.__xs.transaction_end(transaction_id, abort)
