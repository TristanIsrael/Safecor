# Core controller

> **Scope**: the Dom0-side command handler (`Dom0Controller`).
>
> **Last updated**: 2026-11-24
>
> **Main artifacts**: `start-safecor-core-controller.py`, `_dom0_controller.py` (`safecor` library).

The core controller is the control side for shared services: it runs on **Dom0**, connects to the central broker on `/tmp/mqtt-dom0.sock`, and answers the platform commands of the DomUs.

## What it serves

| Function group | Topics (selected) |
|----------------|-------------------|
| File API (repository) | `system/disks/{list_files,delete_file,file_fingerprint}` + `system/disks/repository_path` |
| Workflow | `system/workflow/{shutdown,restart_domain}` |
| System information | `system/info` (request/response) |
| Energy state | `system/energy/state` |
| Component discovery | `system/discover/components` |
| Component state (retained) | `system/components/<component_id>/state` |
| Ping / keepalive | `system/misc/ping` |
| Settings / languages | `system/settings/languages/{list,default,current,set}`, `system/settings/changed` (notification) |
| GUI switch | `system/gui/switch` |
| Logging | `system/events/*` |

The full contract (payloads included) is in [../../development/protocol.md](../../development/protocol.md). The USB/disk commands themselves are answered by `sys-usb` (see [sys-usb-controller.md](sys-usb-controller.md)); the core controller answers the repository side and the platform-wide functions.

## Dispatch pattern

`Dom0Controller.__message_worker` is a **linear `if/elif` chain** matching topic strings to `__handle_*` methods; each message runs in its own thread.

**To add a handler**:

1. Define the topic in `_topics.py`.
2. Subscribe to it in `__on_mqtt_connected`.
3. Add the `elif` branch in `__message_worker`.
4. Implement the `__handle_*` method.

> **Caveat**: the module-level `topology` global is **not populated** in the controller process (it is only populated in boot scripts like `create-domains.py`). A handler that needs the topology must load it itself (`System.get_topology()`).

## The `reboot_domain` note

`restart_domain` is **active** for the **forced** path only (issue #278): `Dom0Controller.__reboot_domain` runs `doas /usr/lib/safecor/bin/reboot-domain.sh <domain>` (the script polls for the domain to go down, then for the new domid, before writing xenstore — issue #262). A non-forced request is delegated to the target domain itself (the `restart-monitor` service in business domains, the `SysUsbController` in `sys-usb`), which answers the requester and reboots; Dom0 stays silent on this path. Only the libvirt-based path is commented out, pending the libvirt removal from Dom0 (issue #265 — see [../decisions/0005-remove-libvirt-from-dom0.md](../decisions/0005-remove-libvirt-from-dom0.md)).
