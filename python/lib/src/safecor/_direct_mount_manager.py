"""Direct USB mount manager.

Manages the direct USB mount from sys-usb via vchan+sshfs in a DomU.

Event-driven (NFR-3): the manager keeps a persistent MQTT client for the
whole process life and reacts to the bus events instead of polling:

- a one-shot ``my_config`` query determines the mount mode of the domain,
- the ``safecor_direct_mount`` component state (published by the sys-usb
  controller) triggers the mount (``READY``) or the unmount (``OFF``),
- a watchdog thread blocked on the sshfs process catches its death and
  remounts,
- the ``DISK_STATE`` notifications (``system/disks/state``, published by
  sys-usb on every USB disk connect / disconnect) trigger an explicit
  remount: the vchan close of the killed sftp sessions is not propagated
  to the DomU, so the sshfs client hangs on a USB unplug instead of
  exiting, and the watchdog (which only reacts to the sshfs process
  death) would never remount,
- a XenStore watch on the SFTP channel node detects a channel identity
  change (sys-usb restart: the channel is deleted and recreated with a
  new domid / ring ref / event channel) and kills the sshfs session so
  the watchdog remounts against the new channel (issue #275). The watch
  callback is flag-only (no XenStore read on the watch thread): the
  worker re-reads the channel snapshot on its wake and decides (M-1:
  one XenStore instance per thread).

``/media/usb`` is mounted proactively at the end of the domain startup and
kept permanent, whether or not a USB disk is connected (the sshfs mount of
sys-usb's /media/usb directory succeeds even when empty).

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import os
import queue
import signal
import subprocess
import sys
import threading
import time

from . import (
    Api,
    ComponentsHelper,
    ComponentState,
    Constants,
    DiskState,
    Logger,
    MountMode,
    MqttFactory,
    SysLogger,
    System,
    Topics,
)

try:
    from . import XenStore
except ImportError:
    XenStore = None
    print("DirectMountManager cannot use XenStore")

VCHAN_SFTP_SCRIPT_PATH = "/usr/local/bin/vchan-sftp"
MY_CONFIG_QUERY_TIMEOUT = 10  # seconds

# The XenStore token of the SFTP channel watch (one watch per instance).
CHANNEL_WATCH_TOKEN = "direct-mount-sftp-channel"
# Peer domain of the SFTP channel (the SFTP server of sys-usb).
CHANNEL_PEER = "sys-usb"

# Debounce window (seconds) of the DISK_STATE events per state type: a
# multi-partition disk publishes one notification per partition, and the
# remount is one per disk event, not per notification.
DISK_STATE_DEBOUNCE_WINDOW = 1.0


def channel_identity_action(
    identity: tuple[int | None, str | None, str | None] | None, snapshot: dict
) -> str:
    """Decides the action for a change of the SFTP channel identity.

    Pure function over the identity captured at mount time and the current
    XenStore snapshot of the channel node — unit-testable without any I/O
    (issue #275: a restarted sys-usb channel invalidates the live sshfs
    session, which is pinned to the old ring).

    The peer domid is the primary discriminator: when sys-usb restarts,
    Dom0 restarts its SFTP channel against the new domid, and the channel
    node is deleted and recreated. The ring ref / event channel
    discriminate a channel recreation against the same domid (the Dom0
    supervisor re-pin path).

    Args:
        identity: The identity of the live mount, as captured after a
            successful mount: (peer domid, ring ref, event channel), with
            ``None`` components for a value not readable at capture time.
            ``None`` (not a tuple) means no identity was captured yet: the
            mount is the reference and nothing can invalidate it.
        snapshot: The current state of the channel node:
            ``domid`` — the peer domid from the Dom0 cache (or None),
            ``present`` — whether the sftp node has children,
            ``ring`` / ``event`` — the channel's ring ref / event channel
            (or None when absent), ``parent_present`` — whether the
            per-domain vchan parent node still exists.

    Returns:
        ``"same"`` — the identity is unchanged (or no reference identity
        yet): the mount stays. ``"wait"`` — the channel node is absent but
        the peer domid is unchanged: transient (a live restart of the
        channel), the mount may keep working, wait for the node to come
        back. ``"kill"`` — the identity changed (new domid, or new ring
        ref / event channel against a known domid): the sshfs session is
        pinned to the old channel, kill its process group so the watchdog
        remounts against the new channel.
    """
    if identity is None:
        return "same"
    captured_domid, captured_ring, captured_event = identity
    domid = snapshot.get("domid")
    present = snapshot.get("present", False)
    ring = snapshot.get("ring")
    event = snapshot.get("event")

    # The peer domid is the primary discriminator.
    if domid is not None and captured_domid is not None and domid != captured_domid:
        return "kill"
    if present:
        if (ring, event) != (captured_ring, captured_event):
            return "kill"
        return "same"
    # Channel node absent with an unchanged domid: transient, wait.
    return "wait"


class DirectMountManager:
    """Manages the direct USB mount from sys-usb via vchan+sshfs.

    This class runs in its own process (started by openrc). It keeps a
    persistent MQTT client for the whole process life and reacts to the
    events of the bus (NFR-3, no polling):

    - a one-shot ``my_config`` query determines the mount mode of the
      domain (a :class:`MountMode`),
    - the ``safecor_direct_mount`` component state (published by the
      sys-usb controller) triggers the mount (``READY``) or the unmount
      (``OFF``),
    - a watchdog thread blocked on the sshfs process catches its death
      and remounts,
    - the ``DISK_STATE`` notifications (``system/disks/state``, published
      by sys-usb on every USB disk connect / disconnect) trigger an
      explicit remount of the sshfs session: the vchan close of the
      killed sftp sessions is not propagated to the DomU, so sshfs hangs
      on a USB unplug instead of exiting, and the watchdog (which only
      reacts to the sshfs process death) would never remount.

    Product applications should use `System.is_usb_mountpoint_ready()` and
    `System.on_usb_mountpoint_ready(callback)` to check or wait for the
    mount to become available, rather than interacting with this class
    directly.

    .. seealso::
        :class:`System` - For mount point status queries
    """

    def __init__(self):
        self.__mounted = False
        self.__sshfs_process: subprocess.Popen | None = None
        self.__mount_mode: MountMode | None = None
        self.__component_state = ComponentState.UNKNOWN
        self.__disabled = False
        self.__running = False
        self.__requery_done = False

        # SFTP channel identity monitoring (issue #275): the channel node
        # /local/domain/system/vchan/<self>/sftp is deleted and recreated
        # (new domid / ring ref / event channel) when sys-usb restarts,
        # which invalidates the live sshfs session. The identity captured
        # after a successful mount is the reference: on a change the
        # sshfs process group is killed and the watchdog remounts.
        self.__channel_identity: tuple[int | None, str | None, str | None] | None = None
        self.__identity_change_requested = False
        self.__channel_monitor_active = False
        # M-1: one XenStore instance per thread — self.__xs is only read
        # from the worker thread; self.__xs_monitor runs the watch (and
        # its flag-only callback) on the dedicated reader thread and is
        # never re-read by the worker after the reader thread started
        # (stop() is flag-only, see _xenstore.py).
        self.__xs: "XenStore | None" = None
        self.__xs_monitor: "XenStore | None" = None

        # DISK_STATE handling: the per-type debounce (a multi-partition
        # disk publishes one notification per partition: one remount per
        # disk event, not per notification) and the thread-safe queue of
        # the pending disk events, drained sequentially by the worker.
        self.__last_disk_event_type: str | None = None
        self.__last_disk_event_time = 0.0
        self.__pending_disk_events: "queue.Queue[str]" = queue.Queue()

        # Serializes the mount / unmount / remount operations: the worker
        # (DISK_STATE remounts) and the watchdog (death remounts) run on
        # separate threads and must not interleave.
        self.__mount_lock = threading.Lock()

        self.__api = Api()
        self.__components = ComponentsHelper()
        self.__work_event = threading.Event()
        self.__my_config_event = threading.Event()

    def __log(self, level: str, message: str) -> None:
        """Logs a message and mirrors it on standard error.

        The openrc instance (``direct-mount``) redirects its output to
        ``/dev/null`` by default, and the MQTT log messages of this
        standalone process can be lost (short-lived client). The mirror on
        standard error is what makes a manually started process report its
        diagnostics on the domain console.
        """
        getattr(Logger(), level)(message)
        print(f"direct-mount: {message}", file=sys.stderr)

    def is_mounted(self) -> bool:
        """Returns True if the direct mount is active."""
        return self.__mounted

    def get_mount_point(self) -> str:
        """Returns the mount point path."""
        return Constants.USB_MOUNT_POINT

    def run(self) -> None:
        """Entry point for running as a standalone process.

        Keeps the MQTT client and the worker alive until a termination
        signal is received, or until the domain turns out to be not
        direct_mount (clean exit).
        """
        signal.signal(signal.SIGTERM, self.__handle_signal)
        signal.signal(signal.SIGINT, self.__handle_signal)

        self.__running = True
        self.__api.add_ready_callback(self.__on_ready)
        self.__api.add_message_callback(self.__on_message)
        self.__api.start(MqttFactory.create_mqtt_client_domu("direct-mount-manager"))

        threading.Thread(
            target=self.__worker_loop, name="dm-worker", daemon=True
        ).start()

        while self.__running:
            time.sleep(1)

    def stop(self) -> None:
        """Unmounts and cleans up the direct mount."""
        self.__running = False
        self.__stop_channel_monitor()
        self.__unmount_mount()
        self.__log("info", "unmounted")

        try:
            self.__api.stop()
        except Exception:
            pass

        # Wake the worker so it can exit
        self.__work_event.set()

    def __handle_signal(self, signum, frame):
        """Handle SIGTERM/SIGINT: stop the mount and exit."""
        self.__log("info", "received termination signal")
        self.stop()
        sys.exit(0)

    ####
    # MQTT callbacks (fast, NFR-1): state updates only, the mount work is
    # delegated to the worker thread
    #
    def __on_ready(self) -> None:
        """Ready callback: one-shot fetch of the current state.

        Subscribes to the topics of interest and issues the two
        one-shot requests allowed at subscribe time (NFR-3): the
        my_config query (the mount mode) and the discover_components
        request (the component states, covers the subscribe-after-publish
        race). The DISK_STATE topic is a broadcast notification (no
        request): it triggers the explicit remount on USB disk connect /
        disconnect (the sshfs client hangs on a USB unplug — the vchan
        close is not propagated — so the watchdog alone never remounts).
        """
        self.__api.subscribe(f"{Topics.MY_CONFIG}/response")
        self.__api.subscribe(f"{Topics.DISCOVER_COMPONENTS}/response")
        self.__api.subscribe(Topics.DISK_STATE)
        self.__api.discover_components()
        if self.__mount_mode is None and not self.__disabled:
            self.__query_my_config()

    def __on_message(self, topic: str, payload: dict) -> None:
        """Message callback: routes the bus events (state updates only)."""
        if topic == f"{Topics.MY_CONFIG}/response":
            self.__on_my_config_response(payload)
            return

        if topic == f"{Topics.DISCOVER_COMPONENTS}/response":
            self.__on_components_response(payload)
            return

        if topic == Topics.DISK_STATE:
            self.__on_disk_state(payload)
            return

    def __on_disk_state(self, payload: dict) -> None:
        """DISK_STATE notification: debounces and enqueues the disk event.

        Runs in the MQTT callback thread: state-only (NFR-1) — the remount
        itself is done by the worker on its wake.

        For physical USB disks only the ``connected`` / ``disconnected``
        states are published (``mounted`` / ``unmounted`` are
        archive-file-mount only, ``unknown`` is never a trigger): they are
        the only ones enqueued. The debounce is per state type with a
        DISK_STATE_DEBOUNCE_WINDOW window: a multi-partition disk
        publishes one notification per partition, so the same type
        repeated within the window collapses to a single remount, while a
        different type (a connect followed by a disconnect, or vice
        versa) is never debounced — the events are distinct disk
        transitions and each gets its own sequential remount.
        """
        state = payload.get("state")
        if state not in (
            DiskState.CONNECTED.value,
            DiskState.DISCONNECTED.value,
        ):
            return

        now = time.monotonic()
        if (
            state == self.__last_disk_event_type
            and (now - self.__last_disk_event_time) < DISK_STATE_DEBOUNCE_WINDOW
        ):
            return

        self.__last_disk_event_type = state
        self.__last_disk_event_time = now
        self.__pending_disk_events.put(state)
        self.__work_event.set()

    def __on_my_config_response(self, payload: dict) -> None:
        mode = self.__parse_mount_mode(payload)
        if mode is None:
            # The my_config response topic is shared by all the requesters
            # of the bus: a response for another domain is not ours.
            return

        self.__my_config_event.set()

        if mode is False:
            self.__disabled = True
            self.__work_event.set()
            return

        self.__mount_mode = mode
        self.__log("info", f"direct_mount enabled (mode={mode.value})")
        self.__work_event.set()

    def __on_components_response(self, payload: dict) -> None:
        self.__components.update(payload.get("components", []))
        state = self.__components.get_state(Constants.SAFECOR_DIRECT_MOUNT)

        if state != self.__component_state:
            self.__component_state = state

            # The component is the single synchronization point (NFR-3):
            # READY means the SFTP channels are up. If the my_config query
            # got no definitive answer yet, issue one event-triggered
            # one-shot re-query (bounded, not a retry loop).
            if (
                state == ComponentState.READY
                and self.__mount_mode is None
                and not self.__disabled
                and not self.__requery_done
            ):
                self.__requery_done = True
                self.__log(
                    "info",
                    "the safecor_direct_mount component is ready, "
                    "re-querying the direct mount configuration",
                )
                self.__query_my_config()

        self.__work_event.set()

    def __query_my_config(self) -> None:
        """Issues the one-shot my_config query (the mount mode of the domain).

        A dedicated watcher thread logs a one-shot warning if no
        definitive answer arrives within MY_CONFIG_QUERY_TIMEOUT (the
        bounded wait runs outside of the MQTT callbacks, NFR-1).
        """
        self.__my_config_event.clear()
        self.__api.publish(
            f"{Topics.MY_CONFIG}/request", {"domain_name": System.domain_name()}
        )
        threading.Thread(
            target=self.__watch_my_config, name="dm-my-config", daemon=True
        ).start()

    def __watch_my_config(self) -> None:
        """One-shot watcher: warns if the my_config query got no answer."""
        if not self.__my_config_event.wait(timeout=MY_CONFIG_QUERY_TIMEOUT):
            if self.__mount_mode is None and not self.__disabled:
                self.__log(
                    "warning",
                    "no my_config answer within "
                    f"{MY_CONFIG_QUERY_TIMEOUT} s, waiting for the "
                    "safecor_direct_mount component to be ready",
                )

    def __parse_mount_mode(self, payload: dict) -> MountMode | bool | None:
        """Extracts this domain's direct_mount mode from a my_config payload.

        Returns:
            The MountMode if the domain is enabled, False if the domain is
            present but not enabled, None if the domain is not in the
            payload (a response for another domain: no definitive answer).
        """
        domain_name = System.domain_name()
        for d in payload.get("domains", []):
            if d.get("name") != domain_name:
                continue
            dm = d.get("direct_mount")
            if not dm:
                return False
            raw_mode = dm.get("mode") if isinstance(dm, dict) else None
            if raw_mode == MountMode.RO.value:
                return MountMode.RO
            if raw_mode == MountMode.RW.value:
                return MountMode.RW
            self.__log("warning", f"invalid direct_mount mode {raw_mode!r}, using 'rw'")
            return MountMode.RW
        return None

    ####
    # The worker thread: the mount work, woken by the bus events
    #
    def __worker_loop(self) -> None:
        while self.__running:
            self.__work_event.wait(timeout=1.0)
            self.__work_event.clear()
            try:
                if self.__identity_change_requested:
                    # The SFTP channel changed (sys-usb restart, issue
                    # #275): the worker re-reads the channel snapshot and
                    # kills the sshfs session when the identity changed;
                    # the watchdog (blocked on the sshfs process) drives
                    # the remount against the new channel on its next
                    # wake.
                    self.__handle_identity_change()
                    continue
                self.__ensure_channel_monitor()
                self.__do_work()
            except Exception as e:
                self.__log("error", f"the direct mount worker failed: {e}")

    def __do_work(self) -> None:
        """The mount decision, from the current (event-updated) state."""
        if not self.__running:
            return

        if self.__disabled:
            self.__log("info", "direct_mount is not enabled for this domain, exiting")
            self.stop()
            return

        state = self.__component_state

        if state == ComponentState.OFF:
            if self.__mounted or self.__sshfs_process is not None:
                self.__log("info", "the direct mount component is OFF, unmounting")
                self.__unmount_mount()
            # No mount to refresh while the component is OFF: drop the
            # pending DISK_STATE events (a disk event while OFF is
            # meaningless, and the mount is re-created from scratch on
            # READY).
            self.__clear_pending_disk_events()
            return

        # The DISK_STATE events are processed sequentially, in order:
        # each one remounts the live session (the vchan close of the
        # killed sftp sessions is not propagated to the DomU, so the
        # hung sshfs must be killed and restarted explicitly).
        self.__process_disk_events()

        if state == ComponentState.READY and self.__mount_mode is not None:
            if self.__mount_if_not_mounted():
                self.__log(
                    "info",
                    f"{Constants.USB_MOUNT_POINT} mounted "
                    f"(mode={self.__mount_mode.value})",
                )
                self.__capture_channel_identity()
                self.__start_watchdog()

    def __clear_pending_disk_events(self) -> None:
        """Drops the pending DISK_STATE events (the component is OFF:
        there is no mount to refresh)."""
        while not self.__pending_disk_events.empty():
            try:
                self.__pending_disk_events.get_nowait()
            except queue.Empty:
                break

    def __process_disk_events(self) -> None:
        """Drains the pending DISK_STATE events, sequentially, in order.

        Runs on the worker thread. Each event remounts the live sshfs
        session (kill + restart: the hung sshfs of a USB unplug does not
        exit on its own, so the watchdog alone never reacts). An event
        with no live mount is dropped (nothing to refresh): the mount is
        created from scratch by the READY branch below.
        """
        while not self.__pending_disk_events.empty():
            try:
                event = self.__pending_disk_events.get_nowait()
            except queue.Empty:
                break
            if not self.__mounted:
                continue
            self.__log(
                "info",
                f"disk {event}: remounting {Constants.USB_MOUNT_POINT} "
                "to refresh the sshfs session",
            )
            self.__remount()

    def __mount_if_not_mounted(self) -> bool:
        """Mounts the USB folder if not already mounted (atomic under the
        mount lock).

        The "check-not-mounted + mount + set __mounted" sequence must be
        atomic with respect to the watchdog's __remount: without the lock,
        the worker could see __mounted == False (the watchdog set it before
        its re-mount) and start a second sshfs on the already-mounted point
        (FUSE EBUSY), whose failure path would wipe __sshfs_process and
        break the watchdog's identity guard.

        Returns True when this call actually mounted (the caller logs,
        captures the channel identity and starts the watchdog); False when
        the mount was already in place (the watchdog's remount did it) or
        the mount failed.
        """
        with self.__mount_lock:
            if self.__mounted:
                return False
            self.__log(
                "info",
                f"attempting to mount {Constants.USB_MOUNT_POINT} via sshfs",
            )
            if self.__generate_vchan_script() and self.__mount_locked():
                self.__mounted = True
                return True
            return False

    def __start_watchdog(self) -> None:
        """The watchdog thread: blocked on the sshfs process (an event)."""
        threading.Thread(
            target=self.__watchdog, name="dm-watchdog", daemon=True
        ).start()

    def __watchdog(self) -> None:
        proc = self.__sshfs_process
        if proc is None:
            return
        proc.wait()
        if not self.__running or self.__disabled:
            return
        if self.__component_state == ComponentState.OFF:
            return
        # Double-remount coordination: the worker's DISK_STATE remount
        # (and the identity-change kill) also ends this process. If the
        # process this watchdog was blocked on is no longer the current
        # one, the worker already replaced it — do not remount a second
        # time. Only a death for another reason (a session loss the
        # worker did not cause) remounts here.
        if self.__sshfs_process is not proc:
            return
        self.__log("warning", "the sshfs process terminated, remounting")
        self.__remount()

    def __remount(self) -> None:
        """Unmounts the current mount and remounts it (the single
        unmount+mount sequence).

        Runs on the worker thread (the DISK_STATE events) or on the
        watchdog thread (a sshfs death); the mount lock serializes the
        two callers.

        Unmount any residual mount before the remount: sshfs unmounts
        itself on a clean exit, but a killed sshfs (an operator
        intervention, or any future kill path) leaves the FUSE mount in
        place, and the remount would stack on it (issue #280: with no
        in-place reconnect, every session loss is a process death that
        funnels through this watchdog). Best-effort and fast when the
        mount is already gone.
        """
        with self.__mount_lock:
            self.__unmount_mount_locked()
            self.__mounted = False
            self.__work_event.set()
            if self.__generate_vchan_script() and self.__mount_locked():
                self.__mounted = True
                self.__log(
                    "info",
                    f"{Constants.USB_MOUNT_POINT} remounted "
                    f"(mode={self.__mount_mode.value})",
                )
                self.__capture_channel_identity()
                self.__start_watchdog()

    ####
    # SFTP channel identity monitoring (issue #275)
    #
    def __ensure_channel_monitor(self) -> None:
        """Registers (or re-registers) the XenStore watch of the SFTP channel.

        Deferred registration (issue #275): at mount time the channel node
        may not exist yet, and the XenStore class drops a watch whose
        parent node is missing — so this check runs on every worker wake
        (1 s period) until the registration succeeds. The watch runs on a
        dedicated XenStore instance (M-1: one instance per thread — the
        worker never re-reads it after the reader thread started); when
        the parent node vanishes while a watch is active the class may
        have dropped the watch: the instance is discarded and a fresh one
        is registered on the next wake. Only active while the mount is
        alive: only a live mount has an identity to protect.
        """
        if XenStore is None or not self.__mounted:
            return
        if self.__xs is None:
            try:
                self.__xs = XenStore()
            except Exception:
                return
        own = System.domain_name()
        parent = f"/local/domain/system/vchan/{own}"
        try:
            parent_present = self.__xs.read_path(parent) is not None
        except Exception:
            # XenStore is not available at this moment: keep the mount,
            # retry on the next wake.
            return
        try:
            if not self.__channel_monitor_active:
                if not parent_present or "sftp" not in self.__xs.read_children(parent):
                    # The channel node (or its parent) is not there yet
                    # (sys-usb not up, or its channel being recreated):
                    # retry on the next wake — a watch on a missing
                    # subtree is dropped.
                    return
                if self.__xs_monitor is not None:
                    # A stale monitor instance (a previous registration
                    # failed, or the callback safety net reset the
                    # monitor): discard it so the re-registration starts
                    # a fresh instance and reader thread (M-1).
                    self.__discard_channel_monitor()
                self.__xs_monitor = XenStore()
                self.__xs_monitor.monitor(
                    "system",
                    f"vchan/{own}/sftp",
                    CHANNEL_WATCH_TOKEN,
                    self.__on_channel_event,
                )
                self.__channel_monitor_active = True
            elif not parent_present:
                # The watched parent node is gone: the class may have
                # dropped the watch — discard the monitor instance and
                # re-register a fresh one on the next wake.
                self.__discard_channel_monitor()
                return
        except Exception:
            # The registration failed (a transient XenStore error, or a
            # half-started monitor instance): discard the monitor
            # instance so the next wake starts fresh, and keep the mount
            # — the registration is retried on the next wake.
            self.__discard_channel_monitor()
            return
        if self.__channel_identity is None:
            self.__capture_channel_identity()

    def __discard_channel_monitor(self) -> None:
        """Discards the XenStore instance running the channel watch.

        Runs on the worker thread when the monitor must be re-registered
        (the watched parent node vanished, a registration failed, or the
        callback safety net reset it — M-1): ``stop()`` is flag-only (no
        XenStore read on the caller thread) so it is safe to call while
        the reader thread may still be winding down. The instance is not
        re-used: the next registration starts a fresh instance and a
        fresh reader thread.
        """
        if self.__xs_monitor is not None:
            try:
                self.__xs_monitor.stop()
            except Exception:
                pass
            self.__xs_monitor = None
        self.__channel_monitor_active = False

    def __on_channel_event(self, value: str | None) -> None:
        """XenStore watch callback of the SFTP channel node.

        Runs in the XenStore watch reader thread: keep it short (NFR-1)
        and flag-only (M-1: no XenStore read on the watch thread) — the
        worker re-reads the channel snapshot on its wake and decides with
        the pure ``channel_identity_action``. ``value`` is ignored: the
        snapshot re-read on the worker is authoritative (the event may be
        a sibling change with an unchanged value).
        """
        try:
            self.__identity_change_requested = True
            self.__work_event.set()
        except Exception:
            # Safety net (m-2): the callback must never kill the reader
            # thread. Disable the monitor so the worker re-registers a
            # fresh instance on its next wake.
            self.__channel_monitor_active = False
            SysLogger("DirectMountManager").warning(
                "the SFTP channel watch callback failed, the monitor is disabled"
            )

    def __handle_identity_change(self) -> None:
        """Re-reads the SFTP channel snapshot after a change notification.

        Runs on the worker thread (M-1: the watch callback only sets the
        flag, no XenStore read on the watch thread). The decision uses
        the pure ``channel_identity_action`` over the identity captured
        at mount time and the fresh snapshot; only a ``"kill"`` takes
        down the sshfs session — the watchdog remounts it against the new
        channel.
        """
        self.__identity_change_requested = False
        if not self.__mounted or self.__channel_identity is None or self.__xs is None:
            return
        snapshot = self.__read_channel_snapshot()
        if snapshot is None:
            return
        if channel_identity_action(self.__channel_identity, snapshot) == "kill":
            self.__kill_sshfs_for_identity_change()

    def __read_channel_snapshot(self) -> dict | None:
        """The current state of the SFTP channel node (worker thread).

        ``None`` when the read fails (a transient XenStore error): the
        mount keeps, the next event (or the periodic wake) retries.
        """
        if self.__xs is None:
            return None
        own = System.domain_name()
        sftp = f"/local/domain/system/vchan/{own}/sftp"
        parent = f"/local/domain/system/vchan/{own}"
        try:
            return {
                "domid": self.__read_peer_domid(),
                "present": bool(self.__xs.read_children(sftp)),
                "ring": self.__xs.read_path(f"{sftp}/ring-ref"),
                "event": self.__xs.read_path(f"{sftp}/event-channel"),
                "parent_present": bool(self.__xs.read_children(parent)),
            }
        except Exception:
            return None

    def __read_peer_domid(self) -> int | None:
        """The peer (sys-usb) domid from the Dom0 convenience cache.

        ``None`` when XenStore is unavailable or the cache entry is absent
        (the domain may be mid-restart).
        """
        if self.__xs is None:
            return None
        try:
            raw = self.__xs.read("system", f"domids/{CHANNEL_PEER}")
        except Exception:
            return None
        if raw:
            try:
                return int(raw.strip())
            except ValueError:
                return None
        return None

    def __capture_channel_identity(self) -> None:
        """Captures the SFTP channel identity of the live mount.

        The identity (peer domid, ring ref, event channel) is the
        reference for the change detection (``channel_identity_action``).
        A capture failure (the node is not there yet, XenStore error)
        keeps the previous identity — conservative: no kill on a
        transient read error — and ``__ensure_channel_monitor`` retries
        until the first identity is captured.
        """
        if self.__xs is None:
            return
        own = System.domain_name()
        sftp = f"/local/domain/system/vchan/{own}/sftp"
        try:
            ring = self.__xs.read_path(f"{sftp}/ring-ref")
            event = self.__xs.read_path(f"{sftp}/event-channel")
        except Exception:
            return
        if ring is None or event is None:
            return
        self.__channel_identity = (self.__read_peer_domid(), ring, event)

    def __kill_sshfs_for_identity_change(self) -> None:
        """Kills the sshfs session group after a channel identity change.

        The sshfs process was started in its own session
        (``start_new_session=True``): a single SIGKILL to the whole
        process group takes down sshfs and the vchan-socket-proxy child
        with it (decisive, no SIGTERM escalation — the processes are
        stateless, there is nothing to flush) — the session is pinned to
        the old channel, so an in-place reconnect is impossible. The
        mount is unmounted and cleared: the watchdog (blocked on the
        sshfs process) and/or the next worker wake remount it against
        the new channel.
        """
        # The process-group kill is fast (SIGKILL, no bounded wait), so
        # the whole kill + state mutation runs under the mount lock: it
        # must not interleave with the watchdog's __remount, which
        # reads/writes the same fields.
        #
        # NOTE: ``self.__sshfs_process`` is intentionally NOT set to None
        # here. The watchdog (blocked on ``proc.wait()``) uses the check
        # ``self.__sshfs_process is not proc`` to detect that the worker
        # already replaced the process (double-remount coordination). If
        # we set it to None, the watchdog would see the process "changed"
        # and return without remounting; the worker would still remount
        # on its next periodic wake (~1 s), but keeping the handle gives
        # an immediate watchdog remount and avoids a redundant worker
        # attempt.
        with self.__mount_lock:
            proc = self.__sshfs_process
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass  # Already gone: proceed to the unmount cleanup.
            self.__unmount()
            self.__mounted = False
        self.__log(
            "warning",
            "sshfs session killed after a channel identity change, remounting",
        )

    def __stop_channel_monitor(self) -> None:
        """Stops the XenStore connections of the channel monitoring
        (best-effort).

        Runs from the worker thread (the disabled-domain path) or the main
        thread (the signal handler): ``stop()`` is flag-only (no XenStore
        read on the caller thread) so it is safe while the monitor reader
        thread may still be running (M-1).
        """
        self.__channel_monitor_active = False
        self.__identity_change_requested = False
        for xs in (self.__xs, self.__xs_monitor):
            if xs is not None:
                try:
                    xs.stop()
                except Exception:
                    pass
        self.__xs = None
        self.__xs_monitor = None

    ####
    # Mount mechanics
    #
    def __unmount_mount(self) -> None:
        """Terminates sshfs and unmounts the mount point.

        Acquires the mount lock: the worker (the DISK_STATE remounts and
        the OFF unmount) and the watchdog (the death remounts) must not
        interleave a mount / unmount operation.
        """
        with self.__mount_lock:
            self.__unmount_mount_locked()

    def __unmount_mount_locked(self) -> None:
        """The unmount body (the caller holds the mount lock).

        Kills the sshfs session group with a single SIGKILL (decisive,
        no SIGTERM escalation): sshfs is started in its own session
        (``start_new_session=True``), so the process group is exactly
        the session tree — sshfs and its ``vchan-socket-proxy`` child
        (issue #279: a kill of the sshfs PID alone orphaned the proxy,
        which kept holding the single-connection vchan channel and
        blocked every subsequent remount). The kill is fast (no bounded
        wait), so it stays under the mount lock. This path covers the
        unmount, the remount and the service stop (initd SIGTERM →
        ``stop()`` → ``__unmount_mount()``).

        A SIGKILLed sshfs cannot unmount itself, so ``__unmount``
        handles the dead-but-mounted FUSE mount (lazy fallback).
        """
        proc = self.__sshfs_process
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                # The session is already gone (a race with the watchdog
                # or an operator kill): proceed to the unmount cleanup.
                pass
        self.__sshfs_process = None

        self.__unmount()
        self.__mounted = False

    def __sshfs_opts(self) -> str:
        """The sshfs options of the direct mount.

        No ``reconnect`` (issue #280): the SFTP session's lifetime is tied
        to the sshfs process's lifetime. A session loss (the sys-usb mdev
        hook kills the server-side sessions on every USB event, or the
        channel drops) breaks the transport, sshfs exits, and the watchdog
        remounts against a fresh session. The in-process ``reconnect``
        option proved worse than the break: on a USB replug the channel
        identity is unchanged, the reconnect re-dials the session, but the
        in-flight FUSE requests are never re-queued and the mount
        deadlocks until the domain is restarted (run 23, finding F23-2:
        3/3 replugs, both business DomUs, each recovered only by a
        restart).
        """
        opts = (
            f"ssh_command={VCHAN_SFTP_SCRIPT_PATH},"
            "noexec,nosuid,nodev,default_permissions,max_read=131072"
        )
        if self.__mount_mode == MountMode.RO:
            opts += ",ro"
        return opts

    def __generate_vchan_script(self) -> bool:
        """Generate the vchan-socket-proxy client script.

        The peer (sys-usb) domid is resolved at runtime so the script stays
        valid when sys-usb is restarted with a different domid. The vchan
        channel data lives in the shared xenstore namespace
        /local/domain/system/vchan/<domain>/<channel>, which is readable by
        all DomUs (a DomU cannot read /local/domain/0).
        """
        try:
            os.makedirs(os.path.dirname(VCHAN_SFTP_SCRIPT_PATH), exist_ok=True)
            content = (
                "#!/bin/sh\n"
                "exec vchan-socket-proxy -m client "
                "$(xenstore-read /local/domain/system/domids/sys-usb) "
                "/local/domain/system/vchan/$(hostname)/sftp -\n"
            )
            with open(VCHAN_SFTP_SCRIPT_PATH, "w") as f:
                f.write(content)
            os.chmod(VCHAN_SFTP_SCRIPT_PATH, 0o755)
            return True
        except OSError as e:
            self.__log("warning", f"cannot write the vchan script: {e}")
            return False

    def __is_mount_point_busy(self, mount_point: str) -> bool:
        """True if the path is currently a mount point.

        ``mountpoint -q`` exits 0 when the path is a mount point, 1 when
        it is not. A missing binary or any other failure is treated as
        "not a mount point" (the mount proceeds and sshfs reports the
        conflict if there is one).
        """
        try:
            result = subprocess.run(["mountpoint", "-q", mount_point], timeout=5)
            return result.returncode == 0
        except (subprocess.SubprocessError, OSError):
            return False

    def __mount(self) -> bool:
        """Mount the USB folder via sshfs over vchan.

        Retained as the locked public entry point for the mount body
        (used by unit tests; production callers go through
        __mount_if_not_mounted / __remount).

        Acquires the mount lock: the worker (the DISK_STATE remounts) and
        the watchdog (the death remounts) must not interleave a mount /
        unmount operation.
        """
        with self.__mount_lock:
            return self.__mount_locked()

    def __mount_locked(self) -> bool:
        """The mount body (the caller holds the mount lock)."""
        mount_point = Constants.USB_MOUNT_POINT
        try:
            os.makedirs(mount_point, exist_ok=True)
        except OSError as e:
            self.__log("warning", f"cannot create the mount point: {e}")
            return False

        # A residual dead mount (a SIGKILLed sshfs that could not be
        # unmounted, issue #279) would make the new sshfs fail or stack
        # on it (issue #280): verify the point is actually free before
        # starting, and unmount the residual if it is still there.
        if self.__is_mount_point_busy(mount_point):
            self.__log(
                "warning",
                f"{mount_point} is still mounted, unmounting the residual "
                "mount before the remount",
            )
            self.__unmount()
            if self.__is_mount_point_busy(mount_point):
                self.__log(
                    "warning",
                    f"{mount_point} is still mounted after the unmount, "
                    "the mount is aborted",
                )
                return False

        try:
            # start_new_session: sshfs and its vchan-socket-proxy child run
            # in their own session (process group), so a channel identity
            # change can kill the whole session tree at once (see
            # __kill_sshfs_for_identity_change, issue #275).
            self.__sshfs_process = subprocess.Popen(
                [
                    "sshfs",
                    "-f",
                    "-o",
                    self.__sshfs_opts(),
                    f"none:{Constants.USB_MOUNT_POINT}",
                    mount_point,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except (OSError, FileNotFoundError) as e:
            self.__log("warning", f"sshfs failed to start: {e}")
            self.__sshfs_process = None
            return False

        # Give it a moment to establish
        time.sleep(2)
        if self.__sshfs_process.poll() is None:
            return True

        self.__log(
            "warning",
            f"sshfs exited with code {self.__sshfs_process.returncode}",
        )
        self.__sshfs_process = None
        return False

    def __unmount(self) -> None:
        """Unmount the sshfs mount point.

        A SIGKILLed sshfs cannot unmount itself (issue #279): the FUSE
        mount is left dead but still mounted. ``fusermount -u`` usually
        succeeds (the kernel aborts the in-flight requests of the dead
        FUSE connection), but it can fail with EBUSY (a process still
        holds the mount) or time out — in that case fall back to a
        **lazy** unmount (``fusermount -uz``, then ``umount -l``): the
        mount is detached from the namespace immediately and freed when
        the last reference drops. The next mount is guarded by the
        ``mountpoint`` check in ``__mount_locked`` (issue #280).

        A natural sshfs exit (a clean session loss) unmounts itself: the
        mount point is already free, and the unmount is a no-op (no
        ``fusermount`` spawn, no misleading warning).
        """
        mount_point = Constants.USB_MOUNT_POINT
        if not self.__is_mount_point_busy(mount_point):
            return
        try:
            result = subprocess.run(["fusermount", "-u", mount_point], timeout=10)
            if result.returncode == 0:
                return
        except (subprocess.SubprocessError, OSError):
            pass
        for command in (
            ["fusermount", "-uz", mount_point],
            ["umount", "-l", mount_point],
        ):
            try:
                result = subprocess.run(command, timeout=10)
                if result.returncode == 0:
                    return
            except (subprocess.SubprocessError, OSError):
                pass
        self.__log(
            "warning",
            f"cannot unmount {mount_point} (even lazily), the mount point may be busy",
        )
