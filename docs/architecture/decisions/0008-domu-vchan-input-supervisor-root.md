# 0008 — DomU vchan input supervisor running as root

> **Scope**: the privilege of the `supervise-vchan-input` service (DomU side,
> `safecor-domu-base`, sys-usb only).
>
> **Last updated**: 2026-12-06
>
> **Status**: Accepted (issue #280, round 2) — pending hardware validation (run 25)

## Context

The "Services" hardening rule of the [security model](../../security/security-model.md)
states that the user `root` is never used for any service nor application. In
the business DomUs, two components nonetheless already run as **root**
(pre-existing, documented by the round-2 security audit):

- the **input vchan client** — `vchan-socket-proxy -m client`, started by
  `setup-vchan.sh` without `--user` (in contrast to the local broker, which
  runs as `mosquitto`);
- the **direct mount manager** — the `direct-mount` initd has no `user=`
  directive (openrc default: root); it drives the sshfs session on
  `/media/usb`.

Issue #280 (round 2) adds the DomU-side supervision of the input client
(`supervise-vchan-input`, plan item T4): a pure-shell loop that

- restarts the client when it is not running (its `start-stop-daemon`
  invocation must reproduce the client's exact startup — the root invocation
  of `setup-vchan.sh`),
- detects a *hung* client by reading its `/proc/<pid>/fd` table — the kernel
  requires the same uid (or `CAP_SYS_PTRACE`) for that.

A `svc-*` supervisor could neither restart the root client (escalation via
`doas` is excluded by design rule #10) nor inspect its fd table. The only way
to implement T4 without changing the pre-existing `setup-vchan.sh` interface
is to run the loop as root.

## Decision

The `supervise-vchan-input` loop runs as **root**, the same privilege as the
client it supervises. This is an **accepted deviation** from the "root is
never used for any service" rule, scoped to this service, with the following
mitigations (round-2 security audit, findings SEC-101/SEC-102, condition C1):

- the loop never operates on the socket path while it is a **symlink** (the
  `rm`/`chgrp`/`chmod` and the restart are refused): the socket lives in the
  mosquitto-owned `/var/run/safecor` and a planted link must not redirect the
  root actions to another file. A residual check-then-act window of a few
  milliseconds remains and still requires the mosquitto foothold;
- the client pid is cross-checked against `/proc/<pid>/comm` **and**
  `/proc/<pid>/cmdline` (this channel's vchan path), so a pid recycled on the
  same `vchan-socket-proxy` binary (msg/tty tunnels) is never supervised;
- `stop()` stops only a **root** process matching the pidfile (`--user
  root`) and removes the pidfile.

## Consequences

- The DomU attack surface gains one root process (a `sh` loop). It is
  bounded by the mitigations above: no network, no parsing of untrusted
  input, and its only side effects are the client's `start-stop-daemon`
  invocation and the removal of the socket in the known directory.
- The deviation is now explicit: the input client and the direct mount
  manager (pre-existing) plus this supervisor. The "root is never used" rule
  remains the target state for new services.
- **Follow-ups** (tracked, not scheduled):
  1. move the root-managed socket/pidfile out of the mosquitto-owned
     namespace — the socket path `/var/run/safecor/input.sock` is a product
     interface consumed in-DomU by `safecor` (`_inputs_daemon.py`), so it is
     a public interface change and a separate decision;
  2. lower the input client to a `svc-*` user (the supervisor would follow) —
     it touches the pre-existing `setup-vchan.sh` and the socket ownership
     chain consumed by the input daemon.

## References

- Issue #280, round 2 (`docs/plans/test-channels-migration/run-25.md`)
- [security-model.md](../../security/security-model.md) ("Services" hardening rule)
- [vchan-tunnel-manager.md](../components/vchan-tunnel-manager.md)
