# Hardware test sheets

> **Scope**: the generic, reusable hardware validation sheets for the Safecor features — what to check on a physical appliance to validate that an implemented function works.
>
> **Last updated**: 2026-12-11

## What lives here

One sheet per **feature area** (not per run): a self-contained checklist of the area's implemented behaviors, with the exact commands, the log strings to look for, and the acceptance criteria. The sheets contain **no regression checks** on other features — they validate the feature under test only.

Each sheet is **generic**: it is a template. For a physical run, copy the sheet to a run file (e.g. `run-<n>.md`), record the environment (versions, disk content, observation mode) in its Preparation section, and fill in the results.

The sheets support two observation modes, chosen per run:

- **Mode A — MQTT client over the network**: the appliance is network-reachable; in debug mode the Dom0 `mosquitto` broker exposes a TCP listener on port 1883, and an external `mosquitto_sub` subscribes to the bus topics.
- **Mode B — debug serial port only**: no network; the DomU consoles are tunneled to the Dom0 serial console (tty vchan channel), and the logs are read from the log files.

## The sheets

### The global sheet

| Sheet | Scope |
|-------|-------|
| [safecor-features.md](safecor-features.md) | **The whole function catalogue** ([features.md](../specifications/features.md)): one item per catalogue ID (S1–TP5, NFRs), from system information to the destructive shutdown. Use it for a full-appliance validation pass; use the per-area sheets below for targeted runs. |

### The per-area sheets

| Sheet | Feature area | Catalogue IDs |
|-------|--------------|---------------|
| [features/storage-disks.md](features/storage-disks.md) | USB storage & disks: list disks/files, copy/read/create/delete files, mount/unmount archive files, the `DiskMonitor` events, the `clear-queues` command. | S1–S13 |
| [features/repository.md](features/repository.md) | The Dom0 repository: list repository files, file fingerprint, delete repository file, repository path. | R1–R4 |
| [features/system-workflow.md](features/system-workflow.md) | System information, shutdown (destructive, last item), domain restart, GUI ready, GUI switch. | W1–W6 |
| [features/energy-settings.md](features/energy-settings.md) | Energy state (battery/plugged) and the settings & languages group (currently blocked by known bugs — the sheet records the silence as evidence). | E1, L1–L5 |
| [features/component-discovery-logging.md](features/component-discovery-logging.md) | Component discovery (shared response topic) and the logging group (log events, set log level, save log to a disk). | C1–C2, G1–G3 |
| [features/debugging-input.md](features/debugging-input.md) | Ping (DomU→DomU only), keepalive/benchmark (N/A), and the physical keyboard/mouse input path. | D1–D3, I1 |
| [features/topology-environment.md](features/topology-environment.md) | Topology & environment (OS/topology.json ground-truth cross-checks), the `my_config` query, and the in-domain system methods. | T1–T6, TP1–TP5 |
| [features/direct-usb-mount.md](features/direct-usb-mount.md) | The direct USB mount (v2): the DomU mounts `/media/usb` from `sys-usb` over a vchan SFTP channel (sshfs) — initial mount, the `DISK_STATE`-triggered remount, the watchdog remount, the `OFF`/`READY` cycle. | (the direct-mount component) |

## Sheet conventions

Every sheet follows the same structure and rules:

1. **Header** — scope (the catalogue IDs covered), the `Last updated` date, references, and an **implementation-status warning** when part of the area is N/A or BLOCKED.
2. **The functions under test** — one row per catalogue ID: the function, its topic (code-authoritative), the MQTT shape (req/resp, cmd/resp, notif), and its status:
   - **Testable** — implemented; the sheet validates it end-to-end;
   - **N/A** — documented but not implemented; the sheet records the *silence* as the expected behavior, with the code evidence (file + line) for the absence;
   - **BLOCKED** — implemented but unreachable because of a known bug; the sheet records the observed behavior as evidence of the bug (it tracks the fix, it does not gate the run), with the code evidence.
3. **Environment** — the appliance configuration required (domains, disks, GUIs, debug mode).
4. **Observation modes** — Mode A (MQTT over the network) and Mode B (serial only), with the exact `mosquitto_sub`/`mosquitto_pub` commands for Mode A.
5. **Log strings to look for** — the exact log messages (quoted verbatim from the code, with the file they come from). A log string that is not verified in the code is **not** quoted.
6. **Preparation** — a checklist of the values to record before the run (versions, debug mode, topology, disks, observation mode).
7. **Part A — quick smoke** — 3–6 fast items (≈ 10–15 min) covering the happy path of the main functions.
8. **Part B — precise validation** — the exhaustive items: every payload field, every notification, every error path and edge case. **Destructive items (the W2 shutdown) are always the LAST item of Part B**, with an explicit warning.
9. **Results** — one table per part (Item / Result / Note) and an **Overall PASS/FAIL** line. A function is PASS when the observed behavior matches the sheet — *including* the documented no-response, N/A and BLOCKED behaviors.
10. **Findings and deviations** — every deviation is recorded as `F<run>-<n>` (short description + evidence: the observed topic/payload or the log line). A **FAIL** on any item, or any unexpected error/warning line in the platform logs, must be recorded here before the sheet can be closed. Each sheet ends with the list of **known deviations to not re-report** (already tracked as issues or code↔doc mismatches).

**Rules of thumb**

- The **code is authoritative**: topic names, payload field names and log strings are taken from the `safecor` library sources, not from the catalogue or the protocol document. When the code and the documentation disagree, the sheet documents the code's behavior and flags the mismatch.
- A **no response is an observable behavior**: when the code does not publish a response (or a notification), the sheet says so explicitly and the test checks the *silence*.
- **N/A and BLOCKED are not failures**: they are recorded with their code evidence and do not gate the run.

## Related

- The **per-run** sheets of the channels→vchan migration (one file per hardware run, with findings and resolutions) are in [../plans/test-channels-migration/](../plans/test-channels-migration/).
- The test suites (pytest, the emulator, the operator console) are documented in [../development/testing.md](../development/testing.md).
- The function catalogue (the source of the catalogue IDs) is [../specifications/features.md](../specifications/features.md).
