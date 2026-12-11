# COMMANDS

All commands are read-only (no state changes). Working directory:
`/Users/tristanisrael/Documents/Sources/Safecor`.

| Exp | Command | Purpose | Result |
|-----|---------|---------|--------|
| E1 | `ls .opencode/investigations/` | Locate prior + existing workspaces | Found `usb-replug-sshfs-stale/`, `wrl-periodic-cycling/` |
| E2 | `read setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` (L1-257) | Re-verify hook after modification | Final refresh commented out (L255); `remove`→`unmount_disk` only |
| E3 | `grep kill_sessions\|umount_with_retry mdev-usb-storage.sh` | Map hook call sites | `kill_sessions` at L85(def), L136(in umount_with_retry), L225(add), L232(change), L255(commented) |
| E4 | `read python/lib/src/safecor/_direct_mount_manager.py` (L1-828, 4 chunks) | Full manager structure | Captured subscriptions, dispatch, threading, mount/unmount |
| E5 | `grep Lock\|RLock\|Semaphore _direct_mount_manager.py` | Check for locking | No lock object (6 matches, all "watchdog") |
| E6 | `read _topics.py` (L1-47) | Topic base groups + DISK_STATE | `SYSTEM` L16, `DISKS` L17, `DISK_STATE` L39 |
| E7 | `read _constants.py` (L26-41) | DiskState enum | L32-37 |
| E8 | `read _notification_factory.py` (L1-30) | Payload builder | L18-22 |
| E9 | `read _disk_monitor.py` (L1-90) | DiskMonitor publish path | L49-81 |
| E10 | `grep topic\|remote_ setup-vchan.sh` | DomU bridge topic | `topic # both 0` L107 |
| E11 | `read usb-replug-sshfs-stale/FINDINGS.md` (L1-143) | Prior baseline | F1-F18, I1-I3, C1-C3, U1-U2 |

## Key file reads (full content captured)

- `python/lib/src/safecor/_direct_mount_manager.py` — 828 lines, read in full
  (L1-200, L201-400, L401-600, L601-828).
- `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` — 257 lines
  (L1-200, L85-199, L200-257).
- `.opencode/investigations/usb-replug-sshfs-stale/FINDINGS.md` — 143 lines.

## Prior-context reads (from checkpoint, re-confirmed where needed)

- `_api.py` L650-699 (notify_disk_added/removed), L130-319 (start/subscribe/
  publish), L780-859 (callbacks).
- `_api_helper.py` L1-66 (consumer pattern).
- `_mqtt_client.py` L1-300, `_mqtt_factory.py` L1-27 (transport).
- `setup-vchan.sh` L1-168, `mosquitto.conf` L1-21,
  `generate-mosquitto-listeners.py` L1-62 (bridge/broker).
- `docs/development/protocol.md` L1-120, L240-319;
  `docs/architecture/components/messaging.md` L1-84;
  `docs/architecture/components/direct-usb-mount.md` L1-192.
- `mock_sys_usb.py` L80-149, L420-468 (emulator publishers).
- `direct-mount.initd`, `start-direct-mount.py` (process model).
