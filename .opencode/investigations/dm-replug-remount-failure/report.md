# Report — Direct USB mount infinite remount loop (issue #279 follow-up)

**Investigation ID**: `dm-replug-remount-failure`
**Workspace**: `.opencode/investigations/dm-replug-remount-failure/`
**Final status**: `COMPLETED` (diagnosis; root cause **CONFIRMED**)
**Root cause status**: **CONFIRMED** — the orphaned `vchan-socket-proxy` leak
(H7): the normal unmount/remount/service-stop paths kill only the sshfs process,
not its `vchan-socket-proxy` child. The orphaned proxy keeps holding the
single-connection vchan channel and blocks every subsequent remount. Confirmed by
a decisive experiment on the appliance (killing the orphans + starting the service
→ the mount works; a USB replug → the loop resumes).

---

## 1. Problem statement

On a hardware appliance, the direct USB mount feature enters an **infinite remount
crash loop**: sshfs dies shortly after each mount, the DomU `DirectMountManager`
watchdog remounts, and the cycle repeats continuously (~2 s period) **with no USB
event**. The original framing ("replug remount does not happen", issue #279) was
replaced by this new evidence: the remount **does** happen — the problem is that
sshfs keeps dying.

## 2. Environment and relevant versions

- Hardware appliance (Saphir), Alpine Linux + Xen, x86_64.
- Dom0: `safecor` library. DomU `sys-usb`: USB controller + SFTP server.
  Business DomU(s): mount `/media/usb` via sshfs over a vchan SFTP channel.
- The appliance was running code with the **#279 fix present** (the DISK_STATE
  subscription in `DirectMountManager`); the exact version is approximately the
  current tree (the "Token:" log line matches commit cf200ee).
- Key components: `DirectMountManager` (`_direct_mount_manager.py`, DomU),
  `SysUsbController` (`_sys_usb_controller.py`, sys-usb), `vchan-socket-proxy`
  (external binary, server in sys-usb + client as a child of sshfs in the DomU),
  `socat`, `bwrap`-sandboxed `sftp-server`, the mdev hook
  (`mdev-usb-storage.sh`).

## 3. Confirmed facts

1. **The #279 fix is in the tree**: `DirectMountManager` subscribes to
   `Topics.DISK_STATE` (`_direct_mount_manager.py:292`), has `__on_disk_state`
   (line 311), `__process_disk_events` (line 512), and the worker processes disk
   events (line 491). The fix is a **self-heal path**, not a trigger.
2. **The mdev hook does NOT tear down the SFTP vchan channel** on USB events (no
   xenstore operations in the hook; `direct-usb-mount.md:36`). The channel
   persists across USB unplug/replug. The hook kills only the **sandboxed
   sftp-server sessions** (bwrap/sftp-server), not the vchan server. The final
   unconditional `kill_sessions` is commented out (line 246).
3. **The vchan channel is a single ring** (1:1 client/server). The server creates
   the channel at runtime and grants read access to the peer domain
   (`vchan-tunnel-manager.md:38`).
4. **The vchan client is a child of sshfs** (launched via `ssh_command`), runs in
   its own session (`start_new_session=True`), and resolves the sys-usb domid at
   runtime via `xenstore-read /local/domain/system/domids/sys-usb`
   (`_direct_mount_manager.py:954-959`).
5. **`start_sftp_channel` is idempotent** and **kills the existing vchan server**
   (via `_do_stop_sftp_channel`) before starting a new one
   (`_sys_usb_controller.py:567-675`). A channel restart **tears down the vchan
   ring**, killing the connected client and sshfs.
6. **The channel supervisor** (`__channel_supervisor`, 5 s interval) restarts a
   channel when (a) `sftp_channel_alive` returns False (socat/vchan pid dead or
   socket missing), (b) `channel_vchan_domid` returns None (cmdline unparseable —
   treated **conservatively as dead**, line 1588-1591), or (c) the domid in the
   server's cmdline differs from the cached domid (re-pin, line 1592-1615).
7. **`__mount_locked` sleeps 2 s** and only checks that the sshfs **process** is
   alive, **not** that the SFTP session is working
   (`_direct_mount_manager.py:1015-1017`).
8. **The channel identity monitor does NOT fire on a "proxy-only restart"** — a
   restart that reuses the same domid and the same ring/event ids cannot change
   the identity (`direct-usb-mount.md:86`, documented residual).
9. **The 4–5 ms gap** between "remounted" and "terminated" in the 10:36 log is
   consistent with: `__mount_locked` sleeps 2 s, confirms sshfs alive, logs
   "remounted", starts the watchdog; sshfs then dies within ~5 ms; the watchdog
   logs "terminated". Loop period ≈ 2 s.
10. **`SysLogger` uses a process-global `syslog.openlog()`** — the mixed log tags
    in the user's log are a red herring, not a bug.

## 4. Hypotheses tested and final statuses

| ID | Hypothesis | Status |
|----|------------|--------|
| H7 | orphaned `vchan-socket-proxy` leak blocks the single-connection channel (unmount/remount/stop kill only sshfs, not the proxy) | **CONFIRMED** (decisive experiment: kill orphans + start service → mount works; replug → loop resumes) |
| H3 | mdev hook kills the SFTP session on a USB event | **CONFIRMED as the trigger** (a replug kills the sftp sessions → sshfs exits → the proxy is orphaned); REJECTED as the cause of the *loop* (the loop is sustained by H7) |
| H1 | vchan server exits on client disconnect | **UNTESTED** (candidate for the initial trigger) |
| H2 | supervisor repeatedly restarts the channel (unparseable cmdline / domid mismatch) | **UNTESTED** (candidate for the initial trigger) |
| H4 | XenStore connection broken (the 10:11 EBADF) | **UNTESTED** (candidate for the initial trigger) |
| H5 | sshfs or vchan client bug (resource leak, fd issue, race) | **UNTESTED** |
| H6 | FUSE mount instability (kernel FUSE connection drops) | **UNTESTED** (low priority) |

## 5. Significant experiments and results

This was a **code-reading investigation** (diagnosis only, no appliance access).
The "experiments" were targeted code reads and doc cross-references:

- **EXP-1**: Read `start_sftp_channel` / `stop_sftp_channel` /
  `sftp_channel_alive` / `channel_vchan_domid` in `_sys_usb_controller.py`.
  **Result**: a channel restart kills the vchan server and tears down the ring
  (findings §3). The supervisor's "treat unparseable cmdline as dead" logic is
  conservative and could trigger a restart loop (findings §4).
- **EXP-2**: Read the channel supervisor
  (`__channel_supervisor`, `__reconcile_channels`, `__update_cached_domids`,
  `__read_cached_domid`, `__check_direct_mount_ready`, `__is_channel_alive`).
  **Result**: the supervisor restarts the channel on (a) death, (b) unparseable
  cmdline, or (c) domid mismatch, every 5 s tick (findings §4).
- **EXP-3**: Read the DomU-side mount mechanics (`__mount_locked`, `__watchdog`,
  `__sshfs_opts`, `__generate_vchan_script`, `__kill_sshfs_for_identity_change`).
  **Result**: the 2 s sleep only checks process liveness, not SFTP-session
  liveness; the client script depends on `xenstore-read` (findings §2, §5, §7).
- **EXP-4**: Read the architecture docs (`direct-usb-mount.md`,
  `vchan-tunnel-manager.md`).
  **Result**: the vchan channel is a single ring; the mdev hook does not touch the
  channel; the "proxy-only restart" residual is documented (findings §1, §5, §6).

## 6. Root cause (CONFIRMED)

**Root cause of the loop**: the **orphaned `vchan-socket-proxy` leak** (H7). The
normal unmount/remount/service-stop paths kill only the sshfs **process** (not its
`vchan-socket-proxy` child). When sshfs dies, the proxy is orphaned (reparented to
PID 1) and keeps holding the **single-connection vchan channel** (it is blocked on
the vchan ring and does not exit on stdin EOF). Every subsequent remount's new
proxy **cannot connect** to the channel (held by an orphaned proxy), so sshfs
exits, orphaning another proxy — a self-sustaining crash loop.

**Process tree** (code-verified):
```
DirectMountManager (python; PID in /var/run/safecor-direct-mount.pid)
  └── sshfs  (Popen, start_new_session=True → session+group leader, PGID = sshfs PID)
        └── vchan-socket-proxy -m client  (child of sshfs, via ssh_command → sh → exec;
            NOT double-forked, NOT in its own session/group → same PGID as sshfs)
```

**What each path kills** (code-verified):
- Unmount/remount (`__unmount_mount_locked`, 895-918): sshfs PID only
  (`terminate()`/`kill()`) → **proxy orphaned**.
- Service stop (initd → SIGTERM → `stop()` → `__unmount_mount()`): same → **proxy
  orphaned**.
- Identity-change kill (`__kill_sshfs_for_identity_change`, 813-860): the process
  group (`os.killpg`) → proxy killed (the only path that kills the proxy).

**Decisive experiment** (user-run on the appliance):
- `killall vchan-socket-proxy` + `/etc/init.d/direct-mount start` → the mount
  works (no loop). Killing the orphans frees the channel.
- Then a USB replug → the loop resumes (the remount path re-creates the leak).

This **confirms** H7. The **trigger** that kills the first sshfs (and orphans the
first proxy) is a USB replug (H3: the mdev hook kills the sftp sessions); other
triggers (H1/H2/H4) are possible but the fix breaks the loop regardless.

## 7. Fix design (no product code changes yet)

**Design constraint (user decision)**: process kills must be **DECISIVE** —
`SIGKILL` immediately, **no** `SIGTERM` → wait → `SIGKILL` escalation (avoid
adding latency).

**Recommended fix**: `start_new_session=True` (already in place, line 1007) +
`os.killpg(os.getpgid(sshfs_pid), SIGKILL)` on unmount/remount/service-stop.

- **Why process-group kill over explicit PID tracking**: the proxy is in the same
  process group as sshfs (PGID = sshfs PID); `killpg` reaches both in one call.
  The proxy is spawned by sshfs (not by DirectMountManager), so DirectMountManager
  does not know its PID — tracking it would require fragile `/proc` parsing or
  `pgrep` (race conditions, PID reuse).
- **Exact code locations** (in `_direct_mount_manager.py`):
  1. **`__unmount_mount_locked` (895-918)** — replace the `terminate()`/`wait(10)`/
     `kill()` on the sshfs PID with a single `os.killpg(os.getpgid(sshfs_pid),
     SIGKILL)`. The `killpg` is fast (no bounded wait), so it can stay under the
     mount lock. This fixes the unmount/remount path **and** the service stop path
     (both go through `__unmount_mount_locked`).
  2. **`__unmount` (1026+)** — handle the FUSE mount state after `SIGKILL` (below).
  3. **Service stop path (initd)** — no change needed (goes through
     `__unmount_mount_locked`).
  4. **Optional hardening**: a `pkill`-style sweep of residual
     `vchan-socket-proxy -m client` processes on service stop (a safety net for
     proxies orphaned before the fix was deployed).
- **Cleanup concern (FUSE mount state after SIGKILL)**: sshfs does not unmount
  itself when `SIGKILL`ed; the FUSE mount is left **dead** but still **mounted**.
  `fusermount -u` should not hang (the kernel aborts in-flight requests), but may
  fail with `EBUSY` if a process holds the mount. **Recommendation**: keep the
  `timeout=10` on `fusermount -u` and add a **lazy umount fallback**
  (`fusermount -uz` / `umount -l`) on failure/timeout; optionally verify the
  unmount (`mountpoint -q /media/usb`) before the remount to avoid stacking a new
  mount on a dead one (issue #280's "remount would stack on it" concern).

## 8. Remaining uncertainties and limitations

1. **The initial trigger** that kills the first sshfs (and orphans the first
   proxy) is not pinned down: a USB replug (H3, confirmed by the experiment) or
   another cause (H1 server exit / H2 supervisor restart / H4 XenStore breakage /
   H5 bug). The fix breaks the loop regardless of the trigger, so this does not
   block the fix.
2. **Does the vchan-socket-proxy server exit on client disconnect?** (H1) — the
   binary is external and its source is not available.
3. **The vchan-socket-proxy client's behavior on stdin EOF** is confirmed by the
   accumulated-processes evidence (it does not exit), but the exact reason (blocked
   on the vchan ring vs. another cause) is not verified from source.
4. **No full appliance log set** was collected (the user ran the decisive
   experiment instead); the log data in §10 is now secondary (for identifying the
   initial trigger, not the loop).

## 9. Recommended next actions

1. **Implement the fix** (as a **separate, authorized** change — not part of this
   diagnosis): in `_direct_mount_manager.py`, replace the sshfs-PID-only kill in
   `__unmount_mount_locked` (895-918) with `os.killpg(os.getpgid(sshfs_pid),
   SIGKILL)` (decisive, per the design constraint), and add a lazy-umount fallback
   in `__unmount` (1026+) for the FUSE mount state after SIGKILL. See §7 for the
   exact locations.
2. **Verify the fix on the appliance**: after deploying, reproduce the loop
   (USB replug) and confirm (a) the mount recovers, (b) no `vchan-socket-proxy`
   processes accumulate (`ps ax | grep vchan-socket-proxy | wc -l` stays ~1), and
   (c) the service stop leaves no residual proxies.
3. **Optional**: identify the initial trigger (H1/H2/H4) using the log data in §10,
   in case a secondary fix is warranted (e.g., a supervisor restart-loop guard).

## 10. Appliance log data (secondary — for the initial trigger, not the loop)

The root cause of the loop is **confirmed** (H7). The following log data is now
**secondary**: it helps identify the **initial trigger** (H1/H2/H4), not the loop.
Collect from the appliance, with timestamps, during a reproduction:

1. **sys-usb channel log** — `/var/log/safecor/direct-mount.log` (the persistent
   channel-lifecycle log, appended by `__log_channel_event` /
   `_append_channel_log`). Look for:
   - Repeated "Channel for <name> is dead (domid N), restarting" events (H1/H2).
   - Repeated "Re-pinning channel for <name>: domid X → Y" events (H2).
   - The domid values (stable or changing?).
   - The interval between restarts (~5 s = supervisor-driven; ~2 s = DomU-driven).
2. **vchan server log** — `/var/run/safecor/direct-mount/vchan-<domain>.log`
   (the stdout/stderr of the socat and vchan-socket-proxy server, redirected by
   `start_sftp_channel`). Look for:
   - Server exits correlated with client disconnects (H1).
   - Bind failures, sftp session errors, or crashes.
3. **DomU `/var/log/messages`** (or the equivalent syslog) — the full remount loop
   with timestamps. Look for:
   - The "remounted" / "terminated" pairs and their gaps (confirm the ~2 s period
     and the 4–5 ms gap).
   - Any XenStore errors (EBADF/EINVAL) persisting through the loop (H4).
   - Any sshfs or vchan-client errors.
4. **mdev log** — `/var/log/safecor/udev.log` (the mdev hook's operations and rc).
   Look for:
   - **Any** USB add/remove/change events during the loop (to re-confirm H3 is
     rejected).
5. **vchan client behavior** — either:
   - The vchan client's log (if it writes one), **or**
   - A `strace` of the `vchan-socket-proxy -m client ...` process (a child of
     sshfs) showing the exact failure (e.g., `xenstore-read` failing with
     EBADF/EINVAL — H4; or a vchan ring connection failure — H1/H2).
6. **The SFTP channel node's ring-ref/event-channel over time** — read
   `/local/domain/system/vchan/<domain>/sftp/{ring-ref,event-channel}` from
   xenstore at multiple points during the loop (e.g., every second for 30 s).
   Look for:
   - Whether the ring-ref/event-channel **changes** over time (a server restart
     would change them — H1/H2).
   - Whether they are **stable** (ruling out a server restart, pointing to H4 or
     H5).
7. **The vchan server's `/proc/<pid>/cmdline` over time** — read the vchan server's
   pidfile (`/var/run/safecor/direct-mount/vchan-<domain>.pid`) and its
   `/proc/<pid>/cmdline` at multiple points during the loop. Look for:
   - Whether the pid **changes** over time (a server restart — H1/H2).
   - Whether the cmdline is **parseable** (the domid argument after `server` —
     if unparseable, H2 is confirmed).

**Minimal set** (if only a few can be collected): items **1** (channel log),
**2** (vchan server log), and **6** (ring-ref/event-channel over time). These three
together distinguish H1/H2 (a server restart changes the ring-ref and the channel
log shows restarts) from H4 (the ring-ref is stable, but the vchan client fails to
read it).

## 11. Relevant artifact paths and line references

- `python/lib/src/safecor/_direct_mount_manager.py`:
  - DISK_STATE subscription (line 292), `__on_disk_state` (311),
    `__process_disk_events` (512), worker disk-event handling (491).
  - `__mount_locked` (982), the 2 s sleep (1015), the process-liveness check
    (1016-1017).
  - `__generate_vchan_script` (943-966), the client script (954-959).
  - `__kill_sshfs_for_identity_change` (813-860).
  - `__sshfs_opts` (920-941) — no `reconnect` (issue #280).
- `python/lib/src/safecor/_sys_usb_controller.py`:
  - `sftp_channel_alive` (384-410), `channel_vchan_domid` (413-448).
  - `stop_sftp_channel` (550-564), `start_sftp_channel` (567-675),
    `_do_stop_sftp_channel` (~510-547).
  - `__channel_supervisor` (1450-1518), `__update_cached_domids` (1520-1542),
    `__reconcile_channels` (1544-1662), `__check_direct_mount_ready`
    (1664-1693), `__is_channel_alive` (1695-1709), `__get_channel_domid`
    (1711-1722), `__read_cached_domid` (1270-1287),
    `__run_channels_helper` (1413-1442), `__log_channel_event` (1253-1268).
  - The "treat unparseable cmdline as dead" logic (1588-1591); the re-pin logic
    (1592-1615).
- `python/lib/src/safecor/_xenstore.py`: `__do_monitor` failure loop (5
  consecutive failures → give up), `__READ_WATCH_MAX_FAILURES = 5`,
  `__READ_WATCH_BACKOFF = 0.5`.
- `python/lib/src/safecor/_disk_monitor.py`: the DISK_STATE publisher (pyudev).
- `python/lib/src/safecor/_notification_factory.py`:
  `create_notification_disk_state` → `{"disk": ..., "state": ...}`.
- `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh`: `kill_sessions`
  (SIGKILL, commit 5d3a934), the remove branch, the commented-out final
  unconditional `kill_sessions` (line 246). No xenstore operations.
- `setup/packages/safecor/safecor-sys-usb/safecor-dm-channels.py`: the root helper
  bridging to `start_sftp_channel` / `stop_sftp_channel`.
- `docs/architecture/components/direct-usb-mount.md`: §The chain (the SFTP chain),
  line 36 (the mdev hook does not touch the vchan channel), line 86 (the
  "proxy-only restart" residual), §SFTP Channel Supervisor (ADR 0006).
- `docs/architecture/components/vchan-tunnel-manager.md`: line 38 (the server
  creates the channel at runtime), line 79 (a server that exits is reaped and
  restarted by the discovery loop — Dom0 context).
- Prior investigations (reused for established facts):
  - `.opencode/investigations/usb-replug-sshfs-stale/findings.md`.
  - `.opencode/investigations/disk-state-dm-remount-contract/findings.md`.

## 12. Potential reusable knowledge for Memory Manager

1. **CONFIRMED root cause (issue #279 follow-up, the infinite remount loop)**: the
   normal unmount/remount/service-stop paths in `DirectMountManager` kill only the
   sshfs **process** (not its `vchan-socket-proxy` child). The orphaned proxy keeps
   holding the single-connection vchan channel and blocks every subsequent remount.
   **Fix**: kill the sshfs **process group** (`os.killpg`, SIGKILL) on
   unmount/remount/stop — the proxy is in the same group (sshfs is started with
   `start_new_session=True`; the proxy is a plain child, not double-forked).
   (Evidence: the decisive experiment — `killall vchan-socket-proxy` + service
   start → the mount works; replug → the loop resumes; `findings.md` §10-11.)
2. **The vchan SFTP channel is a single ring (1:1 client/server)**; a server
   restart tears down the ring and kills the connected client and sshfs. (Evidence:
   `direct-usb-mount.md` §The chain, `vchan-tunnel-manager.md:38`,
   `start_sftp_channel`.)
3. **The channel supervisor's "treat unparseable cmdline as dead" logic is
   conservative** and could trigger a restart loop if the vchan server's cmdline
   is consistently unparseable (e.g., a reused PID). (Evidence:
   `_sys_usb_controller.py:1588-1591`, `channel_vchan_domid:413-448`.)
4. **The "proxy-only restart" residual**: a vchan server restart that reuses the
   same domid and the same ring/event ids does **not** change the channel
   identity, so the DomU channel identity monitor does **not** fire and the stale
   sshfs session is **not** detected by the monitor (only by the watchdog or the
   DISK_STATE subscriber). (Evidence: `direct-usb-mount.md:86`.)
5. **The mdev hook kills only the sandboxed sftp-server sessions, not the vchan
   server**; the vchan channel persists across disk events. (Evidence:
   `direct-usb-mount.md:36`, `mdev-usb-storage.sh`.)
6. **`__mount_locked`'s 2 s sleep only checks sshfs process liveness, not
   SFTP-session liveness** — a broken vchan connection can leave sshfs alive
   (process running) but non-functional, and it exits shortly after. (Evidence:
   `_direct_mount_manager.py:1015-1017`.)
7. **The vchan client resolves the sys-usb domid at runtime via
   `xenstore-read`**; a broken XenStore connection breaks the client's ability to
   connect. (Evidence: `_direct_mount_manager.py:954-959`.)

> **Note**: item 1 is a **confirmed root cause** (established by the decisive
> experiment, not just code reading). Items 2–7 are **code-verified facts** (from
> reading the source and the architecture docs), **not** experimentally validated
> solutions. They should be recorded as **diagnostic knowledge** (how the feature
> works and where the failure points are), not as established procedures. The
> **fix** (process-group kill) is a **recommended design** — it is not yet
> implemented or validated on the appliance.
