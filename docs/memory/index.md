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
| `decisions.md` | Validated decisions and process conventions, their context, alternatives and evidence. |
| `solutions.md` | Experimentally validated solutions, with versions and environment. Includes Xen 4.21 WRL semantics, WRL oscillation root cause on Saphir, DomU liveness conventions, NFR observations. |
| `SESSIONS/` | Historical session records, one file per consolidation. |
| `SESSIONS/run-25.md` | Run 25 (issue #280 r2, 2026-12-08→09): verdict, F24-1/2/3 results, WRL incident, Q-OPEN-1 resolution, pending user decisions. |

## Rules

- Only the Memory Manager writes to this directory.
- Verified facts only; assumptions stay explicitly marked as such.
- Every entry keeps its evidence references and applicable versions.
- Memory filenames are lowercase (user preference, 2026-12-08).
