# System & workflow — hardware test sheet

> **Scope**: the generic hardware validation of the **system & workflow** feature area (catalogue IDs W1–W6, [features.md](../../specifications/features.md)) — system information, shutdown, domain restart, GUI ready, GUI switch, provided by **Dom0**. It validates the implemented behaviors end-to-end (payload fields, notifications, error paths, edge cases). **No regression checks** on other areas.
>
> **Last updated**: 2026-12-11
>
> **References**: [features.md](../../specifications/features.md) (W1–W6), [protocol](../../development/protocol.md), [sheet conventions](../README.md).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.
>
> **⚠️ W2 (shutdown) is destructive and is the LAST item of Part B** — see the warning in B7.

## The functions under test

| # | Function | Topic | Shape | Status |
|---|----------|-------|-------|--------|
| W1 | System information | `system/info` | req/resp | Testable |
| W2 | Shutdown | `system/workflow/shutdown` | cmd/resp | Testable (**destructive**) |
| W3 | Restart a domain | `system/workflow/restart_domain` | cmd/resp | Testable |
| W4 | GUI ready (hide splash) | `system/workflow/gui_ready` | req (no response) | Testable |
| W5 | Switch GUI focus | `system/gui/switch` | req (no response) | Testable |
| W6 | Monitor domains (start/stop) | `system/monitoring` | req/resp | **N/A** — documented, not implemented (no topic, no handler) |

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU with a GUI (for W4/W5).
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](../README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883. Subscribe with:

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/info' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/workflow/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/events/#' -v
  ```

  and issue requests with `mosquitto_pub -h <dom0-ip> -p 1883 -t '<topic>/request' -m '<json>'`.

- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console; requests are issued from a domain (a `safecor` `Api` call or the bus-tap script) and the logs are read from the file (Dom0: `/var/log/safecor/safecor.log`).

### Log strings to look for (exact, from `_dom0_controller.py`)

| Event | Level | Message |
|-------|-------|---------|
| Shutdown requested | warning | `System shutdown requested!` |
| Non-forced restart delegated | info | `Non-forced restart of <domain>: delegated to the target domain (self-restart)` |
| Restart: domain not found | error | `Domain <domain> not found in topology` |
| Restart: domain missing | error | `Missing argument domain_name in the topic system/workflow/restart_domain` |
| Restart: rebooting | info | `Rebooting domain <domain>` |
| Restart: reboot failed | error | `The domain <domain> won't reboot` |
| GUI switch: argument missing | info | `Missing argument for the command switch_gui` |
| GUI switch: no GUI for the domain | warning | `No Graphical Interface found for the domain <domain>` |

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Record the product topology: business domains (with GUI): ____.
- [ ] Record the Dom0 clock and the domain uptime (for the W1 checks).
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot with the appliance at the splash screen (for W4).

## Part A — quick smoke (≈ 15 min)

Each item: **PASS** / **FAIL** / **N/A** + a note.

### A1 — System information (W1)

**Procedure**: `system/info/request` `{}`.

**Expected**: `system/info/response` with `core{version, debug_on: true}` and a `system` object (`os`, `machine{arch, cpu, memory, load}`, `storage`, `boot_time`, `uuid`, `cpu_allocation`) — the full field check is Part B.

Result: ____

### A2 — GUI ready (W4)

**Procedure**: with the appliance at the splash screen, once the business GUI is up, issue `system/workflow/gui_ready/request` `{}` (or let the product do it at startup).

**Expected**: **no response**; the splash screen (`feh`) disappears.

Result: ____

### A3 — Switch GUI focus (W5)

**Procedure**: with two GUI domains, `system/gui/switch/request` `{"domain": "<other-gui-domain>"}`.

**Expected**: **no response**; the GUI focus switches to the target domain (the current GUI is hidden, the target is shown fullscreen).

Result: ____

### A4 — Non-forced domain restart (W3)

**Procedure**: `system/workflow/restart_domain/request` `{"domain_name": "<business-domain>", "forced": false}`.

**Expected**: **Dom0 stays silent**; the target domain responds `{"domain_name", "state": "accepted", "reason": ""}` on `system/workflow/restart_domain/response` and then reboots itself (the domain is back within a few minutes).

Result: ____

## Part B — precise validation

### B1 — W1: full field check

**Procedure**: `system/info/request` `{}`, then verify each field against the appliance.

**Expected** — the response is exactly:

```json
{
  "core": { "version": "<lib version>", "debug_on": true },
  "system": {
    "os": { "name": "Linux", "release": "<kernel>", "version": "<build>" },
    "machine": {
      "arch": "x86_64",
      "processor": "",
      "platform": "Linux-...",
      "cpu": { "count": <N>, "freq_current": <f>, "freq_min": <f>, "freq_max": <f>, "percent": <p> },
      "memory": { "total": <b>, "available": <b>, "percent": <p>, "used": <b>, "free": <b> },
      "load": { "1": <l>, "5": <l>, "15": <l> }
    },
    "storage": { "total": <b>, "used": <b>, "free": <b>, "files": <n> },
    "boot_time": <epoch>,
    "uuid": "<sysfs product_uuid>",
    "cpu_allocation": "<allocation>"
  }
}
```

- `core.version` equals the installed `safecor` library version; `debug_on` is `true` (debug mode);
- `machine.cpu.count` matches the allocated vCPUs (topology vCPU groups);
- `machine.load` is present (Linux);
- `storage` describes the Dom0 repository filesystem (`/usr/lib/safecor/storage`) — note: the field is `files` (the docstring example says `files_count` — the code is authoritative);
- `uuid` equals the sysfs `product_uuid` (T2);
- `cpu_allocation` is the extra field (not in the catalogue).

Result: ____

### B2 — W3: non-forced restart (self-restart)

**Procedure**: `system/workflow/restart_domain/request` `{"domain_name": "<business-domain>"}` (no `forced` field, or `forced: false`).

**Expected**:

- **Dom0 stays silent** (no response from Dom0); the Dom0 log shows `Non-forced restart of <domain>: delegated to the target domain (self-restart)`;
- the **target domain** responds `{"domain_name": "<domain>", "state": "accepted", "reason": ""}` and reboots itself;
- the domain is back up (its component re-appears on `system/discover/components`).

Result: ____

### B3 — W3: forced restart and error paths

**Procedure**:

1. `{"domain_name": "<business-domain>", "forced": true}`;
2. `{"domain_name": "no-such-domain", "forced": true}`;
3. `{"forced": true}` (missing `domain_name`).

**Expected**:

1. Dom0 responds `{"domain_name": "<domain>", "state": "accepted", "reason": ""}` and runs `reboot-domain.sh` (the Dom0 log shows `Rebooting domain <domain>`); the domain reboots;
2. Dom0 responds `{"domain_name": "no-such-domain", "state": "refused", "reason": "Domain no-such-domain not found"}`; the Dom0 log shows `Domain no-such-domain not found in topology`;
3. **no response**; the Dom0 log shows `Missing argument domain_name in the topic system/workflow/restart_domain`.

Result: ____

### B4 — W4: GUI ready, repeated

**Procedure**: issue `system/workflow/gui_ready/request` `{}` twice (the second time with no splash running).

**Expected**: **no response** in both cases (the protocol documents one — code↔doc mismatch); the first call kills the splash (`killall feh`); the second call is a silent no-op (`killall` finds nothing).

Result: ____

### B5 — W5: GUI switch variants

**Procedure**:

1. switch to a known GUI domain (as in A3);
2. switch back to the first domain;
3. `{"domain": "no-such-domain"}`;
4. `{}` (missing `domain`).

**Expected**:

1. and 2. **no response** (the protocol documents one — code↔doc mismatch); the focus switches each time (hide current + show target);
3. **no response**; the Dom0 log shows `No Graphical Interface found for the domain no-such-domain`; the focus is unchanged;
4. **no response**; the Dom0 log shows `Missing argument for the command switch_gui`.

Result: ____

### B6 — W6: monitoring is not implemented

**Procedure**: `system/monitoring/request` `{"operation": "start", "target": "<domain>", "delay": 0}`.

**Expected**: **no response** — the topic does not exist in the code (no `Topics` entry, no handler). Record the silence as the expected behavior (documented, not implemented).

Result: ____

### B7 — W2: shutdown — **DESTRUCTIVE, run LAST**

> **⚠️ DESTRUCTIVE**: this item powers the appliance off. Run it **only after every other item of Part B is done** and the results are recorded. The appliance does not come back by itself — a manual power-on is required.

**Procedure**:

1. `system/workflow/shutdown/request` `{}`;
2. (optional, before the poweroff) a second `system/workflow/shutdown/request` `{}`.

**Expected**:

1. `system/workflow/shutdown/response` `{"state": "accepted", "reason": ""}`; the Dom0 log shows `System shutdown requested!`; the appliance powers off **≈ 5 s after the response** (the Dom0 sleeps 5 s, then runs `doas /sbin/poweroff`);
2. **no response** — the Dom0 is already shutting down (silent).

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 system information (W1) | | |
| A2 GUI ready (W4) | | |
| A3 GUI switch (W5) | | |
| A4 non-forced restart (W3) | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 W1 full field check | | |
| B2 W3 non-forced restart | | |
| B3 W3 forced + error paths | | |
| B4 W4 GUI ready repeated | | |
| B5 W5 GUI switch variants | | |
| B6 W6 not implemented | | |
| B7 W2 shutdown — destructive | | |

**Overall**: PASS / FAIL — a function is **PASS** when its observed behavior matches the matrix (including the documented no-response behaviors). **B7 is the last item on purpose.**

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the Dom0 logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the W4/W5 documented-but-missing responses, the W1 `storage.files` vs docstring `files_count`, the W1 extra `cpu_allocation` field.
