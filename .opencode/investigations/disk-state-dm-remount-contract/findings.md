# FINDINGS

Concise observations. All items tagged **C** are confirmed from the current
working tree (file + line). Items tagged **P** are carried from the prior
investigation `usb-replug-sshfs-stale/FINDINGS.md` (referenced, not
re-derived). Items tagged **O** are evidence-based observations about
coexistence (not a designed solution).

## 1. DISK_STATE MQTT contract (C)

- **C1.** Topic: `Topics.DISK_STATE = f"{DISKS}/state"`
  (`_topics.py` L39); `DISKS = f"{SYSTEM}/disks"` (L17); `SYSTEM = "system"`
  (L16) → full string **`system/disks/state`**. Corroborated by
  `docs/development/protocol.md` L277.
- **C2.** Payload built by
  `NotificationFactory.create_notification_disk_state(disk: str, state: DiskState)`
  (`_notification_factory.py` L18-22) → `{"disk": disk, "state": state.value}`
  (L22). Two string fields.
- **C3.** `disk` = the disk **label** or `"NONAME"` (not the mount point /
  device node). See `_disk_monitor.py` L52-56.
- **C4.** `DiskState` enum (`_constants.py` L32-37):
  `UNKNOWN="unknown"`, `CONNECTED="connected"`, `DISCONNECTED="disconnected"`,
  `MOUNTED="mounted"`, `UNMOUNTED="unmounted"`.
- **C5.** For **physical USB disks** only `CONNECTED` / `DISCONNECTED` are
  published (by `DiskMonitor`). `MOUNTED` / `UNMOUNTED` are published only for
  **archive file mounts** (a different use case).

### Publishers (C)

- **C6.** `DiskMonitor` (sys-usb, physical disks) — `_disk_monitor.py` L49-81:
  - `add` (partition) → `CONNECTED` (L64-67).
  - `remove` (partition, if in `self.__disks`) → `DISCONNECTED` (L78-81).
  - `mount_point = device.device_node` (L57, L70) is the dict key; the payload
    uses `disk_name` (the label).
  - **No debounce / delay** — publish is immediate on the uevent.
  - Instantiated by `SysUsbController` on `/media/usb`
    (`_sys_usb_controller.py` L794-795, thread-started).
- **C7.** `Api` (programmatic, "internal use only") — `_api.py`:
  - `notify_disk_added(disk)` (L668-677) → `CONNECTED`.
  - `notify_disk_removed(disk)` (L679-688) → `DISCONNECTED`.
- **C8.** `SysUsbController` archive handlers (NOT physical disks) —
  `_sys_usb_controller.py`: `MOUNT_FILE` → `MOUNTED` (L1895-1898);
  `UNMOUNT` → `UNMOUNTED` (L1931-1934).
- **C9.** Emulator mock (test) — `mock_sys_usb.py`: `attach_disk` → `CONNECTED`
  (L87-103); archive mount → `MOUNTED` (L435-438); unmount → `UNMOUNTED`.

### Broadcast scope (C)

- **C10.** The DomU local mosquitto broker bridges **all topics, both
  directions, QoS 0**: `setup-vchan.sh` L104-107
  (`connection safecor-$MY_NAME-bridge`, `address 127.0.0.1:$MQTT_BRIDGE_PORT`,
  **`topic # both 0`** at L107). `#` = all topics, `both` = bidirectional.
- **C11.** **No ACL / topic filtering.** Dom0 `mosquitto.conf` L19
  `allow_anonymous true`, no ACL file. A Dom0-published `system/disks/state`
  is delivered to any DomU subscriber of that topic.
- **C12.** DomU client connects to the local broker UNIX socket
  `/var/run/safecor/mqtt.sock` (`Constants.MQTT_VCHAN_SOCKET`,
  `_constants.py` L62) via `MqttFactory.create_mqtt_client_domu`
  (`_mqtt_factory.py` L14-17).

### Existing consumer pattern (C)

- **C13.** `ApiHelper` (`_api_helper.py`) is the helper for product apps to
  read a `DISK_STATE` payload: `get_disk_name(payload)` (L28-38) →
  `payload.get("disk", "")`; `get_disk_state(payload)` (L40-66) → `DiskState`.
  Docstring example (L22-24): `if topic == Topics.DISK_STATE: ...`.
- **C14.** **No consumer in `DirectMountManager`** (grep: zero matches for
  `DISK_STATE` in `_direct_mount_manager.py`). (Prior F9.)

## 2. DirectMountManager subscription structure (C)

- **C15.** Runs in its own process (openrc `direct-mount`,
  `direct-mount.initd` L14-26; launcher `start-direct-mount.py` L20-22).
- **C16.** `run()` (`_direct_mount_manager.py` L199-219): SIGTERM/SIGINT
  handlers (L206-207); `__running=True` (L209);
  `__api.add_ready_callback(self.__on_ready)` (L210);
  `__api.add_message_callback(self.__on_message)` (L211);
  `__api.start(MqttFactory.create_mqtt_client_domu("direct-mount-manager"))`
  (L212); worker thread `dm-worker` (L214-216); main loop
  `while self.__running: time.sleep(1)` (L218-219).
- **C17.** **Current subscriptions** — `__on_ready` (L246-259), runs once on
  MQTT connect:
  - **L255:** `self.__api.subscribe(f"{Topics.MY_CONFIG}/response")`
  - **L256:** `self.__api.subscribe(f"{Topics.DISCOVER_COMPONENTS}/response")`
  - L257: `self.__api.discover_components()`
  - L258-259: if `__mount_mode is None and not __disabled`: `__query_my_config()`
  - These are the **only two** subscriptions. `DISK_STATE` is **not**
    subscribed. (Prior F9.)
- **C18.** **Message dispatch** — `__on_message(topic, payload)` (L261-269),
  runs on the paho network-loop thread:
  - L263-265: `if topic == f"{Topics.MY_CONFIG}/response": __on_my_config_response(payload); return`
  - L267-269: `if topic == f"{Topics.DISCOVER_COMPONENTS}/response": __on_components_response(payload); return`
  - **Any other topic (incl. `DISK_STATE`) falls through and is silently
    ignored.** This is the single dispatch point.
- **C19.** **Threading model:**
  - Main thread (`run`): sleeps until `__running` is False.
  - MQTT callback thread (paho network loop): `__on_ready`, `__on_message` —
    "fast, NFR-1: state updates only, the mount work is delegated to the
    worker thread" (L242-244).
  - Worker thread `dm-worker` (`__worker_loop`, L369-386): does the mount
    work; woken by `__work_event` (1 s timeout, L371).
  - Watchdog thread `dm-watchdog` (`__watchdog`, L431-451): blocks on
    `proc.wait()`.
  - XenStore reader thread (`__xs_monitor`): channel watch callback
    (flag-only, L542-562).
  - Pattern: callbacks set state + `__work_event.set()`; the worker does the
    mount/unmount.
- **C20.** **State management** — `__init__` (L148-177): `__mounted` (L149),
  `__sshfs_process` (L150), `__mount_mode` (L151), `__component_state` (L152),
  `__disabled` (L153), `__running` (L154), `__requery_done` (L155),
  `__channel_identity` (L163), `__identity_change_requested` (L164),
  `__channel_monitor_active` (L165), `__xs`/`__xs_monitor` (L171-172),
  `__api` (L174), `__components` (L175), `__work_event` (L176),
  `__my_config_event` (L177).
- **C21.** **No lock object** (grep: zero `Lock`/`RLock`/`Semaphore`). The
  worker thread is the sole executor of mount work; state flags are
  read/written across threads without explicit locking (GIL + single-worker
  pattern).

## 3. Remount structure (C)

### The three existing triggers

- **C22.** **Component-state trigger** — `__do_work` (L388-423):
  - `OFF` (L400-404): if `__mounted or __sshfs_process is not None` →
    `__unmount_mount()`.
  - `READY` + `__mount_mode is not None` + `not __mounted` (L406-423):
    `__generate_vchan_script()` + `__mount()` → `__mounted=True` +
    `__capture_channel_identity()` + `__start_watchdog()`.
- **C23.** **Watchdog trigger** — `__watchdog` (L431-451): blocks on
  `proc.wait()` (L435); on death (while running, not disabled, component not
  OFF): `__unmount()` (L447), `__sshfs_process=None` (L448),
  `__mounted=False` (L450), `__work_event.set()` (L451) → worker remounts.
  It is the **single remount point**. (Prior F10.)
- **C24.** **Channel-identity trigger** — `__handle_identity_change`
  (L564-581): on XenStore watch event (flag-only `__on_channel_event`,
  L542-562); worker re-reads snapshot, `channel_identity_action` (L66-121)
  returns `"kill"` → `__kill_sshfs_for_identity_change` (L647-686) → kills the
  sshfs process group → watchdog/worker remounts. Does **not** fire on a plain
  replug. (Prior F12, C3.)

### Mount / unmount mechanics

- **C25.** `__mount` (L775-817): `makedirs` (L778-782);
  `subprocess.Popen(["sshfs", "-f", "-o", self.__sshfs_opts(),
  f"none:{Constants.USB_MOUNT_POINT}", mount_point], stdout=DEVNULL,
  stderr=DEVNULL, start_new_session=True)` (L789-801); `time.sleep(2)` (L808);
  `if __sshfs_process.poll() is None: return True` (L809-810); else log +
  `__sshfs_process=None` + `return False` (L812-817).
- **C26.** `__sshfs_opts` (L727-748):
  `ssh_command={VCHAN_SFTP_SCRIPT_PATH},noexec,nosuid,nodev,
  default_permissions,max_read=131072` (L742-745); `+ ",ro"` if RO (L746-747).
  **No `reconnect`** (issue #280) — docstring L730-740. (Prior F11.)
- **C27.** `__unmount_mount` (L711-725): if `__sshfs_process` not None →
  `terminate()` + `wait(timeout=10)`, on timeout `kill()` (L713-722), set None;
  `__unmount()` (L724); `__mounted=False` (L725).
- **C28.** `__unmount` (L819-828): `subprocess.run(["fusermount", "-u",
  mount_point], timeout=10)` (L823); on exception try `umount` (L824-828).
- **C29.** `stop` (L221-234): `__running=False` (L223);
  `__stop_channel_monitor()` (L224); `__unmount_mount()` (L225); log
  "unmounted" (L226); `__api.stop()` best-effort (L228-231);
  `__work_event.set()` (L234).
- **C30.** `VCHAN_SFTP_SCRIPT_PATH = "/usr/local/bin/vchan-sftp"` (L57);
  generated by `__generate_vchan_script` (L750-773) → a shell script running
  `vchan-socket-proxy -m client $(xenstore-read
  /local/domain/system/domids/sys-usb) /local/domain/system/vchan/$(hostname)/sftp -`.
- **C31.** The sshfs mount is of the **whole `/media/usb` directory** (a FUSE
  mount of sys-usb's `/media/usb`), and it **stays mounted whether or not a
  disk is connected** (module docstring L21-23). `Constants.USB_MOUNT_POINT =
  "/media/usb"` (`_constants.py` L75).

## 4. Coexistence / race observations (O)

- **O1.** All existing triggers (component-state, watchdog, channel-identity)
  funnel into the worker's `__do_work` (via `__work_event.set()`) or directly
  mutate `__mounted` / `__sshfs_process`. A `DISK_STATE` trigger would be a
  **fourth** path into the same state, and must follow the same pattern
  (state update in the MQTT callback, work in the worker) to avoid a new
  concurrent-execution path.
- **O2.** `__unmount_mount` is called from `stop()` (L225), which runs on the
  **main thread** (signal handler, L236-240) **or** the worker thread
  (disabled path, L393-396). With no lock, `__unmount_mount` can in principle
  be invoked from two threads. A new trigger that does remount work must not
  add a third concurrent caller.
- **O3.** On unplug, the sys-usb mdev hook kills the SFTP sessions (via
  `umount_with_retry`'s kill-first, `mdev-usb-storage.sh` L136) **and** the
  `DiskMonitor` publishes `DISCONNECTED`. These are **independent** (shell
  script vs. Python thread, both uevent-driven). The `DISCONNECTED`
  notification is the **reliable** signal; the session kill does **not**
  reliably kill the DomU sshfs (vchan close not propagated → sshfs hangs;
  prior investigation, static analysis U2).
- **O4.** On plug, the mdev hook mounts the disk **first**, then
  `DiskMonitor` publishes `CONNECTED`. The DomU's sshfs mount of `/media/usb`
  is already "up" (`__mounted=True`) but may point at a stale/empty view.
  (Factual: the mount is of the directory and persists across plug/unplug,
  C31.)
- **O5.** The `DISK_STATE` `disk` field is a **label**, not a mount point; the
  DomU sshfs mount is of the **whole directory**, not per-disk. The DomU
  cannot map a specific label to a sub-mount; it would treat any `DISK_STATE`
  as "the USB storage changed." (C3, C31.)
- **O6.** There is **no "current disk state" query** to recover from a missed
  notification. `LIST_DISKS` (`get_disks_list`, `_api.py` L349-355) lists mount
  **point names** (`_file_helper.py` L28-46), not states. A DomU that
  subscribes late (after a `DISCONNECTED` was published) would miss it.
  (Contrast: the component-state subscribe-after-publish race is handled by a
  one-shot `discover_components` in `__on_ready`, L257, and a bounded
  my_config re-query, L300-312.)

## 5. Discrepancy with the prior investigation (C)

- **C32.** `mdev-usb-storage.sh` was **modified after** the prior
  investigation (FINDINGS.md written Dec 10 21:31:19; hook mtime Dec 10
  21:59:34).
- **C33.** Prior F3: "the hook ends with an **unconditional** `kill_sessions`
  (L252) on **every** USB event." **Current:** the final unconditional refresh
  is **commented out** (`#kill_sessions`, L255). The `add` (L225) and
  `change` (L232) branches still call `kill_sessions` after mount; the
  `remove` branch (L226-227) only calls `unmount_disk`.
- **C34.** **Net effect on unplug is unchanged:** `unmount_disk` (L205-220) →
  `umount_with_retry` (L207) → `kill_sessions` (L136, kill-first, 3× retry).
  Sessions are still killed on unplug. The prior root cause (sessions killed
  on unplug, vchan close not propagated to the DomU, sshfs hangs, watchdog
  never fires) **still holds** in the current tree.
