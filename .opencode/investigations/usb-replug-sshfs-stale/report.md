# REPORT — USB replug vs. the DomU sshfs mount (direct USB mount v2)

**Investigation ID:** `usb-replug-sshfs-stale`
**Workspace:** `.opencode/investigations/usb-replug-sshfs-stale/`
**Status:** `COMPLETED`
**Method:** static, read-only analysis of the working tree (no git, no live system)

---

## 1. Direct answer (up front)

**Yes — a mechanism that refreshes the DomU sshfs mount on a USB replug exists,
but it is *indirect*.** The DomU never detects the replug itself. The chain is:

1. The **sys-usb mdev hook** (`mdev-usb-storage.sh`) runs on every USB
   add/remove/change uevent and, **unconditionally at the end**, kills every
   sandboxed sftp session (SIGTERM → 1 s → SIGKILL).
2. Each client's SFTP transport breaks. Because the DomU's sshfs runs
   **without the `reconnect` option** (issue #280), the transport break is
   fatal: **the sshfs process exits**.
3. The DomU's **`DirectMountManager` watchdog** (blocked on the sshfs process)
   sees the death, unmounts any residual FUSE mount, and **remounts** sshfs
   into a fresh session — a fresh bubblewrap sandbox whose mount-table snapshot
   contains the new (or gone) disk.

The **channel-identity monitor (issue #275) is a separate, orthogonal self-heal
path** for domain/channel *restarts* (peer domid or ring/event change). On a
plain replug the identity is unchanged, so it does **not** fire. The DomU's
involvement in a replug is purely reactive to its own sshfs process dying; it
has no direct observation of USB device state.

**Root-cause status: CONFIRMED** (the mechanism is identified and confirmed by
working-tree code, corroborated by the component doc and its run-23 evidence).

---

## 2. Environment and versions

- Working tree: `/Users/tristanisrael/Documents/Sources/Safecor` (analyzed as-is;
  no git history consulted, per constraint).
- Product target: x86_64, Alpine Linux + Xen; Dom0 + DomUs (`sys-usb` core).
- Components involved: `safecor` library (`_direct_mount_manager.py`,
  `_sys_usb_controller.py`, `_disk_monitor.py`, `_system.py`), the
  `safecor-sys-usb` Alpine package (mdev hook + rules + root helper), sshfs,
  bubblewrap, openssh sftp-server, vchan-socket-proxy/socat.
- Issue references carried by the code itself: **#275** (channel-identity
  monitor), **#279** (mdev kill no-op fix), **#280** (remove `reconnect`);
  hardware runs **21** and **23** (finding **F23-2**).

## 3. Confirmed facts (file + line)

### sys-usb side

| # | Fact | Location |
|---|------|----------|
| F1 | USB partition uevents → mdev hook | `setup/packages/safecor/safecor-sys-usb/99-usbdisks.rules` L1–7 |
| F2 | Branch: `add`→mount, `remove`→umount, `change`+FS→mount | `mdev-usb-storage.sh` L221–230 |
| F3 | **Unconditional** `kill_sessions` after the branch work, on every event; exact regex-free `/proc` scan; SIGTERM→1 s→SIGKILL | `mdev-usb-storage.sh` L252, L85–117 |
| F4 | `umount_with_retry`: kill-first, 3× retry (a client may re-spawn a session between kill and umount — "the DomU watchdog remounts the sshfs on session death and dials in again") | `mdev-usb-storage.sh` L131–150, L126–127 |
| F5 | Rationale comment: sandbox mount table is a spawn-time snapshot; the kill (1) breaks the client transport → sshfs exits (no reconnect, #280) → DomU watchdog remounts, (2) releases the disk mount | `mdev-usb-storage.sh` L232–251 |
| F6 | `SysUsbController` hosts a `DiskMonitor` (thread) that publishes `DISK_STATE` CONNECTED/DISCONNECTED on partition add/remove; it does not unmount or touch SFTP | `_sys_usb_controller.py` L794–795; `_disk_monitor.py` L49–81 |
| F7 | Channel supervisor (5 s) reconciles channels vs. live domids only — no USB observation; `safecor_direct_mount` state changes on channel lifecycle only | `_sys_usb_controller.py` L1450–1518, L1094–1135, L1176–1180 |
| F8 | Disk events never touch the vchan channel node (no xenstore operation in the hook) | `mdev-usb-storage.sh` (whole file); `direct-usb-mount.md` L36 |

### DomU side

| # | Fact | Location |
|---|------|----------|
| F9 | `DirectMountManager` subscribes only to `{MY_CONFIG}/response` and `{DISCOVER_COMPONENTS}/response` — **no `DISK_STATE` subscription** | `_direct_mount_manager.py` L255–256 (grep: 0 matches for `DISK_STATE` in file) |
| F10 | Watchdog blocks on `proc.wait()`; on sshfs death (running, component ≠ OFF): unmount residual FUSE mount, clear handle, set work event → worker remounts. Single remount point | `_direct_mount_manager.py` L431–451; `direct-usb-mount.md` L74 |
| F11 | `__sshfs_opts` **omits `reconnect`** (#280); docstring names the mdev-kill chain explicitly and records F23-2 (in-place reconnect deadlocks the mount after a replug: 3/3 replugs, both DomUs, recovered only by restart) | `_direct_mount_manager.py` L727–748 |
| F12 | `channel_identity_action` returns "kill" only on peer-domid change or (ring, event) change vs. known domid; "wait" on transient node absence; "same" otherwise. A plain replug changes nothing → "same" | `_direct_mount_manager.py` L66–121; handler L564–581; kill L647–686 |
| F13 | Component OFF → unmount; READY + mode known + not mounted → mount, capture identity, start watchdog | `_direct_mount_manager.py` L400–404, L406–423 |
| F14 | `System.is_usb_mountpoint_ready()` = point-in-time `/proc/mounts` check; `on_usb_mountpoint_ready(cb)` = one-shot callback per unready→ready transition (2 s poll worker). Not a plug/unplug detector; not wired to the manager | `_system.py` L960–979, L981–1008, L1022–1032 |

### Bus / constants / docs

| # | Fact | Location |
|---|------|----------|
| F15 | `USB_MOUNT_POINT = "/media/usb"`; `Topics.DISK_STATE = f"{DISKS}/state"` | `_constants.py` L75; `_topics.py` L39 |
| F16 | `DISK_STATE` publishers: `DiskMonitor` (sys-usb), `Api`, controller archive handlers (L1895–1898, L1931–1934 — `MOUNT_FILE`/`UNMOUNT_FILE`, not physical disks). Consumers: tests, emulator, `ApiHelper` (product apps). **None in `DirectMountManager`** | `_api.py` L674–688; `_api_helper.py` L23, L41–66 |
| F17 | Component doc: mdev kill → no-reconnect sshfs exit → watchdog remount; "disk events … never touch the vchan channel node … the channel-identity machinery … reacts only to a real channel change, not to disk activity" | `docs/architecture/components/direct-usb-mount.md` L36 |
| F18 | "Replug self-heal (issues #279 + #280)": pre-#279 the refresh was a no-op (anchored `pkill` pattern never matched → anomaly A3: stale/empty content until full sys-usb restart); run 23 confirmed the sys-usb side (remount ≤ 8 s, no sys-usb restart) and exposed the reconnect deadlock (F23-2); end-to-end "≤ 15 s on the DomU" awaits the next hardware run with #280 installed | `direct-usb-mount.md` L38–40 |

## 4. Hypotheses and final statuses

| ID | Hypothesis | Status |
|----|-----------|--------|
| H1 | The DomU directly observes USB device state to refresh the mount | **REJECTED** (F9, F14, F16) |
| H2 | The refresh is indirect: mdev kill → sshfs exit (no reconnect) → watchdog remount | **CONFIRMED** (F2–F5, F10, F11, F17–F18) |
| H3 | The channel-identity monitor (#275) fires on a plain replug | **REJECTED** (F8, F12, F17) |
| H4 | `DISK_STATE` notifications drive the DomU mount refresh | **REJECTED** (F9, F16) |
| H5 | `on_usb_mountpoint_ready()` provides a replug-detection event | **INCONCLUSIVE** — it is a one-shot readiness signal (unready→ready only, once per registration), not a replug detector (F14) |

## 5. Significant experiments and results

All operations were read-only file reads / `rg` searches (see `COMMANDS.md`,
EXP-001…EXP-015). The decisive ones:

- **EXP-004** — full read of `mdev-usb-storage.sh`: confirmed the unconditional
  `kill_sessions` (L252) and the kill-first umount retry (L131–150) in
  working-tree code, not just docs.
- **EXP-010** — grep of `DirectMountManager` subscriptions: only
  `MY_CONFIG/response` + `DISCOVER_COMPONENTS/response` (L255–256). This is the
  single most important negative result: the DomU mount manager does not
  subscribe to any USB-state topic.
- **EXP-009** — read of `_system.py` L930–1032: the product mountpoint API is a
  point-in-time check plus a one-shot ready callback; no unplug event.
- **EXP-015** — re-verified every cited line number against the working tree.

## 6. Trigger table — what refreshes the DomU sshfs mount

| # | Trigger | Detected where | Detection mechanism | DomU action | Fires on a plain USB replug? |
|---|---------|----------------|--------------------|-------------|------------------------------|
| 1 | USB disk add/remove/change | **sys-usb** mdev hook | kernel uevent → `99-usbdisks.rules` → `mdev-usb-storage.sh`; unconditional `kill_sessions` at the end | (indirect) transport break → sshfs exits → **watchdog remount** | **YES — this is the replug path** |
| 2 | sshfs process death (any cause: #1, operator kill, OOM) | DomU `DirectMountManager` | watchdog blocked on `proc.wait()` (event, not poll) | unmount residual + remount | Indirectly (via #1) |
| 3 | SFTP channel identity change (peer domid, or ring/event vs. known domid) | DomU channel-identity monitor | XenStore watch, ~1 s latency, `channel_identity_action` | kill sshfs process group → watchdog remount | **NO** — identity unchanged on replug → "same" |
| 4 | `safecor_direct_mount` component → OFF | DomU `DirectMountManager` | MQTT notification | unmount | NO |
| 5 | `safecor_direct_mount` component → READY (not mounted, mode known) | DomU `DirectMountManager` | MQTT notification | mount | NO (boot / post-shutdown only) |

**Not triggers:** `DISK_STATE` CONNECTED/DISCONNECTED (published on the bus,
consumed only by product apps via `ApiHelper`); `System.is_usb_mountpoint_ready()`
(point-in-time check); `System.on_usb_mountpoint_ready()` (one-shot ready
callback).

## 7. Failure-mode description

The replug "refresh" is a **kill-and-remount**, not an in-place refresh:

1. **Replug** → kernel emits `remove` (and/or `add`/`change`) uevents → mdev hook.
2. **Hook (sys-usb):** `remove` → `umount_with_retry` (kill sessions first —
   their recursive bind mounts hold the disk busy — then umount, 3× retry);
   `add`/`change` → `mount_disk` (stale cleanup, then mount).
3. **Unconditional `kill_sessions`:** SIGTERM/SIGKILL of every bwrap sandbox +
   sftp-server process.
4. **DomU:** every sshfs session's SFTP transport breaks; with no `reconnect`
   option, **sshfs exits**.
5. **DomU watchdog:** `proc.wait()` returns → unmount the residual FUSE mount →
   worker remounts sshfs (fresh vchan script, fresh session, fresh sandbox with
   a current mount-table snapshot containing the new disk).

**Consequences and limits:**

- **Unavailability window:** between the sshfs death and the remount,
  `/media/usb` I/O on the DomU fails (stale FUSE mount / "transport endpoint
  not connected"). The window is not measured on hardware with the #280 fix
  (doc L40: end-to-end "≤ 15 s" acceptance pending; run 23 measured the
  sys-usb side only: remount ≤ 8 s without restarting sys-usb).
- **No in-place reconnect by design** (#280): with `reconnect`, a replug leaves
  the channel identity unchanged, the reconnect re-dials, but in-flight FUSE
  requests are never re-queued → the mount **deadlocks until the domain is
  restarted** (F23-2: 3/3 replugs, both business DomUs). The process-death
  funnel through the watchdog is the deliberate, tested choice.
- **umount EBUSY / respawn race:** on `remove`, a client may re-spawn a session
  between the kill and the umount (the watchdog remounts and dials in again);
  handled by kill-first + 3× retry. If all retries fail, the stale mount
  persists and the *next* disk event retries the cleanup (`mdev-usb-storage.sh`
  L148).
- **Identity-monitor blind spot (documented residual):** a restart that reuses
  the *same* domid **and** the same ring/event ids (proxy-only restart) cannot
  change the identity — the monitor does not fire (`direct-usb-mount.md` L84).
  This concerns restarts, not replugs.
- **Uniform treatment:** the DomU cannot distinguish "sshfs died because of a
  replug" from any other sshfs death; the watchdog remounts in all cases. This
  is by design (single remount point).

## 8. Candidate hook points (if a *direct* replug detection were ever wanted)

Ranked by fit with the existing architecture:

1. **Subscribe `DirectMountManager` to `Topics.DISK_STATE`.** The notification
   already exists on the bus (published by sys-usb's `DiskMonitor` on partition
   add/remove; F6, F16). A subscription would let the DomU react to plug/unplug
   directly (e.g. proactively unmount on DISCONNECTED, or remount on CONNECTED
   without waiting for a process death). NFR-3 compliant (event-driven).
   Caveats: the payload carries only disk name + state (no mount path), and the
   kill-and-remount chain already achieves the refresh — this would add
   earlier/differentiated reaction, not fix a gap.
2. **Publish a dedicated replug event from the mdev hook.** The hook is the
   natural sys-usb-side USB-event handler (it already logs everything to
   `/var/log/safecor/udev.log`). An MQTT publish there (e.g. a new topic, or a
   `DISK_STATE` extension) would carry richer context (label, action, device).
3. **`System.on_usb_mountpoint_ready()` for product apps.** Re-register after
   each unplug to get a "ready again" signal. Limitation: fires only on
   unready→ready, once per registration; it never notifies the unplug itself.
4. **The watchdog.** Already the single remount point (F10); any session loss
   funnels through it — the right place for remount policy, not for USB
   detection.
5. **The channel-identity monitor — the wrong hook.** Extending it to observe
   disk state would conflate two orthogonal failure domains (disk activity vs.
   channel restart); the code and doc explicitly keep them separate (F8, F17).

## 9. Remaining uncertainties and limitations

- **U1.** End-to-end DomU remount latency after a replug with the #280 fix is
  not yet measured on hardware (doc L40). Run 23 measured the sys-usb side only
  (≤ 8 s).
- **U2.** Static analysis: the chain is confirmed by working-tree code plus the
  component doc's run evidence (runs 21/23), but was not re-executed in this
  investigation.
- **U3.** No git history was consulted (constraint); the pre-#279 no-op behavior
  is known only via the doc and the hook's own comments.

## 10. Recommended next actions

1. **No code change is required to answer the question** — the mechanism exists
   and is confirmed. If the concern was "does a replug leave a stale mount?",
   the answer is: *not in the current design* — the unconditional session kill
   plus the no-reconnect watchdog remount covers it (the pre-#279 stale-mount
   anomaly A3 was fixed by the rewritten hook).
2. **Measure the DomU-side remount latency** on the next hardware run with the
   #280 fix installed (closes the open acceptance in `direct-usb-mount.md` L40
   and uncertainty U1).
3. If product apps need *proactive* replug awareness (rather than tolerating
   the unavailability window), evaluate hook point **§8.1** (subscribe
   `DirectMountManager` to `DISK_STATE`) or **§8.2** (hook publish) — both are
   additive and NFR-3 compliant.
4. Keep the identity monitor and the mdev-kill chain separate (do not merge the
   two failure domains).

## 11. Artifact references

| Artifact | Path |
|----------|------|
| Objective | `.opencode/investigations/usb-replug-sshfs-stale/OBJECTIVE.md` |
| Plan + status | `.opencode/investigations/usb-replug-sshfs-stale/PLAN.md` |
| Hypothesis register | `.opencode/investigations/usb-replug-sshfs-stale/HYPOTHESES.md` |
| Command log | `.opencode/investigations/usb-replug-sshfs-stale/COMMANDS.md` |
| Findings | `.opencode/investigations/usb-replug-sshfs-stale/FINDINGS.md` |
| This report | `.opencode/investigations/usb-replug-sshfs-stale/REPORT.md` |
| Logs | `.opencode/investigations/usb-replug-sshfs-stale/logs/` (empty — read-only analysis, no command outputs to capture) |

Key source lines: `mdev-usb-storage.sh` L85–117, L126–150, L221–254;
`_direct_mount_manager.py` L66–121, L255–256, L400–451, L564–581, L647–686,
L727–748; `_sys_usb_controller.py` L794–795, L1094–1135, L1176–1180,
L1450–1518; `_disk_monitor.py` L49–81; `_system.py` L960–1032;
`99-usbdisks.rules` L1–7; `direct-usb-mount.md` L36, L38–40, L74, L84.
