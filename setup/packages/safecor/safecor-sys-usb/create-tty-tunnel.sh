#!/bin/sh
# Copyright (c) 2024-2026, Tristan Israël
# Safecor Licence — see python/lib/LICENCE.md


# Testability hook (production default preserved): overridable so the
# script can be unit-tested with a fake proc tree.
PROC_DIR=${PROC_DIR:-/proc}

DEBUG_ON=$(xenstore-read /local/domain/system/debug_on)

# Verify whether the command worked
if [ $? -ne 0 ]; then
    echo "Missing debug key in the xenstore. Assuming Debug is off."
    exit 0
fi

if [ "$DEBUG_ON" = "0" ]; then
    echo "Debug is explicitely disabled. Aborting."
    exit 0
fi

# Marker identifying the tunnel loop of this device in the process list.
TUNNEL_MARKER="safecor-tty-tunnel $DEVNAME"

# --- /proc scan helpers (no external process-matching applet: its
# presence on the image was never verified, and the match stays a plain
# literal substring / exact basename compare — no regex) ---

# Print the pids whose full command line contains the given literal
# string (the NUL separators are dropped when the command line is read;
# the match is a plain substring, no regex).
pids_cmdline_contains() {
    pattern=$1
    for d in "$PROC_DIR"/[0-9]*; do
        [ -r "$d/cmdline" ] || continue
        p=${d##*/}
        cmd=$(cat "$d/cmdline" 2>/dev/null)
        case $cmd in
            *"$pattern"*) echo "$p" ;;
        esac
    done
}

# Print the pids whose argv[0] basename equals $1 and whose full command
# line contains the given literal string ($2).
pids_argv0_contains() {
    name=$1
    pattern=$2
    for d in "$PROC_DIR"/[0-9]*; do
        [ -r "$d/cmdline" ] || continue
        p=${d##*/}
        argv0=$(tr '\0' '\n' < "$d/cmdline" 2>/dev/null | head -n 1)
        [ "${argv0##*/}" = "$name" ] || continue
        cmd=$(cat "$d/cmdline" 2>/dev/null)
        case $cmd in
            *"$pattern"*) echo "$p" ;;
        esac
    done
}

# Kill the given (space-separated) pids: SIGTERM, 1 s, SIGKILL the
# survivors. ESRCH-tolerant: a process may have exited between the scan
# and the kill; that is not an error. Every attempt (success or failure)
# is reported on stderr.
kill_procs() {
    pids=$1
    [ -n "$pids" ] || return 0
    for p in $pids; do
        if kill -TERM "$p" 2>/dev/null; then
            echo "tty-tunnel: SIGTERM $p" >&2
        else
            echo "tty-tunnel: SIGTERM $p failed (exited?)" >&2
        fi
    done
    sleep 1
    for p in $pids; do
        if kill -KILL "$p" 2>/dev/null; then
            echo "tty-tunnel: SIGKILL $p" >&2
        else
            echo "tty-tunnel: SIGKILL $p failed (exited?)" >&2
        fi
    done
}

# If the device was removed
if [ "$ACTION" = "remove" ]; then
    echo "Destroying existing tunnel on $DEVNAME"
    # Kill the loop first: it would otherwise re-spawn the bridge.
    kill_procs "$(pids_cmdline_contains "$TUNNEL_MARKER")"
    kill_procs "$(pids_argv0_contains socat "$DEVNAME")"
    exit 0
fi

# If the device was added
if [ "$ACTION" = "add" ] || [ "$ACTION" = "change" ]; then
    echo "Debugging is enabled. Creating a tunnel on serial port $DEVNAME"

    if [ -n "$(pids_cmdline_contains "$TUNNEL_MARKER")" ]; then
        echo "A tunnel already exists for $DEVNAME. Aborting."
        exit 0
    fi

    if [ ! -e "$DEVNAME" ]; then
        echo "The device $DEVNAME does not exist"
        exit 1
    fi

    # Kill a leftover bridge from a previous boot or a crashed tunnel.
    kill_procs "$(pids_argv0_contains socat "$DEVNAME")"

    # Bridge the serial port to the vchan tty client socket in a supervised
    # loop: the socket is created by the setup-vchan service, which starts
    # after the udev events, and may be recreated if the vchan client
    # restarts, so the tunnel must be (re)established automatically.
    LOOP="while true; do
        while [ ! -S /var/run/safecor/tty.sock ]; do sleep 2; done
        socat $DEVNAME,raw,echo=0,b115200 UNIX-CONNECT:/var/run/safecor/tty.sock
        sleep 1
    done"
    setsid sh -c "$LOOP" "$TUNNEL_MARKER" >/dev/null 2>&1 &
fi

exit 0
