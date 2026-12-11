# COMMANDS

This investigation is a **static, read-only code analysis**. No commands were
run against a live system. Each "experiment" below is a targeted file read or
`rg` search over the working tree, recorded with a stable ID, the exact
operation, the working directory, and the interpretation. No output was
truncated or lost; the full content of every read file is in the working tree
and was analyzed in context.

Working directory for all operations:
`/Users/tristanisrael/Documents/Sources/Safecor`

| ID | Operation | Target | Interpretation |
|----|-----------|--------|----------------|
| EXP-001 | `read` (full) | `python/lib/src/safecor/_direct_mount_manager.py` (828 lines) | DomU side. Located all three self-heal paths: (a) sshfs death → watchdog remount (L431–451); (b) channel-identity change → kill + watchdog remount (L66–121, L564–581, L647–686); (c) component OFF → unmount (L400–404). `__sshfs_opts` (L727–748) excludes `reconnect`. |
| EXP-002 | `read` (full) | `python/lib/src/safecor/_sys_usb_controller.py` (1961 lines) | sys-usb side. SFTP sandbox binds `/media/usb` (L293–294). Component state publishing (L1094–1135, L1176–1180). Channel supervisor reconciles against live domids only (L1450–1518) — no USB observation. DiskMonitor hosted here (L794–795). |
| EXP-003 | `rg` | `mdev`, `kill.*sftp\|sftp.*kill` across the tree | Located `mdev-usb-storage.sh`, `99-usbdisks.rules` (L7 `RUN+=`), `safecor-dm-channels.py` (L76), and the component doc (L36). |
| EXP-004 | `read` (full) | `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` (254 lines) | **Confirmed the kill mechanism in working-tree code.** Branch selection L221–230; `kill_sessions` L85–117 (exact /proc scan, SIGTERM→1s→SIGKILL); `umount_with_retry` L131–150 (kill-first, 3× retry); **unconditional `kill_sessions` at L252** after the branch work; rationale comment L232–251. |
| EXP-005 | `read` (full) | `python/lib/src/safecor/_disk_monitor.py` (101 lines) | `DiskMonitor.device_event` (L49–81) publishes `DISK_STATE` CONNECTED on partition add, DISCONNECTED on remove. It is a pyudev netlink monitor; it does not unmount or touch the SFTP layer. |
| EXP-006 | `rg` | `DISK_STATE\|disk_state` in `python/` | Mapped publishers (DiskMonitor, `Api`, controller archive handlers) and consumers (tests, emulator, `ApiHelper` for product apps). **No consumer in `DirectMountManager`.** |
| EXP-007 | `read` (section) | `python/lib/src/safecor/_sys_usb_controller.py` L1845–1959 | The controller's `DISK_STATE` publishes (L1895–1898, L1931–1934) are for `MOUNT_FILE`/`UNMOUNT_FILE` archive handling (fuse-archive), not physical USB disks. |
| EXP-008 | `rg` | `usb_mountpoint\|on_usb_mountpoint_ready\|is_usb_mountpoint_ready` in `safecor/` | Found the product API in `_system.py` (L960, L981, L1024) and its reference from the manager docstring (L139–140). |
| EXP-009 | `read` (section) | `python/lib/src/safecor/_system.py` L930–1032 | `is_usb_mountpoint_ready()` (L960–979) is a point-in-time `/proc/mounts` check. `on_usb_mountpoint_ready()` (L981–1008) + `__mount_watcher_worker` (L1022–1032) fire the callback once per unready→ready transition, polling every 2 s. Not a plug/unplug detector. |
| EXP-010 | `rg` | `subscribe\|Topics\.` in `_direct_mount_manager.py` | **Decisive for H1/H4:** the manager subscribes only to `{Topics.MY_CONFIG}/response` and `{Topics.DISCOVER_COMPONENTS}/response` (L255–256). No `DISK_STATE` subscription. |
| EXP-011 | `rg` | `disk_monitor\|USB_MOUNT_POINT` in `_sys_usb_controller.py`; `USB_MOUNT_POINT\s*=` in `safecor/` | DiskMonitor instantiated at L794–795 (thread-started). `Constants.USB_MOUNT_POINT = "/media/usb"` (`_constants.py` L75). |
| EXP-012 | `read` (full) | `setup/packages/safecor/safecor-sys-usb/99-usbdisks.rules` (9 lines) | mdev rule: `SUBSYSTEM=="block"`, `KERNEL!="xvd*"`, `DEVTYPE=="partition"`, `ID_FS_USAGE=="filesystem"`, `ID_BUS=="usb"` → `RUN+="/usr/lib/safecor/bin/mdev-usb-storage.sh"` (L7). |
| EXP-013 | `read` (full) | `setup/packages/safecor/safecor-sys-usb/safecor-dm-channels.py` (94 lines) | Root helper that starts/stops per-domain SFTP channels via doas. Boot-time channel assembly only; no USB event handling. |
| EXP-014 | `read` (full) | `docs/architecture/components/direct-usb-mount.md` (192 lines) | Authoritative component doc. L36 (mdev kill mechanism + "disk events never touch the vchan channel node"), L38–40 (replug self-heal, issues #279/#280, run 23), L74 (watchdog is the single remount point), L84 (identity-monitor residual), L150–186 (channel supervisor, ADR 0006). |
| EXP-015 | `rg` (line verification) | `def __handle_identity_change\|def __kill_sshfs_for_identity_change\|…` in `_direct_mount_manager.py`; `def __set_direct_mount_state\|def __publish_component_states\|def __channel_supervisor\|safecor_direct_mount` in `_sys_usb_controller.py` | Verified every line number cited in the report against the working tree: `__do_work` L388, `__handle_identity_change` L564, `__capture_channel_identity` L624, `__kill_sshfs_for_identity_change` L647, `__unmount_mount` L711, `__mount` L775, `__unmount` L819; `__publish_component_states` L1094, `__set_direct_mount_state` L1176, `__channel_supervisor` L1450. |

## Notes on reproducibility

- All reads were of the current working tree; no git commands were used.
- The investigation is fully reproducible by re-running the reads/greps above;
  the cited line numbers were re-verified in EXP-015.
- No command modified any file. `logs/` is intentionally empty: there were no
  command *outputs* to capture (the analysis operated on file content directly).
