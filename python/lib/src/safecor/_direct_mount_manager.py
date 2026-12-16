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
  restart: the vchan close of the killed sftp sessions is not propagated
  to the DomU, so the sshfs client hangs on a USB unplug instead of
  exiting, and the watchdog (which only reacts to the sshfs process
  death) would never restart it.

Every successful mount (the initial one and each restart) publishes a
remount event on ``system/direct-mount/state`` with a monotonic generation
counter: consumers that hold a stale view of the mount point (e.g. a bind
mount inside an LXC container, established once at container start) detect
the new generation and refresh it.

All recovery paths (watchdog, DISK_STATE events) funnel through a single
``__restart_sshfs()`` procedure: kill the process group, best-effort
unmount, relaunch sshfs and mount. This ensures the vchan-socket-proxy
child does not orphan the single-connection channel (issue #279) and
every session loss is handled the same way (issue #280).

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
    System,
    Topics,
)

VCHAN_SFTP_SCRIPT_PATH = "/usr/local/bin/vchan-sftp"
MY_CONFIG_QUERY_TIMEOUT = 10  # seconds

# Debounce window (seconds) of the DISK_STATE events per state type: a
# multi-partition disk publishes one notification per partition, and the
# remount is one per disk event, not per notification.
DISK_STATE_DEBOUNCE_WINDOW = 1.0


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
      explicit restart of the sshfs session: the vchan close of the
      killed sftp sessions is not propagated to the DomU, so sshfs hangs
      on a USB unplug instead of exiting, and the watchdog (which only
      reacts to the sshfs process death) would never restart it.

    All recovery paths funnel through ``__restart_sshfs()``: kill the
    process group (SIGKILL to the session tree), best-effort unmount,
    relaunch sshfs and mount. This unified procedure ensures the
    vchan-socket-proxy child does not orphan the single-connection channel
    and every session loss is handled consistently.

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

        # Monotonic generation of the successful mounts: incremented under
        # the mount lock on every mount and published on the remount event
        # (Topics.DIRECT_MOUNT_STATE) so consumers can detect a remount
        # (e.g. an LXC container whose bind mount of /media/usb went stale).
        self.__mount_generation = 0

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

        Migration: the dedicated retained topic of the
        ``safecor_direct_mount`` component is also subscribed — the broker
        delivers the last published state immediately on subscription,
        covering the subscribe-after-publish race without any polling
        (NFR-3).
        """
        self.__api.subscribe(f"{Topics.MY_CONFIG}/response")
        self.__api.subscribe(f"{Topics.DISCOVER_COMPONENTS}/response")
        self.__api.subscribe(
            Topics.component_state_topic(Constants.SAFECOR_DIRECT_MOUNT)
        )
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

        if topic == Topics.component_state_topic(Constants.SAFECOR_DIRECT_MOUNT):
            self.__on_component_state(payload)
            return

        if topic == Topics.DISK_STATE:
            self.__on_disk_state(payload)
            return

    def __on_component_state(self, payload: dict) -> None:
        """Retained per-component state notification (migration channel).

        The retained topic carries a single component entry: it is wrapped
        in the ``components`` list shape expected by the helper before
        feeding the shared component-state handler. A malformed payload is
        ignored (the legacy discovery channel keeps working).
        """
        if not isinstance(payload, dict) or "id" not in payload:
            self.__log("warn", "ignoring a malformed component state payload")
            return

        self.__on_components_response({"components": [payload]})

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
        # each one restarts the live sshfs session (the vchan close of
        # the killed sftp sessions is not propagated to the DomU, so the
        # hung sshfs must be killed and restarted explicitly).
        self.__process_disk_events()

        if state == ComponentState.READY and self.__mount_mode is not None:
            if self.__mount_if_not_mounted():
                self.__log(
                    "info",
                    f"{Constants.USB_MOUNT_POINT} mounted "
                    f"(mode={self.__mount_mode.value})",
                )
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

        Runs on the worker thread. Each event restarts the live sshfs
        session (kill + remount: the hung sshfs of a USB unplug does not
        exit on its own, so the watchdog alone never reacts). An event
        with no live mount is dropped (nothing to restart): the mount is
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
                f"disk {event}: restarting sshfs for {Constants.USB_MOUNT_POINT}",
            )
            self.__restart_sshfs()

    def __mount_if_not_mounted(self) -> bool:
        """Mounts the USB folder if not already mounted (atomic under the
        mount lock).

        The "check-not-mounted + mount + set __mounted" sequence must be
        atomic with respect to the watchdog's __restart_sshfs: without the
        lock, the worker could see __mounted == False (the watchdog set it
        before its re-mount) and start a second sshfs on the already-mounted
        point (FUSE EBUSY), whose failure path would wipe __sshfs_process and
        break the watchdog's identity guard.

        Returns True when this call actually mounted (the caller logs and
        starts the watchdog); False when the mount was already in place (the
        watchdog's restart did it) or the mount failed.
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
                self.__publish_remount_event()
                return True
            return False

    def __publish_remount_event(self) -> None:
        """Publishes the remount event on ``Topics.DIRECT_MOUNT_STATE``.

        The caller holds the mount lock: the generation increment and the
        publish are atomic with respect to the other mount paths, so every
        consumer sees a strictly monotonic generation.

        The publish must never break the mount flow (the mount is already
        in place): a failure is logged and swallowed.

        Payload::

            {"event": "remounted", "mount_point": "/media/usb",
             "mode": "ro", "generation": 7}
        """
        self.__mount_generation += 1
        payload = {
            "event": "remounted",
            "mount_point": Constants.USB_MOUNT_POINT,
            "mode": (
                self.__mount_mode.value if self.__mount_mode is not None else None
            ),
            "generation": self.__mount_generation,
        }
        try:
            self.__api.publish(Topics.DIRECT_MOUNT_STATE, payload)
        except Exception as e:
            self.__log("warning", f"cannot publish the remount event: {e}")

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
        # Double-remount coordination (fast path; the authoritative
        # re-check runs under the mount lock in __restart_sshfs): the
        # worker's DISK_STATE restart also ends this process. If the
        # process this watchdog was blocked on is no longer the current
        # one, the worker already replaced it — do not remount a second
        # time. Only a death for another reason (a session loss the worker
        # did not cause) remounts here.
        if self.__sshfs_process is not proc:
            return
        self.__log("warning", "the sshfs process terminated, remounting")
        self.__restart_sshfs(expected_proc=proc)

    def __restart_sshfs(self, expected_proc: subprocess.Popen | None = None) -> None:
        """Restarts the sshfs session and remounts the USB folder.

        Single recovery path for all restart scenarios: the worker DISK_STATE
        events and the watchdog detection of sshfs death (a manual operator
        kill is recovered via the watchdog).

        ``expected_proc`` is the process the caller was waiting on (the
        watchdog passes the process it blocked on). Right after acquiring
        the mount lock, a restart whose expected process is no longer the
        current one is abandoned: the worker already replaced or tore it
        down, and remounting would kill the fresh session.

        Sequence (issue #280): kill the sshfs process group (SIGKILL to the
        session tree including the vchan-socket-proxy child), best-effort
        unmount of the residual FUSE mount, then relaunch sshfs and mount.
        The kill is a process-group kill (``start_new_session=True`` at
        spawn): a single SIGKILL to the whole group takes down sshfs and its
        proxy child (decisive, no escalation — the processes are stateless).
        Killing only the sshfs PID would orphan the proxy, which holds the
        single-connection vchan channel and blocks every subsequent remount
        (crash loop, issue #279).

        The unmount is best-effort with no retry: a SIGKILLed sshfs cannot
        unmount itself, so the FUSE mount is left in place and
        ``fusermount3 -u`` cleans it up (the kernel aborts in-flight requests
        of the dead connection). If the unmount fails (EBUSY, timeout), log
        and proceed — the mount attempt will detect the conflict.

        Mount failure → log and return; the worker retries on its next 1 s
        wake.

        Runs on the worker thread or the watchdog thread; the mount lock
        serializes the two callers.
        """
        with self.__mount_lock:
            # Authoritative re-check under the lock: the caller's guard
            # (the watchdog's) is only a fast path evaluated before the
            # lock. The expected process may have been replaced while the
            # restart waited, and the component may have gone OFF or the
            # manager stopped — mounting then would violate the component
            # state (a security product must not mount while OFF).
            if expected_proc is not None and self.__sshfs_process is not expected_proc:
                return
            if not self.__running or self.__disabled:
                return
            if self.__component_state == ComponentState.OFF:
                return

            # (a)+(b): kill the session group and clean up the residual
            # FUSE mount (a single best-effort ``fusermount3 -u``, no
            # retry).
            self.__unmount_mount_locked()

            # (c): relaunch sshfs and mount.
            self.__work_event.set()
            if self.__generate_vchan_script() and self.__mount_locked():
                self.__mounted = True
                self.__log(
                    "info",
                    f"{Constants.USB_MOUNT_POINT} remounted "
                    f"(mode={self.__mount_mode.value})",
                )
                self.__publish_remount_event()
                self.__start_watchdog()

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
        cleans up the dead-but-mounted FUSE mount with a single
        best-effort ``fusermount3 -u``.
        """
        proc = self.__sshfs_process
        # Clear the handle BEFORE the kill: the kill ends the process the
        # watchdog may be blocked on, and the field must already read None
        # when it wakes up — its identity guard (``__sshfs_process is not
        # proc``) then detects the replacement and does not restart a
        # second time (a restart blocked on the mount lock would otherwise
        # kill the fresh session the worker just mounted).
        self.__sshfs_process = None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                # The session is already gone (a race with the watchdog
                # or an operator kill): proceed to the unmount cleanup.
                pass

        self.__unmount()
        self.__mounted = False

    def __sshfs_opts(self) -> str:
        """The sshfs options of the direct mount.

        ``allow_other`` (issue #289): the mount point is made readable by
        the other users of the DomU (e.g. the analysis account), not only
        by the mounting user. It requires ``user_allow_other`` to be
        active in the DomU's ``/etc/fuse.conf`` (shipped by the
        ``safecor-domu-base`` package): fusermount enforces that setting
        only for non-root mounters, and the direct-mount service runs as
        root today, so shipping it is defense-in-depth and future-proofs
        a privilege drop — the two changes ship together as one coherent
        fix.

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
            "noexec,nosuid,nodev,default_permissions,max_read=131072,"
            "allow_other"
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
        """Mount the USB folder via sshfs over vchan.

        Retained as the locked public entry point for the mount body
        (used by unit tests; production callers go through
        __mount_if_not_mounted / __restart_sshfs).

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
            # start_new_session: sshfs and its vchan-socket-proxy child run
            # in their own session (process group), so the recovery path can
            # kill the whole session tree at once (see __restart_sshfs).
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
        mount is left dead but still mounted. ``fusermount3 -u`` usually
        succeeds (the kernel aborts the in-flight requests of the dead
        FUSE connection), but it can fail with EBUSY (a process still
        holds the mount) or time out. In that case the mount remains and
        the next mount attempt will detect the conflict.

        A no-op unmount (the point is not mounted, e.g. a stop without a
        preceding mount) makes ``fusermount3 -u`` return non-zero: the
        resulting warning is expected noise, not a failure (the exit code
        is logged as-is; no stderr parsing).
        """
        mount_point = Constants.USB_MOUNT_POINT
        try:
            result = subprocess.run(["fusermount3", "-u", mount_point], timeout=10)
            if result.returncode == 0:
                self.__log("info", f"unmounted {mount_point}")
            else:
                self.__log(
                    "warning",
                    f"fusermount3 -u {mount_point} failed with rc={result.returncode}",
                )
        except (subprocess.SubprocessError, OSError) as e:
            self.__log("warning", f"fusermount3 -u {mount_point} failed: {e}")
