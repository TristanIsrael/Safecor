# Lessons Learned — Verified Platform Patterns

> **Rule**: Only verified, reusable knowledge belongs here (code inspection, field tests, confirmed investigations). Raw investigation artifacts are purged once distilled here. Hypotheses go to `unresolved.md`, not here.

## Direct USB Mount / sshfs Failure Family (issues #279 and relatives, Dec 2026)

- **Confirmed root cause (remount crash loop)**: an **orphaned vchan-socket-proxy leak** combined with a feedback loop between the DomU's ~2 s remount cycle and the sys-usb channel supervisor's 5 s restart cycle. The vchan server is **single-connection by design** (1:1 ring): a server restart tears down the ring, killing the connected client and sshfs.
- **Unplug path defect**: `unmount_disk` → `umount_with_retry` → `kill_sessions` (kill-first, 3× retry) kills sessions on unplug; the vchan close is not propagated to the DomU, sshfs hangs, and the watchdog never fires.
- **Fix direction implemented on `version-2` / `fix/domu-sshfs-event-heal`** (issue #275, F1–F4): Dom0 `xenbus` grant (ADR 0007), `my_config` one-shot + cache, SFTP channel identity watch → sshfs recovery, orphaned doas conf removal.

## sshfs Anti-Pattern: Never `-o reconnect`

- In-place `sshfs -o reconnect` **deadlocks the mount on USB replug** (observed 3/3 replugs, both business DomUs; each recovered only by a restart).
- The working mechanism is the **channel-identity monitor**: kill sshfs when the peer domid or the (ring ref, event channel) pair changes, then let the manager re-mount.

## Mosquitto-over-vchan Bridge Loop: Diagnostic Pattern

- Symptom: `safecor-sys-usb-bridge` reconnects in a ~60–61 s cycle + 6–20 s backoff; TCP connects (socat accepts) but **no CONNACK**, no auth errors.
- Discriminating first tests: (1) Dom0 log grep for the bridge name splits forward vs return path; (2) `mosquitto_pub` directly to the bridge port (bypassing the DomU broker) — CONNACK received means the vchan data plane is healthy end-to-end; (3) `pgrep -fa vchan-socket-proxy | wc -l` twice 2 min apart — a growing count per retry means **hung proxy children leaking** (the stale-ring/hang path).

## Package Version Resolution in APK Repositories

- `apk` picks the **highest pkgrel regardless of build date** — a newer build with a lower pkgrel is never selected.
- Reusable procedure: [`../knowledge-base/diagnose-apk-repo-version-inconsistency.md`](../knowledge-base/diagnose-apk-repo-version-inconsistency.md) (demonstrated on the `safecor-domu-base` duplicate-entry incident, Dec 2026; the original investigation workspace was purged after distillation).
## Boot Runlevel Ordering (DomU Packages)

- **Verified**: 2026-12-12 (static analysis of both trees, issue #171-related investigation; distilled from Saphir memory 2026-12-20).
- A DomU package post-install that depends on a `default`-runlevel service **will always fail at boot** — check the inittab runlevel ordering before adding runtime dependencies in post-install.
- The DomU `inittab` (`safecor-core/domu_apkovl.tmpl/etc/inittab`) is strictly sequential: `::wait:/sbin/openrc boot` then `::wait:/sbin/openrc default`.
- `safecor-core-init` (boot runlevel) runs `apk update && apk upgrade && apk add` synchronously → executes **all package post-installs** inside the boot runlevel, strictly before any `default`-runlevel service starts.
- Correct pattern: runtime dependencies on default-runlevel services must be resolved lazily (event-driven callbacks / readiness loops) or from default-runlevel scripts — never from post-install.

## Direct Mount Semantics (v2)

- **Verified**: 2026-12-12 (static analysis; distilled from Saphir memory 2026-12-20).
- The `direct-mount` OpenRC service `start()` only backgrounds the manager (`start-direct-mount.py`); the actual `/media/usb` sshfs mount appears **asynchronously** when the component reaches READY (`__mount_if_not_mounted`, `_direct_mount_manager.py`). The mount is proactive and disk-independent (no disk needed at boot).
- Never assume an OpenRC `after direct-mount` dependency implies the mount exists — `after` orders against service **start**, not against the **mount** (which arrives later on READY).
- Correct pattern: only event-driven consumers (`System.on_usb_mountpoint_ready`) or bounded local checks (`System.is_usb_mountpoint_ready()`) can reliably observe the mount.
- Restart behavior: `DirectMountManager` restarts sshfs at `/media/usb` on **every disk event** (SIGKILL process group → best-effort `fusermount3 -u`, no retry — EBUSY logged and proceeded past → relaunch + remount). No mount-propagation options anywhere in the manager. Consequence: a restart stale-binds any LXC bind-mount of `/media/usb` inside business DomUs with no self-heal — see the F12/#172 family below.

## Container Restart on sshfs Remount (F12/#172 Family, CLOSED)

- **Verified**: merged and validated on the SUT 2026-12-14 (issue #172 CLOSED).
- Mechanism M1: Safecor publishes MQTT `system/direct-mount/state` with a **mount generation** after every remount; consumers (e.g. the Saphir EEA controller) restart their LXC container on generation mismatch (force-stop → bounded `lxc-stop` → lazy-start path), with coalescing, flap guard ≥3/60 s → sticky ERROR + gate closed (P1), Q1 gate deferral, Q4 epoch, insurance restart on API re-read.
- LXC bind-mounts of a host-replaced path (sshfs restart at `/media/usb`) are stale-binded and never self-heal; the consumer must react to the mount-generation publication.

## MQTT-Error Triage Pattern (Dead vchan Child)

- **Verified**: 2026-12-12 (investigation EXP-007/008; distilled from Saphir memory 2026-12-20).
- Symptom: DomU MQTT client gets `rc=7` connack refused with the client id, although the broker config is correct.
- Discriminator: `vchan-socket-proxy` child alive but its peer domain dead → the proxy keeps the vchan channel up but the Mosquitto listener dies (rc=7). Check both the DomU mosquitto log and Dom0 `safecor-mosquitto-bridge` errors.
- Related: a growing `pgrep -fa vchan-socket-proxy | wc -l` count across retries means hung proxy children leaking (stale-ring path).

## MQTT "Starting" Frozen — Dead-vs-Hung Triage Procedure

- **Verified**: 2026-12-16 (sys-usb cold-boot investigation); distilled from Saphir memory 2026-12-20.
- When a domain is stuck at "starting" with no progress, first distinguish **dead** from **hung**: (1) pidfile PID vs `/proc/<pid>` — absent means dead; (2) `rc-service status` may report `crashed`; (3) the last broker `on_disconnect` timestamp marks the death window.
- Downstream domains (DMM, vchan channels) can stay alive after the controller dies, creating a hang illusion — all downstream symptoms were innocent in the observed case.
- Caveat: `ulimit -c 0` (Alpine default) prevents core dumps; initd discards stderr unless redirected. Instrumentation (stdout/stderr → log, `ulimit -c unlimited`, `core_pattern`) was what finally exposed the #290 OOM kill.

## Zram Disksize Sizing via `/proc/meminfo` in Post-Install on Diskless DomU

- **Verified**: 2026-12-17 (Safecor #290 fix, PR #291); distilled from Saphir memory 2026-12-20.
- On a diskless DomU the post-install runs at every boot: read `/proc/meminfo` at post-install time, compute `MemTotal`, set zram `disksize` to a percentage (e.g. 50%). Adapts to hardware profiles without hardcoded sizes.
- The script must be **idempotent** — no persistent state assumed; each boot reconfigures zram from scratch.
- Observed variance `disksize=210784256` vs nominal `210763776` is install-time MemTotal measurement variance, not a defect.

## Xen Console Ring-Buffer Capture (Post-Boot Replay)

- **Verified**: 2026-12-17 (#290 validation); distilled from Saphir memory 2026-12-20.
- Capture DomU console output via `xenconsoled` ring-buffer replay after boot (`xenconsole --replay` / `/var/log/xen/console/`) instead of a live watcher — a live watcher can miss early boot messages; replay captures everything from DomU start.

## DomU Console Access for Interactive Debugging

- **Verified**: 2026-12-16; distilled from Saphir memory 2026-12-20.
- From Dom0: `xl console <domain-name>` attaches to the serial console. The DomU `root` account has **no password** in the Saphir build — a passwordless prompt is expected.
- When SSH/network is unusable during boot races, the console is the only reliable channel to inspect live process state. Pipe or script the session (`script`) if evidence must be preserved.

## Clock-Skew Trap — DomU syslog-ng Timestamps vs Host Timestamps

- **Verified**: 2026-12-16 (EXP-008); distilled from Saphir memory 2026-12-20.
- DomU syslog-ng timestamps drifted ~1 hour ahead of real time; correlating them with host logs produced a false causal ordering.
- Do **not** correlate DomU syslog-ng timestamps with Dom0/host timestamps. Prefer host-written logs (e.g. `/var/log/safecor/messages.log`) and cross-check ordering with MQTT broker disconnect timestamps (authoritative). Do not "fix" the clock mid-investigation — record the skew and use authoritative sources.
