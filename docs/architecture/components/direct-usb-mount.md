# Direct USB mount (v2)

> **Scope**: the `direct_mount` feature — a DomU mounts `/media/usb` directly from `sys-usb` over a vchan SFTP channel (sshfs).
>
> **Last updated**: 2026-12-10
>
> **Main artifacts**: `SysUsbController` + the `safecor_direct_mount` component (`_sys_usb_controller.py`, sys-usb), the `safecor-dm-channels.py` root helper (sys-usb), `DirectMountManager` (`_direct_mount_manager.py`, DomU), the `sftp` vchan channel, `sshfs`.

## What it is

A DomU with a `direct_mount` entry in its [topology](../../specifications/topology.md) mounts the USB storage **directly** from `sys-usb`, bypassing the file API:

```json
"direct_mount": { "mode": "rw" }
```

- `mode` — `"ro"` for read-only access, `"rw"` for read-write. Default is `"rw"`.
- The mount point is `/media/usb` in the domain; the application sees the same tree as `sys-usb` (`/media/usb/<label>`).

## The chain

```
application (DomU) opens files under /media/usb
  → sshfs (mounted /media/usb, ssh_command = the vchan-sftp script)
  → vchan-socket-proxy, client mode, stdio
      -m client <sys-usb domid> /local/domain/system/vchan/<domain>/sftp -
  → vchan "sftp" PV channel (ring in xenstore /local/domain/system/vchan/<domain>/sftp)
  → vchan-socket-proxy, server mode (sys-usb, one per authorized domain, started by the SysUsbController through the safecor-dm-channels.py doas helper)
  → socat (UNIX-LISTEN /var/run/safecor/direct-mount/vchan-<domain>.sock, fork)
  → bubblewrap (per session: private tmpfs root, /media/usb bound at the same path and made the working directory, sftp-server + setpriv + its libraries + minimal /etc/passwd + musl loader read-only, fresh /dev, unshared pid/ipc/uts/net namespaces)
  → openssh sftp-server (read-only on ro channels, request filters, umask)
```

**Security constraints on the server side**: the `sftp-server` runs in a **per-session bubblewrap sandbox** (`bwrap`, spawned by socat for every connection — no boot-time assembly). The sandbox root is a **private tmpfs** that exists only for the duration of the session: nothing it creates ever reaches the host filesystem or the client's sshfs view. `/media/usb` is bound at the same path (read-only for the `ro` channels) and made the working directory, so the served SFTP root is exactly the USB mount tree. The `sftp-server` binary, the `setpriv` helper (its path is resolved with `shutil.which` at start — it moves across Alpine releases) and the shared libraries `setpriv` needs (resolved with `ldd` at start, so the bind list stays correct across util-linux versions), a **minimal one-account `/etc/passwd`** (written at start, providing only the account the server runs as — `sftp-server` 10+ refuses to start if its own uid is not in `/etc/passwd`), and the musl dynamic loader are bound in read-only; a fresh `/dev` is mounted and the pid/ipc/uts/net namespaces are unshared. The `sftp-server` runs as the dedicated `svc-sys-usb-sftp` service account with no capabilities: `setpriv` (bound in read-only) drops to the account inside the sandbox before exec, and only `CAP_SETUID`, `CAP_SETGID` and `CAP_SETPCAP` remain in the bounding set for the short-lived root switch — the disks are owned by the account (mdev mount options), so no DAC override is needed. `bwrap` pivots twice into the new root and detaches the old one, so the host root filesystem is unreachable from the sandbox (unlike a plain chroot, which a root process can escape). The `sftp-server` is read-only when the channel mode is `ro`, applies request filters and a restrictive umask, and only the domains listed in the topology are authorized (one server per authorized domain).

When a USB disk is added, removed or changed, the mdev hook (`mdev-usb-storage.sh`) unconditionally kills the existing sftp sessions — because each session's sandbox is a mount-table snapshot taken at spawn, so existing sessions do not see the new (or gone) disk mount. The session kill breaks each client's SFTP transport: the clients' sshfs run with **no** `reconnect` option (issue #280 — the in-place reconnect left the in-flight FUSE requests stranded and deadlocked the mount after a replug, run 23 finding F23-2), so a session death is fatal to sshfs and each DomU's `DirectMountManager` watchdog remounts into fresh sandboxes with the current snapshot. The kill is an **exact, regex-free `/proc` scan** — the previous anchored pattern `pkill -f "^bwrap.*sftp-server"` could **never match anything**: the command line starts with the absolute bwrap path `/usr/bin/bwrap`, so the anchored pattern failed (issue #279). Run 23 verified the `pkill`/`pgrep` applets are **present** on the image (`/usr/bin/pkill`, `/usr/bin/pgrep`), so the old no-op was the anchored pattern alone; the scan is kept — exact token comparison, no regex dialect, and it tests without the applet. The scan targets every connection's processes — two `bwrap`-argv processes per connection (the launcher and the monitor, PID 1 of the sandbox namespace; neither ever execs, so both keep the full command line) — plus the sandboxed `sftp-server`; matched pids get SIGTERM, 1 s, then SIGKILL. On removal the kill runs **before** the unmount, which is retried 3× (a reconnecting client may re-spawn a session in between); the final refresh kill is unconditional — after the add/remove/change branch work — and every operation and its rc is logged to `/var/log/safecor/udev.log`. The hook also sanitizes the USB volume label (attacker-controlled input) to a safe single path component, so the mount operations can never escape the mount root (SEC-001). Disk events only kill the sandboxed sftp sessions: they **never touch the vchan channel node** in xenstore — the channel outlives the disk events, so the channel-identity machinery below reacts only to a real channel change, not to disk activity.

### Replug self-heal (issues #279 + #280)

Before #279, the session refresh was a no-op (the anchored pattern never matched), so after a USB replug the existing sessions kept serving the mount-table snapshot taken at spawn: business domains saw stale (or empty) content under `/media/usb` until a full `sys-usb` restart (anomaly A3). The rewritten hook restores the documented refresh: on replug, the stale disk mount is cleaned up (kill-first unmount, 3× retry), the new disk is mounted, and the unconditional refresh kill breaks every client's SFTP session — with no `reconnect` option (issue #280) the clients' sshfs exit and each DomU's watchdog remounts into a fresh sandbox whose snapshot contains the new disk. Run 23 confirmed the sys-usb side (remount within 8 s, **without restarting `sys-usb`**) and exposed the client-side deadlock of the in-place `reconnect` (F23-2, 3/3 replugs) that #280 removed; the end-to-end "≤ 15 s on the DomU" acceptance awaits the next hardware run with the #280 fix installed.

The DISK_STATE subscriber (point 6 in the `DirectMountManager` section) adds a **4th self-heal path** on top of the watchdog: the sys-usb `DiskMonitor` (pyudev) publishes a `system/disks/state` notification on every disk add/remove/change, and the DomU's `DirectMountManager` reacts by explicitly remounting the sshfs session. This covers the case where the sshfs process is still alive but hung (the vchan close of the killed sftp sessions is not propagated to the DomU, so the watchdog — which only fires on process death — would not trigger). The two paths are complementary: the watchdog covers sshfs death (a session loss the worker did not cause), and the DISK_STATE subscriber covers the hung-but-alive case (a session loss the worker *did* cause via the mdev kill). The double-remount guard (point 6) ensures they never remount twice for the same event.

## The `safecor_direct_mount` component (the single synchronization point)

The readiness of the SFTP side is published as the state of the **`safecor_direct_mount`** component, on `system/discover/components`, by the `SysUsbController` (sys-usb). It is the **single synchronization point** of the feature (NFR-3): the consumers react to its notification, they never poll.

| State | Meaning |
|-------|---------|
| `STARTING` | boot: the SFTP channels are not up yet (domid resolution, channel start, liveness verification), or the direct_mount topology is still **unknown** (no definitive `my_config` answer yet — the channel supervisor re-queries **once per tick** until it is known, then never again), or the start pass failed (domid timeout, helper error, liveness verification failure — an `error` event names the failed domains and the local log records it). Once the topology is **known**, a start failure keeps the component `STARTING` with no retry: recover with `rc-service safecor-sys-usb-controller restart`. Visible in the diagnostics as the SFTP side being broken while the disks are fine. |
| `READY` | every `direct_mount` SFTP channel is started **and verified alive** (pidfiles + UNIX socket, ~1 s settle after the helper), **or** the topology is **known empty** (zero `direct_mount` domains). |
| `OFF` | sys-usb is shutting down or restarting: the consumers unmount. |

The controller resolves the topology with a **one-shot `my_config` query** (a bounded wait in the dedicated channel thread, NFR-1): exactly one request is published and awaited until a definitive answer arrives, and **the answer (the list of direct-mount domains) is then cached for the process lifetime — never queried again once known**. The two states are never conflated (NFR-3): *unknown* (no definitive answer yet, e.g. the query timed out) is re-queried **once per supervisor tick** until it becomes known, while *known empty* (no direct-mount domain in the topology) is a definitive answer — a timeout is never treated as "no domains". The in-flight query is owned by a lock (at most one in flight at a time), so the shared answer interception in `__on_mqtt_message` is exercised from both the startup thread and the supervisor thread without a duplicate request. Each domain's domid is resolved with a **bounded wait** (polling every 1 s, 60 s timeout per domain — blocking is allowed in the dedicated channel thread, NFR-1), starts/stops the per-domain channels through the **`safecor-dm-channels.py`** root helper (run via `doas`, the only privilege elevation — the per-session sandbox needs a root parent to drop to the `svc-sys-usb-sftp` account), and **verifies each started channel is alive** (pidfiles + UNIX socket) before publishing `READY` — a start failure on a known topology keeps the component `STARTING` (issue #270). Every channel-lifecycle event is appended to the local persistent log `/var/log/safecor/direct-mount.log` (created by the controller initd, owned by `svc-sys-usb-controller`), complementing the ephemeral MQTT `Logger`. Documented residual: a **late duplicate** `my_config` response to a query that already timed out could still be accepted as the definitive answer — an accepted risk on the internal bus (the request is an ephemeral publish, and a duplicate response to the same one-shot query carries the same topology).

The `my_config` response topic (`system/topology/my_config/response`) is shared by all topology requesters: the controller publishes `{}` (no filter) to get the **full** topology, while the local `DirectMountManager` on sys-usb publishes `{"domain_name": "sys-usb"}` to get a **filtered** response (only sys-usb in `domains`). The controller's accept filter (`__accept_my_config_response`) therefore requires **both** that `sys-usb` is present in the `domains` list **and** that every name listed in `direct_mount_domains` is also present. The `direct_mount_domains` field is computed globally in `create_my_config` and is never filtered per request, making it a reliable discriminator to distinguish the full topology from a filtered response (issue #273).

The controller user (`svc-sys-usb-controller`, non-root since the #253 refactor) needs read access to `/dev/xen/xenbus` (the xenstore device, root-only by default) to resolve DomU domids and manage vchan channels. The controller initd grants this at boot by changing the device group to `safecor` and setting `chmod 640`; if the read-only permission does not suffice, it falls back to `660` (issue #271).

### socat EXEC address limit (issue #272)

socat's address parser stores each address parameter in a fixed 512-byte buffer. The full `bwrap` command for one sftp-server session is ≈780 bytes (≈781 bytes on Alpine 3.24); passing it inline as the EXEC address causes socat to reject it at parse time with `address "…" too long`. Because socat's log buffer is itself ≈512 bytes, the rejection reason is truncated and never appears in the logs — the symptom is that every `sshfs` mount on a business DomU hangs on any I/O.

The fix uses a **per-domain wrapper script** (`/usr/lib/safecor/tmp/sandbox-<domain>`): the root channels helper (`safecor-dm-channels.py`) writes a single-`exec` script with shlex-quoted arguments at channel start, and the socat EXEC address is reduced to ≈50 bytes (the wrapper path). The wrapper is removed at channel stop. The directory is created `root:safecor` with mode 770 by the controller initd at boot (matching the Dom0 convention of group-accessible paths), and stale wrappers from a previous boot are cleaned up. The `bwrap` path is resolved once at start (like `setpriv`) and stored in the `SandboxContext`.

## `DirectMountManager` (DomU side)

Runs as a standalone process in the DomU. **Event-driven (NFR-3)** — it keeps a persistent MQTT client for the whole process life and reacts to the bus instead of polling:

1. At subscribe time it issues the two one-shot requests allowed by NFR-3: a `my_config` query (the domain's mount mode) and a `discover_components` request (the component states).
2. The one-shot `my_config` answer determines the mode: `RO`/`RW` ⇒ enabled, `False` (not enabled) ⇒ the process logs and **exits cleanly**.
3. On every `safecor_direct_mount` notification it updates the component state (a state update only — NFR-1) and wakes a worker thread:
   - `READY` + mode known + not mounted ⇒ generate the `vchan-sftp` script and mount `/media/usb` with sshfs (read-only option when the mode is `ro`), then start a watchdog thread blocked on the sshfs process.
   - `OFF` ⇒ unmount.
   - `STARTING` ⇒ nothing (the mount waits for `READY`).
4. The **watchdog** is blocked on the sshfs process (an event, not a poll): when sshfs dies it remounts, unless the process is stopping or the component is `OFF` (this also covers the identity-change kill of point 5). Before remounting it unmounts any residual mount (a killed sshfs leaves the FUSE mount in place; only a clean exit self-unmounts) and clears the process handle (issue #280: without the in-process `reconnect`, a USB-replug session loss is a sshfs process death that also funnels through this watchdog). The unmount tries `fusermount -u` first, then falls back to a **lazy** unmount (`fusermount -uz`, then `umount -l`) if the mount is busy or the command times out (issue #279: a SIGKILLed sshfs cannot unmount itself). Before starting a new sshfs, the mount point is checked with `mountpoint -q`: if a residual dead mount is still there, it is unmounted first, and the mount is aborted if the point cannot be freed (issue #280: no stacking on a dead mount). The watchdog and the DISK_STATE worker (point 6) both call the shared `__remount()`; a mount lock serializes the two callers, and the watchdog's double-remount guard (point 6) prevents a second remount when the worker already replaced the process.
5. The **channel identity monitor** (issue #275): after a successful mount, the manager captures the SFTP channel **identity** — (peer domid, ring ref, event channel) — from xenstore, and watches its own channel node with a **deferred** `XenStore.monitor`: the registration is checked on every worker wake (1 s period) and the watch runs on a **dedicated** `XenStore` instance, separate from the worker's own instance (one instance per thread). The watch callback is **flag-only** — it sets a change flag and wakes the worker, with no XenStore read on the watch thread; the worker then re-reads the channel snapshot and decides with the pure function `channel_identity_action(identity, snapshot)` (a change is therefore detected with a ~1 s latency). When the watched parent node vanishes while a watch is active (the class may have dropped the watch) or a registration fails, the worker discards the monitor instance and registers a fresh one on the next wake — at most one live monitor instance at a time; a callback that itself fails is disabled by a safety net and the worker likewise re-registers a fresh instance. On each change notification the decision table below applies:

    | Snapshot against the captured identity | Action |
    |---|---|
    | Identity unchanged | keep the mount |
    | Channel node absent, peer domid unchanged | **wait** — transient (the channel is being recreated); the node will come back |
    | Peer domid changed (a sys-usb restart) | **kill** the sshfs session group |
    | Channel node present, (ring ref, event channel) differs | **kill** the sshfs session group |

    On **kill**, the worker thread (never the watch callback, NFR-1) terminates the sshfs **process group** (sshfs is started in its own session: a single `SIGKILL` to the group — decisive, no `SIGTERM` escalation, the processes are stateless and there is nothing to flush), unmounts and clears the mount state; the **watchdog** (point 4) then remounts against the new channel. The process handle is intentionally **not** cleared by the kill: the watchdog's double-remount coordination check (`self.__sshfs_process is not proc`) would otherwise see a "changed" process and return without remounting. This is the client-side self-heal of the run-21 stale-mount failure: when `sys-usb` restarts, the channel node is deleted and recreated (new domid, new ring), and the stale `sshfs` session pinned to the old ring would otherwise keep running on top of the recreated channel data. The group kill also takes down the `vchan-socket-proxy` child (issue #279: a PID-only kill orphaned the proxy, which kept holding the single-connection vchan channel and blocked every subsequent remount). Documented residual: a restart that reuses the **same** domid *and* the same ring/event ids cannot change the identity — the monitor does not fire and the stale session is not detected (the proxy-only restart case).
6. The **DISK_STATE subscriber** (the 4th self-heal path): the manager subscribes to `system/disks/state` (`Topics.DISK_STATE`) and reacts to `connected` / `disconnected` notifications published by the sys-usb `DiskMonitor` (pyudev-based, `_disk_monitor.py`) on every USB disk add/remove/change. Only these two states trigger a remount; `mounted` / `unmounted` (archive-file-mount only) and `unknown` are ignored. The callback (MQTT thread, NFR-1) is **debounced per state type** with a 1 s window: a multi-partition disk publishes one notification per partition, so the same type repeated within the window collapses to a single remount, while a different type (a connect followed by a disconnect, or vice versa) is never debounced — each distinct transition gets its own sequential remount. The debounced event is enqueued in a thread-safe queue and the worker drains it sequentially on its wake: each event calls the shared `__remount()` (unmount + mount, serialized by the mount lock). When the component is `OFF`, the worker unmounts and **clears** the pending queue (a disk event while OFF is meaningless; the mount is re-created from scratch on `READY`). The watchdog and the worker both call `__remount()`; a `threading.Lock` (`__mount_lock`) serializes the two callers so a concurrent watchdog remount and worker remount cannot interleave their unmount/mount sequences. **Double-remount coordination**: after `proc.wait()` returns, the watchdog checks whether the process it waited on is still the current one (`self.__sshfs_process is not proc`); if the worker's DISK_STATE remount already killed and replaced it, the watchdog does not remount a second time. Documented residual: a **missed notification** (the MQTT message is lost or the manager is not yet subscribed) is not recovered by this path — the watchdog (point 4) still covers the sshfs-death case, but a hung sshfs whose process is still alive (the vchan close is not propagated to the DomU) would only be recovered by the next DISK_STATE event or a domain restart.

The mount is **proactive at the end of the domain startup and kept permanent**, whether or not a USB disk is connected (the sshfs client on the DomU mounts the remote `/media/usb` — the USB tree served by `sftp-server` — at the local `/media/usb`; `sys-usb`'s sandbox serves exactly this path, not the session root `/`). Product applications use `System.is_usb_mountpoint_ready()` / `System.on_usb_mountpoint_ready()` rather than the manager directly.

## Low Level Design (SFTP + inputs channels)

```mermaid
flowchart LR

    %% ---------------- Authorized domain (SFTP client) ----------------
    subgraph BUS["Authorized business/GUI domain — direct USB mount"]
        direction TB
        APP["Product application<br/>access to the USB disk files"]
        SSHFS["sshfs, mounted /media/usb<br/>ssh_command = vchan-sftp script<br/>read-only option for ro channels"]
        VCC["vchan-socket-proxy, client mode, stdio<br/>-m client &lt;sys-usb domid&gt; /local/domain/system/vchan/&lt;domain&gt;/sftp -"]
        APP -->|open files| SSHFS
        SSHFS -->|spawn| VCC
    end

    %% ---------------- sys-usb (SFTP server + input/tty clients) ----------------
    subgraph SYSUSB["sys-usb — USB controller domain, trust low"]
        direction TB
        USBST["USB storage devices<br/>mounted /media/usb/&lt;label&gt;"]
        SFTPS["vchan-socket-proxy, server mode<br/>one per authorized domain, sftp channel<br/>started by the SysUsbController (safecor_direct_mount)"]
        SOCAT["socat<br/>UNIX-LISTEN /var/run/safecor/direct-mount/vchan-&lt;domain&gt;.sock, fork<br/>spawns the sftp-server per connection"]
        SFTP["openssh sftp-server<br/>bwrap sandbox (root /media/usb)<br/>read-only, request filters, umask"]
        INPD["sys-usb controller<br/>inputs daemon, evdev<br/>keyboard, mouse, touch"]
        VCIN["vchan-socket-proxy, client mode<br/>input channel<br/>socket /var/run/safecor/input.sock"]
        VCTY["vchan-socket-proxy, client mode<br/>tty channel, debug mode only"]
        USBST -->|"sandbox root (bind /media/usb)"| SFTP
        SFTPS -->|UNIX socket| SOCAT
        SOCAT -->|spawn, bwrap sandbox| SFTP
        INPD -->|UNIX socket input.sock| VCIN
    end

    %% ---------------- Dom0 (input/tty servers) ----------------
    subgraph DOM0["Dom0"]
        direction TB
        VCS["vchan-socket-proxy servers<br/>input and tty channels, per domain<br/>started by create-vchan-tunnels.py"]
        ORCH["Safecor orchestrator<br/>virtual keyboard, mouse, touch"]
        TTYD["debug tty terminal<br/>debug mode only"]
        GUIAPP["GUI domain application<br/>receives the virtual inputs"]
        VCS -->|input.sock| ORCH
        VCS -->|tty.sock| TTYD
        ORCH -->|virtual inputs| GUIAPP
    end

    %% ---------------- The vchan hops ----------------
    VCC <-->|PV channel sftp<br/>ring in xenstore /local/domain/system/vchan/&lt;domain&gt;/sftp| SFTPS
    VCIN <-->|PV channel input<br/>ring in xenstore /local/domain/system/vchan/&lt;domain&gt;/input| VCS
    VCTY <-->|PV channel tty, debug mode only| VCS

    %% ---------------- Styling (Safecor palette) ----------------
    classDef dom0svc fill:#e8f1fa,stroke:#1f5e97,color:#0b1f4d
    classDef domusvc fill:#e8f1fa,stroke:#3399d9,color:#0b1f4d
    classDef ext fill:#fdf3cf,stroke:#E0CA3C,color:#0b1f4d
    class VCS,ORCH,TTYD,GUIAPP dom0svc
    class APP,SSHFS,VCC,SFTPS,SOCAT,SFTP,INPD,VCIN,VCTY domusvc
    class USBST ext
    style BUS fill:#f5f8fc,stroke:#3399d9,stroke-width:2px,color:#001c6c
    style SYSUSB fill:#fdfdfd,stroke:#9C0D38,stroke-width:2px,color:#001c6c
    style DOM0 fill:#f5f8fc,stroke:#001c6c,stroke-width:2px,color:#001c6c
```

Diagram source: [`../../diagrams/lld-sftp-inputs.mmd`](../../diagrams/lld-sftp-inputs.mmd).

## SFTP Channel Supervisor (ADR 0006)

The `SysUsbController` runs a **channel supervisor thread**
(`__channel_supervisor`) that periodically reconciles all tracked SFTP channels
against the live Xenstore domid map.  Every 5 seconds it:

1. If the direct_mount topology is still **unknown** (no definitive
   `my_config` answer yet), it issues exactly **one** `my_config` query
   (bounded wait, NFR-1) and skips the reconciliation for that tick. A
   timeout keeps the topology unknown — it is **never** treated as "no
   domains" — logs a warning and retries on the next tick. Once **known**
   (possibly empty), the cached domain list is used for the rest of the
   process life and the query is **never issued again** (NFR-3).
2. Checks that the cached domid for each channel matches the live domid in
   Xenstore (from the cached pairs — no topology query).
3. If a channel has died (old domid gone), it restarts the channel with the
   current live domid.
4. If a domain has a `direct_mount` entry but no channel yet, it starts one.
5. Once the topology is known, the channels have been started and every
   channel passes the liveness verification (pidfiles + UNIX socket), it
   publishes `READY` — a **known empty** topology publishes `READY`
   immediately. This is what releases the component from `STARTING` when the
   startup-time query timed out and the supervisor recovered the topology
   (run 21).

This self-heals the **server side** of the SFTP channels after a domain
self-restart (issue #275): when a **business domain** restarts, the supervisor
detects the dead channel (old domid gone) and restarts it against the current
live domid; when **`sys-usb` itself** restarts, the new controller instance
re-runs its startup pass (one-shot `my_config` query, domid resolution,
channel start, liveness check) and republishes `READY`.  The **client side**
recovers through the `DirectMountManager` channel-identity monitor (see
above): the restart deletes and recreates the channel node, the identity
change kills the stale `sshfs` session group and the watchdog remounts
against the new channel — run 21 showed the server side alone was not
enough: the stale mount kept running on top of the recreated channel data
until the `sshfs` process was killed by hand.

## Related

- [sys-usb-controller.md](sys-usb-controller.md) — the server side context
- [vchan-tunnel-manager.md](vchan-tunnel-manager.md) — the sftp channel in the vchan model
- [../../development/protocol.md](../../development/protocol.md) — `system/topology/my_config`, used by `DirectMountManager`
