# Tester workspace — run 25

Working workspace for hardware test runs on the Saphir appliance.

- `connection.md` — access procedures (mirror of `.opencode/memory/tester/connection.md`;
  the canonical file is read-only for the tester — see `results/run-25.md` "Notes"
  for the proposed update to feed the Memory Manager).
- `ENVIRONMENT.md` — environment facts + the standing convention (pre-provided
  appliance, no tester-side install/configuration).
- `helpers/` — reusable helpers:
  - `saphir-ssh '<remote command>'` — one SSH command on Dom0.
  - `saphir-dconsole <domain> [timeout-seconds]` — attach to a DomU console.
- `results/` — run records (`run-25.md`).
- `artifacts/run-25/` — CI artifacts for run 25 (only if deployment was needed).
- `scenarios/` — reusable scenario scripts.

Conventions:
- Passwords live ONLY in `~/.config/safecor-test/saphir.env` (mode 600, outside
  the repo). Never print or copy them into any file, log, report or command line.
- Never two `dconsole` instances in parallel (each pre-cleans `xl console`).
- Strict shell regime: one logical step per shell command.
