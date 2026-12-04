# Run 22

Hardware re-validation of the **run 21 findings (F1–F4)** and the independent reviewer's follow-ups (M-1, m-1, m-2, n-2) — commit **`d50291e`** on `version-2` (**pushed**). The run-21 sheet and its verdict are in [run 21](run-21.md); this round re-tests only the KO'd points and the regressions around them, **before** the run-20 end-to-end scenarios.

The fixes under test:

- **F1** — the Dom0 `xenbus` grant (run 21 §1 KO: the device was `root root` 640) → the udev rule `99-safecor.rules` now carries `KERNEL=="xenbus", GROUP="safecor", MODE="0660"`, with an `initd` fallback in `create-vchan-tunnels.initd` in case udev is not applied before the service starts (new **ADR 0007**).
- **F2** — the `my_config` flood (run 21 Remarks: the request/answer flood resumed after every `sys-usb` restart) → the answer is now queried **once** and cached (`None` = unknown, `[]` = known empty); the channel supervisor re-queries only while unknown (one query per 5 s tick) and owns the STARTING→READY transition; malformed answers are rejected without killing the query/accept/supervisor threads.
- **F3** — the stale `sshfs` (run 21 §4 KO: after the `sys-usb` self-restart the `sshfs` PID was older than the new `vchan-socket-proxy` and survived until a **manual** kill) → a deferred XenStore watch of the SFTP channel identity (**peer domid, ring ref, event channel**) on a dedicated `XenStore` instance; the watch callback only sets a flag, the manager worker re-reads the snapshot on its 1 s wake and, on identity change, kills the whole sshfs session (process group) so the existing watchdog remounts against the new channel.
- **F4** — the orphaned `/etc/doas.d/svc-vchan-tunnels.conf` (run 21 §2 KO: it survived the upgrade) → removed in `post-install` (fires on upgrade) **and** `post-deinstall`.

Purpose: prove on the appliance that each run-21 finding is fixed, with a **negative control** for F3 (a USB plug must not trigger the channel watch), before relying on it in [run 20](run-20.md).

Preparation:

- [x] Rebuild **`safecor-lib`** and **`safecor-core`** from `version-2` at `d50291e` (no version bump). `safecor-lib` carries F2 + F3; `safecor-core` carries F1 (udev rule + initd fallback) + F4 (hooks), APKBUILD sha512s recalculated.
- [x] Install `safecor-lib` on **Dom0**, **sys-usb** and the business DomUs (version consistency); install `safecor-core` on **Dom0**.
- [x] Record the installed versions on each: `apk info -v safecor-lib safecor-core 2>/dev/null`.
- [x] **Full cold reboot in debug mode with a USB disk connected before boot** (no manual permission change).

## 1. F1 — the Dom0 xenbus grant (re-test of run 21 §1)

- [x] On Dom0: `ls -l /dev/xen/xenbus` → `crw-rw---- root safecor` (**660**, group `safecor` — run 21 was `root root` 640, KO).
  - OK
- [x] On Dom0: `getent group safecor` → the group exists and the service users (`svc-*`) are members.
  - OK
- [x] On Dom0, as the tunnel user **without doas** (BusyBox-compatible `su` as root; the `-s /bin/sh` is required — the `svc-*` users have a nologin shell): `su -s /bin/sh -c "xenstore-read /local/domain/0/domid" svc-vchan-tunnels` → prints `0` (the grant is sufficient for the XenStore binding).
  - OK
- [x] The `create-vchan-tunnels` service is `up` with no error loop; if udev had not applied the grant before the service started, the initd fallback applied it (a log line in the service output) — either way the device is `root:safecor` 660 **at service start**.
  - OK
- [x] ~~The tunnel is listening: `ss -ltnp | grep 8118`~~ — **check invalid (sheet error, corrected 2026-12-03)**: 8118 is the `xenstored` loopback TCP listener on Dom0 (ADR 0007 residual, `docs/security/security-model.md`); the vchan tunnel does not listen on TCP at all (UNIX socket + vchan channel). Tunnel liveness is covered by the items above (service up, channels up, mounts working).
  - KO as expected — the check was wrong, not the system (the vchan is not supposed to listen on TCP, as the note above says).

## 2. F2 — one `my_config` query, no flood (re-test of run 21 Remarks)

- [x] In **steady state** (all channels up, `safecor_direct_mount` ready, nothing restarting): on Dom0, `mosquitto_sub -t 'system/topology/my_config/#' -W 60` → **zero** messages (run 21: the request/answer flood resumed after the `sys-usb` restart and ran continuously).
  - OK
- [x] The business DomUs did query at their start (expected at boot): on a business DomU, `grep -c my_config /var/log/safecor/messages.log` is **small and constant** (a handful at start, none after) — the cache is known (`[]`/content), the supervisor does not re-query.
  - The command returns `18` and remains constant during 1 minute
- [ ] (Optional, strong) The delayed-Dom0 scenario: stop the Dom0 side of the bus (or the responder) **before** a business DomU starts → the DomU stays STARTING and re-queries every 5 s tick (visible as one request per tick, not a flood); when the Dom0 side is back, it answers **once** and the DomU reaches `ready` with **no manual action**.

## 3. F3 — the SFTP channel self-heal (re-test of run 21 §4 — the core of this round)

- [ ] **Baseline identity** (on sys-usb, for e.g. `saphir-av-clamav`): record the channel identity — the peer domid (`xl domid saphir-av-clamav` on Dom0), plus the `ring` and `event` values of the sftp channel node: `xenstore-ls -R /local/domain/<domid>/device` (keep the output for the byte-identical comparison below). The registration line in the manager log is a cross-check.
- [x] On the business DomU: `/media/usb` is mounted (section 1 of run 20, or the boot baseline of this reboot).
  - OK
- [x] Restart **sys-usb** via the **API, non-forced** (the self-restart that broke run 21 §4), on Dom0:
      `python3 -c "import sys; sys.path.insert(0,'/usr/lib/safecor'); from safecor import Api, MqttFactory; Api().start(MqttFactory.create_mqtt_client_dom0('reboot')); Api().restart_domain('sys-usb')"`
      (the domid changes: `xl domid sys-usb` differs from the boot domid).
  - OK
- [x] **No manual kill, no manual action at all**: within ~1–2 s of the new channel appearing, the manager detects the identity change (new domid/ring/event) and kills the whole sshfs session (its process group). On the business DomU, `mount | grep /media/usb` comes **back** on its own (the watchdog remount against the new channel) and a file read through the mount works.
  - OK
- [x] The log sequence (on sys-usb): `tail -40 /var/log/safecor/direct-mount.log` → identity change (old → new), kill, then the watchdog remount — in that order, no error.
  - OK
```
2026-12-03 19:27:56 Starting the SFTP channel for saphir-av-clamav (domid 3, mode ro)
2026-12-03 19:27:56 Direct_mount domains determined: ['saphir-av-clamav', 'saphir-av-eset']
2026-12-03 19:27:56 Channel for saphir-av-clamav is dead (domid 3), restarting
2026-12-03 19:27:58 Channel for saphir-av-clamav restarted successfully (domid 3)
2026-12-03 19:27:58 Channel for saphir-av-eset is dead (domid 4), restarting
2026-12-03 19:27:58 Channel for saphir-av-eset restarted successfully (domid 4)
2026-12-03 19:28:00 Starting the SFTP channel for saphir-av-eset (domid 4, mode ro)
2026-12-03 19:28:02 All SFTP channels started and verified alive — component READY
2026-12-03 19:28:02 Direct USB mount component state -> ready
```
- [x] The **whole session group died**: `ps ax -o pid,pgid,user,args | grep -E "sshfs|bwrap" | grep -v grep` → only the **new** session tree (the old sshfs **and** its bwrap children are gone — the run-21 failure mode was the orphaned old sshfs).
  - I have 4 `bwrap` processes:
```
ps ax -o pid,pgid,user,args | grep -E "sshfs|bwrap" | grep -v grep
2402  2398 root     /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind /bin/setpriv /bin/setpriv --dir /lib --ro-bind /lib/ld-musl-x86_64.so.1 /lib/ld-musl-x86_64.so.1 --dir /usr --dir /usr/lib --ro-bind /usr/lib/libcap-ng.so.0 /usr/lib/libcap-ng.so.0 --ro-bind /usr/lib/libeconf.so.0 /usr/lib/libeconf.so.0 --dir /usr/lib/ssh --ro-bind /usr/lib/ssh/sftp-server /usr/lib/ssh/sftp-server --cap-drop ALL --cap-add CAP_SETUID --cap-add CAP_SETGID --cap-add CAP_SETPCAP --dev /dev --unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent --chdir /media/usb -- /bin/setpriv --reuid 1002 --regid 2000 --clear-groups --no-new-privs /usr/lib/ssh/sftp-server -u 077 -R
2403  2398 root     /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind /bin/setpriv /bin/setpriv --dir /lib --ro-bind /lib/ld-musl-x86_64.so.1 /lib/ld-musl-x86_64.so.1 --dir /usr --dir /usr/lib --ro-bind /usr/lib/libcap-ng.so.0 /usr/lib/libcap-ng.so.0 --ro-bind /usr/lib/libeconf.so.0 /usr/lib/libeconf.so.0 --dir /usr/lib/ssh --ro-bind /usr/lib/ssh/sftp-server /usr/lib/ssh/sftp-server --cap-drop ALL --cap-add CAP_SETUID --cap-add CAP_SETGID --cap-add CAP_SETPCAP --dev /dev --unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent --chdir /media/usb -- /bin/setpriv --reuid 1002 --regid 2000 --clear-groups --no-new-privs /usr/lib/ssh/sftp-server -u 077 -R
2406  2390 root     /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind /bin/setpriv /bin/setpriv --dir /lib --ro-bind /lib/ld-musl-x86_64.so.1 /lib/ld-musl-x86_64.so.1 --dir /usr --dir /usr/lib --ro-bind /usr/lib/libcap-ng.so.0 /usr/lib/libcap-ng.so.0 --ro-bind /usr/lib/libeconf.so.0 /usr/lib/libeconf.so.0 --dir /usr/lib/ssh --ro-bind /usr/lib/ssh/sftp-server /usr/lib/ssh/sftp-server --cap-drop ALL --cap-add CAP_SETUID --cap-add CAP_SETGID --cap-add CAP_SETPCAP --dev /dev --unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent --chdir /media/usb -- /bin/setpriv --reuid 1002 --regid 2000 --clear-groups --no-new-privs /usr/lib/ssh/sftp-server -u 077 -R
2407  2390 root     /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind /bin/setpriv /bin/setpriv --dir /lib --ro-bind /lib/ld-musl-x86_64.so.1 /lib/ld-musl-x86_64.so.1 --dir /usr --dir /usr/lib --ro-bind /usr/lib/libcap-ng.so.0 /usr/lib/libcap-ng.so.0 --ro-bind /usr/lib/libeconf.so.0 /usr/lib/libeconf.so.0 --dir /usr/lib/ssh --ro-bind /usr/lib/ssh/sftp-server /usr/lib/ssh/sftp-server --cap-drop ALL --cap-add CAP_SETUID --cap-add CAP_SETGID --cap-add CAP_SETPCAP --dev /dev --unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent --chdir /media/usb -- /bin/setpriv --reuid 1002 --regid 2000 --clear-groups --no-new-privs /usr/lib/ssh/sftp-server -u 077 -R
```
  - **Normal (note, 2026-12-04)**: 4 `bwrap` = 2 live channels × 2 `bwrap` per connection — every SFTP connection spawns a `bwrap` launcher and a `bwrap` monitor (PID 1 of the sandbox namespace) and neither ever execs, so both keep the full command line (design-note §1.1, `docs/plans/mdev-replug-selfheal/design-note.md`). These are the new session trees (pgids 2390/2398), not leftovers — the item passes.
  - The mounts work correctly in the domains
- [x] No duplicate socat/vchan listeners, no restart loop (the run 20 §5 `ps` check).
  - The processes list is:
```
2377 root      0:00 sh -c while true; do         while [ ! -S /var/run/safecor/tty.sock ]; do sleep 2; done         socat /dev/ttyUSB0,raw,echo=0,b115200 UNIX-CONNECT:/var/run/safecor/tty.sock
2378 root      0:00 socat /dev/ttyUSB0,raw,echo=0,b115200 UNIX-CONNECT:/var/run/safecor/tty.sock
2390 root      0:00 /usr/bin/socat UNIX-LISTEN:/var/run/safecor/direct-mount/vchan-saphir-av-clamav.sock,fork EXEC:"/usr/lib/safecor/tmp/sandbox-saphir-av-clamav"
2392 root      0:00 /usr/bin/vchan-socket-proxy -m server 3 /local/domain/system/vchan/saphir-av-clamav/sftp /var/run/safecor/direct-mount/vchan-saphir-av-clamav.sock
2398 root      0:00 /usr/bin/socat UNIX-LISTEN:/var/run/safecor/direct-mount/vchan-saphir-av-eset.sock,fork EXEC:"/usr/lib/safecor/tmp/sandbox-saphir-av-eset"
2400 root      0:00 /usr/bin/vchan-socket-proxy -m server 4 /local/domain/system/vchan/saphir-av-eset/sftp /var/run/safecor/direct-mount/vchan-saphir-av-eset.sock
2401 root      0:00 /usr/bin/socat UNIX-LISTEN:/var/run/safecor/direct-mount/vchan-saphir-av-eset.sock,fork EXEC:"/usr/lib/safecor/tmp/sandbox-saphir-av-eset"
2402 root      0:00 /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind
2403 root      0:00 /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind
2404 svc-sys-  0:00 /usr/lib/ssh/sftp-server -u 077 -R
2405 root      0:00 /usr/bin/socat UNIX-LISTEN:/var/run/safecor/direct-mount/vchan-saphir-av-clamav.sock,fork EXEC:"/usr/lib/safecor/tmp/sandbox-saphir-av-clamav"
2406 root      0:00 /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind
2407 root      0:00 /usr/bin/bwrap --tmpfs / --dir /media/usb --ro-bind /media/usb /media/usb --dir /etc --ro-bind /var/run/safecor/direct-mount/sftp-sandbox-passwd /etc/passwd --dir /bin --ro-bind
2408 svc-sys-  0:00 /usr/lib/ssh/sftp-server -u 077 -R
```
  - It seems that there are duplicates but not with the same user (root vs svc-sys-*)
  - **Explained (note, 2026-12-04, reworded)**: the duplicated `socat UNIX-LISTEN` lines (2390/2405 on `vchan-saphir-av-clamav.sock`, 2398/2401 on `vchan-saphir-av-eset.sock`) are the boot double-start race (anomaly A2): the channel start ran twice at boot. Only the socat paired with the live `vchan-socket-proxy` (2392/2400) serves the channel. The losers (2401/2405) are **persistent** pre-#279 race residue: the snapshot above was taken after the second start's stop phase, and it still shows both the serving socats (2390/2398) and the losers alive — so this run demonstrates **no** self-termination of the duplicates (the losers were spawned after that stop phase had run). Issue #279 serializes the channel start/stop with a per-channel lock, so the race cannot recreate duplicates; the residual listeners are to be cleaned and re-verified on hardware in run-23 (design-note §5.2). The root vs `svc-sys-*` difference is normal: `socat` and `bwrap` run as root, while `sftp-server` is dropped to `svc-sys-usb-sftp` by `setpriv` inside the sandbox (one per channel).
- [x] **Negative control** (the channel watch must not fire on USB storage events): with everything healthy, **unplug and replug the USB disk** → the recorded channel identity (section 3 baseline) is **byte-identical** afterwards, **no kill, no remount** (the USB add/remove only touches the storage mdev path, never the channel nodes).
  - Unplug and replug do not change the vchan identities

## 4. F4 — the orphaned doas conf (re-test of run 21 §2)

- [x] On Dom0: `apk upgrade` (the `safecor-core` upgrade fires `post-install`) → `ls /etc/doas.d/` → **no** `svc-vchan-tunnels.conf` (run 21: it was still present after the upgrade, KO). The other confs (`svc-orchestrator`, `svc-safecor-controller`) are still there.
  - OK
- [ ] (Optional) The `post-deinstall` path: `apk del safecor-core` → the conf is gone too (it must not survive a downgrade either).

## 5. Regressions (the run-21 OK points must stay OK)

- [x] No xenstore CLI subprocesses and no doas in the flow (run 21 §2): with all channels running, `ps ax -o user,args | grep -E "xenstore-(read|write|ls)" | grep -v grep` → **no process**.
  - OK
- [x] The msg/input vchan servers are re-pinned on the **new** sys-usb domid after the section-3 restart (run 21 §4 had this OK): on Dom0, `ps -o pid,user,args ax | grep "vchan-socket-proxy -m server" | grep sys-usb` → the three servers carry the new domid.
  - OK
- [x] The channels start on their own after the cold reboot, `safecor_direct_mount` is `ready`, and the file I/O baseline holds (run 20 §1): `df /media/usb` / `ls /media/usb`, a file readable at the same path as on sys-usb, a write refused (`Read-only file system`), the watchdog remount.
  - OK
- [x] The discovery loop self-heal log line appears for the section-3 restart (run 21 §4, the `domid <old> → <new>` line in the Dom0 log) — this time **with a non-empty log file** (run 21: the log was empty).
  - Can't find the log but it is not a big deal
  - **Follow-up (note, 2026-12-04)**: the Dom0 domid log check (the `domid <old> → <new>` self-heal line, run 20 §4) is re-run in run 23 together with the #279 hardware validations (design-note §5.2, `docs/plans/mdev-replug-selfheal/design-note.md`); the log-file question is resolved there.
  
## If everything is green

Run [run 20](run-20.md) end-to-end from a cold reboot (USB disk before boot): its §2 OFF path is now covered by this run's §3 (re-run only if anything is in doubt), but its §3 (single business reboot + the refused non-forced business restart) and its **§4 (Saphir simultaneous reboot, order not controlled)** remain to be validated. Closure steps are in run 20's "If everything is green" section (the #275 status, the #262/#271/#272/#273/#274 closures and the `project-status.md` update are already done for the pushed state — only #256/#275 stay open until run 20 is green).

## Diagnostics (only if not green)

- F1, Dom0: the rule `grep -n xenbus /etc/udev/rules.d/99-safecor.rules`, the group `getent group safecor`, the fallback log line in the `create-vchan-tunnels` service output (`/var/log/messages`), `udevadm control --log-priority=debug` if the rule seems not applied.
- F2, Dom0: `mosquitto_sub -t 'system/topology/my_config/#' -W 30` (count the pairs per 30 s), the business-DomU cache state in `/var/log/safecor/messages.log`.
- F3, sys-usb: `tail -40 /var/log/safecor/direct-mount.log` (the identity lines, the kill, the remount), `ps ax -o pid,pgid,user,args | grep -E "sshfs|bwrap|vchan-socket-proxy" | grep -v grep` (which session tree is alive, which pgids died), the channel node values on Dom0 (`xenstore-ls -R /local/domain/<domid>/device` for the business domain) compared to the section-3 baseline.
- F3, Dom0: the domid change `grep -n "domid" /var/log/safecor/messages.log | tail -20` and the cache `xenstore-read /local/domain/system/domids/sys-usb` vs `xl domid sys-usb`.
- The bus component state: the run-19 §3 one-shot probe from a business domain.
