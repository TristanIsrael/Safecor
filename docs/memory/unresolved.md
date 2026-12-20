# Unresolved — Open Questions & Backlog (NOT confirmed)

> **Rule**: Everything here is explicitly NOT a verified fact. Items move to `current.md`/`lessons-learned.md` only after verification.
> **Authoritative tracker**: [`../project-status.md`](../project-status.md) — this file lists only the items relevant to platform memory.

## Pending hardware re-validation

- **#275** (vchan domid self-heal): F1–F4 fixes implemented on `version-2`; pending hardware re-validation — OFF path, single business reboot, Saphir simultaneous reboot. Run 21 validated the mechanism but was KO on four findings.
- **#256** (PV channels migration): runs 20/21 NOT GREEN; finalization blocked on #275 hardware validation.
- **#22** (sys-usb hardening, SEC-202): `kernel.modules_disabled` still commented out (temporary measure of #256); point kept open.

## Unverified observations

- **zram pkgrel 3→4** (commit `c87b6eee`): whether a rebuilt `safecor-domu-base` package with the zram post-install has been published and deployed to the business DomUs — **needs confirmation** before claiming DomUs benefit from it.
- **#290 / sys-usb bridge loop**: the diagnosis (mosquitto bridge reconnect loop, no CONNACK over vchan) and its field-test procedure are recorded; the definitive resolution link between this diagnosis and the #290 fix was not re-verified during the 2026-12-20 memory consolidation.

## Backlog (from project-status.md, 2026-12-20 snapshot)

- **#265**: remove libvirt from Dom0 (ADR 0005) — still required by Dom0 in v2.
- **#284**: CI versioned ISO filenames (manual archiving in `archived/iso/` until then).
- **#286**: technical-debt — 293 pre-existing ruff violations.
- **#287**: technical-debt — library coverage 77% → 85% push gate.
## SEC-411 — Memory-Pressure Monitoring (INFO, BACKLOG)

- Monitor `allocstall` and `oom_kill` counters (`/proc/vmstat`) in DomUs to detect memory pressure before OOM kills. Extended 2026-12-20 to business DomUs (zram enabled via #292).
- **SEC-414 (INFO)** folded in: zram worst-case RAM bound — `disksize` = 50% MemTotal is the *uncompressed virtual* size; incompressible data can push real DomU RAM use toward ~50% MemTotal, bounded by `maxmem` == target (no host impact).
- **SEC-415 (INFO)**: compressed secrets at rest in DomU RAM (zram).
- Non-blocking backlog. **SEC-412/SEC-413** were cited in the #292 closing comment as "LOW/INFO, tracked" but never documented and are unrecoverable — **closed as non-actionable; IDs must not be reused**.

## Sys-USB Controller Respawn/Watchdog Gap (OPEN)

- The `direct_mount` controller process is an openrc one-shot with no respawn; on death (e.g. #290 OOM before the zram fix) MQTT state stays stale (`"starting"`) and no READY is ever published. Fix candidate: a supervisor/restart-monitor entry for the controller process.

## Residual sys-usb Cold-Boot Anomalies A1/A2/A3 (OPEN, low priority)

- **A1**: MQTT `my_config` timeout on boot (domain `saphir-sys-usb-5d5734`) — 1/5 T6 boots (boot 4 only). Unresolved.
- **A2**: Transient SFTP liveness-verification failures (peer DomU channels not yet up; recovered within 3 s; timing artifact of concurrent DomU startup) — 2/5 T6 boots. Unresolved.
- **A3**: APKINDEX race on first `apk add` (retried, index rebuilt, succeeded) — 5/5 T6 boots (t≈5 s; pre-existing core-init `packages.squashfs` mount race; apk retried, self-healing). Unresolved (self-healing).
- Not blockers — the domain reaches READY and the product GUI functions normally. Distilled from the purged `direct-mount-starting-no-ready` and `analysis-stall-mount-failure-20261217` investigations (Saphir workspace, 2026-12-20). Note: the source-of-record `a7ef66b` variant listed different frequencies (A1 1/7, A2 450–943 ms latency 3/3, A3 1/3) — intra-source discrepancy; frequencies above are the canonical `current.md` variant adopted 2026-12-19.

## Appliance Reliability — Open Transport Items (from 2026-12-16/18 investigations)

- **ClamAV sshfs D-state hang not recoverable by watchdog** (CONFIRMED): hung sshfs never exits → the exit-based remount watchdog never fires. Open: liveness-based detection/kill (not exit-based).
- **`df /media/usb` hang in clamav DomU** (PROBABLE): transport mechanism source-confirmed; memory-pressure trigger refuted (Phase 2 §13); hang not directly observed. Open: confirm transport mechanism against a live reproduction.
- Distilled from the purged Saphir investigation workspaces `analysis-stall-mount-failure-20261217` and `clamav-sshfs-df-hang` (2026-12-20); facts preserved here, raw logs deleted.
