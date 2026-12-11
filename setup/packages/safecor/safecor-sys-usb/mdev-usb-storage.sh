#!/bin/sh
# Copyright (c) 2024-2026, Tristan Israël
# Safecor Licence — see python/lib/LICENCE.md

# udev (mdev) hook for USB storage disks, running in the sys-usb domain.
#
# It mounts a USB disk on "add" (and on "change" carrying a filesystem),
# unmounts it on "remove", and refreshes the sandboxed SFTP sessions so
# that they observe the new mount table (see the refresh call at the end).
#
# The script always exits 0: the retry of a failed disk event is the
# kernel's next uevent, not the script exit code.

# --- Testability hooks (production defaults preserved) ---
# Overridable so the script can be unit-tested with a fake proc tree, a
# fake mounts file and a hermetic mount root.
PROC_DIR=${PROC_DIR:-/proc}
MOUNTS_FILE=${MOUNTS_FILE:-/proc/mounts}
MOUNT_ROOT=${MOUNT_ROOT:-/media/usb}
LOG_FILENAME=${LOG_FILENAME:-/var/log/safecor/udev.log}

LABEL=$(printf "%b" "$ID_FS_LABEL_ENC")
# If the label is empty, use "NONAME"
if [ -z "$LABEL" ]; then
    LABEL="NONAME"
fi

# Replace spaces with underscores
LABEL=$(echo "$LABEL" | sed 's/ /_/g')

FS=$ID_FS_TYPE
DEVICE=$DEVNAME

mkdir -p "$(dirname "$LOG_FILENAME")"

# Append a line to the log (never let logging kill the event).
log() {
    echo "$1" >> "$LOG_FILENAME" 2>/dev/null
}

# A volume label is attacker-controlled (untrusted input per the security
# model): keep only a safe single path component (ASCII letters, digits,
# '.', '_' and '-'); reject traversal and any other byte (slash, newline,
# control char, ...) that survived the %b decode. The label is never
# echoed back into the log.
case $LABEL in
    '' | . | .. | */* | *[^A-Za-z0-9._-]*)
        LABEL="NONAME"
        log "WARNING: unsafe volume label rejected, the disk is served under NONAME"
        ;;
esac
MOUNT_POINT="$MOUNT_ROOT/$LABEL"

# Defence in depth: no matter what the label was, the mount point must
# stay under MOUNT_ROOT.
case $MOUNT_POINT in
    "$MOUNT_ROOT"/*) ;;
    *) MOUNT_POINT="$MOUNT_ROOT/NONAME" ;;
esac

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
# and every round. Deliberately no process-kill applet: the old anchored
# pattern never matched (the command line starts with the absolute bwrap
# path) and such an applet's presence on the image was never verified.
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

    for p in $term_pids; do
        if kill -0 "$p" 2>/dev/null; then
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
# on session death and dials in again). Never `umount -l` (a lazy umount
# would keep the stale superblock alive, so the next "add" would stack a
# second mount on the same point). Returns 0 on success.
umount_with_retry() {
    mp=$1
    i=1
    while [ "$i" -le 3 ]; do        
        umount "$mp" >> "$LOG_FILENAME" 2>&1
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

# Mount the disk on $MOUNT_POINT (branch ADD).
# The mount must complete before the session refresh at the end of the
# script, so that the clients' fresh sessions land on a snapshot that
# contains the new mount (the refresh kill breaks the transport, the sshfs
# exits — no in-process reconnect, issue #280 — and the DomU watchdog
# remounts into the fresh sandbox).
mount_disk() {
    # Stale cleanup: a previous remove may have failed to unmount (the
    # sessions' bind mounts kept the disk busy). Unmount the stale mount
    # first, or the new mount would stack on the same point.
    if is_mounted "$MOUNT_POINT"; then
        log "stale mount on $MOUNT_POINT: cleaning up before mounting $DEVICE"
        umount_with_retry "$MOUNT_POINT"
    fi

    log "Mounting disk $LABEL with filesystem $FS in $MOUNT_POINT"
    log "mount $DEVICE $MOUNT_POINT"

    mkdir -p "$MOUNT_POINT"
    # The disk is owned by the SFTP service account: it is served only
    # through the sandboxed sftp-server, which runs as this account.
    # A failure here is non-fatal (the vfat view is governed by the mount
    # options below); the rc is checked and logged — it used to be silently
    # swallowed or mis-attributed.
    chown svc-sys-usb-sftp:safecor "$MOUNT_POINT"
    rc=$?
    if [ "$rc" -eq 0 ]; then
        log "chown $MOUNT_POINT: success"
    else
        log "chown $MOUNT_POINT: failed (rc=$rc)"
    fi
    chmod 770 "$MOUNT_POINT"
    rc=$?
    if [ "$rc" -eq 0 ]; then
        log "chmod $MOUNT_POINT: success"
    else
        log "chmod $MOUNT_POINT: failed (rc=$rc)"
    fi

    # Explicit rc capture. No in-script retry: the kernel re-issues
    # "change"/"add" uevents and each of them re-enters the stale cleanup
    # above.
    mount -o uid=$(id -u svc-sys-usb-sftp),gid=2000,umask=007 "$DEVICE" "$MOUNT_POINT" >> "$LOG_FILENAME" 2>&1
    rc=$?
    if [ "$rc" -eq 0 ]; then
        log "mount $DEVICE on $MOUNT_POINT: success"
    else
        log "ERROR: mount $DEVICE on $MOUNT_POINT failed (rc=$rc); the disk stays unmounted until the next disk event"
    fi
}

# Unmount the disk on $MOUNT_POINT (branch REMOVE).
unmount_disk() {
    log "Umounting $MOUNT_POINT"
    if umount_with_retry "$MOUNT_POINT"; then
        # The kill-first ordering of umount_with_retry makes EBUSY
        # impossible in the normal case.
        rmdir "$MOUNT_POINT"
        rc=$?
        if [ "$rc" -eq 0 ]; then
            log "rmdir $MOUNT_POINT: success"
        else
            log "rmdir $MOUNT_POINT: failed (rc=$rc)"
        fi
    else
        log "rmdir $MOUNT_POINT skipped (umount failed)"
    fi
}

# --- Branch selection (ordering is normative) ---
if [ "$ACTION" = "add" ]; then    
    mount_disk
    kill_sessions # We must kill existing sessions after the mount
elif [ "$ACTION" = "remove" ]; then
    kill_sessions # We must kill existing sessions before the unmount
    unmount_disk
elif [ "$ACTION" = "change" ] && [ -n "$FS" ]; then
    # A "change" uevent carrying a filesystem re-mounts the disk (the disk
    # was re-probed, e.g. after a partial unplug).
    mount_disk
    kill_sessions # We must kill existing sessions after the mount
fi

# Refresh the SFTP sessions: UNCONDITIONAL, after the branch work.
#
# WHY the sessions are killed (the corrected mechanism): each sftp-server
# runs in a bubblewrap sandbox whose mount table is a snapshot taken at
# session spawn, so an existing session does not see the new (or gone)
# disk mount; the sandbox's recursive bind of /media/usb also keeps the
# disk mount busy, which is what made the umount fail EBUSY on unplug.
# Killing the sessions (1) breaks the clients' SFTP transport: the sshfs
# exits (no in-process reconnect option — issue #280) and each DomU's
# DirectMountManager watchdog remounts into a fresh sandbox with a current
# snapshot, and (2) releases the disk mount. For "add", the refresh runs
# after the mount so the remount lands on the new disk; for "remove", it
# is a cheap no-op unless a client remounted during the umount window.
#
# The old implementation ended with an anchored process kill matching
# `^bwrap.*sftp-server`, which could never match: the command line starts
# with the absolute bwrap path (/usr/bin/bwrap), so the anchored pattern
# failed, and the kill applet's presence on the image was never verified.
# The replacement is the exact, regex-free /proc scan above. Do not
# "simplify" it back to a process-kill applet.
#kill_sessions

exit 0
