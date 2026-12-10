#!/usr/bin/env python3
"""Probe: replicate wrl-watch2 walk() to find the nodes=1 anomaly (READ-ONLY)."""
import time

import xen.lowlevel.xs as x

xs = x.xs()
txn = xs.transaction_start()
print("TXN", repr(txn))
tree = {}
stack = ["/"]
t0 = time.time()
while stack:
    p = stack.pop()
    try:
        raw = xs.ls(txn, p)
    except Exception as e:
        print("LS-EXC", p, type(e).__name__, repr(e))
        continue
    names = []
    if raw:
        for n in raw:
            names.append(n.decode() if isinstance(n, bytes) else n)
    tree[p] = names
    stack.extend(p + "/" + n for n in names)
dt = time.time() - t0
print("WALK nodes=%d depth_samples=%d took=%.3fs" % (len(tree), max(p.count("/") for p in tree), dt))
sample = sorted(tree)[:5]
print("SAMPLE", sample)
xs.transaction_end(txn)
print("PROBE-DONE")
