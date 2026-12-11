# Repository — hardware test sheet

> **Scope**: the generic hardware validation of the **repository** feature area (catalogue IDs R1–R4, [features.md](../../specifications/features.md)) — the shared staging area `__repository__` (`/usr/lib/safecor/storage` on Dom0, `/mnt/storage` in the DomUs), served by **Dom0**. It validates the implemented behaviors end-to-end (payload fields, notifications, error paths, edge cases). **No regression checks** on other areas.
>
> **Last updated**: 2026-12-11
>
> **References**: [features.md](../../specifications/features.md) (R1–R4), [protocol](../../development/protocol.md), [sheet conventions](../README.md), [topology spec](../../specifications/topology.md) (`repository_disabled`).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.

## The functions under test

| # | Function | Topic | Shape | Status |
|---|----------|-------|-------|--------|
| R1 | List repository files | `system/disks/list_files` (disk = `__repository__`) | req/resp | Testable |
| R2 | Delete a repository file | `system/disks/delete_file` (disk = `__repository__`) | req + notif | Testable |
| R3 | Repository file fingerprint | `system/disks/file_fingerprint` (disk = `__repository__`) | req/resp | Testable |
| R4 | Get repository mount path | `system/disks/repository_path` | req/resp | Testable |

**Routing note**: the same topics as the storage area (S3/S7/S8) are used; Dom0 answers **only** when the request's `disk` field is `__repository__` (a request without a `disk` field is **not** treated as a repository request — Dom0 stays silent and sys-usb does not answer it either).

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU.
- One USB storage disk with **known content** (to stage files into the repository via S4).
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](../README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883. Subscribe with:

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/disks/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/events/#' -v
  ```

  and issue requests with `mosquitto_pub -h <dom0-ip> -p 1883 -t '<topic>/request' -m '<json>'`.

- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console; requests are issued from a domain (a `safecor` `Api` call or the bus-tap script) and the logs are read from the file (Dom0: `/var/log/safecor/safecor.log`).

### Log strings to look for (exact, from `_dom0_controller.py`)

| Event | Level | Message |
|-------|-------|---------|
| Fingerprint computed | info | `Fingerprint = <fingerprint>` |
| Fingerprint missing fields | error | `La commande est incomplète : il manque le nom du disque et/ou le chemin du fichier` — note: this log line is in **French** in the code |
| Delete failed | error | `Removal of file <filepath> from repository failed` |
| Delete done | info | `Removed file <filepath> from repository` |
| Missing argument (delete) | error | `The command system/disks/delete_file misses argument(s)` |
| Repository disabled (list) | warning | `Repository is disabled, rejecting list_files request` |
| Repository disabled (fingerprint) | warning | `Repository is disabled, rejecting file_fingerprint request` |
| Repository disabled (delete) | warning | `Repository is disabled, rejecting delete_file request` |

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Record the repository state on Dom0: `ls -laR /usr/lib/safecor/storage` → summary: ____.
- [ ] Record the USB disk: label ____, one known file `<label>/<file>` (size: ____).
- [ ] Record the topology `repository_disabled` value: `grep repository_disabled /etc/safecor/topology.json` → ____.
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot with the USB disk **connected before boot**.

## Part A — quick smoke (≈ 10 min)

Each item: **PASS** / **FAIL** / **N/A** + a note.

### A1 — Stage a file, then list the repository (S4 + R1)

**Procedure**: stage a known file from the USB disk (`system/disks/read_file/request` `{"disk": "<label>", "filepath": "/<file>"}`), then list the repository (`system/disks/list_files/request` `{"disk": "__repository__", "recursive": true, "from_dir": "", "name_filters": ""}`).

**Expected**:

- the `system/disks/new_file` notification with equal fingerprints (the S4 behavior — see the [storage sheet](storage-disks.md));
- `system/disks/list_files/response` `{"disk": "__repository__", "files": [...]}` includes the staged file.

Result: ____

### A2 — Repository file fingerprint (R3)

**Procedure**: `system/disks/file_fingerprint/request` `{"disk": "__repository__", "filepath": "/<file>"}`.

**Expected**: `system/disks/file_fingerprint/response` with a `fingerprint` field equal to the md5 of the file on Dom0 (`md5sum /usr/lib/safecor/storage/<file>`); the Dom0 log shows `Fingerprint = <fingerprint>`.

Result: ____

### A3 — Repository path (R4)

**Procedure**: `system/disks/repository_path/request` `{}`.

**Expected**: `system/disks/repository_path/response` `{"path": "/mnt/storage"}` — the **DomU** path (the Dom0 path `/usr/lib/safecor/storage` is never returned).

Result: ____

### A4 — Delete a repository file (R2)

**Procedure**: `system/disks/delete_file/request` `{"disk": "__repository__", "filepath": "/<file>"}` (the file staged in A1).

**Expected**: **no response**; a `system/disks/deleted_file` notification `{"disk": "__repository__", "filepath"}`; the file is gone from `/usr/lib/safecor/storage` on Dom0; the Dom0 log shows `Removed file /<file> from repository`.

Result: ____

## Part B — precise validation

### B1 — R1: listing behavior and the ignored request fields

**Procedure**: with a nested repository content (stage files into subdirectories via S4 with `filepath` values like `/sub/dir/file`):

1. `{"disk": "__repository__", "recursive": false, "from_dir": "/sub", "name_filters": "*.txt"}`;
2. `{"disk": "__repository__", "recursive": true, "from_dir": "", "name_filters": ""}`;
3. a request **without** the `disk` field: `{"recursive": true, "from_dir": "", "name_filters": ""}`.

**Expected**:

1. the **full recursive** listing is returned — Dom0 always lists recursively and **ignores** the request's `recursive` / `from_dir` / `name_filters` fields;
2. the same full recursive listing;
3. **silent** — Dom0 does not treat a missing `disk` field as a repository request (no response, no log).

Result: ____

### B2 — R2: delete variants

**Procedure**:

1. delete a known repository file (as in A4);
2. delete a **nonexistent** file: `{"disk": "__repository__", "filepath": "/does-not-exist"}`;
3. a delete on a **USB disk**: `{"disk": "<label>", "filepath": "/<file>"}`;
4. a request with a missing field: `{"disk": "__repository__"}`.

**Expected**:

1. the `deleted_file` notification + the file is gone (A4);
2. **no response**, **no** notification; the Dom0 log shows `Removal of file /does-not-exist from repository failed`;
3. **silent** — Dom0 ignores non-repository deletes (the sys-usb handler serves them — see the [storage sheet](storage-disks.md) B7);
4. **no response**; the Dom0 log shows `The command system/disks/delete_file misses argument(s)`.

Result: ____

### B3 — R3: fingerprint variants

**Procedure**:

1. fingerprint a known repository file (as in A2);
2. a request with a missing `filepath` field: `{"disk": "__repository__"}`;
3. a request with a missing `disk` field: `{"filepath": "/<file>"}`;
4. fingerprint a **nonexistent** file: `{"disk": "__repository__", "filepath": "/does-not-exist"}`.

**Expected**:

1. the response `fingerprint` equals the md5 of the file on Dom0 (A2);
2. **no response**; the Dom0 log shows `La commande est incomplète : il manque le nom du disque et/ou le chemin du fichier`;
3. **no response**; the same French error log;
4. **no response** (the fingerprint of a missing file is empty — the response carries an empty `fingerprint`).

Result: ____

### B4 — R4: the returned path is the DomU path

**Procedure**: `system/disks/repository_path/request` `{}`, then verify the returned path in a DomU.

**Expected**:

- the response is exactly `{"path": "/mnt/storage"}`;
- in the business DomU, `/mnt/storage` exists and mirrors the Dom0 repository content (the 9pfs share).

Result: ____

### B5 — Repository disabled (topology `repository_disabled: true`)

**Procedure**: with `repository_disabled: true` in the topology (reboot required), issue R1, R2 and R3 requests.

**Expected**:

- **no response** for any of the three;
- the Dom0 log shows, per request: `Repository is disabled, rejecting list_files request` / `Repository is disabled, rejecting delete_file request` / `Repository is disabled, rejecting file_fingerprint request`;
- R4 (`repository_path`) is **not** affected — it still responds (the check is not applied to it).

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 stage + list (S4 + R1) | | |
| A2 fingerprint (R3) | | |
| A3 repository path (R4) | | |
| A4 delete (R2) | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 R1 listing / ignored fields | | |
| B2 R2 delete variants | | |
| B3 R3 fingerprint variants | | |
| B4 R4 DomU path | | |
| B5 repository disabled | | |

**Overall**: PASS / FAIL — a function is **PASS** when its observed behavior matches the matrix (including the documented no-response behaviors).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the Dom0 logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the R1 ignored request fields (always recursive), the R3 French error log, the R4 DomU path (documented in the protocol).
