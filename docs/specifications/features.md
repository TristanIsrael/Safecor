# Safecor — Function Catalog

> **Status**: Draft (first edition)
>
> **Last updated**: 2026-12-02
>
> **Audience**: developers and product integrators; **primary use**: the master list from
> which the functions to be emulated in the operator console are selected.
>
> **Related**: [`docs/architecture/overview.md`](../architecture/overview.md) (how the platform is built),
> [`docs/development/protocol.md`](../development/protocol.md) (the MQTT contract, with the code ↔ doc mismatch notes),
> [`docs/plans/emulator-context.md`](../plans/emulator-context.md) (emulator session).

This document is the **complete catalogue of the functions the Safecor platform exposes** to
its Domains (through the `Api` / the MQTT protocol). For each function it records what it does,
who provides it, the message shape, the key payload fields, and — for the emulator work —
whether the emulator already fakes it.

**Legend (emulator support)**:
- ✅ **faked** — the emulator answers it today (a product calling it gets a valid response).
- ⚠️ **partial** — the emulator handles it but with a gap (isolated state, no side effect, …).
- ❌ **missing** — the emulator does not answer it (a product calling it would hang / get nothing).
- 📄 **documented, not implemented** — present in the Wiki but has **no topic/handler in the code**
  at all (a platform gap, not just an emulator one). See [protocol.md](../development/protocol.md) (the *documented, not implemented* notes).

> **Note**: several field/topic names in the Wiki differ from the code. This catalogue uses the
> **code's** names; every code↔doc mismatch is noted inline in the reference documents
> ([protocol.md](../development/protocol.md), [topology.md](topology.md)).

**Message shapes** (see [protocol.md](../development/protocol.md)): *req/resp* = a `<topic>/request` answered by a
`<topic>/response`; *notif* = an asynchronous event published on a bare topic (one exception: **component
state notifications** use a dedicated **retained** topic with a `/state` suffix — see
[Discover the components of the system](../development/protocol.md#discover-the-components-of-the-system));
*cmd* = a request with a workflow side effect.

---

## 1. Storage & disks (provided by `sys-usb`)

External-disk and file operations. In the emulator these run on local directories
(`MockSysUsbController`).

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| S1 | List connected disks | `get_disks_list()` | `disks/list_disks` | req/resp | resp: `disks[]` | sys-usb | ✅ |
| S2 | Disk state (hot-plug/unplug) | `notify_disk_added/removed()` | `disks/state` | notif | `disk`, `state` (connected/disconnected/mounted/unmounted) | sys-usb | ✅ (scenario API `attach_disk`/`detach_disk`) |
| S3 | List files of a disk | `get_files_list(disk, recursive, from_dir, name_filters)` | `disks/list_files` | req/resp | req: `disk`, `recursive`, `from_dir`, `name_filters`; resp: `disk`, `files[]` | sys-usb | ✅ |
| S4 | Read a file into the repository | `read_file(disk, filepath)` | `disks/read_file` | req + notif | req: `disk`, `filepath`; notif `disks/new_file` | sys-usb | ✅ |
| S5 | Copy a file disk→disk | `copy_file(source_disk, filepath, destination_disk)` | `disks/copy_file` | req/resp | req: `disk`, `filepath`, `destination`; resp: `success`, `fingerprint` | sys-usb | ✅ |
| S6 | Create a file on a disk | `create_file(filepath, disk, contents, binary)` | `disks/create_file` | req/resp | req: `filepath`, `disk`, `data` (base64[, compressed]); resp: `success`, `fingerprint` | sys-usb | ✅ |
| S7 | Delete a file (disk) | `delete_file(filepath, disk)` | `disks/delete_file` | req + notif | req: `filepath`, `disk`; notif `disks/deleted_file` | sys-usb | ✅ |
| S8 | File fingerprint (md5) | `get_file_fingerprint(filepath, disk)` | `disks/file_fingerprint` | req/resp | req: `filepath`, `disk`; resp: `fingerprint` | sys-usb | ✅ |
| S9 | New file staged (repository) | — | `disks/new_file` | notif | `disk`, `filepath`, `source_fingerprint`, `dest_fingerprint` | sys-usb | ✅ |
| S10 | Mount an archive (ISO/VMDK/…) | `mount_file(disk, filepath)` | `disks/mount_file` | req + notif | req: `disk`, `filepath`; notif `disks/state` (mounted) | sys-usb | ✅ |
| S11 | Unmount a disk | `unmount(disk)` | `disks/unmount` | req + notif | req: `disk`; notif `disks/state` (unmounted) | sys-usb | ✅ |
| S12 | Clear sys-usb queues | `clear_sys_usb_queues()` | `sys-usb/clear-queues` | req/resp | — | sys-usb | ❌ |
| S13 | Disk capacity info | — | `disks/storage_info` | req/resp | req: `disk`; resp: `disk`, `total`, `used`, `free` | sys-usb | 📄 **documented, not implemented** |

> **📄 = documented in the Wiki but not implemented in the code** (no topic, no handler). See
> [protocol.md](../development/protocol.md). Such functions are **out of scope** for the
> emulator/console unless explicitly selected.

## 2. Repository (provided by Dom0)

The shared staging area (`__repository__`, `/usr/lib/safecor/storage` on Dom0).

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| R1 | List repository files | `get_files_list("__repository__", …)` | `disks/list_files` | req/resp | same as S3, disk = `__repository__` | Dom0 | ✅ |
| R2 | Delete a repository file | `delete_file(filepath, "__repository__")` | `disks/delete_file` | req + notif | same as S7; notif `disks/deleted_file` | Dom0 | ✅ |
| R3 | Repository file fingerprint | `get_file_fingerprint(filepath, "__repository__")` | `disks/file_fingerprint` | req/resp | same as S8 | Dom0 | ✅ (real `FileHelper` on the local repo dir) |
| R4 | Get repository mount path | `request_repository_path()` | `disks/repository_path` | req/resp | req: — ; resp: `path` | Dom0 | ✅ (returns the configured `storage_path`) |

## 3. System & workflow (provided by Dom0)

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| W1 | System information | `request_system_info()` | `system/info` | req/resp | resp: `core{version,debug_on}`, `system{os,machine{arch,cpu,memory,load},boot_time,uuid,storage}` | Dom0 | ✅ (delegates to the faked `System`) |
| W2 | Shutdown | `shutdown()` | `workflow/shutdown` | cmd/resp | resp: `state` (accepted/refused), `reason`; then `poweroff` | Dom0 | ⚠️ (records + responds accepted; no real poweroff) |
| W3 | Restart a domain | `restart_domain(domain_name, forced=False)` | `workflow/restart_domain` | cmd/resp | req: `domain_name`[, `forced`]; non-forced: the target domain responds `accepted` and self-reboots; forced: Dom0 responds `accepted` and runs `reboot-domain.sh` | Target domain (non-forced) / Dom0 (forced) | ⚠️ (records + responds accepted; no real restart) |
| W4 | GUI ready (hide splash) | `notify_gui_ready()` | `workflow/gui_ready` | notif | — ; Dom0 kills the splash (`feh`) | Dom0 | ⚠️ (responds accepted; no real splash kill) |
| W5 | Switch GUI focus | `switch_gui(domain_name)` | `gui/switch` | cmd | req: `domain`; Dom0 `XcbController` hides current + shows target | Dom0 | ⚠️ (responds accepted; no real X11 switch) |
| W6 | Monitor domains (start/stop) | — | `monitoring` | req/resp | req: `operation`, `target`, `delay`; resp: `domain`, `operation`, `accepted` | Dom0 | 📄 **documented, not implemented** |

## 4. Energy (provided by Dom0)

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| E1 | Energy state (battery/plugged) | `request_energy_state()` | `energy/state` | req/resp | req: — ; resp: `battery_level` (0-100), `plugged` (0/1) — real: from `psutil.sensors_battery` | Dom0 | ✅ (configurable `energy_level`/`plugged`; scenario API `set_energy_state`/`power_off`/`power_on`) |

## 5. Settings & languages (provided by Dom0)

The language list and default come from the topology (`product.languages`,
`product.default_language`); the current language is a runtime setting, optionally seeded from
the kernel command line.

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| L1 | List languages | `get_languages_list()` | `settings/languages/list` | req/resp | resp: `languages[]` (from topology) | Dom0 | ❌ (not subscribed by `MockDom0`) |
| L2 | Get default language | `get_default_language()` | `settings/languages/default` | req/resp | resp: `language` | Dom0 | ⚠️ (isolated `default_language`, not wired to the topology) |
| L3 | Get current language | `get_current_language()` | `settings/languages/current` | req/resp | resp: `key`, `value` | Dom0 | ❌ |
| L4 | Set current language | `set_current_language(lang)` | `settings/languages/set` | cmd/resp + notif | req: `language`; resp: `key`,`value`; notif `settings/changed` | Dom0 | ❌ |
| L5 | Setting changed | — | `settings/changed` | notif | `key`, `value` | Dom0 | ❌ |

## 6. Component discovery (provided by Dom0 + sys-usb)

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| C1 | Discover components | `discover_components()` | `discover/components` + `components/<id>/state` (retained) | req/resp | resp: `components[]` of `{id, domain_name, label, type, state, version?, description?}` | Dom0 + sys-usb | ✅ (both mocks respond) |
| C2 | Publish own components | `publish_components(components)` | `discover/components` + `components/<id>/state` (retained) | resp | product publishes its own component states | (product) | n/a (product side) |

The `SysUsbController` (sys-usb) publishes, besides the disk and input
controllers, the **`safecor_direct_mount`** component: the state of the SFTP
channels of the direct USB mount. It is the **single synchronization point**
of the direct USB mount (NFR-3): the business DomUs react to its
notification (`READY` ⇒ mount `/media/usb`, `OFF` ⇒ unmount) instead of
polling.

## 7. Logging (provided by the `Logger`, published by Dom0 / DomUs)

`Api().debug/info/warn/error/critical` write to the local log file **and** publish on the
`system/events/*` topics. A product can therefore observe the platform log over MQTT.

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| G1 | Log message | `debug/info/warn/error/critical(message, module)` | `events/{debug,info,warning,error}` | notif | `level`, `message`, `module`, timestamp | Logger (any domain) | ✅ (real `Logger` runs; the platform-log journal will capture these) |
| G2 | Set log level | (request) | `events/set_loglevel` | req/resp | req: `level` | Dom0 | ⚠️ |
| G3 | Save log to a disk | (request) | `events/save_log` | req/resp | req: `disk`, `filename` | Dom0 | ⚠️ |

## 8. Debugging & benchmark (provided by Dom0 / sys-usb)

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| D1 | Ping a domain | `ping(target_domain, data)` | `debugging/ping/<target>` | req/resp | req: `id`, `source`, `data`, `sent_at`; resp echoes them | Dom0 / sys-usb / DomU | ✅ (Dom0 + sys-usb + product respond; `Emulator.ping` round-trip) |
| D2 | Keepalive ping | — | `misc/ping` | req/resp | — | Dom0 | ⚠️ |
| D3 | I/O / inputs benchmark | (request) | `misc/benchmark` | req/resp | req: `module` (`inputs`/`files`) | sys-usb | ❌ (handler present, no-op) |

## 9. Input (provided by the input daemon)

| # | Function | Source | Direction | Notes | Emulator |
|---|----------|--------|-----------|-------|----------|
| I1 | Keyboard / mouse events | `InputsDaemon` reads XenBus input events | into the focused GUI domain | The emulator's `FakeInputDevice` produces XenBus wire-format events | ✅ (scenario API `inject_key`/`mouse_click`/…; GUI-driven injection optional) |

## 10. Topology & environment (provided by OS + the topology file)

Not MQTT functions — these are read from the OS / `topology.json` and shape the system. They
are the **inputs** the operator console will let a human define.

| # | Function | Real source | Notes | Emulator |
|---|----------|-------------|-------|----------|
| T1 | Product topology | `/etc/safecor/topology.json` → `System.get_topology()` | product name, languages, default language, screen, USB, PCI, business domains, hardware configurations | ✅ (served at that path + parsed → `Environment`) |
| T2 | System UUID | sysfs `product_uuid` | identity | ✅ (fake `open`) |
| T3 | Screen size / rotation | xenstore `screen_size`/`screen_rotation` + fb0 | display geometry | ✅ (in-memory xenstore stub + fake `open`) |
| T4 | CPU count / affinity | libvirt | compute | ✅ (fake `LibvirtHelper`, hard-coded domains) |
| T5 | Memory / freq / load | `psutil` | resources | ✅ (fake `psutil`) |
| T6 | Boot time / uptime | `psutil.boot_time` | elapsed | ✅ (fake `psutil`) |

## 10a. Topology query (provided by Dom0)

Runtime topology access over MQTT, used by DomUs to discover their own configuration
(e.g., whether they have a `direct_mount` entry).

| # | Function | API method | Topic | Shape | Key payload fields | Provided by | Emulator |
|---|----------|-----------|-------|-------|--------------------|-------------|----------|
| TP1 | Get my config | `request_my_config()` | `system/topology/my_config` | req/resp | req: —; resp: `product_name`, `use_usb`, `repository_disabled`, `domains[]` (name, domain_type, direct_mount), `screen{}`, `languages[]`, `default_language`, `pci_blacklist[]` | Dom0 | ❌ |

**System library methods** (not MQTT, used by DomU applications and `DirectMountManager`):

| # | Method | Notes |
|---|--------|-------|
| TP2 | `System.get_current_domid()` | Returns the current domain's Xen domid (cached, non-blocking) |
| TP3 | `XenStore().read("system", "domids/<name>")` | Single non-blocking xenstore read for another domain's domid (the Dom0 domid cache, ADR 0006) |
| TP4 | `System.is_usb_mountpoint_ready()` | True if `/media/usb` is mounted (non-blocking) |
| TP5 | `System.on_usb_mountpoint_ready(callback)` | Event-driven notification when the mount becomes ready |

## 11. Non-functional requirements (API)

| # | NFR | Scope | Rationale |
|---|-----|-------|-----------|
| NFR-1 | Functions called from MQTT callbacks must be **non-blocking**. | All `safecor` library API methods invoked in the MQTT event loop (callbacks, message handlers). | A blocking call (sleep, polling, I/O with timeout) in a callback stalls all other message processing. Long-running or retry logic must be delegated to the caller (e.g., a dedicated thread/task like `DirectMountManager`). |
| NFR-2 | Functions called from MQTT callbacks must have **error handling** (no unhandled exceptions). | All `safecor` library API methods invoked in the MQTT event loop. | An unhandled exception in a callback can crash the MQTT handler or leave the system in an inconsistent state. All public API methods must catch and log exceptions, returning a safe default or raising a typed error. |
| NFR-3 | **Synchronization by messages, not by polling.** Cross-component and cross-domain readiness is established **only** through the **messages and notifications of the MQTT bus** (component states published on the retained per-component topics `system/components/<component_id>/state`, plus the legacy `system/discover/components` during the migration window; events). **Polling and retry loops are forbidden** to establish the readiness of a remote component. | All components that establish the readiness of a remote component over the bus. | A component **publishes its state**, the consumers **react to the notification**. A **one-shot** request/response (e.g. `my_config`, `discover_components`) is allowed to fetch the current state at subscribe time: the requester issues the query **once at subscribe/startup, caches the response for the process lifetime and never queries again once the answer is known** (a still-unknown answer is re-queried once per supervisor tick until it is known — a bounded retry, not a periodic query; the former 5 s periodic `my_config` query is gone). A **timeout is "unknown", never "no domains"**: the unknown and the genuinely-empty answers must not be conflated. Scope: NFR-3 concerns *cross-domain readiness over the bus*; local state checks (e.g. `System.is_usb_mountpoint_ready()` reading `/proc/mounts`) are out of scope. |
| NFR-4 | **All xenstore I/O in Python code must go through the `XenStore` class.** No Python script (library code or packaged script) may spawn the `xenstore-read`/`xenstore-write`/`xenstore-ls`/`xenstore-chmod` CLI tools as subprocesses, nor open the `/dev/xen/xenbus` device directly. **Scope: Python code only** — shell scripts (initd, domain start scripts, hardening scripts, and the generated sshfs client script) may still use the `xenstore-*` CLI: shell cannot use a Python class, and their accesses are a fixed, auditable set of one-shot reads/writes (design rule #10 — keep that set small and stable) — converting them is out of scope. | All Python code that reads or writes xenstore (`safecor` library, packaged `.py` scripts). | A single code path (`XenStore`) = one place to fix bugs and one place to test; no subprocess spawning (latency, fragile parsing of CLI error strings); no `doas` escalation is needed (the class runs as the service user, with access granted by `set-xenstore-permissions.sh` — ADR 0006); and it unlocks watch-based event-driven consumers (`XenStore.monitor()`) instead of polling. |

---

## 11. Summary — what the emulator covers today

| Area | Faked ✅ | Partial ⚠️ | Missing ❌ | Doc'd not impl. 📄 |
|------|----------|-----------|-----------|--------------------|
| Storage & disks (sys-usb) | S1-S11 | — | S12 (clear-queues) | S13 (storage_info) |
| Repository (Dom0) | R1-R4 | — | — | — |
| System & workflow (Dom0) | W1 | W2, W3, W4, W5 | — | W6 (monitoring) |
| Energy (Dom0) | E1 | — | — | — |
| Settings & languages (Dom0) | — | L2 (default) | L1, L3, L4, L5 | — |
| Component discovery | C1 | — | — | — |
| Logging | G1 | G2, G3 | — | — |
| Debugging & benchmark | D1 | D2 | D3 (benchmark) | — |
| Input | I1 | — | — | — |
| Topology & environment | T1-T6 | — | — | — |
| Topology query (Dom0) | — | — | TP1 (my_config) | — |

> **Language settings caveat**: the whole L-group is at risk because of the code bug documented
> in [protocol.md](../development/protocol.md) (issue #217) — the language **list** request is
> never processed by the Dom0 handler, so `L1` (and the language combo in the console) cannot be
> validated end-to-end until that is fixed.

**Core gaps to close for the operator console** (driven by the topology decision, see
`plans/emulator-plan.md` Phase 0): **T1** (serve + parse `topology.json`) is now done (Phase 0).
Still open: the **business domains** in T4 (reflected in the fake `LibvirtHelper`), and **L1-L5**
(languages wired to the topology, **gated by B1/#217**). The W2/W4/W5 workflow fakes were added
(Phase 1) — they respond `accepted` but have **no real side effect** (no poweroff / splash kill /
X11 switch), hence ⚠️ rather than ✅. The remaining ❌ items (S12 clear-queues, D3 benchmark) are
**optional**. The 📄 items (S13, W6) are platform gaps and are out of scope unless explicitly
selected.
