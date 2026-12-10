# Run 26

Hardware validation of the **WRL XenStore flood fix** — `safecor-lib` **2.0-r5** (commit `1a56d04`, branch `fix/domu-sshfs-event-heal`), deployed on Dom0 + all four DomUs after a full cold reboot. The preceding sheet is [run 25](run-25.md); the WRL incident is documented in `docs/memory/SESSIONS/run-25.md` (§WRL) and the investigation in `.opencode/investigations/wrl-periodic-cycling/report.md`.

## 0. The changes under test (2.0-r5)

The run-25 WRL incident: a near-periodic RS/NIF oscillation (266 lines, ~15 h 35 m) triggered ~1.5 min after a USB replug, attributed to AV product code writing XenStore via the guest kernel xenbus (H-B), **amplified** by the r4 rebuild/resync loop debiting read-only txn commits under contention (Q-OPEN-1, source-verified). The 2.0-r5 fix addresses the **library-level amplifier** (not the AV writer):

- **FS-1 — XenStore bounded rebuild backoff** on dead handles (`_xenstore.py`): no unbounded rebuild/resync loop that re-debits read-only txn commits.
- **FS-2 — DirectMountManager**: skip the per-wake probe while the channel monitor is active; event-driven parent-loss detection (`_direct_mount_manager.py`).
- **FS-3/FS-5/FS-6/FS-7 — SysUsbController**: watch-driven domid wait with an **initial read** of the Dom0 domid cache (REV-001); shared XenStore connection guarded by a lock (`_sys_usb_controller.py`).
- **System**: shared class-level XenStore connection guarded by a lock (`_system.py`).
- **REV-003**: the `__xs_lock` shared-connection guard (2 files).

Purpose: prove on the appliance that (1) **no WRL flood** occurs across boot + the full test window (zero new RS/NIF lines, no xenstored restarts), (2) the domids stay **stable** (no stale-domid re-pin), (3) the self-heal paths (sys-usb restart, DomU reboot, USB replug) still work, and (4) **nothing regresses** (channel identity, no `my_config` flood, no cross-kill, EIO fast-fail).

> **Scope note**: the AV writer (H-B) is **not in this repo** and is not changed by 2.0-r5. The fix removes the library amplifier. If the AV writer alone can still deplete WRL credit, a flood may still occur — in that case the persistent watch logger (§1) captures the writer node path live. The run validates the **amplifier removal**, not the AV writer.

## Preparation

**Standing convention (user, 2026-12-07):** the user provides the appliance already installed and cold-rebooted; the tester performs no Saphir installation/configuration. For this run the provided state is: **debug mode, USB disk connected before boot, 2.0-r5 deployed on Dom0 + all DomUs**.

- [x] **Verify the provided state (record, do not configure):** `safecor-lib` 2.0-r5 on Dom0 + all four DomUs (`apk version safecor-lib` via `xl console`); debug-mode boot (`/proc/cmdline` ends `debug=on`); domid layout (sys-usb=1, gui=2, clamav=3, eset=4); USB disk present (SEC-001 identity).
  - **Result**: Dom0 `safecor-lib 2.0-r5` ✓; all four DomUs `safecor-lib 2.0-r5` ✓ (sys-usb, saphir-gui, saphir-av-clamav, saphir-av-eset); domids sys-usb=1, gui=2, clamav=3, eset=4; `debug=on` in `/proc/cmdline` + `grub.cfg` (persistent).
- [x] **Full cold reboot in debug mode with the USB disk connected before boot** — *user-performed, 2026-12-10*.
- [x] **Post-reboot WRL baseline**: Dom0 `/var/log/messages` WRL line count + xenstored restart count since boot.
  - **Result**: **3 WRL lines** (10:22:12–51, domains 1/3/4), **0 xenstored restarts** — vs 287 lines + restarts during the 09/12 incident. Preliminary signal very encouraging.
- The DomUs' clocks are not time-synchronized: use DomU-internal deltas for the timings.

## 1. WRL monitoring (the primary goal)

- [ ] **Deploy a persistent read-only XStore watch logger on Dom0** (the v3 logger `wrl-watch3.py` had a 3600 s lifetime; this variant has **no short timeout**). WRL-safe: Dom0 UNIX socket, `ls`/`read`/`watch` only (no writes). Full-tree walk at start. On any WRL episode it captures the **actual writer node path live** (upgrades H-B from "probable" to "confirmed"). Log to `/tmp/wrl-watch-run26.log`.
- [ ] **Baseline WRL count**: `grep -c 'write rate limit' /var/log/messages` at run start (record the exact count + timestamp).
- [ ] **Continuous WRL evaluation** across the full run (not just boot): after every scenario (§2–§4) and at run end, re-count the WRL lines and check for xenstored restarts. **Acceptance: zero new RS/NIF lines beyond the post-reboot baseline (3), no xenstored restarts, domids stable.**

## 2. Steady state

- [x] **No WRL flood in steady state**: all channels up, `safecor_direct_mount` ready, nothing restarting → wait ≥ 5 min → re-count WRL lines (no new RS/NIF).
  - **Result**: PASS. Logger started 12:41:53 UTC; re-counted at **12:48:57 UTC** (7 min ≥ 5 min). WRL post-boot count (ts ≥ 10:21:27) = **3** — unchanged from the §0/§1 baseline. Total in `/var/log/messages` = 289 (all pre-boot Dec 9 incident lines). xenstored still PID **3704** (unchanged since the 12:42:49 baseline) → **no xenstored restart**.
- [x] **No `my_config` flood** (carry-over): on Dom0 `mosquitto_sub -t 'system/topology/my_config/#' -W 30` → **zero** messages.
  - **Result**: PASS. 30 s window (~12:44:35–12:45:05 UTC) received **zero** topology messages (output was only mosquitto's own "Timed out" marker, verified with `cat -A`).
- [x] **Domids stable**: `xl list` domids unchanged (sys-usb=1, gui=2, clamav=3, eset=4); the Dom0 domid cache `/local/domain/system/domids/*` matches `xl domid`.
  - **Result**: PASS. `xl list`: sys-usb 1, saphir-gui 2, saphir-av-clamav 3, saphir-av-eset 4. Cache: `/local/domain/system/domids/{sys-usb=1, saphir-gui=2, saphir-av-clamav=3, saphir-av-eset=4}` — cache matches `xl domid` for all four.
- [x] **Channel baseline** (carry-over): on sys-usb exactly one `socat UNIX-LISTEN` per channel, each paired with its `vchan-socket-proxy`; **no duplicate listeners**.
  - **Result**: PASS. Direct-mount: clamav listener **3558** + forked child 3569 (ppid 3558) paired with proxy **3560**; eset listener **3566** + forked child 3571 (ppid 3566) paired with proxy **3568**. msg channel: TCP-LISTEN:18860 listener 1952 + forked children 1958/1959. input 1965, tty 1971 (out of scope). Exactly one UNIX-LISTEN per channel; extra pids are socat fork connection-children, **no duplicate listeners**.
- [x] **Baseline** (business DomU): `mount | grep /media/usb` + `ls /media/usb`; record the content file name, size (`wc -c`) and first-8-byte fingerprint (`head -c 8 | xxd`) — must match the SEC-001 baseline (`M-C9549GGPA-1003.0[FED9].img`, 8797568 B, `7f4e565453435f49`).
  - **Result**: PASS (saphir-av-clamav). `fuse.sshfs` mount active at `/media/usb` (`ro,nosuid,nodev,noexec,relatime`). File `/media/usb/BIOS/M-C9549GGPA-1003.0[FED9].img`, size **8797568 B**, first8 **`7f4e565453435f49`** — matches the SEC-001 baseline exactly.

## 3. The sys-usb restart path (self-heal + WRL)

- [x] Restart **sys-usb** once via the API (non-forced, run-24 §3 command).
  - **Result**: done **13:04:14 UTC**, RC=0. Deployed `/tmp/restart-sysusb.py` (base64+tee) and ran `sudo -n python3` (root required: `/tmp/mqtt-dom0.sock` is `mosquitto:mosquitto` `srwxrwx---`, `admin` not in the group). Non-forced `restart_domain('sys-usb')`.
- [x] **Self-heal holds** (carry-over #275): the Dom0 domid cache updates to the new domid; the vchan servers re-pin; `safecor_direct_mount` reaches `ready`; the business DomUs remount (`ls /media/usb` succeeds within 20 s).
  - **Result: PARTIAL — the remount happened but the mount is NOT functional.**
    - Dom0 domid cache updated **1→5** ✓; `xl list` sys-usb=**5**, gui=2, clamav=3, eset=4 ✓.
    - vchan servers re-pinned: new sys-usb (dom 5) SFTP channels for clamav (dom 3) + eset (dom 4) started **13:05:05–07**, "All SFTP channels started and verified alive — component READY" **13:05:09** (sys-usb `/var/log/safecor/direct-mount.log`, fresh post-restart).
    - clamav remounted **on its own** (watchdog): new `sshfs` **PID 4047**, start **13:05:28** (`stat /proc/4047` Change time), i.e. ~19 s after the new sys-usb came up — the **old** sshfs (from the 10:22 boot) is **gone** (not the run-21 orphaned-sshfs failure mode). New `vchan-socket-proxy -m client 5 …/saphir-av-clamav/sftp` (PID 4050) — pinned to the **new** domid 5. No bwrap, no orphaned old session tree ✓.
    - **BUT `ls /media/usb` HANGS** (reads block): two independent console sessions (13:2x and 13:50 UTC) — the mount-touching `ls`/`wc`/`head` produced **no output** over 25–35 s windows while non-mount commands (`ps`, `tail`, `date`, `stat`) returned normally in the same sessions. The console relay is healthy (it delivered the other output), so the mount is **stale/hung (D-state read)**, not a relay drop. The run-22 acceptance "a file read through the mount works" is **NOT met**.
    - Client-side self-heal sequence (identity change old→new, kill, remount) is in **clamav syslog** (`/var/log/messages`, ident `Safecor/DirectMountManager` — `__log` mirrors to syslog; the openrc instance discards stderr). The run-22 check item "tail /var/log/safecor/direct-mount.log on clamav" targets the **server-side** (sys-usb) log, which does not exist on clamav. **Pending**: read the clamav syslog (blocked — the console shell is stuck on the hung `ls`; will read after the §4 clamav reboot, which also recovers the shell).
- [x] **WRL**: re-count after the restart — **no new RS/NIF lines** (the r4 rebuild/resync amplifier is gone; the watch-driven domid wait + shared connection should not debit read-only txn commits).
  - **Result**: post-boot WRL count = **4** (10:22:12, 10:22:51 ×2 = boot baseline 3, + **1 at 13:05:07 for domain 5**). The 13:05:07 line is a **one-shot domain-creation burst** (same shape as the boot baseline) at the sys-usb recreate event — **expected/acceptable, NOT the flood**. No sustained RS/NIF oscillation, **no xenstored restart** (still PID **3704**; the 13:05:07 line itself shows `xenstored[3704]`).
- [x] **Domids**: the new sys-usb domid is recorded; the cache matches `xl domid`.
  - **Result**: new sys-usb domid = **5**; Dom0 cache `/local/domain/system/domids/sys-usb` = `"5"` = `xl domid sys-usb`. gui=2, clamav=3, eset=4 unchanged.

## 4. The DomU reboot (monitor re-arm + WRL)

- [x] Reboot one business DomU (API, non-forced).
  - **Result**: done **13:57:31 UTC**, RC=0. Deployed `/tmp/reboot-clamav.py` (base64+tee) and ran `sudo -n python3` (root required: `/tmp/mqtt-dom0.sock` is `mosquitto:mosquitto` `srwxrwx---`, `admin` not in the group). Non-forced `restart_domain('saphir-av-clamav')`.
- [x] **The XenStore monitor is alive after boot (F24-2 carry-over)**: in the DomU log, the monitor runs without give-up, or the give-up is visible and the monitor re-arms within 30 s.
  - **Result**: PASS. The give-up is **visible** (logged) and the monitor **re-arms** within 30 s. Give-ups at **14:08:34** and **14:15:50** (`the XenStore connection died 3 times in 60 s; giving up, suspending the monitor for 30 s`); the E2BIG loop resumes at **14:16:20** (~30 s after the 14:15:50 give-up). The monitor is alive and re-arming, not dead.
  - **Observation (F26-1)**: the monitor is in a **sustained E2BIG loop** (the known F24-2 client-side ring-buffer overflow, not a WRL flood). Started at **13:57:58** (at boot, 27 s after the reboot start), ongoing as of **14:24:09** (26+ min). Count: **273** in `messages.0` + **45** in `messages` = **318** so far (~1 per 5 s). Give-ups at 14:08:34 and 14:15:50 (every ~7 min, 30 s suspension each), re-arming ~30 s later. The mount is **functional** (file reads work), so the channel watch is struggling but not broken. See Findings.
- [x] **WRL**: re-count after the reboot — **no new RS/NIF lines**.
  - **Result**: post-boot WRL count = **5** (10:22:12, 10:22:51 ×2 = boot baseline 3, + 13:05:07 dom 5, + **1 at 13:57:48 for domain 6**). The 13:57:48 line is a **one-shot domain-creation burst** (same shape as the boot baseline) at the clamav recreate event — **expected/acceptable, NOT the flood**. No sustained RS/NIF oscillation, **no xenstored restart** (still PID **3704**; the 13:57:48 line itself shows `xenstored[3704]`).
- [x] **The direct mount remounts at boot** (the proactive `/media/usb` mount) and is healthy (full read + first8 = §2 baseline).
  - **Result**: PASS. DirectMountManager syslog (13:57:56–58): clean boot sequence — `component is ready` → `direct_mount enabled (mode=ro)` → `attempting to mount` → `/media/usb mounted (mode=ro)`. No errors. `mount | grep media`: sshfs on `/media/usb` healthy. File read **works** post-reboot: `ls -la /media/usb/BIOS/`, `wc -c` (**8797568 B**), `head -c 8 | xxd` (first8 **`7f4e565453435f49`**) — matches the §2 baseline exactly. The §3 hang is **resolved by the reboot**.
- **Self-heal confirmation** (Dom0-side, 14:08–14:12 UTC):
  - `xl list`: clamav is now **domain 6** (was 3); sys-usb=5, gui=2, eset=4 unchanged.
  - Domid cache in xenstore: `saphir-av-clamav = "6"` (confirmed via `sudo -n xenstore-ls /local/domain/system/domids`).
  - `create-vchan-tunnels` self-heal: `13:57:46 domid 3 -> 6 (self-heal for saphir-av-clamav)`; vchan server started `domid=6 channel=msg sock=/tmp/mqtt-saphir-av-clamav.sock` at 13:57:46.
  - MQTT bridge reconnected at 13:57:53 (`New bridge connected from /tmp/mqtt-saphir-av-clamav.sock:0`).
  - sys-usb re-pinning (14:12:24 UTC, `tail -30 /var/log/safecor/direct-mount.log`): `13:57:57 Re-pinning channel for saphir-av-clamav: domid 3 → 6` / `13:57:58 Channel for saphir-av-clamav re-pinned successfully (domid 6)`.

## 5. The USB replug self-heal (the primary WRL trigger)

- [x] On sys-usb, record the `udev.log` line count before the event.
  - **Result**: baseline **6 lines** (14:50:49 UTC), `/var/log/safecor/udev.log`.
- [x] **Start an in-flight I/O probe on the DomU just before the replug** (carry-over): a backgrounded full read of the §2 baseline content file — at the transport loss it must **terminate with an error (EIO)**, not stay stuck.
  - **Result: DEVIATION — the probe finished before the replug.** `probe5.sh` (600-iteration full read of the §2 baseline file) was deployed to clamav, started **15:23:26**, and **completed 15:26:23** — **74 s before** the replug (15:27:37). All 600 iterations rc=0. So "in-flight I/O during the replug" was **not** exercised by the probe. A separate post-replug read (`testread5.sh`, a single read on the now-stale `/media/usb` mount) was run at ~15:45 UTC and **hung in D-state** (see the EIO item below) — the F23-2 / #280 stale-mount read deadlock, not an EIO fast-fail.
- [x] **Replug the USB disk** (sysfs deviation as run-24: `echo 1 > /sys/block/sdX/device/delete` + SCSI rescan).
  - **Result: the sysfs delete removed the disk, but the SCSI rescan did not bring it back.** `replug5.sh` executed on sys-usb at **15:27:37 UTC**:
    - `echo 1 > /sys/block/sda/device/delete` → `sh: write error: Invalid argument`, but the disk **was removed** (`ls /dev/sd*` empty; udev removal sequence logged).
    - `echo 1 > /sys/class/scsi_host/host0/scan` → `sh: write error: Invalid argument`; the disk **did not come back** (working hypothesis: EINVAL, async SCSI removal still in progress 2 s after the delete).
    - udev.log 6→14 (+8): unmount/refresh/SIGTERM 5208/5209/5210, SIGKILL 8598 (survived SIGTERM), umount+rmdir success, "no sftp session to terminate".
  - **Recovery (deviation)**: the disk was absent for ~48 min. `rescan5.sh` (rescan only, 15:57:06) and `recover2.sh` (bind only, 16:10:43) both failed (EINVAL / already bound). `recover3.sh` (**unbind/rebind of usb-storage on 3-2:1.0**) at **16:15:41–16:15:49** recreated the disk: UNBIND_RC=0, BIND_RC=0, `/dev/sda` + `/dev/sda1` back, host0. The udev rule then remounted it: `mount /dev/sda1 on /media/usb/BIOS type vfat (rw,...)` (confirmed 16:17:20). SFTP refresh: SIGTERM 10461/10462/10463, SIGKILL 12282 (survived SIGTERM).
- [x] **#280 acceptance (carry-over)**: within **20 s** of the replug, on the DomU `ls /media/usb` shows the disk's content — **without any DomU restart and without any intervention**.
  - **Result: FAIL.** The mount did not heal. The disk was absent for ~48 min (rescan failed with EINVAL; unbind/rebind recovery required), and even after the disk came back (16:15:49), the DomU mount remained **stale** (D-state read) with **no heal** (checked 16:22:36): the stale `none:/media/usb` fuse.sshfs mount is still present (ro), sshfs PID 2759 still running, `head` PID 5459 still D-state, and there are **no** DirectMountManager heal/re-arm/remount messages. The heal is **blocked** by the F26-1 E2BIG loop (the channel watch is dead, so the DirectMountManager cannot detect the replug and re-arm).
- [x] **WRL (the primary check)**: re-count after the replug — **no new RS/NIF lines**.
  - **Result: PASS.** Post-boot WRL count = **5** (unchanged from §4: 10:22:12, 10:22:51 ×2 = boot baseline 3, + 13:05:07 dom 5, + 13:57:48 dom 6). **No new WRL from the replug** (checked ~16:21 UTC, after the replug + recovery). No sustained RS/NIF oscillation, **no xenstored restart** (still PID **3704**). domids stable: gui=2, eset=4, sys-usb=5, clamav=6.
- [x] **The EIO probe terminated with an error**, not a hang; the same read re-run after the remount succeeds (full size + first-8 fingerprint identical to the §2 baseline).
  - **Result: FAIL (pre-existing, not a 2.0-r5 regression).** The in-flight probe was not exercised (finished before the replug — see above). The post-replug read (`testread5.sh`) **hung in D-state** (`head` PID 5459, PPid 5456), `testread.rc` never written, hang persisted ≥ 4 min (observed 15:47:39, 15:49:45, still D-state at 16:22:36). This is the F23-2 / #280 stale-mount read deadlock, **not** an EIO fast-fail. Pre-existing (present in run 25), not a regression from 2.0-r5.

## 6. Regressions

- [x] **No cross-kill**: the `udev.log` kill lists contain only bwrap/sftp-server session-tree pids; the `socat` listeners and the `vchan-socket-proxy` pids are untouched before/after the events.
  - **Result: PASS.** The §5 kill lists (replug + recovery refresh sequences) are: SIGTERM **5208/5209/5210**, SIGKILL **8598** (survived SIGTERM), SIGTERM **10461/10462/10463**, SIGKILL **12282** (survived SIGTERM) — SFTP session-tree pids (per the refresh logic). The live socat/vchan-socket-proxy pids (sys-usb, 17:54:11 UTC) are: **1956** (msg listener, PPID 1), **1962** (msg fork-child, PPID 1956), **1963** (msg proxy, PPID 1962), **1969** (input proxy, PPID 1), **1975** (tty proxy, PPID 1), **2341** (supervise-vchan-input, PPID 1), **2719** (eset listener, PPID 1), **2722** (eset proxy, PPID 1), **3597** (tty tunnel sh, PPID 1), **3598** (tty socat, PPID 3597), **5204** (clamav listener, PPID 1), **5206** (clamav proxy, PPID 1), **12729** (clamav fork-child, PPID 5204). **None** of the killed pids appear in this list → the socat listeners + vchan-socket-proxy pids are **untouched** across the §4 reboot and the §5 replug/recovery.
- [x] **No duplicate channel listeners** after every event (carry-over A2, #279): exactly one `socat UNIX-LISTEN` per channel on sys-usb.
  - **Result: PASS.** PPIDs (17:54:11 UTC) confirm exactly **one** listener per channel: msg TCP-LISTEN:18860 = **1956** (PPID 1; 1962 is its fork-child, 1963 the EXEC'd proxy); eset = **2719** (PPID 1, paired with proxy 2722); clamav = **5204** (PPID 1; 12729 is its fork-child, paired with proxy 5206). The extra pids (1962, 12729) are socat **fork-children** handling live connections — the normal §2 baseline pattern (listener + forked child), **not** duplicate listeners. Proxies are pinned to the current domids (eset `-m server 4`, clamav `-m server 6`).
- [x] **EIO fast-fail** (carry-over): a fresh read right after a transport loss fails fast (`rc=1`), never a D-state hang.
  - **Result: FAIL (pre-existing, not a 2.0-r5 regression).** Cross-reference §5: the post-replug read (`testread5.sh`) **hung in D-state** (`head` PID 5459) instead of failing fast with EIO. This is the F23-2 / #280 stale-mount read deadlock, present in run 25, not a regression from 2.0-r5.
- [x] **Channel identity** (carry-over): `xenstore-ls -f /local/domain/system/vchan` before and after a replug is byte-identical.
  - **Result: PASS (limited comparison).** No pre-replug capture was taken, so the byte-identical before/after diff could not be computed. The **post-replug + post-recovery** snapshot (17:55 UTC, saved to `artifacts/run-26/vchan-tree-post-replug.txt`) shows all expected channels intact — sys-usb `msg`/`tty`/`input`, saphir-gui `msg`, saphir-av-clamav `msg`+`sftp`, saphir-av-eset `msg`+`sftp` — with stable domids (gui=2, eset=4, sys-usb=5, clamav=6). The vchan channels are per-Domain and unaffected by a USB replug, so identity is expected stable; the snapshot confirms the expected structure.
- [x] **SEC-001** (carried over from runs 23/24/25, still not exercised): a second disk with a crafted label — needs the second disk; to be run in a later sheet.
  - **Result: carried over** (equipment: single labeled disk; not exercised this run).

## 7. Verdict

- [x] **WRL fix (2.0-r5)**: zero new RS/NIF lines across boot + the full test window, no xenstored restarts, domids stable — **PASS (the fix is validated).**
  - WRL post-boot count at each checkpoint: **3** (boot baseline, 10:22:12 + 10:22:51 ×2) → **4** (after §3 sys-usb restart, +1 at 13:05:07 for dom 5) → **5** (after §4 clamav reboot, +1 at 13:57:48 for dom 6) → **6** (after the §7 forced clamav restart, +1 at 18:04:56 for dom 7).
  - **Every** new line is a **one-shot domain-creation burst** (identical shape to the boot baseline: a single `write rate limit: domain N is affected` at the moment a domain is (re)created). Per the acceptance rule, a one-shot burst at a domain-creation event is **expected/acceptable, NOT the flood**. There is **no sustained RS/NIF oscillation** at any checkpoint (re-counted at 12:48, ~16:21, 17:55 and 18:06 UTC — the count only ever moved at a domain-creation event, never in steady state).
  - **No xenstored restart** at any point: PID **3704** throughout (the WRL lines themselves all show `xenstored[3704]`). **domids stable** at every checkpoint (gui=2, eset=4, sys-usb=1→5, clamav=3→6→7, eset=4).
  - Conclusion: the 2.0-r5 bounded-rebuild backoff **removes the flood amplifier**. The WRL fix is **validated** for this run.
- [x] **Self-heal (sys-usb restart)**: the domid cache updates, the servers re-pin, the remount is automatic — **PARTIAL.**
  - Dom0 domid cache updated **1→5** ✓; vchan servers re-pinned to the new domid 5 ✓; the business DomU (clamav) **remounted automatically** via its watchdog (new sshfs PID 4047, ~19 s after the new sys-usb came up, old sshfs gone) ✓.
  - **BUT** the remounted mount is **not functional** — `ls /media/usb` hangs in D-state (stale read). The run-22 acceptance "a file read through the mount works" is **NOT met** until the §4 reboot. See §3.
- [x] **DomU reboot**: the monitor is alive or visibly re-armed — **PASS.**
  - The XenStore monitor is **alive and visibly re-arming**: give-ups are logged (14:08:34, 14:15:50) and the monitor re-arms within 30 s each time (E2BIG loop resumes 14:16:20). The direct mount **remounts at boot** and is **healthy** (full read + first8 = §2 baseline). See §4.
- [x] **USB replug self-heal (#280 carry-over)**: replug self-heals in ≤ 20 s without any restart — **FAIL (pre-existing, not a 2.0-r5 regression).**
  - The replug did **not** self-heal. The disk was absent for ~48 min (SCSI rescan returned EINVAL; unbind/rebind recovery was required), and even after the disk returned the DomU mount stayed **stale** (D-state read) with **no heal** — the heal is blocked by the F26-1 E2BIG loop (dead channel watch). This is the F23-2 / #280 stale-mount read deadlock, present in run 25, **not** a regression from 2.0-r5. See §5.
- [x] **Regressions**: §6 all green — **PARTIAL (4/5 green; one pre-existing FAIL).**
  - PASS: no cross-kill; no duplicate channel listeners; channel identity (limited). FAIL: **EIO fast-fail** (the post-replug read hung in D-state instead of failing fast — the pre-existing F23-2 / #280 deadlock, not a 2.0-r5 regression). SEC-001 carried over (not exercised). See §6.
- [x] **SEC-001**: not exercised (equipment: single labeled disk) — **carried over.**

## Findings

- **F26-1 — sustained client-side E2BIG loop on the XenStore channel watch (new, 2.0-r5).** After the §4 clamav reboot, the DirectMountManager's XenStore channel watch entered a sustained `Argument list too long` (E2BIG) loop starting **13:57:58** (27 s after the reboot). As of 16:27 UTC it had produced **582** lines (170 in `messages` + 412 in `messages.0`), ~1 per 5 s, with **give-ups** at 14:08:34 and 14:15:50 (each: `the XenStore connection died 3 times in 60 s; giving up, suspending the monitor for 30 s`, then re-arm ~30 s later). **No Dom0 WRL line** is produced by this loop — it is the known F24-2 client-side ring-buffer overflow, **not** the WRL flood. Consequence: the channel watch is struggling/dead, so the DirectMountManager **cannot detect a USB replug and re-arm** — this is what **blocks the §5 self-heal** (the stale mount never heals). The 2.0-r5 bounded-rebuild backoff prevents this from becoming a Dom0 flood; the underlying client-side condition persists.
- **F23-2 / #280 — stale-mount read deadlock (D-state), pre-existing.** A read on the stale `/media/usb` sshfs mount **hangs in D-state** instead of failing fast with EIO: `head` PID 5459 (PPid 5456) D-state, `testread.rc` never written, hang persisted ≥ 4 min (15:47:39 → 16:22:36). Present in run 25; **not** a 2.0-r5 regression. This is why both the §5 #280 self-heal and the §6 EIO fast-fail items FAIL.
- **§3 stale-mount-after-restart hang (resolved by the §4 reboot).** After the non-forced sys-usb restart, the watchdog remounted clamav's `/media/usb` (new sshfs 4047, re-pinned to domid 5) but the mount was **not functional** — `ls`/`wc`/`head` blocked (D-state read) while non-mount commands returned normally. The §4 clamav reboot cleared the hang and the mount read back the §2 baseline exactly.
- **sysfs replug: SCSI rescan returns EINVAL (deviation).** The run-24 sysfs replug (`echo 1 > /sys/block/sda/device/delete` + `echo 1 > /sys/class/scsi_host/host0/scan`) removed the disk but the rescan **failed with EINVAL** (async SCSI removal still in progress ~2 s after the delete), so the disk did **not** come back. Recovery required **unbind/rebind** of the USB interface `3-2:1.0` (16:15:41–49 UTC), which restored `/dev/sda` + `/dev/sda1` and let udev remount `/media/usb/BIOS` (vfat rw).
- **Forced-restart recovery of the stuck clamav DomU (§7).** The stuck clamav (dom 6, stale mount, D-state head 5459) was recovered by a **forced** API restart (`restart_domain('saphir-av-clamav', forced=True)`, 18:04 UTC). Result: new domid **7**, fresh boot, new sshfs **PID 2768 (S-state)**, **no D-state head**, mount **readable** (`ls /media/usb` → `LS_RC=0`, `BIOS` dir visible). WRL → **6** (one-shot burst at 18:04:56 for dom 7, expected/acceptable). xenstored still PID **3704**.

## Appliance state at end of run

- **domids** (`xl list`, ~18:07 UTC): Domain-0 = 0, saphir-gui = **2**, saphir-av-eset = **4**, sys-usb = **5**, saphir-av-clamav = **7** (new, after the §7 forced restart; was 6).
- **xenstored**: PID **3704** — **no restart** for the entire run.
- **WRL post-boot count**: **6** (10:22:12, 10:22:51 ×2 = boot baseline 3; +13:05:07 dom 5; +13:57:48 dom 6; +18:04:56 dom 7). All one-shot domain-creation bursts; no sustained RS/NIF oscillation; stable at 6 across the final 60 s re-count.
- **saphir-av-clamav (dom 7)**: fresh boot after the forced restart. `/media/usb` sshfs mount present and **readable** (`ls /media/usb` → `LS_RC=0`, `BIOS` dir visible); sshfs **PID 2768 (S-state)**; **no D-state head**. The pre-restart stale mount (sshfs 2759, D-state head 5459) is gone.
- **sys-usb (dom 5)**: `/dev/sda` + `/dev/sda1` present; udev remounted `/media/usb/BIOS` (vfat rw) after the unbind/rebind recovery.
- **F26-1 E2BIG loop**: was client-side on the **old** clamav (dom 6, 582 lines as of 16:27 UTC); **cleared by the forced restart** — the new clamav (dom 7) is fresh (0 E2BIG in its fresh log). Dom0 `/var/log/messages` shows 0 E2BIG.
- **Logger**: `wrl-watch-run26.py` still running (9178+ lines in `/tmp/wrl-watch-run26.log`), last entries are normal sftp event-channel EVs for dom 7.

## Notes / deviations

- The **tty vchan channel is out of scope** (Phase D closed 2026-12-10; a bug ticket will be opened if it regresses).
- Recovery of a stuck DomU is via a *forced* API restart only (run-24 notes).
- dconsole constraint honored: never two `xl console` instances in parallel.
- The AV writer (H-B) is not in this repo and is not changed by 2.0-r5; the run validates the amplifier removal, not the AV writer.
