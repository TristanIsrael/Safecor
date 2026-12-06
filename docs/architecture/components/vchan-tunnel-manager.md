# vchan tunnel manager

> **Scope**: the `vchan-socket-proxy` servers on Dom0 that bridge every DomU's PV channels (msg, input, tty, sftp) to local UNIX sockets.
>
> **Last updated**: 2026-12-06
>
> **Main artifacts**: `create-vchan-tunnels.py` (Dom0, discovery loop), the `vchan-socket-proxy` servers, `99-safecor.rules` (udev), the `safecor-vchan-tunnels` initd, the `supervise-vchan-input` service (DomU, `safecor-domu-base`).

## What it does

`create-vchan-tunnels.py` discovers DomUs in xenstore and runs one `vchan-socket-proxy` **server** per (domain, channel) pair. The servers bridge each DomU's PV channels to local UNIX sockets:

| Channel | Dom0-side destination | Consumer |
|---------|----------------------|----------|
| `msg` | `/tmp/mqtt-<domain name>.sock` | the Dom0 Mosquitto broker (see [messaging.md](messaging.md)) |
| `input` | `/var/run/safecor/input.sock` | the orchestrator's inputs proxy (see [inputs.md](inputs.md)) |
| `tty` | `/var/run/safecor/sys-usb-tty.sock` | the debug tty terminal (see [sys-usb-controller.md](sys-usb-controller.md)) |
| `sftp` | a per-domain UNIX socket (`/var/run/safecor/direct-mount/vchan-<domain>.sock`) served in `sys-usb` by the `SysUsbController` (`safecor_direct_mount` component) | the SFTP server (see [direct-usb-mount.md](direct-usb-mount.md)) |

## Domid resolution (ADR 0006)

The vchan tunnel manager resolves the **live** domid for every domain on each
discovery-loop iteration, by enumerating the children of ``/local/domain``
(``XenStore.read_children``) and reading each ``<N>/name``.  This is the
hypervisor-maintained source of truth (unforgeable).  The cached domid at
``/local/domain/system/domids/<name>`` is demoted to a **convenience cache**:
it is updated in place only when the resolved live domid differs from the
cached value.  This self-heals the cache after domain self-restarts (issue
#275), preventing stale domid pinning.

All xenstore access in the script goes through the `XenStore` class
(libxenstore bindings, `xen` package): the domain name list comes from
``read_children("/local/domain/system/domids")`` and the self-heal write-back
is a plain ``XenStore.write`` — no ``xenstore-*`` CLI subprocesses and no
``doas`` grant are involved (the dedicated ``conf/doas-svc-vchan-tunnels.conf``
was removed with the switch).

The vchan data is published in the shared xenstore namespace `/local/domain/system/vchan/<domain name>/<channel>/{ring-ref,event-channel}` (a DomU cannot read `/local/domain/0`). The **server side creates the channel** at runtime and grants read access to the peer domain.

> **v1 → v2 change**: in v1 the channels were declared **statically** in the xl configs (`channel = [...]`, serial PV channels with a kernel frontend `/dev/hvc1`). In v2 the xl configs declare **no channels**: `msg`, `input`, `tty` and `sftp` are PV channels created **at runtime** by the `vchan-socket-proxy` servers in Dom0, with userspace clients in the DomUs (no hvc device).

## Privileges and kernel dependencies

The servers run as `svc-vchan-tunnels`. Creating a vchan requires opening the Xen device nodes (under `/dev/xen/` on Xen 4.19):

- `gntalloc` — the server allocates the ring page from the grant allocator.
- `gntdev` — the client maps the ring page through the grant table.
- `evtchn` — event channels, used by both sides.
- `xenbus` — the xenstore access path (`XenStore` class): the discovery loop reads the domain list / live names and writes the self-healed domid cache in the `/local/domain/system` subtree.

`safecor-core` therefore depends on `eudev` (started at boot), which applies `/etc/udev/rules.d/99-safecor.rules`: the `safecor` group gets read/write access to those nodes as soon as they are created, with no race between the module load and the permission setup (the rule also covers `uinput`). The service's initd loads the `xen_gntdev`/`xen_gntalloc`/`xen_evtchn` kernel modules and waits for the nodes to appear.

`XenStore` access needs **no `doas` grant**. The device node grant and the
xenstore subtree ACLs are separate things, granted per side:

- **Dom0** — `svc-vchan-tunnels` is in the `safecor` group, which gets
  read/write on `/dev/xen/xenbus` from the `KERNEL=="xenbus"` udev rule in
  `99-safecor.rules`; the service initd repeats the `chgrp`/`chmod` on the
  node as a fallback. Run 21 (issue #275) found the node left `root:root` on
  Saphir's Dom0 when the rule was missing — before that run, no Dom0-side
  grant for `xenbus` existed at all (see ADR 0007).
- **DomUs** — each domain's controller initd applies the same grant to its
  own `/dev/xen/xenbus` (group `safecor` inside the domain).

The xenstore **subtree** ACLs are granted by `set-xenstore-permissions.sh`
(read/write on the whole `/local/domain/system` subtree to all domains — see
[orchestrator.md](orchestrator.md) and follow-up #261).

> **Known residual (Dom0)** — `xenstored` also listens for TCP connections on
> `127.0.0.1:8118` (the Xen default). That loopback-only path to the Dom0
> xenstore is not affected by — and not closed by — the device grant: run 21
> showed the discovery loop (running as `svc-vchan-tunnels`) still reading
> and writing xenstore while `/dev/xen/xenbus` was `root:root`, consistent
> with libxenstore falling back to that listener.

## Robustness

- The servers' standard error is logged in `/var/log/safecor/vchan-servers.log`.
- A server that exits is reaped and restarted by the discovery loop.

### Establishment supervision (issue #280)

The discovery loop supervises the **`msg`** and **`input`** servers for a
connected UNIX client (the `tty` channel is deliberately **not** supervised
and keeps its exact behavior — its consumer is a debug tool):

- **Establishment signal**: a server is *established* when it holds a
  connected UNIX stream fd. Detection is a pure read of
  `/proc/net/unix` + `/proc/<pid>/fd`: a socket entry of type `0001`
  (SOCK_STREAM) and state `03` (SS_CONNECTED) whose inode appears in the
  server's fd table. The parse of `/proc/net/unix` is anchored from the
  right (the optional Path may contain spaces; the Inode column is
  decimal on kernel 6.x). A listening server alone shows state `01`
  (SS_UNCONNECTED) and is **not** established.
- **Never established** — a server with no connected client for **60 s**
  (its client may simply be absent: the DomU has not started its client
  yet) gets a one-shot **warning**; no action, the server is healthy.
- **Client lost** — a server that was established at least once and lost
  its client for more than **300 s** is **stopped and recreated**, so the
  DomU's reconnection lands on a clean server (a client that connected
  and vanished can leave the server in a state that does not guarantee a
  fresh vchan connection).

The policy is a pure function (`supervision_decision(server_states, now)`)
unit-tested without `/proc`; the per-server state (`started_at`,
`ever_established`, `last_established_at`, `warned`) is reset when the
server process restarts.

> **Assumption to confirm on the appliance (security audit O2)**: when
> the vchan channel is destroyed (the DomU is stopped or destroyed), the
> `vchan-socket-proxy` server **exits** — the "a server that exits is
> reaped and restarted" path above relies on it. If a server ever
> survives its vchan close, the *Client lost* rule recreates it after
> 300 s instead: self-healing still holds, delayed.

### DomU-side input client supervision (issue #280)

The DomU side is covered by the **`supervise-vchan-input`** service
(`safecor-domu-base`, sys-usb only): a pure-shell loop with a 15 s period
that

- restarts the input `vchan-socket-proxy` client when it is not running
  (covers a startup failure in `setup-vchan.sh` and any later death),
  with the **exact invocation** of `setup-vchan.sh` (same pidfile,
  same arguments, same user);
- kills and restarts it when it is *hung*: an open `/dev/xen/xenbus` fd
  but **no** `/dev/xen/gntdev` or `/dev/xen/evtchn` fd for **60 s**
  (the vchan connection can never complete in that state; the stale
  bound socket file is removed before the restart);
- gives up after **3 restarts in a boot**, logging a `user.crit` message
  — a restart storm is not a fault to hide: the fault is not on the
  DomU side (usually the Dom0 server or the vchan channel).

The loop runs as **root** ([ADR 0008](../decisions/0008-domu-vchan-input-supervisor-root.md)
— accepted deviation, same privilege as the root client it supervises): the
client is started as root by `setup-vchan.sh` and inspecting its
`/proc/<pid>/fd` requires the same privileges. The two sides compose: a
DomU that restarts its client lands on the (possibly freshly recreated)
Dom0 server, and a Dom0 that recreates its server is reconnected by the
DomU loop.

## Follow-ups

- Issue **#261**: restrict the xenstore write grants to the `vchan` subtree only (today the whole `/local/domain/system` subtree is granted read + write to the DomUs — see [orchestrator.md](orchestrator.md)).
