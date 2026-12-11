import hashlib, os, re, sys

base = 'setup/packages/safecor'

def verify(pkg):
    d = os.path.join(base, pkg)
    txt = open(os.path.join(d, 'APKBUILD')).read()
    m = re.search(r'^\s*source="(.*?)"', txt, re.S | re.M)
    sources = [s.strip() for s in m.group(1).split('\n') if s.strip()] if m else []
    m2 = re.search(r'^sha512sums="(.*?)"', txt, re.S | re.M)
    sums = []
    if m2:
        for line in m2.group(1).strip().split('\n'):
            parts = line.split()
            if len(parts) == 2:
                sums.append((parts[0], parts[1]))
    print(f"== {pkg}: {len(sums)} checksums, {len(sources)} sources")
    bmap = {}
    for s in sources:
        name = s.split('::')[-1]
        bmap[os.path.basename(name)] = name
    nok = nbad = 0
    for h, name in sums:
        src = bmap.get(name)
        if src is None:
            print(f"  MISSINGSRC {name}")
            continue
        if src.startswith('http'):
            print(f"  SKIP-URL     {name}")
            continue
        p = os.path.join(d, src)
        if not os.path.exists(p):
            print(f"  MISSINGFILE {name} -> {src}")
            continue
        actual = hashlib.sha512(open(p, 'rb').read()).hexdigest()
        if actual == h:
            nok += 1
        else:
            nbad += 1
            print(f"  MISMATCH     {name}")
            print(f"    declared: {h[:32]}...")
            print(f"    actual:   {actual[:32]}...")
    print(f"  -> {nok} OK, {nbad} MISMATCH")

for pkg in sys.argv[1:]:
    verify(pkg)
