# Component discovery & logging — hardware test sheet

> **Scope**: the generic hardware validation of the **component discovery** (catalogue IDs C1–C2) and **logging** (catalogue IDs G1–G3) feature areas ([features.md](../../specifications/features.md)). It validates the implemented behaviors end-to-end (payload fields, notifications, error paths, edge cases). **No regression checks** on other areas.
>
> **Last updated**: 2026-12-16
>
> **References**: [features.md](../../specifications/features.md) (C1–C2, G1–G3), [protocol](../../development/protocol.md), [sheet conventions](../README.md), [direct USB mount sheet](direct-usb-mount.md) (the `safecor_direct_mount` component is its synchronization point).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.

## The functions under test

| # | Function | Topic | Shape | Status |
|---|----------|-------|-------|--------|
| C1 | Discover components | `system/discover/components` | req/resp (shared response topic) + retained per-component state notif | Testable |
| C2 | Publish own components | `system/discover/components` (response topic) + `system/components/<id>/state` (retained) | resp + retained notif | Testable (product side) |
| G1 | Log message | `system/events/{debug,info,warning,error,critical}` | notif | Testable |
| G2 | Set log level | `system/events/set_loglevel` (bare topic) | req (no response) | Testable (recording caveat) |
| G3 | Save log to a disk | `system/events/save_log` (bare topic) | req (no response) | Testable (recording caveat) |

**C1 routing note**: the response topic `system/discover/components/response` is **shared** — both Dom0 and sys-usb publish on it, so one request yields **two** responses (one per provider).

**Retained-state note (migration window)**: every component state publish is **double-published** — the legacy list on `system/discover/components/response` **and** each component as a **single object** on its dedicated **retained** topic `system/components/<component_id>/state` (`<component_id>` = the component `id` **lowercased**, validated `[a-z0-9_-]+`; the payload `id` field is **not** lowercased). A consumer subscribing **after** a publish receives the last-known state **immediately** (no re-query, no polling); a graceful shutdown publishes `off` on the retained topics. The C1 one-shot request/response pair is unchanged.

**G2/G3 routing note**: these are **not** Dom0 req/resp pairs. The bare topics are handled by the `Logger` of whichever domain has a **recording** Logger (the product's `Api(recording=True)` subscribes to `system/events/#` at connect time). There is **no response** — the effect is local to the recording domain.

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU (the product under test, ideally with `recording=True`).
- One USB storage disk with **known content** (for G3).
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](../README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883. Subscribe with:

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/discover/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/events/#' -v
  ```

  and issue requests with `mosquitto_pub -h <dom0-ip> -p 1883 -t '<topic>/request' -m '<json>'`.

- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console; requests are issued from a domain (a `safecor` `Api` call or the bus-tap script) and the logs are read from the files (Dom0 / DomU: `/var/log/safecor/safecor.log`; sys-usb: `/var/log/safecor/safecor.log`).

### Log strings to look for (exact, from `_logger.py`)

| Event | Level | Message |
|-------|-------|---------|
| Recording started | (stdout) | `Recording logs into logfile: <filename>` |
| Save log: missing arguments | error | `Missing required arguments: disk, filename` |
| Save log: copying | info | `Copying the log file to <disk>:<filename>` |

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Record whether the product's `Api` is constructed with `recording=True` (G2/G3 require it): yes / no.
- [ ] Record the USB disk: label ____.
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot.

## Part A — quick smoke (≈ 10 min)

Each item: **PASS** / **FAIL** / **N/A** + a note.

### A1 — Discover components (C1)

**Procedure**: `system/discover/components/request` `{}`.

**Expected**: **two** responses on `system/discover/components/response` — one from Dom0 (a single `safecor_system_controller` entry, `ready`) and one from sys-usb (three entries: `safecor_disk_controller`, `safecor_input_controller`, `safecor_direct_mount`). Each component is **also** delivered on its dedicated **retained** topic `system/components/<id>/state` (single object, `id` **lowercased** in the topic): subscribing to one of them after this request delivers the last-known state immediately — no re-query.

Result: ____

### A2 — Log events on the bus (G1)

**Procedure**: subscribe to `system/events/#` and trigger one platform log line (e.g. the boot traffic, or a `list_disks` request).

**Expected**: log events on `system/events/{debug,info,warning,error,critical}` with the payload `{"component", "module", "datetime", "description"}` (the level is in the **topic**, not in the payload).

Result: ____

### A3 — Save the log to a disk (G3)

**Procedure** (the product `Api` must be `recording=True`): `system/events/save_log` `{"disk": "<label>", "filename": "/log-<date>.txt"}`.

**Expected**: **no response**; the recording domain's log shows `Copying the log file to <label>:/log-<date>.txt`; a `create_file` request appears on the bus and the compressed log file appears on the USB disk.

Result: ____

## Part B — precise validation

### B1 — C1: full payload verification

**Procedure**: `system/discover/components/request` `{}`, capture both responses.

**Expected**:

- the **Dom0** response is `{"components": [{"id": "safecor_system_controller", "domain_name": "Dom0", "label": "Core controller", "type": "core", "state": "ready"}]}`;
- the **sys-usb** response is `{"components": [ … ]}` with exactly three entries:
  - `{"id": "safecor_disk_controller", "domain_name": "sys-usb", "label": "System disk controller", "type": "core", "state": "<state>"}`;
  - `{"id": "safecor_input_controller", "domain_name": "sys-usb", "label": "Input controller", "type": "core", "state": "<state>"}`;
  - `{"id": "safecor_direct_mount", "domain_name": "sys-usb", "label": "Direct USB mount", "type": "core", "state": "<state>"}`;
- every `state` is a **string** ∈ `unknown` / `starting` / `ready` / `error` / `off`;
- the `safecor_direct_mount` state is `ready` at steady state (it is `starting` while the SFTP channels come up, `off` on shutdown — see the [direct USB mount sheet](direct-usb-mount.md));
- every entry is **mirrored** on its retained topic `system/components/<id-lowercased>/state`: the payload is the **same single object** (the `id` field keeps its original casing), and the topic segment matches `[a-z0-9_-]+`.

Result: ____

### B2 — C1: state transitions

**Procedure**: restart the sys-usb controller service (`rc-service safecor-sys-usb-controller restart` on sys-usb) and issue `system/discover/components/request` `{}` at each phase (before, during, after).

**Expected**:

- during the restart, the `safecor_direct_mount` entry is `starting` (or absent while the controller is down);
- after the restart, it is `ready` again;
- the `safecor_disk_controller` / `safecor_input_controller` entries follow the controller state;
- the retained topics follow the same transitions — the graceful shutdown publishes `off` (no stale `ready` survives the restart) — and stay **consistent** with the legacy response list at every phase (double-publish migration window).

Result: ____

### B3 — C2: the product publishes its own components

**Procedure**: from the product (Mode B: the product's `Api.publish_components([...])`; Mode A: publish directly on `system/discover/components/response`), then issue a C1 request.

**Expected**: the product's component entries appear on the shared response topic alongside the platform's (the topic is shared — there is no per-domain routing). Mode B additionally **double-publishes**: `Api.publish_components` also publishes each entry retained on its dedicated topic `system/components/<id>/state`; an entry without a valid `id` is skipped on the retained side (warning logged) but still appears in the legacy list.

Result: ____

### B4 — G1: payload shape and the five levels

**Procedure**: trigger one log line at each level (the platform's own lines cover `info` / `warning` / `error`; use the product's `Api().debug(...)` / `Api().critical(...)` for the other two), capture the events.

**Expected**:

- every event carries exactly `{"component": "<domain name>", "module": "<module>", "datetime": "YYYY-MM-DD HH:MM:SS.mmm", "description": "<message>"}`;
- the level is encoded in the **topic** (`system/events/debug` … `system/events/critical`) — there is **no** `level` field in the payload;
- `component` is the publishing domain's name; `module` is the module argument (or the Logger's default module when the argument is empty).

Result: ____

### B5 — G2: set_loglevel (recording caveat)

**Procedure**: publish `system/events/set_loglevel` `{"level": "debug"}` (bare topic, **no** `/request` suffix).

**Expected**:

- **no response** (it is not a req/resp pair);
- the effect is applied by the `Logger` of the **recording** domain (the product's `Api(recording=True)`): the local log level changes to `debug`;
- if **no** Logger is recording, the message is simply not handled anywhere (silent).

Result: ____

### B6 — G3: save_log variants

**Procedure** (the product `Api` must be `recording=True`):

1. `system/events/save_log` `{"disk": "<label>", "filename": "/log-1.txt"}`;
2. `system/events/save_log` `{"disk": "<label>", "filename": "log-2.txt"}` (no leading `/`);
3. `system/events/save_log` `{"disk": "<label>"}` (missing `filename`);
4. `system/events/save_log` `{"filename": "/log-4.txt"}` (missing `disk`).

**Expected**:

1. **no response**; the log shows `Copying the log file to <label>:/log-1.txt`; a `system/disks/create_file/request` appears on the bus with the zlib-compressed log (base64, `compressed: true`); the file appears on the USB disk (decompressing it yields the log content);
2. the leading `/` is **added** automatically — the file is created at `/log-2.txt` on the disk;
3. **no response**; the recording Logger publishes an error event `Missing required arguments: disk, filename`;
4. **no response**; the same error event.

Result: ____

### B7 — G3: the recording precondition

**Procedure**: with **no** recording Logger (the product `Api` constructed with the default `recording=False`), publish `system/events/save_log` `{"disk": "<label>", "filename": "/log.txt"}`.

**Expected**: **no response**, **no** `create_file` request, **no** log line — the bare topic is only subscribed to (and handled) by a recording Logger. Record the silence as the expected behavior.

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 discover components (C1) | | |
| A2 log events (G1) | | |
| A3 save log (G3) | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 C1 full payload | | |
| B2 C1 state transitions | | |
| B3 C2 product components | | |
| B4 G1 payload / five levels | | |
| B5 G2 set_loglevel | | |
| B6 G3 save_log variants | | |
| B7 G3 recording precondition | | |

**Overall**: PASS / FAIL — a function is **PASS** when its observed behavior matches the matrix (including the documented no-response behaviors).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the platform logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the G1 payload shape (`component`/`module`/`datetime`/`description`, level in the topic — differs from the catalogue's `level`/`message`/`timestamp`), the G2/G3 bare-topic handling (not a Dom0 req/resp), the G3 recording precondition.
