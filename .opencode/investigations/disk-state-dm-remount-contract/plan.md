# PLAN

Steps to document the `DISK_STATE` contract and the `DirectMountManager`
subscription + remount structure.

| # | Step | Status |
|---|------|--------|
| 1 | Confirm `DISK_STATE` topic string + base groups | DONE |
| 2 | Confirm `DiskState` enum values | DONE |
| 3 | Confirm payload builder + shape | DONE |
| 4 | Confirm all `DISK_STATE` publishers (DiskMonitor, Api, controller archive, emulator mock) | DONE |
| 5 | Confirm broadcast scope (DomU local broker bridge topic, no ACL) | DONE |
| 6 | Confirm existing consumer pattern (`ApiHelper`) | DONE |
| 7 | Read `DirectMountManager` in full: subscriptions, dispatch, threading, state | DONE |
| 8 | Document remount structure (mount/unmount mechanics, triggers, locking) | DONE |
| 9 | Re-verify the mdev hook (modified after prior investigation) | DONE |
| 10 | Document coexistence / race observations | DONE |
| 11 | Write `FINDINGS.md` + `REPORT.md` | DONE |

## Notes

- Prior workspace `usb-replug-sshfs-stale/FINDINGS.md` (F1–F18) is the
  baseline; referenced, not re-derived.
- The mdev hook `mdev-usb-storage.sh` was modified **after** the prior
  investigation (see REPORT §7) — re-verified in step 9.
