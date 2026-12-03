# Restart Domain — All Domains Self-Restartable

> **Status**: In progress — issue [#278](https://github.com/TristanIsrael/Safecor/issues/278) (Safecor Kanban: In progress), branch `version-2` (the ongoing v2 refactoring)
>
> **Last updated**: 2026-12-03
>
> **Trigger**: protocol review — the `restart_domain` contract only allowed
> self-restart for CORE domains (`sys-usb`); business domains were refused
> unless `forced=True`. Refined requirement: **every domain must be
> restartable on demand**, and by default each domain is in charge of its own
> restart.
>
> **Issue policy**: a **single** issue (#278) covers the whole work — it is
> part of the v2 refactoring, not a set of independent deliverables. No
> package version bumps (see §7).
>
> **References**:
> - [`docs/development/protocol.md`](../development/protocol.md) ("Restart a Domain")
> - [`docs/architecture/system-workflow.md`](../architecture/system-workflow.md) (transitions 9/10, open question #7)
> - [`docs/architecture/decisions/0006-domid-source-of-truth.md`](../architecture/decisions/0006-domid-source-of-truth.md) (contract item 3)
> - [`docs/architecture/components/messaging.md`](../architecture/components/messaging.md) (bus mirroring: every message is mirrored to every DomU local broker, topic `#`)
> - [`docs/specifications/features.md`](../specifications/features.md) (W3)

---

## 1. Problem Statement

The current contract of `system/workflow/restart_domain` (code-authoritative,
`_dom0_controller.py:248`):

| Request | Dom0 behavior |
|---|---|
| `domain_name` not in topology | `refused` ("not found") |
| `forced=True`, any domain | Dom0 reboots the domain (`reboot-domain.sh` → `xl reboot`) |
| `forced=False`, CORE | `accepted` — the domain self-restarts (bus mirroring, own-name match) |
| `forced=False`, BUSINESS | `refused` ("not self-restartable") |

The CORE/BUSINESS distinction is the wrong axis: "is a platform domain" and
"can restart itself gracefully" are two different properties. Business domains
have no restart handler at all, so a hung business domain can only be brought
back with a hard `xl reboot` (`forced=True`).

## 2. The New Contract (validated)

**Requirement**: *Tous les domaines doivent être redémarrables à la demande.
Par défaut, `forced` est à `False` et chaque domaine est en charge de son
propre redémarrage. Dom0 ne devrait pas intervenir si `forced` est à
`False`. Si `forced` est vrai, c'est Dom0 qui prend en charge le redémarrage
forcé du domaine.*

| Request | Who acts | Who responds | Response |
|---|---|---|---|
| `forced=False` (default), known domain | **The target domain** (self-restart) | **The target domain** | `{ "domain_name", "state": "accepted", "reason": "" }` published **before** the reboot, then the domain reboots |
| `forced=False`, unknown / dead domain | nobody | **nobody** — no response | The requester must treat the absence of a response as "not self-restartable right now" and escalate with `forced=True` |
| `forced=True`, known domain | **Dom0** (`reboot-domain.sh`) | **Dom0** | `accepted` / `refused` (unchanged) |
| `forced=True`, unknown domain | — | **Dom0** | `refused` ("not found", unchanged) |

**Design decisions taken**:

1. **The watcher lives in the `safecor` library + is deployed by
   `safecor-domu-base`** (a dedicated openrc service in every DomU), not in
   `Api`. Rationale: "every domain is restartable" is a platform obligation —
   it must not depend on the product instantiating `Api`, and it must survive
   a dead/crashed product process (independent process). The product keeps
   `add_restart_callback` for feedback; it may optionally subscribe to the
   request topic for a cleanup hook before the reboot.
2. **Dom0 stays completely silent on non-forced requests** (no response, no
   reboot). The target domain is the provider of the self-restart, so the
   target domain is the responder. `accepted` comes from the entity that
   actually performs the restart.
3. **The watcher ignores `forced=True` requests** — when Dom0 reboots the
   domain, the mirrored request must not trigger a racing `doas /sbin/reboot`.
4. **`sys-usb` keeps its own handler** (it does extra graceful work: stop SFTP
   channels, publish components OFF) — the generic service is disabled in
   `sys-usb` to avoid a double restart.
5. **No action needed for direct mount**: the ADR 0006 self-heal (live domid
   re-resolution, SFTP channel supervisor re-pin) plus the remount at boot
   already cover a business domain changing domid.

**Authorization** (resolves open question #7 of `system-workflow.md`): there
is no authentication on the bus — any component of any domain can trigger any
restart (requester unchecked, target matched by name). This is an accepted
design property, consistent with the rest of the protocol; it is documented
explicitly in `protocol.md`.

### Message flow

```
non-forced:  Requester ──request──▶ Dom0 bus ──mirror──▶ target domain local broker
                                                    target domain: publish accepted ──▶ bus ──▶ requester
                                                    target domain: reboot (doas /sbin/reboot)

forced:      Requester ──request──▶ Dom0 bus ──▶ Dom0: reboot-domain.sh (xl reboot)
                                        Dom0: publish accepted/refused ──▶ requester
                                        (mirrored request ignored by the target domain)
```

## 3. Design

### 3.1 `RestartMonitor` (new library module `safecor/_restart_monitor.py`)

Platform component, same style as the controllers (direct `MqttClient`, no
`Api` — the monitor is not a product API consumer):

```python
class RestartMonitor:
    def __init__(self, reboot_command: list | None = None):
        # reboot_command defaults to ["/usr/bin/doas", "/sbin/reboot"] (injectable for tests)

    def run(self) -> None:
        # signal handlers (SIGTERM/SIGINT → stop), MqttClient DomU client
        # ("restart-monitor"), subscribe RESTART_DOMAIN/request on connected,
        # block loop while running (same pattern as DirectMountManager.run)

    def stop(self) -> None: ...

    # message callback
    def __on_message(self, topic, payload):
        if topic == f"{Topics.RESTART_DOMAIN}/request":
            self.__handle_restart(payload)

    def __handle_restart(self, payload) -> None:
        domain_name = payload.get("domain_name", "")
        forced = payload.get("forced", False)
        if not domain_name or domain_name != System.domain_name():
            return                       # not our domain
        if forced:
            return                       # Dom0 owns the forced path
        # publish the response BEFORE the reboot (the reboot tears the bus down)
        self.__mqtt_client.publish(
            f"{Topics.RESTART_DOMAIN}/response",
            ResponseFactory.create_response_restart_domain(domain_name, True, ""),
        )
        Logger().warn(f"Self-restart requested for {domain_name}, rebooting")
        subprocess.run(self.__reboot_command, check=False)
```

- Domain identity: `System.domain_name()` = `platform.node()` (hostname) — the
  same mechanism the ping and direct mount use.
- `Logger()` is set up on connect (MQTT log on the bus + optional file).
- The reboot runs in the paho callback thread (same as the existing
  `SysUsbController.__handle_restart`); the process is going down anyway.

### 3.2 `Dom0Controller.__handle_restart_domain` (simplified)

- Missing `domain_name` → log error, no response (unchanged).
- `forced=True` → unchanged (`__reboot_domain`, topology check → `refused` if
  unknown).
- `forced=False` → **no response, no reboot**: log that the restart is
  delegated to the target domain and return. The CORE/BUSINESS branch is
  deleted.

### 3.3 `SysUsbController.__handle_restart` (completion)

- **Publish the `accepted` response before the graceful shutdown** (today it
  reboots silently — a contract gap the new design closes).
- **Ignore `forced=True`** (today it does not check the flag — a latent race
  with Dom0's `xl reboot`).

### 3.4 Deployment — `safecor-domu-base` (version unchanged)

Follows the existing `direct-mount` pattern of the same package:

| File | Content |
|---|---|
| `init/restart-monitor.initd` | openrc service, `start-stop-daemon --user svc-restart-monitor --exec /bin/sh -- -c 'exec /usr/bin/python3 /usr/lib/safecor/bin/start-restart-monitor.py >/dev/null 2>&1'`, `depend() { after setup-vchan }` |
| `scripts/start-restart-monitor.py` | thin launcher: `sys.path.insert(0, "/usr/lib/safecor")`, `RestartMonitor().run()` (mirrors `start-direct-mount.py`) |
| `doas-svc-restart-monitor.conf` | `permit nopass svc-restart-monitor as root cmd /sbin/reboot` → installed to `/etc/doas.d/` |
| `safecor-domu-base.post-install` | create `svc-restart-monitor` (`adduser -H -D -s /sbin/nologin -G safecor`, group membership gives access to the local broker socket `/var/run/safecor/mqtt.sock` = `safecor:660`), `rc-update add restart-monitor default` |
| `APKBUILD` | `pkgver=2.1`, `doas` added to `depends`, install the new files, recalculated `sha512sums` |

### 3.5 `safecor-sys-usb` (version unchanged)

- `post-install`: `rc-service restart-monitor stop 2>/dev/null || true` +
  `rc-update del restart-monitor 2>/dev/null || true` (the package depends on
  `safecor-domu-base`, so the service exists at install time; on a fresh
  install the commands are no-ops).
- Recalculated `sha512sums`.

### 3.6 Emulator

`MockDom0` mirrors the contract (`mock_dom0.py:95,214`):

- `forced=True` → record + `accepted` response (unchanged).
- `forced=False`, known domain → record + `accepted` response (was: CORE
  accepted / BUSINESS refused). The emulator is the whole platform, so it
  plays the target domain's role on non-forced (observationally identical:
  same topic, same payload — MQTT does not expose the publisher).
- `forced=False`, unknown domain → no response (was: refused).

Scenario API `Emulator.restart_domain(name, forced)` unchanged in signature.

### 3.7 `Api` (no functional change)

- `restart_domain(domain_name, forced=False)` — docstring updated: on
  non-forced the response comes from the target domain (no response ⇒
  unresponsive/unknown domain, escalate with `forced=True`); on forced it
  comes from Dom0.
- `add_restart_callback` — unchanged (fires on every `RESTART_DOMAIN/response`).

## 4. Edge Cases (documented in `protocol.md`)

- **Targeting Dom0**: Dom0 is not a topology domain — non-forced ⇒ no
  response; forced ⇒ `xl reboot dom0` reboots the whole system. Out of scope:
  a whole-system reboot is an operator-console action (open question #8).
- **Hung domain (kernel level)**: no response on non-forced ⇒ escalate with
  `forced=True`.
- **Concurrent/duplicate requests**: the first reboot wins; subsequent ones
  are no-ops (the system is going down).
- **Requester sees responses of other restarts**: the response topic is
  shared (no `domain_name` filter in `Api.__on_restart_domain`) — pre-existing
  property, unchanged.

## 5. Work Breakdown (single issue #278)

Branch: `version-2` (the ongoing v2 refactoring — this work joins it, no
separate branch, no version bumps).

One issue ([#278](https://github.com/TristanIsrael/Safecor/issues/278),
labels `feature`, `lib`, `emulator`, `infrastructure`) covers the whole
contract. The work is delivered as atomic commits, each linked to #278:

| # | Commit | Depends on |
|---|---|---|
| 1 | `lib`: Dom0Controller `restart_domain` contract v2 — silent on non-forced, no more BUSINESS refusal | — |
| 2 | `lib`: new `RestartMonitor` class (+ `__init__.py` export, unit tests) | — |
| 3 | `lib`: `SysUsbController.__handle_restart` — publish `accepted` before reboot, ignore `forced=True` | — |
| 4 | `packaging`: `safecor-domu-base` — `restart-monitor` service (initd, launcher, doas conf, post-install, sha512) | 2 (launcher imports the class) |
| 5 | `packaging`: `safecor-sys-usb` — disable `restart-monitor` in sys-usb (post-install, sha512) | 4 |
| 6 | `emulator`: mirror contract v2 in `MockDom0` (+ scenario path, tests) | — |
| 7 | `docs`: protocol.md, features.md (W3), system-workflow.md (transitions 9/10 + close open question #7), ADR 0006 (item 3), core-controller.md, `system-workflow.mmd` (+ render & wiki sync), `python-api.md`, `Api`/`features` docstrings | 1–6 |

## 6. Per-Commit Implementation Notes

**Commit 1 — `python/lib/src/safecor/_dom0_controller.py`**
- `__handle_restart_domain`: keep the argument check; `forced=True` branch
  unchanged (topology check + `__reboot_domain`); `forced=False` → log
  `"Non-forced restart of {name}: delegated to the target domain (self-restart)"`
  and return (no publish).
- Tests `python/lib/src/tests/test_dom0_controller.py`:
  - `test_handle_restart_domain_core_not_forced` → no response published, no reboot.
  - `test_handle_restart_domain_business_not_forced` → no response published, no reboot (was: refused).
  - forced tests unchanged; `test_handle_restart_domain_not_found` unchanged (forced path).

**Commit 2 — `python/lib/src/safecor/_restart_monitor.py` (new) + `__init__.py`**
- As designed in §3.1; export `RestartMonitor` in `safecor/__init__.py`.
- Tests `python/lib/src/tests/test_restart_monitor.py` (mock `subprocess.run`,
  inject `reboot_command`, fake broker via the existing test fixtures):
  - ignores other domain names;
  - ignores `forced=True`;
  - publishes `accepted` on the response topic then calls the reboot command;
  - no response / no reboot on missing `domain_name`;
  - `run()`/`stop()` lifecycle (signal handling, subscribe on connected).

**Commit 3 — `python/lib/src/safecor/_sys_usb_controller.py`**
- `__handle_restart`: read `forced`; if `forced` → return; publish the
  response before `__shutdown_direct_mount()` + reboot.
- Tests `test_sys_usb_controller.py`: response published before reboot;
  `forced=True` → no response, no reboot.

**Commit 4 — `setup/packages/safecor/safecor-domu-base/`**
- New files per §3.4; `APKBUILD`: **version unchanged** (part of the v2
  refactoring), `depends="openrc shadow sshfs fuse3 xen mosquitto socat doas"`,
  install lines, full `sha512sums` recalculation (every packaged file).

**Commit 5 — `setup/packages/safecor/safecor-sys-usb/`**
- `post-install` addition per §3.5; version unchanged; `sha512sums`
  recalculation.

**Commit 6 — `python/emulator/src/safecor_emulator/peers/mock_dom0.py`**
- `handle_restart_domain` + `__handle_restart_domain` per §3.6.
- Tests `python/emulator/tests/test_restart_domain.py`: business non-forced →
  `accepted` + recorded (was refused); unknown domain non-forced → no
  response; forced paths unchanged.

**Commit 7 — documentation** (after 1–6, one commit)
- `docs/development/protocol.md` — rewrite "Restart a Domain": new table,
  responder semantics, no-response ⇒ escalate, authorization note.
- `docs/specifications/features.md` — W3 row (no more ⚠️ emulator note for
  the refusal case).
- `docs/architecture/system-workflow.md` — transitions 9/10 generalized to any
  domain; open question #7 resolved (mechanism documented, authorization
  decided: any requester, name match, no bus authentication).
- `docs/architecture/decisions/0006-domid-source-of-truth.md` — contract item 3.
- `docs/architecture/components/core-controller.md` — `restart_domain` row.
- `docs/diagrams/system-workflow.mmd` — transition label
  ("domain self-restart or forced"); re-render with `mmdc` per the diagram
  sync rule and copy PNG/SVG to the wiki.
- `docs/specifications/python-api.md` + `Api.restart_domain` docstring.
- This plan's status → Done (progress table in §8).

## 7. Versioning & Packaging

**No version bumps** — this work is part of the ongoing v2 refactoring; all
packages keep their current version (the changes ship with the v2 release):

| Component | Version | Note |
|---|---|---|
| `safecor-lib` | 2.0.0 (unchanged) | new `RestartMonitor`, contract v2 |
| `safecor-domu-base` | 2.0 (unchanged) | new `restart-monitor` service |
| `safecor-sys-usb` | 2.0 (unchanged) | post-install change |
| emulator | unchanged | contract mirror |
| `safecor-core` | 2.0 (unchanged) | verify: no packaged file changed |

Every modified APK: recalculate `sha512sums` for the changed/new packaged
files before push (required even without a version bump).

## 8. Quality Gates (per AGENTS.md)

Before each commit: `ruff format` + `ruff check` on changed files, the commit's
specific tests, full non-regression `pytest`. Before push: unit tests on all
added code, coverage ≥ 85%, APKBUILD checksums. Nothing is committed or
pushed without explicit user request. All commits link to issue #278.

| Commit | Tests | Lint | Coverage | Docs | Committed |
|---|---|---|---|---|---|
| 1 | ✅ 40/40 | ✅ | — | ✅ | — |
| 2 | ✅ 13/13 | ✅ | — | — | — |
| 3 | ✅ 94/94 | ✅ | — | — | — |
| 4 | n/a (packaging) | — | — | — | — |
| 5 | n/a (packaging) | — | — | — | — |
| 6 | ✅ 6/6 + console ✅ | ✅ (pre-existing only) | — | ✅ | — |
| 7 | — | — | — | ✅ | — |
