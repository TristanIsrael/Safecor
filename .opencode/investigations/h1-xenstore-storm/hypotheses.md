# H1 — xenstored WRL storm + av-DomU guest hang

Status: FINALIZED (local, read-only). Run 25 (issue #280 r2), Saphir, Dec 8 2026.
Scope: root-cause the WRL storm (Dom0 `/var/log/messages`, Dec 8 13:20:47–14:11:21)
and the guest hang of dom3 (saphir-av-clamav) / dom4 (saphir-av-eset); decide
whether the storm is a regression introduced by D1 fix `cc1671a` (lib 2.0-r4).

## Hypotheses

### H1-A — Storm mechanism = Xen 4.21 Write Rate Limit (CONFIRMED)
When a non-privileged domain's WRL credit < 0, xenstored stops reading ANY
request from that domain's grant-table ring (userspace xenstore clients AND
kernel xenbus share the same per-domain ring) until credit recovers
(`domain_can_read`, domain.c L485-501; poll timeout = recovery time,
`wrl_check_timeout`). Buffered watch events for a stalled domain are DROPPED
after timeout (core.c `check_event_timeout`).
Credit model (domain.c): replenish = 200/wrl_ndomains writes/s per domain;
per-domain burst 10; global reserve 1000; credit ∈ [−1, +10]; write cost 1.
Dom0 (privileged) and UNIX-socket clients ESCAPE the limit.
Evidence: `logs/xen-4.21-wrl-evidence.txt` (sections A–L, Xen 4.21 source).

### H1-B — Guest hang is a consequence of H1-A (CONFIRMED by signature)
The guest kernel shares the stalled ring: kernel xenbus operations
(console/vconsole frontend, blk renegotiation) block in the kernel while
userspace clients merely time out. Observed signature (tester results
line 1557): console input is echoed but commands never produce output =
guest not executing, while EXP-002 shows the userspace re-attach loop
running with 0 kernel hung/D-state lines. Consistent with a domain-level
ring stall, not a console-transport problem and not a kernel D-state.

### H1-C — Writer identity: only the guest kernel xenbus is debitable (PARTIALLY CONFIRMED)
Code audit (full repo grep): the ONLY `XenStore.write()` call sites in product
code are on Dom0 — `create-vchan-tunnels.py`, `orchestrator.py` (L615),
`inputs_proxy.py`, `write-screen-information-to-xenstore.py` — and Dom0 is
privileged = ESCAPES the limit. DomU product code performs NO XenStore node
mutations (the `XenStore()` constructor only opens a connection; reads and
watch registrations are NOT debited). The `xenstore-write` CLI is used only by
Dom0 boot/reboot scripts (one-shot).
=> The only debitable writer on the affected DomUs (3/4, later 5/6) is the
GUEST KERNEL xenbus (blk/vconsole/platform renegotiation). Debit condition
(domain.c `wrl_apply_debit_direct`, L366-380): a direct write is debited only
when at least one transaction is active anywhere (`wrl_ntransactions >= 1`;
counter is global, so exempt Dom0 transactions also enable the debits).
Unverified remainder: the exact write burst at 13:20:49 (see Q-OPEN-2).

### H1-D — The failure loop is self-sustaining (CONFIRMED)
Ring stall -> userspace XenStore clients die (EINVAL 22 "connection is dead",
EBADF 9 "Reattaching watch failed") -> monitor rebuild/resync (r4, D1 path) or
give-up + 30 s suspend (r3 path) -> channel watch events DROPPED while stalled
(core.c J) -> vchan-sftp/sshfs session breaks -> DirectMountManager remount
cycle -> fresh blk/xenbus activity on the domain -> new debits while Dom0
transactions run -> credit < 0 again.
Evidence: EXP-002 (live loop on dom6: 3 deaths/60 s, ~70 give-ups/36 min,
single token `direct-mount-sftp-channel`; data plane intact — sshfs still
8797568 B), EXP-001 (WRL timeline), §14 (forced restart of dom3/dom4 breaks
the loop; last WRL line 14:11:21 coincides with the dom4 restart at 14:11:12).

### H1-E — Regression verdict: NOT a regression of the root cause (CONFIRMED, with nuance)
- The WRL pattern PREDATES r4: `domain 3/4 is affected` on Dec 6 22:42 and
  Dec 7 20:30 (EXP-001), and at the Dec 8 boot 12:34:09/12:34:18 — r4 was
  deployed at 12:33 and the pre-storm boot burst happened with r4, but the
  Dec 6/7 lines prove the mechanism exists independently of D1.
- D1 diff (`cc1671a`) touches ONLY dead-handle classification
  (`__is_dead_handle`: errno 9/22 + binding Error class), `__recover_dead_handle`
  and `__rebuild`. The storm sits in the dispatch/`__sync_watches` re-attach
  path and in Xen itself, not in D1's code.
- NUANCE (to document, tracked): r4 changes the userspace failure mode from
  r3's silent "giving up" to an ACTIVE rebuild/resync loop. The rebuild loop
  issues read-only transactions (every `read_path`/`read_children` in
  `__sync_watches` opens a transaction) and churns XenStore connections; each
  rebuild therefore lengthens the window of XenStore traffic while the domain
  is being re-stalled. r4 can AMPLIFY/SUSTAIN a pre-existing WRL storm but did
  not cause it. If Q-OPEN-1 resolves "read-only commits ARE debited under
  contention", the rebuild loop is a self-debiter and this nuance becomes a
  real (secondary, non-regressive) amplifier to fix.

## Open questions (for §3 appliance verification)
- Q-OPEN-1: Does Xen 4.21 debit READ-ONLY transaction commits? Collected
  evidence: `wrl_apply_debit_trans_commit` (domain.c L383-389) debits when
  `wrl_ntransactions > 1`, called from transaction.c L545-549 at commit;
  whether an empty/read-only commit is guarded is not visible in the excerpts.
  Fetch of transaction.c failed (404 on mirrors tried) — resolve by reading
  the source from a working mirror, or by appliance tracing (`xs debug`).
- Q-OPEN-2: The exact first write burst that pushed dom3/dom4 negative at
  ~13:20:49 (≈80 s after the t1 replug at 13:19:23). Working hypothesis:
  USB rescan completed -> sys-usb mdev hook killed server-side sftp sessions
  -> Dom0 channel recreation (exempt) -> av-DomU remount cycles -> kernel
  xenbus burst while Dom0 transactions were active. Not directly observed.
- Q-OPEN-3 (minor): `wrl_ndomains` (the replenishment divisor) counts domains
  that have connected; confirm it does not drift upward on connection churn
  (wrl_domain_new/destroy are paired per L204-218 of the evidence, so drift
  is expected to be bounded).
