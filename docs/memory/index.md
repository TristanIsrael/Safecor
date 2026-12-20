# Safecor Project Memory Index

> **Purpose**: Persistent platform knowledge base maintained by the Memory Manager subagent.
> **Scope**: Verified facts, lessons learned, and open questions extracted from investigation sessions and development work on the Safecor platform.
> **Constraint**: This directory is agent-maintained memory. It **references** — never duplicates — the authoritative documentation under `docs/architecture/`, `docs/development/`, `docs/specifications/`, and `docs/plans/`. Investigation artifacts live in `.opencode/investigations/` and are referenced by path, not copied.
> **Product split**: This memory owns **Safecor platform** knowledge (Dom0/DomU, vchan, sshfs, sys-usb, zram, release/repository policy). Products built on Safecor (e.g. Saphir) keep only product-specific memory in their own repository and defer platform knowledge here.

## Files

| File | Concern |
|------|---------|
| [`current.md`](current.md) | Recent verified changes, release state, package/repository status |
| [`lessons-learned.md`](lessons-learned.md) | Verified reusable patterns, procedures, and anti-patterns |
| [`unresolved.md`](unresolved.md) | Open questions, untested hypotheses, backlog items — explicitly NOT confirmed |
| [`decisions.md`](decisions.md) | User governance decisions that establish project workflow and policy |

## Lifecycle

- Investigation artifacts (`.opencode/investigations/`) are **temporary** working data.
- At the end of each work session and when closing a product increment, the agent must:
  1. **Consolidate** this directory: keep verified, reusable knowledge, synthesized without raw logs or exhaustive command output.
  2. **Purge** obsolete investigation artifacts once their conclusions are captured here (or in authoritative docs).
  3. Never record unverified hypotheses as established facts — unresolved items go to `unresolved.md`.

## Related Authoritative Documentation

| Concern | Location |
|---------|----------|
| Architecture decisions (ADR) | [`../architecture/decisions/`](../architecture/decisions/) |
| Release procedure | [`../development/release.md`](../development/release.md) |
| Packaging & repository publication | [`../development/packaging.md`](../development/packaging.md) |
| Reusable diagnostic procedures | [`../knowledge-base/`](../knowledge-base/) |
| Project status & issue tracker snapshot | [`../project-status.md`](../project-status.md) |