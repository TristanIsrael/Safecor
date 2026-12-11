# Hypotheses

Statuses: `UNTESTED` / `CONFIRMED` / `REJECTED` / `INCONCLUSIVE`.

These replace the original H1–H4 ("remount does not happen") from the pre-redirect
investigation. The redirect established that the remount **does** happen — the
problem is that sshfs keeps dying, producing an infinite remount loop.

## H1 — vchan server exits on client disconnect (single-connection feedback loop)

**Statement**: The `vchan-socket-proxy` server is tied to a single client
connection (the vchan ring is 1:1). When the client disconnects (sshfs dies), the
vchan ring is torn down and the server exits. The sys-usb channel supervisor
restarts the channel every 5 s (`CHANNEL_SUPERVISOR_INTERVAL`), but the DomU
watchdog remounts every ~2 s (the `__mount_locked` 2 s sleep). This timing mismatch
means the DomU keeps remounting while the server is often dead (or being
restarted), so the new client fails to connect and sshfs exits — a self-sustaining
feedback loop.

**Evidence for**:
- The vchan channel is a single ring (1:1 client/server) — `direct-usb-mount.md`
  §The chain, `vchan-tunnel-manager.md` line 38 ("the server side creates the
  channel at runtime and grants read access to the peer domain").
- The supervisor restarts the channel when `sftp_channel_alive` returns False
  (`__reconcile_channels`, `_sys_usb_controller.py:1544`).
- The DomU remount cycle (~2 s) is faster than the supervisor tick (5 s).

**Evidence against**:
- If the server is dead, the client would fail **immediately** (within ms), not
  after ~2 s. The observed behavior (sshfs alive for ~2 s, then dies) suggests the
  client may have connected successfully and sshfs worked briefly before dying.

**What would confirm**: The vchan server log
(`/var/run/safecor/direct-mount/vchan-<domain>.log`) showing the server exiting
shortly after each client disconnect, and the channel log
(`/var/log/safecor/direct-mount.log`) showing repeated "Channel for <name> is dead
(domid N), restarting" events at ~5 s intervals.

**Status**: `UNTESTED`

---

## H2 — supervisor repeatedly restarts the channel (spurious death/mis-pin detection)

**Statement**: The channel supervisor restarts the channel every tick (5 s) because
it spuriously detects the channel as dead or mis-pinned. Specifically:
- `channel_vchan_domid` returns `None` (the vchan server's `/proc/<pid>/cmdline`
  is unparseable, e.g., the pidfile points to a reused PID), and the supervisor
  treats this conservatively as dead (`__reconcile_channels:1588-1591`).
- Or `cached_domid` (from `__update_cached_domids`, reading
  `/local/domain/system/domids/<name>`) does not match `channel_vchan_domid`
  (the domid in the server's cmdline), triggering a re-pin
  (`__reconcile_channels:1592-1615`).

Each restart kills the vchan server (via `_do_stop_sftp_channel`), tears down the
vchan ring, kills the connected client, and kills sshfs.

**Evidence for**:
- The supervisor's "treat unparseable cmdline as dead" logic is conservative and
  could trigger a restart loop if the cmdline is consistently unparseable
  (`_sys_usb_controller.py:1588-1591`, `channel_vchan_domid:413-448`).
- A domid mismatch (stale cache vs. live cmdline) would trigger a re-pin every
  tick (`_sys_usb_controller.py:1592-1615`).

**Evidence against**:
- The supervisor tick is 5 s, but the observed loop period is ~2 s. If the
  supervisor were the driver, the loop period would be ~5 s.
- The domid should be stable (no domain restart in the user's scenario), so a
  persistent domid mismatch is unlikely unless the cache read is returning a wrong
  value.

**What would confirm**: The channel log (`/var/log/safecor/direct-mount.log`)
showing repeated "Re-pinning channel for <name>: domid X → Y" or "Channel for
<name> is dead (domid N), restarting" events at ~5 s intervals, with the domid
values changing or the "dead" detection recurring.

**Status**: `UNTESTED`

---

## H3 — mdev hook kills the SFTP session on a spurious USB event

**Statement**: The mdev hook (`mdev-usb-storage.sh`) kills the sandboxed
sftp-server sessions on a USB add/remove/change event, breaking the SFTP
transport, causing sshfs to exit, and the watchdog to remount.

**Evidence for**:
- The mdev hook unconditionally kills the sftp sessions on disk events
  (`direct-usb-mount.md` line 36).

**Evidence against**:
- The checkpoint explicitly states **"no USB event"** in the second log (10:36).
- The mdev hook kills the **sandboxed sftp-server sessions** (bwrap/sftp-server),
  **not** the vchan server. The vchan channel persists across disk events
  (`direct-usb-mount.md` line 36: "Disk events only kill the sandboxed sftp
  sessions: they never touch the vchan channel node in xenstore").
- The final unconditional `kill_sessions` is commented out (line 246), so without
  a USB event, the hook does not kill the sessions.

**Status**: `REJECTED` (for the 10:36 log — no USB event observed)

---

## H4 — XenStore connection broken, breaking the vchan client's channel-node access

**Statement**: The DomU's XenStore connection is broken (the 10:11 log showed
`read_watch` failing with EINVAL (22), then EBADF (9), and the monitor thread
giving up after 5 consecutive failures). If the XenStore breakage is at the
hypervisor level (or the xenstore device node is broken), it affects **all**
XenStore connections in the DomU, including the vchan-socket-proxy client's own
connection (a separate process with its own XenStore access). The vchan client
script runs `xenstore-read /local/domain/system/domids/sys-usb` to resolve the
peer domid; if this fails (XenStore broken), the domid is empty and the
`vchan-socket-proxy` command fails, so the client cannot connect and sshfs exits.

**Evidence for**:
- The 10:11 log shows XenStore EBADF in the DomU (`_xenstore.py` `__do_monitor`
  failure loop: 5 consecutive failures → give up).
- The vchan client script depends on `xenstore-read` to resolve the sys-usb domid
  (`_direct_mount_manager.py:954-959`).
- If the XenStore breakage is at the hypervisor level, it would affect the vchan
  client's independent XenStore connection.

**Evidence against**:
- The vchan client runs in its **own process** with its **own XenStore
  connection**, independent of the manager's Python `XenStore` instance. A breakage
  in the manager's connection (e.g., a thread-specific fd issue) would not affect
  the client's connection.
- The 10:11 log (XenStore EBADF) and the 10:36 log (remount loop) are ~25 minutes
  apart; it is unclear whether they share a common cause.

**What would confirm**: The vchan client log (or `strace` of the vchan client)
showing `xenstore-read` failing with EBADF/EINVAL, and the DomU's
`/var/log/messages` showing the XenStore breakage persisting through the 10:36
loop.

**Status**: `UNTESTED`

---

## H5 — sshfs or vchan client bug (resource leak, fd issue, race)

**Statement**: sshfs or the vchan-socket-proxy client has a bug (resource leak,
file-descriptor issue, race condition) that causes it to die after ~2 s.

**Evidence for**:
- The observed behavior (sshfs alive for ~2 s, then dies) is consistent with a
  delayed failure (e.g., a resource exhaustion that takes ~2 s to manifest).

**Evidence against**:
- No known bug in sshfs or vchan-socket-proxy that matches this timing.
- The vchan-socket-proxy is an external binary (not in this repo), so its source
  is not available for inspection.

**What would confirm**: `strace` of the sshfs and vchan client processes showing
the exact failure (e.g., an `EBADF` on a specific fd, a `ENOMEM`, a signal).

**Status**: `UNTESTED`

---

## H6 — FUSE mount instability (kernel FUSE connection drops)

**Statement**: The kernel FUSE connection drops, causing sshfs to exit.

**Evidence for**: None specific.

**Evidence against**:
- FUSE connection drops are rare and typically associated with kernel bugs or
  resource exhaustion, neither of which is indicated by the evidence.

**Status**: `UNTESTED` (low priority)

---

## H7 — orphaned vchan-socket-proxy leak blocks the single-connection channel

**Statement**: The vchan-socket-proxy client (a child of sshfs) is NOT killed by
the normal unmount/remount/service-stop paths (they kill only the sshfs process,
not the process group). When sshfs dies, the proxy is orphaned (reparented to
PID 1) and keeps holding the single-connection vchan channel (it is blocked on
the vchan ring and does not exit on stdin EOF). The next remount's new proxy
cannot connect to the channel (held by the orphaned proxy), so sshfs exits,
orphaning another proxy, and the cycle repeats — a self-sustaining crash loop.

**Evidence for (CONFIRMED by experiment)**:
- **User-reported**: ~180+ accumulated `vchan-socket-proxy -m client` processes
  (PIDs 2930→5094, ~11 PID gap ≈ one per ~2 s remount cycle), all on the SFTP
  vchan channel. They survive the service stop.
- **Code-verified**: the normal unmount path (`__unmount_mount_locked`,
  `_direct_mount_manager.py:895-918`) kills only the sshfs process
  (`terminate()`/`kill()` on the sshfs PID), NOT the process group. The proxy
  (in the same process group, PGID = sshfs PID) is orphaned and survives. The
  service stop path (initd → SIGTERM → `stop()` → `__unmount_mount()`) goes
  through the same path, so the proxies survive it. Only
  `__kill_sshfs_for_identity_change` (lines 813-860) kills the process group.
- **Experiment (decisive)**: `killall vchan-socket-proxy` +
  `/etc/init.d/direct-mount start` → the mount works (no loop). Then a USB
  replug → the loop resumes (the remount path re-creates the leak: it kills sshfs
  but not the proxy, which holds the channel and blocks the next remount). This
  confirms the orphaned proxies hold the single-connection vchan channel and
  block subsequent remounts.

**Why the proxies don't exit when sshfs dies**: the proxy is blocked on the
vchan ring read (waiting for data from the server side). When sshfs dies, the
proxy's stdin (pipe from sshfs) reaches EOF, but the proxy does not exit on stdin
EOF (it is blocked on the vchan ring, not stdin). So it keeps holding the channel
connection. (The vchan-socket-proxy is an external binary; this behavior is
confirmed by the accumulated-processes evidence, not by source inspection.)

**Status**: `CONFIRMED` (the leak is the cause of the loop, confirmed by the
experiment)

---

## Priority ranking

1. **H7 (orphaned proxy leak)** — **CONFIRMED** (the cause of the loop, confirmed
   by the experiment). The normal unmount/remount/stop paths kill only sshfs, not
   the vchan-socket-proxy child, which holds the single-connection vchan channel
   and blocks subsequent remounts.
2. **H3 (mdev hook)** — the **trigger** (a USB replug kills the sftp-server
   sessions, breaking the SFTP transport, sshfs exits, the proxy is orphaned).
   REJECTED as the cause of the *loop* (the loop is sustained by H7), but it is
   the trigger that starts it.
3. **H1 (feedback loop via server exit)** — a candidate for the **initial
   trigger** that kills the first sshfs (and orphans the first proxy).
4. **H2 (supervisor repeatedly restarts the channel)** — a candidate for the
   initial trigger.
5. **H4 (XenStore issue)** — a candidate for the initial trigger.
6. **H5 (sshfs/vchan client bug)** — possible.
7. **H6 (FUSE instability)** — unlikely.

## Key unknown (now resolved)

The root cause of the loop is **CONFIRMED** (H7: the orphaned proxy leak). The
remaining open question is the **initial trigger** that kills the first sshfs
(and orphans the first proxy): a USB replug (H3, confirmed by the experiment) or
another cause (H1/H2/H4). The fix (kill the process group on unmount/remount/stop)
breaks the loop regardless of the trigger.
