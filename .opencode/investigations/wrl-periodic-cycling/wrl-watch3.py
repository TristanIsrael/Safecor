#!/usr/bin/env python3
"""Read-only XenStore full-tree watch logger v3 (WRL writer attribution).

v3 fix vs v2: walk() built child paths as p + "/" + n, which produced
"//vm", "//local" (double slash) when p == "/"; XenStore rejects those
with EINVAL (confirmed by wrl-probe v2), so only the root node was ever
discovered (nodes=1). Child paths are now built with
p.rstrip("/") + "/" + n.

Why v2 existed: v1 watched only "/" with a hand-rolled protocol client
and logged nothing. XenStore watches attach to NODES (not subtrees): a
watch on a directory fires when its children change, but a watch on the
root sees only top-level structural changes, so deep writes (e.g.
/local/domain/5/...) are invisible to it.

v2 uses the Xen Python bindings (xen.lowlevel.xs / libxenstore) - the
same client the safecor library uses on this host (python/lib/src/safecor/
_xenstore.py) - and registers a watch on EVERY node of the tree. A
mutation of an existing node fires that node's own watch (bulletproof
regardless of parent-propagation details); brand-new nodes are caught by
their parent's watch and by periodic re-scans.

WRL safety (h1 evidence): this client connects as Dom0 over the UNIX
socket (WRL-exempt) and performs ONLY ls/read/watch operations - reads
and watch registrations are NOT debited by Xen 4.21 WRL - so the logger
cannot perturb the oscillation. No writes, no transactions that commit.

Log line format: "<utc> <epoch.ms> <TAG> <detail>"
  CONNECTED / SCAN / EV / DONE / BUCKETS / (WATCH-ERR, RW-ERR, TRUNCATED)

Usage: wrl-watch3.py <duration_seconds>
Note: run under `timeout -k 5 <grace>` because read_watch() blocks without
a timeout; the outer timeout kills the process at expiry.
"""
import os
import sys
import time

import xen.lowlevel.xs as xapi

DURATION = int(sys.argv[1]) if len(sys.argv) > 1 else 1800
OUTF = "/tmp/wrl-watch3.log"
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
    end = time.time() + DURATION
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

    while time.time() < end:
        if time.time() - last_scan > RESCAN_PERIOD:
            last_scan = time.time()
            rescan("periodic")
        try:
            path, _tok = xs.read_watch()
        except Exception as exc:
            log("RW-ERR", "%r" % (exc,))
            time.sleep(0.5)  # backoff: avoid a tight loop on a dead conn
            if time.time() > end:
                break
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

    log("DONE", "events=%d" % events)
    log(
        "BUCKETS",
        " ".join(
            "%s=%d" % kv
            for kv in sorted(buckets.items(), key=lambda kv: -kv[1])
        ),
    )


if __name__ == "__main__":
    main()
