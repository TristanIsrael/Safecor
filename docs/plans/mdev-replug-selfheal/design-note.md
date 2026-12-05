# Design Note & Spec — issue #279 item 1 (anomaly A3): stale/empty SFTP mount after USB replug

Status: validated design (Architect, 2026-12-04) — implemented 2026-12-04; Security re-audit of the SEC-001 fix pending before commit.
Parent issue: [#279](https://github.com/TristanIsrael/Safecor/issues/279).

**Scope**: decision-complete design for the self-heal of the sys-usb mdev hook (`mdev-usb-storage.sh`) so that a USB replug does not leave stale SFTP mount snapshots until a full sys-usb restart. No source code is modified by this document; it is the implementation spec.

**Scope amendments (2026-12-04)**: (a) the `create-tty-tunnel.sh` rewrite is **in scope** for #279 as its own commit (decision 2026-12-04) — §6/§7 below amended accordingly; (b) the SEC-001 label-sanitization fix is part of the `mdev-usb-storage.sh` rewrite (Security verdict 2026-12-04); (c) the A1 (`_xenstore.py`) and A2 (`_sys_usb_controller.py`) items of the same issue are assessed against this note's invariants, not the §3 behavioral spec.

**Anchors respected**: the reaction stays in the mdev/udev script (no pyudev/inotify controller watcher); design rule #10 (reduce attack surface); no Python inside udev-style shell scripts; English comments; 1 commit = 1 issue.

---

## 1. Findings

### 1.1 Exact per-connection process chain (sys-usb DomU)

Verified against `_sys_usb_controller.py` (`bwrap_args` L255–326, `write_sandbox_wrapper` L358–376, `start_sftp_channel` L416–498) and against the bubblewrap source (upstream `containers/bubblewrap`, `main()` L2900–3594, `monitor_child` L486–, `do_init` L588–659, `handle_die_with_parent` L374–378).

Long-lived per channel (never matched by any kill, must survive):

```
socat UNIX-LISTEN:/var/run/safecor/direct-mount/vchan-<name>.sock,fork EXEC:/usr/lib/safecor/tmp/sandbox-<name>
    argv: socat / UNIX-LISTEN:… / EXEC:…        (pidfile socat-<name>.pid)
vchan-socket-proxy -m server <domid> /local/domain/system/vchan/<name>/sftp /var/run/safecor/direct-mount/vchan-<name>.sock
    argv: /usr/bin/vchan-socket-proxy -m server … (pidfile vchan-<name>.pid)
```

Per SFTP connection (the kill target set). socat forks one child per connection; the child execs the `#!/bin/sh` wrapper, which `exec`s the full bwrap command line (first element = absolute bwrap path, `ctx.bwrap = shutil.which("bwrap")`, L347):

```
socat connection child (parent of the chain)
└─ bwrap LAUNCHER      argv[0] = /usr/bin/bwrap  (absolute path!)
│     full argv: /usr/bin/bwrap --tmpfs / --dir /media/usb --bind /media/usb /media/usb
│                --dir /etc --ro-bind <passwd> /etc/passwd … --cap-drop ALL … --dev /dev
│                --unshare-pid --unshare-ipc --unshare-uts --unshare-net --die-with-parent
│                --chdir /media/usb -- /bin/setpriv --reuid <uid> --regid <gid>
│                --clear-groups --no-new-privs /usr/lib/ssh/sftp-server -u 077 [-R]
│     host PID namespace. bwrap main() → raw_clone() (L3136) → parent path (L3156):
│     drop_privs, handle_die_with_parent() (L3179), then monitor_child() (L3210):
│     poll/signalfd(SIGCHLD) loop. NEVER execs → keeps the full bwrap argv.
│     PDEATHSIG: parent (socat child) dies → SIGKILL (kernel).
│
└─ (raw_clone child enters the new pid/ipc/uts/net namespaces)
   └─ bwrap MONITOR   identical full bwrap argv (fork at L3508, parent branch → do_init)
         PID 1 of the sandbox PID namespace. do_init(): plain wait() loop,
         handle_die_with_parent() (L614), NEVER execs → keeps the full bwrap argv.
         Exits on ECHILD after the initial child dies (L640–645).
         PDEATHSIG: parent (launcher) dies → SIGKILL (kernel).
         └─ pid 2: exec setpriv → exec /usr/lib/ssh/sftp-server
               final argv: /usr/lib/ssh/sftp-server -u 077
               PDEATHSIG: parent (monitor) dies → SIGKILL (kernel).
```

**Per connection, exactly two processes carry the full bwrap command line** (launcher + monitor — neither ever execs) plus one process with the sftp-server argv. This matches the "two bwrap processes per connection" observed on the appliance. Transiently, between the L3508 fork and the exec, a third bwrap-argv process may exist; the spec does not assume any fixed count — it kills every process matching the prefix.

### 1.2 What `pkill -f "^bwrap.*sftp-server"` matches: **nothing, ever**

- The pattern is anchored (`^bwrap`). The ERE of `pkill -f` is matched against the full command line, whose first character is the **absolute** bwrap path (`/usr/bin/bwrap …`, baked by `shutil.which` into the wrapper — asserted by `test_bwrap_args_rw`, `python/lib/src/tests/test_sys_usb_controller.py` L115–119). `^bwrap` can never match `/usr/bin/bwrap`.
- The sftp-server command line (`/usr/lib/ssh/sftp-server -u 077`) contains no substring `bwrap`, so the `.*bwrap.*`-style reading fails too: the pattern requires `bwrap` at position 0 AND `sftp-server` later in the same command line — no process on sys-usb satisfies that.
- Therefore A3 (stale snapshot after replug) occurs in **both** worlds: pkill absent on the image (silent no-op, `2>/dev/null` hides rc 127) and pkill present (zero matches). Whether busybox-applet `pkill` accepts the ERE is immaterial. The busybox-presence question needs **no runtime guard** in the fix because the fix does not use pkill at all.

  **Run-23 addendum (F23-1, 2026-12-04)**: the deployed image (saphir, Alpine 3.24) has **both** applets — `which pkill` → `/usr/bin/pkill`, `which pgrep` → `/usr/bin/pgrep` (run-23 §1) — so the two worlds above resolve to the second one: pkill **present**, zero matches. The old hook's no-op was the anchored pattern alone, not the applet's absence. The `/proc`-scan mechanism stands as specified: exact token comparison, no regex dialect, testable without the applet.

### 1.3 Full causal chain of A3

1. Replug → kernel `remove` uevent → script umounts `$MOUNT_POINT`. Live sandbox sessions hold the vfat mount **busy**: each session's sandbox recursively bind-mounted `/media/usb` (see 1.5), and a bind-mount clone in another mount namespace holds the source mount's refcount → `umount` fails `EBUSY` (error text lands in `udev.log` via `2>&1`, but no session is ever killed to release it).
2. `rmdir $MOUNT_POINT` fails `EBUSY` — rc unchecked, not logged (L52).
3. Kernel `add` uevent → `mount` of the new device on the same point fails `EBUSY` (the stale vfat is still mounted) — and the rc check at L36–39 actually inspects the **preceding `chmod`**'s rc, not `mount`'s, so the failure is not even reported as such.
4. The stale vfat stays mounted and is served by **every** session — old ones (snapshot taken at spawn) and any freshly reconnected one (its recursive bind of `/media/usb` re-captures the still-mounted stale vfat). The AV sees stale content.
5. A full sys-usb restart kills the sessions (channel stop → wrapper/socat teardown), which is why the anomaly "stays stale until a full sys-usb restart".

The doc claim at `docs/architecture/components/direct-usb-mount.md` L36 ("the anchored pattern matches the bwrap sandbox monitors only") is factually wrong and must be corrected (see §7).

### 1.4 bwrap signal semantics (verified in source) — the "no forwarding" statement

- **bwrap installs no signal handlers that forward signals.** The launcher's `monitor_child` only uses a signalfd for SIGCHLD (its own child-reaping bookkeeping); the monitor's `do_init` is a plain `wait()` loop; no `sigaction` for TERM/KILL exists anywhere.
- The chain dies through **kernel mechanisms**, all triggered by `--die-with-parent`:
  - `handle_die_with_parent()` = `prctl(PR_SET_PDEATHSIG, SIGKILL)` (L374–378), armed by **three** processes: the launcher (L3179, parent = socat connection process), the monitor (L614, parent = launcher), pid-2/sftp-server (L3556, parent = monitor). So killing any ancestor cascades SIGKILL down the chain.
  - Killing only the **sftp-server**: the monitor's `do_init` reaps it, the next `wait()` returns `ECHILD`, the monitor exits (L640–645), the launcher's eventfd gets the exit status and exits — full teardown.
  - **Fallback for the non-forwarding case** (required by the spec mandate): PDEATHSIG has a kernel-level arming race (it is only delivered if the parent dies *after* the `prctl`, and there is no delivery if the parent changed in between), and a process stuck in uninterruptible sleep (USB vfat I/O at unplug time) will not take the queued SIGKILL immediately. The spec therefore **never relies on the cascade**: it scans and kills every process of the chain directly (both bwrap-argv processes and the sftp-server), SIGTERM → bounded wait → SIGKILL escalation, ESRCH-tolerant. The cascade remains as defense-in-depth, not as the mechanism.
- Additionally, when the monitor (PID 1 of the sandbox namespace) dies, the kernel tears the PID namespace down and SIGKILLs any remaining member — a third, race-free guarantee. The direct-kill spec makes all three mechanisms redundant by construction.

### 1.5 `--bind` semantics — the open question is **resolved** (no lib change needed)

From upstream `bind-mount.c`: `bind_mount_fd()` performs `mount(src, dest, NULL, MS_SILENT | MS_BIND | (recursive ? MS_REC : 0), NULL)`. The option handler used by **both** `--bind` and `--ro-bind` is `setup_op_bind_mount_fd()` (bubblewrap.c L928, dispatch at L1285), which **unconditionally** adds `BIND_RECURSIVE`:

```c
/* We always bind directories recursively, otherwise this would let us
   access files that are otherwise covered on the host */
bind_result = bind_mount_fd (src_fd, dest_fd, BIND_RECURSIVE | options, &failing_path);
```

Consequences:
- Kernel plain-`MS_BIND` indeed does not include submounts — the original concern was real for a *non-recursive* bind. But current bwrap always binds directories **recursively**, so `--bind /media/usb /media/usb` **does** bring the vfat submount at `/media/usb/<LABEL>` into the sandbox mount table. This is consistent with the coordinator-verified live evidence (fresh sessions capture the vfat; the product works).
- The `bwrap.xml` of current upstream has **no `--rbind` option** — recursive is the only directory-bind behavior (the separate recursive flag was folded in, for the security reason quoted above). The previously proposed fallback ("switch to `--rbind`") is therefore **void**: there is no flag to switch to, and no change to `bwrap_args` is required.
- Residual verification (kept in the run-23 run sheet, §5.2): capture `bwrap --version` and the **new** session's sandbox mount table (the sftp-server pid's `mountinfo`) to confirm the deployed Alpine build exhibits the same recursive behavior. If it ever did not, the product would not work at all (it demonstrably does), so this is a version-confirmation check, not an open design risk.

---

## 2. Recommended kill mechanism

**Chosen: option (b) — a pure-busybox `/proc` scan inside `mdev-usb-storage.sh`.**

| Option | Verdict |
|---|---|
| (a) add `procps` and fix the pkill pattern | Rejected. New package dependency on a security-critical DomU (design rule #10; a procps CVE review would be required), and it still depends on a binary whose presence on the image was never verified. Also does not by itself fix the anchoring mistake unless the pattern is rewritten. |
| **(b) `/proc` scan in the sh script** | **Chosen.** Zero new dependencies; the script already runs as root via the eudev `RUN=` (root context already exists — no privilege change); every building block (`tr`, `head`, `sed`, `awk`, `kill`, `sleep`, globs) is a busybox applet present on Alpine and on POSIX test hosts; no ERE at all (exact string / `case` glob matching — immune to busybox-vs-procps regex dialects); fully unit-testable via an overridable proc root. |
| (c) controller-side kill (doas hop into the sys-usb controller) | Rejected. The eudev RUN script is **already root**, so a controller hop buys no privilege and no information; it contradicts the fixed maintainer anchor (reaction stays in the mdev script); it would add a doas entry, an MQTT/shell IPC path, and a new failure mode; and the channel-restart variant would change channel identity (new ring → client kill+remount) while touching the vchan xenstore node the design explicitly keeps out of disk events. Also, the "no python in udev scripts" rule would force a python sidecar — maximum complexity for zero gain. |

**Match rules (exact, no regex):**

- **Sandbox process** (kills launcher *and* monitor of every session, RW and RO alike): the first five argv tokens of `/proc/<pid>/cmdline` equal, after normalising token 0 to its basename:

  ```
  bwrap
  --tmpfs
  /
  --dir
  /media/usb
  ```

  Token 0 is normalised with `sed '1s|.*/||'` (handles `/usr/bin/bwrap` and bare `bwrap`; rejects `fakebwrap`). Tokens 1–5 are compared by **exact multi-line string equality** (no ERE, no glob). No unrelated process on sys-usb has this prefix: the only bwrap invocations on the domain are the sandbox wrappers (per-domain, one wrapper per SFTP channel), and their argv always starts with the lib-built sequence `…bwrap --tmpfs / --dir /media/usb` (`bwrap_args` L288–289). Token 6 (`--bind` or `--ro-bind`) is intentionally **not** part of the match — the kill is mode-independent. **Coupling note**: token 4 is the lib constant `SFTP_ROOT` (`_sys_usb_controller.py` L80); if that constant ever changes, this matcher must change with it (keep the comment in the script pointing at it).
- **Survivor escalation**: argv[0] ends with `/sftp-server` (exact path `/usr/lib/ssh/sftp-server`, lib constant `SFTP_SERVER` L81). Safe on this domain: **no sshd exists on sys-usb** — only the sandbox wrappers exec sftp-server. This makes the kill complete even in the PDEATHSIG arming-race / D-state windows described in §1.4.

**Kill round**: collect all matching pids → `kill -TERM` each (log every pid, tolerate ESRCH — a session may exit between scan and kill) → `sleep 1` → rescan with the same rules → `kill -KILL` each survivor (log). **Zero matches ⇒ immediate return with a "no session" log line and no sleep** (keeps the common path cheap). The script logs every pid and every round to the udev log, so run-23 can prove zero survivors.

---

## 3. Script hardening spec (decision-complete)

Target file: `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` (busybox-ash POSIX sh; comments in English — the current French comments are replaced as part of this change).

### 3.1 Testability hooks (production defaults preserved)

```sh
PROC_DIR=${PROC_DIR:-/proc}            # fake proc tree in tests
MOUNTS_FILE=${MOUNTS_FILE:-/proc/mounts}  # stale-mount detection, faked in tests
MOUNT_ROOT=${MOUNT_ROOT:-/media/usb}   # hermetic tests (mount point = $MOUNT_ROOT/$LABEL)
LOG_FILENAME=${LOG_FILENAME:-/var/log/safecor/udev.log}
```

All four default to the real appliance values; the kill matcher's token 4 stays the **literal** `/media/usb` (lib constant, §2), independent of `MOUNT_ROOT`.

### 3.2 Branch structure (ordering is normative)

```
parse LABEL/FS/MOUNT_POINT/DEVICE (unchanged; English comments)
mkdir -p $(dirname $LOG_FILENAME)

if ACTION == add:                          branch ADD
if ACTION == change and FS non-empty:      branch ADD   (same sequence as today's guard)
if ACTION == remove:                       branch REMOVE

refresh: kill_sessions        (UNCONDITIONAL, every action, AFTER the branch work)
exit 0                              (script rc is always 0: retry of a failed
                                     disk event is the kernel's next uevent,
                                     not the script exit code)
```

**Branch ADD** (mount must complete **before** the refresh kill — the reconnecting clients must land on a snapshot that contains the new mount):

1. **Stale cleanup**: if `is_mounted "$MOUNT_POINT"` (exact second-field match in `$MOUNTS_FILE`) — i.e. a previous remove failed — log it and run `umount_with_retry "$MOUNT_POINT"`.
2. `echo` the mount intent lines (today's L27–28, with the duplicated `>> $LOG_FILENAME >> $LOG_FILENAME` typo fixed).
3. `mkdir -p "$MOUNT_POINT"`; `chown svc-sys-usb-sftp:safecor "$MOUNT_POINT"` and `chmod 770 "$MOUNT_POINT"` — **rc now checked and logged** (failure is non-fatal: the vfat view is governed by the `uid=/gid=/umask=` mount options; today these rc's are silently swallowed or mis-attributed).
4. `mount -o uid=$(id -u svc-sys-usb-sftp),gid=2000,umask=007 $DEVICE "$MOUNT_POINT"` with **explicit rc capture**: success → `mount …: success`; failure → **loud** `ERROR: mount $DEVICE on $MOUNT_POINT failed (rc=$rc); the disk stays unmounted until the next disk event`. (Mount options unchanged — the planned `noexec,nosuid,nodev` hardening is a separate tracked change and must not be mixed into this fix.)
5. **No in-script mount retry**: the kernel re-issues `change`/`add` uevents; those are the retry mechanism, and each re-enters step 1.

**Branch REMOVE** (kill must precede umount — the live sessions' bind clones are what make the umount `EBUSY`):

1. `echo "Umounting …"` (typo fixed).
2. `umount_with_retry "$MOUNT_POINT"` (§3.3).
3. On success: `rmdir "$MOUNT_POINT"` with rc check + log (kill-first makes EBUSY impossible in the normal case). On umount failure: `rmdir … skipped (umount failed)` log line.
4. **`umount -l` is deliberately not used**: a lazy umount would keep the stale superblock alive, leaving the old vfat "mounted" so that the next `add` would stack a second mount on the same point.

**Refresh (all actions)**: `kill_sessions` after the branch work. For `add`: forces reconnects into a fresh snapshot that includes the new mount. For `remove`: cheap no-op (log line, no sleep) unless a client reconnected during the umount window — in which case that new session sees the correctly **empty** tree (the disk is physically absent), and the kill closes the race.

### 3.3 Helper functions (reference implementation — this *is* the spec)

```sh
log() {
    echo "$1" >> $LOG_FILENAME 2>/dev/null
}

# First 5 argv tokens must be <bwrap> --tmpfs / --dir /media/usb
# (token0 normalised to basename; exact string compare, no regex).
# Token4 is SFTP_ROOT from _sys_usb_controller.py — keep in sync.
is_sandbox_proc() {
    toks=$(tr '\0' '\n' < "$PROC_DIR/$1/cmdline" 2>/dev/null | head -n 5)
    [ -n "$toks" ] || return 1
    norm=$(printf '%s\n' "$toks" | sed '1s|.*/||')
    [ "$norm" = "$(printf 'bwrap\n--tmpfs\n/\n--dir\n/media/usb')" ]
}

# Survivor escalation: no sshd on sys-usb, only the sandbox execs sftp-server.
is_sftp_proc() {
    tok1=$(tr '\0' '\n' < "$PROC_DIR/$1/cmdline" 2>/dev/null | head -n 1)
    case $tok1 in
        */sftp-server|sftp-server) return 0 ;;
        *) return 1 ;;
    esac
}

# Tear down every sandboxed sftp session: SIGTERM, 1 s, SIGKILL the survivors.
# ESRCH-tolerant (a session may die between scan and kill). Logs every pid
# and every round. No pkill: the old anchored pattern never matched (see
# issue) and the pkill binary's presence on the image was never verified
# at the time (run-23 later verified both applets present — the no-op was
# the anchored pattern alone, see §1.2 addendum).
kill_sessions() {
    term_pids=""
    for d in "$PROC_DIR"/[0-9]*; do
        [ -r "$d/cmdline" ] || continue
        p=${d##*/}
        if is_sandbox_proc "$p" || is_sftp_proc "$p"; then
            term_pids="$term_pids $p"
        fi
    done
    if [ -z "$term_pids" ]; then
        log "refresh: no sftp session to terminate"
        return 0
    fi
    for p in $term_pids; do
        if kill -TERM "$p" 2>/dev/null; then
            log "refresh: SIGTERM $p"
        else
            log "refresh: SIGTERM $p failed (exited?)"
        fi
    done
    sleep 1
    for d in "$PROC_DIR"/[0-9]*; do
        [ -r "$d/cmdline" ] || continue
        p=${d##*/}
        if is_sandbox_proc "$p" || is_sftp_proc "$p"; then
            if kill -KILL "$p" 2>/dev/null; then
                log "refresh: SIGKILL $p (survived SIGTERM)"
            else
                log "refresh: SIGKILL $p failed (exited?)"
            fi
        fi
    done
}

# Exact second-field match of $MOUNTS_FILE (space-separated: dev mp fs opts).
is_mounted() {
    awk -v mp="$1" '$2 == mp { found = 1; exit } END { exit found ? 0 : 1 }' \
        "$MOUNTS_FILE" 2>/dev/null
}

# Kill the sessions first (their recursive bind mounts hold the disk mount
# busy), then umount; retry 3x because a client may re-spawn a session
# between the kill and the umount (the DomU watchdog remounts the sshfs
# on session death and dials in again). Never `umount -l` (see branch
# REMOVE). Returns 0 on success.
umount_with_retry() {
    mp=$1
    i=1
    while [ "$i" -le 3 ]; do
        kill_sessions
        umount "$mp" >> $LOG_FILENAME 2>&1
        rc=$?
        if [ "$rc" -eq 0 ]; then
            log "umount $mp: success (attempt $i)"
            return 0
        fi
        log "umount $mp: attempt $i/3 failed (rc=$rc)"
        i=$((i + 1))
        if [ "$i" -le 3 ]; then
            sleep 1
        fi
    done
    log "ERROR: umount $mp failed after 3 attempts; the stale mount persists, the next disk event will retry the stale cleanup"
    return 1
}
```

**Timing budget** (worst case per event, only when sessions exist and the disk is busy): add-with-stale ≈ kill(≤1 s) + 3×(kill + 1 s + umount) + mount + refresh kill(≤1 s) ≈ ≤ 7–8 s; plain replug (remove+add) ≈ ≤ 10 s — within the observed ≈ 11 s replug window and acceptable for an eudev `RUN` program (no strict per-program timeout; blocks only that device's event queue). All waits are skipped when no session matches.

**Removed**: the trailing `pkill -f "^bwrap.*sftp-server" 2>/dev/null` (L80) — replaced by the unconditional `kill_sessions`. Keep the explanatory comment block (rewritten: today's L75–79 comment states the false "matches the bwrap monitors only" claim — replace with the corrected mechanism so nobody "simplifies" it back to pkill).

---

## 4. AV-side (sshfs client) end-to-end verification — **no client change required**

> **SUPERSEDED (2026-12-05, run 23 — finding F23-2)**: the "no client change required" conclusion of this section is **wrong**. Item 2's in-place `reconnect` demonstrably fails on a USB replug: the channel identity is unchanged (run-23 §2 negative control — the sftp xenstore nodes are byte-identical), so the client's `channel_identity_action` returns `"same"` and the identity monitor stays silent; the `reconnect` option re-dials the SFTP session in-process, but the in-flight FUSE requests are **never re-queued** — the first I/O after every replug deadlocked on both business DomUs (3/3 replugs, recovered only by a DomU restart). Item 6's path (sshfs process death → watchdog remount) is the only one that heals: run 23 §3 showed it fire on every sys-usb restart and heal cleanly. **Issue #280 removes the `reconnect` option** so every session loss is a sshfs process death that funnels through the watchdog — see [sshfs-replug-deadlock design note](../sshfs-replug-deadlock/design-note.md). The rest of this section (items 1, 3, 4, 5 — the server-side chain and the channel-identity decoupling) remains accurate.

Verified against `_direct_mount_manager.py` (sshfs opts L718–731, `__mount` L758–800, watchdog L431–442, `channel_identity_action` L66–121, identity monitor L447–572).

1. **Server side**: the refresh kill terminates the launcher+monitor+sftp-server of every connection. The per-connection socat EXEC child dies with them; socat closes the UNIX side of that connection; the sys-usb `vchan-socket-proxy -m server` sees the EOF and closes the corresponding vchan connection.
2. **AV side**: the AV's `vchan-socket-proxy -m client` exits; sshfs's libssh2 detects the closed SFTP channel; the **`reconnect`** option (L727) re-establishes the SFTP session **in-process** — re-running `ssh_command` (the vchan client script), a new vchan connection to the **same** channel node, no sshfs process restart, no FUSE mount teardown (no zombie process, no watchdog involvement).
3. **sys-usb accepts**: the `vchan-socket-proxy -m server` (never killed) accepts the new vchan connection and dials the **still-alive** socat listener (never killed — its argv matches neither rule), which forks a new connection → new wrapper exec → **new bwrap chain with a fresh mount-table snapshot** (recursive bind of `/media/usb`, §1.5).
4. **Channel identity untouched**: the socat listener, the vchan-socket-proxy server, and the xenstore channel node (`/local/domain/system/vchan/<domain>/sftp`: domid, ring ref, event channel) are all unchanged → the AV's `channel_identity_action` returns `"same"` → the identity monitor correctly does **not** restart the channel. Disk events and channel lifecycle stay decoupled, exactly as designed.
5. **Transients are correct states**: between the remove-kill and the add-mount, a reconnect sees `/media/usb/<LABEL>` empty — the physically correct state (disk absent). The add-branch ordering (mount before refresh kill) guarantees the final reconnect lands on the snapshot **with** the new disk; no mount-settling delay or client-side logic is needed.
6. **Safety net**: if sshfs itself ever dies (it shouldn't — reconnect is in-process), the watchdog (L431–442) remounts. No change.
7. **Client-visible caveat (existing semantics, documented)**: during the reconnect window, in-flight FUSE operations and already-open file handles may error; product code must re-stat/re-open after a disk event (the `System.is_usb_mountpoint_ready()` / `on_usb_mountpoint_ready` hooks are the product-side mechanism). This is identical to what already happens on any channel drop that `reconnect` heals — no new risk class.

**No code change in `_direct_mount_manager.py`, `_sys_usb_controller.py`, `safecor-dm-channels.py`, or the udev rules.**

---

## 5. Test plan

### 5.1 Unit tests — new `python/emulator/tests/test_mdev_usb_storage.py`

Rationale for location: the emulator suite is the appliance-level test surface ("reproduces the appliance on a plain machine"); the script is not part of the `safecor` lib package, so `python/lib/src/tests/` is not the right home. Precedent for repo-root resolution: `python/lib/src/tests/test_packages.py` (`REPO_ROOT = Path(__file__).resolve().parents[4]`); for this file: `parents[3]`.

**Mechanism** (portable: runs under `/bin/sh` on macOS and Linux CI; the script must stay POSIX sh anyway):

- Locate the script at `<repo>/setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` (skip the whole file with a clear message if the repo layout changes).
- Per-test `tmp_path` workspace:
  - **PATH shim dir** with executable sh stubs: `mount` (appends its full argv to an invocations file; configurable rc via a state file; when "already mounted" state is set, rc 32 + `device is busy` on stderr), `umount` (same; an EBUSY counter file lets a case fail N times then succeed), `rmdir`, `id` (echoes a fixed uid), and a **`pkill` canary** that logs its invocation and exits 99 — asserted **never** invoked in every test case (guards against any regression that reintroduces the pkill dependency). Not shimmed: `tr`, `head`, `sed`, `awk`, `sleep`, `kill` (builtin), `mkdir`, `chown`, `chmod` — real system binaries; the test needs only POSIX coreutils/awk, universal on macOS and CI.
  - **Fake proc tree** (`PROC_DIR`): numeric dirs with NUL-separated `cmdline` bytes:
    - `99001`, `99002`: `/usr/bin/bwrap \0 --tmpfs \0 / \0 --dir \0 /media/usb \0 --bind \0 …` (launcher + monitor — **must be killed**)
    - `99010`: same but token 5 `--ro-bind` (RO session — **must be killed**)
    - `99003`: `/usr/lib/ssh/sftp-server \0 -u \0 077` (**must be killed**, escalation)
    - `99004`: `socat \0 UNIX-LISTEN:… \0 EXEC:…` (never)
    - `99005`: `python3 \0 /usr/lib/safecor/safecor-sys-usb-controller.py` (never)
    - `99006`: `/usr/bin/vchan-socket-proxy \0 -m \0 server \0 …` (never)
    - `99007`: `/usr/bin/bwrap \0 --tmpfs \0 / \0 --dir \0 /other \0 …` (never — different bind root)
    - `99008`: `/usr/bin/fakebwrap \0 --tmpfs \0 / \0 --dir \0 /media/usb` (never — basename check)
    - `99009`: `/usr/bin/bwrap \0 --ro-bind \0 /etc \0 /etc` (never — no `--tmpfs /` prefix)
  - **Fake mounts file** (`MOUNTS_FILE`) and **`MOUNT_ROOT`** = a tmp dir (hermetic mount points); `LOG_FILENAME` = a tmp file.
  - Invocation: `subprocess.run(["/bin/sh", str(script)], env={ACTION, DEVNAME="/dev/sda1", ID_FS_TYPE="vfat", ID_FS_LABEL_ENC="TESTDISK", PROC_DIR, MOUNTS_FILE, MOUNT_ROOT, LOG_FILENAME, PATH=shimdir+":"+system}, timeout=30)`; assert rc == 0.
- **Assertions** (order-sensitive over the invocation log + the script log):
  - TERM pids exactly {99001, 99002, 99003, 99010}; no TERM for 99004–99009; because the fake proc entries are static, the KILL round must be attempted for the same set (both rounds evidenced in the log).
  - Ordering invariants: refresh/kill lines **before** any `umount` attempt (remove); `umount` before `rmdir`; stale `umount` before `mount` (add-with-stale); `mount` before the final refresh kill (add).
  - `pkill` canary never invoked.

**Test cases**:

1. `test_add_fresh_mounts_and_refreshes` — mount invoked once with the device, the `MOUNT_ROOT/TESTDISK` point, and `uid=<shim>,gid=2000,umask=007`; success line logged; refresh round runs; rc 0.
2. `test_add_stale_mount_cleans_up_first` — fake mounts file contains the point; umount shim fails EBUSY once then succeeds; assert stale-cleanup log, order stale-umount → mount, re-kill before the retry.
3. `test_remove_kill_before_umount_with_retry` — umount shim: EBUSY, EBUSY, success; assert 3 attempts, kill round before each, rmdir after success.
4. `test_remove_umount_persistent_failure` — umount always EBUSY; assert exactly 3 attempts, the loud `ERROR` line, `rmdir … skipped`, script rc 0 (event "handled"; retry = next uevent).
5. `test_add_mount_failure_is_loud` — mount shim rc 32; assert the `ERROR: mount … failed (rc=32)` line; script rc 0; refresh still runs.
6. `test_change_mounts_when_fs_present` and `test_change_noop_when_fs_empty` — change with `ID_FS_TYPE=vfat` follows the ADD sequence; with empty FS: no mkdir/mount, only the refresh kill.
7. `test_no_session_is_instant` — empty fake proc; assert the `no sftp session to terminate` line and **no** `sleep`-induced delay (wall-clock < 2 s) — the common path stays cheap.

### 5.2 Hardware validation — run-23 run sheet additions (Saphir)

1. Replug a USB disk; capture `tail -f /var/log/safecor/udev.log` timeline: refresh rounds (pids, TERM/KILL), umount rc, mount rc, rmdir rc.
2. Premise evidence: `which pkill || echo "pkill absent"`, `bwrap --version`.
3. Fresh-session snapshot evidence: from the sftp-server pid of a **new** session, `cat /proc/<pid>/mountinfo | grep -F media` — confirm the vfat entry is present (confirms the deployed bwrap's recursive-bind behavior, §1.5).
4. AV state before/after: `mount | grep sshfs` and an `ls` of the mounted disk showing the **new** disk's content. *Superseded expectation (issue #280, 2026-12-05)*: the original wording expected the same sshfs pid (in-process reconnect, no restart); run 23 showed that path deadlocks (F23-2) and #280 removed `reconnect` — the expectation is now the **opposite**: the sshfs pid **changes** (a watchdog remount), within ~15 s of the replug and without a DomU restart.
5. **A3 acceptance**: new disk content visible on the AV **within 15 s of replug, without restarting sys-usb** (previously required a full sys-usb restart).
6. Regression: plug/unplug twice in a row; two disks with distinct labels; verify no cross-kill of unrelated processes (process list diff before/after) and that the debug tty tunnel (create-tty-tunnel.sh) is unaffected.

---

## 6. Attack-surface evolution (design rule #10)

- **No new package**: no procps (option (a) rejected). The script's dependency set is unchanged (busybox applets already present).
- **No privilege change**: the eudev `RUN=` program already runs as root; the kill operates with the same privilege the script already uses for `mount`/`umount`. No new doas entries, no controller IPC.
- **Kill scope is exact**: only processes whose argv starts with the sandbox prefix (`…/bwrap --tmpfs / --dir /media/usb`) or whose argv[0] is the sftp-server path. No other sys-usb process matches (verified chain inventory, §1.1). Worst-case effect of the kill = the intended session teardown; no DoS or privilege path beyond the pre-existing root mount/umount actions.
- **Reduced surface vs today**: removes the dependency on the presence/regex-dialect of a `pkill` binary whose existence on the image was never verified; eliminates ERE matching entirely (exact string comparison).
- **Reads**: the scan reads every `/proc/[0-9]*/cmdline` (root, read-only). TOCTOU (pid dies between scan and kill) is handled by ESRCH-tolerant kill + logging.
- **`create-tty-tunnel.sh` rewrite — in scope (amended 2026-12-04)**: originally flagged as a separate follow-up issue; per the 2026-12-04 decision it is part of #279 as its own commit. The script is ported to the same regex-free `/proc`-scan helpers (literal substring + exact basename compare, duplicated — no applet dependency, so the latent `pkill`/`pgrep` presence bug is eliminated), with TERM→1 s→KILL escalation and per-attempt logging. Its matching stays a plain substring (known prefix-match limitation, SEC-002, tracked §10).

---

## 7. Files affected

| File | Change |
|---|---|
| `setup/packages/safecor/safecor-sys-usb/mdev-usb-storage.sh` | **Rewritten** per §3: kill mechanism (`kill_sessions` + matchers), `umount_with_retry`, `is_mounted`, rc-checked `mount`/`chown`/`chmod`/`rmdir` with loud failure logs, stale-cleanup in ADD, English comments, fixed duplicated-redirect typos, explicit `exit 0`, four testability hooks with production defaults, corrected header comment. Plus the **SEC-001 fix** (2026-12-04, Security verdict): the attacker-controlled volume label is whitelisted to a safe single path component and the computed mount point is contained under `MOUNT_ROOT`; quoted `LOG_FILENAME` redirections (SEC-005). |
| `setup/packages/safecor/safecor-sys-usb/create-tty-tunnel.sh` | **Rewritten** (in scope per the 2026-12-04 amendment): regex-free `/proc`-scan helpers (no `pkill`/`pgrep`), TERM→1 s→KILL escalation with per-attempt logging; setsid loop, abort-if-exists and kill-leftover semantics preserved; `PROC_DIR` testability hook. |
| `setup/packages/safecor/safecor-sys-usb/APKBUILD` | `sha512sums` recalculation for **both** rewritten scripts (L74 `mdev-usb-storage.sh`, L78 `create-tty-tunnel.sh`); bump the patch version per the project versioning rule (bug fix → last digit: `pkgver=2.0` unchanged, `pkgrel 0→1`, confirm the package's established mapping). `depends` (L15) unchanged — **no procps added**. |
| `python/emulator/tests/test_mdev_usb_storage.py` | **New**: the §5.1 pytest-driven shell test (7+ cases), plus the SEC-001 crafted-label cases (4 parametrized). |
| `python/emulator/tests/test_create_tty_tunnel.py` | **New**: pytest-driven shell test of the tty hook (6 cases, same harness as §5.1). |
| `docs/architecture/components/direct-usb-mount.md` | Correct the L36 claim ("the anchored pattern matches the bwrap sandbox monitors only" — false: it matched nothing; document the absolute-argv[0] root cause) and replace with the actual mechanism: two bwrap-argv processes per connection (launcher + monitor), the 5-token `/proc`-scan match, SIGTERM→1 s→SIGKILL, kill-before-umount + 3×retry + re-kill, unconditional post-branch refresh kill, loud logging, channel-identity-untouched invariant. Add a short "Replug self-heal" subsection covering A3. |
| `docs/plans/mdev-replug-selfheal/design-note.md` | This design note, as a working plan (committed with the fix). |

**Explicitly unchanged**: `_sys_usb_controller.py` (incl. `bwrap_args` — the `--bind` open question is resolved, no `--rbind` exists or is needed), `_direct_mount_manager.py`, `safecor-dm-channels.py`, `99-usbdisks.rules`, `doas-svc-sys-usb-controller.conf`, `safecor-sys-usb-controller.initd`, the lib test baselines (`test_bwrap_args_rw`/`test_bwrap_args_ro` stay green — no lib change). (`create-tty-tunnel.sh` was originally listed here as a follow-up issue; the 2026-12-04 amendment moved it into the table above.)

---

## 8. Impact on existing systems

- **sys-usb**: the session refresh now actually fires on every disk event (this *restores* the documented, intended behavior — the doc always claimed sessions are killed on every disk event; the bug made that a no-op). Consequence: existing AV SFTP connections experience a brief, recurring SFTP drop + in-process reconnect on every plug/unplug (previously: no drop, but stale data). In-flight I/O at the moment of a disk event may error (inherent to session teardown — unchanged from the design's intent).
- **Business DomUs (AVs)**: no mount/identity lifecycle change (sshfs pid and FUSE mount persist across disk events; only the SFTP session re-establishes). Product code that caches open handles across disk events must re-open — an existing property of any reconnect, not a new one.
- **Dom0**: none (no vchan/xenstore/channel-node interaction — deliberately).
- **Latency**: disk visibility after plug gains ≤ ~2 s in the common case (refresh kill when sessions exist) and ≤ ~8 s in the stale-recovery worst case — acceptable against the ≈ 11 s observed replug window; the no-session path is instant.
- **Observability**: `udev.log` now records every branch outcome (mount/umount/rmdir rc, stale-cleanup, kill rounds with pids) — the previous silent-failure mode (rc of `chmod` mis-checked, `rmdir` unchecked) is gone, which is what made A3 invisible until the restart.

## 9. Acceptance criteria

1. New `test_mdev_usb_storage.py` passes; full emulator suite and full lib `pytest` pass (non-regression); `ruff format`/`ruff check` clean on all touched/added Python; coverage ≥ 85 % on added code.
2. `mdev-usb-storage.sh` contains no `pkill`/`pgrep`; `ruff`-equivalent shell sanity (busybox `ash -n` syntax check) passes.
3. APKBUILD `sha512sums` recalculated for the modified script; version bumped patch-only.
4. Doc correction committed (`direct-usb-mount.md`).
5. **Run-23 (hardware)**: all §5.2 captures succeed — replug self-heals in ≤ 15 s without a sys-usb restart; the old "stale until full restart" behavior no longer reproduces; udev.log shows kill-before-umount ordering and zero surviving session pids; fresh-session `mountinfo` contains the vfat mount; no unrelated process is killed; the tty tunnel and the channel identity are unaffected.

---

### Residual open items (non-blocking, for the run sheet)

- Run-23 to capture `bwrap --version` + fresh-session `mountinfo` on the deployed Alpine build (confirms §1.5 on the exact shipped version — source analysis covers current upstream; live evidence covers the product).
- ~~`create-tty-tunnel.sh` hardening — separate issue (flagged §6)~~ — **superseded (2026-12-04)**: the tty rewrite is in scope for #279 as its own commit (see the §6/§7 amendments).
- The planned mount-options hardening (`noexec,nosuid,nodev`) and the `logger`-migration of the sys-usb scripts remain separate tracked changes (`docs/plans/unmerged-1.4-features.md`) and are intentionally not mixed into this fix.

## 10. Security & review findings — tracked items (2026-12-04)

Security audit (SEC-XXX) and independent review (REV-XXX) of the #279 working tree, 2026-12-04. Verdicts: Security **REJECTED** on the pre-existing SEC-001 alone (2026-12-04) — **fixed in this change** (§7, mdev line); incremental Security re-audit of the remediation delta (2026-12-04): **APPROVED** — SEC-001 **CLOSED** (whitelist after `%b` decode, POSIX-correct, quoted containment check, 4 regression cases, checksums verified, no new entry point/privilege/dependency; attack surface −1 exploitable vector, +0 otherwise); SEC-011/SEC-012 informational, recorded below. Reviewer: **CONFORMS_WITH_NOTES** — REV-001 (doc correction), REV-002 (tty scope — settled by the §6/§7 amendments), REV-003 (run-22 L96 rewording), REV-004 (E741 rename) all fixed 2026-12-04; REV-005 closed by `test_create_tty_tunnel.py`.

| ID | Severity | Finding | Status / deadline |
|---|---|---|---|
| SEC-001 | High (pre-existing) | Unsanitized USB volume label → root `mkdir`/`chown`/`chmod`/`mount`/`umount`/`rmdir` on an attacker-influenced path (path traversal over system directories of sys-usb) | **Fixed in #279** (2026-12-04): strict label whitelist + mount-point containment check + 4 emulator cases (`test_crafted_label_is_contained_under_mount_root`) |
| SEC-005 | Low | Unquoted `$LOG_FILENAME` in the log redirections (hygiene) | **Fixed in #279** (2026-12-04) |
| SEC-002 | Low | tty tunnel marker matched as a plain substring (a `ttyUSB1` tunnel could be killed on a `ttyUSB0` remove; the packaged rules wire only `ttyUSB0`, so triggering needs a manually extended setup) | Open — follow-up issue, deadline 2026-12-18: exact-argument matching (same class as the mdev 5-token matcher) |
| SEC-003 | Low | Unconditional `kill_sessions` on non-mutating udev actions too (`move`/`offline`/`online`): SFTP sessions churn on events that changed nothing (self-healing, availability blip only) | Open — follow-up issue, deadline 2026-12-18: run the final refresh only when a branch acted (`refresh_needed` flag) or add an `ACTION` filter to the rule |
| SEC-004 | Low (pre-existing) | XenStore monitor: after the reader gives up (5 consecutive `read_watch` failures) `__monitoring_running` stays True — monitoring is silently dead forever, watch queue grows unboundedly | Open — follow-up issue, deadline 2026-12-18: reset the flag in a `finally` so a later `monitor()` respawns the reader |
| SEC-010 | Info (pre-existing) | `XenStore.write()` logs the node value in clear text on failure | Open — follow-up issue, deadline 2026-12-18: mask the value / log key only |
| REV-006 | Info | tty `/proc` scan forks 2 processes per scanned pid (hundreds of forks per event, debug-mode-only, rare serial events) | Accepted — no action; a single-pass scan is a possible future cleanup |
| SEC-011 | Info (re-audit 2026-12-04) | Two disks whose labels both map to `NONAME` share the mount point: on the second add the first is treated as stale, unmounted and its SFTP sessions killed (data intact; availability/confusion only). Pre-existing collision class (two disks with the same safe label behaved the same); the delta only widens the input set reaching `NONAME` | Accepted — backlog, no deadline: optionally append a device-derived 4-hex suffix on collision and reword the "stale mount" log line (L160) |
| SEC-012 | Info (re-audit 2026-12-04) | The whitelist bracket `*[^A-Za-z0-9._-]*` is POSIX-correct under the C/POSIX locale (Alpine default); under a non-C locale the `A-Z`/`a-z` ranges could over-accept accented characters — cosmetic only, traversal bytes are rejected in every locale | Accepted — no action; recorded in case a non-C locale is ever set in the sys-usb domain |
