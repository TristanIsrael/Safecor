# H1 — XenStore write-rate-limit storm + av-DomU hang (Saphir, run 25, issue #280 r2)

## Problem statement
On Saphir (Xen 4.21.3, safecor-lib 2.0-r4 incl. D1 fix `cc1671a`), after the §2 USB
replug (DISK_STATE disconnected 13:18:38 → connected 13:19:27 UTC, 2026-12-08), Dom0
`/var/log/messages` shows a sustained `xenstored: write rate limit: rate limiting
restarts` storm from ~13:20 (t1+80 s) lasting 40+ min, naming **domain 3 (saphir-av-clamav)**
and **domain 4 (saphir-av-eset)** — exactly the two DomUs that HUNG (console echoes input,
zero output). Forced restarts (14:02/14:11) produced one onset line per reconnect
(`domain 5 is affected` 14:03:16, `domain 6 is affected` 14:11:21), then cleared; stable
since 14:11:21.

At boot (12:33–12:34) Dom0 `/var/log/safecor/system.log` shows 48× EEXIST (Error 17) on
watch token `inputs-focus` with "resynchronizing the watch", all at boot, frozen at 12:34:05.

## Questions
1. Exact user-space sequence in the av DomUs producing the storm; name the code path
   (file:line) incl. what triggers repeated re-attach; reconcile boot / DISK_STATE-window /
   post-restart regimes.
2. Is the storm a REGRESSION of D1/r4 (`cc1671a`, `__is_dead_handle` broader)? Can a
   persistent EEXIST-on-watch-registration now be classified dead handle → rebuild →
   re-attach → EEXIST → unbounded loop, where pre-r4 behaved differently?
3. Why did the guests HANG — is the user-space storm alone sufficient (vCPU starvation) or
   is a secondary factor required (hvc0 ring wedge, soft-lockup)? Rank with evidence.
4. Propose concrete fix (patch-level, not implemented) + verification plan (exact observables).

## Environment / constraints
- READ-ONLY everywhere: no restarts, no triggers, no appliance modifications, no code
  changes, no edits to run-25.md or tester results.
- Appliance: 192.168.1.131, Dom0 needs `sudo -n`. Access:
  `. ~/.config/safecor-test/saphir.env && export SSHPASS="$SAPHIR_PASS" && sshpass -e ssh "$SAPHIR_USER@$SAPHIR_HOST" "<cmd>"`
- DomU logs only via `xl console` (one at a time, pre-`pkill -f 'xl consol[e]'`, scripted
  stdin with sleeps). Local shell blocks `>` redirects → base64-encode multi-command
  scripts locally, decode-and-run remotely.
- Local code: branch `fix/domu-sshfs-event-heal`, HEAD `cc1671a` (r4). Pre-r4 state =
  parent `9237fa4` (r3, `__is_dead_handle` OSError-only).
- Key files: `/var/log/messages` (xenstored lines), `/var/log/safecor/messages.log` (MQTT),
  `/var/log/safecor/system.log` (frozen at 12:34:05).

## Scope notes
- Dom0 system.log is frozen at 12:34:05 (no post-boot appends) → Dom0 D1 monitor thread is
  not logging in this build; cannot use it to observe D1 rebuilds (run-25 §13.C).
- Hung doms were restarted: no kernel trace available from them; reason from what is
  observable now (post-restart dom5/dom6 are healthy).
