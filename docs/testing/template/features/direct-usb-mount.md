# Direct USB mount — hardware test sheet

> **Scope**: the generic hardware validation of the **direct USB mount** feature (v2) — a business DomU mounts `/media/usb` directly from `sys-usb` over a vchan SFTP channel (sshfs). It validates the implemented behaviors of the `DirectMountManager` (DomU) and its self-heal paths. **No regression checks** on other features.
>
> **Last updated**: 2026-12-16
>
> **References**: [architecture component doc](../../architecture/components/direct-usb-mount.md), [topology spec](../../specifications/topology.md) (`domains.<entry>.direct_mount`), [protocol](../../development/protocol.md), [sheet conventions](../README.md).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results. The per-run sheets of the channels→vchan migration live in [../../plans/test-channels-migration/](../../plans/test-channels-migration/).

## The feature under test

A DomU with a `direct_mount` entry in its topology mounts `/media/usb` from `sys-usb` over a vchan SFTP channel (sshfs, **no** `reconnect` option — issue #280). The `DirectMountManager` (a standalone process in the DomU) is event-driven; the behaviors under test:

| # | Path | Trigger | Expected behavior |
|---|------|---------|-------------------|
| 1 | Initial mount | `safecor_direct_mount` component `READY` + mount mode known | Mount `/media/usb` via sshfs, start the watchdog |
| 2 | `DISK_STATE` remount | a `system/disks/state` notification (`connected` / `disconnected`) | explicitly remount the live sshfs session (kill + restart) — covers the hung-but-alive sshfs after a USB unplug (issue #279) |
| 3 | Watchdog remount | the sshfs process dies (a session loss the worker did not cause) | remount |
| 4 | `OFF` / `READY` cycle | the component goes `OFF` / back to `READY` | unmount / mount from scratch |

The double-remount guard ensures paths 2 and 3 never remount twice for the same event; a per-state-type 1 s debounce absorbs multi-partition disk events (a `connected`/`disconnected` alternation is never debounced).

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU with `"direct_mount": { "mode": "rw" }` (or `"ro"`) in `/etc/safecor/topology.json`.
- One USB storage disk with **known content** (recorded in §Preparation — B2 compares against it).
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes: the Dom0 TCP 1883 MQTT listener exists in debug mode only, and the tty tunnel serves the DomU consoles on the serial port.

### Observation modes

Pick one (or both) and record which was used:

**Mode A — MQTT client over the network** (the appliance is network-reachable):

- In debug mode, the Dom0 `mosquitto` broker exposes a **TCP listener on port 1883**.
- From the test station (one shell per topic, or `-t 'topic1 topic2'`):

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/disks/state' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/discover/components' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/components/safecor_direct_mount/state' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/events/#' -v
  ```

- The DomU's `DirectMountManager` logs are mirrored on `system/events/{info,warning,error}` (the `Logger` publishes them on the bus), so the bus alone is enough to follow the feature's log lines.

**Mode B — debug serial port only** (no network):

- The DomU consoles are tunneled to the Dom0 serial console (tty vchan channel); run the commands below on the relevant domain's console.
- The logs are read from the files:
  - DomU: `/var/log/safecor/safecor.log`
  - sys-usb: `/var/log/safecor/udev.log` (the mdev hook), `/var/log/safecor/direct-mount.log` (the SFTP channel controller)

### Log strings to look for (exact, from `_direct_mount_manager.py`)

| Event | Level | Message |
|-------|-------|---------|
| Mount mode resolved from `my_config` | info | `direct_mount enabled (mode=rw)` / `direct_mount enabled (mode=ro)` |
| Mount attempt | info | `attempting to mount /media/usb via sshfs` |
| Initial mount done | info | `/media/usb mounted (mode=rw)` |
| `DISK_STATE` remount | info | `disk disconnected: remounting /media/usb to refresh the sshfs session` (and `disk connected: …`) |
| Remount done | info | `/media/usb remounted (mode=rw)` |
| sshfs death (watchdog) | warning | `the sshfs process terminated, remounting` |
| Component `OFF` | info | `the direct mount component is OFF, unmounting` |
| Unmount done | info | `unmounted` |
| sshfs start failure | warning | `sshfs failed to start: …` / `sshfs exited with code N` |

## Preparation

- [ ] Record the installed versions on each domain (`apk info -v safecor-lib safecor-sys-usb 2>/dev/null`, or read the installed db): Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Confirm the DomU topology has `direct_mount`: `grep -A2 direct_mount /etc/safecor/topology.json` → mode: ____.
- [ ] Record the USB disk: label ____, filesystem ____, and its content (the B2 acceptance compares against it):

  ```console
  # on sys-usb
  ls -la /media/usb/<label>/
  ```

- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot with the USB disk **connected before boot** (the cleanest A1 baseline).

## Part A — quick smoke (≈ 15 min)

Each item: **PASS** / **FAIL** / **N/A** + a note. Record timestamps on the domain's own clock (the DomU clocks are not synchronized with Dom0 — use intra-domain deltas).

### A1 — Initial mount at boot

**Procedure**: after the cold boot, on the business DomU:

```console
mount | grep /media/usb
ls /media/usb
```

**Expected**:

- `mount` shows `none:/media/usb on /media/usb type fuse.sshfs` (with `ro` in the options when the mode is `ro`).
- `ls /media/usb` shows the disk label directory with the recorded content.
- The DomU log contains `direct_mount enabled (mode=…)`, `attempting to mount /media/usb via sshfs`, `/media/usb mounted (mode=…)`.
- (Mode A) the `safecor_direct_mount` component reached `READY` on `system/discover/components` **and** on its retained topic `system/components/safecor_direct_mount/state` (during the migration window the manager subscribes to both; the retained channel delivers the last-known state immediately on subscribe — no polling).

**Acceptance**: the mount is up at boot, before any disk event.

Result: ____

### A2 — Read access

**Procedure**: on the DomU, read a known file from the disk: `cat /media/usb/<label>/<file>`; compare the size: `stat -c %s /media/usb/<label>/<file>`.

**Expected**: the content and the size match the disk content recorded in §Preparation.

Result: ____

### A3 — Unplug: `DISK_STATE` `disconnected` → remount

**Procedure**: with the mount up (A1), unplug the USB disk. Record the unplug time (t0) on the DomU.

**Expected**:

- (Mode A) a `system/disks/state` notification `{"disk": "<label>", "state": "disconnected"}`.
- The DomU log: `disk disconnected: remounting /media/usb to refresh the sshfs session`, then `/media/usb remounted (mode=…)`.
- The old sshfs process is replaced (a new pid in `ps ax | grep sshfs`).
- `mount | grep /media/usb` still shows exactly **one** `fuse.sshfs` mount (no stacking), and `ls /media/usb` is now empty (the disk is gone — the remounted view reflects the current sys-usb state).

Result: ____

### A4 — Replug: `DISK_STATE` `connected` → remount within 15 s (the core acceptance)

**Procedure**: replug the same disk (t1). On the DomU, poll `ls /media/usb` until the content reappears (t2).

**Expected**:

- (Mode A) a `system/disks/state` notification `{"disk": "<label>", "state": "connected"}`.
- The DomU log: `disk connected: remounting /media/usb to refresh the sshfs session`, then `/media/usb remounted (mode=…)`.
- **`t2 − t1 ≤ 15 s`** — the disk content is visible again **without any `sys-usb` restart**.
- Exactly one sshfs process, one `fuse.sshfs` mount.

**Acceptance**: the replug self-heals in ≤ 15 s (issue #279).

Result: ____

## Part B — precise validation

### B1 — Write access (`rw` mode only; N/A if `ro`)

**Procedure**: on the DomU: `echo "test $(date)" > /media/usb/<label>/dm-test.txt`, then on sys-usb: `ls -la /media/usb/<label>/dm-test.txt` and `cat` it.

**Expected**: the file appears on sys-usb with the same content (the sshfs view and the sys-usb view are the same tree).

Result: ____

### B2 — Replug with changed content

**Procedure**: with the disk unplugged, change its content (rename a file, or use a second disk with a different label), then replug.

**Expected**: within 15 s, `ls /media/usb` shows the **new** content (the new label directory, or the renamed file) — not the stale snapshot.

Result: ____

### B3 — Rapid successive replugs (debounce)

**Procedure**: unplug/replug the disk 3 times in a row (≈ 2 s apart).

**Expected**:

- After the last replug, the content is visible within 15 s.
- Exactly one sshfs process and one `fuse.sshfs` mount (no EBUSY stacking, no `sshfs exited with code` error lines in the log).
- The per-state-type 1 s debounce may coalesce same-type events; the `connected`/`disconnected` alternation is never debounced.

Result: ____

### B4 — Component `OFF` → `READY` (the sys-usb restart)

**Procedure**: on sys-usb: `rc-service safecor-sys-usb-controller restart` (or a full `sys-usb` domain restart).

**Expected**:

- On the DomU: `the direct mount component is OFF, unmounting`, then `unmounted`; `mount | grep /media/usb` is empty.
- When the component returns to `READY`: `attempting to mount /media/usb via sshfs`, then `/media/usb mounted (mode=…)`; the content is visible again.
- (This also exercises the unified recovery procedure: the restarted controller recreates the SFTP channel, and the manager kills the old session tree (process-group kill), cleans the residual FUSE mount with a single best-effort `fusermount3 -u`, then remounts — the unified kill/unmount/relaunch procedure (shared `__unmount_mount_locked` body).)

Result: ____

### B5 — sshfs process death (watchdog)

**Procedure**: on the DomU, kill the sshfs process: `kill $(pgrep -x sshfs)` (or the pid recorded in A1).

**Expected**:

- The DomU log: `the sshfs process terminated, remounting`, then `/media/usb remounted (mode=…)`.
- The mount is back with the content visible, exactly one sshfs process.

Result: ____

### B6 — Payload verification

**Procedure** (Mode A): subscribe to `system/disks/state`, `system/discover/components` **and** `system/components/safecor_direct_mount/state` (see §Observation modes), then perform one unplug/replug cycle and one `sys-usb` controller restart.

**Expected**:

- Every `system/disks/state` notification carries exactly `{"disk": "<label>", "state": "<state>"}` with `state` ∈ `connected` / `disconnected` (physical USB disks never publish `mounted` / `unmounted` — those are archive-mount only).
- The `safecor_direct_mount` component entry on `system/discover/components` carries `{"id": "safecor_direct_mount", "domain_name": "sys-usb", "label": "Direct USB mount", "type": "core", "state": "<state>"}` with `state` a **string** (`starting` while the SFTP channels come up, `ready` when all are alive, `off` on shutdown). The same entry is **also** delivered on the retained topic as a **single object** (the topic segment is the lowercased id); during the migration window both channels carry the same state — the manager subscribes to both plus the one-shot `discover_components` request, with **no polling**.
- The `direct_mount enabled (mode=…)` line appears **once** per manager start, before the first mount attempt (the mount mode comes from the one-shot `my_config` query, not from polling).

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 initial mount | | |
| A2 read access | | |
| A3 unplug remount | | |
| A4 replug ≤ 15 s | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 write access (`rw`) | | |
| B2 changed content | | |
| B3 rapid replugs | | |
| B4 `OFF`/`READY` cycle | | |
| B5 watchdog remount | | |
| B6 payload verification | | |

**Overall**: PASS / FAIL — the core acceptance is **A4** (replug self-heal ≤ 15 s without a `sys-usb` restart).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence), the same way the run sheets in [../../plans/test-channels-migration/](../../plans/test-channels-migration/) do. A **FAIL** on any item, or any unexpected error/warning line in the logs of the feature under test, must be recorded here before the sheet can be closed.
