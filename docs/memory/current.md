# Current Memory — Active Work & Recent Changes

> **Last updated**: 2026-12-20 (v2.0.0 released, zram merged, repository policy updated)
> **Scope**: Recent verified changes on the Safecor platform and immediate follow-ups.
> **Rule**: Facts here are verified (commit inspection, documentation, investigation). Open items live in `unresolved.md`.

## v2.0.0 Release (2026-12-15)

The `version-2` development branch was promoted to `main` (promotion tag `v2.0.0`; previous production state tagged `v1.4.2`). Published v2 packages: core 2.0-r0, lib 2.0-r4, sys-usb 2.0-r3, domu-base 2.0-r2 (at release time). Procedure: [`../development/release.md`](../development/release.md), ADR [0008](../architecture/decisions/0008-branch-strategy-and-release.md).

## zram Compressed Swap on Business DomUs (merged 2026-12-20)

Commit `c87b6eee` (Refs #292): idempotent, non-fatal zram setup (lz4, 50% of MemTotal, swap priority 100) added to `safecor-domu-base.post-install` as a memory-safety valve for business domains; the existing 1 GB disk swap remains as a second tier on AV domains. Guards against memory-starvation hangs and boot-time OOM. The commit bumps the domu-base pkgrel 3 → 4 — **the package must be rebuilt and published before DomUs benefit from it**.

## Repository Publication Policy (updated 2026-12-20)

- Root repository: **append-only** (all published versions retained).
- Edge repository: **pruned to the latest version of each package** at release time by `setup/infrastructure/scripts/promote_edge_to_main.sh` (OpenCode skill `release-packages`; script and docs committed `b44b0a5c` / `556372f4`).
- After a manual repository cleanup, rebuild and re-sign `APKINDEX.tar.gz` with the `rebuild_apkindex.sh` helper (Saphir repository tooling; never deletes `.apk` files).
- The historical "no purge" observation for edge is superseded — see [`../development/release.md`](../development/release.md).

## Active Work (snapshot 2026-12-20)

See [`../project-status.md`](../project-status.md) for the authoritative issue table. Platform lines in progress/review: #256 (PV channels migration), #260 (SFTP vchan startup), #275 (vchan domid self-heal), #22 (sys-usb hardening, SEC-202), #263/#267 (documentation).
## Issue #290 — Sys-USB Controller OOM Death (CLOSED 2026-12-17)

- **Root cause (VERIFIED)**: `safecor-sys-usb-controller` killed by the OOM killer (SIGKILL, dmesg t≈13.6 s, deterministic 3/3). Contributing factor: `min_free_kbytes=102400` (100 MiB, from the #174-era fix) unused on sys-usb — 39% of the 256 MiB domain memory.
- **Fix**: merge `b54ca725` (PR #291): remove the `min_free_kbytes` sysctl + add zram swap (lz4, dynamic `disksize` = 50% MemTotal, `maxmem` bounded); `safecor-sys-usb` APKBUILD pkgrel=7.
- Residual gap (open): the controller has **no respawn/watchdog** — openrc one-shot, restart-monitor only handles `restart_domain`; a death of the process leaves stale MQTT state (see `unresolved.md`).

## Appliance Reliability Findings (2026-12-16/17, distilled from Saphir investigations)

- **`safecor_direct_mount` stuck in `"starting"`, no USB disk mounted**: the sys-usb `direct_mount` controller process **died during eset channel startup** (later identified as the #290 OOM kill); both READY paths (boot-thread + 5 s supervisor) run inside that process and died with it. The retained `"starting"` is a stale message from a dead publisher; no respawn mechanism exists.
- **USB analysis stall with dead `/media/usb` mounts on both AV domains**: two independent causes (sshfs dead after replug; bind stale after remount) sharing one trigger — see the sshfs anti-pattern and F12 family in `lessons-learned.md`.

## Issues #288 + #289 — DomU FUSE Access Prerequisites (CLOSED)

- **#289**: `allow_other` on sshfs + `user_allow_other` in DomU `fuse.conf` (merge `d4903de5`, verified in `main` 2026-12-19). With #288 these were the platform prerequisites for products (e.g. Saphir) integrating direct-mount state publication, remount-generation API and DomU FUSE access.
