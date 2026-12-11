# FUSE unmount on Alpine Linux: use fusermount3

Alpine Linux ships **fuse3**: the FUSE unmount binary is **`fusermount3`**. The FUSE 2 binary `fusermount` **does not exist** on Alpine — any `fusermount -u` / `fusermount -uz` call fails (command not found).

## Verified

Discovered on the appliance during the hardware validation of the direct-mount replug fix (issue #279, December 2026): the `fusermount -u` / `fusermount -uz` calls of the DomU `DirectMountManager` unmount path and of `direct-mount.initd` (`stop()`) were failing on Alpine. They were corrected to `fusermount3`.

## Where it applies

- `python/lib/src/safecor/_direct_mount_manager.py` — `__unmount` (a single best-effort `fusermount3 -u`, timeout 10 s, no lazy fallback).
- `setup/packages/safecor/safecor-domu-base/init/direct-mount.initd` — `stop()`.
- `python/lib/src/safecor/_sys_usb_controller.py` — already used `fusermount3` (`__handle_unmount`); the direct-mount component was the one that missed it.

## Rule

In any Safecor code, init script or operator procedure running on Alpine, use **`fusermount3`** for FUSE unmounts — never `fusermount`.
