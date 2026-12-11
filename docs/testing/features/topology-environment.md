# Topology & environment — hardware test sheet

> **Scope**: the generic hardware validation of the **topology & environment** feature area (catalogue IDs T1–T6, TP1–TP5, [features.md](../../specifications/features.md)). T1–T6 are **not MQTT functions** — they are read from the OS / `topology.json` and are validated by cross-checking the values reported over MQTT (W1 `system/info`, TP1 `my_config`) against the appliance ground truth. TP1 is the runtime topology query (Dom0); TP2–TP5 are `safecor` library methods tested from inside a domain. **No regression checks** on other areas.
>
> **Last updated**: 2026-12-11
>
> **References**: [features.md](../../specifications/features.md) (T1–T6, TP1–TP5, NFR-3), [topology specification](../../specifications/topology.md), [protocol](../../development/protocol.md), [sheet conventions](../README.md), [system & workflow sheet](system-workflow.md) (W1, used for the T2–T6 cross-checks).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.
>
> **⚠️ Implementation status**: TP1 has **no public `Api.request_my_config()` method** (the catalogue lists one — code↔doc mismatch). The actual requesters are the `DirectMountManager` (per-domain, payload `{"domain_name": <own>}`) and the `SysUsbController` (full topology, payload `{}`). The response carries an extra `direct_mount_domains` field that is **not in the catalogue**. The query is **one-shot** (NFR-3): each requester issues it once at startup, with a 10 s bounded wait.

## The functions under test

| # | Function | Source / topic | Shape | Status |
|---|----------|----------------|-------|--------|
| T1 | Product topology | `/etc/safecor/topology.json` → `System.get_topology()` | file → object | Testable (via TP1 + file) |
| T2 | System UUID | sysfs `product_uuid` | file → value | Testable (via W1) |
| T3 | Screen size / rotation | xenstore `screen_size`/`screen_rotation` + fb0 | file → value | Testable (via TP1 + fb0) |
| T4 | CPU count / affinity | libvirt (vCPU allocation) | OS → value | Testable (via W1) |
| T5 | Memory / freq / load | `psutil` | OS → values | Testable (via W1) |
| T6 | Boot time / uptime | `psutil.boot_time` | OS → value | Testable (via W1) |
| TP1 | Get my config | `system/topology/my_config` | req/resp (shared response topic) | Testable (bus tap — no public API method) |
| TP2 | `System.get_current_domid()` | xenstore `/local/domain/0/domid` (cached) | library method | Testable (in-domain script) |
| TP3 | `XenStore().read("system", "domids/<name>")` | xenstore | library method | Testable (in-domain script) |
| TP4 | `System.is_usb_mountpoint_ready()` | `/proc/mounts` (`/media/usb`) | library method | Testable (in-domain script) |
| TP5 | `System.on_usb_mountpoint_ready(callback)` | watcher thread (2 s poll) | library method | Testable (in-domain script) |

### TP1: code facts

- **Requesters** (both one-shot at startup, 10 s bounded wait — `MY_CONFIG_QUERY_TIMEOUT = 10`):
  - `DirectMountManager` (`_direct_mount_manager.py:392–405`) publishes `system/topology/my_config/request` with `{"domain_name": <own domain>}`;
  - `SysUsbController` (`_sys_usb_controller.py:1233`) publishes the same topic with `{}` (no filter → the full topology).
- **Response** (`_dom0_controller.py:497–515` → `ResponseFactory.create_my_config`, `_response_factory.py:150–187`) is published on the **shared** topic `system/topology/my_config/response`:

  ```json
  {
    "product_name": "<name>",
    "use_usb": true,
    "repository_disabled": false,
    "domains": [ { "name": "<d>", "domain_type": "<type>", "direct_mount": false } ],
    "direct_mount_domains": [ "<all domains with direct_mount enabled>" ],
    "screen": { "width": <w>, "height": <h>, "rotation": <r>, "enabled": true, "default_focus": "<d>" },
    "languages": [ "<lang>" ],
    "default_language": "<lang>",
    "pci_blacklist": [ "<pci id>" ]
  }
  ```

  - `domains` is **filtered to the requesting domain** when `domain_name` is provided (empty list if the name is unknown);
  - `direct_mount_domains` is **always global** (never filtered) — this is how sys-usb discriminates its own full-topology answer from a filtered one (`__accept_my_config_response`, `_sys_usb_controller.py:1182–1209`: requires `sys-usb` in `domains[].name` **and** `domain_names ⊇ direct_mount_domains`);
  - a malformed payload is rejected by sys-usb (error logged, the topology stays unknown, the supervisor re-queries on its next tick — a bounded retry, NFR-3).
- **Dom0 error path**: any exception in the handler is logged as `Failed to handle my_config request: <e>` and no response is published.

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU (ideally one with `direct_mount` enabled, to exercise the TP1 filtering).
- A USB storage disk (for TP4/TP5).
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](../README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883. Subscribe with:

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/topology/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/info' -v
  ```

  and issue requests with `mosquitto_pub -h <dom0-ip> -p 1883 -t 'system/topology/my_config/request' -m '<json>'`.

- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console; requests are issued from a domain (a `safecor` `Api` call, the bus-tap script, or the in-domain scripts below) and the logs are read from the files (Dom0 / DomU: `/var/log/safecor/safecor.log`; sys-usb: `/var/log/safecor/safecor.log`).

### In-domain test script (TP2–TP5)

Run on the domain under test (e.g. copied over the USB disk or pasted on the console):

```python
import json, time
from safecor import System, XenStore

s = System()
out = {"domid": s.get_current_domid(), "usb_ready": s.is_usb_mountpoint_ready()}
try:
    out["domids_dom0"] = XenStore().read("system", "domids/Dom0")
except Exception as e:
    out["domids_dom0"] = f"error: {e}"
print(json.dumps(out))
```

For TP5, register the callback **before** plugging the USB disk:

```python
from safecor import System
System().on_usb_mountpoint_ready(lambda: print("USB MOUNTPOINT READY"))
import time
time.sleep(60)  # keep the process alive while the disk is plugged
```

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Copy `/etc/safecor/topology.json` to the test report (T1 ground truth).
- [ ] Record the Dom0 `product_uuid`: `cat /sys/devices/virtual/dmi/id/product_uuid` → ____.
- [ ] Record the display geometry: `cat /sys/class/graphics/fb0/virtual_size` (and `fbset` if available) → ____.
- [ ] Record the vCPU allocation per domain (topology vCPU groups / `xl vcpu`): Dom0 ____ ; sys-usb ____ ; DomU ____.
- [ ] Record the USB disk: label ____.
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot.

## Part A — quick smoke (≈ 10 min)

Each item: **PASS** / **FAIL** / **N/A** + a note.

### A1 — Topology parsed (T1)

**Procedure**: on Dom0, `python3 -c "from safecor import System; import json; t = System.get_topology(); print(t.product_name, t.default_language, t.languages)"`.

**Expected**: the values match `/etc/safecor/topology.json` (product name, default language, languages).

Result: ____

### A2 — System UUID (T2)

**Procedure**: `system/info/request` `{}` → compare the `system.uuid` field with `cat /sys/devices/virtual/dmi/id/product_uuid` on Dom0.

**Expected**: the two values are identical.

Result: ____

### A3 — my_config, full topology (TP1)

**Procedure** (bus tap): `system/topology/my_config/request` `{}`.

**Expected**: `system/topology/my_config/response` with the full topology (all domains in `domains`, the global `direct_mount_domains`, `screen`, `languages`, `default_language`, `pci_blacklist`).

Result: ____

### A4 — USB mountpoint ready (TP4)

**Procedure**: with a USB disk plugged (and mounted at `/media/usb`), run the in-domain script on the DomU.

**Expected**: `"usb_ready": true`; with the disk unplugged, `"usb_ready": false`.

Result: ____

## Part B — precise validation

### B1 — T1: full topology cross-check

**Procedure**: compare every field of `/etc/safecor/topology.json` with (a) the `System.get_topology()` values on Dom0 and (b) the TP1 response (B3).

**Expected**:

- `product_name`, `use_usb`, `repository_disabled`, `languages`, `default_language`, `pci_blacklist` are identical in the file, the parsed object and the TP1 response;
- every domain of the file appears in the TP1 `domains` list with the same `domain_type` and `direct_mount` values;
- `direct_mount_domains` equals exactly the set of domains with `direct_mount: true`;
- `screen{width, height, rotation, enabled, default_focus}` matches the file's `screen` section.

Result: ____

### B2 — T2: UUID identity

**Procedure**: `system/info/request` `{}`; compare `system.uuid` with the sysfs `product_uuid` (recorded in §Preparation).

**Expected**: identical values; the UUID is stable across reboots (compare with a previous run if available).

Result: ____

### B3 — T3: screen geometry

**Procedure**: compare the TP1 `screen{width, height, rotation}` with the actual display (fb0 `virtual_size`, the physical panel).

**Expected**: width/height match the panel resolution; rotation matches the physical orientation (0/90/180/270).

Result: ____

### B4 — T4: CPU count / affinity

**Procedure**: `system/info/request` `{}` on Dom0; compare `system.machine.cpu.count` with the vCPU allocation (topology vCPU groups, `xl vcpu`); run `nproc` inside each DomU and compare with its allocation.

**Expected**: the reported count equals the allocated vCPUs for each domain (not the host's physical count).

Result: ____

### B5 — T5: memory / freq / load

**Procedure**: `system/info/request` `{}` on Dom0; compare `system.machine.memory{total, used, free, available, percent}` with `free -b` on Dom0, and `system.machine.load{1,5,15}` with `cat /proc/loadavg`.

**Expected**: `total` matches the allocated memory; `used`/`free`/`available` are within a few percent of the OS values (the readings are not simultaneous); the load averages match `/proc/loadavg` (±0.01).

Result: ____

### B6 — T6: boot time

**Procedure**: `system/info/request` `{}` on Dom0; compare `system.boot_time` (epoch) with `uptime -s` (or `awk '/btime/ {print $2}' /proc/stat`).

**Expected**: the epoch values are identical (or differ by ≤ 1 s).

Result: ____

### B7 — TP1: filtered response (per-domain)

**Procedure** (bus tap):

1. `system/topology/my_config/request` `{"domain_name": "<business-domain>"}`;
2. `system/topology/my_config/request` `{"domain_name": "sys-usb"}`;
3. `system/topology/my_config/request` `{"domain_name": "no-such-domain"}`;
4. `system/topology/my_config/request` `{}` (missing `domain_name`).

**Expected**:

1. `domains` contains **only** `<business-domain>` (its `domain_type`/`direct_mount` from the topology); `direct_mount_domains` is still **global**;
2. `domains` contains only `sys-usb`;
3. `domains` is an **empty list** (the unknown name filters everything out — no error, no refusal);
4. `domains` contains **all** domains (an empty/missing `domain_name` means no filter).

Result: ____

### B8 — TP1: the shared response topic and the sys-usb filter

**Procedure**: cold boot with `system/topology/#` subscribed (Mode A) or the Dom0 log open (Mode B); observe the startup traffic.

**Expected**:

- the `SysUsbController` publishes `system/topology/my_config/request` with `{}` at startup (once);
- each `DirectMountManager` (one per direct-mount domain) publishes the same topic with `{"domain_name": <own>}` (once);
- Dom0 answers **every** request on the single shared topic `system/topology/my_config/response` (one response per request);
- sys-usb accepts only the full-topology answer (its own `{}` request): a filtered response (e.g. the one for a business domain) is discarded by `__accept_my_config_response`;
- **no** `my_config` request appears after the startup phase (NFR-3 one-shot — a re-query only happens if the answer was missing/malformed, logged as `no my_config answer within 10 s, waiting for the ...` on the DirectMountManager side).

Result: ____

### B9 — TP2: get_current_domid

**Procedure**: run the in-domain script on Dom0, sys-usb and the DomU; compare with `xl list` on the host.

**Expected**: each domain reports its own Xen domid (matching `xl list`); the value is cached (a second call returns the same value without a xenstore read).

Result: ____

### B10 — TP3: XenStore read of another domain's domid

**Procedure**: from the DomU, `XenStore().read("system", "domids/Dom0")` (and `domids/sys-usb`); compare with `xl list`.

**Expected**: the returned domids match `xl list`; the read is non-blocking (NFR-1) — no measurable stall in the calling context.

Result: ____

### B11 — TP4: is_usb_mountpoint_ready transitions

**Procedure**: on the DomU, with the script running: (1) no disk → check; (2) plug the USB disk → wait for the mount → check; (3) unplug → check.

**Expected**: `false` → `true` (once `/media/usb` is mounted) → `false` (after unplug). The check is a non-blocking read of `/proc/mounts`.

Result: ____

### B12 — TP5: on_usb_mountpoint_ready callback

**Procedure**: on the DomU, with **no** disk plugged, register the callback (in-domain script); plug the USB disk; observe.

**Expected**:

- the callback fires **once**, within ≈ 2 s of the mountpoint becoming ready (the watcher thread polls every 2 s);
- the callback runs in the **watcher thread** (not the MQTT event loop) — a blocking callback does not stall the bus;
- after the callback fired, the watcher list is cleared: unplug and re-plug the disk → the callback does **not** fire again (a new registration is needed per mount cycle);
- a callback that raises an exception is swallowed (the watcher keeps running, the other callbacks still fire).

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 topology parsed (T1) | | |
| A2 system UUID (T2) | | |
| A3 my_config full topology (TP1) | | |
| A4 USB mountpoint ready (TP4) | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 T1 full topology cross-check | | |
| B2 T2 UUID identity | | |
| B3 T3 screen geometry | | |
| B4 T4 CPU count / affinity | | |
| B5 T5 memory / freq / load | | |
| B6 T6 boot time | | |
| B7 TP1 filtered response | | |
| B8 TP1 shared topic + sys-usb filter | | |
| B9 TP2 get_current_domid | | |
| B10 TP3 XenStore domid read | | |
| B11 TP4 mountpoint transitions | | |
| B12 TP5 mountpoint callback | | |

**Overall**: PASS / FAIL — a function is **PASS** when its observed behavior matches the matrix (including the documented no-response behaviors).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the platform logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the TP1 missing public `Api.request_my_config()` method (catalogue lists one), the TP1 extra `direct_mount_domains` response field (not in the catalogue), the TP1 shared response topic (no per-domain routing).
