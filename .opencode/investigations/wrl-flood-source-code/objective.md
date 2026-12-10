# Investigation objective — WRL flood: source-code inventory

## Objective
Inventory, by static analysis, every mechanism in the Safecor codebase that can produce
high-frequency XenStore **read-only transaction commits** in a DomU context, in order to
root-cause the Xen 4.21 WRL (Write Rate Limit) storm observed on Saphir (dom6, 2026-12-08).

## Scope
- Core library: `python/lib/src/safecor/` (all XenStore touch points).
- Packaging scripts: `setup/packages/safecor/*/` (APKBUILDs, `.initd` scripts, shell and
  Python helpers — classified Dom0 vs DomU).
- Prior evidence reused (not re-verified): `.opencode/investigations/h1-xenstore-storm/`
  (WRL semantics, dom6 live logs, EXP-002) and `docs/plans/test-channels-migration/`
  (run-21, run-25, finalization-plan).

## Constraints
- **Read-only** static analysis: no code changes, no commits, no issue creation, no push,
  no network access.
- Every claim is labelled **FAIT** (verified in code/commit), **INFÉRÉ** (derived from
  verified facts) or **HYPOTHÈSE** (not yet confirmed).
- Details not present in the working evidence are marked `[non vérifié]`.

## Deliverable
`report.md` (this directory): WRL semantics recap, two inventories (lib, scripts), ranked
candidate table FS-1…FS-n with worst-case frequency vs per-domain WRL budget, verdicts on
the two user hypotheses (recency; write-logic problem), and the points that only a live
Saphir observation can settle.
