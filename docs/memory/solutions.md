# Validated Solutions

Experimentally derived, verified solutions with evidence, versions and
applicable environment. Verified facts only; proposed or untested items are
explicitly marked as such. Decisions and conventions live in
`decisions.md`, not here.

## Rebuild & publish a single Safecor package (GitHub Actions)

**Verified**: 2026-12-08, hardware test run 25 (issue #280).  
**Workflow**: `.github/workflows/build-all.yml`. The project CI is GitHub
Actions — there is **no GitLab** in this project; any document suggesting
otherwise is wrong.

**Triggers** (verified against the workflow, branch
`fix/domu-sshfs-event-heal`):

- `push` (any branch, paths `setup/packages/safecor/**` and `python/**`):
  job `detect-changes` runs
  `git diff --name-only ${{ github.event.before }} ${{ github.sha }}` and
  matches path prefixes (e.g. `setup/packages/safecor/safecor-lib/` →
  build-safecor-lib, `python/lib/` → app-lib). Only changed components
  build.
- `workflow_dispatch`: boolean inputs `force-all`, `force-apps`,
  `force-libs` plus a per-package `force-<pkg>` input for every buildable
  package (e.g. `force-safecor-lib`, workflow L86). Each check step builds
  when `PKG_CHANGED`, the matching `FORCE`, `FORCE_ALL` or `FORCE_LIBS` is
  `true` (L238-244).

**Publish target** (workflow L474): non-main branch →
`https://www.alefbet.net/github/safecor/edge`; `main` →
`https://www.alefbet.net/github/safecor`.

**PITFALL (verified 2026-12-08) — silent false green on push events**:
`actions/checkout@v4` defaults to `fetch-depth: 1`, so on push events the
`before` commit is absent → `git diff` fails with
`fatal: bad object <before>` → every detect check outputs `false` → all
build jobs are skipped → the run finishes **SUCCESS** without building or
publishing anything.

- Evidence: run `48054867984` on `fix/domu-sshfs-event-heal` (commit
  `cc1671a`), 2026-12-08: 22 s total, all 18 build jobs "skipped", log line
  `fatal: bad object 9237fa42f29856c49a0ddc9460d1c9fa1b55874c`, and the
  edge repo listing still showed only `safecor-lib` up to `2.0-r3`.
- Diagnosis: a fast green run with every build job "skipped" and no new
  `.apk` in the repo is this failure mode, not a clean "nothing changed".

**WORKAROUND (verified 2026-12-08)** — trigger the workflow manually with
the per-package force flag:

```
gh workflow run build-all.yml --ref fix/domu-sshfs-event-heal -f force-safecor-lib=true
```

Verified by run `48057028256` (2026-12-08), which built and published
`safecor-lib 2.0-r4` to the edge repo. Change detection still fails in
`workflow_dispatch` runs, which is harmless — the `FORCE` flag is what
triggers the build.

**Proposed, NOT implemented — do not treat as a solution**: add
`fetch-depth: 0` to the checkout step in `build-all.yml` so push-event
`git diff before..sha` works. Unverified; no run has confirmed it. (Still
pending as of run 26, 2026-12-10; the `workflow_dispatch` + `force-safecor-lib`
workaround above remains the verified path.)

## Deploy a new safecor-lib version to the Saphir appliance (Dom0 + DomUs)

**Verified**: 2026-12-08 on the Saphir appliance (Xen 4.21.3, Alpine
v3.24), during hardware test run 25 (issue #280), package
`safecor-lib 2.0-r4`.

**Prerequisite**: the target `.apk` version must already exist in the edge
repo (see the card above).

**Dom0** (checked on Saphir):

- `/etc/apk/repositories` contains `/media/sda/apks`, the Alpine v3.24 CDN,
  `https://alefbet.net/github/safecor/edge` and
  `https://alefbet.net/github/saphir/edge`.
- Update: `apk update`, then `apk add safecor-lib=<ver>`.
- Verify: `apk version safecor-lib` (shows Installed vs Available).

**DomUs offline repository** (from `/etc/safecor/constants.sh`,
root-readable on Saphir):

```
ALPINE_LOCAL_ROOT=/usr/lib/safecor/packages
ALPINE_LOCAL_REPOSITORY=$ALPINE_LOCAL_ROOT/alpine
```

**Feeding the DomUs chain** (Dom0, all verified on Saphir):

1. `apk fetch -R <pkg>` with cwd `/usr/lib/safecor/packages/alpine/x86_64`
   — downloads the newest version of the package (and its deps) from the
   configured repos.
2. `/usr/lib/safecor/bin/reindex-and-sign-repository.sh` — runs
   `apk index -d ALPINE -o APKINDEX.tar.gz *.apk` in the arch dir plus
   `abuild-sign -k /$USER/.abuild/local.rsa -p /$USER/.abuild/local.rsa.pub
   APKINDEX.tar.gz` (script in
   `setup/packages/safecor/safecor-core/scripts/`). **Invoke with an empty
   `USER` variable** (e.g. `USER= sudo -n
   /usr/lib/safecor/bin/reindex-and-sign-repository.sh`): on Saphir the
   signing key lives at `/.abuild/local.rsa` (i.e. `/$USER/.abuild/` with
   `USER` empty); with `USER=root` the script fails on a nonexistent
   `/root/.abuild/local.rsa` (found 2026-12-08, run 25 — the index was
   re-signed with the equivalent direct commands using that key; the `USER=`
   invocation is prescribed by the project maintainer).
3. `create-packages-squashfs.sh` — `mksquashfs packages
   packages.squashfs -comp zstd -Xcompression-level 1 -b 128K -noappend
   -no-xattrs` → `/usr/lib/safecor/packages.squashfs`. On Saphir both
   scripts are installed under `/usr/lib/safecor/bin/`.

**How DomUs receive it**:

- The squashfs is attached to every DomU as the `xvde` block disk
  (HVM: `sde`), mounted read-only on `/mnt/packages` (fstab entry from the
  apkovl template `setup/packages/safecor/safecor-core/domu_apkovl.tmpl/etc/fstab`;
  ADR 0002 in `docs/architecture/decisions/`).
- At **every DomU boot**, the openrc service `safecor-core-init` runs
  `apk update && apk upgrade && apk add` from `/mnt/packages`
  (apkovl template `etc/init.d/safecor-core-init`). Therefore a version
  bump in the squashfs reaches the DomUs **only after a (cold) reboot**.

**Versioning reminder (project rule)**: a bug fix bumps the APKBUILD
`pkgrel` only; recalculate sha512 checksums only when the APKBUILD source
list changes. `safecor-lib` uses `source=""` (see
`setup/packages/safecor/safecor-lib/APKBUILD`) → no checksums to
recalculate for a pure pkgrel bump.

## Xen 4.21 xenstored Write-Rate-Limit (WRL) — verified semantics

**Verified**: 2026-12-08/09, hardware test run 25 (Saphir, Xen 4.21.3).
Source: verbatim excerpts from Xen 4.21 stable `tools/xenstored/{domain.c,
transaction.c, core.c}` in
`.opencode/investigations/h1-xenstore-storm/logs/xen-4.21-wrl-evidence.txt`
(sections A–L).

- **Rate**: 200 writes/s TOTAL across all unprivileged domains; per-domain
  replenishment = 200 / `wrl_ndomains` writes/s.
- **Burst**: per-domain burst 10 (`WRL_DBURST`); global shared reserve 1000
  (`WRL_GBURST`); new domains steal up to `DBURST × 5` from the reserve.
- **Cost**: 1.0 credit per non-read node mutation (`writecost = WRL_FACTOR`).
- **Debited operations**: ONLY non-read node mutations — direct writes (only
  when `wrl_ntransactions > 0`, i.e. under contention) and **transaction
  commits** (only when another txn is active). Reads and watch registrations
  are NOT debited.
- **Q-OPEN-1 RESOLVED** (source-verified, `wrl_apply_debit_trans_commit`,
  domain.c L383–389, called at transaction.c L549): read-only transaction
  commits **ARE** debited under contention — there is no check that the
  transaction contained writes. → The safecor-lib r4 rebuild/resync loop
  (fresh `xs()` + resync = read-only txn commits while Dom0 txns are active)
  is a **confirmed self-debiter amplifier** of WRL events. Target for fix:
  `python/lib/src/safecor/_xenstore.py`, write site L205.
- **Exempt**: Dom0 (privileged) and UNIX-socket clients are entirely
  exempt from WRL (`domain_is_unprivileged` check in `wrl_apply_debit_actual`).
- **Enforcement**: when a domain's credit < 0, `domain_can_read()` returns
  false (domain.c L491-492) → xenstored does NOT read ANY request from that
  domain's grant-table ring (userspace xenstore clients AND kernel xenbus
  share the ring). All the domain's XenStore RPCs stall. The daemon extends
  its poll timeout to the credit-recovery time (`wrl_check_timeout`).
  Buffered watch events are DROPPED after their per-buffer timeout (core.c
  `check_event_timeout`).
- **Log cadence**: a continuously-limited domain logs
  `write rate limit: domain <domid> is affected` ONCE (per-domain flag, never
  reset for the life of the xenstored process), then every 120 s
  (`WRL_LOGEVERY`) alternates `rate limiting restarts` / `not in force
  recently`.
- **`wrl_ndomains`** is the divisor of the refill rate: it counts domains
  that have connected since daemon start (destroyed domains are removed).
  Drift under connection churn is expected bounded (paired new/destroy).

## WRL oscillation — root cause on Saphir (AV DomUs)

**Verified**: 2026-12-08/09, run 25. Attribution by elimination + prior
live evidence (h1 investigation); exact writer node path NOT yet captured
live (watch logger started after the oscillation stopped).

- **Writer**: AV product code running inside the AV DomUs (clamav / eset),
  writing XenStore nodes through the **guest kernel xenbus** (not the safecor
  library — all product `XenStore.write()` call sites are on Dom0, WRL-exempt).
  H-B CONFIRMED; H-A (lib writes from DomU) REJECTED; H-C (one-shot replug
  reaction) REJECTED as sustained cause.
- **Amplifier**: the r4 rebuild/resync loop (Q-OPEN-1) debits read-only txn
  commits under contention, amplifying depletion.
- **Causal chain**: AV scan loop writes via xenbus faster than per-domain
  WRL refill → credit < 0 → xenstored ignores the domain's ring for ~120 s →
  userspace clients die (EINVAL/EBADF) → monitor rebuild/resync → channel
  watches dropped → vchan-sftp/sshfs session breaks → remount cycles → fresh
  kernel xenbus activity while Dom0 txns run → credit < 0 again (self-
  sustaining loop).
- **Not a regression**: the same WRL pattern predates r4 (Dec 6 22:42,
  Dec 7 20:30). D1 diff `cc1671a` does not cause it.
- **Episodes observed on Saphir**: 2026-12-08 21:39:28 → 2026-12-09 13:14:27
  (266 lines, ~15 h 35 m, auto-stop); 2026-12-09 15:16:37 → 15:18:37
  (20 lines, ~2 min, after DomU AV reboot). **The loop CAN resume after a
  DomU AV restart.**
- **H-S (stop mechanism): UNRESOLVED** — the stop is confirmed (WRL frozen,
  v3 watch logger shows zero events), but WHY it stops is unknown (PV console
  unreadable due to binary GUI flood; guest logs not captured).
- **Operational remedy (sufficient today)**: storms are transient; a forced
  domain restart breaks the loop. Early-warning signal: guest
  `/var/log/messages` give-up / "suspending the monitor" lines + Dom0 WRL
  lines.
- **Code-level fixes (pending user decision)**: (1) lib — avoid read-only
  txn commits in the rebuild path or give AV DomUs WRL headroom; (2) AV-side
  — throttle/batch the xenbus write rate.

### Amplifier fix (2.0-r5) — VALIDATED on Saphir (2026-12-10, run 26)

**Verified**: 2026-12-10, hardware test run 26 (Saphir, Xen 4.21.3,
safecor-lib 2.0-r5, commit `1a56d04` / branch `fix/domu-sshfs-event-heal`).

The 2.0-r5 bounded-rebuild backoff (FS-1, `_xenstore.py`) **removes the
library-level amplifier** (the Q-OPEN-1 self-debiter rebuild/resync loop).
Evidence across the full run (cold boot + steady state + sys-usb restart +
clamav reboot + USB replug + forced restart):

- WRL post-boot count: 3 (boot baseline) → 4 → 5 → 6. **Every** new line is a
  **one-shot domain-creation burst** (identical shape to the boot baseline: a
  single `write rate limit: domain N is affected` at the moment a domain is
  (re)created). **No sustained RS/NIF oscillation** at any checkpoint.
- **No xenstored restart** for the entire run: PID 3704 throughout.
- **Domids stable** at every checkpoint (no stale-domid re-pin).

This validates the **amplifier removal**. The AV writer (H-B) is **not in this
repo** and is **not changed** by 2.0-r5 — if the AV writer alone can still
deplete WRL credit, a flood may still occur (the persistent watch logger
captures the writer node path live in that case). The run validates the
amplifier removal, not the AV writer.

**Residual / new finding — F26-1 (OPEN, root cause not established)**: after
the §4 clamav reboot, the DirectMountManager's XenStore channel watch entered
a **sustained client-side E2BIG loop** (the known F24-2 ring-buffer overflow,
**not** a WRL flood). 582 lines as of 16:27 UTC (~1 per 5 s), give-ups at
14:08:34 and 14:15:50 (30 s suspension each), re-arm ~30 s later. **No Dom0
WRL line** is produced by this loop (the 2.0-r5 bounded-rebuild backoff
prevents it from becoming a Dom0 flood). Consequence: the channel watch is
dead, so the DirectMountManager **cannot detect a USB replug and re-arm** —
this **blocks the §5 USB-replug self-heal** (the stale mount never heals).
Cleared by a forced restart of the DomU. **Status: OPEN — root cause not
established; not a 2.0-r5 regression, a pre-existing client-side condition.**
See `SESSIONS/run-26.md`.

## DomU liveness — `-b----` state is normal (procedural correction)

**Verified**: 2026-12-08, run 25, user correction.

The `-b----` state string in `xl list` (e.g. `-b----` for blocked-on-block-I/O
domains) is a **normal wait/yield state**, NOT a DomU hang. Do not interpret
it as a failure. The correct liveness criterion is **`xl console`
responsiveness** (the console echoes input and the guest responds), not the
domain state string.

Note: on the Saphir appliance (Xen 4.21.3 / kernel 6.18.66-0-lts) `xl
console` requires a TTY; the working invocation form is:
`sshpass -e ssh -tt "$SAPHIR_USER@$SAPHIR_HOST" "sudo -n timeout 40 xl console <name>"`
with stdin piped via sleeps.

## USB replug recovery — unbind/rebind when sysfs rescan fails (run 26)

**Verified**: 2026-12-10, hardware test run 26 (Saphir, Xen 4.21.3).

The run-24 sysfs replug (`echo 1 > /sys/block/sda/device/delete` +
`echo 1 > /sys/class/scsi_host/host0/scan`) **removed the disk but the rescan
failed with EINVAL** (async SCSI removal still in progress ~2 s after the
delete), so the disk did **not** come back. The disk was absent for ~48 min.

**WORKAROUND (verified 2026-12-10)** — unbind/rebind the USB *interface*
(not the block device):

```
echo 3-2:1.0 > /sys/bus/usb/drivers/usb/unbind
echo 3-2:1.0 > /sys/bus/usb/drivers/usb/bind
```

Result: `/dev/sda` + `/dev/sda1` recreated (host0), udev then remounted
`/media/usb/BIOS` (vfat rw). See `artifacts/run-26/recover3.sh`.

**Note**: this recovers the **disk** (sys-usb side). It does **not** heal the
**DomU-side** stale `/media/usb` sshfs mount — that remains blocked by the
F26-1 E2BIG loop (dead channel watch) and is only cleared by a forced DomU
restart.

## NFR observation — GUI operator latency (Saphir)

**Observed**: 2026-12-08, run 25, operator report.

The GUI (dom2, saphir-gui) detects USB status changes (unplug and replug)
with a **3–5 s delay** on Saphir (a loaded machine). Recorded as an observed
NFR (reactivity), not a product defect. Not a run criterion.
