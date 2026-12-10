# Investigation report — Periodic XenStore write-rate-limit (WRL) oscillation on Saphir

- **Investigation ID:** `wrl-periodic-cycling`
- **Workspace:** `.opencode/investigations/wrl-periodic-cycling/`
- **Status:** COMPLETED (diagnosis) — with one residual uncertainty (writer not freshly captured live; stop mechanism unconfirmed)
- **Root cause status:** **PROBABLE but not freshly confirmed** (writer attributed by elimination + prior live evidence; exact domid / node path and self-termination mechanism unconfirmed)
- **GO/NO-GO for §4 (F24-2: reboot AV DomUs dom5/dom6):** **NO-GO** as a diagnostic/mitigation step (oscillation has self-terminated; reboot adds no diagnostic value). See §8.

---

## 1. Problem statement

On the Saphir deployment, xenstored emitted a recurring, near-periodic oscillation of
write-rate-limit (WRL) state lines — alternating
`write rate limit: rate limiting restarts` (RS) and
`write rate limit: not in force recently` (NIF) — beginning ~1.5 min after a USB
unplug/replug event and persisting for ~15 h 35 min before stopping. The objective was to:

1. Attribute the XenStore writer to a specific domain and code path.
2. Establish the impact.
3. Deliver a GO/NO-GO for test step §4 (F24-2: reboot of the AV DomUs dom5/dom6).

Constraints: read-only on product code; no domain restarts; no XenStore mutations
(read-only watches permitted); single-AV-svc stop (step 4) authorized as optional.

## 2. Environment and versions

| Item | Value |
|---|---|
| Host | Saphir, Dom0 `192.168.1.131`, `admin` via sshpass |
| Xen | 4.21.3 |
| xenstored | PID 3695, booted 2026-12-08 12:34 (the per-domain "is affected" flag has never reset since) |
| safecor | 2.0-r4 |
| DomUs in scope | dom2, dom5 (clamav), dom6 (eset), dom7; dom3/dom4 destroyed |
| dom5/dom6 topology | 5 vbd each, **no vif (no network)** → PV console is the only guest access path |
| USB | PCI-passthrough (xHCI `0000:00:14.0`) to **dom7**; Dom0 XenStore cannot reflect USB plug state |
| Clocks | Dom0 clock stable this session; **guest clock = Dom0 + 4 min** |

## 3. Confirmed facts

1. **Oscillation timeline.** First WRL line `2026-12-08 21:39:28` (NIF), i.e. ~1.5 min
   after the USB replug at `21:37:50` (unplug `21:37:34`). **266 WRL lines** through
   `2026-12-09 13:14:27` (last line = RS). One ~67 min internal gap (08:02→09:09).
   RS→NIF intervals 122 s … 250 s+ (= episode duration + 120 s WRL window).
   `logs/EXP-001-dom0-wrl-current.txt`.
2. **Oscillation has stopped and is stable.** WRL count **frozen at 266**, verified at
   13:14:27, 14:30:15 and 14:32:43 UTC — **silent ≥78 min** with no new line.
3. **Writer constrained to dom5 (clamav) or dom6 (eset).** The per-domain "is affected"
   flag (never resets; xenstored PID 3695) appeared **only** on dom5 and dom6. dom2 and
   dom7 never emitted "is affected"; dom3/dom4 destroyed. dom5/dom6 each have a
   one-time boot-burst of WRL lines.
4. **No XenStore writer in the product repo (h1 F4 + EXP-002).** All product
   `XenStore.write()` call sites are on **Dom0** (WRL-exempt). The safecor lib has a
   single write site (`_xenstore.py:205`) with **no production caller reachable from a
   DomU**; the direct-mount manager (`_direct_mount_manager.py`) is **read/watch only**.
   There is **no AV product code in this repo**. → the safecor library is **not** the
   writer (H-A rejected).
5. **h1 prior-investigation live evidence (reference only).** h1 captured a live
   dom6 (eset) failure loop: **841** `direct-mount-sftp-channel` token lines with a
   give-up cadence; H1-A (WRL exhaustion) CONFIRMED; H1-C (writer on affected DomUs =
   guest **kernel xenbus** only) CONFIRMED; H1-D (self-sustaining loop) CONFIRMED;
   H1-E (not a regression, predates r4) CONFIRMED.
6. **Q-OPEN-1 RESOLVED (source-verified, Xen 4.21).** Read-only transaction commits
   **are** debited under contention: `wrl_apply_debit_trans_commit` (domain.c L383–389)
   debits when `wrl_ntransactions > 1` with no check that the transaction contained
   writes; called at transaction.c L549 on every commit path. → the **r4
   rebuild/resync loop is a confirmed self-debiter amplifier** (each rebuild = fresh
   `xs()` + resync = read-only txn commits that debit while Dom0 txns are active).
7. **v3 read-only XStore watch logger (this investigation).** Deployed on Dom0 (UNIX
   socket, WRL-exempt; ls/read/watch only), full-tree walk = **1529 nodes**, PID 3344,
   started 2026-12-09 14:05:44 UTC, 3600 s lifetime. Result: the 1532-line log is
   entirely the initial registration burst; **0 real mutations from 14:05:44 → 14:32:43
   (≥27 min)**. This **corroborates** the oscillation stop (no domain is writing to
   XenStore). Caveat: the logger started *after* the oscillation stopped, so it did not
   capture a mid-oscillation write. `wrl-watch3.py`, `/tmp/wrl-watch3.log`.
8. **dom5/dom6 have no network** (no `/local/domain/{5,6}/vif/`), so the PV console is
   the only guest access path; SSH to the guests is impossible.

## 4. Hypotheses and final status

| ID | Hypothesis | Status | Basis |
|---|---|---|---|
| H-A | safecor lib writes XS nodes from a DomU | **REJECTED** | EXP-002 + h1 F4: no production DomU-reachable XS writer; DMM read/watch only |
| H-B | AV product code in dom5/dom6 writes XS nodes (via kernel xenbus) faster than the per-domain WRL refill | **CONFIRMED (attribution)** | Per-domain "is affected" only on dom5/dom6; h1 live dom6 eset loop + direct-mount token; h1 H1-C; F4; no other candidate domid. *Caveat: attributed by elimination + prior live evidence, not a fresh live capture in this run* |
| H-C | Kernel xenbus writes are a one-shot reaction to the 21:37:50 USB replug | **REJECTED (as sustained cause)** | Oscillation persisted 15 h 35 m after the replug → self-sustaining, not a one-shot replug reaction. Replug is at most a *trigger* |
| H-S | Oscillation self-terminated at 13:14:27 because the guest-side AV monitoring loop reached its give-up condition / scan stopped | **INCONCLUSIVE** | The *stop* is a confirmed fact (WRL frozen, v3 zero events); the *mechanism* is unconfirmed — guest logs unreadable (PV console blocked by GUI flood) |

## 5. Significant experiments and results

| EXP | What | Result |
|---|---|---|
| EXP-001 | Read current Dom0 WRL stream (`/var/log/messages`) | 266 lines through 13:14:27 (Dec 9); frozen since. `logs/EXP-001-*.txt` |
| EXP-002 | Local code review of safecor lib XS write sites + AV scan loops | No production DomU-reachable XS writer; DMM read/watch only; no AV code in repo. `logs/EXP-002-*.txt` |
| Step 5 v1 | Root-only XStore watch | REJECTED — 0 events (insufficient walk) |
| Step 5 v2 | Watch with `walk()` double-slash bug | REJECTED — nodes=1 (bug). Killed |
| Step 5 v3 | Full-tree walk (1529 nodes) watch logger | **CONFIRMED working** — 0 real events ≥27 min, corroborating the stop. `wrl-watch3.py` |
| Q-OPEN-1 | Source-verify whether read-only txn commits debit under contention (Xen 4.21 stable) | **RESOLVED** — yes, they do (domain.c L383–389, transaction.c L549) → r4 rebuild/resync is a self-debiter amplifier |
| dom6 console (h1) | Live console capture during active loop | 841 `direct-mount-sftp-channel` token lines, give-up cadence (reference evidence) |
| dom6 console (this run) | Retry to read guest `/var/log/messages` give-up/loop lines | **Inconclusive** — PV console flooded with binary GUI dump; commands echo but guest command output not captured |

## 6. Root cause (with supporting evidence)

**Root cause status: PROBABLE but not freshly confirmed.**

Causal chain:

1. **AV product code running inside dom5 (clamav) and/or dom6 (eset)** — the AV
   scanner / direct-mount channel-monitoring loop — **periodically writes XenStore
   nodes through the guest kernel xenbus**. *(H-B; supported by per-domain "is
   affected" on dom5/dom6 only, h1 live dom6 eset loop, h1 H1-C kernel-xenbus writer,
   and the absence of any product-repo writer.)*
2. That write rate **exceeds the per-domain WRL refill** (`200 / wrl_ndomains`
   writes/s, burst 10, cost 1.0 per non-read mutation), depleting the domain's WRL
   credit. *(WRL semantics — h1; do not re-derive.)*
3. When credit drops **below 0**, xenstored **ignores the domain's entire XS ring for
   120 s** → `rate limiting restarts`; when credit recovers to ≥0 → `not in force
   recently`. The loop repeats → the **RS/NIF oscillation**. *(Confirmed mechanism;
   matches the observed RS→NIF intervals of episode+120 s.)*
4. The **r4 rebuild/resync loop amplifies** depletion by debiting read-only txn
   commits under contention (Q-OPEN-1, source-verified) — a library-level aggravator.
5. The loop began ~1.5 min after the `21:37:50` USB replug, **self-sustained for
   15 h 35 min**, and **self-terminated at 2026-12-09 13:14:27**. *(Trigger
   correlation confirmed; self-termination mechanism unconfirmed — see §7.)*

**What is confirmed:** the oscillation is a WRL-credit-depletion loop driven by a
fast XenStore writer on the AV DomUs; Dom0 and the safecor library are not the writer;
the r4 rebuild/resync loop is a confirmed amplifier; the oscillation has stopped.

**What is NOT confirmed (fresh):** the exact domid (dom5 vs dom6 vs both), the exact
XenStore node path(s) written, and the exact stop mechanism — because the read-only
watch logger started after the oscillation stopped and the PV console is unreadable.

## 7. Remaining uncertainties and limitations

1. **Writer not freshly captured live.** The v3 watch logger started at 14:05:44,
   after the oscillation stopped at 13:14:27, so it captured zero writer mutations.
   Attribution rests on elimination + h1's live dom6 evidence, not a fresh capture in
   this run.
2. **Stop mechanism unconfirmed (H-S).** The stop is a confirmed fact, but I could not
   read dom5/dom6 guest logs (PV console blocked by the binary GUI flood) to determine
   whether the loop stopped via a permanent give-up, a scan completion, or another
   reason — i.e. **whether it will resume** is unknown.
3. **Exact writer identity (dom5 vs dom6 vs both)** and the **exact node path(s)** are
   unresolved.
4. **PV console readability is a tooling limitation.** dom5/dom6 run a GUI whose output
   floods the console; command output could not be reliably captured. This blocks
   guest-side confirmation.

## 8. GO/NO-GO for §4 (F24-2: reboot of AV DomUs dom5/dom6)

**Recommendation: NO-GO as a diagnostic/mitigation step.**

Rationale (one line each):
- The oscillation has **self-terminated** (13:14:27; silent ≥78 min; v3 confirms zero
  XS writes ≥27 min) — a reboot cannot demonstrate a before/after on an already-stopped
  phenomenon, so it adds **no diagnostic value** for attribution or mitigation.
- The writer is **already attributed** (dom5/dom6 AV product code) by elimination +
  h1 live evidence; a reboot does not improve attribution.
- Rebooting dom5/dom6 is **disruptive** (restarts AV scanning and any direct-mount
  sessions) and carries risk **without a clear benefit**, given the oscillation is
  already stopped.

**Conditional / operational note (not a diagnostic GO):** if the objective is to leave
the AV DomUs in a clean/healthy state (because the self-termination may have been a
"give-up" leaving stale channel state, or the loop may resume when the AV scanner
restarts), a **targeted restart of the single AV scanner service** is the lower-risk
action versus a full DomU reboot. Decide after confirming the stop mechanism.

## 9. Recommended next actions

1. **Deploy a *persistent* read-only XStore watch logger** (the v3 logger's 3600 s
   lifetime expired ~15:05 UTC). This is the single most valuable missing piece: on the
   next episode it will capture the **actual writer node path live**, upgrading H-B from
   "probable" to "confirmed." Keep it WRL-safe (Dom0 UNIX socket, ls/read/watch only).
2. **Capture dom5/dom6 guest `/var/log/messages`** for the give-up/loop lines to confirm
   the stop mechanism and whether the loop will resume. Requires a working PV-console
   capture (filter the binary GUI flood) or a text-console-only guest config.
3. **Library fix (separate task, not this investigation):** address the **Q-OPEN-1
   self-debiter amplifier** — r4's rebuild/resync loop should avoid read-only txn
   commits that debit under contention (or give AV DomUs adequate WRL headroom).
4. **Prevent recurrence:** increase per-domain WRL credit/refill for AV DomUs, or make
   their XenStore writes batched/throttled, so the AV scan loop cannot deplete credit.

## 10. Artifact references

| Artifact | Reference |
|---|---|
| WRL stream (266 lines through 13:14:27) | `.opencode/investigations/wrl-periodic-cycling/logs/EXP-001-dom0-wrl-current.txt` |
| Code-review notes (no DomU XS writer) | `.opencode/investigations/wrl-periodic-cycling/logs/EXP-002-code-review-notes.txt` |
| v3 watch logger source | `.opencode/investigations/wrl-periodic-cycling/wrl-watch3.py` |
| v3 watch logger output (remote) | `/tmp/wrl-watch3.log` (1532 lines; all initial burst; 0 real events) |
| Objective / plan | `.opencode/investigations/wrl-periodic-cycling/objective.md`, `plan.md` |
| WRL source evidence (Xen 4.21, A–L) | `.opencode/investigations/h1-xenstore-storm/logs/xen-4.21-wrl-evidence.txt` |
| h1 live dom6 failure loop (841 token lines) | `.opencode/investigations/h1-xenstore-storm/logs/EXP-002-eset-console-window.txt` |
| h1 conclusions / findings | `.opencode/investigations/h1-xenstore-storm/report.md`, `findings.md` |
| safecor lib XS write site + monitor/rebuild/suspend | `python/lib/src/safecor/_xenstore.py` (write L205; loop L280–520) |
| direct-mount channel watch token | `python/lib/src/safecor/_direct_mount_manager.py` L85 (`CHANNEL_WATCH_TOKEN`), L640 |
