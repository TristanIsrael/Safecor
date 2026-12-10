"""USB passthrough controller (Dom0 side)

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import base64
import fcntl
import json
import os
import pwd
import shlex
import shutil
import subprocess
import threading
import time
import unicodedata
import zlib
from dataclasses import dataclass
from pathlib import Path
from queue import Queue
from typing import Optional

from . import (
    ComponentState,
    Constants,
    FileHelper,
    MountMode,
    MqttClient,
    MqttHelper,
    ResponseFactory,
    Topics,
)

try:
    from . import DiskMonitor
except ImportError:
    print("SysUsbController cannot use DiskMonitor")
from . import DiskState, Logger, NotificationFactory

try:
    from . import InputsDaemon

    NO_INPUTS_MONITORING = False
except ImportError:
    NO_INPUTS_MONITORING = True
    print(
        "Importing ControleurVmSysUsb without inputs monitoring nor benchmarking capacity"
    )

try:
    from . import XenStore
except ImportError:
    XenStore = None
    print("SysUsbController cannot use XenStore")


####
# SFTP channels of the direct USB mount
#
# The SFTP side of the direct mount feature: for every domain with
# ``direct_mount`` in the topology, one socat bridge (UNIX socket, one
# sandboxed sftp-server per session) and one vchan-socket-proxy server (the
# "sftp" PV channel) are started on sys-usb.
#
# The channels are (un)started by the root channels helper
# (safecor-dm-channels.py, run through doas by the controller): the
# per-session sandbox (bwrap -> setpriv -> sftp-server) needs a root parent
# to drop to the SFTP service account. See the component documentation
# (docs/architecture/components/direct-usb-mount.md).
#
# A local persistent log at /var/log/safecor/direct-mount.log (created by the
# controller initd) records all channel-lifecycle events, complementing the
# ephemeral MQTT-based Logger.

# /media/usb is bound at the same path in the sandbox and made the working
# directory, so a disk mounted at /media/usb/<label> on sys-usb appears at
# the same path in the client's /media/usb sshfs mount.
SFTP_ROOT = "/media/usb"
SFTP_SERVER = "/usr/lib/ssh/sftp-server"
MUSL_LOADER = "/lib/ld-musl-x86_64.so.1"

# The account the sandboxed sftp-server runs as (created by the package's
# post-install script). The USB disks are owned by this account (mdev mount
# options), so the server needs no capabilities at all.
SFTP_USER = "svc-sys-usb-sftp"

# Runtime files of the channels (created by the controller initd at every
# boot, owned by the controller user): the UNIX socket, the pidfiles, the
# per-domain log and the sandbox passwd of every channel.
SFTP_RUNTIME_DIR = "/var/run/safecor/direct-mount"
SANDBOX_PASSWD = f"{SFTP_RUNTIME_DIR}/sftp-sandbox-passwd"

# The persistent channel-lifecycle log (created by the controller initd),
# complementing the ephemeral MQTT-based Logger.
SFTP_CHANNEL_LOG = "/var/log/safecor/direct-mount.log"

# Sandbox wrapper scripts of the direct mount channels, one per domain.
# socat's address parser caps every address parameter at 512 bytes, so
# the full bwrap command (≈780 bytes) cannot be passed inline as the
# EXEC address; a per-domain wrapper script keeps the address short
# (≈50 bytes). The root channels helper writes the script at channel
# start (and removes it at stop); the controller initd creates the
# directory at every boot and clears the stale wrappers.
SANDBOX_WRAPPER_DIR = "/usr/lib/safecor/tmp"

# The root helper that starts and stops the channels (see the doas
# configuration of the controller user).
DM_CHANNELS_HELPER = "/usr/lib/safecor/bin/safecor-dm-channels.py"

# One-shot my_config query timeout (seconds), a bounded wait running in the
# channel thread (NFR-1 constrains the MQTT callbacks only).
MY_CONFIG_QUERY_TIMEOUT = 10

# Supervisor polling interval (seconds) for the SFTP channel reconciliation
# loop. Runs every 5 s, checking that every tracked channel's cached domid
# still matches the live domid in Xenstore.
CHANNEL_SUPERVISOR_INTERVAL = 5


def parse_direct_mount_domains(response: dict) -> list[tuple[str, MountMode]]:
    """Extract the (name, mode) pairs of the direct_mount domains.

    The mode is a MountMode (RO or RW, default RW). A falsy direct_mount
    value (False, None, an empty dict) means the domain is not enabled, as
    in the DirectMountManager reference. A non-dict truthy value (e.g. a
    bare true) or an invalid mode defaults to RW.
    """
    pairs = []
    for d in response.get("domains", []):
        dm = d.get("direct_mount")
        if not dm:
            continue
        raw_mode = dm.get("mode") if isinstance(dm, dict) else None
        if raw_mode == MountMode.RO.value:
            mode = MountMode.RO
        elif raw_mode == MountMode.RW.value:
            mode = MountMode.RW
        else:
            Logger().warn(
                f"Invalid direct_mount mode {raw_mode!r} for domain "
                f"{d.get('name')!r}, using 'rw'"
            )
            mode = MountMode.RW
        pairs.append((d["name"], mode))
    return pairs


def sftp_server_args(mode: MountMode) -> list[str]:
    """The sftp-server command-line arguments for a mount mode.

    -u 077: no group or other permissions on the files sftp-server creates.
    -R: read-only mode (open for write and every state-changing request are
        denied), for RO domains.
    """
    args = ["-u", "077"]
    if mode == MountMode.RO:
        args.append("-R")
    return args


def sftp_credentials() -> tuple[int, int]:
    """The (uid, gid) of the SFTP service account.

    The sandboxed sftp-server runs as this account (see bwrap_args). The
    account is created by the package's post-install script.

    Raises:
        KeyError: if the account does not exist.
    """
    pw = pwd.getpwnam(SFTP_USER)
    return pw.pw_uid, pw.pw_gid


def parse_ldd_output(output: str) -> list[str]:
    """The shared library paths from an ldd output (musl/busybox format).

    Dependency lines look like ``libfoo.so.0 => /usr/lib/libfoo.so.0 (...)``;
    the musl loader and libc (bound once, see bwrap_args) are skipped, as
    are unresolved entries.
    """
    libs = []
    for line in output.splitlines():
        parts = line.split()
        if (
            len(parts) >= 3
            and parts[1] == "=>"
            and parts[2].startswith("/")
            and "musl" not in parts[2]
            and parts[2] not in libs
        ):
            libs.append(parts[2])
    return libs


def setpriv_library_paths(setpriv_path: str) -> list[str]:
    """The shared libraries the setpriv binary needs at runtime (via ldd).

    The setpriv package (Alpine main) is linked against version-dependent
    libraries (libcap-ng, and libeconf since util-linux 2.42); all of them
    must be bound into the sandbox, which has no library path.

    Raises:
        subprocess.CalledProcessError: if ldd fails.
    """
    result = subprocess.run(
        ["ldd", setpriv_path], capture_output=True, text=True, check=True
    )
    return parse_ldd_output(result.stdout)


def write_sandbox_passwd(uid: int, gid: int, path: str = SANDBOX_PASSWD) -> str:
    """Write the sandbox's minimal /etc/passwd and return its path.

    sftp-server (OpenSSH 10+) looks up its own uid at startup and exits if
    the account is not in /etc/passwd; the sandbox has no /etc, so a
    single-line file bound over /etc/passwd provides exactly the account the
    server runs as, and nothing else.
    """
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="ascii") as f:
        f.write(f"{SFTP_USER}:x:{uid}:{gid}::/:/sbin/nologin\n")
    os.chmod(path, 0o644)
    return path


def bind_dirs(paths: list[str]) -> list[str]:
    """The ancestor directories of the given paths (without the root).

    bwrap creates missing bind-destination parents implicitly with a
    restrictive mode (0700), which breaks the traversal after the setpriv
    switch to the service account; explicit ``--dir`` (0755) keeps the
    sandbox deterministic. Each directory is emitted once, in first-seen
    order, so it always precedes the bind that needs it.
    """
    dirs = []
    for path in paths:
        parts = [p for p in path.split("/") if p]
        for i in range(1, len(parts)):
            d = "/" + "/".join(parts[:i])
            if d not in dirs:
                dirs.append(d)
    return dirs


@dataclass(frozen=True)
class SandboxContext:
    """The host-side inputs of a sftp sandbox (resolved once at start)."""

    setpriv: str
    setpriv_libs: list[str]
    passwd: str
    bwrap: str


def bwrap_args(mode: MountMode, uid: int, gid: int, ctx: SandboxContext) -> list[str]:
    """The bubblewrap command line sandboxing one sftp-server session.

    The sandbox root is a private tmpfs (nothing it creates reaches the host
    or the client): /media/usb is bound at the same path (read-only for
    ``RO`` channels) and made the working directory, so the served SFTP root
    is the USB mount tree. The sftp-server binary, the setpriv helper, its
    shared libraries, a minimal one-account /etc/passwd and the musl dynamic
    linker are bound in read-only, a fresh /dev is mounted, and the
    pid/ipc/uts/net namespaces are unshared.

    The first element of ``args`` is the absolute bwrap path from the
    context.

    The command runs setpriv as root to drop to the SFTP service account
    (``uid``:``gid``) before exec'ing sftp-server, which then runs with no
    capabilities at all: the USB disks are owned by the account, so no DAC
    override is needed, and the kernel clears the capability sets on the
    setuid switch. Only CAP_SETUID, CAP_SETGID and CAP_SETPCAP are kept in
    the bounding set, for the short-lived root setpriv phase.

    Confinement: bwrap pivots twice into the new root and detaches the old
    one, so the host root filesystem is unreachable from the sandbox (unlike
    a plain chroot, which a root process can escape).
    """
    root_flag = "--ro-bind" if mode == MountMode.RO else "--bind"
    binds: list[tuple[str, str]] = [
        (ctx.passwd, "/etc/passwd"),
        (ctx.setpriv, ctx.setpriv),
        (MUSL_LOADER, MUSL_LOADER),
        *[(lib, lib) for lib in ctx.setpriv_libs],
        (SFTP_SERVER, SFTP_SERVER),
    ]
    args: list[str] = [ctx.bwrap, "--tmpfs", "/", "--dir", SFTP_ROOT]
    args += [root_flag, SFTP_ROOT, SFTP_ROOT]
    dirs_done: set[str] = set()
    for source, dest in binds:
        for d in bind_dirs([dest]):
            if d not in dirs_done:
                args += ["--dir", d]
                dirs_done.add(d)
        args += ["--ro-bind", source, dest]
    args += [
        "--cap-drop",
        "ALL",
        "--cap-add",
        "CAP_SETUID",
        "--cap-add",
        "CAP_SETGID",
        "--cap-add",
        "CAP_SETPCAP",
        "--dev",
        "/dev",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
        "--die-with-parent",
        "--chdir",
        SFTP_ROOT,
        "--",
        ctx.setpriv,
        "--reuid",
        str(uid),
        "--regid",
        str(gid),
        "--clear-groups",
        "--no-new-privs",
        SFTP_SERVER,
        *sftp_server_args(mode),
    ]
    return args


def sandbox_context(uid: int, gid: int) -> SandboxContext:
    """Resolve the host-side inputs of the sftp sandboxes.

    - the setpriv helper (its path varies across Alpine releases: /bin or
      /usr/bin),
    - the shared libraries setpriv needs (ldd),
    - the minimal /etc/passwd bound into the sandbox,
    - the bwrap binary (its path varies across Alpine releases).

    Raises:
        FileNotFoundError: if setpriv or bwrap is not installed.
        subprocess.CalledProcessError: if ldd fails.
    """
    setpriv = shutil.which("setpriv")
    if setpriv is None:
        raise FileNotFoundError("setpriv not found in PATH")
    libs = setpriv_library_paths(setpriv)
    passwd = write_sandbox_passwd(uid, gid)
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        raise FileNotFoundError("bwrap not found in PATH")
    return SandboxContext(setpriv, libs, passwd, bwrap)


def sandbox_wrapper_path(name: str) -> str:
    """The wrapper script path of one domain's sftp sandbox."""
    return f"{SANDBOX_WRAPPER_DIR}/sandbox-{name}"


def write_sandbox_wrapper(name: str, args: list[str]) -> str:
    """Writes the wrapper script of one domain's sftp sandbox (as root).

    ``args`` is the full sandbox command line (see bwrap_args), whose
    first element must be the absolute bwrap path. The script is a
    shebang plus a single ``exec`` line with every argument
    shlex-quoted, so the socat EXEC address stays far under the parser's
    512-byte parameter limit (see SANDBOX_WRAPPER_DIR).

    Returns:
        The wrapper script path.
    """
    os.makedirs(SANDBOX_WRAPPER_DIR, exist_ok=True)
    path = sandbox_wrapper_path(name)
    with open(path, "w", encoding="ascii") as f:
        f.write("#!/bin/sh\n")
        f.write("exec " + " ".join(shlex.quote(a) for a in args) + "\n")
    os.chmod(path, 0o755)
    return path


def sftp_channel_alive(name: str) -> bool:
    """Returns True if the vchan server of *name* is alive.

    Checks that the socat and vchan pidfiles name running processes
    (``/proc/<pid>``) and that the channel socket exists. This is the
    boot-time liveness verification (also used by the controller through
    :meth:`SysUsbController._SysUsbController__is_channel_alive`),
    factored at module level so the channel start can re-check it under
    the per-channel lock.

    Args:
        name: Domain name (used to locate pidfiles and socket).

    Returns:
        True if the channel is alive.
    """
    for kind in ("socat", "vchan"):
        pidfile = f"{SFTP_RUNTIME_DIR}/{kind}-{name}.pid"
        try:
            pid = int(Path(pidfile).read_text().strip())
        except (OSError, ValueError):
            return False
        if not os.path.exists(f"/proc/{pid}"):
            return False
    # vchan socket must also exist.
    sock = f"{SFTP_RUNTIME_DIR}/vchan-{name}.sock"
    return os.path.exists(sock)


def channel_vchan_domid(name: str) -> int | None:
    """Extract the domid from the vchan server process command line.

    Reads the vchan pidfile, then parses ``/proc/<pid>/cmdline``
    (null-separated tokens) looking for ``vchan-socket-proxy -m
    server`` and returns the domid argument immediately after ``server``.
    This is the module-level version of the controller's
    :meth:`SysUsbController._SysUsbController__get_channel_domid`,
    factored out so the channel start can compare the live domid with
    the requested one under the per-channel lock.

    Returns:
        The domid as an integer, or **None** if the process is gone or
        the command line cannot be parsed.  An unparseable cmdline is
        treated conservatively: the caller will restart the channel
        rather than risk leaving it pinned to a stale domid.
    """
    pidfile = f"{SFTP_RUNTIME_DIR}/vchan-{name}.pid"
    try:
        pid = int(Path(pidfile).read_text().strip())
    except (OSError, ValueError):
        return None
    if not os.path.exists(f"/proc/{pid}"):
        return None
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\x00")
    except OSError:
        return None
    # ``vchan-socket-proxy -m server <domid> <xs-path> <sock>``
    for i, token in enumerate(cmdline):
        try:
            if token == b"server" and i + 1 < len(cmdline):
                return int(cmdline[i + 1])
        except (ValueError, IndexError):
            continue
    return None


def _append_channel_log(message: str) -> None:
    """Appends a timestamped line to the persistent channel log.

    Best-effort: a write failure never raises. This is the log sink of
    the module-level channel functions, which run in the root channels
    helper process that has no MQTT connection (the controller uses the
    MQTT-based Logger through
    :func:`SysUsbController._SysUsbController__log_channel_event`).
    """
    try:
        Path(SFTP_CHANNEL_LOG).parent.mkdir(parents=True, exist_ok=True)
        with open(SFTP_CHANNEL_LOG, "a") as f:
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
            f.write(f"{ts} {message}\n")
    except OSError:
        pass  # best-effort: never break the helper


def _acquire_channel_lock(name: str) -> Optional[int]:
    """Acquires the per-channel lock (blocking).

    The lock file ``{SFTP_RUNTIME_DIR}/vchan-<name>.lock`` serializes the
    stop/start sequences of concurrent callers of the same channel (the
    one-shot root channels helper invocations, or the controller
    threads). The lock is an exclusive :mod:`fcntl` flock on a separate
    open file description: it blocks until the current holder releases
    it. A helper killed or crashed while holding it cannot leak the lock
    — the kernel drops it when its file description closes.

    Returns:
        The lock file descriptor, or **None** if the lock cannot be
        acquired (e.g. the runtime directory is missing): the caller
        then proceeds without the lock, preserving the historical
        (unserialized) behavior.
    """
    try:
        fd = os.open(
            f"{SFTP_RUNTIME_DIR}/vchan-{name}.lock",
            os.O_CREAT | os.O_RDWR,
            0o644,
        )
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        os.close(fd)
        return None
    return fd


def _release_channel_lock(fd: Optional[int]) -> None:
    """Releases the per-channel lock of :func:`_acquire_channel_lock`."""
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _do_stop_sftp_channel(name: str) -> None:
    """Stops the socat bridge and the vchan server of one domain (as root).

    Best-effort: a missing pidfile, socket, or wrapper is not an error.
    The caller is responsible for the per-channel lock.
    """
    subprocess.run(
        [
            "start-stop-daemon",
            "--stop",
            "--pidfile",
            f"{SFTP_RUNTIME_DIR}/socat-{name}.pid",
            "--retry",
            "3",
        ],
        check=False,
    )
    subprocess.run(
        [
            "start-stop-daemon",
            "--stop",
            "--pidfile",
            f"{SFTP_RUNTIME_DIR}/vchan-{name}.pid",
            "--retry",
            "3",
        ],
        check=False,
    )
    try:
        os.remove(f"{SFTP_RUNTIME_DIR}/vchan-{name}.sock")
    except FileNotFoundError:
        pass
    try:
        os.remove(sandbox_wrapper_path(name))
    except FileNotFoundError:
        pass


def stop_sftp_channel(name: str) -> None:
    """Stops the socat bridge and the vchan server of one domain (as root).

    Serialized by the per-channel lock (see
    :func:`_acquire_channel_lock`): a stop never interleaves with a
    start (or another stop) of the same channel; the one-shot channels
    helper releases the lock at exit.

    Best-effort: a missing pidfile, socket, or wrapper is not an error.
    """
    fd = _acquire_channel_lock(name)
    try:
        _do_stop_sftp_channel(name)
    finally:
        _release_channel_lock(fd)


def start_sftp_channel(
    name: str,
    domid: int,
    mode: MountMode,
    uid: int,
    gid: int,
    ctx: SandboxContext,
) -> None:
    """Starts the socat bridge and the vchan server for one domain (as root).

    Every client connection is answered with a bubblewrap-sandboxed
    sftp-server (see bwrap_args): the per-session sandbox command line
    is stored in a per-domain wrapper script (written at start, removed
    at stop) because socat's address parser caps each parameter at 512
    bytes; the sandbox is still spawned per session by socat.

    The start is idempotent: the existing socat and vchan-socket-proxy
    instances (by pidfile) are stopped and the stale socket removed before
    starting, so a double start converges to one socat and one proxy per
    domain. The children's output (bind failures, sftp session errors) is
    redirected to a per-domain log.

    Serialized by the per-channel lock (see :func:`_acquire_channel_lock`):
    concurrent starts of the same channel (e.g. the boot double-start
    race) collapse into one stop/start sequence each, executed in order
    without interleaving; the one-shot channels helper releases the lock
    at exit. The liveness is re-checked under the lock after the stop:
    if the channel is still alive with the requested domid, the start is
    skipped (logged to the channel log); if it is alive with a different
    domid, it is stopped again and restarted (re-pin).

    The socat UNIX listener is started first: the vchan server connects to
    the socket that socat creates. The SFTP vchan channel data is shared in
    the xenstore namespace /local/domain/system/vchan/<domain>/sftp,
    readable by all DomUs.

    Raises:
        subprocess.CalledProcessError: if a start-stop-daemon call fails.
    """
    fd = _acquire_channel_lock(name)
    try:
        vchan_sock = f"{SFTP_RUNTIME_DIR}/vchan-{name}.sock"
        vchan_path = f"/local/domain/system/vchan/{name}/sftp"
        vchan_log = f"{SFTP_RUNTIME_DIR}/vchan-{name}.log"

        _do_stop_sftp_channel(name)

        # Re-check the liveness under the lock: a concurrent caller may
        # have left a live channel the stop did not take down.
        if sftp_channel_alive(name):
            live_domid = channel_vchan_domid(name)
            if live_domid == domid:
                _append_channel_log(
                    f"Channel {name} already alive (domid {domid}), skipping start"
                )
                return
            # Alive but pinned to another domid: stop it again so the
            # restart re-pins the channel to the requested domid.
            _do_stop_sftp_channel(name)

        # The wrapper keeps the socat EXEC address under the parser's 512-byte
        # parameter limit (see SANDBOX_WRAPPER_DIR).
        wrapper = write_sandbox_wrapper(name, bwrap_args(mode, uid, gid, ctx))

        subprocess.run(
            [
                "start-stop-daemon",
                "--start",
                "--background",
                "--make-pidfile",
                "--pidfile",
                f"{SFTP_RUNTIME_DIR}/socat-{name}.pid",
                "--stdout",
                vchan_log,
                "--stderr",
                vchan_log,
                "--exec",
                "/usr/bin/socat",
                "--",
                f"UNIX-LISTEN:{vchan_sock},fork",
                f'EXEC:"{wrapper}"',
            ],
            check=True,
        )
        subprocess.run(
            [
                "start-stop-daemon",
                "--start",
                "--background",
                "--make-pidfile",
                "--pidfile",
                f"{SFTP_RUNTIME_DIR}/vchan-{name}.pid",
                "--stdout",
                vchan_log,
                "--stderr",
                vchan_log,
                "--exec",
                "/usr/bin/vchan-socket-proxy",
                "--",
                "-m",
                "server",
                str(domid),
                vchan_path,
                vchan_sock,
            ],
            check=True,
        )
    finally:
        _release_channel_lock(fd)


class SysUsbController:
    """This class handles messages exchanged between sys-usb and the Dom0 or the other Domains

    The controller hosts the components published on
    :attr:`Topics.DISCOVER_COMPONENTS` (see :func:`__publish_component_states`):
    the disk controller, the input controller and the direct mount component
    (``safecor_direct_mount``), the SFTP channels of the direct USB mount.
    The state of the direct mount component is the single synchronization
    point of the feature (NFR-3): the business DomUs mount /media/usb when
    they are notified of its READY state.
    """

    __nb_mqtt_conn = 0
    __can_run = True
    __messages_queue = Queue()
    __read_files_queue = Queue()
    __copy_files_queue = Queue()
    __high_priority_messages = [
        Topics.LIST_DISKS,
        Topics.LIST_FILES,
        Topics.DISCOVER_COMPONENTS,
        Topics.PING,
        Topics.SYS_USB_CLEAR_QUEUES,
        Topics.MOUNT_FILE,
    ]

    def __init__(self, mqtt_client: MqttClient):
        self.mqtt_client = mqtt_client
        self.__disk_monitor = None
        self.__thread_read_files = threading.Thread(
            target=self.__read_files_worker, name="read_file_worker"
        )
        self.__thread_copy_files = threading.Thread(
            target=self.__copy_files_worker, name="copy_file_worker"
        )
        self.__thread_messages = threading.Thread(
            target=self.__message_worker, name="message_worker"
        )

        # State of the components hosted by this controller (published on
        # Topics.DISCOVER_COMPONENTS): the disk/input controllers share
        # __controller_state, the direct mount component carries the state
        # of the SFTP channels.
        self.__controller_state = ComponentState.READY
        self.__direct_mount_state = ComponentState.STARTING
        self.__sftp_channels: list[str] = []
        self.__channels_domids: dict[str, int] = {}
        self.__channels_thread_started = False
        self.__supervisor_thread_started = False

        # Shared XenStore connection (lazily created, stopped on shutdown).
        # Replaces the per-call XenStore() construction that flooded the Xen
        # WRL (wrl-flood-source-code FS-3/FS-5/FS-6/FS-7).
        self.__xs: Optional[XenStore] = None
        # Guards the lazy creation of the shared XenStore connection
        # (check-then-act race: two threads must not build two connections).
        self.__xs_lock = threading.Lock()
        # Per-domain watch state: name -> threading.Event (set when the
        # domid appears or changes in the Dom0 XenStore cache).
        self.__domid_watches: dict[str, threading.Event] = {}

        # One-shot my_config query (see __query_direct_mount_domains).
        # __my_config_query_lock pins the ownership of the two shared
        # fields below: at most one query is in flight at a time, and the
        # in-flight query owns the fields for the duration of publish+wait
        # (a concurrent caller blocks on the lock instead of issuing a
        # duplicate request).
        self.__my_config_result = None
        self.__my_config_event = threading.Event()
        self.__my_config_query_lock = threading.Lock()

        # The direct_mount domains of the topology (name, MountMode pairs),
        # answered by the one-shot my_config query: None = unknown (no
        # definitive answer yet — the supervisor retries the query once per
        # tick), [] = known empty (no direct_mount domain in the topology).
        # The two states must never be conflated: an unknown answer is not
        # "no domains" (the former `pairs = query() or []` treated a
        # timeout as an empty topology).
        self.__direct_mount_pairs: list[tuple[str, MountMode]] | None = None

    def __del__(self):
        self.__can_run = False

    def __get_xs(self) -> Optional[XenStore]:
        """Returns the shared XenStore connection, creating it on first use.

        A single connection is reused for the lifetime of the controller
        (wrl-flood-source-code FS-3/FS-5/FS-6/FS-7): the previous per-call
        ``XenStore()`` construction opened a new XenStore connection on every
        read, flooding the Xen WRL.  Returns ``None`` when XenStore is not
        available (import failure) or the connection cannot be established.

        Note: a dead shared connection stalls all consumers during the FS-1
        rebuild backoff (bounded, self-healing) — accepted trade-off vs
        per-call connections (wrl-flood-source-code).
        """
        if XenStore is None:
            return None
        with self.__xs_lock:
            if self.__xs is None:
                try:
                    self.__xs = XenStore()
                except Exception:
                    return None
        return self.__xs

    def start(self):
        self.mqtt_client.on_connected = self.__on_mqtt_connected
        self.mqtt_client.on_message = self.__on_mqtt_message

        self.mqtt_client.start()

        self.__can_run = True

    def stop(self):
        self.__can_run = False
        InputsDaemon().stop()
        self.__shutdown_direct_mount()
        self.__stop_xs()

    def __stop_xs(self) -> None:
        """Stops and releases the shared XenStore connection.

        Idempotent: safe to call multiple times (stop() and
        __shutdown_direct_mount both call it).  The XenStore reader thread
        is a daemon thread; stop() sets its flag so it exits cleanly.
        """
        if self.__xs is not None:
            try:
                self.__xs.stop()
            except Exception:
                pass
            self.__xs = None

    def __on_mqtt_connected(self):
        Logger().setup("USB controller", self.mqtt_client)
        Logger().debug("Starting Safecor disk controller")

        self.mqtt_client.subscribe(f"{Topics.LIST_DISKS}/request")
        self.mqtt_client.subscribe(f"{Topics.LIST_FILES}/request")
        self.mqtt_client.subscribe(f"{Topics.COPY_FILE}/request")
        self.mqtt_client.subscribe(f"{Topics.READ_FILE}/request")
        self.mqtt_client.subscribe(f"{Topics.DELETE_FILE}/request")
        self.mqtt_client.subscribe(f"{Topics.MOUNT_FILE}/request")
        self.mqtt_client.subscribe(f"{Topics.UNMOUNT}/request")
        # self.mqtt_client.subscribe(f"{Topics.BENCHMARK}/request")
        self.mqtt_client.subscribe(f"{Topics.FILE_FINGERPRINT}/request")
        self.mqtt_client.subscribe(f"{Topics.CREATE_FILE}/request")
        self.mqtt_client.subscribe(f"{Topics.DISCOVER_COMPONENTS}/request")
        self.mqtt_client.subscribe(f"{Topics.PING}/request")
        self.mqtt_client.subscribe(f"{Topics.SYS_USB_CLEAR_QUEUES}/request")
        # Response of the one-shot my_config query (see
        # __query_direct_mount_domains): intercepted in __on_mqtt_message
        self.mqtt_client.subscribe(f"{Topics.MY_CONFIG}/response")

        # Démarrage de la surveillance des entrées
        if not NO_INPUTS_MONITORING:
            InputsDaemon().start(self.mqtt_client)

        # ControleurBenchmark().setup(self.mqtt_client)
        # Start threads
        self.__thread_read_files.start()
        self.__thread_copy_files.start()
        self.__thread_messages.start()

        self.__disk_monitor = DiskMonitor(Constants.USB_MOUNT_POINT, self.mqtt_client)
        threading.Thread(target=self.__disk_monitor.start).start()

        self.__handle_discover_components()

        # Start the SFTP channels of the direct_mount domains in a
        # dedicated thread: the one-shot my_config query is a bounded wait,
        # allowed outside of the MQTT callbacks (NFR-1).
        if not self.__channels_thread_started:
            self.__channels_thread_started = True
            threading.Thread(
                target=self.__start_direct_mount_channels,
                name="direct_mount_channels",
                daemon=True,
            ).start()

        # Supervisor thread: periodically reconciles channels against live
        # domid cache, starts missing ones, re-pins on domid change,
        # re-pins on server death (idempotent).
        if not self.__supervisor_thread_started:
            self.__supervisor_thread_started = True
            threading.Thread(
                target=self.__channel_supervisor,
                name="channel_supervisor",
                daemon=True,
            ).start()

    def __on_mqtt_message(self, topic: str, payload: dict):
        # Logger().debug("Message received : topic={}, payload={}".format(topic, payload))

        # The my_config response is consumed by the direct mount channel
        # thread (one-shot query): route it here, before the queue, so the
        # callback stays non-blocking (NFR-1).
        if topic == f"{Topics.MY_CONFIG}/response":
            if self.__accept_my_config_response(payload):
                self.__my_config_result = payload
                self.__my_config_event.set()
            return

        base_topic, _ = topic.rsplit("/", 1)

        # Some messages have a high priority, we don't put them into the queue
        # These tasks should only be small tasks, otherwise they go in the queue
        if base_topic in self.__high_priority_messages:
            threading.Thread(target=self.__handle_message(base_topic, payload)).start()
            return

        self.__messages_queue.put((base_topic, payload))

    def __message_worker(self):
        # Logger().debug("Handle message {}".format(topic))

        while self.__can_run:
            if not self.__messages_queue.empty():
                message = self.__messages_queue.get()  # We get a tuple
                topic = message[0]
                payload = message[1]

                self.__handle_message(topic, payload)

            time.sleep(0.1)

    ####
    # Traitement des commandes
    #
    def __handle_message(self, topic: str, payload: dict):
        if topic == Topics.LIST_DISKS:
            self.__handle_list_disks(topic)
        elif topic == Topics.LIST_FILES:
            self.__handle_list_files(topic, payload)
        elif topic == Topics.COPY_FILE:
            self.__handle_copy_file(topic, payload)
        elif topic == Topics.READ_FILE:
            self.__handle_read_file(topic, payload)
        # elif topic == Topics.DELETE_FILE:
        #    self.__handle_remove_file(topic, payload)
        elif topic == Topics.BENCHMARK:
            self.__handle_benchmark(topic, payload)
        elif topic == Topics.FILE_FINGERPRINT:
            self.__handle_file_fingerprint(topic, payload)
        elif topic == Topics.CREATE_FILE:
            self.__handle_create_file(topic, payload)
        elif topic == Topics.DISCOVER_COMPONENTS:
            self.__handle_discover_components()
        elif topic == Topics.DELETE_FILE:
            self.__handle_delete_file(payload)
        elif topic == Topics.PING:
            self.__handle_ping(payload)
        elif topic == Topics.SYS_USB_CLEAR_QUEUES:
            self.__handle_clear_queue()
        elif topic == Topics.MOUNT_FILE:
            self.__handle_mount_file(payload)
        elif topic == Topics.UNMOUNT:
            self.__handle_unmount(payload)

    def __handle_list_disks(self, topic: str) -> None:
        Logger().debug("Disks list requested")

        # Get list of mount points
        disks = FileHelper.get_disks_list()
        # print(disks)

        # Génère la réponse
        response = ResponseFactory.create_response_disks_list(disks)
        self.mqtt_client.publish(f"{topic}/response", response)

    def __handle_list_files(self, topic: str, payload: dict) -> None:
        # Verify the arguments
        if not MqttHelper.check_payload(payload, ["disk", "recursive", "from_dir"]):
            Logger().error(f"Missing arguments for {topic}")
            return

        disk = payload.get("disk", "")
        recursive = payload.get("recursive", False)
        from_dir = payload.get("from_dir", "")
        name_filter = payload.get("name_filter", None)

        if disk == Constants.STR_REPOSITORY:
            return

        # Get the files list
        files = FileHelper.get_files_list(disk, recursive, from_dir, name_filter)

        # Generate the response
        response = ResponseFactory.create_response_list_files(disk, files)
        self.mqtt_client.publish(f"{topic}/response", response)

    def __handle_read_file(self, topic: str, payload: dict):
        # La copie de fichier consiste à lire le fichier depuis le support externe
        # et à le placer dans le dépôt du système.
        # Une empreinte est calculée lors de la copie et transmise dans la réponse
        # Cette fonction est réentrante, le système gère le nombre de copies parallèles
        # en fonction des ressources disponibles.
        # Les arguments de la commande sont :
        # - nom_fichier au format disk:filename
        # - nom_disque_destination
        if not MqttHelper.check_payload(payload, ["disk", "filepath"]):
            Logger().error(f"Missing argument(s) for the command {topic}")
            return

        source_disk = payload.get("disk", "")
        filepath = payload.get("filepath", "")
        repository_path: str = Constants.DOMU_REPOSITORY_PATH

        # source_location = f"{Constants.USB_MOUNT_POINT}/{source_disk}"
        mount_point = FileHelper.get_mount_point(source_disk)
        # source_location = f"{Constants.USB_MOUNT_POINT}/{source_disk}"
        source_fingerprint = FileHelper.calculate_fingerprint(
            f"{mount_point}/{filepath}"
        )

        dest_parent_path = Path(f"{repository_path}/{filepath}").parent
        if not dest_parent_path.exists():
            # print(f"Create directory {dest_parent_path} in {mount_point}")
            os.makedirs(dest_parent_path.as_posix(), exist_ok=True)

        self.__read_files_queue.put(
            {
                "source_location": mount_point,
                "source_disk": source_disk,
                "filepath": filepath,
                "repository_path": repository_path,
                "source_fingerprint": source_fingerprint,
            }
        )
        # self.task_runner.run_task(self.__do_read_file, args=(source_location, source_disk, filepath, repository_path, source_fingerprint,))

    # def __handle_remove_file(self, topic:str, payload: dict):
    # Logger().error("The command remove file is not implemented")
    # Not implemented on sys-usb
    #    pass

    def __handle_copy_file(self, topic: str, payload: dict):
        if not MqttHelper.check_payload(payload, ["disk", "filepath", "destination"]):
            Logger().error(f"Missing arguments for the request {topic}")
            return

        source_disk = payload.get("disk", "")
        filepath = payload.get("filepath", "")
        target_disk = payload.get("destination", "")

        source_location = f"{Constants.USB_MOUNT_POINT}/{source_disk}"
        destination_location = f"{Constants.USB_MOUNT_POINT}/{target_disk}"

        try:
            self.__copy_files_queue.put(
                {
                    "source_location": source_location,
                    "source_disk": source_disk,
                    "filepath": filepath,
                    "target_disk": target_disk,
                    "destination_location": destination_location,
                }
            )
            # self.task_runner.run_task(self.__do_copy_file, args=(source_location, filepath, target_disk, destination_location,))
        except Exception:
            Logger().error(
                f"An error occured while copying the file {filepath} on {target_disk}"
            )

        # FichierHelper.copy_file(disk, filepath, destination_folder)

    def __handle_benchmark(self, topic: str, payload: dict):
        module = payload.get("module")

        if module is None:
            Logger().error(f"Argument missing: module. Topic is {topic}")
            return

    def __handle_file_fingerprint(self, topic: str, payload: dict):
        disk = payload.get("disk")
        filepath = payload.get("filepath")

        if disk is not None and disk == Constants.STR_REPOSITORY:
            # Ignored
            return

        if disk is None:
            Logger().error(f"fArgument missing: disk. Topic is {topic}")
            return

        if filepath is None:
            Logger().error(f"Argument missing: filepath. Topic is {topic}")
            return

        Logger().debug(
            f"Calculate fingerprint of the file {filepath} on the disk {disk}"
        )

        mount_point = Constants.USB_MOUNT_POINT
        fingerprint = FileHelper.calculate_fingerprint(
            f"{mount_point}/{disk}/{filepath}"
        )

        Logger().info(
            f"The fingerprint of the file {disk} on the disk {filepath} is {fingerprint}"
        )

        response = ResponseFactory.create_response_file_fingerprint(
            filepath, disk, fingerprint
        )
        self.mqtt_client.publish(f"{topic}/response", response)

    def __handle_create_file(self, topic: str, payload: dict):
        disk = payload.get("disk", "")
        filepath = payload.get("filepath", "")
        base64_data = payload.get("data", "")

        if not MqttHelper.check_payload(payload, ["disk", "filepath", "data"]):
            Logger().error("Missing argument in the create_file command")
            return

        if disk == Constants.STR_REPOSITORY:
            # Ignored
            return

        decoded = base64.b64decode(base64_data)

        # Check if data were compressed, and uncompress if needed
        compressed = payload.get("compressed", False)
        if compressed:
            data = zlib.decompress(decoded)
        else:
            data = decoded

        mount_point = Constants.USB_MOUNT_POINT
        complete_filepath = f"{mount_point}/{disk}/{filepath}"

        Logger().debug(
            f"Create a file {filepath} of size {len(data)} octets on disk {disk}"
        )

        try:
            with open(complete_filepath, "wb") as f:
                f.write(data)
            f.close()
        except Exception as e:
            Logger().error(
                f"An error occured while writing to file {complete_filepath}"
            )
            Logger().error(str(e))

            response = ResponseFactory.create_response_create_file(
                filepath, disk, "", False
            )
            self.mqtt_client.publish(f"{topic}/response", response)
            return

        # On envoie la notification de succès
        fingerprint = FileHelper.calculate_fingerprint(complete_filepath)
        response = ResponseFactory.create_response_create_file(
            complete_filepath, disk, fingerprint, True
        )
        self.mqtt_client.publish(f"{topic}/response", response)

    def __handle_discover_components(self) -> None:
        # Reports the current state of the direct mount component (not a
        # hardcoded READY), so the diagnostics show the channel progress.
        self.__publish_component_states()

    def __publish_component_states(self) -> None:
        """Publishes the state of the components hosted by this controller.

        The direct mount component (``safecor_direct_mount``) carries the
        current state of the SFTP channels: STARTING until the channel
        start pass completed for every direct_mount domain (channels started
        and verified alive), READY only when all channels are alive (otherwise
        the component stays STARTING with an error naming the failed domains
        — recovery by restarting the controller service), OFF on shutdown.
        Channel-lifecycle events are also recorded to /var/log/safecor/direct-mount.log.
        It is the single synchronization point of the direct USB mount
        (NFR-3): the business DomUs react to its notification (READY => mount,
        OFF => unmount) instead of polling.
        """
        comp1 = ResponseFactory.create_entry_component_state(
            Constants.SAFECOR_DISK_CONTROLLER,
            "System disk controller",
            "sys-usb",
            self.__controller_state,
            "core",
        )
        comp2 = ResponseFactory.create_entry_component_state(
            Constants.SAFECOR_INPUT_CONTROLLER,
            "Input controller",
            "sys-usb",
            self.__controller_state,
            "core",
        )
        comp3 = ResponseFactory.create_entry_component_state(
            Constants.SAFECOR_DIRECT_MOUNT,
            "Direct USB mount",
            "sys-usb",
            self.__direct_mount_state,
            "core",
        )

        payload = ResponseFactory.create_response_component_state([comp1, comp2, comp3])

        try:
            self.mqtt_client.publish(f"{Topics.DISCOVER_COMPONENTS}/response", payload)
        except Exception as e:
            Logger().error(f"Could not publish the component states: {e}")

    def __handle_delete_file(self, payload):
        if not MqttHelper.check_payload(payload, ["disk", "filepath"]):
            Logger().error(
                f"The command {Topics.DELETE_FILE} misses argument(s)", "sys-usb"
            )
            return

        disk = payload["disk"]

        if disk == Constants.STR_REPOSITORY:
            # This file is the repository so we ignore it
            return

        filepath = payload["filepath"]
        # mount_point = Constants.USB_MOUNT_POINT
        mount_point = FileHelper.get_mount_point(disk)
        storage_filepath = f"{mount_point}/{filepath}"

        if not FileHelper().remove_file(storage_filepath):
            Logger().error(f"Removal of file {filepath} from the disk {disk} failed")
        else:
            notif = NotificationFactory.create_notification_deleted_file(disk, filepath)
            self.mqtt_client.publish(Topics.DELETED_FILE, notif)
            Logger().info(f"Removed file {filepath} from the disk {disk}")

    def __handle_ping(self, payload):
        ping_id = payload.get("id", "")
        data = payload.get("data", "")
        sent_at = payload.get("sent_at", "")

        payload = ResponseFactory.create_response_ping(
            ping_id, "sys-usb", data, sent_at
        )

        self.mqtt_client.publish(f"{Topics.PING}/response", payload)

    ####
    # Direct USB mount (SFTP channels)
    #
    def __set_direct_mount_state(self, state: ComponentState) -> None:
        """Updates the state of the direct mount component and publishes it."""
        self.__direct_mount_state = state
        self.__log_channel_event(f"Direct USB mount component state -> {state.value}")
        self.__publish_component_states()

    def __accept_my_config_response(self, payload: dict) -> bool:
        """Returns True if a my_config response is the one we asked for.

        The my_config response topic is shared by all requesters of the
        bus: the full topology (which the controller requests without a
        domain filter) lists ``sys-usb`` and every direct-mount domain,
        while a response filtered for another domain lists that domain
        alone (e.g. filtering for ``sys-usb`` yields ``sys-usb`` only).
        The ``direct_mount_domains`` field is computed globally and never
        filtered, so requiring it to be fully present alongside ``sys-usb``
        reliably discriminates the full topology from a filtered response.

        A malformed payload (a non-dict domain entry, a non-iterable
        field) is not accepted: the in-flight query times out and the
        topology stays unknown (the supervisor retries the query on its
        next tick).
        """
        try:
            domain_names = {d.get("name") for d in payload.get("domains", [])}
            if "sys-usb" not in domain_names:
                return False
            return domain_names >= set(payload.get("direct_mount_domains", []))
        except (AttributeError, TypeError):
            Logger().error(
                "Malformed my_config response payload "
                f"({payload!r}), the topology stays unknown"
            )
            return False

    def __query_direct_mount_domains(self) -> list[tuple[str, MountMode]] | None:
        """One-shot my_config query: the direct_mount domains of the topology.

        Publishes the request on the controller's own client and waits
        (bounded by MY_CONFIG_QUERY_TIMEOUT) for the response, which is
        routed here by __on_mqtt_message. The bounded wait runs in the
        channel thread, so it does not block the MQTT callbacks (NFR-1).

        The call is serialized by __my_config_query_lock: at most one query
        is in flight at a time, and the in-flight query owns the shared
        __my_config_result / __my_config_event fields (a concurrent caller
        blocks on the lock instead of issuing a duplicate request).

        Returns:
            The (name, MountMode) pairs of the enabled domains, or None if
            no definitive answer arrived in time, or if the answer is
            malformed (cannot be parsed, an error is logged) (NFR-3: no
            retry).
        """
        with self.__my_config_query_lock:
            self.__my_config_result = None
            self.__my_config_event.clear()
            self.mqtt_client.publish(f"{Topics.MY_CONFIG}/request", {})
            if not self.__my_config_event.wait(timeout=MY_CONFIG_QUERY_TIMEOUT):
                return None
            if self.__my_config_result is None:
                return None
            try:
                return parse_direct_mount_domains(self.__my_config_result)
            except Exception as e:
                # A malformed topology answer is not a definitive answer:
                # the cache stays unknown (None) and the caller (the
                # startup thread or the supervisor) retries the query on
                # its next pass.
                self.__log_channel_event(
                    f"The my_config answer could not be parsed ({e}): "
                    f"{self.__my_config_result!r}; the direct_mount "
                    "domains are still unknown",
                    level="error",
                )
                return None

    def __log_channel_event(self, message: str, level: str = "info") -> None:
        """Emits a channel-lifecycle event through Logger and the local log file.

        Publishes through the existing Logger (MQTT bus, ephemeral) at the
        given level (default info) and appends a timestamped line to
        /var/log/safecor/direct-mount.log (persistent, best-effort). A failed
        local write never raises -- a write error is silently ignored so it
        never breaks the controller.
        """
        if level == "error":
            Logger().error(message)
        elif level == "warning":
            Logger().warning(message)
        else:
            Logger().info(message)
        _append_channel_log(message)

    def __read_cached_domid(self, name: str) -> Optional[int]:
        """Reads a domain's domid from the Dom0 convenience cache.

        The cache at ``/local/domain/system/domids/<name>`` is the
        authoritative domid source for a DomU (ADR 0006), read through the
        shared XenStore connection (no CLI subprocess, no per-call
        connection — wrl-flood-source-code FS-3/FS-5).  Non-blocking
        (NFR-1 compliant): a single read, ``None`` when the entry is not
        present or XenStore is unavailable.
        """
        xs = self.__get_xs()
        if xs is None:
            return None
        try:
            raw = xs.read("system", f"domids/{name}")
            if raw:
                return int(raw.strip())
        except Exception:
            pass
        return None

    def __register_domid_watch(self, name: str) -> None:
        """Registers a XenStore watch on the domain's domid cache entry.

        The watch is idempotent: calling it again for the same domain is a
        no-op (the XenStore monitor re-synchronizes watches internally).
        The callback runs on the XenStore reader thread: it updates the
        cached domid and sets the per-domain event so that a concurrent
        ``__wait_for_domid`` call is released immediately (wrl-flood-source-
        code FS-3: watch-driven update instead of 1 s polling).
        """
        if name in self.__domid_watches:
            return
        event = threading.Event()
        self.__domid_watches[name] = event

        def _on_domid_change(raw: Optional[str]) -> None:
            if raw is not None:
                try:
                    self.__channels_domids[name] = int(raw.strip())
                except (ValueError, AttributeError):
                    return
            event.set()

        xs = self.__get_xs()
        if xs is None:
            return
        try:
            xs.monitor("system", f"domids/{name}", name, _on_domid_change)
        except Exception:
            pass

    def __wait_for_domid(self, name: str, timeout: float = 60.0) -> int | None:
        """Waits for a domain's domid (watch-driven, bounded timeout).

        Runs in the dedicated channel thread (blocking is allowed).
        First checks the cache; if the domid is not present, registers a
        XenStore watch (if not already registered), then performs a single
        initial read of the Dom0 domid cache: on a normal boot Dom0 has
        already registered the domid (at domain creation, before the
        channel thread arms the watch) and the watch never fires (a XenStore
        watch only triggers on change), so the initial read is the only
        way to obtain an already-present domid.  The watch covers the late
        appearance on slow boots: if the initial read finds nothing, blocks
        on the per-domain event until the watch fires or *timeout* elapses.
        Returns the domid when found, or None on timeout.

        Replaces the previous 1 s polling loop (wrl-flood-source-code
        FS-3/FS-5/FS-6/FS-7): the XenStore watch delivers the domid
        change immediately without repeated XenStore reads.
        """
        domid = self.__channels_domids.get(name)
        if domid is not None:
            return domid
        self.__register_domid_watch(name)
        domid = self.__read_cached_domid(name)
        if domid is not None:
            self.__channels_domids[name] = domid
            return domid
        event = self.__domid_watches.get(name)
        if event is not None:
            event.wait(timeout)
            event.clear()
        return self.__channels_domids.get(name)

    def __start_direct_mount_channels(self) -> None:
        """Starts the SFTP channels of the direct_mount domains (dedicated thread).

        The my_config query is one-shot (NFR-3): the topology is asked once.
        If a definitive answer arrives (possibly empty), it is stored in the
        pair cache (``__direct_mount_pairs``) and every later reconciliation
        (supervisor, liveness checks) runs from that cache — the query is
        never issued again. If no answer arrives in time (timeout), the cache
        stays unknown (None) and the channel supervisor takes over: it
        retries the query once per tick until the topology is known, then
        starts the channels itself. The domid of each domain is fetched with
        a bounded wait (watch-driven, 60 s per domain timeout): Dom0
        registers the domids at domain creation, which may happen after the
        channel thread begins on slow boots.  The XenStore watch delivers
        the domid change immediately (wrl-flood-source-code FS-3).
        If a domid is not found after the timeout, the channel is skipped with
        an ERROR event naming the domain, and the component stays STARTING.
        After all channels are started, a liveness verification (pidfiles +
        socket, ~1 s settle) runs; if it fails the channel is marked failed.
        READY is published only when every channel has started and is alive;
        otherwise the component stays STARTING with an ERROR event summarizing
        the failed domains (the supervisor re-checks and publishes READY as
        soon as all channels are alive). Each channel-lifecycle event is
        logged both to the MQTT Logger and to
        /var/log/safecor/direct-mount.log (best-effort).
        """
        pairs = self.__query_direct_mount_domains()
        if pairs is None:
            self.__log_channel_event(
                "The direct_mount domains could not be determined "
                "(my_config timeout); the channel supervisor will retry the "
                "query until the topology is known",
                level="warning",
            )
            return
        # The topology is now known for the process lifetime: the supervisor
        # reconciles from this cache and never queries again (NFR-3).
        self.__direct_mount_pairs = pairs

        if not pairs:
            self.__log_channel_event("No domain with direct_mount in the topology")
            self.__set_direct_mount_state(ComponentState.READY)
            return

        # Arm the XenStore watches for every direct_mount domain so that
        # __wait_for_domid is released immediately when a domid appears
        # (wrl-flood-source-code FS-3).
        for name, _ in pairs:
            self.__register_domid_watch(name)

        failures: list[str] = []

        for name, mode in pairs:
            domid = self.__wait_for_domid(name)
            if domid is None:
                self.__log_channel_event(
                    f"No domid found for domain {name} after timeout, "
                    f"its SFTP channel is skipped",
                    level="error",
                )
                failures.append(name)
                continue
            self.__log_channel_event(
                f"Starting the SFTP channel for {name} (domid {domid}, "
                f"mode {mode.value})"
            )
            if not self.__run_channels_helper(
                {"action": "start", "name": name, "domid": domid, "mode": mode.value}
            ):
                self.__log_channel_event(
                    f"Starting the SFTP channel for {name} failed (helper error)",
                    level="error",
                )
                failures.append(name)
                continue
            # Liveness verification: wait for settle, then check pidfiles + socket.
            time.sleep(1)
            verified = True
            for kind in ("socat", "vchan"):
                pidfile = f"{SFTP_RUNTIME_DIR}/{kind}-{name}.pid"
                try:
                    pid = int(Path(pidfile).read_text().strip())
                except (OSError, ValueError):
                    verified = False
                    break
                if not os.path.exists(f"/proc/{pid}"):
                    verified = False
                    break
            if kind == "vchan" and not os.path.exists(
                f"{SFTP_RUNTIME_DIR}/vchan-{name}.sock"
            ):
                verified = False
            if not verified:
                self.__log_channel_event(
                    f"Starting the SFTP channel for {name} failed "
                    f"(liveness verification)",
                    level="error",
                )
                failures.append(name)
                continue
            self.__sftp_channels.append(name)

        if failures:
            self.__log_channel_event(
                f"SFTP channel start completed with failures: "
                f"{', '.join(failures)} — component stays STARTING",
                level="error",
            )
            # Do NOT set READY; stay STARTING.
        else:
            self.__log_channel_event(
                "All SFTP channels started and verified alive — component READY"
            )
            self.__set_direct_mount_state(ComponentState.READY)

    def __run_channels_helper(self, spec: dict) -> bool:
        """Runs the root channels helper (through doas) with a JSON spec.

        The helper starts or stops the socat bridge and the vchan server of
        one domain (see start_sftp_channel / stop_sftp_channel). It runs as
        root because the per-session sftp sandbox needs a root parent to
        drop to the SFTP service account; the controller user is granted
        this single command in the doas configuration.

        Returns:
            True if the helper exited successfully.
        """
        try:
            result = subprocess.run(
                ["/usr/bin/doas", DM_CHANNELS_HELPER, json.dumps(spec)],
                capture_output=True,
                text=True,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as e:
            Logger().error(f"Could not run the channels helper: {e}")
            return False

        if result.returncode != 0:
            Logger().error(
                f"The channels helper failed (spec {spec}): {result.stderr.strip()}"
            )
            return False
        return True

    def __stop_direct_mount_channels(self) -> None:
        """Stops the SFTP channels (best-effort, through the root helper)."""
        for name in list(self.__sftp_channels):
            self.__run_channels_helper({"action": "stop", "name": name})
        self.__sftp_channels.clear()
        self.__channels_domids.clear()

    def __channel_supervisor(self) -> None:
        """Periodic supervisor for the SFTP channels.

        Runs every ``CHANNEL_SUPERVISOR_INTERVAL`` seconds. The tick works
        from the pair cache (``__direct_mount_pairs``), which holds the
        direct_mount domains answered by the one-shot my_config query
        (NFR-3):

        - **Unknown topology (None)** — the startup-time query timed out.
          The supervisor issues exactly one my_config query per tick (the
          queries are serialized by ``__my_config_query_lock``: at most one
          in flight) and keeps the cache unknown on a timeout or a
          malformed (unparseable) answer (an error or warning is logged).
          A definitive answer — possibly empty — is cached for the process
          lifetime and the query is never issued again.
        - **Known topology (list, possibly empty)** — the cached domids are
          refreshed from the Dom0 XenStore cache, the channels are
          reconciled against the live state, and READY is published as soon
          as every channel has a domid and is alive.

        The tick body is wrapped in a try/except: a failed tick is logged
        and the periodic reconciliation continues (the supervisor thread
        never dies from a transient error).

        For each tracked channel the reconcile checks that the cached domid
        still matches the live domid in XenStore. If a channel has stopped
        (vchan server exit) the supervisor detects the death and restarts it
        with the current domid. If a channel's domain has disappeared the
        channel is gracefully stopped.

        This is the **self-heal** path for issue #275: when a CORE domain
        (e.g. sys-usb) restarts itself, the vchan server on Dom0 is pinned to
        the old domid and dies. The supervisor detects the death, resolves the
        new live domid, and restarts the channel with the correct domid so
        that the direct mount feature recovers without manual intervention.
        """
        while self.__can_run:
            try:
                pairs = self.__direct_mount_pairs
                if pairs is None:
                    pairs = self.__query_direct_mount_domains()
                    if pairs is None:
                        self.__log_channel_event(
                            "The direct_mount domains are still unknown "
                            "(my_config timeout); retrying the query",
                            level="warning",
                        )
                    else:
                        self.__direct_mount_pairs = pairs
                        self.__log_channel_event(
                            f"Direct_mount domains determined: "
                            f"{[name for name, _ in pairs]}"
                        )
                if pairs is not None:
                    # Update domids BEFORE reconcile so that a freshly
                    # rebooted channel is restarted with the correct
                    # domid, not the stale one.
                    self.__update_cached_domids(pairs)
                    self.__reconcile_channels(pairs)
                    self.__check_direct_mount_ready(pairs)
            except Exception as e:
                # A tick must never kill the supervisor thread: log the
                # error and keep the periodic reconciliation running (the
                # next tick retries the query and/or the reconcile).
                self.__log_channel_event(
                    f"The channel supervisor tick failed: {e}",
                    level="error",
                )
            time.sleep(CHANNEL_SUPERVISOR_INTERVAL)

    def __update_cached_domids(self, pairs: list[tuple[str, MountMode]]) -> None:
        """Ensures XenStore watches are armed for every direct_mount domain.

        The domid cache is now updated by the XenStore watch callbacks
        (``__register_domid_watch``) instead of periodic reads
        (wrl-flood-source-code FS-3/FS-5/FS-6/FS-7).  This method is a
        no-op when the watches are already armed; it registers a watch for
        any domain that does not have one yet (e.g. the topology was
        learned by the supervisor after the startup thread already ran).

        ``pairs`` is the cached direct_mount topology (see
        ``__channel_supervisor``) — the topology is known, so no my_config
        query is issued here.
        """
        for name, _ in pairs:
            self.__register_domid_watch(name)

    def __reconcile_channels(self, pairs: list[tuple[str, MountMode]]) -> None:
        """Reconciles active channels against live Xenstore.

        ``pairs`` is the cached direct_mount topology (see
        ``__channel_supervisor``) — the topology is known, so no my_config
        query is issued here.

        For every domain name in the cached domids map:

        1. **Channel dead** – the vchan server has died (e.g. old domid no
           longer exists). Stop+start the channel with the current live domid
           and its topology mode.

        2. **Channel alive but domid changed** – a domain has restarted.
           Re-pin the channel with the new domid (stop+start via the helper).

        3. **Channel alive** – nothing to do.

        4. **Domain not tracked** – it has a direct_mount in the topology but
           no channel yet. Start it with the topology mode.
        """
        # Build a live-domid map so we can detect domid changes.
        live_domids: dict[str, int] = {}
        for name, _ in pairs:
            domid = self.__channels_domids.get(name)
            if domid is not None:
                live_domids[name] = domid

        # Resolve the mode for each direct-mount domain once (used by both
        # the dead-channel restart and the missing-channel start branches).
        mode_map: dict[str, str] = {}
        for name, mode in pairs:
            mode_map[name] = mode.value

        for name in list(live_domids.keys()):
            cached_domid = live_domids[name]
            if cached_domid is None:
                continue

            channel_alive = self.__is_channel_alive(name, cached_domid)

            if channel_alive:
                # Re-pin on domid change (issue #275, run-20 §3).
                channel_domid = self.__get_channel_domid(name)
                if channel_domid is None:
                    # Unparseable cmdline → treat conservatively as dead
                    # (don't risk leaving a channel pinned to a stale domid).
                    channel_alive = False
                elif channel_domid != cached_domid:
                    self.__log_channel_event(
                        f"Re-pinning channel for {name}: "
                        f"domid {channel_domid} → {cached_domid}"
                    )
                    if self.__run_channels_helper(
                        {
                            "action": "start",
                            "name": name,
                            "domid": cached_domid,
                            "mode": mode_map.get(name, MountMode.RW.value),
                        }
                    ):
                        self.__log_channel_event(
                            f"Channel for {name} re-pinned successfully "
                            f"(domid {cached_domid})"
                        )
                    else:
                        self.__log_channel_event(
                            f"Failed to re-pin channel for {name} "
                            f"(domid {cached_domid})",
                            level="error",
                        )
                    continue

            if not channel_alive:
                self.__log_channel_event(
                    f"Channel for {name} is dead (domid {cached_domid}), restarting"
                )
                if self.__run_channels_helper(
                    {
                        "action": "start",
                        "name": name,
                        "domid": cached_domid,
                        "mode": mode_map.get(name, MountMode.RW.value),
                    }
                ):
                    if name not in self.__sftp_channels:
                        self.__sftp_channels.append(name)
                    self.__log_channel_event(
                        f"Channel for {name} restarted successfully "
                        f"(domid {cached_domid})"
                    )
                else:
                    self.__log_channel_event(
                        f"Failed to restart channel for {name} (domid {cached_domid})",
                        level="error",
                    )

        # Check for domains that have direct_mount but no channel yet.
        for name, _ in pairs:
            if name not in self.__sftp_channels:
                live_domid = self.__channels_domids.get(name)
                if live_domid is not None:
                    mode = mode_map.get(name, MountMode.RW.value)
                    self.__log_channel_event(
                        f"Missing channel for {name} (domid {live_domid}), starting"
                    )
                    if self.__run_channels_helper(
                        {
                            "action": "start",
                            "name": name,
                            "domid": live_domid,
                            "mode": mode,
                        }
                    ):
                        self.__sftp_channels.append(name)
                        self.__channels_domids[name] = live_domid
                        self.__log_channel_event(
                            f"Channel for {name} started (domid {live_domid})"
                        )

    def __check_direct_mount_ready(self, pairs: list[tuple[str, MountMode]]) -> None:
        """Publishes READY once every channel has a domid and is alive.

        Called by the channel supervisor after the domids have been
        refreshed and the channels reconciled (see
        ``__channel_supervisor``). The transition is idempotent: if the
        component is already READY (the startup thread verified the
        channels right after starting them) nothing happens.

        A known empty topology (``pairs == []``) is READY immediately.
        Otherwise every pair must have a cached domid and its channel must
        pass the liveness verification (``__is_channel_alive``) — this is
        what releases the component from STARTING when the startup-time
        my_config query timed out and the supervisor recovered the
        topology (issue #275, run-21).
        """
        if self.__direct_mount_state == ComponentState.READY:
            return
        if not pairs:
            self.__log_channel_event(
                "No domain with direct_mount in the topology — component READY"
            )
            self.__set_direct_mount_state(ComponentState.READY)
            return
        for name, _ in pairs:
            domid = self.__channels_domids.get(name)
            if domid is None or not self.__is_channel_alive(name, domid):
                return
        self.__log_channel_event("All SFTP channels are alive — component READY")
        self.__set_direct_mount_state(ComponentState.READY)

    def __is_channel_alive(self, name: str, expected_domid: int) -> bool:
        """Returns True if the vchan server of *name* is alive.

        Checks the boot-time liveness verification (socat pidfile, vchan
        pidfile, and socket) that runs at channel start, through the
        module-level :func:`sftp_channel_alive`.

        Args:
            name: Domain name (used to locate pidfiles and socket).
            expected_domid: Not used here — kept for API compatibility.

        Returns:
            True if the channel is alive.
        """
        return sftp_channel_alive(name)

    def __get_channel_domid(self, name: str) -> int | None:
        """Extract the domid from the vchan server process command line.

        Module-level implementation in :func:`channel_vchan_domid`.

        Returns:
            The domid as an integer, or **None** if the process is gone or
            the command line cannot be parsed.  An unparseable cmdline is
            treated conservatively: the caller will restart the channel
            rather than risk leaving it pinned to a stale domid.
        """
        return channel_vchan_domid(name)

    def __shutdown_direct_mount(self) -> None:
        """Publishes the components OFF and stops the SFTP channels (best-effort).

        Logs the transition to the local log file (/var/log/safecor/direct-mount.log).
        """
        self.__controller_state = ComponentState.OFF
        self.__direct_mount_state = ComponentState.OFF
        self.__log_channel_event("Direct USB mount component state -> off (shutdown)")
        self.__publish_component_states()
        self.__stop_direct_mount_channels()

    def __read_files_worker(self):
        while self.__can_run:
            if not self.__read_files_queue.empty():
                next_file = self.__read_files_queue.get()
                source_location = next_file.get("source_location", "")
                source_disk = next_file.get("source_disk", "")
                filepath = next_file.get("filepath", "")
                repository_path = next_file.get("repository_path", "")
                source_fingerprint = next_file.get("source_fingerprint", "")
                self.__do_read_file(
                    source_location,
                    source_disk,
                    filepath,
                    repository_path,
                    source_fingerprint,
                )

            time.sleep(0.1)

    def __copy_files_worker(self):
        while self.__can_run:
            if not self.__copy_files_queue.empty():
                next_file = self.__copy_files_queue.get()
                source_location = next_file.get("source_location", "")
                filepath = next_file.get("filepath", "")
                target_disk = next_file.get("target_disk", "")
                destination_location = next_file.get("destination_location", "")
                self.__do_copy_file(
                    source_location, filepath, target_disk, destination_location
                )

            time.sleep(0.1)

    def __do_read_file(
        self,
        source_location: str,
        source_disk: str,
        filepath: str,
        repository_path: str,
        source_fingerprint: str,
    ):
        # self.__debug_threads()

        dest_fingerprint = FileHelper.copy_file(
            source_location, filepath, repository_path, source_fingerprint
        )
        if dest_fingerprint != "":
            notif = NotificationFactory.create_notification_new_file(
                Constants.STR_REPOSITORY, filepath, source_fingerprint, dest_fingerprint
            )
            self.mqtt_client.publish(Topics.NEW_FILE, notif)
        else:
            notif = NotificationFactory.create_notification_error(
                source_disk, filepath, "The file could not be copied"
            )
            self.mqtt_client.publish(Topics.ERROR, notif)

    def __do_copy_file(
        self,
        source_location: str,
        filepath: str,
        target_disk: str,
        target_location: str,
    ):
        source_fingerprint = FileHelper.calculate_fingerprint(
            f"{source_location}/{filepath}"
        )

        # Création du répertoire de destination si nécessaire
        parent_path = Path(filepath).parent
        if not parent_path.exists():
            print(f"Création du répertoire {parent_path} dans le dépôt")
            os.makedirs(f"{target_location}/{parent_path}", exist_ok=True)

        dest_fingerprint = FileHelper.copy_file(
            source_location, filepath, target_location, source_fingerprint
        )
        if dest_fingerprint != "":
            Logger().debug(
                f"The file {filepath} has been copied to {target_location}. The fingerprint is {source_fingerprint}"
            )

            # Envoi d'une notification pour informer de la présence d'un nouveau fichier
            notif = NotificationFactory.create_notification_new_file(
                disk=target_disk,
                filepath=filepath,
                source_fingerprint=source_fingerprint,
                dest_fingerprint=dest_fingerprint,
            )
            self.mqtt_client.publish(f"{Topics.NEW_FILE}/notification", notif)

            response = ResponseFactory.create_response_copy_file(
                filepath, target_disk, True, dest_fingerprint
            )
        else:
            response = ResponseFactory.create_response_copy_file(
                filepath, target_disk, False, dest_fingerprint
            )
            Logger().error(f"La copie du fichier {filepath} dans le dépôt a échoué.")

        self.mqtt_client.publish(f"{Topics.COPY_FILE}/response", response)

    def __handle_clear_queue(self):
        while not self.__copy_files_queue.empty():
            self.__copy_files_queue.get()

        while not self.__read_files_queue.empty():
            self.__read_files_queue.get()

    def __handle_mount_file(self, payload):
        """Mounts an archive file or a guest file (ISO, VMDK, etc)

        The guests files formats are not handled yet.
        The archives files formats list is provided by :data:`Constants.ARCHIVE_EXTENSIONS_HANDLED`.
        """

        if not MqttHelper.check_payload(payload, ["disk", "filepath"]):
            Logger().error(
                f"The command {Topics.MOUNT_FILE} misses argument(s)", "sys-usb"
            )
            return

        disk = payload["disk"]
        filepath = payload["filepath"]
        filename = self.sanitize_filename(os.path.basename(filepath))
        file_ext = "".join(Path(filename).suffixes)
        source_mount_point = Constants.USB_MOUNT_POINT
        file_mount_point = f"/media/loop/{filename}"

        if FileHelper.is_archive_file(filename):
            try:
                if os.path.exists(file_mount_point):
                    os.rmdir(file_mount_point)
                os.mkdir(file_mount_point, mode=0o770)
            except Exception as e:
                Logger().error(
                    f"An exception occured while preparing the mount point {file_mount_point}: {e}"
                )

            # The mount from python can not be done unless we are root... strange...
            cmd = [
                # "doas",
                # "/usr/bin/archivemount",
                "/usr/bin/fuse-archive",
                "-o",
                "nospecials",
                "-o",
                "noxattrs",
                "-o",
                "ro,nodev,nosuid,noexec",
                "-o",
                "uid=1000,gid=1000,umask=007",
                "-o",
                "allow_other",
                f"{source_mount_point}/{disk}{filepath}",
                f"{file_mount_point}",
            ]
            res = subprocess.run(cmd, check=False)

            if res.returncode == 0:
                payload = NotificationFactory.create_notification_disk_state(
                    filename, DiskState.MOUNTED
                )
                self.mqtt_client.publish(f"{Topics.DISK_STATE}", payload)
            else:
                Logger().warn(
                    f"The file {filepath} could not be mounted (exitcode={res.returncode}"
                )
        else:
            Logger().error(f"The file type {file_ext} is not handled for mounting")

    def __handle_unmount(self, payload):
        if not MqttHelper.check_payload(payload, ["disk"]):
            Logger().error(
                f"The command {Topics.MOUNT_FILE} misses argument(s)", "sys-usb"
            )
            return

        disk = payload["disk"]
        # file_mount_point =  f"/media/loop/{disk}"
        file_mount_point = FileHelper.get_mount_point(disk)

        if not file_mount_point:
            Logger().error(f"The disk {disk} is not mounted")
            return

        cmd = ["fusermount3", "-u", f"{file_mount_point}"]
        # cmd = [ "doas", "/bin/umount", f"{file_mount_point}" ]
        res = subprocess.run(cmd, check=False)

        if res.returncode == 0:
            # Mount succeeded, double check
            if not os.path.exists(file_mount_point):
                Logger().error(f"The disk {disk} has not been unmounted")
                return

            payload = NotificationFactory.create_notification_disk_state(
                disk, DiskState.UNMOUNTED
            )
            self.mqtt_client.publish(f"{Topics.DISK_STATE}", payload)

            try:
                os.rmdir(file_mount_point)
            except Exception as e:
                Logger().error(
                    f"Could not remove directory of mount point {file_mount_point}: {e}"
                )

    def sanitize_filename(self, s: str) -> str:
        """Replaces all non-printable chars of a filename with '_'"""

        result = []
        for c in s:
            if unicodedata.category(c)[0] == "C":
                result.append("_")
            else:
                result.append(c)

        return "".join(result).replace(" ", "_")

    ########
    ## Special functions
    ##
    def __debug_threads(self):
        print(f"Active threads: {threading.active_count()}")
        for thread in threading.enumerate():
            print(f"   -> {thread.name}")
