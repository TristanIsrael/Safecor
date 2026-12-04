# Run 20

The fix under test (on `version-2`, **not yet pushed**):

- **#275** — the stale-domid self-heal after a domain **self-restart** (the [run 19](run-19.md) §5 failure), rebuilt around the `safecor` library's **`XenStore` class** (libxenstore bindings — no `xenstore-*` CLI subprocesses, no `doas`): the Dom0 discovery loop (`create-vchan-tunnels.py`) resolves the **live** domid by enumerating `/local/domain/<N>` (`XenStore.read_children`) and reading each `<N>/name`, writing the cache back only on difference (the cache is demoted to a self-healed convenience cache — ADR 0006); the doas grant `conf/doas-svc-vchan-tunnels.conf` is **removed**; all library xenstore reads (`System` screen size/rotation/own domid, the `SysUsbController` domid-cache reads) go through `XenStore` too; a SFTP channel supervisor on sys-usb re-conciles each `direct_mount` channel (start a missing one, re-pin on domid change or server death); the `restart_domain` non-forced branch always publishes a response (honest `refused` + reason for a non-self-restartable business domain) and the `forced` field is added to the API/request (default `false`); `reboot-domain.sh get_domid` uses `xl domid`. The **mechanism-level** validation of the XenStore integration (separated from the end-to-end scenarios below) is in [run 21](run-21.md).

Purpose: hardware-validate the **#275** fix: the OFF path (the run-19 failure) must converge, a single business-domain reboot must converge, and the **Saphir simultaneous-reboot case** (`sys-usb` + the two AV domains at once, order not controlled) must converge **regardless of the order**.

Preparation:
- [x] Rebuild **`safecor-lib`** and **`safecor-core`** from the `version-2` tip (no version bump). `safecor-lib` carries the SFTP channel supervisor and the `restart_domain` contract; `safecor-core` carries `create-vchan-tunnels.py` (the self-heal) and `reboot-domain.sh` (`xl domid`) with recalculated sha512s.
- [x] Install `safecor-lib` on **Dom0**, **sys-usb** and the business DomUs (version consistency); install `safecor-core` on **Dom0**.
- [x] Record the installed versions on each: `apk info -v safecor-lib safecor-core 2>/dev/null`.
- [x] **Full cold reboot in debug mode with a USB disk connected before boot** (no manual permission change).

## 1. The boot baseline (must equal run 19 §1–§4)

- [x] The xenstore grant (#271): `ls -l /dev/xen/xenbus` → `crw-r----- root safecor` (640).
  - On Dom0 this is `660` and I think this is ok
- [x] The sandbox wrappers (#272): `ls -l /usr/lib/safecor/tmp/sandbox-*` → the two wrappers, 0755, `#!/bin/sh` + `exec /usr/bin/bwrap`, well over 512 bytes.
  - KO
- [x] The channels start on their own, one socat + one vchan server per direct_mount domain, the component `ready` on the bus (the run-19 §3 probe).  
  - OK
- [x] File I/O (the objective): `df /media/usb` / `ls /media/usb` prompt, a file readable at the same path as on sys-usb, a write refused (`Read-only file system`), the watchdog remount works (the run-19 §4 checks).
  - OK
- [x] (New) The cache is consistent at boot: on Dom0, for each domain `<name>`: `xl domid <name>` equals `xenstore-read /local/domain/system/domids/<name>`.

## 2. The OFF path (run 19 §5 — the fix under test)

- [x] On a business domain, `/media/usb` is mounted (from section 1).
  - OK
- [x] Restart sys-usb with the **API call** (non-forced, self-restart — the run-19 §5 command). Record the new domid on Dom0: `xl domid sys-usb` (it differs from the boot domid).
  - OK
- [ ] While sys-usb is down / restarting, the business domain **unmounts** (the run-19 check: `mount | grep /media/usb` → gone; the manager log shows `the direct mount component is OFF, unmounting`).
- [x] (New) The Dom0 loop self-heals: within a few seconds of the sys-usb reboot, the Dom0 log shows the domid change for sys-usb (`domid <old> → <new>`), and `xenstore-read /local/domain/system/domids/sys-usb` now equals `xl domid sys-usb`.
  - OK
- [x] (New) The vchan servers are re-pinned on the **new** domid: `ps -o pid,user,args ax | grep "vchan-socket-proxy -m server" | grep sys-usb` → the three servers (msg/input/tty) carry the **new** domid, not the boot one.
  - OK
- [x] (New) The SFTP channels survive: on sys-usb, `ps -o pid,user,args ax | grep "vchan-socket-proxy -m server" | grep -E "saphir-av"` → the two SFTP servers are still alive on the **business** domids (unchanged in this section — the AV domains did not reboot).
  - OK
- [x] After sys-usb comes back, its MQTT bridge reconnects: a business-domain message is visible on the Dom0 bus (spot check with the run-19 §3 one-shot probe).
  - OK
- [x] `safecor_direct_mount` is `ready` again (the run-19 §3 probe), the business domain **remounts** `/media/usb` automatically (no manual action), and a file read through the mount works.
  - OK
- [x] No duplicate socat/vchan listeners and no restart loop (the run-19 §5 `ps` check).
  - To be verified (see run #22)

## 3. A single business-domain reboot (new coverage)

- [x] On Dom0, reboot one AV domain through the **forced** path (the Dom0 path that updates the cache): `python3 -c "import sys; sys.path.insert(0,'/usr/lib/safecor'); from safecor import Api, MqttFactory; Api().start(MqttFactory.create_mqtt_client_dom0('reboot')); Api().restart_domain('saphir-av-clamav', forced=True)"`.
  - After the reboot: on Dom0, `xl domid saphir-av-clamav` differs from before, and `xenstore-read /local/domain/system/domids/saphir-av-clamav` matches (the forced path wrote it).
    - OK
- [x] The SFTP supervisor re-pins the channel for that domain on its **new** domid: on sys-usb, `tail /var/log/safecor/direct-mount.log` shows the re-pin event and `ps -o pid,user,args ax | grep "vchan-socket-proxy -m server" | grep saphir-av-clamav` carries the new domid.
  - OK
- [x] The other business domain (`saphir-av-eset`) is unaffected: `/media/usb` still works (spot check: `ls /media/usb` + a file read).
  - KO. The other domain still has its mount but the list of files is empty.
  - The sys-usb logfile `/var/log/safecor/direct-mount.log` shows the following:
```
2026-12-03 19:27:56 Direct_mount domains determined: ['saphir-av-clamav', 'saphir-av-eset']
2026-12-03 19:27:56 Channel for saphir-av-clamav is dead (domid 3), restarting
2026-12-03 19:27:58 Channel for saphir-av-clamav restarted successfully (domid 3)
2026-12-03 19:27:58 Channel for saphir-av-eset is dead (domid 4), restarting
2026-12-03 19:27:58 Channel for saphir-av-eset restarted successfully (domid 4)
2026-12-03 19:28:00 Starting the SFTP channel for saphir-av-eset (domid 4, mode ro)
2026-12-03 19:28:02 All SFTP channels started and verified alive — component READY
2026-12-03 19:28:02 Direct USB mount component state -> ready
2026-12-03 19:46:19 Re-pinning channel for saphir-av-clamav: domid 3 → 6
2026-12-03 19:46:21 Channel for saphir-av-clamav re-pinned successfully (domid 6)
```
  - Not sure if it is related but in the file `/var/log/messages` on `saphir-av-eset` I have the following lines:
```
Dec  3 19:12:37 saphir-av-eset daemon.err Safecor/XenStore[2764]: Monitoring error: (7, 'Argument list too long')
Dec  3 19:27:59 saphir-av-eset daemon.err Safecor/XenStore[2764]: Monitoring error: (7, 'Argument list too long')
```  
  - The sames lines are in the `saphir-av-clamav` log file
  - Here the complete file `/var/log/messages` from `saphir-av-eset`:
```
Dec  3 19:12:27 saphir-av-eset syslog.info syslogd started: BusyBox v1.37.0
Dec  3 19:12:32 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/bin/mkdir -p /mnt/rootfs
Dec  3 19:12:32 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/bin/mount -t squashfs /var/lib/saphir/saphir-container-eset.sqfs /mnt/rootfs -o loop,ro
Dec  3 19:12:32 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/bin/mkdir -p /mnt/upper
Dec  3 19:12:32 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/bin/mkdir -p /mnt/work
Dec  3 19:12:32 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/bin/mkdir -p /mnt/merged
Dec  3 19:12:32 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/bin/mount -t overlay overlay -o lowerdir=/mnt/rootfs,upperdir=/mnt/upper,workdir=/mnt/work /mnt/merged
Dec  3 19:12:32 saphir-av-eset user.info Safecor/setup-vchan.sh: Starting vchan clients...
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: mosquitto version 2.1.2 starting
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: Config loaded from /usr/lib/safecor/etc/mosquitto.conf.
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: Bridge support available.
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: Persistence support available.
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: TLS support available.
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: TLS-PSK support available.
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: Websockets support available.
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: Opening unix listen socket on path /var/run/safecor/mqtt.sock.
Dec  3 19:12:32 saphir-av-eset daemon.notice mosquitto[2473]: 1796325152: Connecting bridge safecor-saphir-av-eset-bridge (127.0.0.1:18860)
Dec  3 19:12:32 saphir-av-eset daemon.info mosquitto[2473]: 1796325152: mosquitto version 2.1.2 running
Dec  3 19:12:33 saphir-av-eset user.info Safecor/setup-vchan.sh: Local MQTT broker started (sock=/var/run/safecor/mqtt.sock, bridge=127.0.0.1:18860)
Dec  3 19:12:33 saphir-av-eset user.info Safecor/setup-vchan.sh: vchan setup complete
Dec  3 19:12:33 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/usr/bin/tee -a /var/lib/lxc/saphir-container-eset/config
Dec  3 19:12:33 saphir-av-eset authpriv.notice sudo:     root : PWD=/ ; USER=root ; COMMAND=/usr/bin/tee -a /var/lib/lxc/saphir-container-eset/config
Dec  3 19:12:33 saphir-av-eset daemon.info Safecor/MQTT-client[2534]: Starting MQTT client ESET
Dec  3 19:12:33 saphir-av-eset daemon.notice mosquitto[2473]: 1796325153: New connection from /var/run/safecor/mqtt.sock:0 on port 0.
Dec  3 19:12:33 saphir-av-eset daemon.notice mosquitto[2473]: 1796325153: New client connected from /var/run/safecor/mqtt.sock:0 as ESET (p4, c1, k30).
Dec  3 19:12:33 saphir-av-eset daemon.info Safecor/MQTT-client[2534]: Connected to the MQTT broker
Dec  3 19:12:33 saphir-av-eset daemon.err safecor-core-init[2369]: ERROR: safecor-core-init failed to start
Dec  3 19:12:33 saphir-av-eset daemon.info init: starting pid 2565, tty '': '/sbin/openrc default'
Dec  3 19:12:34 saphir-av-eset daemon.err safecor-core-init[2696]: ERROR: safecor-core-init failed to start
Dec  3 19:12:34 saphir-av-eset daemon.info init: starting pid 2800, tty '/dev/tty1': '/sbin/getty 38400 tty1'
Dec  3 19:12:34 saphir-av-eset daemon.info init: starting pid 2801, tty '/dev/hvc0': '/sbin/getty -L 0 hvc0 vt100'
Dec  3 19:12:35 saphir-av-eset daemon.info Safecor/MQTT-client[2764]: Starting MQTT client direct-mount-manager
Dec  3 19:12:35 saphir-av-eset daemon.notice mosquitto[2473]: 1796325155: New connection from /var/run/safecor/mqtt.sock:0 on port 0.
Dec  3 19:12:35 saphir-av-eset daemon.notice mosquitto[2473]: 1796325155: New client connected from /var/run/safecor/mqtt.sock:0 as direct-mount-manager (p4, c1, k30).
Dec  3 19:12:35 saphir-av-eset daemon.info Safecor/MQTT-client[2764]: Connected to the MQTT broker
Dec  3 19:12:35 saphir-av-eset daemon.info Safecor/MQTT-client[2792]: Starting MQTT client restart-monitor
Dec  3 19:12:35 saphir-av-eset daemon.notice mosquitto[2473]: 1796325155: New connection from /var/run/safecor/mqtt.sock:0 on port 0.
Dec  3 19:12:35 saphir-av-eset daemon.notice mosquitto[2473]: 1796325155: New client connected from /var/run/safecor/mqtt.sock:0 as restart-monitor (p4, c1, k30).
Dec  3 19:12:35 saphir-av-eset daemon.info Safecor/MQTT-client[2792]: Connected to the MQTT broker
Dec  3 19:12:37 saphir-av-eset daemon.err Safecor/XenStore[2764]: Monitoring error: (7, 'Argument list too long')
Dec  3 19:27:59 saphir-av-eset daemon.err Safecor/XenStore[2764]: Monitoring error: (7, 'Argument list too long')
Dec  3 19:31:48 saphir-av-eset auth.info login[3095]: root login on 'hvc0'
```
- [x] (New) The **non-forced** `restart_domain` on a business domain is **refused** with a reason (a business domain cannot self-restart through this path): the API response is published and carries `refused` + reason; the domain is not restarted.
  - KO but OK by design. This was a regression of the restart_domain contract and has been fixed meanwhile.
    - **Annotated (2026-12-04)**: the appliance installed at test time (d99d9a42) already carries the #278 self-restart contract — a non-forced `restart_domain` is a delegated self-restart on the `sys-usb` domain and is refused with an honest reason on a business domain — so this KO refers to the pre-#278 build that was actually running. The post-#278 behavior is confirmed in run 23.

## 4. The Saphir simultaneous reboot (order not controlled — the fix under test)

- [x] From Dom0 (the API), trigger the three reboots **at once, with no ordering and no wait in between**: `restart_domain('sys-usb')` (non-forced, self-restart) + `restart_domain('saphir-av-clamav', forced=True)` + `restart_domain('saphir-av-eset', forced=True)`.
- [x] All three come back with **new** domids: on Dom0, `xl domid <name>` for each (all differ from the boot domids).
- [x] (New) The cache self-heals for **all** of them: for each `<name>` in `sys-usb saphir-av-clamav saphir-av-eset`, `xenstore-read /local/domain/system/domids/<name>` equals `xl domid <name>`; the Dom0 log shows the `domid <old> → <new>` lines (the AV ones may already be fresh from the forced path — the sys-usb one is the self-heal).
- [x] Full convergence, **no manual action, any order**:
  - [x] The sys-usb vchan servers (msg/input/tty) carry the **new** sys-usb domid (Dom0 `ps`).
    - OK
  - [x] The two SFTP channels are (re)pinned on the **new** AV domids (sys-usb `ps` + `direct-mount.log`).
  - [x] `safecor_direct_mount` is `ready` again (the run-19 §3 probe).
  - [x] **Both** business DomUs remount `/media/usb` and a file read through the mount works on each.
    - OK
  - [x] A business-domain message is visible on the Dom0 bus (the MQTT bridges reconnected).
    - OK
- [x] No duplicate listeners, no restart loop, no stuck component state (`grep -n "safecor_direct_mount" /var/log/safecor/messages.log | tail -20` on Dom0).
  - OK

## 5. Regressions

- [x] The local brokers stay connected across all the reboots above: a business-domain message is visible on the Dom0 bus after each.
  - OK
- [x] Messaging, inputs and GUI still work (spot check: the mouse moves on the GUI domain, the Saphir app displays, its messages are visible on the bus).
  - OK
- [x] The debug tty (the run-14 regression, still open in `test-channels-migration.md`): works in debug mode (type on the USB serial terminal, it appears on the Dom0 console). If KO, it stays open with its dedicated diagnosis — it does not block the direct-mount closure.
  - OK
- [x] The forced path is unchanged: `reboot-domain.sh` still writes the cache (`get_domid` now via `xl domid`); the run-19 boot behavior is identical.
  - OK
- The USB storage disconnection and reconnection breaks the mounts in the domains. After the reconnection, the mount is still visible in `/media/usb` and the disk path is there `/media/usb/UNTITLED` but it is empty.
  - Additional observation: when restarting a business Domain, the mount contains no file but if I restart `sys-usb` then, the mount contains files.

## If everything is green

Mark **#275** In review (Kanban) — implementation done, hardware-validated. Then: close **#262** (re-scoped by #275 — its forced-path fix is superseded by the self-heal), and close **#273**, **#271**, **#272**, **#274** as validated (all their run-19 §1–§4 checks are green); check the "file read on a USB storage from a Domain" objective in `test-channels-migration.md` (run 19 §4 green, run 20 §4 covers the restart case); update `docs/project-status.md`; close **#256** (and **#253**, **#260** if not already).

## Diagnostics (only if not green)

- Dom0, the self-heal: `grep -n "domid" /var/log/safecor/messages.log | tail -20` (the `domid <old> → <new>` lines), the cache: `xenstore-ls /local/domain/system/domids`, the live domids: `xl domid <name>`.
- Dom0, the vchan servers: `ps -o pid,user,args ax | grep "vchan-socket-proxy -m server" | grep -v grep` (which domid each carries).
- sys-usb, the SFTP supervisor: `tail -30 /var/log/safecor/direct-mount.log` (the re-pin events, the liveness checks) and `ps -o pid,user,args ax | grep -E "socat UNIX-LISTEN|vchan-socket-proxy -m server" | grep -v grep`.
- sys-usb, the MQTT bridge: `tail -20 /var/log/messages | grep mosquitto` (the bridge reconnect), and the run-19 §3 probe from a business domain.
