# Current State

Concise snapshot of the current project state, maintained by the Memory
Manager. Kept short: ongoing work, active issues, recent validated changes.
History goes to `SESSIONS/`, not here.

## Ongoing work

- (none recorded yet)

## Active issues

- (none recorded yet)

## Saphir appliance state (as of 2026-12-09)

- xenstored WRL silent since 2026-12-09 15:18:37 UTC.
- Domids: Dom0=0, saphir-gui=2, sys-usb=7, clamav=8, eset=9.
- safecor-lib 2.0-r4 deployed (Dom0 + DomUs).
- No persistent XS watch logger running on Dom0 (v3 logger expired 2026-12-09 ~15:05).

## Pending user decisions

1. **Lib fix — Q-OPEN-1 self-debiter amplifier**: the r4 rebuild/resync loop in
   `python/lib/src/safecor/_xenstore.py` (write site L205) debits read-only txn
   commits under contention, amplifying WRL events. Fix to be planned as a separate
   task (no issue created without user agreement).
2. **WRL headroom/throttling for AV DomUs**: AV product code writes to XenStore via
   kernel xenbus faster than per-domain WRL refill. Priority increased after the
   post-reboot recurrence (2026-12-09 15:16:37–15:18:37).
3. **Persistent XS watch logger on Dom0**: the `wrl-watch3.py` logger (3600 s
   lifetime) expired 2026-12-09 ~15:05; no live watcher remains. A persistent
   (no-short-timeout) variant is needed to capture the next WRL episode's writer
   node paths.
4. **Guest log capture for AV DomUs** (current domids 8 and 9): `/var/log/messages`
   to confirm the WRL stop mechanism (H-S) and whether the loop will resume.

## Recent validated changes (run 25, 2026-12-08→09)

- **D1** (XenStore dead-handle detection) FIXED — commit `cc1671a`, lib 2.0.4 /
  pkgrel 4, 2.0-r4 deployed on Saphir.
- **F24-1** (sys-usb restart, early-remount race) PASS.
- **F24-2** (DomU reboot, monitor re-armed, T4 input supervised) PASS.
- **F24-3** (disk-level self-heal, #280 path) PARTIAL PASS — recovery ≤16 s
  confirmed via MQTT; sole gap: probe traces not verifiable (hardware observability
  limit, not a product defect).
- **H1** (XenStore WRL storm) investigation CLÔTURÉ.
- **Q-OPEN-1** RESOLVED (Xen 4.21 source): read-only txn commits ARE debited under
  contention.
- See `SESSIONS/run-25.md` for the full session record.
