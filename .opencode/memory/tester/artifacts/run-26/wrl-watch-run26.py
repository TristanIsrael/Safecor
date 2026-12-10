#!/usr/bin/env python3
"""Read-only XenStore full-tree watch logger — persistent variant (run 26).

Derived from wrl-watch3.py (`.opencode/investigations/wrl-periodic-cycling/`)
with exactly one change: the finite lifetime is REMOVED — the watch loop runs
indefinitely (no DURATION argument, no end time). Everything else is
byte-identical to v3 (which was verified WRL-safe on this appliance).

v3 recap: v2 used the Xen Python bindings (xen.lowlevel.xs / libxenstore) —
the same client the safecor library uses on this host — and registered a
watch on EVERY node of the tree. A mutation of an existing node fires that
node's own watch; brand-new nodes are caught by their parent's watch and by
periodic re-scans.

WRL safety (h1 evidence): this client connects as Dom0 over the UNIX socket
(WRL-exempt) and performs ONLY ls/read/watch operations — reads and watch
registrations are NOT debited by Xen 4.21 WRL — so the logger cannot perturb
the oscillation. No writes, no transactions that commit (the periodic re-scan
uses a read-only transaction that ends without changes).

Log line format: "<utc> <epoch.ms> <TAG> <detail>"
  CONNECTED / SCAN / EV / (WATCH-ERR, RW-ERR, TRUNCATED)

Usage: wrl-watch-run26.py   (no arguments; runs until killed)
Launch on Dom0: nohup python3 /tmp/wrl-watch-run26.py >/dev/null 2>&1 &
Log: /tmp/wrl-watch-run26.log (8 MB size cap, truncate-reopen).
Note: read_watch() blocks without a timeout; on a dead connection the loop
logs RW-ERR with a 0.5 s backoff (observable evidence of a xenstored restart).
"""
import os
import sys
import time

import xen.lowlevel.xs as xapi

OUTF = "/tmp/wrl-watch-run26.log"
TOKEN_PREFIX = "w3-"
MAX_LOG_BYTES = 8 * 1024 * 1024
RESCAN_PERIOD = 30.0
RESCAN_MIN_GAP = 5.0

out = open(OUTF, "a", buffering=1)


def log(tag, detail=""):
    global out
    t = time.time()
    out.write(
        "%s %d.%03d %s %s\n"
        % (
            time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t)),
            int(t),
            int(t * 1000) % 1000,
            tag,
            detail,
        )
    )
    # crude size guard: truncate-reopen when too large
    try:
        if os.fstat(out.fileno()).st_size > MAX_LOG_BYTES:
            out.close()
            out = open(OUTF, "w", buffering=1)
            out.write("TRUNCATED (size cap)\n")
    except Exception:
        pass


def norm(names):
    if not names:
        return []
    return [n.decode() if isinstance(n, bytes) else n for n in names]


def walk(xs, txn):
    """Snapshot {path: [child names]} for the whole tree."""
    tree = {}
    stack = ["/"]
    while stack:
        p = stack.pop()
        try:
            names = norm(xs.ls(txn, p))
        except Exception:
            continue  # vanished mid-walk
        tree[p] = names
        stack.extend(p.rstrip("/") + "/" + n for n in names)
    return tree


def main():
    xs = xapi.xs()
    log("CONNECTED", "pid=%d" % os.getpid())
    known = set()
    events = 0
    buckets = {}
    last_scan = 0.0
    last_event_scan = 0.0

    def rescan(reason):
        try:
            txn = xs.transaction_start()
            try:
                tree = walk(xs, txn)
            finally:
                xs.transaction_end(txn)
        except Exception as exc:
            log("SCAN-ERR", "%s %r" % (reason, exc))
            return
        new = 0
        for p in tree:
            if p not in known:
                known.add(p)
                new += 1
                try:
                    xs.watch(p, TOKEN_PREFIX + str(len(known)))
                except Exception as exc:
                    log("WATCH-ERR", "%s %r" % (p, exc))
        # Prune vanished nodes so a reborn node gets a fresh watch.
        for p in [q for q in known if q not in tree]:
            known.discard(p)
        log("SCAN", "%s nodes=%d new=%d" % (reason, len(tree), new))

    rescan("initial")

    while True:
        if time.time() - last_scan > RESCAN_PERIOD:
            last_scan = time.time()
            rescan("periodic")
        try:
            path, _tok = xs.read_watch()
        except Exception as exc:
            log("RW-ERR", "%r" % (exc,))
            time.sleep(0.5)  # backoff: avoid a tight loop on a dead conn
            continue
        path = path.decode() if isinstance(path, bytes) else str(path)
        events += 1
        log("EV", path)
        parts = path.split("/")
        if len(parts) >= 4 and parts[1] == "local" and parts[2] == "domain":
            key = "dom" + parts[3]
        else:
            key = "/".join(parts[:3]) or "/"
        buckets[key] = buckets.get(key, 0) + 1
        # A path we do not know: a new node appeared; rescan soon.
        if path not in known and time.time() - last_event_scan > RESCAN_MIN_GAP:
            last_event_scan = time.time()
            last_scan = time.time()
            rescan("new-node")


if __name__ == "__main__":
    main()
