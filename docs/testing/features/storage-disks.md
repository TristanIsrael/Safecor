# Storage & disks — hardware test sheet

> **Scope**: the generic hardware validation of the **storage & disks** feature area (catalogue IDs S1–S13, [features.md](../../specifications/features.md)) — external-disk and file operations provided by `sys-usb`. It validates the implemented behaviors end-to-end (payload fields, notifications, error paths, edge cases). **No regression checks** on other areas.
>
> **Last updated**: 2026-12-11
>
> **References**: [features.md](../../specifications/features.md) (S1–S13), [protocol](../../development/protocol.md), [sheet conventions](../README.md), [topology spec](../../specifications/topology.md).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.

## The functions under test

| # | Function | Topic | Shape | Status |
|---|----------|-------|-------|--------|
| S1 | List connected disks | `system/disks/list_disks` | req/resp | Testable |
| S2 | Disk state (hot-plug/unplug) | `system/disks/state` | notif | Testable |
| S3 | List files of a disk | `system/disks/list_files` | req/resp | Testable (filter ignored — bug #218) |
| S4 | Read a file into the repository | `system/disks/read_file` | req + notif | Testable |
| S5 | Copy a file disk→disk | `system/disks/copy_file` | req/resp | Testable |
| S6 | Create a file on a disk | `system/disks/create_file` | req/resp | Testable |
| S7 | Delete a file (disk) | `system/disks/delete_file` | req + notif | Testable |
| S8 | File fingerprint | `system/disks/file_fingerprint` | req/resp | Testable |
| S9 | New file staged (repository) | `system/disks/new_file` | notif | Testable (observed via S4/S5) |
| S10 | Mount an archive | `system/disks/mount_file` | req + notif | Testable |
| S11 | Unmount a disk | `system/disks/unmount` | req + notif | Testable |
| S12 | Clear sys-usb queues | `system/sys-usb/clear-queues` | req (no response) | Testable |
| S13 | Disk capacity info | `system/disks/storage_info` | req/resp | **N/A** — documented, not implemented (no topic, no handler) |

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU.
- One USB storage disk with **known content** (a partition with a filesystem label — the disk monitor reacts to **partitions only**, not whole disks).
- A second USB disk (or the same disk with a second partition) for the S5 copy test.
- One archive file on the USB disk (e.g. an `.iso`) for S10/S11.
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](../README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883. Subscribe with:

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/disks/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/events/#' -v
  ```

  and issue requests with `mosquitto_pub -h <dom0-ip> -p 1883 -t '<topic>/request' -m '<json>'`.

- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console; requests are issued from a domain (a `safecor` `Api` call or the bus-tap script) and the logs are read from the files (sys-usb: `/var/log/safecor/safecor.log`, `/var/log/safecor/udev.log`).

### Log strings to look for (exact, from `_sys_usb_controller.py` / `_disk_monitor.py`)

| Event | Level | Message |
|-------|-------|---------|
| Partition connected | info | `USB Device connected. Partition detected: <device-node> with name <label>` |
| Partition disconnected | info | `USB Device disconnected on <device-node>` |
| Missing argument (read/copy) | error | `Missing argument(s) for the command <topic>` / `Missing arguments for the request <topic>` |
| Missing argument (delete/mount) | error | `The command system/disks/delete_file misses argument(s)` / `The command system/disks/mount_file misses argument(s)` |
| Missing argument (unmount) | error | `The command system/disks/mount_file misses argument(s)` — note: the handler logs the **mount** topic (copy-paste bug) |
| Fingerprint missing `disk` | error | `fArgument missing: disk. Topic is <topic>` — note: the leading `f` is a typo in the code |
| Fingerprint computed | info | `The fingerprint of the file <disk> on the disk <filepath> is <fingerprint>` — note: the disk and filepath are **swapped** in this message |
| Delete failed | error | `Removal of file <filepath> from the disk <disk> failed` |
| Delete done | info | `Removed file <filepath> from the disk <disk>` |
| Archive mount failed | warning | `The file <filepath> could not be mounted (exitcode=<N>` — note: the closing parenthesis is missing in the code |
| Non-archive file | error | `The file type <ext> is not handled for mounting` |
| Disk not mounted | error | `The disk <disk> is not mounted` |
| Unmount quirk | error | `The disk <disk> has not been unmounted` — logged when the mount point directory is **missing** after `fusermount3 -u` (the expected case — the check is inverted) |

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Record the USB disks: label ____, filesystem ____, content summary: ____; second disk (for S5): label ____.
- [ ] Record the archive file on the USB disk (for S10/S11): `<label>/<filepath>`, size: ____.
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot with the USB disk **connected before boot**.

## Part A — quick smoke (≈ 15 min)

Each item: **PASS** / **FAIL** / **N/A** + a note.

### A1 — List disks (S1)

**Procedure**: `system/disks/list_disks/request` `{}`.

**Expected**: `system/disks/list_disks/response` `{"disks": [...]}` includes the USB disk label.

Result: ____

### A2 — Hot-plug notification (S2)

**Procedure**: unplug the USB disk, then replug it.

**Expected**: a `system/disks/state` notification `{"disk": "<label>", "state": "disconnected"}` on the unplug and `{"disk": "<label>", "state": "connected"}` on the replug; the sys-usb log shows the `USB Device connected/disconnected` lines.

Result: ____

### A3 — Read a file into the repository (S4 + S9)

**Procedure**: `system/disks/read_file/request` `{"disk": "<label>", "filepath": "/<file>"}` (a known file from the disk).

**Expected**: **no response**; a `system/disks/new_file` notification `{"disk": "__repository__", "filepath", "source_fingerprint", "dest_fingerprint"}` with the two fingerprints **equal**; the file is present in the repository (on Dom0: `/usr/lib/safecor/storage/<filepath>`).

Result: ____

### A4 — List files (S3)

**Procedure**: `system/disks/list_files/request` `{"disk": "<label>", "recursive": true, "from_dir": "", "name_filters": ""}`.

**Expected**: `system/disks/list_files/response` `{"disk": "<label>", "files": [...]}` lists the disk content.

Result: ____

### A5 — File fingerprint (S8)

**Procedure**: `system/disks/file_fingerprint/request` `{"disk": "<label>", "filepath": "/<file>"}`.

**Expected**: `system/disks/file_fingerprint/response` with a `fingerprint` field; the sys-usb log shows the `The fingerprint of the file ...` line (with the disk/filepath swapped — known quirk).

Result: ____

## Part B — precise validation

### B1 — S1: payload verification

**Procedure**: list the disks, hot-plug a second disk, list again, unplug both.

**Expected**:

- the response `disks` array contains exactly the connected **partition** labels (a disk without a partitioned filesystem is not listed);
- an unlabeled partition is listed as `NONAME`;
- after the hot-plug the new label appears; after the unplug it disappears.

Result: ____

### B2 — S2: notification shape and partition-only behavior

**Procedure**: with a **multi-partition** disk, plug it in and unplug it; then plug a disk with an **unlabeled** partition.

**Expected**:

- one `system/disks/state` notification **per partition** (a 2-partition disk produces 2 `connected` and 2 `disconnected` notifications);
- every notification carries exactly `{"disk": "<label>", "state": "<state>"}` with `state` ∈ `connected` / `disconnected` (physical disks never publish `mounted` / `unmounted` — those are archive-mount only, S10/S11);
- the `disk` field is the filesystem label, or `NONAME` when the partition has no label.

Result: ____

### B3 — S3: listing variants (and the #218 filter bug)

**Procedure**: on a disk with a known nested structure:

1. `{"disk": "<label>", "recursive": true, "from_dir": "", "name_filters": ""}` — full listing;
2. `{"disk": "<label>", "recursive": false, "from_dir": "", "name_filters": ""}` — top level only;
3. `{"disk": "<label>", "recursive": true, "from_dir": "/<subdir>", "name_filters": ""}` — from a subdirectory;
4. `{"disk": "<label>", "recursive": true, "from_dir": "", "name_filters": "*.txt"}` — with a filter.

**Expected**:

1. the full recursive listing;
2. the top-level entries only;
3. the subdirectory content;
4. **known bug #218**: the filter is **never applied** (the API sends `name_filters`, the sys-usb handler reads `name_filter`) — the full listing is returned. Record the deviation, do not fail the item on it.

Result: ____

### B4 — S4: read_file success, failure, missing fields

**Procedure**:

1. read a known file (as in A3);
2. read a **nonexistent** file: `{"disk": "<label>", "filepath": "/does-not-exist"}`;
3. a request with a missing field: `{"disk": "<label>"}`.

**Expected**:

1. the `new_file` notification with equal fingerprints (A3);
2. **no response** and **no** `new_file` notification; a `system/events/error` notification with the message `The file could not be copied`;
3. **no response**; the sys-usb log shows `Missing argument(s) for the command system/disks/read_file`.

Result: ____

### B5 — S5: copy_file success and error status

**Procedure**: with two disks connected, `system/disks/copy_file/request` `{"disk": "<label1>", "filepath": "/<file>", "destination": "<label2>"}`.

**Expected**:

- `system/disks/copy_file/response` `{"filepath", "status": "ok", "fingerprint"}`;
- a `system/disks/new_file/notification` (note the **extra `/notification` suffix** — inconsistent with S4's bare `system/disks/new_file`);
- the file is present on the destination disk with the same content.

Result: ____

### B6 — S6: create_file success, compressed data, edge cases

**Procedure**:

1. `system/disks/create_file/request` `{"disk": "<label>", "filepath": "/test.txt", "data": "<base64 of 'hello'>", "compressed": false}`;
2. the same with `"compressed": true` (base64 of the zlib-compressed data);
3. a request with a missing field: `{"disk": "<label>", "filepath": "/test.txt"}`;
4. a create on the repository disk: `{"disk": "__repository__", "filepath": "/test.txt", "data": "...", "compressed": false}`.

**Expected**:

1. `system/disks/create_file/response` `{"filepath": "/media/usb/<label>/test.txt", "disk": "<label>", "fingerprint": <md5>, "success": true}` — the response `filepath` is the **full** path, not the relative one; the file is present on the disk with the expected content;
2. the file is present with the decompressed content;
3. **no response**; the sys-usb log shows `Missing argument in the create_file command`;
4. **silent** — the request is ignored (no response, no file).

**Write-failure variant** (e.g. a read-only filesystem): the response is `{"filepath": "/test.txt", "disk": "<label>", "fingerprint": "", "success": false}` (the **relative** filepath) and the sys-usb log shows `An error occured while writing to file <full path>`.

Result: ____

### B7 — S7: delete_file success, failure, repository

**Procedure**:

1. create a file (S6), then `system/disks/delete_file/request` `{"disk": "<label>", "filepath": "/test.txt"}`;
2. delete a **nonexistent** file;
3. a delete on the repository disk: `{"disk": "__repository__", "filepath": "/<file>"}`.

**Expected**:

1. **no response**; a `system/disks/deleted_file` notification `{"disk", "filepath"}`; the sys-usb log shows `Removed file /test.txt from the disk <label>`; the file is gone from the disk;
2. **no response**, **no** notification; the sys-usb log shows `Removal of file /<file> from the disk <label> failed`;
3. **silent** — the request is ignored (no response, no error).

Result: ____

### B8 — S8: fingerprint variants

**Procedure**:

1. fingerprint a known file (as in A5);
2. a fingerprint on the repository disk: `{"disk": "__repository__", "filepath": "/<file>"}`;
3. a request with a missing `disk` field;
4. a request with a missing `filepath` field.

**Expected**:

1. the response `fingerprint` equals the md5 of the file content (verify with `md5sum` on sys-usb);
2. **silent** — the request is ignored (the repository is served by Dom0, R3);
3. **no response**; the sys-usb log shows `fArgument missing: disk. Topic is system/disks/file_fingerprint` (the leading `f` is a code typo);
4. **no response**; the sys-usb log shows `Argument missing: filepath. Topic is system/disks/file_fingerprint`.

Result: ____

### B9 — S10: mount_file success, failure, non-archive

**Procedure**:

1. `system/disks/mount_file/request` `{"disk": "<label>", "filepath": "/<archive.iso>"}`;
2. mount a **corrupted** archive (or an archive whose content cannot be read);
3. mount a **non-archive** file: `{"disk": "<label>", "filepath": "/<file.txt>"}`.

**Expected**:

1. **no response**; a `system/disks/state` notification `{"disk": "<archive.iso>", "state": "mounted"}` (the `disk` field is the **filename**, not the USB disk label); the archive content is browsable under `/media/loop/<archive.iso>` on sys-usb (read-only);
2. **no response**, **no** notification; the sys-usb log shows the warning `The file /<archive.iso> could not be mounted (exitcode=<N>` (the closing parenthesis is missing in the code);
3. **no response**, **no** notification; the sys-usb log shows `The file type .txt is not handled for mounting`.

Result: ____

### B10 — S11: unmount success and the inverted-check quirk

**Procedure**:

1. with an archive mounted (B9.1), `system/disks/unmount/request` `{"disk": "<archive.iso>"}`;
2. unmount a disk that is **not mounted**: `{"disk": "<label>"}`;
3. unmount an unknown disk: `{"disk": "no-such-disk"}`.

**Expected**:

1. **no response**; a `system/disks/state` notification `{"disk": "<archive.iso>", "state": "unmounted"}`; the mount point directory is removed; **known quirk**: when `fusermount3 -u` succeeds and the directory is already gone (the expected post-unmount state), the handler logs `The disk <archive.iso> has not been unmounted` and publishes **no** notification — the existence check is inverted;
2. **no response**; the sys-usb log shows `The disk <label> is not mounted`;
3. **no response**; the sys-usb log shows `The disk no-such-disk is not mounted`.

Result: ____

### B11 — S12: clear-queues drains the pending operations

**Procedure**:

1. queue a `read_file` request for a **large** file (so the copy is still in flight);
2. immediately issue `system/sys-usb/clear-queues/request` `{}`;
3. wait and watch for the `new_file` notification.

**Expected**:

- **no response** to the `clear-queues` request (the protocol documents one — code↔doc mismatch);
- the queued operation is **discarded**: no `new_file` notification for the large file (the queues are drained, the pending work is lost).

Result: ____

### B12 — S13: storage_info is not implemented

**Procedure**: `system/disks/storage_info/request` `{"disk": "<label>"}`.

**Expected**: **no response** — the topic does not exist in the code (no `Topics` entry, no handler). Record the silence as the expected behavior (documented, not implemented).

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 list disks (S1) | | |
| A2 hot-plug notification (S2) | | |
| A3 read into repository (S4 + S9) | | |
| A4 list files (S3) | | |
| A5 fingerprint (S8) | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 S1 payload verification | | |
| B2 S2 shape / partition-only | | |
| B3 S3 listing variants (#218) | | |
| B4 S4 success / failure / missing fields | | |
| B5 S5 copy success | | |
| B6 S6 create variants | | |
| B7 S7 delete variants | | |
| B8 S8 fingerprint variants | | |
| B9 S10 mount variants | | |
| B10 S11 unmount + quirk | | |
| B11 S12 clear-queues | | |
| B12 S13 not implemented | | |

**Overall**: PASS / FAIL — a function is **PASS** when its observed behavior matches the matrix (including the documented no-response behaviors and the known quirks, which are recorded, not failed).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the sys-usb logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the S3 filter ignored (#218), the S4/S5 `new_file` topic-suffix inconsistency, the S11 inverted existence check, the S12 missing response, the S8 swapped disk/filepath in the log and the `fArgument` typo, the S10 missing closing parenthesis in the warning.
