# H1 — Verified findings (run 25, Saphir, Dec 8 2026)

Facts below are verified (evidence file / line given). Hypotheses live in
hypotheses.md; conclusions and the regression verdict in report.md.

## F1. Xen 4.21 WRL semantics (source-verified, Xen 4.21.3 stable-4.21)
`logs/xen-4.21-wrl-evidence.txt` (229 lines, sections A–L):
- Rate 200 writes/s TOTAL across unprivileged domains; per-domain replenish
  = 200/wrl_ndomains/s; per-domain burst 10; global reserve 1000; write cost
  1.0; credit ∈ [−1, +10] (C, B, A).
- DEBIT: only non-read node mutations — direct write (only when another
  transaction is active anywhere, `wrl_apply_debit_direct` L366-380) and
  transaction commit (when >1 transaction active, L383-389). READs and WATCH
  registrations are NOT debited (F1-F3).
- Dom0 (privileged) + UNIX-socket clients escape the limit (E, L334-336).
- ENFORCEMENT: credit < 0 => `domain_can_read()` false (H, L485-501) =>
  xenstored reads NOTHING from the domain's grant ring until credit recovers;
  poll timeout set to the recovery instant (D, I). Userspace xenstore and
  kernel xenbus SHARE the per-domain ring (H) => a stalled domain has ALL its
  XenStore RPCs queued and unprocessed, kernel included.
- Watch events buffered for a stalled domain are DROPPED after per-buffer
  timeout (J, core.c L244-286).
- New domain connection (boot / ring re-attach) => `wrl_domain_new`: credit
  reset + borrow up to 10 from the global reserve; `wrl_ndomains` is the
  replenishment divisor (L, L227-246).
- Log cadence (E, L327-363): "domain N is affected" ONCE per domain, never
  reset; then 120 s without a new debit-warning => "not in force recently";
  next debit while a domain is negative => "rate limiting restarts".

## F2. Observed storm timeline (Dom0 /var/log/messages)
`logs/EXP-001-dom0-messages-wrl.txt` (76 lines, verbatim):
- Pre-r4 precedent: Dec 6 22:42 and Dec 7 20:30 — "domain 3/4 is affected"
  pairs, ~2 min each, then clear. THE SAME PATTERN BEFORE r4 EXISTED.
- Dec 8 boot 12:34:09 "domain 3 is affected", 12:34:18 "domain 4 is affected"
  (boot xenbus burst, r4 already deployed, cleared quickly).
- Dec 8 storm: first line 13:20:47 "not in force recently", 13:21:49 "rate
  limiting restarts", then the ~120 s toggle cadence until 14:11:21 (clear).
  No "domain N is affected" line in this window (the per-domain flag was
  already consumed at boot — consistent with F1 log semantics: the affected
  domains are the same 3 and 4).
- Onset 13:20:47 is ≈84 s after t1=13:19:23 (end of the §2 block-rescan
  replug on sys-usb).
- Last WRL line 14:11:21; forced restarts: clamav dom3->dom5 at 14:03:09,
  eset dom4->dom6 at 14:11:12. The storm ended with the restarts.

## F3. Live reproduction on dom6 (r4, post-restart)
`logs/EXP-002-eset-console-window.txt` (134 lines, captured live via
`xl console`):
- Loop, 100 % userspace, ZERO kernel hung-task/D-state lines:
  "Reattaching watch failed: EBADF(9)" -> "Resynchronizing failed: EBADF(9)"
  -> "Monitoring error" -> "connection is dead: EINVAL(22)" -> rebuild ->
  dies again; 3 deaths/60 s => "suspending the monitor for 30 s" => repeat;
  ~70 give-ups in 36 min; single token `direct-mount-sftp-channel`.
- Data plane INTACT through the storm: sshfs mount still serves the USB
  content, 8797568 B, first-8 bytes 7f4e565453435f49 (matches baseline).
- `/var/log/safecor/` does NOT exist on the av DomUs (verified dom5+dom6);
  safecor-lib lines on an av DomU go to guest syslog `/var/log/messages`.

## F4. Code audit (repo, read-only)
- Sole XenStore node mutation in the library: `_xenstore.py` L205,
  `XenStore.write(domain_name, key, value)` (transaction: start/write/end).
- Sole call sites of `XenStore.write()` in product code, ALL on Dom0
  (privileged = WRL-exempt): `safecor-core/python/create-vchan-tunnels.py`
  (vchan tunnel manager, ADR 0006), `orchestrator.py` L615 (input focus),
  `inputs_proxy.py` (connection), `write-screen-information-to-xenstore.py`
  (boot one-shot).
- No DomU product code writes XenStore nodes: `python/lib` (definition only),
  `python/demo2`, `python/emulator`, `python/diag`, `setup/packages` (only
  one-shot Dom0 `xenstore-write` boot/reboot scripts: start-sys-usb.sh,
  reboot-domain.sh, start-business-domain.sh, orchestrator.initd,
  debug.initd).
- `XenStore.__init__` (L101-116) only opens `xapi.xs()` — no writes.
  `read_path`/`read_children`/`ls` wrap READS in a transaction (L154-156,
  L176-178) — read-only transactions (see Q-OPEN-1).
- `XenStore` monitor loop (L330-365): read_watch -> on error, backoff +
  `__resync_all_watches` (each resync = reads + watch re-attach, watch ops
  are WRL-free, reads open read-only transactions); dead-handle path
  (D1, `cc1671a`): `__is_dead_handle` (L399, errno 9/22 or binding Error
  class with strict int arg), `__recover_dead_handle` (L432), death window
  60 s / max 3 deaths => give-up + 30 s suspend (L93-99, L469),
  `__rebuild` (L487).
- `_direct_mount_manager.py`: `__ensure_channel_monitor` (L640) runs on every
  1 s worker wake on a DEDICATED XenStore instance (M-1) until the channel
  watch is registered; if the parent node
  `/local/domain/system/vchan/<own>` vanishes while a watch is active, the
  instance is DISCARDED and re-created on the next wake (L662-678) —
  connection churn on the storm path. `__generate_vchan_script` (L936-959):
  the sshfs `ssh_command` is `vchan-socket-proxy -m client <sys-usb domid>
  /local/domain/system/vchan/<hostname>/sftp -` (reads only).

## F5. Hung-guest signature
Tester results `.opencode/memory/tester/results/run-25.md` L1557: on the
hung DomUs, console input is ECHOED but commands produce no output => guest
kernel not executing (vCPUs blocked/spinning), NOT a console-transport issue.
Consoles of dom1 (sys-usb) and dom2 (saphir-gui) stayed responsive in the
same window; only dom3/dom4 hung.

## F6. Timeline of forced restarts (run 23/24 convention, one at a time)
- clamav: dom3 -> dom5 at 14:03:09; recovered, console + I/O verified.
- eset: dom4 -> dom6 at 14:11:12; recovered, console + I/O verified.
- D2 RESOLVED (by design): `supervise-vchan-input.sh` L115-118 no-op branch
  for non-sys-usb domains; OpenRC `[crashed]` = cosmetic artifact.

## F7. Baselines (unchanged through the storm)
sshfs clamav 2761 / sftp 2764; sshfs eset 2847 / sftp 2850 (pre-restart);
content 8797568 B, first-8 7f4e565453435f49. Dom0 on 2.0-r4; all DomUs on
r4 after §11 re-check (8/9 OK, 0 "giving up on the monitor thread" at boot).
