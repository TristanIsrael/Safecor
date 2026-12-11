# PLAN

Investigation steps and status. All steps are **DONE**.

| # | Step | Status |
|---|------|--------|
| 1 | Create investigation workspace + `logs/` | DONE |
| 2 | Read `_direct_mount_manager.py` in full (DomU side) | DONE |
| 3 | Read `_sys_usb_controller.py` in full (sys-usb side) | DONE |
| 4 | Grep for `mdev` and sftp-kill references across the tree | DONE |
| 5 | Read `mdev-usb-storage.sh` in full (confirm the kill mechanism in working-tree code) | DONE |
| 6 | Read `_disk_monitor.py` (what happens on USB unplug; does it publish state?) | DONE |
| 7 | Read `_system.py` `is_usb_mountpoint_ready()` / `on_usb_mountpoint_ready()` | DONE |
| 8 | Grep `DISK_STATE` / `disk_state` topic usage (who publishes, who subscribes) | DONE |
| 9 | Confirm `DirectMountManager` MQTT subscriptions (does it observe `DISK_STATE`?) | DONE |
| 10 | Read `99-usbdisks.rules` + `safecor-dm-channels.py` in full | DONE |
| 11 | Read component doc `direct-usb-mount.md` (mechanism + run evidence) | DONE |
| 12 | Verify all cited line numbers against the working tree | DONE |
| 13 | Write OBJECTIVE / PLAN / HYPOTHESES / COMMANDS / FINDINGS | DONE |
| 14 | Write REPORT.md | DONE |
| 15 | Report completion to the Coordinator | PENDING |

## Method

Static, read-only code analysis. No commands were executed against a running
system; the "experiments" are targeted file reads and `rg` searches over the
working tree. Each is recorded in `COMMANDS.md` with a stable ID and the
interpretation.

## Exit criteria

- A direct answer (yes/no + mechanism) is supported by file+line evidence.
- A trigger table distinguishes the replug path from the identity-change path.
- The failure mode (kill-and-remount, no in-place reconnect) is described with
  the issue/run references the code itself carries.
- Candidate hook points for a *direct* replug detection are identified.
