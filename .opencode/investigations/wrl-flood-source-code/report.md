# WRL flood — source-code inventory of XenStore commit sources in DomU context

Investigation: `wrl-flood-source-code` · Date: 2026-12-09 · Method: read-only static
analysis (see `objective.md`). Every claim is labelled **FAIT** / **INFÉRÉ** / **HYPOTHÈSE**.

## 1. Objective & scope

**Objective.** Identify, in the Safecor codebase, every mechanism that can generate
high-frequency XenStore **read-only transaction commits** from a DomU, and root-cause the
Xen 4.21 WRL (Write Rate Limit) storm observed on Saphir (dom6).

**Scope.**
- `python/lib/src/safecor/` — the core library (all XenStore touch points).
- `setup/packages/safecor/*/` — packaging scripts (APKBUILDs, `.initd`, shell/Python
  helpers), classified Dom0 vs DomU.

**Out of scope / reused evidence (not re-verified).** WRL semantics and live dom6 evidence
from `.opencode/investigations/h1-xenstore-storm/`; channel-migration validation from
`docs/plans/test-channels-migration/` (run-21, run-25, finalization-plan).

**Method.** Line-by-line inventory of every `XenStore` usage in the lib; classification of
every `xenstore-*` CLI call in the packages; `git log -S` recency check on each at-risk
mechanism. Read-only: no code change, no commit, no issue, no push.

## 2. WRL semantics

Source: `.opencode/investigations/h1-xenstore-storm/logs/xen-4.21-wrl-evidence.txt` (FAIT).

| Rule | Value |
|---|---|
| Per-domain replenish | 200 / `wrl_ndomains` writes/s |
| Burst | 10 |
| Cost | 1.0 per mutation |
| Direct non-read mutation | charged **only while `wrl_ntransactions > 0`** (F1) |
| **Every txn commit, incl. read-only** | charged **while `wrl_ntransactions > 1`** (F3, Q-OPEN-1) |
| Plain reads, watch registrations | **NOT** debited |
| Dom0 + UNIX-socket clients | **WRL-EXEMPT** |
| Global reserve | 1000 (down to −50) |
| `wrl_ntransactions` | **global** counter — any domain's active txn (incl. Dom0) counts |
| Credit < 0 | xenstored reads NOTHING from that domain's ring (userspace + kernel xenbus) until refill (observed ~120 s) |

Consequences used below:
- A DomU `read_path`/`read_children`/`read` that opens+closes a transaction is a
  **debitable commit** whenever any other transaction is active globally — effectively
  always, because Dom0 (orchestrator, xenstored clients) keeps transactions open
  (INFÉRÉ from F3 + topology).
- `xenstore-read` from a shell script is a **plain read**: no transaction, no debit (FAIT).
- All `xenstore-write` calls in `setup/packages` are Dom0 → exempt (FAIT, §4).

## 3. Inventory A — lib (`python/lib/src/safecor/`)

Only four lib files touch XenStore: `_xenstore.py` (the class), `_direct_mount_manager.py`,
`_sys_usb_controller.py`, `_system.py`. `deprecated/` contains no XS usage (FAIT).
`__init__.py` only re-exports (FAIT).

### 3.1 `_xenstore.py` — the primitive

| line | method | txn? | read/write | context | trigger | steady frequency |
|---|---|---|---|---|---|---|
| L205 | `write()` | — | **WRITE — sole write site in lib** | DomU-reachable in principle; **no DomU production caller in repo** (EXP-002, FAIT) | explicit `.write()` | none (no periodic caller) |
| L118-140 | `read()` | yes, read-only txn | read | Dom0/DomU | any `read()` call | 1 txn/call |
| L142-160 | `read_path()` | yes: `txn_start` L154, read L155, `txn_end` L156 | read | Dom0/DomU | any `read_path()` call | 1 txn/call |
| L162-184 | `read_children()` | yes: `txn_start` L176, `ls` L177, `txn_end` L178 | read | Dom0/DomU | any `read_children()` call | 1 txn/call |
| L336 | `__do_monitor()` | no (read_watch) | read | DomU (monitors) | per watch event | 1 read_watch/event (not debited) |
| L376 | `__do_monitor()` | yes, read-only txn | read | DomU | per watch event | 1 txn/event |
| L572 | `__sync_watches()` | yes, read-only txn (per token) | read | DomU | per watch (re)sync | 1 txn/token/resync |
| L636 | `__get_domain_id()` | yes, read-only txn (non-`system` names) | read | Dom0/DomU | per name resolution | 1 txn/call |
| L398-430 | `__is_dead_handle()` | no (classification only) | — | DomU | per `read_watch` failure | 0 |
| L432-485 | `__recover_dead_handle()` | triggers rebuild; 3 deaths/60 s → 30 s suspend | — | DomU | dead handle (EBADF/EINVAL or `xs.Error`) | 1 rebuild/death |
| L487-517 | `__rebuild()` | fresh `xapi.xs()` + `__resync_all_watches` | read | DomU | on rebuild | 1 txn per watched token |
| L519-534 | `__suspend()` | 30 s suspend, 0.5 s sleeps | — | DomU | 3 deaths / 60 s | — |
| L580-595 | `__resync_all_watches()` | 1 txn per token (via `__sync_watches`) | read | DomU | on rebuild | 1 txn/token |

Git recency (FAIT): txn-per-read primitive = `f2c0eec` 2026-04-02 (#197) — **old**;
`__recover_dead_handle` = `c12c90e` 2026-12-06 (r3) — **very recent**.

### 3.2 `_direct_mount_manager.py` — AV DomUs (root, `direct-mount.initd`)

| line | method | txn? | read/write | context | trigger | steady frequency |
|---|---|---|---|---|---|---|
| L492-518 | `__worker_loop` | — | — | DomU (AV DomUs) | wake every 1 s (L494) | 1 wake/s |
| L664 | `__ensure_channel_monitor` | yes, read-only txn (`read_path(parent)`) | read | DomU | **every worker wake** | **1 txn/s** (steady, monitor active) |
| L671 | `__ensure_channel_monitor` | yes, read-only txn (`read_children(parent)`) | read | DomU | monitor not yet active | **+1 txn/s → 2 txns/s** until active |
| L683-684 | `__ensure_channel_monitor` | new `XenStore()` + `monitor()` → `__sync_watches` | read | DomU | channel not yet monitored | 1 txn + 1 watch per (re)start |
| L691-695 | `__ensure_channel_monitor` | parent gone → discard monitor, retry next wake | — | DomU | parent node absent | 1 txn/s + connection churn |
| L697-703 | `__ensure_channel_monitor` | exception → discard monitor | — | DomU | any XS error | 1 txn/s + connection churn |
| L748-765 | `__handle_identity_change` | per watch event → snapshot | read | DomU | channel identity watch event | 5 txns/event |
| L767-787 | `__read_channel_snapshot` | **5 read-only txns** | read | DomU | per identity event | 5 txns/event |
| L808-829 | `__capture_channel_identity` | **3 read-only txns** | read | DomU | on monitor (re)start | 3 txns per (re)start |

Watch token: `direct-mount-sftp-channel` on `/local/domain/system/vchan/<own>/sftp` (or
parent if absent → sibling events fire) (FAIT).

Git recency (FAIT): `__ensure_channel_monitor` = `d50291e` 2026-12-03 (run-21 F1–F4, #275)
— **recent**.

### 3.3 `_sys_usb_controller.py` — sys-usb DomU (`svc-sys-usb-controller`)

| line | method | txn? | read/write | context | trigger | steady frequency |
|---|---|---|---|---|---|---|
| L120 | `CHANNEL_SUPERVISOR_INTERVAL = 5` | — | — | DomU | constant | 5 s tick |
| L1450-1518 | `__channel_supervisor` | loop, `sleep(5)` L1518 | — | DomU | thread | 1 tick / 5 s |
| L1520-1543 (L1539) | `__update_cached_domids` | per-domain `__read_cached_domid` | read | DomU | per tick | 1 txn per direct_mount domain / 5 s |
| L1270-1287 (L1282) | `__read_cached_domid` | **new `XenStore()` + `read("system", "domids/<name>")` = 1 read-only txn per call** | read | DomU | per domain per tick | 1 txn/domain/5 s **+ 1 new connection/domain/5 s** |
| L1289-1303 | `__wait_for_domid` | 1 s poll, 60 s timeout | read | DomU | startup / missing domid | up to **60 txns + 60 connections per domain** at startup |
| L1544-1663 | `__reconcile_channels` | stop+start on domid change → XS channel node re-write (via helper) | write (one-off) | DomU | domid change only | rare (gated by 5 s + actual change) |

Git recency (FAIT): `CHANNEL_SUPERVISOR_INTERVAL` = `51648be` 2026-11-25 (#275);
`XenStore()` per call = `ddd44c1` 2026-11-26 (#275) — both **recent**.

### 3.4 `_system.py`

| line | method | txn? | read/write | context | trigger | steady frequency |
|---|---|---|---|---|---|---|
| L133 | `get_screen_rotation` | yes, read-only txn | read | Dom0/DomU | on demand | 1 txn/call |
| L153 | `_get_screen_size` | yes, read-only txn | read | Dom0/DomU | on demand | 1 txn/call |
| L240-246 | `domain_name()` | **no** (`platform.node()`) | — | — | — | 0 |
| L1010-1020 (L1015) | `__read_own_domid` | **new `XenStore()` + `read_path("/local/domain/0/domid")` = 1 read-only txn; always `None` in DomU (node only readable from Dom0)** | read | DomU | per call (callers `[non vérifié]`) | **1 wasted txn per call** |

Git recency: `[non vérifié]`.

## 4. Inventory B — scripts (`setup/packages/safecor/*/`)

| package (pkgver/pkgrel) | script | context | XS touch | git recency |
|---|---|---|---|---|
| safecor-lib (2.0/**4**) | — (the lib itself) | Dom0 + DomU | see §3 | r4 = `cc1671a` 2026-12-08 (FAIT) |
| safecor-core | `init/orchestrator.initd` L32 | **Dom0** | `xenstore-write` screen_size | [non vérifié] |
| safecor-core | `init/orchestrator.initd` L36 → `set-xenstore-permissions.sh` | **Dom0** | `xenstore-chmod -r` | [non vérifié] |
| safecor-core | `orchestrator.py` L615 | **Dom0** | `xenstore-write` input-focus | [non vérifié] |
| safecor-core | `start-sys-usb.sh` L17 | **Dom0** | `xenstore-write` | [non vérifié] |
| safecor-core | `start-business-domain.sh` L66 / L95 | **Dom0** | `xenstore-write` | [non vérifié] |
| safecor-core | `reboot-domain.sh` L50 | **Dom0** | `xenstore-write` | [non vérifié] |
| safecor-core | `debug.initd` L27 | **Dom0** | `xenstore-write` | [non vérifié] |
| safecor-core | `write-screen-information-to-xenstore.py` L28 | **Dom0** | `xenstore-write` screen_rotation | [non vérifié] |
| safecor-domu-base | `init/direct-mount.initd` + `start-direct-mount.py` | **DomU (AV DomUs), ROOT** | via lib `DirectMountManager` (§3.2) — no CLI | [non vérifié] |
| safecor-sys-usb | `safecor-sys-usb-controller.initd` + `controller.py` | **DomU (sys-usb), `svc-sys-usb-controller`** | via lib `SysUsbController` (§3.3) — no CLI | [non vérifié] |
| safecor-sys-usb | `safecor-dm-channels.py` (root bridge) | **DomU (sys-usb), root** | `start_sftp_channel` → `vchan-socket-proxy` writes `/local/domain/system/vchan/<name>/sftp` **once per channel start** (one-off; debitable only while `wrl_ntransactions > 0`) | [non vérifié] |
| safecor-hardening | `hardening.sh` (`debug_on`) | **DomU** | `xenstore-read` only = **plain read, not a txn → NO commit source** | [non vérifié] |
| safecor-core (DomU overlay `safecor-core-init`) | — | **DomU** | chmod/mount/apk only — **no XS** | [non vérifié] |

**KEY FINDING (FAIT).** ALL `xenstore-write` calls in `setup/packages` are in
`safecor-core`, which runs in **Dom0** → **WRL-EXEMPT**. No DomU script performs a real
XenStore write. All DomU scripts use only the `xenstore-read` CLI (plain reads, not
transactions) → **no commit source in the scripts layer**.

**Security observation (FAIT).** `direct-mount.initd` runs `DirectMountManager` as **root**
(no `--user svc-*`), which contradicts the repo security rule (initd scripts must run as a
regular `svc-*` user).

## 5. Candidate table (ranked by WRL commit pressure on a DomU)

Per-domain budget: 200/`wrl_ndomains` commits/s, burst 10 (FAIT, §2).

| ID | mechanism | file:line | context | trigger | worst-case frequency vs budget | git recency | classification | confidence |
|---|---|---|---|---|---|---|---|---|
| **FS-1** | Monitor dead-handle **failure loop**: `read_watch` fails → `__is_dead_handle` → `__recover_dead_handle` → `__rebuild` (fresh `xapi.xs()` + `__resync_all_watches` = 1 txn/token) → 0.5 s backoff → retry; r4 makes rebuild **active** where r3 gave up silently | `_xenstore.py` L336 / L398-485 / L487-517 / L580-595 | DomU (AV DomUs) | dead handle (credit<0 → ring ignored → reads fail) | self-sustaining: 1 txn/token + 1 new connection **per rebuild**, every ≤0.5 s while dead; live dom6: 70 give-ups / 36 min, 841 token lines | `c12c90e` 2026-12-06 (r3), `cc1671a` 2026-12-08 (r4) | **FAIT** (loop in code + live logs); self-sustaining root cause = **INFÉRÉ** | high |
| **FS-2** | `__ensure_channel_monitor` periodic `read_path(parent)` on **every 1 s wake** | `_direct_mount_manager.py` L664 | DomU (AV DomUs, root) | worker wake | **1 txn/s** steady; **2 txns/s** while monitor not yet active (L671) — below 200/ndomains alone, but continuous and multiplied across AV DomUs | `d50291e` 2026-12-03 | **FAIT** | high |
| **FS-3** | `__read_cached_domid`: **new `XenStore()` + 1 read-only txn per direct_mount domain per 5 s tick** | `_sys_usb_controller.py` L1282 (L1539) | DomU (sys-usb) | 5 s supervisor tick | N domains → N txns / 5 s **+ N new connections / 5 s** (connection churn) | `ddd44c1` 2026-11-26; `51648be` 2026-11-25 | **FAIT** | high |
| **FS-4** | `__read_channel_snapshot` (**5 read-only txns** per identity watch event) + `__capture_channel_identity` (**3 txns** per monitor (re)start) | `_direct_mount_manager.py` L767-787, L808-829 | DomU (AV DomUs) | identity event; **each FS-1 rebuild re-captures (+3 txns)** | 5 txns/event; 3 txns per rebuild → couples with FS-1 | `d50291e` 2026-12-03 | **FAIT** (per-event cost); event rate **INFÉRÉ** | medium |
| **FS-5** | `__wait_for_domid` startup burst: 1 s poll / 60 s timeout per domain | `_sys_usb_controller.py` L1289-1303 | DomU (sys-usb) | startup / missing domid | up to **60 txns + 60 connections per domain** (1/s, not an instantaneous burst) | `ddd44c1` 2026-11-26 | **FAIT** | medium |
| **FS-6** | Per-call `XenStore()` construction → connection churn → `wrl_ndomains` pressure → per-domain budget 200/ndomains shrinks for **all** domains | `_sys_usb_controller.py` L1282; `_system.py` L1015 | DomU | every call | dilutes the budget of every domain (amplifier, not a commit source) | `ddd44c1` 2026-11-26 | **INFÉRÉ** (churn is FAIT; effect on `wrl_ndomains` inferred) | medium |
| **FS-7** | `__read_own_domid`: 1 read-only txn that **always returns `None` in DomU** (node only readable from Dom0) — pure waste | `_system.py` L1015 | DomU | per call (callers `[non vérifié]`) | 1 wasted txn per call | [non vérifié] | **FAIT** (mechanism); callers **INFÉRÉ** | low–medium |
| **FS-8** | `get_screen_rotation` / `_get_screen_size`: 1 read-only txn per call | `_system.py` L133, L153 | Dom0/DomU | on demand | 1 txn/call — low unless polled | [non vérifié] | **FAIT** (mechanism) | low |

**Excluded (FAIT).** `XenStore.write` (L205): sole real write site, **no DomU production
caller in repo** (EXP-002). `xenstore-write` in `setup/packages`: all Dom0 → exempt (§4).
`xenstore-read` CLI in DomU scripts: plain reads, not transactions (§4).

## 6. Verdict on hypothesis (a) — RÉCENCE

**CONFIRMED at the caller level (FAIT).** Every high-frequency DomU commit source was added
or modified in the **Nov 15 → Dec 8 channel-migration window** (#275):

| commit | date | what |
|---|---|---|
| `51648be` | 2026-11-25 | `CHANNEL_SUPERVISOR_INTERVAL` (5 s tick) |
| `ddd44c1` | 2026-11-26 | per-call `XenStore()` in sys-usb controller |
| `d50291e` | 2026-12-03 | `__ensure_channel_monitor` (1 s wake, read per wake) |
| `c12c90e` | 2026-12-06 | `__recover_dead_handle` (r3 — amplifier) |
| `cc1671a` | 2026-12-08 | D1 fix (r4 — makes rebuild **active**; same day as the storm) |

**NO for the primitive itself (FAIT):** the txn-per-read pattern (`read_path`/`read_children`
opening+closing a transaction) dates from `f2c0eec` 2026-04-02 (#197) — **old**. The
primitive was always there; what is new is the **high-frequency DomU callers** stacked on
top of it in December.

## 7. Verdict on hypothesis (b) — PROBLÈME DE LOGIQUE À L'ÉCRITURE

**CONFIRMED: the flood involves no real node write from a DomU (FAIT for the code
inventory; INFÉRÉ for "zero writes" on the live storm — see §8).**

- The "write" that the WRL meter debits is **not a data write**. It is **read-only
  transaction commits**: every `read_path`/`read_children`/`read` opens and closes a
  transaction, and under `wrl_ntransactions > 1` (a global counter, effectively always
  true because Dom0 keeps transactions open) those commits are debited at cost 1.0 (F3,
  Q-OPEN-1).
- The **only** true write site in the lib (`_xenstore.py` L205) has **no DomU production
  caller** in the repository (EXP-002, FAIT).
- The **only** periodic real writes in the whole product are Dom0 `xenstore-write` calls
  (§4) → WRL-exempt (FAIT).
- Therefore the flood is a **credit–debit loop of read-only commits** (FS-2/FS-3 baseline)
  **amplified by the r3/r4 monitor dead-handle rebuild/resync loop** (FS-1,
  `c12c90e`/`cc1671a`): once a domain's credit goes negative, xenstored ignores its ring,
  its XS reads fail, the monitor declares the handle dead, rebuilds (new connection +
  resync = more commits), and the cycle repeats (INFÉRÉ from code + dom6 live logs,
  consistent with the prior `h1-xenstore-storm` final verdict).

## 8. What ONLY live Saphir observation can settle

1. **The exact writer node path** — never captured live; the code inventory shows which
   commits are debitable but not which node path xenstored attributed the debits to
   (HYPOTHÈSE: none, or the read-only commit paths above).
2. **Zero real writes vs some real writes** — deploy the persistent XS watch logger
   (`wrl-watch3.py`) **without the short timeout** to record every mutation during a storm
   (HYPOTHÈSE to test).
3. **H-S: why the loop auto-stops ~2 min after an AV restart** — UNRESOLVED
   (HYPOTHÈSE: credit refill + fresh handle; not confirmed).

## 9. Conclusion & recommended next steps

**Conclusion.** In the current codebase, the WRL commit pressure on a DomU comes from
(1) the txn-per-read primitive (old, `f2c0eec`) and (2) high-frequency DomU callers added
Nov 15–Dec 8 (`d50291e`, `51648be`, `ddd44c1`), amplified by the r3/r4 dead-handle
rebuild loop (`c12c90e`, `cc1671a`). **No DomU periodic real node write exists in the
repo** — the storm is a read-only-commit flood, consistent with the user's false-positive
suspicion.

**Recommended next steps (code — to be done on a dedicated branch, per repo rules):**
1. **Implement #276** (Backlog, Phase H): adopt `monitor()` at the three domid polling
   sites → eliminates FS-3/FS-5/FS-7 steady pressure.
2. **Stop the per-wake read in `__ensure_channel_monitor`** when the monitor is already
   active (watch-driven updates instead of 1 s polling) → halves FS-2.
3. **Bound the dead-handle loop**: exponential backoff + max rebuilds before a long
   suspend (the 3/60 s → 30 s rule exists but r4 made the rebuild active — the loop
   re-arms after each suspend) → caps FS-1.
4. **Reuse one `XenStore()` connection** instead of per-call construction
   (`_sys_usb_controller` L1282, `_system` L1015) → stops FS-6 churn.
5. **Live**: deploy `wrl-watch3.py` persistently to capture the writer path (§8.1–8.2).
6. **Security**: run `direct-mount.initd` as a `svc-*` user per repo rule (§4 observation).

## 10. References

- `.opencode/investigations/h1-xenstore-storm/logs/xen-4.21-wrl-evidence.txt` — WRL semantics (F1/F2/F3, Q-OPEN-1, Dom0 exemption).
- `.opencode/investigations/h1-xenstore-storm/report.md` — prior final verdict (WRL exhaustion root cause; self-sustaining loop; D1 amplifier nuance).
- `.opencode/investigations/h1-xenstore-storm/logs/EXP-002-eset-console-window.txt` — dom6 live failure loop (841 token lines 15:21:53–15:57:37, 70 give-ups / 36 min, 210 dead-handle lines); EXP-002 sole-write-site finding.
- `docs/plans/test-channels-migration/run-21.md` — #275 XenStore integration validation; `read_dir`→`ls` fix (`dacd14e`); `/local/domain/0/domid` not readable from sys-usb.
- `docs/plans/test-channels-migration/run-25.md` — F24-1/2/3; D1 (`xs.Error` class mismatch, invisible give-up in 2.0-r3); D1 fix context.
- `docs/plans/test-channels-migration/finalization-plan.md` — issue states; #276 = Backlog Phase H.
- `python/lib/src/safecor/_xenstore.py`, `_direct_mount_manager.py`, `_sys_usb_controller.py`, `_system.py` — line numbers as cited.
- `setup/packages/safecor/*/` — APKBUILDs, `.initd` scripts, helpers (as cited in §4).
- Commits: `f2c0eec` (2026-04-02, #197), `51648be` (2026-11-25), `ddd44c1` (2026-11-26), `d50291e` (2026-12-03), `c12c90e` (2026-12-06), `cc1671a` (2026-12-08), `dacd14e` — all by Tristan Israël (FAIT).
