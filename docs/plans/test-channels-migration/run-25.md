# Run 25

Hardware validation of **issue #280 (round 2)** — the DomU sshfs no-self-heal after a USB replug, and the run-24 findings **F24-1** (stale-XenStore race after a sys-usb restart), **F24-2** (invisible XenStore monitor give-up) and **F24-3** (no-op manager logging) — commit **`99f4153`** on `fix/domu-sshfs-event-heal` (branched from `version-2` tip `0263b5f`, round-1 commit `80eb4df`; the branch tip at test time additionally carries the `safecor-lib` 2.0.3 version-alignment build fix — no runtime behavior change). The preceding sheet is [run 24](run-24.md); the spec is [the #280 design note](../sshfs-replug-deadlock/design-note.md) plus the round-2 plan (this sheet's §0).

The changes under test:

- **F24-3 (Medium) — real manager logging.** `DirectMountManager` decisions (mount / remount / kill / monitor state) now go through `SysLogger("DirectMountManager")` with a stderr mirror: every decision must be visible in the DomU `/var/log/messages`.
- **F24-2 (High) — robust XenStore monitor.** On `EBADF`/`EINVAL` the monitor **rebuilds the XenStore connection and re-registers all watches** instead of giving up; 3 handle deaths within 60 s → give-up, an `on_dead` callback fires **once**, and the monitor **re-arms after 30 s**. The monitor-active state is honest (never claims active after a give-up without a real re-arm).
- **F24-1 (High) + the round-1 KO — Option A, the round-2 core.** The manager now subscribes to **`Topics.DISK_STATE`** (published by the sys-usb `DiskMonitor` on every disk connect/disconnect, deduplicated per disk). On **`disconnected`**: probe `ls <mountpoint>` × 3 (5 s timeout each) — a probe failure (non-zero exit **or** timeout: a dead FUSE/sshfs mount hangs or errors) kills the sshfs session, and the **existing watchdog remains the sole remount actor**. On **`connected`**: a single 5 s verify on any existing session — unhealthy → kill; healthy → no action. This closes the run-24 gap: the in-domain sftp kill delivers **no EOF** (the vchan ring survives), so sshfs never exits on its own; the DISK_STATE event is now the **external signal** that forces the kill, and the remount lands on the **fresh** channel state (the disk is back before the watchdog remounts).
- **T4 — vchan supervision, input channel only.** DomU: a new pure-shell openrc initd (`supervise-vchan-input`) runs a **15 s loop** on the input vchan client — absent → start (the same `start-stop-daemon` invocation as `setup-vchan.sh`, same user — **root**, see ADR 0008); hung (fd signature: `/dev/xen/xenbus` present, **no** `gntdev`/`evtchn`, persisting ≥ 60 s) → kill, **`rm -f` the stale unix socket** (a dead client leaves it BOUND), restart. ≤ 3 restarts per boot, then CRIT + give-up (no reboot loop). Dom0: `create-vchan-tunnels.py` gains an established-state supervision for the **msg and input servers only** — never established ≥ 60 s → WARN (once); established then lost > 5 min → stop + recreate. **The tty channel gets no new supervision in this round** (known out-of-scope issue) and keeps its exact current behavior.

Purpose: prove on the appliance that (1) a USB **replug self-heals on the DomU without any restart** (the round-1 KO), (2) the **sys-usb restart** path heals **including the early-remount race** (F24-1), (3) a **DomU reboot** leaves the monitor alive or visibly re-armed (F24-2), (4) nothing regresses (channel identity, no `my_config` flood, no cross-kill, EIO fast-fail).

Preparation:

- [ ] Rebuild **`safecor-lib`** (2.0-r3), **`safecor-domu-base`** (2.0-r1) and **`safecor-core`** (2.0-r1) from the branch at the validated commit; refresh the local repo `/usr/lib/safecor/packages/alpine/x86_64/`, reindex the APKINDEX and rebuild `packages.squashfs` (the DomUs provision from it at boot, run-24/run-23 §0 procedure). `safecor-sys-usb` (2.0-r2) is **untouched**.
- [ ] Install `safecor-lib` on **Dom0**, **sys-usb** and the business DomUs; `safecor-domu-base` on the business DomUs; `safecor-core` on Dom0. Record the installed versions from the db `V:` lines / `apk info -L` headers (apk-tools note, run-23 §0).
- [ ] **Full cold reboot in debug mode with the USB disk connected before boot.**
  - The DomUs' clocks are not time-synchronized: use DomU-internal deltas (start→end, same clock) for the §2 timings.

## 1. Deployment sanity

- [ ] On a business DomU, checksum the changed scripts against the APKBUILD at the test commit (`apk info -L` + `sha512sum`): `setup-vchan.sh` (if modified), the new initd present in the package.
- [ ] **The new supervisor is alive and correctly privileged** (business DomU): the `supervise-vchan-input` service is running, its loop process owned by **root** (ADR 0008 — accepted deviation: the same privilege as the client it supervises, whose `start-stop-daemon` invocation it must reproduce, and whose `/proc/<pid>/fd` table it must read); the input client it manages runs as root, unchanged from the `setup-vchan.sh` convention.
- [ ] **The sshfs invocation guard (carry-over)**: `ps ax -o pid,args | grep [s]shfs` → no `reconnect` in the option string. Record the **sshfs pid** — the §2 baseline.
- [ ] **Baseline** (business DomU): `mount | grep /media/usb` + `ls /media/usb`; record the content file name, size (`wc -c`) and first-8-byte fingerprint (`head -c 8 | xxd`) — must match the run-24 §1 baseline (SEC-001 disk: `M-C9549GGPA-1003.0[FED9].img`, 8797568 B, `7f 4e 56 54 53 43 5f 49`).
- [ ] **Channel baseline** (carry-over): on sys-usb exactly one `socat UNIX-LISTEN` per channel, each paired with its `vchan-socket-proxy`; **no duplicate listeners**.
- [ ] **Dom0 supervision baseline**: the `create-vchan-tunnels` loop shows the msg and input servers **established** (connected clients) within 60 s of boot — **no** "never established" WARN for msg/input in the Dom0 log (the tty server is outside the supervision and is expected to stay unestablished without any WARN from the new logic).

## 2. The replug self-heal on the DomU (the round-2 core)

- [ ] On sys-usb, record the `udev.log` line count before the event (`wc -l /var/log/safecor/udev.log`); read new lines afterwards with `tail -n +<n+1>`.
- [ ] **Start an in-flight I/O probe on the DomU just before the replug** (carry-over): a backgrounded full read of the §1 baseline content file — at the transport loss it must **terminate with an error (EIO)**, not stay stuck.
- [ ] **Replug the USB disk** (sysfs deviation as run-24: `echo 1 > /sys/block/sdX/device/delete` + SCSI rescan).
- [ ] **#280 acceptance**: within **20 s** of the replug, on the DomU `ls /media/usb` shows the disk's (new) content — **without any DomU restart and without any intervention**. The run-24 "no self-heal" form must **not** reproduce.
- [ ] **The sshfs pid changes** (watchdog remount after the DISK_STATE-driven kill): `ps ax -o pid,args | grep [s]shfs` → a **new** pid.
- [ ] **The new logging is visible (F24-3)**: in the DomU `/var/log/messages`, the manager's decisions appear around the event — the DISK_STATE `disconnected` handling (probe → kill, with reason) and the watchdog remount ("the sshfs process terminated, remounting" or equivalent). **This was entirely absent in run 24.**
- [ ] **The EIO probe terminated with an error**, not a hang; the same read re-run after the remount succeeds (full size + first-8 fingerprint identical to the §1 baseline).
- [ ] The `udev.log` timeline keeps the run-24 shape (kill-before-umount ordering, umount/mount/rmdir rc, the second refresh-kill batch after the ADD remount — benign), **zero surviving old session pids**.

## 3. Control — the sys-usb restart path, including the early-remount race (F24-1)

- [ ] Restart **sys-usb** once via the API (non-forced, run-24 §3 command).
- [ ] **The race case heals**: on a business DomU, the remount that lands **early** (≤ ~10 s after the restart — the run-24 F24-1 window) must no longer pin a stale domid/ring: the monitor rebuild/re-sync path (T2) and/or the DISK_STATE signal (T3) must bring the mount back — `ls /media/usb` succeeds within **20 s**, the sshfs pid changes, and the worker's cmdline shows the **fresh** sys-usb domid (`-m client <new domid>`).
- [ ] **The sys-usb-side control holds**: disk auto-mounted; exactly one socat per channel again; **no duplicate listeners**.
- [ ] **No stale-ring hang on either DomU** (run-24 left one DomU permanently broken at +4 s; this time both DomUs must be healthy within 20 s, or the early remount must visibly fail-fast and self-heal via the DISK_STATE path).

## 4. DomU reboot (F24-2 + T4 DomU)

- [ ] Reboot one business DomU (API, non-forced).
- [ ] **The XenStore monitor is alive after boot (F24-2)**: in the DomU log, either the monitor runs without give-up, or — if the boot cascade (E2BIG/EBADF/EINVAL) still occurs — the give-up is **visible** (the `on_dead` CRIT line) **and the monitor re-arms within 30 s** (a subsequent watch registration is observable, e.g. a later identity-change detection works or the re-arm log line appears). The "invisible give-up with `__channel_monitor_active` still True" state of run 24 must **not** be reachable.
- [ ] **The input client is supervised (T4 DomU)**: kill the input vchan client on the DomU (`kill <pid>` — the proxy the `supervise-vchan-input` loop manages) → the supervisor **restarts it within ~15–30 s**, the input stays functional (mouse/touch on the consuming DomU, or the client's fd set shows a fresh gntdev+evtchn pair), and no stale socket blocks the restart (no `bind: Address in use` in the log).
- [ ] **The give-up budget** (T4 DomU): only if a *persistent* input-client start failure occurs naturally (expected: none) — after 3 restarts the loop must log CRIT and stop (no reboot loop). Otherwise: **verified by unit tests + initd review** (record that).
- [ ] The direct mount remounts at boot as before (the proactive `/media/usb` mount) and is healthy (full read + first8 = §1 baseline).

## 5. Regressions

- [ ] **A1 — no `my_config` flood**: on Dom0 `mosquitto_sub -t 'system/topology/my_config/#' -W 30` → **zero** messages.
- [ ] **No cross-kill**: the `udev.log` kill lists contain only bwrap/sftp-server session-tree pids; the `socat` listeners and the `vchan-socket-proxy` pids are untouched before/after the events.
- [ ] **No duplicate channel listeners** after every event (carry-over A2, #279): exactly one `socat UNIX-LISTEN` per channel on sys-usb.
- [ ] **EIO fast-fail** (carry-over): a fresh read right after a transport loss fails fast (`rc=1`), never a D-state hang.
- [ ] **Channel identity** (carry-over): `xenstore-ls -f /local/domain/system/vchan` before and after a replug is byte-identical (the disk event never touches the channel nodes).
- [ ] **SEC-001** (carried over from runs 23/24, still not exercised): a second disk with a crafted label (e.g. `mkfs.ext4 -L 'A/B..' /dev/sdX1` must be served as `/media/usb/NONAME` with the warning line) — needs the second disk; to be run in a later sheet.

## 6. Verdict

- [ ] **#280 (round 2)**: replug self-heals on the DomU in ≤ 20 s without any restart, sshfs pid changes, in-flight I/O fails EIO not hang, decisions visible in the log — **TBD**
- [ ] **F24-1**: the sys-usb restart path heals including the early-remount race on both DomUs — **TBD**
- [ ] **F24-2**: the monitor give-up is visible and self-re-arms (30 s); no invisible dead monitor — **TBD**
- [ ] **T4**: the input client is restarted by the supervisor after a kill (stale socket cleared); the give-up budget holds — **TBD**
- [ ] **Regressions**: §5 all green — **TBD**
- [ ] **SEC-001**: not exercised (equipment: single labeled disk) — **carried over**

## Findings

_(filled after the run)_

## Appliance state at end of run

_(filled after the run)_

## Notes / deviations

- The **tty vchan channel is out of scope for this round** (known Xen-build issue, documented in the project notes): it is not tested, not supervised by the new logic, and any pre-existing tty state is left as-is.
- Recovery of a stuck DomU is via a *forced* API restart only (run-24 notes).
- dconsole constraint honored: never two `dconsole` instances in parallel.
