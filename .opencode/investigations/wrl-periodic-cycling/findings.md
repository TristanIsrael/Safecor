# FINDINGS — wrl-periodic-cycling

Concise, verified observations and conclusions. Full detail and evidence in `report.md`.

## F1 — Oscillation timeline (CONFIRMED)
- WRL lines began `2026-12-08 21:39:28` (~1.5 min after USB replug `21:37:50`), ran
  **266 lines** through `2026-12-09 13:14:27`, then **stopped**.
- Alternating `rate limiting restarts` (RS) / `not in force recently` (NIF); RS→NIF
  intervals 122 s … 250 s+ (episode + 120 s WRL window). One ~67 min internal gap.
- `logs/EXP-001-dom0-wrl-current.txt`, `logs/EXP-001b-wrl-refresh-0920.txt`.

## F2 — Oscillation self-terminated and is stable (CONFIRMED)
- WRL count **frozen at 266**; verified 13:14:27, 14:30:15, 14:32:43 UTC. **Silent ≥78 min.**
- Last line is an RS (`13:14:27`), i.e. the final observed transition was into rate-limiting.

## F3 — Writer constrained to dom5 (clamav) / dom6 (eset) (CONFIRMED)
- The per-domain "is affected" flag (never resets; xenstored PID 3695) appeared **only**
  on dom5 and dom6. dom2/dom7 never "is affected"; dom3/dom4 destroyed.
- → the writer is one or both of the AV DomUs.

## F4 — safecor lib / Dom0 is NOT the writer (CONFIRMED, H-A REJECTED)
- All product `XenStore.write()` call sites are on Dom0 (WRL-exempt) — h1 F4.
- Lib has a single write site `_xenstore.py:205` with **no DomU-reachable production
  caller**; direct-mount manager is read/watch only; **no AV product code in repo**.
- `logs/EXP-002-code-review-notes.txt`.

## F5 — Writer is AV product code in dom5/dom6 via kernel xenbus (H-B CONFIRMED as attribution)
- Combines F3 (only dom5/dom6 affected) + h1 H1-C (writer = guest kernel xenbus) +
  h1 live dom6 eset failure loop (841 `direct-mount-sftp-channel` token lines) + F4
  (no repo writer). The AV scanner / direct-mount channel-monitoring loop writes XS
  faster than the per-domain WRL refill (200/wrl_ndomains).
- **Caveat:** attributed by elimination + h1 live evidence; **not a fresh live capture**
  in this run (v3 logger started after the stop).

## F6 — r4 rebuild/resync loop is a self-debiter amplifier (CONFIRMED, Q-OPEN-1 resolved)
- Source-verified (Xen 4.21 stable): read-only txn commits **are** debited under
  contention — `wrl_apply_debit_trans_commit` (domain.c L383–389) debits when
  `wrl_ntransactions > 1` with no "contained writes" check; called at transaction.c L549.
- Each r4 rebuild = fresh `xs()` + resync = read-only txn commits that debit while Dom0
  txns are active → accelerates credit depletion.

## F7 — No real XenStore writes during the observation window (CONFIRMED)
- v3 read-only watch logger (Dom0 UNIX socket, WRL-exempt; full-tree 1529 nodes;
  PID 3344, 14:05:44 UTC): **0 real mutations 14:05:44 → 14:32:43 (≥27 min)**.
- Corroborates the stop. Caveat: logger started **after** the oscillation stopped, so it
  did not capture a mid-oscillation write. `wrl-watch3.py`, remote `/tmp/wrl-watch3.log`.

## F8 — dom5/dom6 have no network; PV console is the only guest path (CONFIRMED)
- No `/local/domain/{5,6}/vif/`. Guest clock = Dom0 + 4 min.

## F9 — Guest-side confirmation BLOCKED (limitation)
- PV console unreadable in the current state: binary GUI flood and/or idle guest (no
  failure logging). Two console attempts captured only echoes / "Connection closed" —
  no guest command output. → stop mechanism (H-S) and exact domid/node path **unconfirmed**.

## F10 — GO/NO-GO for §4 (F24-2: AV DomU reboot)
- **NO-GO** as a diagnostic/mitigation step: the oscillation self-terminated; a reboot
  adds no diagnostic value and is disruptive. See report.md §8.

## Root cause status
- **PROBABLE but not freshly confirmed.** Causal chain: AV DomU (dom5/dom6) product
  code writes XS via kernel xenbus faster than WRL refill → credit < 0 → xenstored
  ignores the domain's XS ring 120 s → RS/NIF oscillation; r4 rebuild/resync amplifies
  (F6). Triggered ~after the USB replug; self-sustained 15 h 35 min; self-terminated
  13:14:27. Unconfirmed: exact domid, exact node path, stop mechanism.
