# User Governance Decisions Log

> **Scope**: User governance decisions that establish project workflow and policy.
> **Rule**: Each entry records the date, context, decision, and rationale. These decisions are binding on project governance.

---

## Repository Publication Policy (2026-12-20)

**Date**: 2026-12-20
**Context**: APK repository maintenance on alefbet.net (Safecor repositories).
**Decision**: The root repository is **append-only**; the **edge** repository is **pruned to the latest version of each package** at release time by `setup/infrastructure/scripts/promote_edge_to_main.sh`. After a manual cleanup, `APKINDEX.tar.gz` is rebuilt and re-signed (helper `rebuild_apkindex.sh`, which never deletes `.apk` files).
**Rationale**: Prevents stale duplicate entries in edge indexes while preserving full publication history in root. Supersedes the previous "no purge" policy documented in `docs/development/packaging.md`.

## Memory Management (2026-12-20)

**Date**: 2026-12-20
**Context**: End-of-session review of accumulated investigation and test artifacts.
**Decision**: At the end of each work session and when closing a product increment, the agent must consolidate long-term memory in `docs/memory/` (verified, reusable knowledge, synthesized without raw logs) and purge obsolete experiment/analysis artifacts once their conclusions are captured. Memory is **split per product**: this repository owns platform knowledge; products built on Safecor (e.g. Saphir) keep only product-specific memory in their own repository.
**Rationale**: Keeps repositories lean and knowledge retrievable; avoids recording unverified hypotheses or raw logs as established facts.