# OBJECTIVE — wrl-periodic-cycling

## Problem statement
After a physical USB unplug (2026-12-08 21:37:34 UTC) / replug (21:37:50 UTC) on appliance
"saphir", Dom0 `/var/log/messages` xenstored **write-rate-limit (WRL)** lines RESUMED:
14 new lines between 21:39:28 and 22:18:37 UTC, alternating
`rate limiting restarts` / `not in force recently` with intervals of 31 s to 250 s.

There were **zero WRL lines between 14:11:21 and 21:39:28** (7 h 28 min of silence),
so this oscillation STARTED ~2 min after the USB replug. It is NOT a pre-existing
condition. It is not a storm: no EEXIST (`/var/log/safecor/system.log` frozen at 300
lines since 19:46), all domains healthy, domids unchanged, GUI alive.

## Goal
Root-cause the PERIODIC WRL oscillation and attribute the XenStore writer to a specific
domain + code path + trigger, before test step §4 (F24-2: reboot of the AV DomUs).

## Environment
- Appliance "saphir": Dom0 at 192.168.1.131, Xen 4.21.3, safecor lib 2.0-r4.
- Domids: gui=2, clamav=5 (saphir-av-clamav), eset=6 (saphir-av-eset), sys-usb=7.
- Guest wall clock ≈ Dom0 UTC + 4 min.
- Unplug window (Dom0) 21:37:34 → 21:37:50 = guest-local ≈ 21:41:34 → 21:41:50.

## Key inference (verify only on contradicting evidence)
The current daemon instance (PID 3695, booted Dec 8 12:34) has "is affected" lines only
for dom3 (12:34:09), dom4 (12:34:18) [both destroyed ~14:01–14:03], dom5 (14:03:16),
dom6 (14:11:21). gui (dom2) and sys-usb (dom7) have NEVER emitted "is affected".
Therefore the current silent writer can only be **dom5 (clamav)** or **dom6 (eset)**.

## Constraints
- READ-ONLY on product code: no code changes, no commit/push, no domain restarts,
  no XenStore modifications (read-only watches OK).
- Remote: `ssh admin@192.168.1.131`; credentials `.config/safecor-test/saphir.env`,
  `export SSHPASS="$SAPHIR_PASS"`; Dom0 commands need `sudo -n`.
- PV console (one at a time, `pkill` stale first) is flooded with a binary GUI video dump;
  prefer evidence from guest log files, extract console text with `grep -aoE` + markers.
- Local shell blocks `>` redirects; write remote files via base64 if needed.
- Timebox ~45 min.

## Deliverable
`.opencode/investigations/wrl-periodic-cycling/report.md`:
1. Writer attribution (domain + code path + trigger) or unresolved hypotheses.
2. Impact assessment (are dom5/dom6 XStore RPCs stalling, episode frequency/duration,
   observable product impact).
3. GO / NO-GO for §4 (F24-2 reboot of AV DomUs).
4. Remaining uncertainties; proposed fix IF a lib code path is at fault (do NOT implement).
