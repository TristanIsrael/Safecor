# REPORT — `DISK_STATE` contract & `DirectMountManager` structure

**Investigation ID:** `disk-state-dm-remount-contract`
**Workspace:** `.opencode/investigations/disk-state-dm-remount-contract/`
**Status:** COMPLETED (analysis only — no code changes, no solution design)
**Root-cause status:** N/A (documentation task; prior root cause re-verified, §6)

> Purpose: document, with file + line numbers, the `DISK_STATE` MQTT contract,
> the DomU `DirectMountManager` subscription structure, and its remount
> structure, to enable a precise implementation plan for a DomU-side
> `DISK_STATE`-triggered sshfs remount. **Facts only — the solution is not
> designed here.**

---

## 1. Problem statement

The DomU `DirectMountManager` currently remounts its sshfs `/media/usb` mount
**only** when the sshfs process dies (the watchdog). On a USB **unplug**, the
sys-usb mdev hook kills the server-side SFTP sessions, but the vchan close is
**not** propagated to the DomU, so sshfs hangs and the watchdog never fires —
leaving a stale, dead mount (prior investigation
`usb-replug-sshfs-stale`, C1/C2). The chosen fix direction (user decision) is
for the DomU to subscribe to `DISK_STATE` and remount on notification. This
report documents the exact contract and the manager structure that a plan must
build on.

## 2. Environment & versions

- Working tree: `/Users/tristanisrael/Documents/Sources/Safecor` (current
  branch, read directly; no git commands).
- Python 3.9+ (3.11 dev); Alpine Linux + Xen; x86_64.
- Dom0: central mosquitto broker (UNIX socket). DomU: local mosquitto broker
  bridged to Dom0 over the vchan `msg` channel.
- Baseline: prior workspace `usb-replug-sshfs-stale/FINDINGS.md` (F1–F18).

## 3. Confirmed facts

### 3.1 The `DISK_STATE` MQTT contract

| Item | Value | Reference |
|------|-------|-----------|
| Topic constant | `Topics.DISK_STATE = f"{DISKS}/state"` | `_topics.py` L39 |
| Base groups | `SYSTEM="system"` (L16), `DISKS=f"{SYSTEM}/disks"` (L17) | `_topics.py` |
| **Full topic string** | **`system/disks/state`** | `_topics.py` L16/17/39; `docs/development/protocol.md` L277 |
| Message shape | **Notification** (bare topic, no `/request`/`/response`) | `docs/development/protocol.md` L11-15 |
| Payload builder | `NotificationFactory.create_notification_disk_state(disk: str, state: DiskState) -> dict` | `_notification_factory.py` L18-22 |
| **Payload shape** | `{"disk": <str>, "state": <str>}` | `_notification_factory.py` L22 |
| `disk` field | disk **label**, or `"NONAME"` (not mount point / device node) | `_disk_monitor.py` L52-56 |
| `state` field | a `DiskState` enum `.value` (string) | `_notification_factory.py` L22 |

**`DiskState` enum** (`_constants.py` L32-37):

| Member | Value |
|--------|-------|
| `UNKNOWN` | `"unknown"` |
| `CONNECTED` | `"connected"` |
| `DISCONNECTED` | `"disconnected"` |
| `MOUNTED` | `"mounted"` |
| `UNMOUNTED` | `"unmounted"` |

> For **physical USB disks** only `CONNECTED`/`DISCONNECTED` are ever
> published. `MOUNTED`/`UNMOUNTED` are used only for **archive file mounts**
> (a different use case, §3.2).

### 3.2 Publishers of `DISK_STATE`

| Publisher | States | Reference |
|-----------|--------|-----------|
| `DiskMonitor` (sys-usb, **physical disks**) | `CONNECTED` on partition `add` (L64-67); `DISCONNECTED` on partition `remove` if tracked (L78-81) | `_disk_monitor.py` L49-81 |
| `Api` (programmatic, "internal use only") | `notify_disk_added`→`CONNECTED` (L668-677); `notify_disk_removed`→`DISCONNECTED` (L679-688) | `_api.py` |
| `SysUsbController` archive handlers (**not** physical disks) | `MOUNT_FILE`→`MOUNTED` (L1895-1898); `UNMOUNT`→`UNMOUNTED` (L1931-1934) | `_sys_usb_controller.py` |
| Emulator mock (test) | `attach_disk`→`CONNECTED` (L87-103); archive mount→`MOUNTED` (L435-438) | `mock_sys_usb.py` |

`DiskMonitor` notes:
- Instantiated by `SysUsbController` on `/media/usb`, thread-started
  (`_sys_usb_controller.py` L794-795).
- `mount_point = device.device_node` (L57, L70) is the internal dict key; the
  payload carries `disk_name` (the label).
- **No debounce / delay** — publish is immediate on the uevent.

### 3.3 Broadcast scope (does a DomU actually receive it?)

- **Yes — full bidirectional bridge, no filtering.**
- The DomU local mosquitto broker bridges **all topics, both directions, QoS 0**:
  `setup-vchan.sh` L104-107 — `connection safecor-$MY_NAME-bridge`,
  `address 127.0.0.1:$MQTT_BRIDGE_PORT`, **`topic # both 0`** (L107).
- **No ACL / topic filter:** Dom0 `mosquitto.conf` L19 `allow_anonymous true`,
  no ACL file.
- DomU clients connect to the local broker UNIX socket
  `/var/run/safecor/mqtt.sock` (`Constants.MQTT_VCHAN_SOCKET`,
  `_constants.py` L62) via `MqttFactory.create_mqtt_client_domu`
  (`_mqtt_factory.py` L14-17).
- **Conclusion (confirmed):** a Dom0-published `system/disks/state` is
  delivered to any DomU subscriber of that topic.

### 3.4 Existing consumer pattern (to mirror)

- `ApiHelper` (`_api_helper.py`) is the helper product apps use to read a
  `DISK_STATE` payload:
  - `get_disk_name(payload)` (L28-38) → `payload.get("disk", "")`.
  - `get_disk_state(payload)` (L40-66) → `DiskState`.
  - Docstring example (L22-24): `if topic == Topics.DISK_STATE: ...`.
- **`DirectMountManager` has no `DISK_STATE` consumer** (grep: zero matches in
  `_direct_mount_manager.py`). (Prior F9.)

### 3.5 `DirectMountManager` subscription structure

**Process model.** Runs in its own process (openrc `direct-mount`,
`direct-mount.initd` L14-26; launcher `start-direct-mount.py` L20-22).
`run()` (`_direct_mount_manager.py` L199-219): installs SIGTERM/SIGINT
handlers (L206-207); `__running=True` (L209);
`__api.add_ready_callback(self.__on_ready)` (L210);
`__api.add_message_callback(self.__on_message)` (L211);
`__api.start(MqttFactory.create_mqtt_client_domu("direct-mount-manager"))`
(L212); starts worker thread `dm-worker` (L214-216); main loop
`while self.__running: time.sleep(1)` (L218-219).

**Current subscriptions** — `__on_ready` (L246-259), runs once on MQTT connect:

```
L255:  self.__api.subscribe(f"{Topics.MY_CONFIG}/response")
L256:  self.__api.subscribe(f"{Topics.DISCOVER_COMPONENTS}/response")
L257:  self.__api.discover_components()
L258:  if self.__mount_mode is None and not self.__disabled:
L259:      self.__query_my_config()
```

These are the **only two** subscriptions; `DISK_STATE` is **not** subscribed.

**Message dispatch** — `__on_message(topic, payload)` (L261-269), on the paho
network-loop thread:

```
L263:  if topic == f"{Topics.MY_CONFIG}/response":
L264:      self.__on_my_config_response(payload)
L265:      return
L267:  if topic == f"{Topics.DISCOVER_COMPONENTS}/response":
L268:      self.__on_components_response(payload)
L269:      return
```

**Any other topic (including `DISK_STATE`) falls through and is silently
ignored.** This is the single dispatch point a new subscription would attach
to.

**Threading model** (all in `_direct_mount_manager.py`):

| Thread | Role | Reference |
|--------|------|-----------|
| Main (`run`) | sleeps until `__running` is False | L199-219 |
| MQTT callback (paho network loop) | `__on_ready`, `__on_message` — "fast, NFR-1: state updates only, the mount work is delegated to the worker thread" | L242-269 |
| Worker `dm-worker` (`__worker_loop`) | does the mount work; woken by `__work_event` (1 s timeout) | L369-386 |
| Watchdog `dm-watchdog` (`__watchdog`) | blocks on `proc.wait()` | L431-451 |
| XenStore reader (`__xs_monitor`) | channel watch callback (flag-only) | L542-562 |

**Pattern:** MQTT callbacks set state + `__work_event.set()`; the worker does
the actual mount/unmount. A new `DISK_STATE` handler must follow this (state
update in the callback, work in the worker).

**State management** — `__init__` (L148-177): `__mounted` (L149),
`__sshfs_process` (L150), `__mount_mode` (L151), `__component_state` (L152),
`__disabled` (L153), `__running` (L154), `__requery_done` (L155),
`__channel_identity` (L163), `__identity_change_requested` (L164),
`__channel_monitor_active` (L165), `__xs`/`__xs_monitor` (L171-172), `__api`
(L174), `__components` (L175), `__work_event` (L176), `__my_config_event`
(L177).

**Locking:** **none** (grep: zero `Lock`/`RLock`/`Semaphore`). The worker
thread is the sole executor of mount work; state flags are shared across
threads without explicit locking (GIL + single-worker pattern).

### 3.6 Remount structure

**The three existing triggers** (all in `_direct_mount_manager.py`):

| Trigger | Fires when | Action | Reference |
|---------|-----------|--------|-----------|
| Component-state | `safecor_direct_mount` state changes | `OFF`→unmount (L400-404); `READY`+mode known+not mounted→mount+capture identity+start watchdog (L406-423) | `__do_work` L388-423 |
| Watchdog | sshfs process dies | unmount residual, clear handle, `__mounted=False`, `__work_event.set()` → worker remounts. **The single remount point.** | `__watchdog` L431-451 |
| Channel-identity | SFTP channel node identity changes (sys-usb restart) | `channel_identity_action`→`"kill"` → kill sshfs process group → remount. **Does not fire on a plain replug.** | `__handle_identity_change` L564-581; `channel_identity_action` L66-121; `__kill_sshfs_for_identity_change` L647-686 |

**Mount / unmount mechanics:**

| Function | Behavior | Reference |
|----------|----------|-----------|
| `__mount` | `makedirs`; `subprocess.Popen(["sshfs","-f","-o",opts,f"none:/media/usb",mp], stdout=DEVNULL, stderr=DEVNULL, start_new_session=True)`; `time.sleep(2)`; success iff `poll() is None` | L775-817 |
| `__sshfs_opts` | `ssh_command=/usr/local/bin/vchan-sftp,noexec,nosuid,nodev,default_permissions,max_read=131072` (+`,ro` if RO). **No `reconnect`** (issue #280) | L727-748 |
| `__unmount_mount` | terminate+wait(10) (kill on timeout) the sshfs proc; `__unmount()`; `__mounted=False` | L711-725 |
| `__unmount` | `fusermount -u /media/usb` (timeout 10); fallback `umount` | L819-828 |
| `stop` | `__running=False`; `__stop_channel_monitor()`; `__unmount_mount()`; `__api.stop()`; `__work_event.set()` | L221-234 |
| `__generate_vchan_script` | writes `/usr/local/bin/vchan-sftp` (a `vchan-socket-proxy -m client ...` wrapper) | L750-773 |

`VCHAN_SFTP_SCRIPT_PATH = "/usr/local/bin/vchan-sftp"` (L57). The sshfs mount
is of the **whole `/media/usb` directory** and **stays mounted whether or not
a disk is connected** (module docstring L21-23; `Constants.USB_MOUNT_POINT =
"/media/usb"`, `_constants.py` L75).

## 4. Inferred / carried facts (not re-derived here)

- **P1.** On unplug the session kill does **not** reliably kill the DomU sshfs:
  the vchan close is not propagated, sshfs hangs, the watchdog never fires.
  (Prior `usb-replug-sshfs-stale` C1/C2; **static analysis, not re-executed** —
  prior U2.)
- **P2.** The channel-identity monitor and the mdev-kill chain are two
  orthogonal self-heal paths converging on the same watchdog remount point.
  (Prior I2.)
- **P3.** The design deliberately trades a brief unavailability window for
  correctness (in-place `reconnect` was measured to deadlock the mount after a
  replug — prior F11 / F23-2). (Prior I3.)

## 5. Coexistence / race observations (facts about the existing structure)

These are observations about how a new `DISK_STATE` trigger would coexist with
the existing triggers — **not a design**:

- **R1.** All existing triggers funnel into the worker's `__do_work` (via
  `__work_event.set()`) or directly mutate `__mounted`/`__sshfs_process`. A
  `DISK_STATE` trigger would be a **fourth** path into the same state and must
  follow the same callback→worker pattern to avoid a new concurrent-execution
  path.
- **R2.** `__unmount_mount` is called from `stop()` (L225), which runs on the
  **main thread** (signal handler, L236-240) **or** the worker thread
  (disabled path, L393-396). With no lock, it can in principle be invoked from
  two threads; a new trigger must not add a third concurrent caller.
- **R3.** On unplug the mdev hook kills the SFTP sessions
  (`mdev-usb-storage.sh` L136, via `umount_with_retry`) **and** `DiskMonitor`
  publishes `DISCONNECTED` — two **independent** uevent-driven paths. The
  `DISCONNECTED` notification is the reliable signal; the session kill is not
  (P1).
- **R4.** On plug the mdev hook mounts the disk **first**, then `DiskMonitor`
  publishes `CONNECTED`. The DomU sshfs mount is already "up" (`__mounted=True`)
  but may point at a stale/empty view (the mount is of the directory and
  persists across plug/unplug, §3.6).
- **R5.** The `DISK_STATE` `disk` field is a **label**, not a mount point; the
  DomU sshfs mount is of the **whole directory**, not per-disk — the DomU
  cannot map a label to a sub-mount and would treat any `DISK_STATE` as "the
  USB storage changed."
- **R6.** There is **no "current disk state" query** to recover a missed
  notification. `LIST_DISKS` (`get_disks_list`, `_api.py` L349-355) lists mount
  **point names** (`_file_helper.py` L28-46), not states. A DomU that
  subscribes late (after a `DISCONNECTED` was published) would miss it.
  (Contrast: the component-state subscribe-after-publish race is handled by a
  one-shot `discover_components` in `__on_ready`, L257, and a bounded
  my_config re-query, L300-312.)

## 6. Discrepancy with the prior investigation (important)

- `mdev-usb-storage.sh` was **modified after** the prior investigation
  (FINDINGS.md mtime Dec 10 21:31:19; hook mtime Dec 10 21:59:34).
- Prior F3 stated the hook "ends with an **unconditional** `kill_sessions`
  (L252) on **every** USB event." **Current:** the final unconditional refresh
  is **commented out** (`#kill_sessions`, L255). The `add` (L225) and `change`
  (L232) branches still call `kill_sessions` after mount; the `remove` branch
  (L226-227) only calls `unmount_disk`.
- **Net effect on unplug is unchanged:** `unmount_disk` (L205-220) →
  `umount_with_retry` (L207) → `kill_sessions` (L136, kill-first, 3× retry).
  Sessions are still killed on unplug, so the prior root cause (P1) **still
  holds** in the current tree.

## 7. Remaining uncertainties / limitations

- **U1.** This is a **static analysis** of the current working tree. The
  unplug hang (P1) was established by the prior investigation and is not
  re-executed here.
- **U2.** The exact ordering/latency between the mdev hook's session kill and
  the `DiskMonitor` `DISCONNECTED` publish on unplug is not measured (both are
  uevent-driven; relative timing is not asserted).
- **U3.** Whether a real product ever relies on `MOUNTED`/`UNMOUNTED`
  `DISK_STATE` for archive mounts in a way that would collide with a physical
  disk `CONNECTED`/`DISCONNECTED` on the same topic is not assessed (out of
  scope; documented as a fact in §3.2).

## 8. Recommended next actions

- Proceed to the **implementation plan** for the DomU `DISK_STATE`-triggered
  remount. The facts in §3.5 (subscription + dispatch + threading) and §3.6
  (remount mechanics) are the attachment points; the coexistence observations
  in §5 are the constraints a plan must respect.
- If the plan wants to recover from a missed `DISCONNECTED` (R6), note that no
  "current disk state" query exists today — only `LIST_DISKS` (mount-point
  names). Any such recovery would be a **new** protocol addition.

## 9. Artifact references

- This report: `.opencode/investigations/disk-state-dm-remount-contract/REPORT.md`
- Findings (tagged C/P/O): `.../FINDINGS.md`
- Objective / plan / commands: `.../OBJECTIVE.md`, `.../PLAN.md`, `.../COMMANDS.md`
- Prior baseline: `.opencode/investigations/usb-replug-sshfs-stale/FINDINGS.md` (F1–F18)

**Key source files:**
- `python/lib/src/safecor/_direct_mount_manager.py` (828 lines) — the manager.
- `python/lib/src/safecor/_topics.py` (L16/17/39), `_constants.py` (L32-37, L62, L75),
  `_notification_factory.py` (L18-22), `_disk_monitor.py` (L49-81),
  `_api.py` (L349-355, L668-688), `_api_helper.py` (L28-66),
  `_sys_usb_controller.py` (L794-795, L1895-1898, L1931-1934),
  `_mqtt_factory.py` (L14-17), `_file_helper.py` (L28-46).
- `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` (L85-151, L205-257).
- `setup/packages/safecor/safecor-domu-base/scripts/setup-vchan.sh` (L104-107).
- `docs/development/protocol.md` (L11-15, L277).
