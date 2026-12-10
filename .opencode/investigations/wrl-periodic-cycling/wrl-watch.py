#!/usr/bin/env python3
"""Read-only XenStore watch logger (WRL writer attribution).

Watches the ROOT node of the XenStore tree: a XenStore watch fires for
mutations of the watched path or any descendant, so this sees EVERY node
mutation in the tree (userspace or kernel xenbus, any domain). Watch
registrations are NOT debited by Xen 4.21 WRL, and this UNIX-socket client
runs on Dom0 (privileged, WRL-exempt), so the logger cannot perturb WRL.

Each event line: "<utc-ts> EV <raw message>" where raw is
"XS_WATCH <token> <path>" (token is ours, always 0). The mutated path
encodes the writer: kernel xenbus writes by dom N land under
/local/domain/N/... ; userspace product writes likewise.

Usage: wrl-watch.py <duration_seconds>
"""
import socket
import struct
import sys
import time

SOCK = "/var/run/xenstored/socket"
DURATION = int(sys.argv[1]) if len(sys.argv) > 1 else 900
OUTF = open("/tmp/wrl-watch.log", "a", buffering=1)


def log(msg):
    OUTF.write(msg + "\n")


def recv_msg(f):
    raw = b""
    while len(raw) < 4:
        c = f.read(4 - len(raw))
        if not c:
            return None
        raw += c
    (n,) = struct.unpack(">I", raw)
    if n > 4 * 1024 * 1024:
        return None
    data = b""
    while len(data) < n:
        c = f.read(n - len(data))
        if not c:
            return None
        data += c
    return data.decode("utf-8", "replace")


def send(s, payload):
    b = payload.encode("ascii")
    s.sendall(struct.pack(">I", len(b)) + b)


def ts():
    t = time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t)) + ".%03d" % (
        int(t * 1000) % 1000
    )


def main():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(DURATION + 30)
    s.connect(SOCK)
    f = s.makefile("rb")
    log(ts() + " CONNECTED")
    send(s, "XS_VERSION")
    log(ts() + " VERSION-RSP: " + repr(recv_msg(f)))
    send(s, "XS_WATCH / 0")
    log(ts() + " WATCH-RSP: " + repr(recv_msg(f)))
    end = time.time() + DURATION
    events = 0
    while time.time() < end:
        try:
            msg = recv_msg(f)
        except Exception as exc:  # timeout or conn error
            log(ts() + " TIMEOUT/ERR: %r" % exc)
            break
        if msg is None:
            log(ts() + " EOF")
            break
        if msg.startswith("XS_WATCH "):
            events += 1
            log(ts() + " EV " + msg)
        else:
            log(ts() + " MSG " + msg[:200])
    log(ts() + " DONE events=%d" % events)


if __name__ == "__main__":
    main()
