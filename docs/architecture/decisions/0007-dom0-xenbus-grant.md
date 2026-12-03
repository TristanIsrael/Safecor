# 0007 — Dom0 `xenbus` device grant to the `safecor` group

> **Scope**: XenStore device access on Dom0 (`/dev/xen/xenbus`) for the
> `svc-vchan-tunnels` user (vchan tunnel manager) and the other Dom0
> services that read and write xenstore through the `XenStore` class.
>
> **Last updated**: 2026-12-01
>
> **Status**: Implemented on `version-2` (issue #275, run 21 follow-up F1) — pending hardware re-validation

## Context

The `XenStore` class (ADR 0006) opens `/dev/xen/xenbus` (libxenstore over
the Xen Python bindings). On the DomUs, each domain's controller initd
already grants the `safecor` group read/write on its own
`/dev/xen/xenbus`. On Dom0, **no such grant existed**: `99-safecor.rules`
covered `gntdev` / `gntalloc` / `evtchn` and `uinput` but not `xenbus`, and
the `create-vchan-tunnels` initd fallback loop handled only the grant
nodes.

Run 21 (issue #275) confirmed the consequence on Saphir's Dom0:
`/dev/xen/xenbus` stayed `crw-rw---- root root`, while the discovery loop
runs as the non-root `svc-vchan-tunnels` user. The loop nevertheless kept
reading and writing xenstore — consistent with libxenstore falling back to
the xenstored loopback TCP listener (`127.0.0.1:8118`, the Xen default) —
but the documented access path (the device node) was never granted, and the
ADR 0006 wording claiming "group `safecor` on `/dev/xen/xenbus`" was false
on Dom0.

## Decision

Grant the `safecor` group read/write on `/dev/xen/xenbus` on Dom0, mirroring
the DomU pattern:

1. **udev rule** — `99-safecor.rules` gains
   `KERNEL=="xenbus", GROUP="safecor", MODE="0660"`, applied by eudev as
   soon as the node is created (no race between the module load and the
   permission setup).
2. **initd fallback** — `create-vchan-tunnels.initd` waits for
   `/dev/xen/xenbus` alongside the other nodes and applies `chgrp safecor`
   + `chmod 660` (idempotent if udev already did it).

Companion cleanup (**F4**, same run-21 finding): the orphaned
`/etc/doas.d/svc-vchan-tunnels.conf` left by older installs is removed by
the `safecor-core` `post-install` and `post-deinstall` hooks (idempotent;
`post-install` runs on fresh install **and** on upgrade).

## Consequences

- **Dom0 XenStore access** goes through the device node with a documented,
  per-user grant (design rule #10: no world access, no `doas` escalation).
- **Known residual** — `xenstored` keeps its default loopback TCP listener
  on `127.0.0.1:8118`. That is a second, loopback-only path to the Dom0
  xenstore that the device grant does not close; closing it would require
  disabling the listener in the xenstored options (out of scope).
- **Upgraded appliances** lose the orphaned doas conf at the next
  `safecor-core` install or upgrade (run 21 found it still present on
  Saphir after the upgrade).
- No payload, topic or protocol change; `pkgver` unchanged (2.0).

## References

- Issue #275, run 21 (`docs/plans/test-channels-migration/run-21.md`)
- [ADR 0006](0006-domid-source-of-truth.md)
- [vchan-tunnel-manager.md](../components/vchan-tunnel-manager.md)
