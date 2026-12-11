# Energy & settings — hardware test sheet

> **Scope**: the generic hardware validation of the **energy** (catalogue ID E1) and **settings & languages** (catalogue IDs L1–L5) feature areas ([features.md](../../specifications/features.md)), both provided by **Dom0**. It validates the implemented behaviors end-to-end. **No regression checks** on other areas.
>
> **Last updated**: 2026-12-11
>
> **References**: [features.md](../../specifications/features.md) (E1, L1–L5), [protocol](../../development/protocol.md) (the #217 caveat), [sheet conventions](../README.md).
>
> **Usage**: copy this sheet per physical run (e.g. `run-<n>.md`), record the environment in §Preparation, and fill in the results.
>
> **⚠️ Implementation status**: the whole **L-group is BLOCKED** by known code bugs at the time of writing — every language request gets **no response**. The items below are written to **record the observed silence as evidence** of the bugs (they track the fix, they do not gate this run). See §The functions under test for the two distinct bug classes.

## The functions under test

| # | Function | Topic | Shape | Status |
|---|----------|-------|-------|--------|
| E1 | Energy state (battery/plugged) | `system/energy/state` | req/resp | Testable (N/A without a battery) |
| L1 | List languages | `system/settings/languages` (the API publishes `…/languages/request`) | req/resp | **BLOCKED** — issue #217 (handler-level) |
| L2 | Get default language | `system/settings/languages/default` | req/resp | **BLOCKED** — subscription-level mismatch |
| L3 | Get current language | `system/settings/languages/current` | req/resp | **BLOCKED** — subscription-level mismatch |
| L4 | Set current language | `system/settings/languages/set` | cmd/resp + notif | **BLOCKED** — subscription-level mismatch |
| L5 | Setting changed | `system/settings/changed` | notif | **BLOCKED** — depends on L4 |

### The two distinct bug classes (code evidence)

**Bug class 1 — handler-level (issue #217), affects L1 only.** The API `get_languages_list()` publishes `{}` on `system/settings/languages/request` (4 levels). Dom0 **does** subscribe to `system/settings/+/request` (`_dom0_controller.py:130`), so the request **is delivered** — but `__handle_settings_languages` (`_dom0_controller.py:401–448`) dispatches with `topic.startswith(Topics.LIST_LANGUAGES)` where `LIST_LANGUAGES = system/settings/languages/list`. The received topic `system/settings/languages/request` matches **no** branch (`list` / `default` / `current` / `set` all miss) → the handler falls through and publishes **no response**.

**Bug class 2 — subscription-level mismatch (a separate bug, not #217), affects L2, L3, L4.** Dom0 subscribes to the **4-level** pattern `system/settings/+/request` (`_dom0_controller.py:130`). The API publishes **5-level** topics: L2 → `system/settings/languages/default/request`, L3 → `system/settings/languages/current/request`, L4 → `system/settings/languages/set/request`. An MQTT `+` matches **exactly one** level, so the 5-level topics **do not match** the 4-level pattern — the requests are **never delivered** to the Dom0. (The unit tests pass because they call the handler directly, bypassing MQTT delivery.)

**Secondary field-name mismatch** (would surface if bug class 2 were fixed): the L3 branch reads `payload.get("key")` (`_dom0_controller.py:415`) but the API publishes `{}`; the L4 branch reads `payload.get("key")` / `payload.get("value")` (`_dom0_controller.py:426–431`) but the API publishes `{"language": <lang>}`. Both would hit the `There is no setting with the name None` warning and return **no response**.

**Kernel seed never applied**: at Dom0 start, `__handle_settings` (`_dom0_controller.py:450–471`) checks `"language" in kernel_settings`, but `System.parse_kernel_command_line_settings()` (`_system.py:925–945`) only yields the keys `debug` and `default_language` (lowercased) — never `language`. The current language is therefore **always** seeded from `topology.default_language`, regardless of the kernel command line.

## Environment

- Physical appliance: Dom0 + `sys-usb` + at least one business DomU.
- **Debug mode** (`debug=on` in `/proc/cmdline`) — required for both observation modes.
- For E1: record whether the appliance has a battery.

### Observation modes

Pick one (or both) and record which was used (the full definitions live in the [conventions](../README.md)):

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883. Subscribe with:

  ```console
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/energy/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/settings/#' -v
  mosquitto_sub -h <dom0-ip> -p 1883 -t 'system/events/#' -v
  ```

  and issue requests with `mosquitto_pub -h <dom0-ip> -p 1883 -t '<topic>/request' -m '<json>'`.

- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console; requests are issued from a domain (a `safecor` `Api` call or the bus-tap script) and the logs are read from the file (Dom0: `/var/log/safecor/safecor.log`).

### Log strings to look for (exact, from `_dom0_controller.py`)

| Event | Level | Message |
|-------|-------|---------|
| Kernel default language (topology fallback) | info | `Default language defined on the kernel's command line is <lang>` — note: this line is logged on the **fallback** path (the kernel value is never read — see §The two distinct bug classes) |
| Setting key missing (L3/L4) | warning | `There is no setting with the name None` |
| Setting value unchanged (L4) | warning | `The setting value for <key> has not been changed` |

## Preparation

- [ ] Record the installed versions on each domain: Dom0: ____ ; sys-usb: ____ ; DomU: ____.
- [ ] Confirm debug mode: on Dom0, `cat /proc/cmdline` → `debug=on`.
- [ ] Record the topology languages: `grep -A5 languages /etc/safecor/topology.json` → languages: ____, default language: ____.
- [ ] Record the kernel command line: `cat /proc/cmdline` → any `DEFAULT_LANGUAGE=` entry: ____.
- [ ] Record whether the appliance has a battery: yes / no.
- [ ] Observation mode: A (MQTT over the network, endpoint ____) / B (serial only).
- [ ] Cold boot.

## Part A — quick smoke (≈ 10 min)

Each item: **PASS** / **FAIL** / **N/A** + a note.

### A1 — Energy state (E1)

**Procedure**: `system/energy/state/request` `{}`.

**Expected**:

- **with a battery**: `system/energy/state/response` `{"battery_level": <0–100, 2 decimals>, "plugged": <0|1>}`;
- **without a battery**: **no response** (silent — the expected behavior, not a failure).

Result: ____

### A2 — List languages (L1) — blocked

**Procedure**: `system/settings/languages/request` `{}`.

**Expected (once #217 is fixed)**: `system/settings/languages/list/response` `{"languages": [...]}` (from the topology).

**Expected (now)**: **no response** — the request is delivered to the Dom0 but no handler branch fires (bug class 1). Record the silence.

Result: ____

### A3 — Current language (L3) — blocked

**Procedure**: `system/settings/languages/current/request` `{}`.

**Expected (once fixed)**: `system/settings/languages/current/response` with the current language.

**Expected (now)**: **no response** — the 5-level request topic is never delivered to the Dom0's 4-level `system/settings/+/request` subscription (bug class 2). Record the silence.

Result: ____

## Part B — precise validation

### B1 — E1: payload verification (with a battery)

**Procedure**: with a battery present, `system/energy/state/request` `{}`; compare against the OS view (`cat /sys/class/power_supply/BAT*/capacity` on Dom0, if exposed).

**Expected**:

- the response is exactly `{"battery_level": <percent, 2 decimals>, "plugged": <0|1>}`;
- `battery_level` matches the OS capacity (±1);
- `plugged` is `1` when the appliance is on AC power, `0` on battery;
- repeat with the AC power unplugged → `plugged` flips to `0`.

Result: ____

### B2 — E1: silent timeout (without a battery)

**Procedure**: on an appliance **without** a battery, `system/energy/state/request` `{}`.

**Expected**: **no response** — the Dom0 handler responds only when `psutil.sensors_battery()` is truthy; there is no error, no log line. Record the silence as the expected behavior.

Result: ____

### B3 — L1: request delivered, no branch fires (bug class 1 evidence)

**Procedure**: `system/settings/languages/request` `{}`; watch the Dom0 log.

**Expected (now)**:

- **no response** on any `system/settings/#` topic;
- the Dom0 log shows **no** warning/error for the request (the handler falls through silently — the request was delivered, it just matched no branch);
- (Mode A) the request topic observed on the bus is exactly `system/settings/languages/request` (4 levels — it matches the Dom0 subscription `system/settings/+/request`).

Record the observed silence as the evidence for issue #217.

Result: ____

### B4 — L2: request never delivered (bug class 2 evidence)

**Procedure**: `system/settings/languages/default/request` `{}`; watch the bus and the Dom0 log.

**Expected (now)**:

- **no response** on any `system/settings/#` topic;
- (Mode A) the request topic observed on the bus is exactly `system/settings/languages/default/request` (**5 levels** — it does **not** match the Dom0's 4-level `system/settings/+/request` pattern, so the Dom0 never receives it);
- the Dom0 log shows nothing (the request never reached the handler).

Record the observed silence as the evidence for the subscription-level mismatch (a separate bug, **not** #217).

Result: ____

### B5 — L3 / L4: request never delivered (bug class 2 evidence)

**Procedure**:

1. `system/settings/languages/current/request` `{}`;
2. `system/settings/languages/set/request` `{"language": "<lang>"}`.

**Expected (now)**:

- **no response** in both cases;
- (Mode A) both request topics are 5-level and never delivered (same evidence as B4);
- the Dom0 log shows nothing.

**Note for the fix validation** (once the subscription is fixed): the L3 branch would then read `payload.get("key")` from the API's `{}` payload and the L4 branch would read `payload.get("key")` / `payload.get("value")` from the API's `{"language": …}` payload — both would hit the `There is no setting with the name None` warning and still return **no response** (the secondary field-name mismatch). The L4 response, when it does fire, is published on `system/settings/languages/current/response` (not `…/set/response`), followed by the `system/settings/changed` notification.

Record the observed silence as the evidence for the subscription-level mismatch.

Result: ____

### B6 — L5: the `settings/changed` notification is never published

**Procedure**: after the B5 attempts, watch `system/settings/changed`.

**Expected (now)**: **no notification** — the notification is only published by the L4 branch after a successful set, which is unreachable (bug class 2). Record the absence.

Result: ____

### B7 — Kernel language seed (the `__handle_settings` quirk)

**Procedure**: with `DEFAULT_LANGUAGE=<lang>` on the kernel command line (reboot required), check the current language after boot (via the L3 request — which is blocked — or by reading the Dom0 log at boot).

**Expected (now)**:

- the Dom0 boot log shows `Default language defined on the kernel's command line is <topology default language>` — the **topology** value, not the kernel value;
- the kernel `DEFAULT_LANGUAGE=` entry is **never applied** (the handler checks for a `language` key that `parse_kernel_command_line_settings` never yields — it only yields `default_language`).

Record the deviation as evidence of the kernel-seed quirk.

Result: ____

## Results

### Part A

| Item | Result | Note |
|------|--------|------|
| A1 energy state (E1) | | |
| A2 list languages (L1) — blocked | | |
| A3 current language (L3) — blocked | | |

### Part B

| Item | Result | Note |
|------|--------|------|
| B1 E1 payload verification | | |
| B2 E1 silent timeout | | |
| B3 L1 delivered, no branch (#217) | | |
| B4 L2 never delivered (sub mismatch) | | |
| B5 L3/L4 never delivered (sub mismatch) | | |
| B6 L5 notification absent | | |
| B7 kernel seed quirk | | |

**Overall**: PASS / FAIL — E1 is **PASS** when its observed behavior matches the matrix (response with a battery, silence without). The **BLOCKED** L-items are **PASS** when the observed silence matches the cited bug class (they track the fix, they do not gate this run).

## Findings and deviations

Record every deviation from the expected behavior as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the Dom0 logs, must be recorded here before the sheet can be closed.

Known deviations to **not** re-report (already tracked): the L1 no-response (issue #217), the L2/L3/L4 no-response (subscription-level mismatch — a separate bug), the L3/L4 field-name mismatch (secondary), the L4 response on the `current/response` topic, the kernel-seed quirk.
