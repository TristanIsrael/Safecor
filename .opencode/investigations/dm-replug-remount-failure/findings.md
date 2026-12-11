# Findings

Concise observations, results, and conclusions. Verified facts are marked **[F]**,
evidence-based interpretations **[I]**, confirmed conclusions **[C]**, and
unverified assumptions **[A]**.

## 1. Process topology (the SFTP chain)

**[F]** The direct USB mount chain (from `direct-usb-mount.md` §The chain and the
code):

```
application (DomU) opens files under /media/usb
  → sshfs (mounted /media/usb, ssh_command = the vchan-sftp script)
  → vchan-socket-proxy, client mode, stdio
      -m client <sys-usb domid> /local/domain/system/vchan/<domain>/sftp -
  → vchan "sftp" PV channel (ring in xenstore /local/domain/system/vchan/<domain>/sftp)
  → vchan-socket-proxy, server mode (sys-usb, one per authorized domain,
      started by the SysUsbController through the safecor-dm-channels.py doas helper)
  → socat (UNIX-LISTEN /var/run/safecor/direct-mount/vchan-<domain>.sock, fork)
  → bubblewrap (per session) → openssh sftp-server
```

**[F]** The vchan-socket-proxy **client** is a child of sshfs (launched via
`ssh_command`). When sshfs exits, the client exits. The client runs in its own
session (`start_new_session=True`, `_direct_mount_manager.py:1007`).

**[F]** The vchan-socket-proxy **server** runs in sys-usb (not Dom0). It is started
by the `SysUsbController` through the `safecor-dm-channels.py` doas helper
(`start_sftp_channel`, `_sys_usb_controller.py:567`).

**[F]** The vchan channel is a **single ring** (1:1 client/server). The server side
creates the channel at runtime and grants read access to the peer domain
(`vchan-tunnel-manager.md:38`).

## 2. The vchan client script

**[F]** The client script (`_direct_mount_manager.py:954-959`):

```sh
#!/bin/sh
exec vchan-socket-proxy -m client \
  $(xenstore-read /local/domain/system/domids/sys-usb) \
  /local/domain/system/vchan/$(hostname)/sftp -
```

**[F]** The client resolves the sys-usb domid at runtime via `xenstore-read`
(`/local/domain/system/domids/sys-usb`), so the script stays valid when sys-usb is
restarted with a different domid.

**[I]** If the `xenstore-read` fails (XenStore broken), the domid argument is
empty, and the `vchan-socket-proxy` command fails, so the client cannot connect.

## 3. `start_sftp_channel` / `stop_sftp_channel` (the server side)

**[F]** `stop_sftp_channel` (`_sys_usb_controller.py:550`) →
`_do_stop_sftp_channel` (line ~510-547):
- Kills the socat process (pidfile `socat-{name}.pid`).
- Kills the vchan-socket-proxy server (pidfile `vchan-{name}.pid`).
- Removes `vchan-{name}.sock` and the sandbox wrapper script.

**[F]** `start_sftp_channel` (`_sys_usb_controller.py:567`):
1. Acquires the per-channel lock (`_acquire_channel_lock`).
2. Calls `_do_stop_sftp_channel(name)` (idempotency: stops the existing one).
3. Re-checks liveness under the lock:
   - If alive with the **same** domid → skip (log "already alive").
   - If alive with a **different** domid → stop again and restart (re-pin).
4. Writes the sandbox wrapper (`write_sandbox_wrapper`).
5. Starts socat (`UNIX-LISTEN:{vchan_sock},fork,EXEC:"{wrapper}"`).
6. Starts vchan-socket-proxy server
   (`vchan-socket-proxy -m server <domid> <vchan_path> <vchan_sock>`).

**[F]** The start is **idempotent**: a double start converges to one socat and one
proxy per domain.

**[I]** A channel restart (stop+start) **kills the vchan server**, which **tears
down the vchan ring**, which **kills the connected client**, which **kills sshfs**.
This is the mechanism by which a supervisor restart would break an active mount.

## 4. The channel supervisor (the reconciliation loop)

**[F]** The supervisor (`__channel_supervisor`, `_sys_usb_controller.py:1450`) runs
every `CHANNEL_SUPERVISOR_INTERVAL` (5 s). Each tick:
1. If the topology is unknown (None), issues one `my_config` query and skips
   reconciliation.
2. If the topology is known (list), updates the cached domids
   (`__update_cached_domids`), reconciles the channels (`__reconcile_channels`),
   and checks readiness (`__check_direct_mount_ready`).

**[F]** `__update_cached_domids` (`_sys_usb_controller.py:1520`) reads the live
domid from the Dom0 convenience cache at `/local/domain/system/domids/<name>` via
`__read_cached_domid` (line 1270). A `None` result (domain not yet in cache, or
XenStore unavailable) **keeps the last known value** (idempotent).

**[F]** `__read_cached_domid` (line 1270) is **non-blocking**: a single read,
`None` when the entry is not present or XenStore is unavailable. It creates a
**fresh `XenStore()` instance per call** (line 1282: `XenStore().read(...)`).

**[F]** `__reconcile_channels` (`_sys_usb_controller.py:1544`) for each tracked
channel:
1. `channel_alive = __is_channel_alive(name, cached_domid)` →
   `sftp_channel_alive(name)` (checks socat pidfile+pid, vchan pidfile+pid, socket
   exists).
2. If alive:
   - `channel_domid = __get_channel_domid(name)` →
     `channel_vchan_domid(name)` (parses the vchan server's
     `/proc/<pid>/cmdline` for the domid argument after `server`).
   - If `channel_domid is None` → **treat as dead** (conservative, line 1588-1591).
   - If `channel_domid != cached_domid` → **re-pin** (stop+start, line 1592-1615).
3. If not alive → **restart** with `cached_domid` (line 1617-1639).
4. For domains with no channel yet → start one (line 1641-1662).

**[F]** `sftp_channel_alive` (`_sys_usb_controller.py:384`) returns True only if:
- The socat pidfile exists and the pid is alive (`/proc/<pid>`).
- The vchan pidfile exists and the pid is alive.
- The vchan socket exists.

**[F]** `channel_vchan_domid` (`_sys_usb_controller.py:413`) returns `None` if:
- The vchan pidfile is missing or unparseable.
- The pid is not alive.
- The `/proc/<pid>/cmdline` cannot be read.
- The `server` token is not found, or the next token is not an integer.

**[I]** The "treat unparseable cmdline as dead" logic (line 1588-1591) is
**conservative**: if the vchan server's cmdline is consistently unparseable (e.g.,
the pidfile points to a reused PID with a different cmdline), the supervisor would
restart the channel **every tick** (5 s), killing the active mount each time.

**[I]** A persistent domid mismatch (stale `cached_domid` vs. live
`channel_vchan_domid`) would trigger a **re-pin every tick** (5 s), also killing
the active mount each time.

## 5. The DomU-side mount mechanics

**[F]** `__mount_locked` (`_direct_mount_manager.py:982`):
1. Creates the mount point.
2. Starts sshfs (`sshfs -f -o ssh_command=<vchan-script>,... none:/media/usb
   /media/usb`), with `start_new_session=True`.
3. **Sleeps 2 s** (`time.sleep(2)`, line 1015).
4. If sshfs is still alive (`poll() is None`), returns True (the mount is
   considered successful).
5. If sshfs exited, logs a warning and returns False.

**[F]** The 2 s sleep is to "give it a moment to establish" (line 1014). It only
checks that the sshfs **process** is alive, **not** that the SFTP session is
working.

**[F]** The watchdog (`__watchdog`) blocks on `proc.wait()` (an event, not a
poll). When sshfs dies, it remounts (unless the process is stopping or the
component is `OFF`).

**[F]** The DISK_STATE subscriber (the 4th self-heal path, issue #279) reacts to
`connected`/`disconnected` notifications from the sys-usb `DiskMonitor` by
remounting. It is **debounced per state type** with a 1 s window.

**[F]** The channel identity monitor (issue #275) captures the SFTP channel
identity — (peer domid, ring ref, event channel) — from xenstore, and watches its
own channel node. On a change, it decides with `channel_identity_action`:
- Identity unchanged → keep the mount.
- Channel node absent, peer domid unchanged → **wait** (transient).
- Peer domid changed → **kill** the sshfs session group.
- Channel node present, (ring ref, event channel) differs → **kill** the sshfs
  session group.

**[F]** Documented residual (`direct-usb-mount.md:86`): "a restart that reuses the
**same** domid *and* the same ring/event ids cannot change the identity — the
monitor does not fire and the stale session is not detected (the proxy-only
restart case)."

**[I]** The "proxy-only restart case" is directly relevant: if the vchan server is
restarted (by the supervisor) but the domid and ring/event ids are reused (or the
channel node is rewritten with the same values), the channel identity monitor does
**not** fire, and the stale sshfs session is **not** detected by the monitor. The
session would only be detected by the watchdog (if sshfs dies) or the DISK_STATE
subscriber (if a disk event occurs).

## 6. The mdev hook (USB events)

**[F]** The mdev hook (`mdev-usb-storage.sh`) kills the **sandboxed sftp-server
sessions** (bwrap/sftp-server) on USB add/remove/change events, **not** the vchan
server. The vchan channel persists across disk events
(`direct-usb-mount.md:36`).

**[F]** The final unconditional `kill_sessions` is **commented out** (line 246), so
without a USB event, the hook does not kill the sessions.

**[F]** The `kill_sessions` uses SIGKILL directly (commit 5d3a934).

## 7. The 4–5 ms gap analysis

**[F]** The observed log (10:36:20) shows a 4–5 ms gap between "remounted" and
"terminated". The loop period is ~2 s.

**[I]** The sequence is consistent with:
1. `__mount_locked` starts sshfs.
2. `__mount_locked` sleeps 2 s.
3. `__mount_locked` confirms sshfs is alive (the process is running), returns True.
4. The caller logs "remounted".
5. The watchdog starts and blocks on `proc.wait()`.
6. sshfs dies within ~5 ms of the "remounted" log.
7. The watchdog's `proc.wait()` returns, logs "terminated", triggers a remount.
8. Repeat.

**[I]** The 2 s survival suggests that sshfs was **alive** (the process was
running) during the `__mount_locked` sleep, but the **SFTP session was broken**
(the vchan connection was dead or failing). sshfs exited shortly after the
"remounted" log because the SFTP protocol failed (the vchan connection was never
established, or was torn down).

**[I]** This is **not** consistent with sshfs dying **immediately** on startup
(which would happen if the vchan client failed to start, e.g., due to a broken
XenStore connection). Instead, it is consistent with sshfs starting, the vchan
client starting, the vchan connection failing (or being torn down), and sshfs
exiting after ~2 s.

## 8. Reconciling the two logs (10:11 XenStore EBADF + 10:36 remount loop)

**[F]** Log 1 (10:11): XenStore EBADF in the DomU — the `XenStore` class's
`read_watch` fails with EINVAL (22), then EBADF (9), and the monitor thread gives
up after 5 consecutive failures (`_xenstore.py` `__do_monitor` failure loop).

**[F]** Log 2 (10:36:20): an infinite remount loop, no USB event.

**[I]** The two logs are ~25 minutes apart. It is **unclear** whether they share a
common cause. If the XenStore breakage (10:11) persisted to 10:36 and was at the
hypervisor level (affecting all XenStore connections in the DomU, including the
vchan client's), it would explain the remount loop (H4). If the XenStore breakage
was transient (or specific to the manager's Python `XenStore` instance), it would
not affect the vchan client (which runs in its own process with its own XenStore
connection), and the remount loop would have a different cause (H1 or H2).

**[A]** Unverified assumption: the XenStore breakage in Log 1 is at the
hypervisor level (affecting all XenStore connections in the DomU). This needs to
be confirmed from the appliance logs.

## 9. Summary of the most likely root cause

**[I]** The most likely root cause of the **loop** is a **feedback loop** between
the DomU's ~2 s remount cycle and the sys-usb channel supervisor's 5 s restart
cycle, combined with the vchan server's **single-connection design** (the vchan
ring is 1:1, and a server restart tears down the ring, killing the connected
client and sshfs).

The exact mechanism (which of H1, H2, H4) needs to be confirmed from the
appliance logs. The **key unknown** is whether the vchan-socket-proxy server exits
on client disconnect (H1) or is repeatedly restarted by the supervisor (H2), or
whether the XenStore connection is broken (H4).

**[C]** The mdev hook is **not** the cause of the 10:36 loop (H3 REJECTED — no USB
event).

**[C]** The #279 fix (DISK_STATE subscription) is present in the code and is not
the cause of the loop (it is a self-heal path, not a trigger).

## 10. The orphaned vchan-socket-proxy leak — CONFIRMED root cause (H7)

### 10.1 The exact process tree **[F]**

```
DirectMountManager (python, the service process; PID in /var/run/safecor-direct-mount.pid)
  └── sshfs  (subprocess.Popen, start_new_session=True  → session + group leader, PGID = sshfs PID)
        └── vchan-socket-proxy -m client  (child of sshfs, via ssh_command → sh → exec)
```

- The vchan client script `/usr/local/bin/vchan-sftp`
  (`_direct_mount_manager.py:943-966`) is:
  `#!/bin/sh` + `exec vchan-socket-proxy -m client $(xenstore-read
  /local/domain/system/domids/sys-usb) /local/domain/system/vchan/$(hostname)/sftp -`.
  The `exec` replaces `sh` — **no double-fork, no extra process**.
- sshfs spawns the script as a plain child (sshfs does no `setpgid`/`setsid` for
  the command), so the proxy **inherits sshfs's session and process group**
  (PGID = sshfs PID).
- Because sshfs was started with `start_new_session=True`
  (`_direct_mount_manager.py:1007`), sshfs is the session/group leader and the
  proxy is in the **same process group** → `os.killpg(os.getpgid(sshfs_pid), sig)`
  reaches both sshfs and the proxy.

### 10.2 What each path kills **[F]**

| Path | Location | Kills | Proxy survives? |
|------|----------|-------|-----------------|
| Unmount/remount | `__unmount_mount_locked` (895-918) | sshfs PID only (`terminate()` SIGTERM, `wait(10)`, `kill()` SIGKILL) + `fusermount -u` | **YES — orphaned** |
| Watchdog death-remount | `__watchdog` → `__remount` → `__unmount_mount` + `__mount` | same as above (sshfs already dead → no-op) | **YES — already orphaned at sshfs death** |
| Service stop | initd → SIGTERM → `__handle_signal` (268) → `stop()` (253) → `__unmount_mount()` | same as unmount | **YES — orphaned** |
| Identity-change kill | `__kill_sshfs_for_identity_change` (813-860) | **process group** (`os.killpg` SIGTERM, bounded wait, SIGKILL) | NO — killed |

Only the identity-change path kills the process group. The normal
unmount/remount/stop paths kill the sshfs **PID only**, orphaning the proxy.

### 10.3 Why the proxy does not exit when sshfs dies **[I]** (confirmed by evidence)

The proxy is blocked on the **vchan ring read** (waiting for data from the
sys-usb server side). When sshfs dies, the proxy's stdin (pipe from sshfs)
reaches EOF, but the proxy does not exit on stdin EOF — it is blocked on the
vchan ring, not stdin. So it keeps holding the single-connection vchan channel.
(External binary; behavior confirmed by the ~180+ accumulated processes, not by
source.)

### 10.4 The loop mechanism **[C]**

1. A USB replug → the mdev hook kills the sftp-server sessions → the SFTP
   transport breaks → sshfs exits.
2. sshfs's death orphans the vchan-socket-proxy child (not killed; blocked on the
   vchan ring). The orphaned proxy **holds the single-connection vchan channel**.
3. The watchdog remounts: new sshfs + new proxy. The new proxy **cannot connect**
   to the channel (held by the orphaned proxy) → sshfs exits → another proxy is
   orphaned.
4. Repeat — a self-sustaining crash loop (~2 s period).

### 10.5 Decisive experiment **[C]** (user-run on the appliance)

- `killall vchan-socket-proxy` + `/etc/init.d/direct-mount start` → the mount
  works (no loop). Killing the orphans frees the channel.
- Then a USB replug → the loop resumes (the remount path re-creates the leak: it
  kills sshfs but not the proxy, which holds the channel and blocks the next
  remount).

This **confirms H7**: the orphaned proxies hold the single-connection vchan
channel and block subsequent remounts. The leak is the cause of the loop.

## 11. Fix design (no product code changes yet)

**Design constraint (user decision)**: process kills must be **DECISIVE** —
`SIGKILL` immediately, **no** `SIGTERM` → wait → `SIGKILL` escalation (avoid
adding latency to the system). Applies to the sshfs tree kill on
unmount/remount/service-stop.

**Recommended fix: `start_new_session=True` + `os.killpg(..., SIGKILL)` on
unmount/remount/service-stop.**

- **Why process-group kill over explicit PID tracking**: sshfs is already started
  with `start_new_session=True` (line 1007); the proxy is in the **same process
  group** (PGID = sshfs PID) — it is **not** double-forked (the `exec` in the
  vchan-sftp script replaces `sh`) and is **not** in its own session/group (sshfs
  does no `setpgid`/`setsid` for the command). `os.killpg(os.getpgid(sshfs_pid),
  SIGKILL)` reaches both sshfs and the proxy in one call. The proxy is spawned by
  sshfs (not by DirectMountManager), so DirectMountManager does not know its PID —
  tracking it would require fragile `/proc` parsing or `pgrep` (race conditions,
  PID reuse). The process-group kill is already a proven pattern in the codebase
  (`__kill_sshfs_for_identity_change`, lines 813-860 — but that path uses the
  SIGTERM→SIGKILL escalation, which the new constraint drops).

**Exact code locations to change** (in `_direct_mount_manager.py`):

1. **`__unmount_mount_locked` (895-918)** — the main fix. Replace the
   `terminate()` (SIGTERM) / `wait(10)` / `kill()` (SIGKILL) on the sshfs PID with
   a single `os.killpg(os.getpgid(sshfs_pid), SIGKILL)` on the process group.
   This fixes the unmount/remount path **and** the service stop path (both go
   through `__unmount_mount_locked`).
   - The `killpg` is fast (no bounded wait), so it can stay under the mount lock
     (no need to refactor it outside the lock, unlike the old SIGTERM→SIGKILL
     escalation which could block up to 20 s).
2. **`__unmount` (1026+)** — the FUSE mount-state concern (below). After a
   `SIGKILL`, sshfs does **not** get a chance to unmount itself, so the FUSE mount
   is left dead. The `fusermount -u` must handle this (see cleanup concerns).
3. **Service stop path (initd)** — no change needed. The initd stop path calls
   `stop()` → `__unmount_mount()` → `__unmount_mount_locked()`. Fixing
   `__unmount_mount_locked` fixes the service stop path.
4. **Optional hardening**: consider a `pkill`-style sweep of any residual
   `vchan-socket-proxy -m client` processes on service stop, as a safety net for
   proxies orphaned before the fix was deployed (e.g., the ~180+ already
   accumulated on the appliance).

**Cleanup concerns raised by the SIGKILL constraint**:

- **FUSE mount state after SIGKILL**: when sshfs is `SIGKILL`ed, it does not
  unmount itself. The FUSE connection is broken (the `/dev/fuse` fd closes when
  sshfs dies), the kernel aborts in-flight FUSE requests (with `EIO`), and the
  mount point is left **dead** (any new access fails with `EIO` or hangs) but
  still **mounted**.
  - `fusermount -u` (the current umount path) **should not hang** (in-flight
    requests are already aborted by the kernel), but it may **fail with `EBUSY`**
    if a process is holding an open fd under the mount.
  - **Recommendation**: keep the `timeout=10` on `fusermount -u`, and add a
    **lazy umount fallback** (`fusermount -uz` or `umount -l`) if the normal
    umount fails/times out. A lazy umount immediately detaches the mount point
    (in-flight requests complete in the background), so the remount can proceed
    without stalling.
  - **Optional**: verify the unmount succeeded (e.g., `mountpoint -q
    /media/usb`) before the remount, to avoid stacking a new mount on a dead one
    (issue #280's "remount would stack on it" concern).
- **No clean shutdown**: `SIGKILL` means sshfs cannot flush/close its SFTP
  session cleanly. This is acceptable for the direct-mount use case (the SFTP
  session is transient; the USB data is on the device, not in sshfs's buffers),
  but it means the sys-usb side may see an abrupt client disconnect (the sftp
  session is killed by the mdev hook / the vchan channel is freed).

**Why this breaks the loop**: killing the process group (sshfs + proxy) on every
unmount/remount/stop frees the single-connection vchan channel, so the next
remount's new proxy can connect. The loop is broken regardless of the initial
trigger (USB replug, server exit, supervisor restart, or XenStore breakage).
