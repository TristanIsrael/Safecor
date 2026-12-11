# OBJECTIVE

## Problem statement

Document, with file + line numbers, three things needed to write a precise
implementation plan for a **DomU-side `DISK_STATE`-triggered sshfs remount**:

1. The exact `DISK_STATE` MQTT contract (topic, payload, states, publishers,
   broadcast scope, existing consumer pattern).
2. The DomU `DirectMountManager` **subscription structure** (current
   subscriptions, message dispatch, threading model, where a new subscription
   would attach).
3. The `DirectMountManager` **remount structure** (mount/unmount mechanics,
   the existing triggers, state management, locking).

Plus factual observations about how a new `DISK_STATE` trigger would coexist
with the existing triggers (race conditions / coexistence).

## Scope

- **Analysis only.** No file modifications, no git commands, no solution
  design. Document facts only.
- Current branch working tree at
  `/Users/tristanisrael/Documents/Sources/Safecor`.
- Build on the prior workspace
  `.opencode/investigations/usb-replug-sshfs-stale/` (do not re-derive its
  confirmed facts F1–F18; reference them).

## Environment

- Python 3.9+ (3.11 for development), Alpine Linux + Xen, x86_64.
- Dom0 runs the `safecor` library; DomUs (incl. `sys-usb`) run business apps.
- Domains communicate over MQTT (paho-mqtt): Dom0 over a UNIX socket, DomUs
  over a local mosquitto broker bridged to Dom0 via the vchan `msg` channel.

## Constraints

- Every documented item must carry a file + line reference.
- Separate **confirmed** (from code) facts from **inferred** / prior-investigation
  facts.
- Do **not** design the solution.

## Fix direction (user decision, context only)

The DomU `DirectMountManager` subscribes to `DISK_STATE` and remounts sshfs on
notification, rather than relying on sshfs process death (which never comes on
a USB unplug because the vchan close is not propagated to the DomU — prior
investigation).
