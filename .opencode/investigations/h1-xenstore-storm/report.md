# H1 — Final report: XenStore WRL storm and av-DomU guest hang

**Run**: 25 (issue #280, round 2) — Saphir appliance, Dec 8 2026.
**Mode**: local only (code audit + collected logs); no appliance action.
**Status**: FINAL — run-sheet §3 may resume.

Workspace: `hypotheses.md` (H1-A…H1-E), `findings.md` (F1–F7), `logs/`
(verbatim evidence). Tester raw results:
`.opencode/memory/tester/results/run-25.md` §11–§14.

## 1. Objective and scope

Root-cause the XenStore write-rate-limit (WRL) storm observed in Dom0
`/var/log/messages` on Dec 8 13:20:47–14:11:21, the guest hang of dom3
(saphir-av-clamav) / dom4 (saphir-av-eset), and the ongoing userspace
failure loop on the restarted dom5/dom6; and decide whether the storm is a
regression introduced by the D1 fix `cc1671a` (safecor-lib 2.0-r4).

## 2. Conclusions

1. **Root cause = Xen 4.21 Write Rate Limit exhaustion** (H1-A, CONFIRMED).
   When a non-privileged domain's WRL credit < 0, xenstored reads NOTHING
   from that domain's grant ring — userspace XenStore clients AND the guest
   kernel xenbus share the ring. The guest stops executing (H1-B: console
   input echoed, no output, zero hung-task/D-state lines) and watch events
   on the domain are dropped after buffer timeout. `findings.md` F1
   (semantics, source-verified), F2 (timeline), F5 (hang signature).

2. **Writer identity** (H1-C, PARTIALLY CONFIRMED). Every `XenStore.write()`
   call site in product code is on Dom0 (privileged, WRL-exempt); no DomU
   product code mutates XenStore nodes. The only debitable writer on the
   affected DomUs is the GUEST KERNEL xenbus (blk/vconsole/platform
   renegotiation), and only under contention: a direct write is debited only
   while at least one transaction is active anywhere (exempt Dom0
   transactions included). The exact burst at 13:20:49 is unobserved
   (Q-OPEN-2).

3. **The failure loop is self-sustaining** (H1-D, CONFIRMED). Ring stall →
   userspace clients die (EINVAL 22 / EBADF 9) → monitor rebuild/resync or
   30 s suspend → channel watches dropped → vchan-sftp/sshfs session breaks
   → remount cycles → fresh kernel xenbus activity while Dom0 transactions
   run → credit < 0 again. Live-verified on dom6 (EXP-002): 3 deaths/60 s,
   ~70 give-ups in 36 min, data plane intact.

4. **Regression verdict: NOT A REGRESSION** (H1-E, CONFIRMED, with nuance).
   The same WRL pattern predates r4 (Dec 6 22:42, Dec 7 20:30, same
   dom3/dom4 pair). The D1 diff `cc1671a` touches only dead-handle
   classification/recovery/rebuild; the storm sits in the `__sync_watches`
   re-attach dispatch and in Xen itself.
   **NUANCE (tracked)**: r4 changes the userspace failure mode from r3's
   silent "giving up" to an ACTIVE rebuild/resync loop (read-only
   transactions + connection churn per rebuild). The loop can AMPLIFY and
   SUSTAIN a pre-existing WRL storm; if Q-OPEN-1 establishes that read-only
   commits are debited under contention, it becomes a secondary amplifier
   worth fixing — independent of the regression verdict.

## 3. Open questions (resolve in §3, on appliance)

- **Q-OPEN-1** — Does Xen 4.21 debit READ-ONLY transaction commits under
  contention? Evidence: `wrl_apply_debit_trans_commit` (domain.c L383-389)
  debits when `wrl_ntransactions > 1` at commit; whether an empty commit is
  excluded is not visible in the collected excerpts (transaction.c fetch
  404 on the mirrors tried). Resolve from a working source mirror or by
  appliance tracing (`xs debug`). Decides whether the r4 rebuild loop is a
  self-debiter (amplifier) or mere traffic churn.
- **Q-OPEN-2** — The exact first write burst that pushed dom3/dom4 negative
  at ~13:20:49 (≈84 s after the t1 replug at 13:19:23). Working hypothesis
  (unobserved): USB rescan → sys-usb mdev hook killed server-side sftp
  sessions → Dom0 channel recreation (exempt) → av-DomU remount cycles →
  kernel xenbus burst while Dom0 transactions were active.
- **Q-OPEN-3** (minor) — `wrl_ndomains` (replenishment divisor) drift under
  connection churn; evidence (L204-218) shows new/destroy paired, so drift
  expected bounded.

## 4. Remediation options (nothing implemented in this investigation)

1. **Operational (sufficient today)**: storms are transient; a forced
   domain restart breaks the loop (demonstrated §14). Keep the run-23/24
   restart convention; treat guest `/var/log/messages` give-up /
   "suspending the monitor" lines and Dom0 WRL lines as the early-warning
   signal.
2. **Code candidates (evaluate after §3, need human validation)**:
   - bound the `__sync_watches` rebuild loop: backoff on the
     rebuild/resync path instead of re-attach on every 1 s worker wake
     (`_direct_mount_manager.py` L640-678 discards/recreates the monitor
     instance when the parent node vanishes);
   - if Q-OPEN-1 = "read-only commits debited": avoid read-only
     transactions in the rebuild path (batch reads / caching).
   - Xen-side tuning (recompiling WRL constants) is NOT recommended — the
     limit is by design.

## 5. Next step (run sheet §3, after this verdict)

Resume §3 of `docs/plans/test-channels-migration/run-25.md`: restart
sys-usb (dom1) — the real D1 dead-handle trigger — and re-evaluate sshfs/
sftp channel self-heal under r4. Capture Dom0 WRL lines around the
restart; opportunistically attempt Q-OPEN-1 (`xs debug` / read-only commit
trace) if the failure mode reappears.

## 6. References

- `hypotheses.md` — H1-A…H1-E with status and evidence.
- `findings.md` — F1–F7 with evidence file/line.
- `logs/xen-4.21-wrl-evidence.txt` — Xen 4.21 WRL source, sections A–L.
- `logs/EXP-001-dom0-messages-wrl.txt` — WRL timeline incl. pre-r4
  precedents.
- `logs/EXP-002-eset-console-window.txt` — live dom6 failure loop.
- `.opencode/memory/tester/results/run-25.md` — §11–§14, L1557
  (hung-guest signature).
- D1 diff `cc1671a` — `python/lib/src/safecor/_xenstore.py`.
