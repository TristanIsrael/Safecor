# OBJECTIVE

## Problem statement

Determine whether Safecor's **direct USB mount (v2)** has a code mechanism that
detects a **USB device replug** and refreshes the **DomU-side sshfs mount**, or
whether the self-heal is only triggered by **domain/channel identity changes**.

Concretely, answer:

1. When a USB disk is unplugged and re-plugged into `sys-usb`, what code path
   causes the business DomU's `/media/usb` sshfs mount to reflect the new disk?
2. Does the DomU ever *directly* observe USB device state (plug/unplug), or
   does it only react to a side effect (e.g. its own sshfs process dying)?
3. Is the channel-identity monitor (issue #275) involved in a plain replug, or
   is it a separate self-heal path for domain/channel restarts?

## Scope

- **In scope**: static analysis of the working-tree code under
  `/Users/tristanisrael/Documents/Sources/Safecor` (no git history, no git
  commands).
- **Out of scope**: implementing any change; running the product on hardware;
  modifying any project file.

## Environment

- Working tree: `/Users/tristanisrael/Documents/Sources/Safecor` (git repo,
  not inspected via git per the constraint).
- Platform: x86_64, Alpine Linux + Xen (product target). Analysis host: macOS.
- Component versions: not required for a static code-reading investigation.

## Constraints

- Analysis only. **No file modifications** anywhere in the project.
- **No git commands of any kind.**
- Produce a concise markdown report: direct answer up front, confirmed facts
  with file+line, a trigger table, a failure-mode description, and candidate
  hook points.
- Maintain this investigation workspace
  (`.opencode/investigations/usb-replug-sshfs-stale/`) with the standard
  artifacts.

## Key files under analysis

| File | Role |
|---|---|
| `python/lib/src/safecor/_direct_mount_manager.py` | DomU-side mount manager (sshfs client, watchdog, channel-identity monitor) |
| `python/lib/src/safecor/_sys_usb_controller.py` | sys-usb controller (SFTP channels, component state, channel supervisor, DiskMonitor host) |
| `python/lib/src/safecor/_disk_monitor.py` | `DiskMonitor` (pyudev netlink → `DISK_STATE` notifications) |
| `python/lib/src/safecor/_system.py` | `is_usb_mountpoint_ready()` / `on_usb_mountpoint_ready()` product API |
| `python/lib/src/safecor/_constants.py` | `USB_MOUNT_POINT = "/media/usb"` |
| `python/lib/src/safecor/_topics.py` | `DISK_STATE` topic |
| `setup/packages/safecor/safecor-sys-usb/99-usbdisks.rules` | mdev rule wiring USB storage events to the hook |
| `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` | mdev hook: mount/umount + unconditional sftp-session kill |
| `setup/packages/safecor/safecor-sys-usb/safecor-dm-channels.py` | Root helper that starts/stops per-domain SFTP channels |
| `docs/architecture/components/direct-usb-mount.md` | Component doc (mechanism + run-21/23 evidence) |
