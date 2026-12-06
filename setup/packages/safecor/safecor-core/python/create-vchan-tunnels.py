"""Creates vchan server tunnels between Dom0 and PV/PVH/HVM domains.

For each domain discovered in xenstore, this script starts a vchan-socket-proxy
server that bridges the domain's vchan channel to a local UNIX socket. The
msg channel connects directly to a Mosquitto broker socket. The input and tty
channels (sys-usb only) connect to their respective local sockets.

All XenStore access goes through the ``safecor`` library's ``XenStore`` class
(libxenstore bindings): no ``xenstore-*`` subprocesses and no ``doas`` grant
are needed — the ``svc-vchan-tunnels`` user has read/write access to the
``/local/domain/system`` subtree (``set-xenstore-permissions.sh``, ADR 0006).

The domid cache at ``/local/domain/system/domids/<name>`` is demoted to a
self-healed convenience cache (see ADR 0006): the discovery loop always
resolves the **live** domid from the Xen tree ``/local/domain/<N>/name``,
uses it for the vchan servers, and writes it back to the cache only when it
differs from the cached value.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import os
import subprocess
import time
from typing import TextIO

from safecor import SysLogger, XenStore

VCHAN_POLL_INTERVAL = 1
LOCAL_DOMAIN_PATH = "/local/domain"
XENSTORE_DOMIDS_PATH = "/local/domain/system/domids"
SYS_USB_NAME = "sys-usb"
SYS_USB_EXTRA_CHANNELS = ["input", "tty"]
# Standard error of every vchan server is appended to this file so that a
# startup failure (e.g. missing /dev/xen/gntalloc access) is visible in the logs.
SERVER_LOG_PATH = "/var/log/safecor/vchan-servers.log"

# Establishment supervision of the msg/input servers (issue #280, round 2):
# the servers are supervised for a connected UNIX client; the tty channel is
# deliberately not supervised in this round and keeps its exact behavior.
SUPERVISED_CHANNELS = ("msg", "input")
# Seconds a supervised server may stay without any connected client before a
# one-shot warning is logged (the server is healthy but its client is absent:
# the DomU's setup-vchan may not have started its client yet).
NEVER_ESTABLISHED_WARN_AFTER = 60.0
# Seconds a supervised server may stay disconnected after having been
# established before it is stopped and recreated (a client that connected and
# then vanished left the server in a state that is not guaranteed to accept
# a fresh vchan connection: restart it so the DomU's reconnection lands on a
# clean server).
LOST_RESTART_AFTER = 300.0
# /proc/net/unix column values (kernel 6.x, see parse_proc_net_unix):
# Type 0x01 = SOCK_STREAM, St 0x03 = SS_CONNECTED.
UNIX_STREAM_TYPE = 0x01
UNIX_CONNECTED_STATE = 0x03


def list_domain_names(store: "XenStore | None" = None) -> list[str]:
    """List the domain names from the domid convenience cache.

    The cache is flat: every child of ``/local/domain/system/domids`` is a
    domain name (equivalent of ``xenstore-ls`` on that path).
    """
    store = store or XenStore()
    return [name for name in store.read_children(XENSTORE_DOMIDS_PATH) if name]


def get_domid(domain_name: str, store: "XenStore | None" = None) -> str:
    """Return the cached domid for *domain_name* (from the convenience cache)."""
    store = store or XenStore()
    cached = store.read_path(f"{XENSTORE_DOMIDS_PATH}/{domain_name}")
    return cached.strip() if cached else ""


# ---------------------------------------------------------------------------
# Live domid resolution (ADR 0006 — cache demoted to self-healed convenience)
# ---------------------------------------------------------------------------


def resolve_live_domid(domain_name: str, store: "XenStore | None" = None) -> str:
    """Resolve the live domid for *domain_name* from the Xen tree.

    Enumerates the children of ``/local/domain`` and reads each
    ``<N>/name``; the first match is the live domid (hypervisor-maintained,
    unforgeable).  If the resolved domid differs from the cached value, the
    cache is updated in place.

    Returns:
        The live domid (string), or ``""`` if not found.
    """
    store = store or XenStore()
    try:
        domids = store.read_children(LOCAL_DOMAIN_PATH)
    except OSError:
        return ""

    for domid in domids:
        actual_name = store.read_path(f"{LOCAL_DOMAIN_PATH}/{domid}/name")
        if actual_name != domain_name:
            continue

        cached = get_domid(domain_name, store)
        if should_write_back(cached, domid):
            if store.write("system", f"domids/{domain_name}", domid):
                SysLogger("create-vchan-tunnels").info(
                    f"domid {cached} -> {domid} (self-heal for {domain_name})"
                )
            else:
                SysLogger("create-vchan-tunnels").warn(
                    f"domid cache self-heal failed for {domain_name} "
                    f"(cache keeps {cached or 'no value'} until the next "
                    "iteration)"
                )
        return domid
    return ""


def should_write_back(old_domid: str, new_domid: str) -> bool:
    """Return True when the domid has changed and the cache must be updated."""
    return bool(old_domid) and bool(new_domid) and old_domid != new_domid


def get_socket_path(channel: str, name: str) -> str:
    if channel == "msg":
        return f"/tmp/mqtt-{name}.sock"
    if channel == "input":
        return "/var/run/safecor/sys-usb-input.sock"
    if channel == "tty":
        return "/var/run/safecor/sys-usb-tty.sock"
    return ""


def get_vchan_path(name: str, channel: str) -> str:
    # The vchan data lives in the shared xenstore namespace, which is readable
    # by all DomUs (DomUs cannot read /local/domain/0).
    return f"/local/domain/system/vchan/{name}/{channel}"


def start_vchan_server(
    domid: str, name: str, channel: str, socket_path: str, server_log: TextIO
) -> subprocess.Popen | None:
    if not os.path.exists(socket_path):
        return None

    cmd = [
        "vchan-socket-proxy",
        "-m",
        "server",
        domid,
        get_vchan_path(name, channel),
        socket_path,
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=server_log)
        SysLogger("create-vchan-tunnels").info(
            f"vchan server started: domid={domid} channel={channel} sock={socket_path}"
        )
        return proc
    except FileNotFoundError:
        SysLogger("create-vchan-tunnels").error("vchan-socket-proxy binary not found")
        return None


def stop_server(proc: subprocess.Popen):
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    except OSError:
        pass


def reap_dead_servers(
    active_servers: dict[tuple[str, str], subprocess.Popen],
) -> list[tuple[str, str]]:
    """Reap the vchan servers that have exited.

    A server that has exited (for instance a ``libxenvchan_server_init``
    failure) is removed from the tracking dictionary so that the discovery
    loop restarts it on the next iteration.  Waiting on the process also
    clears the zombie process.

    Returns:
        The list of (domid, channel) keys that were removed.
    """
    removed: list[tuple[str, str]] = []
    for key in list(active_servers.keys()):
        proc = active_servers[key]
        exit_code = proc.poll()
        if exit_code is not None:
            proc.wait()
            SysLogger("create-vchan-tunnels").error(
                f"vchan server exited: domid={key[0]} channel={key[1]} "
                f"exit_code={exit_code} — see {SERVER_LOG_PATH} — will restart"
            )
            del active_servers[key]
            removed.append(key)
    return removed


# ---------------------------------------------------------------------------
# Establishment supervision (issue #280, round 2): msg and input servers
# only — the tty channel is never supervised (it keeps its exact behavior).
# ---------------------------------------------------------------------------


def supervision_decision(server_states: dict, now: float) -> list:
    """Pure supervision policy for the supervised vchan servers.

    Args:
        server_states: Mapping ``(domid, channel) -> state`` where *state*
            is a dict with the keys:
            - ``"started_at"`` (float): epoch time the server process was
              started;
            - ``"ever_established"`` (bool): True once a connected UNIX
              client was observed on the server's socket;
            - ``"last_established_at"`` (float or None): epoch time the
              client was last observed (None if never);
            - ``"warned"`` (bool): True once the "never established"
              warning was logged for this server process (reset when the
              server restarts).
        now: The current epoch time.

    Returns:
        A list of ``(action, key)`` decisions:
        - ``("warn", key)`` — the server never saw a connected client for
          at least ``NEVER_ESTABLISHED_WARN_AFTER`` seconds and was not
          warned yet: the caller logs the warning once and sets
          ``state["warned"]`` (a healthy server whose client is absent,
          e.g. the DomU not booted yet — information, no action);
        - ``("restart", key)`` — the server was established at least once
          and has lost its client for more than ``LOST_RESTART_AFTER``
          seconds: the caller stops the server and starts a fresh one (the
          DomU's client reconnection then lands on a clean server).

    Channels outside ``SUPERVISED_CHANNELS`` (the ``tty`` channel in
    particular) are never supervised: no decision is returned for them.
    """
    decisions: list = []
    for key, state in server_states.items():
        if key[1] not in SUPERVISED_CHANNELS:
            continue
        if state.get("ever_established"):
            last = state.get("last_established_at")
            if last is not None and now - last > LOST_RESTART_AFTER:
                decisions.append(("restart", key))
        elif not state.get("warned") and (
            now - state["started_at"] >= NEVER_ESTABLISHED_WARN_AFTER
        ):
            decisions.append(("warn", key))
    return decisions


def parse_proc_net_unix(text: str) -> list:
    """Parses the text of ``/proc/net/unix`` into ``(inode, type, state)``.

    The kernel prints (``net/unix/af_unix.c``, ``unix_seq_show``):

    .. code-block:: text

        Num       RefCount Protocol Flags    Type St Inode Path
        00000000: 00000002 00000000 00010000 0001 03 65538 /var/run/safecor/input.sock

    where *Num* is a kernel pointer (or ``00000000`` when restricted),
    *Type* and *St* are hex columns and *Inode* is a **decimal** column
    (older kernels print it in hex — both are accepted).  The optional
    *Path* (bound or ``@``-prefixed abstract path) may itself contain
    spaces, so the value columns are collected up to the first field
    starting with ``/`` or ``@`` and the parse is anchored from the right:
    the last three value columns are *Type*, *St* and *Inode*.

    *type* and *state* are the raw values printed by the kernel (``"0001"``
    = SOCK_STREAM, ``"03"`` = SS_CONNECTED). The header line and the
    entries without a parseable inode are skipped.
    """
    entries: list = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or not parts[0].endswith(":"):
            continue
        values: list = []
        for field in parts[1:]:
            if field.startswith(("/", "@")):
                break
            values.append(field)
        if len(values) < 3:
            continue
        try:
            inode = int(values[-1], 10)
        except ValueError:
            try:
                inode = int(values[-1], 16)
            except ValueError:
                continue
        entries.append((inode, values[-3], values[-2]))
    return entries


def process_unix_socket_inodes(fd_dir: str) -> set:
    """Returns the inodes of the UNIX sockets open in a process.

    Args:
        fd_dir: The process's ``/proc/<pid>/fd`` directory.
    """
    inodes: set = set()
    try:
        fds = os.listdir(fd_dir)
    except OSError:
        return inodes
    for fd in fds:
        try:
            target = os.readlink(os.path.join(fd_dir, fd))
        except OSError:
            continue
        if target.startswith("socket:["):
            try:
                inodes.add(int(target[len("socket:[") : -1]))
            except ValueError:
                pass
    return inodes


def process_has_unix_client(pid: int, proc: str = "/proc") -> bool:
    """Returns True when *pid* holds a connected UNIX stream socket.

    The "established" signal of a vchan server (Dom0 side): the server's
    listening socket is state ``01`` (SS_UNCONNECTED) in
    ``/proc/net/unix``, and the accepted client connection is state
    ``03`` (SS_CONNECTED) on a UNIX socket fd of the server process.  No
    other fd of the process can be a connected UNIX stream (the vchan
    side is a character device).
    """
    try:
        with open(os.path.join(proc, "net", "unix")) as f:
            net_unix = f.read()
    except OSError:
        return False
    entries = parse_proc_net_unix(net_unix)
    inodes = process_unix_socket_inodes(os.path.join(proc, str(pid), "fd"))
    for inode, sock_type, state in entries:
        if inode not in inodes:
            continue
        try:
            type_num = int(sock_type, 16)
            state_num = int(state, 16)
        except ValueError:
            continue
        if type_num == UNIX_STREAM_TYPE and state_num == UNIX_CONNECTED_STATE:
            return True
    return False


def main():
    SysLogger("create-vchan-tunnels").info("Starting vchan tunnel manager")
    print("vchan-tunnels: starting discovery loop")

    # A single XenStore connection for the whole discovery loop.
    store = XenStore()

    # Every vchan server inherits this handle for its standard error so that
    # a startup failure is logged instead of being lost.
    server_log = open(SERVER_LOG_PATH, "a")

    # Track active vchan server processes: {(domid, channel): Popen}
    active_servers: dict[tuple[str, str], subprocess.Popen] = {}
    # Supervision state of the msg/input servers (issue #280, round 2):
    # (domid, channel) -> {"started_at", "ever_established",
    # "last_established_at", "warned"}
    server_state: dict[tuple[str, str], dict] = {}
    # Track (name, channel) pairs for which a missing socket was already logged
    logged_missing_sockets: set[tuple[str, str]] = set()

    while True:
        # The whole iteration is fault-tolerant (the old CLI contract): a
        # failing xenstore read must not kill the loop, nor stop the running
        # servers — the next iteration converges again.
        try:
            # Reap the servers that have exited so that they are restarted.
            reap_dead_servers(active_servers)

            domain_names = list_domain_names(store)
            current: dict[tuple[str, str], tuple[str, str, str]] = {}

            for name in domain_names:
                # Always resolve the live domid (ADR 0006): the convenience
                # cache is self-healed when a difference is detected.
                domid = resolve_live_domid(name, store)
                if not domid:
                    continue

                channels = ["msg"]
                if name == SYS_USB_NAME:
                    channels.extend(SYS_USB_EXTRA_CHANNELS)

                for channel in channels:
                    current[(domid, channel)] = (name, domid, channel)

            # Stop servers for domains that no longer exist or changed domid
            for key in list(active_servers.keys()):
                if key not in current:
                    SysLogger("create-vchan-tunnels").info(
                        f"Stopping vchan server: domid={key[0]} channel={key[1]}"
                    )
                    stop_server(active_servers[key])
                    del active_servers[key]

            # Start servers for newly discovered domains
            for key, (name, domid, channel) in current.items():
                if key not in active_servers:
                    socket_path = get_socket_path(channel, name)
                    if not socket_path:
                        continue
                    proc = start_vchan_server(
                        domid, name, channel, socket_path, server_log
                    )
                    if proc is not None:
                        active_servers[key] = proc
                    elif not os.path.exists(socket_path) and (name, channel) not in (
                        logged_missing_sockets
                    ):
                        logged_missing_sockets.add((name, channel))
                        if channel == "msg":
                            SysLogger("create-vchan-tunnels").error(
                                f"No mosquitto listener for domain {name} at "
                                f"{socket_path} — regenerate "
                                f"/etc/mosquitto/conf.d/safecor-listeners.conf "
                                f"from the topology"
                            )
                        else:
                            SysLogger("create-vchan-tunnels").info(
                                f"Socket not ready for domain={name} "
                                f"channel={channel}, will retry: {socket_path}"
                            )

            # Supervise the establishment of the msg/input servers (the tty
            # channel is never supervised — issue #280, round 2): a server
            # that never saw a connected client warns once, a server that
            # lost its client for too long is stopped and recreated.
            now = time.time()
            for key in list(server_state.keys()):
                if key not in active_servers:
                    del server_state[key]
            for key, proc in active_servers.items():
                if key[1] not in SUPERVISED_CHANNELS:
                    continue
                state = server_state.get(key)
                if state is None:
                    state = {
                        "started_at": now,
                        "ever_established": False,
                        "last_established_at": None,
                        "warned": False,
                    }
                    server_state[key] = state
                if process_has_unix_client(proc.pid):
                    state["ever_established"] = True
                    state["last_established_at"] = now

            for action, key in supervision_decision(server_state, now):
                domid, channel = key
                if action == "warn":
                    server_state[key]["warned"] = True
                    SysLogger("create-vchan-tunnels").warning(
                        f"vchan server never established: domid={domid} "
                        f"channel={channel} — no connected client for "
                        f"{NEVER_ESTABLISHED_WARN_AFTER:.0f} s"
                    )
                elif action == "restart" and key in current:
                    name, domid, channel = current[key]
                    socket_path = get_socket_path(channel, name)
                    SysLogger("create-vchan-tunnels").warning(
                        f"vchan server lost its client: domid={domid} "
                        f"channel={channel} — restarting the server so the "
                        f"reconnection lands on a clean one"
                    )
                    stop_server(active_servers[key])
                    del active_servers[key]
                    del server_state[key]
                    proc = start_vchan_server(
                        domid, name, channel, socket_path, server_log
                    )
                    if proc is not None:
                        active_servers[key] = proc
        except Exception as e:
            SysLogger("create-vchan-tunnels").error(
                f"Discovery iteration failed (xenstore connection issue?): "
                f"{e} — retrying"
            )

        time.sleep(VCHAN_POLL_INTERVAL)


if __name__ == "__main__":
    main()
