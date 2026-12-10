# Investigation Plan — h1-xenstore-storm

Status: IN PROGRESS (code analysis done; appliance evidence gathering next)

## Steps

| # | Step | Status |
|---|------|--------|
| 0 | Local memory check (known_issues / debugging / procedures) | DONE — empty templates, no reuse |
| 1 | Read `_xenstore.py` (full) + D1 diff `9237fa4..cc1671a` | DONE |
| 2 | Read `_direct_mount_manager.py` monitor/worker paths | DONE |
| 3 | Library-wide audit of XenStore write/watch callers | DONE — 1 write in lib (`_xenstore.py:205`); rest reads/watches |
| 4 | Read Dom0 `inputs_proxy.py` boot EEXIST path | DONE |
| 5 | Confirm appliance domid mapping (xl list -l JSON) | DONE — dom1=sys-usb, dom2=gui, dom5=clamav, dom6=eset |
| 6 | Determine Xen version on appliance (`xl version` failed) | PENDING — try `/proc/xen/caps`, `apk info`, dmesg |
| 7 | Fetch `xs_daemon.c` at matching ref: rate-limit threshold, counted ops (watch? txn?), duplicate-watch EEXIST semantics | PENDING (blocked by #6) |
| 8 | EXP-001: Dom0 `/var/log/messages` full storm-window xenstored lines (13:20–14:11) → logs/ | PENDING |
| 9 | EXP-002: av-DomU (dom5/dom6) `system.log` EEXIST evidence in storm window (console protocol) → logs/ | PENDING |
| 10 | Pin sustained-write loop source: sys-usb channel-restart rate in storm window (Dom0 messages/system.log) | PENDING |
| 11 | Reconcile three regimes (boot EEXIST 48× / 40-min storm / post-restart single onset) | PENDING |
| 12 | Q3: hang mechanism ranking (vCPU starvation vs hvc0/kernel wedge vs FUSE) | PENDING |
| 13 | Q4: patch-level fix + verification plan | PENDING |
| 14 | `report.md` + chat summary | PENDING |

## Environment constraints
- READ-ONLY: no restarts, no triggers, no appliance/code changes.
- Appliance: `. ~/.config/safecor-test/saphir.env && export SSHPASS="$SAPHIR_PASS" && sshpass -e ssh "$SAPHIR_USER@$SAPHIR_HOST" "<cmd>"` (Dom0 `sudo -n` for protected files).
- DomU console: one at a time; `pkill -f 'xl consol[e]'` first; scripted stdin with sleeps; base64-encode locally → decode+run remotely.
- Clock skew: Dom0 ≈ +16 min vs DomU.
