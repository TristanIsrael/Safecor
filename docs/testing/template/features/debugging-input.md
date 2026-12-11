# Debugging & input — hardware test sheet

> **Scope**: the generic hardware validation of the **debugging** (catalogue IDs D1–D3) and **input** (catalogue ID I1) feature areas ([features.md](../../specifications/features.md)). D1–D3 are MQTT-level functions; I1 is the physical keyboard/mouse path (sys-usb `InputsDaemon` → XenBus `inputs` channel → focused GUI domain). It validates the implemented behaviors end-to-end. **No regression checks** on other areas.
>
> **Last updated**: 2026-12-11
>
> **References**: [features.md](../../specifications/features.md) (D1–D3, I1), [protocol](../../development/protocol.md), [sheet conventions](../README.md), [system & workflow sheet](system-workflow.md) (W5, used by I1 focus tests).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.
>
> **⚠️ Implementation status**: D2 (keepalive) and D3 (benchmark) are **N/A** (not implemented — see the evidence below). D1 works **only for DomU→DomU targets**: the API publishes a 5-level topic that Dom0 and sys-usb do not subscribe to.

## The functions under test

| # | Function | Topic | Shape | Status |
|---|----------|-------|-------|--------|
| D1 | Ping a domain | `system/debugging/ping/<target>` | req/resp | Testable (**DomU→DomU only** — see below) |
| D2 | Keepalive ping | `misc/ping` | req/resp | **N/A** — topic defined, no subscription, no handler |
| D3 | I/O / inputs benchmark | `misc/benchmark` | req/resp | **N/A** — subscription commented out, handler is a no-op |
| I1 | Keyboard / mouse events | (no MQTT topic — XenBus `inputs` channel) | n/a | Testable |

### D1: the topic-level mismatch (code evidence)

The API `ping(target_domain, data)` (`_api.py:759–781`) publishes on the **5-level** topic `system/debugging/ping/<target>/request` with the payload `{"id": <int>, "source": <own domain>, "data": <str>, "sent_at": <epoch ms>}`.

- **Dom0** subscribes to the **4-level** `system/debugging/ping/request` (`_dom0_controller.py:129`); its handler `__handle_ping` (`_dom0_controller.py:385–391`) responds on `system/debugging/ping/response` with `{"id", "source": "Dom0", "data", "sent_at"}` (echo). An MQTT `+`/literal never matches a 5-level topic against a 4-level subscription → **a ping from the API to Dom0 is never delivered, never answered**.
- **sys-usb** subscribes to the same **4-level** `system/debugging/ping/request` (`_sys_usb_controller.py:778`) → same result for sys-usb targets.
- **DomU→DomU works**: the `Api` auto-subscribes to `system/debugging/ping/<own domain>/request` on connect (`_api.py:795`), and `__on_ping` (`_api.py:851–859`) responds on `system/debugging/ping/<source>/response` with `{"id", "source": <target domain>, "data", "sent_at"}` (echo, `source` replaced by the target's name).
- The catalogue says "Dom0 / sys-usb / DomU" respond — the code only supports DomU→DomU (code↔doc mismatch). Dom0 and sys-usb *can* be pinged, but only by publishing the 4-level `system/debugging/ping/request` topic manually (a bus tap), which the API never does.

### D2 / D3: N/A evidence

- **D2** `misc/ping`: the topic constant `KEEPALIVE = "misc/ping"` exists (`_topics.py:52`) but **no domain subscribes to it and no handler references it** anywhere in the library.
- **D3** `misc/benchmark`: the sys-usb subscription is **commented out** (`_sys_usb_controller.py:774`: `# self.mqtt_client.subscribe(f"{Topics.BENCHMARK}/request")`), the benchmark setup is commented out too (`_sys_usb_controller.py:788`), and the handler `__handle_benchmark` (`_sys_usb_controller.py:996–1001`) is a **no-op** (it only logs `Argument missing: module. Topic is <topic>` when the `module` field is absent, then returns without publishing anything).

### I1: the input path (code facts)

- The `InputsDaemon` runs **on sys-usb** and is started by the controller (`_sys_usb_controller.py:786`, unless built without inputs monitoring). It polls `/dev/input/event*` every 0.5 s and starts a monitor thread per detected device.
- Events are serialized as `msgpack([<type>, <event.type>, <event.code>, <event.value>]) + b"\n"` and sent on the **XenBus pv channel `inputs`** (sys-usb socket `/var/run/safecor/input.sock`) toward Dom0, which routes them to the **focused** GUI domain.
- **Mouse**: `EV_KEY`, `EV_REL`, `EV_ABS`, `EV_SYN` events are forwarded.
- **Touchscreen**: all events are forwarded (requires `ABS_MT_POSITION_X` capability).
- **Keyboard**: only a **whitelist** of keys is forwarded (QWERTY letters/digits/punctuation, `F1`–`F24`, numpad, navigation, media keys, plus raw `EV_MSC`/`MSC_SCAN` events). Keys outside the whitelist are dropped.
- Device detection is by capability: a device with `KEY_ESC` is a keyboard, with `BTN_LEFT` a mouse, with `ABS_MT_POSITION_X` a touchscreen.
- **Unplug behavior**: mouse and touchscreen monitors log a warning when the device disappears; the **keyboard monitor has no exception handler** — the thread dies silently on unplug (no warning). Re-plug re-triggers detection (≤ 0.5 s + one poll cycle).

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least **two** business DomUs with a GUI (one for the D1 DomU→DomU ping, one for the I1 focus tests).
- A USB keyboard and a USB mouse (hot-pluggable).
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](../README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883. Subscribe with:

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/debugging/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'misc/#' -v
  ```

  and issue requests with `mosquitto_pub -h <dom0-ip> -p 1883 -t '<topic>' -m '<json>'`.

- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console; requests are issued from a domain (a `safecor` `Api` call or the bus-tap script) and the logs are read from the files (Dom0 / DomU: `/var/log/safecor/safecor.log`; sys-usb: `/var/log/safecor/safecor.log`).

### Log strings to look for (exact, from `_inputs_daemon.py`)

| Event | Level | Message |
|-------|-------|---------|
| Daemon start | info | `Starting input daemon` |
| Mouse search | info | `Looking for a mouse...` |
| Touchscreen search | info | `Looking for a touchscreen...` |
| Keyboard search | info | `Looking for a keyboard...` |
| Mouse monitored | info | `Monitor the mouse <device name>` |
| Touchscreen monitored | info | `Monitor the touchscreen <device name>` |
| Keyboard monitored | info | `Monitor the keyboard <device name>` |
| Mouse unplugged | warning | `The mouse <device name> is not available anymore` |
| Touchscreen unplugged | warning | `The touchscreen <device name> is not available anymore` |

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Record the two GUI domains used: D1 target: ____ ; I1 focus domains: ____ / ____.
- [ ] Record the USB keyboard and mouse (vendor/model): keyboard ____ ; mouse ____.
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot, GUI up.

## Part A — quick smoke (≈ 15 min)

Each item: **PASS** / **FAIL** / **N/A** + a note.

### A1 — DomU→DomU ping (D1)

**Procedure**: from DomU-1, `Api().ping("<domu-2>")` (or the bus-tap equivalent publishing `system/debugging/ping/<domu-2>/request` with `{"id": 1, "source": "<domu-1>", "data": "hello", "sent_at": <ms>}`).

**Expected**: `system/debugging/ping/<domu-1>/response` from DomU-2 with `{"id": 1, "source": "<domu-2>", "data": "hello", "sent_at": <same ms>}` — the fields are echoed, `source` is the **target's** name.

Result: ____

### A2 — Keyboard input (I1)

**Procedure**: with the GUI of DomU-1 focused, type a known string in a text field with the **physical** USB keyboard.

**Expected**: the string appears in the focused GUI, character by character, with no lag beyond normal.

Result: ____

### A3 — Mouse input (I1)

**Procedure**: move the **physical** USB mouse and click in the focused GUI.

**Expected**: the cursor follows the physical mouse; the click is registered in the focused GUI.

Result: ____

### A4 — Ping to Dom0 (D1) — known mismatch

**Procedure**: from DomU-1, `Api().ping("Dom0")`.

**Expected (now)**: **no response** — the 5-level topic `system/debugging/ping/Dom0/request` never matches Dom0's 4-level `system/debugging/ping/request` subscription. Record the silence as the expected (buggy) behavior.

Result: ____

## Part B — precise validation

### B1 — D1: DomU→DomU round-trip, full payload check

**Procedure**: from DomU-1, `Api().ping("<domu-2>", data="payload-<n>")` three times; capture the responses.

**Expected**:

- the request topic is exactly `system/debugging/ping/<domu-2>/request`;
- the request payload is `{"id": <incrementing int>, "source": "<domu-1>", "data": "payload-<n>", "sent_at": <epoch ms>}` (`id` increments per ping from the same `Api` instance);
- the response topic is exactly `system/debugging/ping/<domu-1>/response` (routed back to the **source**);
- the response payload echoes `id`, `data`, `sent_at` and carries `"source": "<domu-2>"`;
- the response arrives promptly (no timeout).

Result: ____

### B2 — D1: Dom0 / sys-usb targets are unreachable from the API

**Procedure**:

1. from DomU-1, `Api().ping("Dom0")`;
2. from DomU-1, `Api().ping("sys-usb")`;
3. (Mode A) publish the **4-level** `system/debugging/ping/request` manually with `{"id": 9, "source": "bus-tap", "data": "manual", "sent_at": <ms>}`.

**Expected**:

1. and 2. **no response** (5-level topics never delivered — see §D1 evidence);
3. Dom0 **does** respond on `system/debugging/ping/response` with `{"id": 9, "source": "Dom0", "data": "manual", "sent_at": <ms>}` — proving the Dom0 handler is alive but unreachable through the API's topic.

Result: ____

### B3 — D2: keepalive is not implemented

**Procedure**: `misc/ping/request` `{}` (and `misc/ping` `{}`).

**Expected**: **no response** — the topic constant exists (`_topics.py:52`) but no domain subscribes to it and no handler references it. Record the silence as the expected behavior (N/A function).

Result: ____

### B4 — D3: benchmark is not implemented

**Procedure**: `misc/benchmark/request` `{"module": "inputs"}`.

**Expected**: **no response** — the sys-usb subscription is commented out (`_sys_usb_controller.py:774`) and the handler is a no-op. Record the silence as the expected behavior (N/A function).

Result: ____

### B5 — I1: daemon start and device detection (sys-usb log)

**Procedure**: on sys-usb, restart the controller service (`rc-service safecor-sys-usb-controller restart`) and read the sys-usb log.

**Expected** (in order):

- `Starting input daemon`;
- `Looking for a mouse...`, `Looking for a touchscreen...`, `Looking for a keyboard...`;
- for each plugged device: `Monitor the mouse <name>` and/or `Monitor the keyboard <name>` (and `Monitor the touchscreen <name>` if a touchscreen is present).

Result: ____

### B6 — I1: hot-plug and unplug

**Procedure**:

1. unplug the **mouse** while the GUI is up;
2. re-plug the mouse;
3. unplug the **keyboard**;
4. re-plug the keyboard.

**Expected**:

1. the sys-usb log shows `The mouse <name> is not available anymore` (warning); the cursor stops moving;
2. the sys-usb log shows `Monitor the mouse <name>` again (within ≈ 1 s of the re-plug); the cursor moves again;
3. **no warning is logged** (the keyboard monitor thread has no exception handler — it dies silently); the keyboard stops working;
4. the sys-usb log shows `Monitor the keyboard <name>` again; typing works again.

Result: ____

### B7 — I1: input follows the GUI focus

**Procedure**: with DomU-1's GUI focused, switch the focus to DomU-2 (`system/gui/switch/request` `{"domain": "<domu-2>"}` — see the [system & workflow sheet](system-workflow.md) B5), then type and click with the physical devices.

**Expected**: the input now appears in **DomU-2's** GUI (the focused one), not DomU-1's; switching back restores input to DomU-1.

Result: ____

### B8 — I1: keyboard whitelist

**Procedure**: in the focused GUI, press (1) a whitelisted key (e.g. `A`, `F5`, `Enter`), (2) a key **outside** the whitelist (e.g. `PrintScreen` — `KEY_PRINT` is not in the whitelist at `_inputs_daemon.py:246–409`).

**Expected**:

1. the key is registered in the GUI;
2. the key is **not** registered (dropped by the whitelist) — unless the device reports it as a raw `EV_MSC`/`MSC_SCAN` event, which *is* forwarded. Record the observed behavior for the specific keyboard under test.

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 DomU→DomU ping (D1) | | |
| A2 keyboard input (I1) | | |
| A3 mouse input (I1) | | |
| A4 ping to Dom0 (D1) — mismatch | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 D1 round-trip full payload | | |
| B2 D1 Dom0/sys-usb unreachable | | |
| B3 D2 keepalive N/A | | |
| B4 D3 benchmark N/A | | |
| B5 I1 daemon start / detection | | |
| B6 I1 hot-plug / unplug | | |
| B7 I1 input follows focus | | |
| B8 I1 keyboard whitelist | | |

**Overall**: PASS / FAIL — a function is **PASS** when its observed behavior matches the matrix (including the documented no-response and N/A behaviors).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the platform logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the D1 5-level vs 4-level topic mismatch (Dom0/sys-usb unreachable from the API), the D2/D3 non-implementation, the I1 keyboard-monitor silent death on unplug, the I1 keyboard whitelist.
