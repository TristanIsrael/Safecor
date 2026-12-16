# Safecor function catalogue — global hardware test sheet

> **Scope**: the single global hardware validation sheet over the **whole function catalogue** ([features.md](../specifications/features.md)) — one pass over every function the platform exposes, to validate that the appliance as a whole behaves as the catalogue describes. Part A is a ~30-minute smoke per area; Part B is the exhaustive ID matrix plus the cross-area checks. The per-area sheets in [features/](features/) go deeper on one area at a time; this sheet complements them, it does not replace them.
>
> **Last updated**: 2026-12-16
>
> **References**: [features.md](../specifications/features.md) (the function catalogue, S1–TP5 + NFRs), [protocol](../development/protocol.md) (the MQTT contract, with the code ↔ doc mismatch notes), [sheet conventions](README.md).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.

## The functions under test

Every function of the catalogue: S1–S13 (storage & disks), R1–R4 (repository), W1–W6 (system & workflow), E1 (energy), L1–L5 (settings & languages), C1–C2 (component discovery), G1–G3 (logging), D1–D3 (debugging & benchmark), I1 (input), T1–T6 (topology & environment), TP1–TP5 (topology query).

**Implementation status at the time of writing** (code-authoritative — the per-area sheets carry the line-level evidence):

| Status | Functions |
|--------|-----------|
| Testable | S1–S12, R1–R4, W1–W5, E1, C1–C2, G1–G3, D1, I1, T1–T6, TP1–TP5 |
| N/A — documented, not implemented (no topic, no handler) | S13 (`storage_info`), W6 (`monitoring`) |
| N/A — disabled in the code | D2 (keepalive: topic defined, no handler/subscription), D3 (benchmark: subscription commented out, handler a no-op) |
| BLOCKED — known code bugs | L1 (issue #217, handler-level), L2–L4 (subscription-level mismatch, separate bug), L5 (depends on L4) |

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU (the product under test).
- One USB storage disk with **known content** (a partition with a filesystem label — the platform's disk monitor only reacts to partitions).
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes: the Dom0 TCP 1883 MQTT listener exists in debug mode only, and the tty tunnel serves the DomU consoles on the serial port.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883, and an external `mosquitto_sub` / `mosquitto_pub` subscribes to and publishes on the bus topics.
- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console (tty vchan channel); requests are issued from a domain (a `safecor` `Api` call or the bus-tap script) and the logs are read from the log files (Dom0 / DomU: `/var/log/safecor/safecor.log`; sys-usb: `/var/log/safecor/udev.log`, `/var/log/safecor/direct-mount.log`).

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Record the product topology: `cat /etc/safecor/topology.json` → product name: ____, languages: ____, default language: ____, business domains: ____.
- [ ] Record the USB disk: label ____, filesystem ____, content summary: ____.
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot with the USB disk **connected before boot**.

## Part A — quick smoke (≈ 30 min, one item per area)

Each item: **PASS** / **FAIL** / **N/A** + a note. Record timestamps on the domain's own clock (the DomU clocks are not synchronized with Dom0 — use intra-domain deltas).

### A1 — Storage (S1 + S4)

**Procedure**: list the disks, then read a known file from the USB disk into the repository (Mode A: `mosquitto_pub -h <dom0-ip> -p 1883 -t 'system/disks/list_disks/request' -m '{}'`, then `... -t 'system/disks/read_file/request' -m '{"disk": "<label>", "filepath": "/<file>"}'`; Mode B: the same via the product's `Api` calls).

**Expected**:

- `system/disks/list_disks/response` `{"disks": [...]}` includes the disk label.
- A `system/disks/new_file` notification `{"disk": "__repository__", "filepath", "source_fingerprint", "dest_fingerprint"}` with the two fingerprints equal.

Result: ____

### A2 — Repository (R1)

**Procedure**: list the repository files (`system/disks/list_files/request` with `{"disk": "__repository__", "recursive": true, "from_dir": "", "name_filters": ""}`).

**Expected**: `system/disks/list_files/response` `{"disk": "__repository__", "files": [...]}` includes the file staged by A1.

Result: ____

### A3 — System information (W1)

**Procedure**: `system/info/request` `{}`.

**Expected**: `system/info/response` with `core{version, debug_on: true}` and a `system` object (os, machine, storage, boot_time, uuid) — the full field check is Part B.

Result: ____

### A4 — Energy (E1)

**Procedure**: `system/energy/state/request` `{}`.

**Expected**: `system/energy/state/response` `{"battery_level": <0–100>, "plugged": <0|1>}` — **N/A (silent timeout, no response) on an appliance without a battery**, which is the expected behavior, not a failure.

Result: ____

### A5 — Component discovery (C1)

**Procedure**: `system/discover/components/request` `{}`.

**Expected**: **two** responses on `system/discover/components/response` (the topic is shared): one from Dom0 (`safecor_system_controller`, `ready`) and one from sys-usb (`safecor_disk_controller`, `safecor_input_controller`, `safecor_direct_mount`). Each component is **also** published as a **retained** single object on `system/components/<id>/state` (`id` lowercased): subscribing later delivers the last-known state immediately — migration double-publish, the request/response pair is unchanged ([protocol](../development/protocol.md)).

Result: ____

### A6 — Logging (G1)

**Procedure**: subscribe to `system/events/#` and watch the boot traffic (or trigger one: any platform log line).

**Expected**: log events on `system/events/{debug,info,warning,error,critical}` with the payload `{"component", "module", "datetime", "description"}` (the level is in the **topic**, not in the payload).

Result: ____

### A7 — Ping (D1, DomU→DomU)

**Procedure**: ping the business domain from another domain (Mode A: `mosquitto_pub ... -t 'system/debugging/ping/<business-domain>/request' -m '{"id": 1, "source": "test", "data": "smoke", "sent_at": 123}'`).

**Expected**: `system/debugging/ping/test/response` echoing `id`, `source`, `data`, `sent_at`. (Pinging Dom0 or sys-usb is expected to get **no** response — see B2.)

Result: ____

### A8 — Topology query (TP1)

**Procedure**: subscribe to `system/topology/my_config/response` before the `sys-usb` controller (re)starts, then observe the boot traffic.

**Expected**: a `my_config` response with `product_name`, `domains[]`, `direct_mount_domains[]`, `screen{}`, `languages[]`, `default_language`, `pci_blacklist[]` — the full field check is Part B.

Result: ____

### A9 — Input (I1)

**Procedure**: with the business GUI focused, type on the keyboard and click the mouse.

**Expected**: the keys and the clicks appear in the focused GUI domain (the input daemon forwards the XenBus events into it).

Result: ____

## Part B — exhaustive ID matrix

One item per catalogue area; each item is a matrix with one row per function ID. For every **testable** row, issue the request (Mode A: `mosquitto_pub` on the request topic; Mode B: the product's `Api` call or the bus-tap script) and check the response/notification. **N/A** rows: verify the absence of the documented behavior (no response, no topic) and record it. **BLOCKED** rows: record the observed no-response as evidence of the known bug (do not re-diagnose).

### B1 — Storage & disks (S1–S13, provided by `sys-usb`)

| ID | Request topic / payload | Expected response / notification | Status |
|----|-------------------------|----------------------------------|--------|
| S1 | `system/disks/list_disks/request` `{}` | `system/disks/list_disks/response` `{"disks": [...]}` — the connected disk labels | Testable |
| S2 | — (notification, on hot-plug/unplug) | `system/disks/state` `{"disk": "<label>", "state": "connected" \| "disconnected"}` — physical disks publish only these two states | Testable |
| S3 | `system/disks/list_files/request` `{"disk", "recursive", "from_dir", "name_filters"}` | `system/disks/list_files/response` `{"disk", "files": [...]}` — **known bug #218**: the filter is never applied (the API sends `name_filters`, the sys-usb handler reads `name_filter`) — verify the listing, record the filter as ignored | Testable |
| S4 | `system/disks/read_file/request` `{"disk", "filepath"}` | **no response**; on success `system/disks/new_file` `{"disk": "__repository__", "filepath", "source_fingerprint", "dest_fingerprint"}` (the two fingerprints equal); on failure `system/events/error` "The file could not be copied" | Testable |
| S5 | `system/disks/copy_file/request` `{"disk", "filepath", "destination"}` | `system/disks/copy_file/response` `{"filepath", "status": "ok" \| "error", "fingerprint"}` + on success `system/disks/new_file/notification` — note the extra `/notification` suffix (inconsistent with S4's bare `system/disks/new_file`) | Testable |
| S6 | `system/disks/create_file/request` `{"disk", "filepath", "data" (base64), "compressed" (bool)}` | `system/disks/create_file/response` `{"filepath", "disk", "fingerprint", "success": true \| false}` — on success the `filepath` is the **full** path (on a write failure it is the relative one, with an empty `fingerprint`) | Testable |
| S7 | `system/disks/delete_file/request` `{"disk", "filepath"}` | **no response**; on success `system/disks/deleted_file` notification; if `disk` ≠ `__repository__` → **silent** (no response, no error) | Testable |
| S8 | `system/disks/file_fingerprint/request` `{"disk", "filepath"}` | `system/disks/file_fingerprint/response` `{"fingerprint": ...}`; if `disk` ≠ `__repository__` → **silent** | Testable |
| S9 | — (notification, observed via S4/S5) | `system/disks/new_file` `{"disk", "filepath", "source_fingerprint", "dest_fingerprint"}` | Testable |
| S10 | `system/disks/mount_file/request` `{"disk", "filepath"}` (an archive on the USB disk) | **no response**; on success `system/disks/state` `{"disk": "<filename>", "state": "mounted"}` (mounted via `fuse-archive` under `/media/loop/`); on failure a warning log `could not be mounted (exitcode=N)`; a non-archive file → an error log `file type ... not handled for mounting` | Testable |
| S11 | `system/disks/unmount/request` `{"disk"}` | **no response**; on success `system/disks/state` `{"disk", "state": "unmounted"}`; known quirk: when the mount point directory is missing after `fusermount3 -u` (the expected case), the handler logs `has not been unmounted` and publishes **no** notification | Testable |
| S12 | `system/sys-usb/clear-queues/request` `{}` | the pending read/copy queues are drained (a queued S4/S5 then produces **no** notification) — **no response is published** (the protocol documents one — code↔doc mismatch) | Testable |
| S13 | `system/disks/storage_info/request` `{"disk"}` | **no topic, no handler in the code** — the request is never answered | N/A — documented, not implemented |

### B2 — Repository (R1–R4, provided by Dom0)

| ID | Request topic / payload | Expected response / notification | Status |
|----|-------------------------|----------------------------------|--------|
| R1 | `system/disks/list_files/request` `{"disk": "__repository__", ...}` | `system/disks/list_files/response` `{"disk": "__repository__", "files": [...]}` — Dom0 always lists recursively and **ignores** the request's `recursive` / `from_dir` / `name_filters` fields | Testable |
| R2 | `system/disks/delete_file/request` `{"disk": "__repository__", "filepath"}` | `system/disks/deleted_file` notification; if `disk` ≠ `__repository__` → **silent** | Testable |
| R3 | `system/disks/file_fingerprint/request` `{"disk": "__repository__", "filepath"}` | `system/disks/file_fingerprint/response` `{"fingerprint": ...}`; a missing `filepath` or `disk` field → an error log, **no response** | Testable |
| R4 | `system/disks/repository_path/request` `{}` | `system/disks/repository_path/response` `{"path": "/mnt/storage"}` — the **DomU** repository path (not Dom0's `/usr/lib/safecor/storage`) | Testable |

### B3 — System & workflow (W1–W6, provided by Dom0 — W2 deferred to the last item)

| ID | Request topic / payload | Expected response / notification | Status |
|----|-------------------------|----------------------------------|--------|
| W1 | `system/info/request` `{}` | `system/info/response` with `core{version, debug_on: true}`, `system{os{name, release, version}, machine{arch, processor, platform, cpu{count, freq_current, freq_min, freq_max, percent}, memory, load{1, 5, 15} (Linux only)}, boot_time, uuid, storage{...}}` plus an extra `cpu_allocation` field | Testable |
| W3 | `system/workflow/restart_domain/request` `{"domain_name", "forced": false}` | **non-forced**: Dom0 stays silent, the target domain self-restarts and responds `accepted` on `system/workflow/restart_domain/response`; **forced**: Dom0 responds `accepted` and runs `reboot-domain.sh`; forced on an unknown domain → `refused` "Domain X not found" | Testable |
| W4 | `system/workflow/gui_ready/request` `{}` | **no response** (the protocol documents one — code↔doc mismatch); the observable effect is the splash screen (`feh`) being killed | Testable |
| W5 | `system/gui/switch/request` `{"domain"}` | **no response** (the protocol documents one — code↔doc mismatch); the observable effect is the GUI focus switch; a missing domain → an info log, an unknown domain → a warning log | Testable |
| W6 | `system/monitoring/request` `{"operation", "target", "delay"}` | **no topic, no handler in the code** — the request is never answered | N/A — documented, not implemented |

### B4 — Energy (E1, provided by Dom0)

| ID | Request topic / payload | Expected response / notification | Status |
|----|-------------------------|----------------------------------|--------|
| E1 | `system/energy/state/request` `{}` | `system/energy/state/response` `{"battery_level": <0–100>, "plugged": <0\|1>}` — **only if a battery is present** (`psutil.sensors_battery()`); on an appliance without a battery the request gets **no response** (silent — the expected behavior, not a failure) | Testable (N/A without a battery) |

### B5 — Settings & languages (L1–L5, provided by Dom0)

All five functions are **BLOCKED** by known code bugs at the time of writing — the requests get **no response**. Record the observed silence as evidence; do not re-diagnose. The per-area sheet [features/energy-settings.md](features/energy-settings.md) carries the line-level evidence.

| ID | Request topic / payload | Expected (once fixed) | Status |
|----|-------------------------|-----------------------|--------|
| L1 | `system/settings/languages/request` `{}` | `system/settings/languages/response` `{"languages": [...]}` (from the topology) | **BLOCKED** — issue #217 (handler-level: the request topic matches the Dom0 subscription but no handler branch fires) |
| L2 | `system/settings/languages/default/request` `{}` | `.../default/response` `{"language": ...}` | **BLOCKED** — subscription-level mismatch (a 5-level topic is never delivered to the Dom0's 4-level `system/settings/+/request` pattern — a separate bug, not #217) |
| L3 | `system/settings/languages/current/request` `{}` | `.../current/response` `{"key", "value"}` | **BLOCKED** — subscription-level mismatch (same bug as L2); secondary: the handler reads `key`/`value` fields the API never sends |
| L4 | `system/settings/languages/set/request` `{"language": ...}` | `.../set/response` + `system/settings/changed` notification | **BLOCKED** — subscription-level mismatch (same bug as L2); secondary: the handler reads `key`/`value` fields the API never sends |
| L5 | — (notification, expected after L4) | `system/settings/changed` `{"key", "value"}` | **BLOCKED** — depends on L4 (the notification is never published) |

### B6 — Component discovery (C1–C2)

| ID | Request topic / payload | Expected response / notification | Status |
|----|-------------------------|----------------------------------|--------|
| C1 | `system/discover/components/request` `{}` | **two** responses on the shared topic `system/discover/components/response`: one from Dom0 (`safecor_system_controller`) and one from sys-usb (`safecor_disk_controller`, `safecor_input_controller`, `safecor_direct_mount`); each entry is `{"id", "domain_name", "label", "type", "state"}` with `state` ∈ `unknown` \| `starting` \| `ready` \| `error` \| `off`; the same states are **also** published retained per component on `system/components/<id>/state` (migration double-publish) | Testable |
| C2 | — (the product publishes its own component states on the same response topic) | the product's entries appear alongside the platform's; `Api.publish_components` also publishes each entry retained on `system/components/<id>/state` (double-publish during the migration window) | Testable (product side) |

### B7 — Logging (G1–G3, published by the `Logger` of any domain)

| ID | Request topic / payload | Expected response / notification | Status |
|----|-------------------------|----------------------------------|--------|
| G1 | — (notification, every platform log line) | `system/events/{debug,info,warning,error,critical}` with the payload `{"component", "module", "datetime", "description"}` — the **level is in the topic**, not in the payload | Testable |
| G2 | `system/events/set_loglevel` `{"level": ...}` (bare topic, no `/request` suffix) | handled by the `Logger` of the domain that is `recording=True` (not a Dom0 req/resp) — the effect is the local log level change | Testable (with the recording caveat) |
| G3 | `system/events/save_log` `{"disk", "filename"}` (bare topic) | handled by the `Logger` that is `recording=True`: the local log is zlib-compressed and staged through a `create_file` request — **only works when recording is on** | Testable (with the recording caveat) |

### B8 — Debugging & benchmark (D1–D3)

| ID | Request topic / payload | Expected response / notification | Status |
|----|-------------------------|----------------------------------|--------|
| D1 | `system/debugging/ping/<target>/request` `{"id", "source", "data", "sent_at"}` | **DomU target**: `system/debugging/ping/<source>/response` echoing `id`, `source`, `data`, `sent_at`; **Dom0 / sys-usb target**: **no response** (they subscribe to the 4-level `system/debugging/ping/request`, which the 5-level request topic does not match) | Testable (DomU→DomU) |
| D2 | `system/misc/ping/request` | the topic is defined in the code but has **no handler and no subscription** — the request is never answered | N/A — disabled in the code |
| D3 | `system/misc/benchmark/request` `{"module": "inputs" \| "files"}` | the subscription is commented out and the handler is a no-op — the request is never answered | N/A — disabled in the code |

### B9 — Input (I1)

| ID | Procedure | Expected | Status |
|----|-----------|----------|--------|
| I1 | with the business GUI focused, type on the keyboard and click the mouse | the keys and the clicks appear in the focused GUI domain (the input daemon forwards the XenBus events into it) | Testable |

### B10 — Topology & environment (T1–T6, read from the OS / `topology.json` — not MQTT)

| ID | Check | Expected | Status |
|----|-------|----------|--------|
| T1 | `cat /etc/safecor/topology.json` on Dom0 | the file parses; the product name, languages, default language, screen, USB and PCI entries are present and consistent with the W1 / TP1 responses | Testable |
| T2 | compare the W1 response `uuid` with the sysfs `product_uuid` | the two values are equal | Testable |
| T3 | the W1 / TP1 `screen{}` entries against the display geometry | the screen size / rotation match the physical display | Testable |
| T4 | the W1 response `machine.cpu.count` against the topology vCPU groups | the count matches the allocated vCPUs | Testable |
| T5 | the W1 response `machine.memory`, `cpu.freq_*`, `load{1,5,15}` | plausible values (memory > 0, load ≥ 0; `load` present on Linux) | Testable |
| T6 | the W1 response `boot_time` against the domain uptime | `boot_time` is earlier than or equal to the current time and consistent with the boot | Testable |

### B11 — Topology query (TP1–TP5)

| ID | Check | Expected | Status |
|----|-------|----------|--------|
| TP1 | subscribe to `system/topology/my_config/response` before the `sys-usb` controller (re)starts, then observe the boot traffic | a `my_config` response with `product_name`, `domains[]`, `direct_mount_domains[]`, `screen{}`, `languages[]`, `default_language`, `pci_blacklist[]` — note: there is **no public `Api.request_my_config()`**; the requesters are the library-internal `DirectMountManager` (`{"domain_name": <own>}`) and `SysUsbController` (`{}`), and the request appears **once** at startup (NFR-3) | Testable |
| TP2 | `System.get_current_domid()` in a DomU (code-level check) | returns the domain's Xen domid (cached, non-blocking) | Testable (code-level) |
| TP3 | `XenStore().read("system", "domids/<name>")` (code-level check) | returns the other domain's domid without spawning the `xenstore-*` CLI (NFR-4) | Testable (code-level) |
| TP4 | `System.is_usb_mountpoint_ready()` in a DomU with `direct_mount` (code-level check) | `True` when `/media/usb` is mounted, `False` otherwise (non-blocking) | Testable (code-level) |
| TP5 | `System.on_usb_mountpoint_ready(callback)` (code-level check) | the callback fires when the mount becomes ready (event-driven, no polling) | Testable (code-level) |

### B12 — Cross-area checks

| ID | Check | Expected |
|----|-------|----------|
| X1 | hot-plug a USB disk (S2) | a `system/disks/state` `connected` notification, the disk appears in the next S1 listing, and (if a DomU has `direct_mount`) its `/media/usb` remounts within 15 s |
| X2 | stage a file (S4) → list the repository (R1) → fingerprint it (R3) | the file appears in the R1 listing; the R3 fingerprint equals the `dest_fingerprint` of the S4 `new_file` notification |
| X3 | observe the boot traffic (C1 + TP1) | the `safecor_direct_mount` component reaches `ready` **before** the first `/media/usb` mount in a `direct_mount` DomU (the component state is the single synchronization point — NFR-3) |
| X4 | subscribe to `system/events/#` during the whole run (G1) | every platform event above (disk states, file operations, component states, errors) has a corresponding log event with the `{"component", "module", "datetime", "description"}` payload |
| X5 | inspect the boot traffic for `system/topology/my_config/request` (TP1) | the request appears **exactly once** per requester process lifetime (no periodic re-query — NFR-3) |

### B13 — Shutdown (W2) — **DESTRUCTIVE, run LAST**

> **⚠️ DESTRUCTIVE**: this item powers the appliance off. Run it **only after every other item of Part B is done** and the results are recorded. The appliance does not come back by itself — a manual power-on is required.

**Procedure**: `system/workflow/shutdown/request` `{}`.

**Expected**:

- `system/workflow/shutdown/response` `{"state": "accepted", ...}`.
- the appliance powers off **≈ 5 s after the response** (the Dom0 sleeps 5 s, then runs `doas /sbin/poweroff`).
- a second `shutdown` request (before the poweroff) gets **no response** (silent).

Result: ____

## Results

### Part A

| Item | Area | Result | Note |
|------|------|--------|------|
| A1 | Storage (S1 + S4) | | |
| A2 | Repository (R1) | | |
| A3 | System information (W1) | | |
| A4 | Energy (E1) | | |
| A5 | Component discovery (C1) | | |
| A6 | Logging (G1) | | |
| A7 | Ping (D1, DomU→DomU) | | |
| A8 | Topology query (TP1) | | |
| A9 | Input (I1) | | |

### Part B

| Item | Area | Result | Note |
|------|------|--------|------|
| B1 | Storage & disks (S1–S13) | | |
| B2 | Repository (R1–R4) | | |
| B3 | System & workflow (W1, W3–W6) | | |
| B4 | Energy (E1) | | |
| B5 | Settings & languages (L1–L5) | | |
| B6 | Component discovery (C1–C2) | | |
| B7 | Logging (G1–G3) | | |
| B8 | Debugging & benchmark (D1–D3) | | |
| B9 | Input (I1) | | |
| B10 | Topology & environment (T1–T6) | | |
| B11 | Topology query (TP1–TP5) | | |
| B12 | Cross-area checks (X1–X5) | | |
| B13 | Shutdown (W2) — destructive | | |

**Overall**: PASS / FAIL — a function is **PASS** when its observed behavior matches the matrix row (including the documented no-response behaviors); the **BLOCKED** rows (L1–L5) are **PASS** when the observed silence matches the cited bug (they track the fix, they do not gate this run).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the platform logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the L1–L5 no-response (issue #217 + the subscription-level mismatch), the S3 filter ignored (#218), the S4/S5 `new_file` topic-suffix inconsistency, the S11 inverted existence check, the W4/W5/S12 documented-but-missing responses.
