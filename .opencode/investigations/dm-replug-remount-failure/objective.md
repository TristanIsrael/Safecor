# Objective

## Problem statement

Diagnose the root cause of the Safecor direct USB mount failure (issue #279) on a
hardware appliance. The investigation was **redirected mid-flight**: the original
framing ("replug remount does not happen") was replaced by new evidence showing an
**infinite remount crash loop** — sshfs dies shortly after each mount, the watchdog
remounts, and the cycle repeats continuously with no USB event.

The goal is to identify **why sshfs keeps dying** and whether a **feedback loop**
exists between the DomU watchdog and the sys-usb channel supervisor.

## Scope

- **In scope**: the direct USB mount feature (sshfs over vchan SFTP channel), the
  DomU-side `DirectMountManager`, the sys-usb-side `SysUsbController` channel
  supervisor, the vchan-socket-proxy server/client, the mdev hook.
- **Out of scope**: the USB disk mounting itself (mdev mount logic), the MQTT
  transport, the Xen hypervisor internals.

## Environment

- Hardware appliance (Saphir), Alpine Linux + Xen.
- Dom0: `safecor` library (control, repository, supervision).
- DomU `sys-usb`: USB controller domain, hosts the SFTP server (vchan-socket-proxy
  server + socat + bwrap-sandboxed sftp-server).
- Business DomU(s): mount `/media/usb` via sshfs over the vchan SFTP channel.
- The appliance was running code with the #279 fix present (DISK_STATE
  subscription in `DirectMountManager`).

## Constraints

- **Diagnosis only**: do NOT modify any source code, config, or package.
- Do NOT modify permanent project memory.
- Distinguish observations, verified facts, hypotheses, and conclusions.
- Write findings to `.opencode/investigations/dm-replug-remount-failure/`.
- Deliverables: `report.md` with most-likely root cause of the LOOP, status of each
  hypothesis, and EXACT appliance log data needed to confirm.

## Key evidence (from the parent session)

1. **Log 1 (10:11)**: XenStore EBADF (bad file descriptor) in the DomU — the
   `XenStore` class's `read_watch` fails with EINVAL (22), then EBADF (9), and the
   monitor thread gives up after 5 consecutive failures.
2. **Log 2 (10:36:20)**: an infinite remount loop — sshfs dies shortly after each
   mount, the watchdog remounts, and the cycle repeats continuously. The 4–5 ms gap
   between "remounted" and "terminated" is consistent with: `__mount_locked` sleeps
   2 s, confirms sshfs alive, logs "remounted", starts new watchdog; sshfs then dies
   within ~5 ms; new watchdog logs "terminated". Loop period ≈ 2 s. **No USB event**
   in this log.
