# Design Note — issue #280: DomU sshfs deadlock after a USB replug (the in-place `reconnect` trap)

> **Status**: implemented on branch `fix/domu-sshfs-replug-deadlock` (2026-12-05).
> **Evidence**: [run 23](../test-channels-migration/run-23.md) — finding F23-2 (3/3 replugs, both business DomUs).
> **Related**: the [mdev-replug-selfheal design note §4](../mdev-replug-selfheal/design-note.md) ("no client change required" — superseded by run 23), the [direct-usb-mount component doc](../../architecture/components/direct-usb-mount.md).

## 1. The failure (run 23, F23-2)

After every USB replug, the first I/O on `/media/usb` on **both** business DomUs deadlocked (`ls` hung indefinitely, the mount still present as `fuse.sshfs`). Reproduced on **3/3** replugs (run-23 §2 and §4 events #1/#2), on both DomUs at once, each time recoverable **only by restarting the DomU**. Never on a sys-usb restart — there the client takes the *channel-identity-change* path (sshfs kill + watchdog remount) and heals cleanly.

Key facts from the sheet:

- The channel identity is **unchanged** by a replug (the sftp xenstore nodes are byte-identical before/after, run-23 §2 negative control) — so the client's `channel_identity_action` returns `"same"`, the identity monitor stays silent, and the stale-session machinery never engages.
- sshfs was invoked **with the `reconnect` option** (`…max_read=131072,reconnect,ro`); the ssh-level re-dial demonstrably works (a fresh server-side bwrap/sftp-server session appears within ~3 s of each kill round, same sshfs pid — no remount).
- The pending FUSE request was **never re-sent** on the new connection — the sftp pipeline stayed stalled until the DomU restart.
- The mdev hook's unconditional refresh kill (the #279 fix) worked exactly as specified (kill rounds logged in `udev.log`). Run 23 additionally showed a **second** refresh-kill batch after the ADD remount on every replug (F23-3), killing the freshly re-dialed reconnect tree — a contributing factor: with `reconnect`, the client re-dials *during* the window the hook deliberately re-kills (see §5).

## 2. Root cause

sshfs `reconnect` re-establishes the SFTP session **in-process** on transport loss. The in-flight FUSE requests are **not re-queued** on the new session (the vchan transport break desyncs the sftp pipeline) — so a mount whose session was killed while a FUSE request was pending (the normal state right after a replug: the application stats/opens the (re)connected disk) deadlocks until the sshfs process itself is restarted.

With `reconnect`, a USB replug is exactly the case where the *client process* survives (channel identity unchanged) while the *session* is killed by the server-side refresh — the only working heal is the process-death path, which the option actively prevents.

## 3. The fix

**Remove the `reconnect` option from the sshfs invocation** (`DirectMountManager.__sshfs_opts`, `_direct_mount_manager.py`) and let the existing **watchdog** be the single heal path for every session loss:

1. The mdev hook's refresh kill (or any transport loss) closes the server side.
2. Without `reconnect`, the transport loss is **fatal to sshfs**: the process exits.
3. The watchdog thread (blocked on the sshfs process) wakes, **unmounts any residual mount** (a killed sshfs leaves the FUSE mount in place; a clean exit self-unmounts — the new watchdog step, best-effort), clears the process handle, flips `mounted` to false and wakes the worker.
4. The worker remounts against the **fresh** server-side session — the same proven path the channel-identity kill already used (and which run 23 §3 showed healing cleanly on every sys-usb restart).

Pending FUSE requests fail (EIO) when the FUSE connection dies instead of hanging; product code re-opens after a disk event — the existing documented semantics (`is_usb_mountpoint_ready` / `on_usb_mountpoint_ready`).

## 4. Why not the alternatives

- **A FUSE liveness probe / health event** would detect the stalled pipeline *later* than the process death — a probe over the deadlocked mount is itself a FUSE request and hangs too — and would add a polling loop the event-driven design (NFR-3) avoids.
- **Keeping `reconnect` + a client-side FUSE-request watchdog** would re-implement, more expensively, exactly what "no reconnect + the process watchdog" gives for free: a single, already-proven heal path.
- **Server-side: not killing the reconnected session after ADD (soften F23-3)** would only move the stall: with `reconnect` still present, any in-flight request at kill time is still stranded.
- **A channel-identity nudge on disk events** (deliberately bumping the xenstore channel node) would force the identity-kill path — but it tears down the *channel* (server side) for an event that only affects the sandbox snapshot, re-coupling disk events to the channel lifecycle (the explicit decoupling of #279, verified by the run-23 §2 negative control).

## 5. F23-3 becomes benign

With `reconnect` gone, the second refresh-kill batch after the remount (F23-3) kills at most *dead or about-to-die* client connections: the client has no in-process re-dial to strand — sshfs either died with the first kill (and the watchdog is remounting) or its re-dial lands on the final sandbox after the batch. The kill storm no longer strands in-flight requests. No change to the hook is required: the batches remain because they protect the umount and guarantee the final snapshot.

## 6. Files & packaging

| File | Change |
|---|---|
| `python/lib/src/safecor/_direct_mount_manager.py` | `__sshfs_opts`: drop `reconnect`; `__watchdog`: unmount the residual mount + clear the process handle before remounting |
| `python/lib/src/tests/test_direct_mount_manager.py` | `TestSshfsOpts`: no `reconnect` (regression guard, RW and RO); `TestWatchdog`: unmount-on-death assertions (called on the remount path, not when off/disabled/stopped) |
| `python/lib/src/safecor/__init__.py`, `python/lib/pyproject.toml` | version 2.0.1 → 2.0.2 (bug fix — patch digit) |
| `setup/packages/safecor/safecor-lib/APKBUILD` | pkgrel 1 → 2 |
| `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` | comment-only: the "clients' sshfs (reconnect option) reconnect" phrasing → "the sshfs exits, the DomU watchdog remounts" (sha512 recalculated) |
| `setup/packages/safecor/safecor-sys-usb/APKBUILD` | pkgrel 1 → 2, mdev sha512 |
| `docs/architecture/components/direct-usb-mount.md` | refresh-kill paragraph, "Replug self-heal" section, watchdog point |
| `docs/plans/mdev-replug-selfheal/design-note.md` | §4 superseded banner (F23-2) |

## 7. Validation

- **Unit**: `test_direct_mount_manager.py` — `TestSshfsOpts` (no `reconnect` for RW and RO) and `TestWatchdog` (unmount called on death, process handle cleared; not called when off/disabled/stopped).
- **Hardware (next run sheet, appliance next available)**: replug the USB disk → within ~15 s the DomU `ls /media/usb` shows the (re)mounted content **without a DomU restart**; the sshfs pid **changes** (a remount, not an in-place reconnect); in-flight FUSE requests fail (EIO) instead of hanging.
