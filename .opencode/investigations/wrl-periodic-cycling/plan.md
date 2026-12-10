# PLAN — wrl-periodic-cycling

| Step | Description | Status | Output |
|------|-------------|--------|--------|
| 1 | Current Dom0 WRL state: count + tail -5. Is oscillation still running? | DONE (07:33, then refresh 09:20) | logs/EXP-001-dom0-wrl-current.txt, logs/EXP-001b-wrl-refresh-0920.txt |
| 2 | Code review (local repo, read-only): enumerate ALL safecor lib XenStore write/commit call sites + triggers/periods; AV product scan/rescan loop code | DONE — no production XS writer in repo; no AV product code in repo | logs/EXP-002-code-review-notes.txt |
| 3 | Guest evidence on dom5 then dom6: /var/log/messages window 21:41→now; dmesg for xenbus/usb | INCONCLUSIVE — PV console unreadable (binary GUI flood; guest idle = no failure logging); no guest-log capture | — (see report §7) |
| 4 | Optional: stop ONE suspect DomU's AV scanner svc, observe ≥1 full WRL cycle (~4 min) on Dom0, restart svc | NOT RUN — oscillation self-terminated (frozen 266, silent ≥78 min); nothing active to observe | — |
| 5 | READ-ONLY XStore watch logger on Dom0 (full-tree walk, 1529 nodes) | DONE — v3 logger (PID 3344, 14:05:44 UTC, 3600 s): 0 real mutations ≥27 min, corroborates the stop | wrl-watch3.py, remote /tmp/wrl-watch3.log |
| 6 | Evaluate, write FINDINGS/REPORT, GO/NO-GO for §4 | DONE | report.md, findings.md |

Stop early once the writer is attributed with evidence.

## Final result (2026-12-09 14:35 UTC)
- Oscillation STOPPED at 13:14:27 (Dec 9); WRL count frozen at 266, silent ≥78 min.
- Writer attributed (PROBABLE) to dom5/dom6 AV product code via kernel xenbus (H-B); safecor lib + Dom0 exonerated (H-A rejected).
- Q-OPEN-1 resolved: r4 rebuild/resync is a confirmed self-debiter amplifier.
- v3 watch logger: 0 real XS mutations ≥27 min (corroborates stop); started after the stop so no live writer capture.
- GO/NO-GO for §4 (AV DomU reboot): **NO-GO** as diagnostic (self-terminated; reboot adds no value, carries risk).
- Residual: exact domid/node path + stop mechanism unconfirmed (PV console unreadable). See report.md §6–§9.

## Notes
- h1-xenstore-storm workspace is CLOSED and reference-only: do NOT edit it.
- Reference: h1 logs/xen-4.21-wrl-evidence.txt (sections A, E, G, L) +
  h1 logs/EXP-001-dom0-messages-wrl.txt (Interpretation block).
- Guest clock = Dom0 + 4 min.
