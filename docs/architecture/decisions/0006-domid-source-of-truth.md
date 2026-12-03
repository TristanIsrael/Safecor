# 0006 — Domid cache demoted to self-healed convenience cache

> **Scope**: the vchan tunnel manager and the SFTP channel supervisor, both
> of which pin vchan servers to a domain's domid.
>
> **Last updated**: 2026-12-01
>
> **Status**: Accepted (issue #275) — the dedicated hardware validation, run 21 (see `docs/plans/test-channels-migration/run-21.md`), was **KO**: it exposed a missing Dom0 `xenbus` device grant, an orphaned doas conf, the `my_config` query flood, and the stale `sshfs` mount across a `sys-usb` restart. The follow-up fixes F1–F4 are implemented and pending a hardware re-validation (see the "Run 21" section below and [ADR 0007](0007-dom0-xenbus-grant.md)).

## Context

The domid cache at ``/local/domain/system/domids/<name>`` was originally the
**source of truth** for Dom0-side components (vchan tunnel manager, SFTP channel
manager) that needed to pin a vchan server to a domain's domid.  This worked
until the self-restart flow was introduced: when a domain (e.g. ``sys-usb`` or a
business domain) restarts itself via the ``restart_domain`` API (non-forced),
Dom0 stays silent and the domain reboots.  The reboot creates a **new domid**
assigned by the hypervisor.

DomUs cannot write back the new domid to Dom0's xenstore (no
``xenstore-write`` privilege).  The vchan tunnel manager on Dom0 continues to
pin to the **stale** cached domid.  The vchan server fails (old domid gone),
and the SFTP channels for direct USB mount break.  There is no automatic
recovery — the issue was tracked as #275.

## Decision

Promote the domid cache from "source of truth" to **self-healed convenience
cache**:

1. **vchan tunnel manager** (`create-vchan-tunnels.py`) — the discovery loop
   now **always** resolves the live domid from the Xen tree
   ``/local/domain/<N>/name`` (which the hypervisor maintains, unforgeable),
   by enumerating the children of ``/local/domain`` with
   `XenStore.read_children` and reading each ``<N>/name``.  If the resolved
   domid differs from the cached value, the cache is updated in place
   (`XenStore.write`) and a log line is emitted.  All xenstore access in the
   script goes through the `XenStore` class (libxenstore bindings): no
   `xenstore-*` CLI subprocesses, no `doas` grant.

2. **SFTP channel supervisor** (`SysUsbController.__channel_supervisor()`) — a
   dedicated daemon thread runs every 5 s, reconciling all tracked channels
   against the Dom0 cache (read through the `XenStore` class).  When a
   channel dies (old domid gone) or when a domid changes, the supervisor
   restarts the channel with the current domid.

3. **restart_domain contract** — Every domain is self-restartable (issue #278):
   a non-forced request is delegated to the target domain itself, which
   answers the requester with `accepted` and then reboots (the `restart-monitor`
   service, deployed in every domain by `safecor-domu-base`). Dom0
   stays silent on this path. A forced request (`forced=True`) is handled by
   Dom0 (`xl reboot`), the escape hatch for a hung domain that did not answer.

4. **XenStore as the access mechanism** — all library and Dom0-script
   xenstore access uses the `XenStore` class (`xen.lowlevel.xs`,
   libxenstore) instead of the `xenstore-*` CLI tools: no process spawn, no
   `doas` escalation, and watch-based monitoring (`XenStore.monitor`) is
   available for future event-driven consumers.

## Consequences

- **vchan tunnel manager** no longer relies on the cached domid as source of
  truth.  The cache is a convenience that gets self-healed on every
  discovery-loop iteration.
- **SFTP channels** survive domain self-restart via the supervisor thread.
- **Security** — no `doas` grant is needed for domid cache maintenance:
  the ``/local/domain/system`` subtree ACLs are granted by
  `set-xenstore-permissions.sh`, and the ``/dev/xen/xenbus`` device grant is
  per side (Dom0: the `KERNEL=="xenbus"` udev rule + the initd fallback,
  [ADR 0007](0007-dom0-xenbus-grant.md); DomU: the controller initd).  Run 21
  showed the original documentation of this premise was false on Dom0 — the
  node was left `root:root` — which is why ADR 0007 exists.  The dedicated
  grant file `conf/doas-svc-vchan-tunnels.conf` was **removed** from the
  package, and the orphaned copy it left on upgraded systems is now removed
  by the `post-install`/`post-deinstall` hooks (run 21 found it still present
  after the upgrade — design rule #10).
- **Self-restart of any domain** (issue #278) now works end-to-end: the
  target domain answers the requester → reboots itself → vchan tunnel manager
  self-heals the cache → supervisor thread restarts SFTP channels (in `sys-usb`).

## Run 21 (hardware validation) and follow-ups

The dedicated run 21 validated the mechanism but was KO end-to-end:

- **KO** — on Dom0, `/dev/xen/xenbus` was `crw-rw---- root root`: no Dom0
  udev/initd grant existed, so the documented "group `safecor` on
  `/dev/xen/xenbus`" premise was false (the discovery loop, running as
  `svc-vchan-tunnels`, kept working, consistent with libxenstore falling
  back to the xenstored loopback TCP listener — see
  [ADR 0007](0007-dom0-xenbus-grant.md) for the residual).
- **KO** — the orphaned `/etc/doas.d/svc-vchan-tunnels.conf` of an older
  install survived the package upgrade.
- **KO** — after a `sys-usb` self-restart, the tunnel self-heal worked (msg /
  input re-pinned on the new domid), but the direct mounts did not recover:
  the channel data was recreated by the new domain while the stale `sshfs`
  mount kept running (killing it by hand let the watchdog re-mount — no
  automatic detection), and the `my_config` request flood (periodic query)
  resumed on the restarted domain.

Fixes (implemented on `version-2`, pending hardware re-validation):

- **F1** — Dom0 `xenbus` grant: `KERNEL=="xenbus"` udev rule + the initd
  fallback (wait / `chgrp` / `chmod`), [ADR 0007](0007-dom0-xenbus-grant.md).
- **F2** — the `SysUsbController` `my_config` query is one-shot: the
  direct-mount pairs are cached for the controller's lifetime (unknown until
  a definitive answer arrives, then never queried again), and a timeout is
  never conflated with "no domains" (the `None` / `[]` split, NFR-3).
- **F3** — the direct-mount manager watches its own vchan channel node in
  xenstore (deferred `XenStore.monitor` registration) and re-mounts when the
  channel identity changes or the node is deleted and recreated — the
  stale-`sshfs` recovery path.
- **F4** — the `post-install` / `post-deinstall` hooks remove the orphaned
  `/etc/doas.d/svc-vchan-tunnels.conf` (idempotent; covers fresh installs
  and upgrades).

## References

- Issue #275
- [vchan-tunnel-manager.md](../components/vchan-tunnel-manager.md)
