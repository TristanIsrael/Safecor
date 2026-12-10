# Current State

Concise snapshot of the current project state, maintained by the Memory
Manager. Kept short: ongoing work, active issues, recent validated changes.
History goes to `SESSIONS/`, not here.

## Ongoing work

- **F26-1 (OPEN)** — sustained client-side E2BIG loop on the DirectMountManager
  XenStore channel watch (F24-2 ring-buffer overflow, NOT a WRL flood). Root
  cause not established. Blocks the USB-replug self-heal (§5). Cleared by a
  forced DomU restart. See `SESSIONS/run-26.md` (Findings, F26-1).

## Active issues

- **#276** (XenStore.monitor) → status **"In review"**, run-26 comment added.

## Saphir appliance state (as of 2026-12-10, run 26)

- **safecor-lib 2.0-r5** deployed (Dom0 + all four DomUs), commit `1a56d04`,
  branch `fix/domu-sshfs-event-heal` (commit `7388d2c` pushed).
- **WRL fix VALIDATED**: WRL post-boot count = 6 (boot baseline 3 + one-shot
  domain-creation bursts at each domain recreate). No sustained RS/NIF
  oscillation. No xenstored restart (PID 3704 throughout). Domids stable.
- **Domids**: Dom0=0, saphir-gui=2, saphir-av-eset=4, sys-usb=5,
  saphir-av-clamav=7 (new, after the §7 forced restart; was 6).
- **xenstored**: PID 3704 — no restart for the entire run.
- **saphir-av-clamav (dom 7)**: fresh boot after the forced restart. `/media/usb`
  sshfs mount present and readable; sshfs PID 2768 (S-state); no D-state head.
- **sys-usb (dom 5)**: `/dev/sda` + `/dev/sda1` present; udev remounted
  `/media/usb/BIOS` (vfat rw) after the unbind/rebind recovery.
- **F26-1 E2BIG loop**: cleared by the forced restart (new clamav dom 7 is
  fresh: 0 E2BIG). Dom0 `/var/log/messages` shows 0 E2BIG.
- **Logger**: `wrl-watch-run26.py` still running on Saphir (9178+ lines in
  `/tmp/wrl-watch-run26.log`).

## Pending (out-of-scope, not run criteria)

1. **12 dependabot findings on `main`** (2 critical) — pending.
2. **`direct-mount.initd` root→svc-***: the openrc `.initd` script runs as
   root; a Security audit is needed to move it to a `svc-*` user (project rule:
   `.initd` scripts must run as a regular user).
3. **`reindex-and-sign-repository.sh` `$USER` bug**: the script fails with
   `USER=root` (nonexistent `/root/.abuild/local.rsa`); invoke with an empty
   `USER` variable (see `solutions.md`).
4. **CI `fetch-depth: 1` → `0`**: push-event false green (see `solutions.md`);
   workaround: `workflow_dispatch` + `force-safecor-lib`.
5. **SEC-001**: a second disk with a crafted label — needs the second disk; to
   be run in a later sheet.

## Recent validated changes (run 26, 2026-12-10)

- **WRL fix (2.0-r5) VALIDATED** — the bounded-rebuild backoff (FS-1,
  `_xenstore.py`) removes the library-level amplifier (the Q-OPEN-1
  self-debiter rebuild/resync loop). WRL 3→4→5→6, every new line a one-shot
  domain-creation burst; no sustained RS/NIF oscillation; xenstored PID 3704
  throughout; domids stable. See `SESSIONS/run-26.md`.
- **F26-1 (new, OPEN)** — sustained client-side E2BIG loop on the XenStore
  channel watch (F24-2 ring-buffer overflow, NOT a WRL flood). 582 lines as of
  16:27 UTC (~1/5 s), give-ups at 14:08:34 & 14:15:50 (30 s suspension each).
  No Dom0 WRL. Consequence: channel watch dead → DirectMountManager cannot
  detect a USB replug and re-arm → blocks the §5 self-heal. Root cause not
  established. See `SESSIONS/run-26.md` (Findings, F26-1).
- **Self-heal (sys-usb restart) PARTIAL** — domid cache updates, servers
  re-pin, auto-remount; but remounted mount not functional (D-state read)
  until the §4 reboot (pre-existing stale-mount behavior, F23-2/#280).
- **DomU reboot (clamav) PASS** — monitor alive + visibly re-arming; direct
  mount remounts at boot, healthy.
- **USB replug self-heal (#280) FAIL (pre-existing, not a 2.0-r5 regression)**
  — no self-heal; stale-mount D-state deadlock (F23-2/#280), heal blocked by
  F26-1.
- **Regressions (§6) PARTIAL (4/5 green)** — EIO fast-fail FAIL (pre-existing
  F23-2/#280).
- **USB replug recovery workaround verified** — unbind/rebind the USB
  interface `3-2:1.0` when sysfs rescan fails with EINVAL. See `solutions.md`.
- **Forced-restart recovery of a stuck DomU re-verified** — `restart_domain
  ("<name>", forced=True)` clears the stuck state. See `decisions.md`.
- See `SESSIONS/run-26.md` for the full session record.

## Previous state (run 25, 2026-12-08→09)

- **D1** (XenStore dead-handle detection) FIXED — commit `cc1671a`, lib 2.0.4 /
  pkgrel 4, 2.0-r4 deployed on Saphir.
- **F24-1** (sys-usb restart, early-remount race) PASS.
- **F24-2** (DomU reboot, monitor re-armed, T4 input supervised) PASS.
- **F24-3** (disk-level self-heal, #280 path) PARTIAL PASS — recovery ≤16 s
  confirmed via MQTT; sole gap: probe traces not verifiable (hardware
  observability limit, not a product defect).
- **H1** (XenStore WRL storm) investigation CLÔTURÉ.
- **Q-OPEN-1** RESOLVED (Xen 4.21 source): read-only txn commits ARE debited
  under contention.
- See `SESSIONS/run-25.md` for the full session record.
