"""Direct USB mount manager.

Manages the direct USB mount from sys-usb via vchan+sshfs in a DomU.

Event-driven (NFR-3): the manager keeps a persistent MQTT client for the
whole process life and reacts to the bus events instead of polling:

- a one-shot ``my_config`` query determines the mount mode of the domain,
- the ``safecor_direct_mount`` component state (published by the sys-usb
  controller) triggers the mount (``READY``) or the unmount (``OFF``),
- a watchdog thread blocked on the sshfs process catches its death and
  remounts,
- a XenStore watch on the SFTP channel node detects a channel identity
  change (sys-usb restart: the channel is deleted and recreated with a
  new domid / ring ref / event channel) and kills the sshfs session so
  the watchdog remounts against the new channel (issue #275). The watch
  callback is flag-only (no XenStore read on the watch thread): the
  worker re-reads the channel snapshot on its wake and decides (M-1:
  one XenStore instance per thread),
- the ``DISK_STATE`` notifications (published by the sys-usb controller
  on every USB connect/disconnect) queue a health probe of the sshfs
  mount point for the worker thread: a session that does not answer is
  killed so the watchdog remounts it (issue #280). The MQTT callback is
  fast (deduplication + queueing only, NFR-1) and the probe never
  mounts or remounts (the watchdog is the sole remount actor).

``/media/usb`` is mounted proactively at the end of the domain startup and
kept permanent, whether or not a USB disk is connected (the sshfs mount of
sys-usb's /media/usb directory succeeds even when empty).

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import os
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

# Health probe of the sshfs mount point (issue #280): the probe runs
# ``ls`` on the mount point (a FUSE request through the SFTP session) —
# a healthy session answers, a dead one blocks (a pending FUSE request)
# or fails (a severed transport).  The number of attempts before the
# session is declared unhealthy, and the timeout (seconds) of each
# attempt: a single slow FUSE flush (an USB event in flight) must not
# kill a healthy session.
PROBE_ATTEMPTS = 3
PROBE_TIMEOUT = 5  # seconds

# DISK_STATE event queue caps (issue #280, security audit SEC-103): a
# storm of events with unique disk labels must not grow the pending
# queue — or the per-disk deduplication state — without bound.  The
# oldest pending event is dropped (a kill still requires a failing
# probe) and the deduplication state is reset on overflow.
DISK_EVENT_QUEUE_MAX = 16
DISK_STATE_TRACK_MAX = 64

# The XenStore token of the SFTP channel watch (one watch per instance).
CHANNEL_WATCH_TOKEN = "direct-mount-sftp-channel"
# Peer domain of the SFTP channel (the SFTP server of sys-usb).
CHANNEL_PEER = "sys-usb"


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


def probe_mount_point(mount_point: str) -> bool:
    """Probes the health of an sshfs mount point (issue #280).

    The probe is a plain ``ls`` (a FUSE request through the SFTP
    session): a healthy session answers, a dead one blocks until the
    timeout (a pending FUSE request) or fails (a severed transport).
    It is attempted up to PROBE_ATTEMPTS times: a single slow FUSE
    flush (an USB event in flight) must not declare a healthy session
    dead.

    Module-level function (not a method): it can be substituted in the
    unit tests (the manager calls it through the module attribute).

    Args:
        mount_point: The mount point path to probe.

    Returns:
        True when at least one attempt answered successfully, False
        when every attempt timed out or failed (the session is
        unhealthy).
    """
    for _ in range(PROBE_ATTEMPTS):
        try:
            result = subprocess.run(
                ["ls", mount_point],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=PROBE_TIMEOUT,
            )
            if result.returncode == 0:
                return True
        except subprocess.SubprocessError:
            continue
    return False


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
    - the ``DISK_STATE`` notifications (USB connect/disconnect) queue a
      health probe of the mount point: a session that does not answer
      is killed so the watchdog remounts it (issue #280),
    - a watchdog thread blocked on the sshfs process catches its death
      and remounts.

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
        # DISK_STATE notifications (issue #280): the last state seen per
        # disk (deduplication, updated on the MQTT thread) and the
        # events queued for the worker (the health probe runs on the
        # worker thread, NFR-1).
        self.__disk_states: dict[str, str] = {}
        self.__pending_disk_events: list[tuple[str, str]] = []
        # Number of pending events dropped for a full queue (logged once
        # per drain, SEC-103).
        self.__dropped_disk_events = 0
        # M-1: one XenStore instance per thread — self.__xs is only read
        # from the worker thread; self.__xs_monitor runs the watch (and
        # its flag-only callback) on the dedicated reader thread and is
        # never re-read by the worker after the reader thread started
        # (stop() is flag-only, see _xenstore.py).
        self.__xs: "XenStore | None" = None
        self.__xs_monitor: "XenStore | None" = None

        self.__api = Api()
        self.__components = ComponentsHelper()
        self.__work_event = threading.Event()
        self.__my_config_event = threading.Event()

    def __log(self, level: str, message: str) -> None:
        """Logs a message and mirrors it on standard error.

        The message goes to the system logger (ident
        ``Safecor/DirectMountManager``, always visible in the syslog —
        the MQTT log channel of this standalone process can be lost,
        the client is short-lived, issue #280 run 24 finding F24-3) and
        to standard error: the openrc instance (``direct-mount``)
        discards the process output by default, and the mirror is what
        makes a manually started process report its diagnostics on the
        domain console.
        """
        getattr(SysLogger("DirectMountManager"), level)(message)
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

        Subscribes to the two topics of interest and issues the two
        one-shot requests allowed at subscribe time (NFR-3): the
        my_config query (the mount mode) and the discover_components
        request (the component states, covers the subscribe-after-publish
        race).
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
        """DISK_STATE notification (fast, NFR-1): state updates only.

        The (disk, state) pair is deduplicated per disk and queued for
        the worker, which runs the health probe (a blocking subprocess
        call, not allowed on the MQTT thread).  Only the
        connected/disconnected states are actionable (the mounted/
        unmounted states belong to the file-mount path).

        Mapping rule (issue #280): the manager keeps at most one sshfs
        session (a single /media/usb mount serving all the disks of
        sys-usb), so any disk event applies to the single active
        session: the disk label deduplicates the events, it never
        selects a session.
        """
        disk = payload.get("disk")
        state = payload.get("state")
        if state not in (
            DiskState.CONNECTED.value,
            DiskState.DISCONNECTED.value,
        ):
            return
        if not isinstance(disk, str):
            # A non-string label is unhashable (and unloggable at
            # scale): reject it before any state is built (SEC-103).
            return
        if self.__disk_states.get(disk) == state:
            # Duplicate (the same state was already seen for this disk).
            return
        if len(self.__disk_states) >= DISK_STATE_TRACK_MAX:
            # An event storm with unique labels would grow the dedup
            # state without bound: reset it (harmless — a kill still
            # requires a failing probe, SEC-103).
            self.__disk_states.clear()
        self.__disk_states[disk] = state
        if len(self.__pending_disk_events) >= DISK_EVENT_QUEUE_MAX:
            # Drop the oldest event (the worker is still catching up);
            # a kill still requires a failing probe (SEC-103).
            self.__pending_disk_events.pop(0)
            self.__dropped_disk_events += 1
        self.__pending_disk_events.append((disk, state))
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
                if self.__pending_disk_events:
                    # A disk state event (issue #280): probe the session
                    # and kill it when it does not answer; the watchdog
                    # drives the remount on its wake.  The remount
                    # decision is left to the next wake (the watchdog's
                    # event or the 1 s period), so the watchdog of a
                    # killed session never unmounts its replacement.
                    self.__handle_disk_events()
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
            return

        if (
            state == ComponentState.READY
            and self.__mount_mode is not None
            and not self.__mounted
        ):
            self.__log(
                "info",
                f"attempting to mount {Constants.USB_MOUNT_POINT} via sshfs",
            )
            if self.__generate_vchan_script() and self.__mount():
                self.__mounted = True
                self.__log(
                    "info",
                    f"{Constants.USB_MOUNT_POINT} mounted "
                    f"(mode={self.__mount_mode.value})",
                )
                self.__capture_channel_identity()
                self.__start_watchdog()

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
        # Unmount any residual mount before the remount: sshfs unmounts
        # itself on a clean exit, but a killed sshfs (an operator
        # intervention, or any future kill path) leaves the FUSE mount in
        # place, and the remount would stack on it (issue #280: with no
        # in-place reconnect, every session loss is a process death that
        # funnels through this watchdog). Best-effort and fast when the
        # mount is already gone.
        self.__unmount()
        self.__sshfs_process = None
        self.__log("warning", "the sshfs process terminated, remounting")
        self.__mounted = False
        self.__work_event.set()

    ####
    # DISK_STATE health probe (issue #280)
    #
    def __handle_disk_events(self) -> None:
        """Processes the queued disk state events (worker thread).

        The queue is drained atomically (an event appended while the
        drain runs is kept for the next wake).  Each event probes the
        session's mount point and kills the session when it does not
        answer: the watchdog (blocked on the sshfs process) drives the
        remount on its wake.  This path never mounts or remounts (the
        watchdog is the sole remount actor).
        """
        events = self.__pending_disk_events
        self.__pending_disk_events = []
        if self.__dropped_disk_events:
            self.__log(
                "warning",
                f"{self.__dropped_disk_events} disk state event(s) dropped "
                f"(event queue full, cap {DISK_EVENT_QUEUE_MAX})",
            )
            self.__dropped_disk_events = 0
        for disk, state in events:
            self.__handle_disk_state(disk, state)

    def __handle_disk_state(self, disk: str, state: str) -> None:
        """Applies one disk state event to the live session (worker).

        The session is probed (``probe_mount_point``): a dead session
        (its SFTP session was killed by the sys-usb mdev hook on the
        USB event, or its transport is severed) is taken down so the
        watchdog remounts it — against the new disk when the event is a
        connection, empty when it is a disconnection (the mount is kept
        permanent).  A healthy session is kept.

        Args:
            disk: The disk label of the event (deduplication only —
                the single session serves all the disks).
            state: The state of the event (``connected`` or
                ``disconnected``).
        """
        if not self.__mounted or self.__sshfs_process is None:
            return
        if not probe_mount_point(Constants.USB_MOUNT_POINT):
            if state == DiskState.DISCONNECTED.value:
                reason = (
                    f"disk {disk} is disconnected and the mount point does not answer"
                )
            else:
                reason = f"disk {disk} is connected but the mount point does not answer"
            self.__kill_sshfs_session(reason)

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

        Once the watch is active, channel updates arrive from the watch
        itself: the per-wake ``read_path(parent)`` probe is skipped (it is
        a read-only transaction commit, debited by the Xen WRL on every
        wake — the report ``wrl-flood-source-code`` FS-2). The probe is
        kept only while the monitor is not (yet) active: it detects the
        first appearance of the parent node and the parent loss that
        forces a re-registration.
        """
        if XenStore is None or not self.__mounted:
            return
        if self.__channel_monitor_active:
            # The watch is live: no XenStore probe on this wake — the
            # watch events drive the identity re-reads. Only a pending
            # first capture (a capture failure at registration) is
            # retried here, as before.
            if self.__channel_identity is None:
                self.__capture_channel_identity()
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
        channel. The snapshot also detects the loss of the watched parent
        node (FS-2: the per-wake ``read_path`` probe is skipped while the
        watch is active): the class may have dropped the watch, so the
        monitor is discarded and re-registered on the next wake.
        """
        self.__identity_change_requested = False
        if not self.__mounted or self.__channel_identity is None or self.__xs is None:
            return
        snapshot = self.__read_channel_snapshot()
        if snapshot is None:
            return
        if not snapshot.get("parent_present", False):
            # The watched parent node is gone: the class may have
            # dropped the watch — discard the monitor instance and
            # re-register a fresh one on the next wake.
            self.__discard_channel_monitor()
            return
        if channel_identity_action(self.__channel_identity, snapshot) == "kill":
            self.__kill_sshfs_session("the SFTP channel identity changed")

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

    def __kill_sshfs_session(self, reason: str) -> None:
        """Kills the sshfs session group (the watchdog remounts it).

        The session is pinned to its SFTP channel: an in-place
        reconnect is impossible (issue #280), a session loss is a
        process death that funnels through the watchdog.  The sshfs
        process was started in its own session
        (``start_new_session=True``): a SIGTERM to the whole process
        group (bounded wait, then SIGKILL) takes down sshfs and the
        vchan-socket-proxy child with it.  The mount is unmounted and
        cleared: the watchdog (blocked on the sshfs process) and/or the
        next worker wake remount it.

        Args:
            reason: Why the session is killed (logged with the event).
        """
        proc = self.__sshfs_process
        if proc is not None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass  # Already gone: proceed to the unmount cleanup.
            else:
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        pass
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        self.__log(
                            "error",
                            "the sshfs session group did not die after "
                            "SIGKILL, unmounting anyway",
                        )
        self.__sshfs_process = None
        self.__unmount()
        self.__mounted = False
        self.__log("warning", f"sshfs session killed ({reason}), remounting")

    def __stop_channel_monitor(self) -> None:
        """Stops the XenStore connections of the channel monitoring
        (best-effort).

        Runs from the worker thread (the disabled-domain path) or the main
        thread (the signal handler): ``stop()`` is flag-only (no XenStore
        read on the caller thread) so it is safe while the monitor reader
        thread may still be running (M-1). The worker instance is kept
        (the next wake reuses it — M-1); only the monitor instance is
        discarded.
        """
        self.__channel_monitor_active = False
        self.__identity_change_requested = False
        if self.__xs_monitor is not None:
            try:
                self.__xs_monitor.stop()
            except Exception:
                pass
        self.__xs_monitor = None

    ####
    # Mount mechanics
    #
    def __unmount_mount(self) -> None:
        """Terminates sshfs and unmounts the mount point."""
        if self.__sshfs_process is not None:
            try:
                self.__sshfs_process.terminate()
                self.__sshfs_process.wait(timeout=10)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    self.__sshfs_process.kill()
                except OSError:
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

    def __mount(self) -> bool:
        """Mount the USB folder via sshfs over vchan."""
        mount_point = Constants.USB_MOUNT_POINT
        try:
            os.makedirs(mount_point, exist_ok=True)
        except OSError as e:
            self.__log("warning", f"cannot create the mount point: {e}")
            return False

        try:
            # start_new_session: sshfs and its vchan-socket-proxy child run
            # in their own session (process group), so a session kill
            # (a channel identity change, an unhealthy probe) takes down
            # the whole session tree at once (see __kill_sshfs_session,
            # issues #275 / #280).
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
        """Unmount the sshfs mount point."""
        mount_point = Constants.USB_MOUNT_POINT
        try:
            subprocess.run(["fusermount", "-u", mount_point], timeout=10)
        except (subprocess.SubprocessError, OSError):
            try:
                subprocess.run(["umount", mount_point], timeout=10)
            except (subprocess.SubprocessError, OSError):
                pass
