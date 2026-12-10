# Test System: Saphir (hardware appliance)

Connection and access procedures for the Saphir test appliance, used for the
hardware validation runs (run sheets in `docs/plans/test-channels-migration/`).

## Access

| Where | How | Authentication |
|---|---|---|
| Dom0 | `ssh admin@saphir` | Password — value in the credentials file below. **sudo is passwordless** for admin. |
| DomUs (core + business) | Console access from Dom0 (`dconsole`, built on `xl console`) | `root` login, **no password**. |

## Credentials

The password is stored **outside the repository** in
`~/.config/safecor-test/saphir.env` (mode 600; source it, do not print it):

```bash
. ~/.config/safecor-test/saphir.env
sshpass -e ssh "$SAPHIR_USER@$SAPHIR_HOST"   # with SSHPASS="$SAPHIR_PASS" exported
```

Rules:

- **Never** copy the password into this file, any repository file, a skill, a
  helper script or a test report.
- Never put the password on a command line (use `sshpass -e` with the
  `SSHPASS` environment variable, or migrate to an SSH key).
- `dconsole` constraint (carried from the run sheets): never two `dconsole`
  instances in parallel (each pre-cleans with `pkill -f 'xl consol[e]'`).

## DomU console access (CORRECTED 2026-12-07, run 25)

`xl console` **requires a PTY** (TTY). Without `-t`/`-tt` on the ssh call,
the relay produces zero output and the console appears broken (this was
misdiagnosed as "no console backend" in run 25 step 3).

**Working command form** (run from the local Mac):

```bash
. ~/.config/safecor-test/saphir.env && export SSHPASS="$SAPHIR_PASS" && \
( sleep 6; printf 'root\n'; sleep 6; printf '<command>\n'; sleep 8; printf 'exit\n'; sleep 3 ) \
| sshpass -e ssh -tt "$SAPHIR_USER@$SAPHIR_HOST" "sudo -n timeout 40 xl console <domain-name>" 2>&1
```

Rules:
- `ssh -tt` is **mandatory** (force TTY).
- Prefer the domain **name** (`sys-usb`, `saphir-av-clamav`, `saphir-av-eset`,
  `saphir-gui`) over the domid.
- `pkill -f 'xl consol[e]'` pre-clean before each console session.
- One console at a time (never two in parallel).
- `timeout 40` (or similar) on the `xl console` side to prevent hangs.
- `sleep`/`printf` stdin pipe simulates interactive login + commands.
- Login is `root` with **no password**.

## Known environment facts

_Filled during runs: IP addresses, disk identities (SEC-001 disk), domid
layout, boot modes, dconsole location/usage._

- **saphir** = 192.168.1.1.131, OpenSSH 10.3.
- **Dom0 kernel**: `6.18.66-0-lts` (linux-lts 6.18.66-r0 apk).
- **DomU kernel**: `6.18.63-0-safecor-virt` (standalone file at
  `/var/lib/xen/boot/vmlinuz-safecor-virt`, not an apk package).
- **Xen**: 4.21.3.
- **Domid layout**: sys-usb=1 (PV, driver_domain), saphir-gui=2 (HVM),
  saphir-av-clamav=3 (PVH), saphir-av-eset=4 (PVH).
- **Dom0 versions**: safecor-lib 2.0-r3, safecor-core 2.0-r1, saphir 4.0-r0.
- **SEC-001 disk**: `M-C9549GGPA-1003.0[FED9].img` under
  `/media/usb/BIOS/` inside sys-usb, 8.4M (8797568 B),
  first8 `7f4e565453435f49`.
- **Boot images**: `packages.squashfs` (848.5M), per-domain config.img
  (1.0M each), `alpine-safecor-virt-x86_64.iso` (71.0M).
- **Console**: `xl console` works via `ssh -tt` (see above). No `dconsole`
  helper exists on this appliance. `/dev/xen/console` is absent (build-level).
