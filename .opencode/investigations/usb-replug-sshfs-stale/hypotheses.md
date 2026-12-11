# HYPOTHESES

Testable hypotheses and their final status.

Statuses: `UNTESTED`, `CONFIRMED`, `REJECTED`, `INCONCLUSIVE`.

---

## H1 — The DomU directly observes USB device state to refresh the mount

**Statement.** The DomU-side `DirectMountManager` (or the product API) watches
USB plug/unplug events (e.g. a `DISK_STATE` topic, a udev/pyudev monitor, or a
mount-point poll) and uses that observation to refresh the sshfs mount on a
replug.

**Status: REJECTED.**

**Evidence.**
- `DirectMountManager` subscribes to exactly two topics —
  `{Topics.MY_CONFIG}/response` and `{Topics.DISCOVER_COMPONENTS}/response`
  (`_direct_mount_manager.py` L255–256). There is **no** `DISK_STATE`
  subscription anywhere in the file (grep: zero matches).
- The only USB-state publisher is `DiskMonitor`, which runs **in sys-usb**
  (`_sys_usb_controller.py` L794–795) and publishes `DISK_STATE`
  CONNECTED/DISCONNECTED on the bus (`_disk_monitor.py` L49–81). Nothing on the
  DomU side subscribes to it for mount refresh.
- `System.is_usb_mountpoint_ready()` is a point-in-time `/proc/mounts` check
  (`_system.py` L960–979); `on_usb_mountpoint_ready()` fires a callback at most
  once per unready→ready transition (`_system.py` L981–1008, L1022–1032).
  Neither is a plug/unplug detector, and neither is wired to the mount manager.

**Implication.** The DomU never sees "the USB disk was re-plugged". It only
sees the *consequence* (its sshfs process dying) — see H2.

---

## H2 — The replug refresh is indirect: sys-usb kills the SFTP sessions and the DomU watchdog remounts

**Statement.** On a USB add/remove/change, the sys-usb mdev hook unconditionally
kills every sandboxed sftp session; because the DomU's sshfs runs **without**
the `reconnect` option, the broken transport kills the sshfs process, and the
DomU `DirectMountManager` watchdog detects the process death and remounts into a
fresh session (fresh sandbox, current mount-table snapshot).

**Status: CONFIRMED.**

**Evidence.**
- `99-usbdisks.rules` L1–7 routes USB partition uevents to
  `/usr/lib/safecor/bin/mdev-usb-storage.sh`.
- `mdev-usb-storage.sh` L221–230 (branch: add→mount, remove→umount,
  change+FS→mount) and **L252 an unconditional `kill_sessions`** after the
  branch work, on every event. `kill_sessions` (L85–117) is an exact,
  regex-free `/proc` scan that SIGTERMs then SIGKILLs the bwrap sandbox and
  sftp-server processes.
- The hook's own comment (L232–251) states the corrected mechanism: the sandbox
  mount table is a snapshot taken at spawn, so existing sessions do not see the
  new/gone disk; killing the sessions (1) breaks the client transport → sshfs
  exits (no in-process reconnect, issue #280) → the DomU watchdog remounts, and
  (2) releases the disk mount.
- `__sshfs_opts` (`_direct_mount_manager.py` L727–748) omits `reconnect` and
  its docstring names this exact chain: "the sys-usb mdev hook kills the
  server-side sessions on every USB event … sshfs exits, and the watchdog
  remounts against a fresh session."
- `__watchdog` (`_direct_mount_manager.py` L431–451) blocks on `proc.wait()`;
  on death it unmounts any residual FUSE mount and sets the work event so the
  worker remounts. It is the single remount point.
- Component doc `direct-usb-mount.md` L36 and L38–40 describe the same chain and
  cite run 23 (sys-usb remount within 8 s without restarting sys-usb).

**Implication.** The refresh is a **kill-and-remount**, not an in-place refresh.
The DomU's involvement is purely reactive to its own sshfs process dying.

---

## H3 — The channel-identity monitor (issue #275) fires on a plain USB replug

**Statement.** A USB replug changes the SFTP channel identity (peer domid, ring
ref, event channel) and therefore triggers the `channel_identity_action` "kill"
path.

**Status: REJECTED.**

**Evidence.**
- `channel_identity_action` (`_direct_mount_manager.py` L66–121) returns "kill"
  only when the peer domid differs, or (ring, event) differ against a known
  domid. A plain replug changes neither: the same sys-usb domain, the same
  channel node.
- The component doc is explicit (`direct-usb-mount.md` L36): "Disk events only
  kill the sandboxed sftp sessions: they **never touch the vchan channel node**
  in xenstore — the channel outlives the disk events, so the channel-identity
  machinery below reacts only to a real channel change, not to disk activity."
- The mdev hook performs no xenstore operation at all (it only mounts/umounts
  and kills processes).

**Implication.** The identity monitor is a **separate, orthogonal** self-heal
path for domain/channel restarts. It does not fire on a plain replug.

---

## H4 — `DISK_STATE` notifications drive the DomU mount refresh

**Statement.** The `DISK_STATE` CONNECTED/DISCONNECTED notifications published
on the bus are consumed by the DomU to refresh the mount.

**Status: REJECTED.**

**Evidence.**
- Publishers: `DiskMonitor` (sys-usb, `_disk_monitor.py` L49–81), `Api`
  (`_api.py` L674–688), and the controller's archive mount/unmount handlers
  (`_sys_usb_controller.py` L1895–1898, L1931–1934 — the latter for
  `MOUNT_FILE`/`UNMOUNT_FILE` archives, not physical disks).
- Consumers found by grep: tests, the emulator mock, and `ApiHelper`
  (`_api_helper.py` L23, L41–66) which exposes the state to **product
  applications**. No consumer in `DirectMountManager`.
- `DirectMountManager` subscriptions (L255–256) do not include `DISK_STATE`.

**Implication.** `DISK_STATE` is a product-facing notification, not a
mount-refresh trigger. It *could* be a hook point (see REPORT §8) but is not
used that way today.

---

## H5 — `System.on_usb_mountpoint_ready()` provides a replug-detection event

**Statement.** The product API `on_usb_mountpoint_ready(callback)` gives an
application an event when a USB disk is re-plugged.

**Status: INCONCLUSIVE (does not meet the need as stated).**

**Evidence.**
- The callback fires on the **unready→ready** transition only, **at most once
  per registration** (`_system.py` L981–1008 docstring L995–998; worker
  L1022–1032 polls every 2 s until ready, then fires and stops).
- It does **not** fire on a ready→unready (unplug) transition, and it must be
  re-registered for the next cycle.
- It is a *readiness* signal for the `/media/usb` mount point, not a USB
  plug/unplug detector.

**Implication.** It can tell an app "the mount is available again" after a
replug (if re-registered), but it is not a replug detector and does not refresh
anything by itself.
