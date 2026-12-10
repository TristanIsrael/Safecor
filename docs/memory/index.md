# Project Memory — Index

Persistent project knowledge, maintained by the Memory Manager agent.
This file is the entry point: it indexes the memory files below.

Investigation agents (e.g. `investigator`) keep their own local working
memory under `.opencode/memory/`. They propose durable knowledge to the
Memory Manager, which validates it and decides what is stored here.

## Files

| File | Content |
|---|---|
| `current.md` | Concise snapshot of the current project state and ongoing work. |
| `decisions.md` | Validated decisions and process conventions, their context, alternatives and evidence. Includes pre-provided environment convention, forced-restart-only recovery of a stuck DomU (run 26). |
| `solutions.md` | Experimentally validated solutions, with versions and environment. Includes Xen 4.21 WRL semantics, WRL oscillation root cause on Saphir, 2.0-r5 amplifier fix validation (run 26), F26-1 E2BIG loop (open), USB replug recovery (unbind/rebind), DomU liveness conventions, NFR observations. |
| `SESSIONS/` | Historical session records, one file per consolidation. |
| `SESSIONS/run-25.md` | Run 25 (issue #280 r2, 2026-12-08→09): verdict, F24-1/2/3 results, WRL incident, Q-OPEN-1 resolution, pending user decisions. |
| `SESSIONS/run-26.md` | Run 26 (WRL fix validation, 2026-12-10): safecor-lib 2.0-r5, WRL fix VALIDATED (amplifier removed), F26-1 (new, OPEN, E2BIG loop), self-heal PARTIAL, DomU reboot PASS, USB replug FAIL (pre-existing), regressions 4/5 green. |

## Rules

- Only the Memory Manager writes to this directory.
- Verified facts only; assumptions stay explicitly marked as such.
- Every entry keeps its evidence references and applicable versions.
- Memory filenames are lowercase (user preference, 2026-12-08).
