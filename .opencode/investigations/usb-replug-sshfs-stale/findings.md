# FINDINGS

Concise observations, results and conclusions. Facts are tagged; interpretations
are marked as such.

## Confirmed facts (file + line)

### sys-usb side (the USB-event handler)

- **F1.** USB partition uevents are routed to the mdev hook:
  `setup/packages/safecor/safecor-sys-usb/99-usbdisks.rules` L1–7
  (`SUBSYSTEM=="block"`, `KERNEL!="xvd*"`, `DEVTYPE=="partition"`,
  `ID_FS_USAGE=="filesystem"`, `ID_BUS=="usb"` →
  `RUN+="/usr/lib/safecor/bin/mdev-usb-storage.sh"`).
- **F2.** The hook branches on the uevent action
  (`mdev-usb-storage.sh` L221–230): `add`→`mount_disk`, `remove`→`unmount_disk`,
  `change` with a filesystem→`mount_disk` (re-probe after a partial unplug).
- **F3.** The hook ends with an **unconditional** `kill_sessions`
  (`mdev-usb-storage.sh` L252) on **every** USB event, after the branch work.
  `kill_sessions` (L85–117) is an exact, regex-free `/proc` scan that matches
  the bwrap sandbox (first 5 argv tokens `bwrap --tmpfs / --dir /media/usb`) and
  any `sftp-server`, then SIGTERMs, waits 1 s, and SIGKILLs survivors.
- **F4.** On `remove`, `umount_with_retry` (L131–150) kills the sessions **first**
  (their recursive bind mounts hold the disk busy), then unmounts with 3× retry
  because "a client may re-spawn a session between the kill and the umount (the
  DomU watchdog remounts the sshfs on session death and dials in again)"
  (L126–127).
- **F5.** The hook's own comment (L232–251) states the corrected mechanism: the
  sandbox mount table is a snapshot taken at session spawn, so existing sessions
  do not see the new/gone disk; killing the sessions (1) breaks the client
  transport → sshfs exits (no in-process reconnect, issue #280) → the DomU
  watchdog remounts into a fresh sandbox, and (2) releases the disk mount.
- **F6.** `SysUsbController` hosts a `DiskMonitor` on `/media/usb`
  (`_sys_usb_controller.py` L794–795, thread-started). `DiskMonitor`
  (`_disk_monitor.py` L49–81) publishes `DISK_STATE` CONNECTED on partition add
  and DISCONNECTED on remove. It does not unmount, and does not touch the SFTP
  layer.
- **F7.** The controller's channel supervisor (`_sys_usb_controller.py`
  L1450–1518, 5 s interval) reconciles SFTP channels against live domids only.
  It does **not** observe USB device state. The `safecor_direct_mount` component
  state (STARTING→READY→OFF, L1094–1135, L1176–1180) changes on channel
  lifecycle, not on USB events.
- **F8.** The mdev hook performs **no xenstore operation**: disk events never
  touch the vchan channel node (`direct-usb-mount.md` L36).

### DomU side (the sshfs client)

- **F9.** `DirectMountManager` subscribes to exactly two topics:
  `{Topics.MY_CONFIG}/response` and `{Topics.DISCOVER_COMPONENTS}/response`
  (`_direct_mount_manager.py` L255–256). It does **not** subscribe to
  `DISK_STATE` (grep: zero matches in the file).
- **F10.** The **watchdog** (`_direct_mount_manager.py` L431–451) blocks on
  `proc.wait()` for the sshfs process. On death (while running and the component
  is not OFF) it unmounts any residual FUSE mount, clears the process handle,
  logs "the sshfs process terminated, remounting", and sets the work event so
  the worker remounts. It is the **single remount point** (`direct-usb-mount.md`
  L74).
- **F11.** `__sshfs_opts` (`_direct_mount_manager.py` L727–748) **omits
  `reconnect`** (issue #280). Its docstring names the exact chain: "the sys-usb
  mdev hook kills the server-side sessions on every USB event … sshfs exits,
  and the watchdog remounts against a fresh session." It also records run 23
  finding F23-2: with in-place `reconnect`, a replug deadlocks the mount
  (3/3 replugs, both business DomUs, each recovered only by a restart).
- **F12.** The **channel-identity monitor** (`_direct_mount_manager.py`
  L66–121 `channel_identity_action`, L564–581 `__handle_identity_change`,
  L647–686 `__kill_sshfs_for_identity_change`) returns "kill" only when the peer
  domid differs, or (ring ref, event channel) differ against a known domid. A
  plain replug changes neither.
- **F13.** Component state OFF → unmount (`_direct_mount_manager.py` L400–404);
  READY + mode known + not mounted → mount + capture identity + start watchdog
  (L406–423).
- **F14.** Product API: `System.is_usb_mountpoint_ready()` is a point-in-time
  `/proc/mounts` check for `/media/usb` (`_system.py` L960–979);
  `System.on_usb_mountpoint_ready(callback)` fires the callback at most once per
  unready→ready transition via a 2 s polling worker (`_system.py` L981–1008,
  L1022–1032). Neither is a plug/unplug detector, and neither is wired to the
  mount manager.

### Bus / constants

- **F15.** `Constants.USB_MOUNT_POINT = "/media/usb"` (`_constants.py` L75).
- **F16.** `Topics.DISK_STATE = f"{DISKS}/state"` (`_topics.py` L39).
  Publishers: `DiskMonitor` (sys-usb), `Api` (`_api.py` L674–688), and the
  controller's archive mount/unmount handlers (`_sys_usb_controller.py`
  L1895–1898, L1931–1934 — for `MOUNT_FILE`/`UNMOUNT_FILE`, not physical
  disks). Consumers: tests, the emulator mock, and `ApiHelper`
  (`_api_helper.py` L23, L41–66) for **product applications**. No consumer in
  `DirectMountManager`.

### Documentation (corroborating)

- **F17.** `direct-usb-mount.md` L36: the mdev hook "unconditionally kills the
  existing sftp sessions … the clients' sshfs run with **no** `reconnect`
  option … a session death is fatal to sshfs and each DomU's `DirectMountManager`
  watchdog remounts into fresh sandboxes." And: "Disk events only kill the
  sandboxed sftp sessions: they **never touch the vchan channel node** in
  xenstore — the channel outlives the disk events, so the channel-identity
  machinery below reacts only to a real channel change, not to disk activity."
- **F18.** `direct-usb-mount.md` L38–40 ("Replug self-heal (issues #279 +
  #280)"): before #279 the refresh was a no-op (the anchored `pkill` pattern
  never matched → anomaly A3, stale/empty content until a full sys-usb restart).
  The rewritten hook restores the refresh. Run 23 confirmed the sys-usb side
  (remount within 8 s, without restarting sys-usb) and exposed the client-side
  deadlock of in-place `reconnect` (F23-2, 3/3 replugs) that #280 removed.
  End-to-end "≤ 15 s on the DomU" acceptance awaits the next hardware run with
  the #280 fix installed.

## Interpretations (evidence-based)

- **I1.** The replug "refresh" is a **kill-and-remount**, not an in-place
  refresh. The DomU's participation is purely reactive: it observes its own
  sshfs process dying and remounts. It has no independent knowledge that a USB
  disk was re-plugged.
- **I2.** The channel-identity monitor and the mdev-kill chain are **two
  orthogonal self-heal paths** for two different failure domains: (a) USB disk
  activity (identity unchanged → mdev kill → watchdog remount) and (b)
  domain/channel restart (identity changed → identity monitor kill → watchdog
  remount). They converge on the same watchdog remount point.
- **I3.** The design deliberately trades a brief unavailability window (sshfs
  death → remount) for correctness: in-place `reconnect` was measured to be
  worse (it deadlocks the mount after a replug, F23-2). This is why the DomU
  does not attempt to "refresh" the existing mount in place.

## Conclusions

- **C1.** A code mechanism that refreshes the DomU sshfs mount on a USB replug
  **does exist**, but it is **indirect**: the sys-usb mdev hook kills the SFTP
  sessions on every USB event, and the DomU watchdog remounts after the sshfs
  process dies. (H2 CONFIRMED.)
- **C2.** The DomU does **not** directly detect a USB replug. It never observes
  USB device state; it only reacts to the sshfs process death that the session
  kill causes. (H1 REJECTED, H4 REJECTED, H5 INCONCLUSIVE.)
- **C3.** The channel-identity monitor (issue #275) does **not** fire on a
  plain replug; it is a separate path for domain/channel identity changes.
  (H3 REJECTED.)

## Remaining uncertainties

- **U1.** The end-to-end DomU remount latency after a replug with the #280 fix
  is not yet measured on hardware (doc L40: "awaits the next hardware run").
  Run 23 measured only the sys-usb side (≤ 8 s).
- **U2.** This is a static analysis. The kill-and-remount chain is confirmed by
  code + the component doc's run evidence, but it was not re-executed here.
