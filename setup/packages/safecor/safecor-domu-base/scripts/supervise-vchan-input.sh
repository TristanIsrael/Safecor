#!/bin/sh
# Supervisor of the input vchan-socket-proxy client in a DomU (issue #280).
#
# The loop runs every 15 s and, when the domain is sys-usb:
#   - restarts the client when it is not running (covers a startup
#     failure in setup-vchan.sh and any later death);
#   - kills and restarts the client when it is "hung": it holds an open
#     /dev/xen/xenbus fd but no /dev/xen/gntdev or /dev/xen/evtchn fd
#     for more than 60 s. In that state the vchan connection can never
#     complete (the grant mapping never happened) and the stale bound
#     socket blocks a fresh client, so the socket file is removed
#     before the restart;
#   - gives up after 3 restarts in a boot: it logs a user.crit message
#     and stops the loop (the fault is not on the DomU side — usually
#     the Dom0 server or the vchan channel — and restarting cannot fix
#     it).
#
# The loop runs as root: the client is started as root by
# setup-vchan.sh and the hung detection reads its /proc/<pid>/fd, which
# requires the same privileges.
#
# Scope: the msg channel is supervised on the Dom0 side (by
# create-vchan-tunnels.py) and the tty channel is deliberately not
# supervised.
#
# Copyright (c) 2024-2026, Tristan Israël
# Safecor Licence — see python/lib/LICENCE.md

SCRIPT_NAME=$(basename "$0")
MY_NAME=$(hostname)

PIDFILE="/var/run/safecor/vchan-input.pid"
SOCKET="/var/run/safecor/input.sock"
VCHAN_PATH="/local/domain/system/vchan/$MY_NAME/input"

# Loop period and hung-detection window (seconds).
CHECK_INTERVAL=15
HANG_WINDOW=60
# Maximum number of client restarts in a boot before giving up.
MAX_RESTARTS=3

RESTARTS=0
HUNG_PID=""
HUNG_SINCE=0

log() {
    logger -t "Safecor/$SCRIPT_NAME" -p "user.$1" "$2"
}

# Restarts the input client with the exact invocation used by
# setup-vchan.sh (same user, same arguments, same pidfile) and makes
# the socket accessible to the safecor group once it exists.
#
# $SOCKET lives in a directory owned by the mosquitto user (see
# setup-vchan.sh): while it is a symlink the path is never operated
# on, so a planted link cannot redirect the root rm/chgrp/chmod to
# another file (security audit SEC-101).  The check-then-act window
# is a few milliseconds and still requires the mosquitto foothold.
# A symlinked socket also means the client must not be (re)started:
# its bind() would follow the planted link.
start_vchan_client() {
    if [ -L "$SOCKET" ]; then
        log err "input client socket $SOCKET is a symlink: refusing to operate on it (SEC-101)"
        return 1
    fi
    rm -f "$SOCKET"
    start-stop-daemon --start --background --make-pidfile \
        --pidfile "$PIDFILE" \
        --exec /usr/bin/vchan-socket-proxy \
        -- -m client 0 "$VCHAN_PATH" "$SOCKET"
    for i in $(seq 1 20); do
        [ -S "$SOCKET" ] && break
        sleep 0.5
    done
    # -S follows symlinks: the group/permission change is refused when
    # the path is a symlink, even though it resolves to a socket.
    if [ -S "$SOCKET" ] && [ ! -L "$SOCKET" ]; then
        chgrp safecor "$SOCKET"
        chmod 660 "$SOCKET"
    elif [ -S "$SOCKET" ]; then
        log err "input client socket $SOCKET is a symlink: leaving it untouched (SEC-101)"
    else
        log err "input client socket $SOCKET was not created"
    fi
}

# Prints the pid of the input client when it is running, otherwise
# returns 1. The pidfile is cross-checked against /proc/<pid>/comm so
# a recycled pid is not supervised.
client_pid() {
    [ -f "$PIDFILE" ] || return 1
    pid=$(cat "$PIDFILE" 2>/dev/null)
    case "$pid" in
        "" | *[!0-9]*) return 1 ;;
    esac
    kill -0 "$pid" 2>/dev/null || return 1
    comm=$(cat "/proc/$pid/comm" 2>/dev/null)
    case "$comm" in
        vchan-socket*) ;;
        *) return 1 ;;
    esac
    # The comm check alone is not enough: the same vchan-socket-proxy
    # binary also serves the msg and tty tunnels, so a pid recycled on
    # one of them would pass the comm check.  Cross-check the command
    # line for this channel's vchan path (review finding F3).
    cmdline=$(tr '\000' ' ' < "/proc/$pid/cmdline" 2>/dev/null)
    case "$cmdline" in
        *"$VCHAN_PATH"*) ;;
        *) return 1 ;;
    esac
    echo "$pid"
    return 0
}

if [ "$MY_NAME" != "sys-usb" ]; then
    # The input channel only exists in sys-usb (SYS_USB_EXTRA_CHANNELS).
    exit 0
fi

log info "supervising the input vchan client (dom=$MY_NAME)"

while :; do
    pid=$(client_pid) || pid=""

    if [ -z "$pid" ]; then
        # The client is not running: restart it.
        if [ "$RESTARTS" -ge "$MAX_RESTARTS" ]; then
            log crit "input vchan client: $RESTARTS restarts without success, giving up"
            break
        fi
        RESTARTS=$((RESTARTS + 1))
        log warning "input vchan client is not running, restarting ($RESTARTS/$MAX_RESTARTS)"
        start_vchan_client
        HUNG_PID=""
        HUNG_SINCE=0
    else
        # Hung signature: an open /dev/xen/xenbus fd but no /dev/xen/gntdev
        # or /dev/xen/evtchn fd — the vchan connection can never complete
        # in that state. The 60 s window ignores the short window between
        # the xenbus open and the grant mapping at connection setup.
        hung=0
        xenbus=0
        gntdev=0
        evtchn=0
        for target in $(readlink "/proc/$pid/fd/"* 2>/dev/null); do
            case "$target" in
                /dev/xen/xenbus) xenbus=1 ;;
                /dev/xen/gntdev*) gntdev=1 ;;
                /dev/xen/evtchn*) evtchn=1 ;;
            esac
        done
        if [ "$xenbus" -eq 1 ] && [ "$gntdev" -eq 0 ] && [ "$evtchn" -eq 0 ]; then
            if [ "$HUNG_PID" != "$pid" ]; then
                HUNG_PID="$pid"
                HUNG_SINCE=$(date +%s)
            fi
            if [ $(( $(date +%s) - HUNG_SINCE )) -ge "$HANG_WINDOW" ]; then
                hung=1
            fi
        else
            HUNG_PID=""
            HUNG_SINCE=0
        fi

        if [ "$hung" -eq 1 ]; then
            if [ "$RESTARTS" -ge "$MAX_RESTARTS" ]; then
                log crit "input vchan client is hung and $RESTARTS restarts already failed, giving up"
                break
            fi
            RESTARTS=$((RESTARTS + 1))
            log error "input vchan client (pid $pid) is hung (xenbus fd open, no grant/event fd for ${HANG_WINDOW}s), killing and restarting ($RESTARTS/$MAX_RESTARTS)"
            kill "$pid" 2>/dev/null
            sleep 1
            kill -9 "$pid" 2>/dev/null
            # Wait for the process to be reaped (the kernel unlinks the
            # bound socket when its fds close) and remove any stale
            # file — never a symlink (SEC-101).
            for i in $(seq 1 20); do
                kill -0 "$pid" 2>/dev/null || break
                sleep 0.5
            done
            [ -L "$SOCKET" ] || rm -f "$SOCKET"
            start_vchan_client
            HUNG_PID=""
            HUNG_SINCE=0
        fi
    fi

    sleep "$CHECK_INTERVAL"
done

log info "input vchan client supervisor stopped"
exit 0
