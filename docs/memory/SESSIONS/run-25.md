# Session — Run 25 (issue #280 round 2)

**Date**: 2026-12-08 → 2026-12-09
**Environment**: Saphir appliance, Xen 4.21.3, Alpine v3.24, safecor-lib 2.0-r4
**Branch**: `fix/domu-sshfs-event-heal`

## Global verdict

**PASS avec réserves** (PARTIAL PASS under strictest reading).

- F24-1 (sys-usb restart path, early-remount race): **PASS** (§15)
- F24-2 (DomU reboot, monitor alive + re-armed, T4 input supervised): **PASS** (§17, back-filled)
- F24-3 (disk-level self-heal, #280 path, §2b): **PARTIAL PASS** — sole gap: probe traces OK→FAIL→OK not verifiable (PV console unreadable + read-only sshfs mount). This is a verification gap, not a product failure.
- Issue #280 itself (the logical replug) was NOT reproduced: the logical replug path does not exercise it.

## F24-3 detail (§2b)

- USB unplug T1: 2026-12-08 21:37:34.072 UTC
- USB replug T2: 2026-12-08 21:37:49.954 UTC
- Recovery: ≤16 s (MQTT evidence: disk re-mounted and listed within the same second as T2)
- EEXIST: clean (no new burst; all 300 from the §3 restart at 19:46)
- Domids unchanged: gui=2, clamav=5, eset=6, sys-usb=7
- SFTP channels stayed alive (no restart)
- Gap: probe traces OK→FAIL→OK NOT VERIFIED — PV console flooded with binary GUI dump; `/media/usb` sshfs mount is read-only by design (no write-to-stick route)

## F24-2 detail (§4)

- Reboot executed by operator 2026-12-09 ~15:15–15:18 UTC
- Self-heal: tunnels vchan re-created at 15:18:12 (dom5→dom8 clamav) and 15:18:20 (dom6→dom9 eset)
- MQTT sockets re-established: `/tmp/mqtt-saphir-av-{clamav,eset}.sock`
- Domid changes: clamav 5→8, eset 6→9; saphir-gui=2, sys-usb=7 unchanged
- Monitor alive, give-up visible and re-armed, T4 input-client supervised

## WRL (XenStore write-rate-limit) cycle

Full cycle documented as an incident (not an F24 criterion):

| Episode | Window (UTC) | Duration | Lines | Termination |
|---------|-------------|----------|-------|-------------|
| 1 | 2026-12-08 21:39:28 → 2026-12-09 13:14:27 | ~15 h 35 m | 266 | auto-stop |
| Post-reboot | 2026-12-09 15:16:37 → 15:18:37 | ~2 min | 20 (counter 266→286) | stop ~2 min, no sustained oscillation |

- Writer: AV product code on DomUs AV via kernel xenbus (H-B attribution; H-A/H-C rejected)
- The WRL loop CAN resume after a DomU AV restart, but did not oscillate in a sustained pattern post-reboot
- H-S (stop mechanism): **inconclusive** on both episodes
- Silent since 2026-12-09 15:18:37

## Key findings

- **Q-OPEN-1 RESOLVED** (source-verified, Xen 4.21): read-only transaction commits ARE debited under contention → r4 rebuild/resync loop is a confirmed self-debiter amplifier
- **D1** (dead-handle detection) FIXED: commit `cc1671a`, lib 2.0.4 / pkgrel 4, CI green, 2.0-r4 deployed on Saphir
- **D2** (supervisor `[crashed]`) RESOLVED: cosmetic OpenRC artifact (script exits 0 by design on non-sys-usb DomUs)
- **H1** (xenstore storm investigation) CLÔTURÉ
- NFR observed: GUI operator latency 3–5 s on USB status change (Saphir, loaded machine) — recorded, not a defect

## Procedural correction (user, 2026-12-08)

The `-b----` state in `xl list` is a normal wait/yield state, NOT a DomU hang. The liveness criterion = `xl console` responsiveness, not the domain state string.

## Out-of-scope items recorded (not run criteria)

- `reindex-and-sign-repository.sh` `$USER` bug (see `solutions.md`)
- CI `fetch-depth: 0` (push-event false green, see `solutions.md`)
- 12 dependabot findings on `main`

## Pending user decisions (no issues created without agreement)

1. Lib fix for Q-OPEN-1 (rebuild/resync self-debiter amplifier) — target: `python/lib/src/safecor/_xenstore.py`, write site L205
2. WRL headroom/throttling for AV DomUs (priority increased: loop CAN resume after restart)
3. Persistent XS watch logger on Dom0 (v3 logger `wrl-watch3.py` expired 2026-12-09 ~15:05; no live watcher on Dom0)
4. Guest log capture for AV DomUs (current domids 8 and 9) `/var/log/messages`

## Evidence references

- Sheet: `.opencode/memory/tester/results/run-25.md` (2120 lines; §17 L2105, §18 L2012, §19 L2055)
- WRL investigation: `.opencode/investigations/wrl-periodic-cycling/report.md`
- H1 investigation: `.opencode/investigations/h1-xenstore-storm/report.md`
- Plan: `docs/plans/test-channels-migration/run-25.md` (read-only)
- WRL source evidence: `.opencode/investigations/h1-xenstore-storm/logs/xen-4.21-wrl-evidence.txt`
