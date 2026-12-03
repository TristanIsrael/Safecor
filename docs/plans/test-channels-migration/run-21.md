# Run 21

Dedicated hardware validation of the **XenStore class integration** (#275, mechanism level) — kept separate from the end-to-end self-heal scenarios of [run 20](run-20.md).

The fix under test (on `version-2`, **not yet pushed**):

- **#275 (XenStore mechanism)** — every xenstore access in the library and in the Dom0 vchan tunnel manager now goes through the `safecor` library's **`XenStore` class** (Xen Python bindings over libxenstore, i.e. `xs_open(0)` + the `/dev/xen/xenbus` device): no `xenstore-read`/`xenstore-write`/`xenstore-ls` subprocesses are spawned anywhere, and the `doas` grant `conf/doas-svc-vchan-tunnels.conf` is **removed** (the `svc-vchan-tunnels` user already has read/write on the `/local/domain/system` subtree through `set-xenstore-permissions.sh`).

Purpose: prove that the XenStore integration works end-to-end on the appliance (Dom0 + DomUs) — the bindings open the device, the per-domain grants are sufficient, and each migrated call site returns the right values — **before** relying on it in the run-20 end-to-end scenarios.

Preparation:
- [x] Rebuild **`safecor-lib`** and **`safecor-core`** from the `version-2` tip (no version bump). `safecor-lib` carries the `XenStore` class and the migrated call sites; `safecor-core` carries `create-vchan-tunnels.py` (rewritten, recalculated sha512) **without** the doas conf.
  - Rebuilt `safecor-lib` only
- [ ] Install `safecor-lib` on **Dom0**, **sys-usb** and the business DomUs (version consistency); install `safecor-core` on **Dom0**.
  - Full reinstall
- [ ] **Restart the running `sys-usb` controller** (`/etc/init.d/…` or `kill` + openrc respawn) so it picks up the new domid-read path — a running process keeps the old code until restarted.
- [x] Full cold reboot in debug mode with a USB disk connected before boot.

## 1. The XenStore bindings open the device (both sides)

- [x] On Dom0: `ls -l /dev/xen/xenbus` → `crw-r----- root safecor` (640) (the xenstore access node, group `safecor`).
  - KO `crw-rw----    1 root     root       10, 257 Nov 30 22:17 /dev/xen/xenbus`
- [x] (New) The raw binding API surface matches what the library calls (the run-20 guard): on Dom0,
      `python3 -c "import xen.lowlevel.xs as x; print([m for m in dir(x.xs()) if not m.startswith('_')])"`
      → includes `read`, `ls`, `write`, `watch`, `read_watch`, `transaction_start`, `transaction_end` (the binding has **no** `read_dir` — the method whose absence broke run 20).
- [x] (New) The `ls`/`read` semantics: on Dom0,
      `python3 -c "import xen.lowlevel.xs as x; h=x.xs(); t=h.transaction_start(); print('ls ok ->', repr(h.ls(t, '/local/domain'))); print('ls miss ->', repr(h.ls(t, '/nonexistent'))); print('read ->', repr(h.read(t, '/local/domain/0/domid'))); h.transaction_end(t)"`
      → `ls` returns the list of child names (`str`) or `None` when the node does not exist (no exception); `read` returns `bytes`.
  - OK
```
ls ok -> ['0', 'system', '1', '2', '3', '4']
ls miss -> None
read -> b'0'
```
- [x] On Dom0, as a `safecor`-group user: `python3 -c "from safecor import XenStore; xs=XenStore(); print(xs.read_path('/local/domain/0/domid'))"` → prints `0`.
  - OK
- [x] On **sys-usb**: same one-liner → `0` (Dom0's domid is readable in the shared tree) — proves the DomU→xenbus path works for a non-root service user.
  - `/local/domain/0/domid` is not readable from `sys-usb` and is not supposed to be.
- [x] On **sys-usb**: `python3 -c "from safecor import XenStore; xs=XenStore(); print(xs.read('system','domids/sys-usb'))"` → the sys-usb domid (matches `xl domid sys-usb` on Dom0).
  - OK

## 2. No CLI subprocesses, no doas (attack surface)

- [x] On Dom0: `ls /etc/doas.d/` → **no** `svc-vchan-tunnels.conf` (the other confs — `svc-orchestrator`, `svc-safecor-controller` — are still there).
  - KO. The file `/etc/doas.d/svc-vchan-tunnels.conf` is still present (maybe from an older install) -> It should be removed on package remove
- [x] With all channels running: `ps ax -o user,args | grep -E "xenstore-(read|write|ls)" | grep -v grep` → **no process** (nothing in the migrated flow spawns the CLI; `reboot-domain.sh` is not running at idle).
  - OK
- [x] `create-vchan-tunnels` service is `up` (openrc status) and its discovery loop is running (log line `vchan-tunnels: starting discovery loop` on boot, no error loop).
  - OK

## 3. Migrated call sites return the right values

- [x] On a DomU (e.g. sys-usb): `python3 -c "from safecor import System; s=System(); print(s.get_screen_width(), s.get_screen_height(), s.get_screen_rotation())"` → the product geometry (matches the run-20 §1 baseline; no `0 0 0` fallback).
  - OK
- [x] On Dom0: `python3 -c "from safecor import System; print(System().get_current_domid())"` → `0`.
  - OK
- [x] On **sys-usb**: the direct-mount channels start on their own (run-20 §1 probe) — the controller resolved the domids through `XenStore().read("system", "domids/<name>")` (the migrated `__read_cached_domid`), not the removed `System.get_domain_domid`.
  - OK
- [x] `python3 -c "import safecor; print(hasattr(safecor, 'XenStore'), hasattr(safecor.System, 'get_domain_domid'))"` on Dom0 and sys-usb → `True False` (class exported, old method gone).
  - OK on `Dom0`
  - OK on `sys-usb`

## 4. The discovery loop self-heals through XenStore (mechanism cross-check)

- [x] On Dom0, for each domain `<name>`: `xl domid <name>` equals `xenstore-read /local/domain/system/domids/<name>` (the cache is consistent at boot — same check as run-20 §1, expected via the new code path).
  - OK
- [x] Restart **sys-usb** via the API (non-forced). Within a few seconds on Dom0: the `create-vchan-tunnels` log shows `domid <old> -> <new> (self-heal for sys-usb)`, the cache now equals `xl domid sys-usb`, and the three vchan servers (msg/input/tty) are re-pinned on the **new** domid.
  - The log file is empty 
  - The input vchan is OK
  - The msg vchan is OK
  - The direct mounts are KO
    - In a DomU, the vchan-socket-proxy is targetting the correct domid of `sys-usb` (5 instead of 1)
    - The `sshfs` process has not been restarted, its PID is lower that the `vchan-socket-proxy`'s
    - I killed `sshfs` and it restarted automatically -> The mount point went back
- [x] No `doas`/permission error for `svc-vchan-tunnels` in the logs around the self-heal (the write-back is a plain `XenStore.write` over the already-granted subtree).
  - OK

## 5. Verdict

- [x] All of §1–§4 green → the XenStore integration is validated; run 20's end-to-end scenarios (OFF path, business reboot, Saphir simultaneous reboot) can rely on it.
 - KO
- [x] Any failure → record the probe output, the failing call site and the log lines; the mechanism is not validated (run 20 must not be started on top of it).

## Remarks

- One of the domains keeps sending a query on the topic `system/topology/my_config/request` and the following answer is sent
```
{"product_name": "Saphir", "use_usb": 1, "repository_disabled": false, "domains": [{"name": "sys-usb", "domain_type": 1, "direct_mount": false}, {"name": "saphir-gui", "domain_type": 2, "direct_mount": false}, {"name": "saphir-av-clamav", "domain_type": 2, "direct_mount": {"mode": "ro"}}, {"name": "saphir-av-eset", "domain_type": 2, "direct_mount": {"mode": "ro"}}], "direct_mount_domains": ["saphir-av-clamav", "saphir-av-eset"], "screen": {"width": 800, "height": 1280, "rotation": 90, "enabled": 1, "default_focus": "saphir-gui"}, "languages": [], "default_language": "en", "pci_blacklist": []}
```
  - I noticed that during the `sys-usb` domain restart the request stopped. After `sys-usb` restarted, the messages flood resumed.
