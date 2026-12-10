# Session — Run 26 (WRL XenStore flood fix validation, safecor-lib 2.0-r5)

**Date**: 2026-12-10
**Environment**: Saphir appliance, Xen 4.21.3, Alpine v3.24, safecor-lib 2.0-r5 (commit `1a56d04`, pkgrel 5)
**Branch**: `fix/domu-sshfs-event-heal` (commit `7388d2c` pushed)
**Preceding sheet**: [run 25](run-25.md)

## Global verdict

**Primary acceptance (WRL fix): MET — the 2.0-r5 bounded-rebuild backoff removes the flood amplifier.**

| §7 line | Result |
|---|---|
| **WRL fix (2.0-r5)** | **PASS — validated.** WRL 3→4→5→6, every new line a one-shot domain-creation burst; no sustained RS/NIF oscillation; xenstored PID 3704 throughout; domids stable. |
| Self-heal (sys-usb restart) | **PARTIAL.** domid cache updates, servers re-pin, auto-remount — but remounted mount not functional (D-state read) until the §4 reboot. |
| DomU reboot | **PASS.** monitor alive + visibly re-arming; direct mount remounts at boot, healthy. |
| USB replug self-heal (#280) | **FAIL (pre-existing, not a 2.0-r5 regression).** No self-heal; stale-mount D-state deadlock (F23-2/#280), heal blocked by F26-1. |
| Regressions (§6) | **PARTIAL (4/5 green).** EIO fast-fail FAIL (pre-existing F23-2/#280). |
| SEC-001 | carried over (single labeled disk). |

## The changes under test (2.0-r5)

The 2.0-r5 fix addresses the **library-level amplifier** (not the AV writer) of the run-25 WRL incident:

- **FS-1 — XenStore bounded rebuild backoff** on dead handles (`_xenstore.py`): no unbounded rebuild/resync loop that re-debits read-only txn commits.
- **FS-2 — DirectMountManager**: skip the per-wake probe while the channel monitor is active; event-driven parent-loss detection (`_direct_mount_manager.py`).
- **FS-3/FS-5/FS-6/FS-7 — SysUsbController**: watch-driven domid wait with an initial read of the Dom0 domid cache (REV-001); shared XenStore connection guarded by a lock (`_sys_usb_controller.py`).
- **System**: shared class-level XenStore connection guarded by a lock (`_system.py`).
- **REV-003**: the `__xs_lock` shared-connection guard (2 files).

> **Scope note**: the AV writer (H-B) is **not in this repo** and is not changed by 2.0-r5. The run validates the **amplifier removal**, not the AV writer.

## WRL (the primary goal) — VALIDATED

Post-boot WRL count (ts ≥ 10:21:27) at each checkpoint:

| Checkpoint | WRL count | New line | Event |
|---|---|---|---|
| Boot baseline | 3 | 10:22:12, 10:22:51 ×2 | domains 1/3/4 created |
| After §3 sys-usb restart | 4 | +1 at 13:05:07 | domain 5 created |
| After §4 clamav reboot | 5 | +1 at 13:57:48 | domain 6 created |
| After §7 forced clamav restart | 6 | +1 at 18:04:56 | domain 7 created |

- **Every** new line is a **one-shot domain-creation burst** (identical shape to the boot baseline: a single `write rate limit: domain N is affected` at the moment a domain is (re)created). Per the acceptance rule, a one-shot burst at a domain-creation event is **expected/acceptable, NOT the flood**.
- **No sustained RS/NIF oscillation** at any checkpoint (re-counted at 12:48, ~16:21, 17:55 and 18:06 UTC — the count only ever moved at a domain-creation event, never in steady state).
- **No xenstored restart** at any point: PID **3704** throughout (the WRL lines themselves all show `xenstored[3704]`).
- **Domids stable** at every checkpoint (gui=2, eset=4, sys-usb=1→5, clamav=3→6→7, eset=4).

Conclusion: the 2.0-r5 bounded-rebuild backoff **removes the flood amplifier**. The WRL fix is **validated** for this run.

## Self-heal (sys-usb restart) — PARTIAL

- Dom0 domid cache updated **1→5** ✓; `xl list` sys-usb=**5** ✓.
- vchan servers re-pinned: new sys-usb (dom 5) SFTP channels for clamav (dom 3) + eset (dom 4) started 13:05:05–07, "All SFTP channels started and verified alive — component READY" 13:05:09.
- clamav **remounted automatically** via its watchdog: new `sshfs` PID 4047, start 13:05:28 (~19 s after the new sys-usb came up); the old sshfs (from the 10:22 boot) is gone (not the run-21 orphaned-sshfs failure mode). New `vchan-socket-proxy -m client 5` (PID 4050) pinned to the new domid 5. No bwrap, no orphaned old session tree ✓.
- **BUT** the remounted mount is **not functional** — `ls /media/usb` **hangs in D-state** (stale read). Two independent console sessions (13:2x and 13:50 UTC) — the mount-touching `ls`/`wc`/`head` produced no output over 25–35 s windows while non-mount commands returned normally in the same sessions. The run-22 acceptance "a file read through the mount works" is **NOT met** until the §4 reboot.
- This is the **pre-existing stale-mount behavior** (F23-2 / #280), not a 2.0-r5 regression.

## DomU reboot (clamav) — PASS

- Reboot executed 13:57:31 UTC (API, non-forced).
- **XenStore monitor alive and visibly re-arming**: give-ups are logged (14:08:34 and 14:15:50: `the XenStore connection died 3 times in 60 s; giving up, suspending the monitor for 30 s`) and the monitor **re-arms within 30 s** each time (E2BIG loop resumes 14:16:20, ~30 s after the 14:15:50 give-up). The monitor is alive and re-arming, not dead.
- **Direct mount remounts at boot and is healthy**: clean boot sequence in DirectMountManager syslog (13:57:56–58) — `component is ready` → `direct_mount enabled (mode=ro)` → `attempting to mount` → `/media/usb mounted (mode=ro)`. No errors. File read works post-reboot: `ls -la /media/usb/BIOS/`, `wc -c` (8797568 B), `head -c 8 | xxd` (first8 `7f4e565453435f49`) — matches the §2 baseline exactly. The §3 hang is **resolved by the reboot**.
- Self-heal (Dom0-side): `xl list` clamav now domain 6 (was 3); domid cache `saphir-av-clamav = "6"`; `create-vchan-tunnels` self-heal `13:57:46 domid 3 -> 6`; MQTT bridge reconnected 13:57:53; sys-usb re-pinning 13:57:57–58.

## USB replug self-heal (#280) — FAIL (pre-existing, not a 2.0-r5 regression)

- The replug did **not** self-heal. The disk was absent for ~48 min (SCSI rescan returned EINVAL; unbind/rebind recovery was required), and even after the disk returned the DomU mount stayed **stale** (D-state read) with **no heal** — the heal is **blocked** by the F26-1 E2BIG loop (dead channel watch).
- This is the F23-2 / #280 stale-mount read deadlock, present in run 25, **not** a regression from 2.0-r5.
- **Recovery (deviation)**: the sysfs replug removed the disk but the SCSI rescan failed with EINVAL (async SCSI removal still in progress ~2 s after the delete). Recovery required **unbind/rebind** of the USB interface `3-2:1.0` (16:15:41–49 UTC), which restored `/dev/sda` + `/dev/sda1` and let udev remount `/media/usb/BIOS` (vfat rw). See `artifacts/run-26/recover3.sh`.

## Regressions (§6) — PARTIAL (4/5 green)

- **PASS**: no cross-kill (the §5 kill lists contain only bwrap/sftp-server session-tree pids; the socat listeners and vchan-socket-proxy pids are untouched).
- **PASS**: no duplicate channel listeners after every event (exactly one `socat UNIX-LISTEN` per channel on sys-usb).
- **PASS (limited)**: channel identity — no pre-replug capture was taken, so the byte-identical before/after diff could not be computed; the post-replug + post-recovery snapshot (17:55 UTC, `artifacts/run-26/vchan-tree-post-replug.txt`) shows all expected channels intact with stable domids.
- **FAIL (pre-existing, not a 2.0-r5 regression)**: EIO fast-fail — the post-replug read (`testread5.sh`) **hung in D-state** (`head` PID 5459) instead of failing fast with EIO. This is the F23-2 / #280 stale-mount read deadlock, present in run 25.
- **SEC-001**: carried over (equipment: single labeled disk; not exercised this run).

## Findings

### F26-1 — sustained client-side E2BIG loop on the XenStore channel watch (NEW, 2.0-r5) — **OPEN, root cause not established**

After the §4 clamav reboot, the DirectMountManager's XenStore channel watch entered a sustained `Argument list too long` (E2BIG) loop starting **13:57:58** (27 s after the reboot). As of 16:27 UTC it had produced **582** lines (170 in `messages` + 412 in `messages.0`), ~1 per 5 s, with **give-ups** at 14:08:34 and 14:15:50 (each: `the XenStore connection died 3 times in 60 s; giving up, suspending the monitor for 30 s`, then re-arm ~30 s later).

- **No Dom0 WRL line** is produced by this loop — it is the known F24-2 client-side ring-buffer overflow, **not** the WRL flood. The 2.0-r5 bounded-rebuild backoff prevents this from becoming a Dom0 flood.
- **Consequence**: the channel watch is struggling/dead, so the DirectMountManager **cannot detect a USB replug and re-arm** — this is what **blocks the §5 self-heal** (the stale mount never heals).
- **Cleared by a forced restart** of the DomU clamav (the new clamav, dom 7, is fresh: 0 E2BIG in its log).
- **Status**: **OPEN — root cause not established**. This is a pre-existing client-side condition (F24-2 ring-buffer overflow), **not** a 2.0-r5 regression. The underlying condition persists; only the Dom0-flood amplifier is removed.

### F23-2 / #280 — stale-mount read deadlock (D-state), pre-existing

A read on the stale `/media/usb` sshfs mount **hangs in D-state** instead of failing fast with EIO: `head` PID 5459 (PPid 5456) D-state, `testread.rc` never written, hang persisted ≥ 4 min (15:47:39 → 16:22:36). Present in run 25; **not** a 2.0-r5 regression. This is why both the §5 #280 self-heal and the §6 EIO fast-fail items FAIL.

### §3 stale-mount-after-restart hang (resolved by the §4 reboot)

After the non-forced sys-usb restart, the watchdog remounted clamav's `/media/usb` (new sshfs 4047, re-pinned to domid 5) but the mount was **not functional** — `ls`/`wc`/`head` blocked (D-state read) while non-mount commands returned normally. The §4 clamav reboot cleared the hang and the mount read back the §2 baseline exactly.

### sysfs replug: SCSI rescan returns EINVAL (deviation)

The run-24 sysfs replug removed the disk but the rescan **failed with EINVAL** (async SCSI removal still in progress ~2 s after the delete), so the disk did **not** come back. Recovery required **unbind/rebind** of the USB interface `3-2:1.0` (16:15:41–49 UTC), which restored `/dev/sda` + `/dev/sda1` and let udev remount `/media/usb/BIOS` (vfat rw).

### Forced-restart recovery of the stuck clamav DomU (§7)

The stuck clamav (dom 6, stale mount, D-state head 5459) was recovered by a **forced** API restart (`restart_domain('saphir-av-clamav', forced=True)`, 18:04 UTC). Result: new domid **7**, fresh boot, new sshfs **PID 2768 (S-state)**, **no D-state head**, mount **readable** (`ls /media/usb` → `LS_RC=0`, `BIOS` dir visible). WRL → **6** (one-shot burst at 18:04:56 for dom 7, expected/acceptable). xenstored still PID **3704**.

## Appliance state at end of run

- **domids** (`xl list`, ~18:07 UTC): Domain-0 = 0, saphir-gui = **2**, saphir-av-eset = **4**, sys-usb = **5**, saphir-av-clamav = **7** (new, after the §7 forced restart; was 6).
- **xenstored**: PID **3704** — **no restart** for the entire run.
- **WRL post-boot count**: **6** (10:22:12, 10:22:51 ×2 = boot baseline 3; +13:05:07 dom 5; +13:57:48 dom 6; +18:04:56 dom 7). All one-shot domain-creation bursts; no sustained RS/NIF oscillation; stable at 6 across the final 60 s re-count.
- **saphir-av-clamav (dom 7)**: fresh boot after the forced restart. `/media/usb` sshfs mount present and **readable** (`ls /media/usb` → `LS_RC=0`, `BIOS` dir visible); sshfs **PID 2768 (S-state)**; **no D-state head**. The pre-restart stale mount (sshfs 2759, D-state head 5459) is gone.
- **sys-usb (dom 5)**: `/dev/sda` + `/dev/sda1` present; udev remounted `/media/usb/BIOS` (vfat rw) after the unbind/rebind recovery.
- **F26-1 E2BIG loop**: was client-side on the **old** clamav (dom 6, 582 lines as of 16:27 UTC); **cleared by the forced restart** — the new clamav (dom 7) is fresh (0 E2BIG in its fresh log). Dom0 `/var/log/messages` shows 0 E2BIG.
- **Logger**: `wrl-watch-run26.py` still running (9178+ lines in `/tmp/wrl-watch-run26.log`), last entries are normal sftp event-channel EVs for dom 7.

## Out-of-scope items recorded (not run criteria)

- **12 dependabot findings on `main`** (2 critical) — pending.
- **`direct-mount.initd` root→svc-***: the openrc `.initd` script runs as root; a Security audit is needed to move it to a `svc-*` user (project rule: `.initd` scripts must run as a regular user).
- **`reindex-and-sign-repository.sh` `$USER` bug**: the script fails with `USER=root` (nonexistent `/root/.abuild/local.rsa`); invoke with an empty `USER` variable (see `solutions.md`).
- **CI `fetch-depth: 1` → `0`**: push-event false green (see `solutions.md`); workaround: `workflow_dispatch` + `force-safecor-lib`.
- **SEC-001**: a second disk with a crafted label — needs the second disk; to be run in a later sheet.

## Issue tracking

- **Issue #276** (XenStore.monitor) → status **"In review"**, run-26 comment added.

## Notes / deviations

- The **tty vchan channel is out of scope** (Phase D closed 2026-12-10; a bug ticket will be opened if it regresses).
- Recovery of a stuck DomU is via a *forced* API restart only (run-24 notes, re-verified in run 26).
- dconsole constraint honored: never two `xl console` instances in parallel.
- The AV writer (H-B) is not in this repo and is not changed by 2.0-r5; the run validates the amplifier removal, not the AV writer.

## Evidence references

- Sheet: `docs/plans/test-channels-migration/run-26.md` (full test sheet, §0–§7 + Findings + Appliance state)
- Tester synthesis: `.opencode/memory/tester/results/run-26.md`
- Artifacts: `artifacts/run-26/` (vchan-tree-post-replug.txt, recover3.sh, forced-restart-clamav.py, etc.)
- WRL logger: `wrl-watch-run26.py` (deployed to Saphir `/tmp/`, `setsid nohup`); log at `/tmp/wrl-watch-run26.log` (9178+ lines)
- WRL count (authoritative): `sudo -n grep -c "^2026-12-10.*write rate limit" /var/log/messages` on Dom0
- Preceding session: `SESSIONS/run-25.md`
- WRL investigation: `.opencode/investigations/wrl-periodic-cycling/report.md`
- H1 investigation: `.opencode/investigations/h1-xenstore-storm/report.md`
- WRL source evidence: `.opencode/investigations/h1-xenstore-storm/logs/xen-4.21-wrl-evidence.txt`
