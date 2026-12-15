# 0008 — Branch strategy and release process

> **Scope**: the git branch model, the Alpine repository publication mapping, the pkgrel versioning policy and the production release procedure of Safecor.
>
> **Last updated**: 2026-12-15
>
> **Status**: Accepted (2026-12-15)

## Context

Safecor publishes binary packages to the Alpine repository on alefbet.net via GitHub Actions (`.github/workflows/build-all.yml` + the publish action): a push on `main` publishes to the **root** repository (`https://alefbet.net/github/safecor`), any other branch publishes to the **edge** repository (`https://alefbet.net/github/safecor/edge`). No documented release process existed: no branch protection rule, no promotion procedure, no tagging convention.

Two problems made the absence blocking:

1. **December 2026 edge incident**: duplicate `safecor-domu-base` 2.0-r0/r1 in edge, built from two branches (`version-2` and the unmerged feature branch `fix/domu-sshfs-event-heal`). Verified `apk` behavior: `apk` selects the **highest pkgrel regardless of build date**, so the unmerged branch's `2.0-r1` (2026-12-07) won over `version-2`'s `2.0-r0` (2026-12-11). The incident is detailed in [packaging.md](../../development/packaging.md).
2. **The `version-2` major refactoring** (222 commits ahead of `main`) needed a safe promotion path, and `main` needed a protection rule to guarantee that only reviewed, gated work reaches production.

## Decision

1. **Branch model** — `main` is the protected production branch: **never committed directly**, every update arrives by promotion. `version-N` branches are used for major refactorings only (short-lived, e.g. `version-2`). Short-lived `feature/*` and `fix/*` branches carry regular work. Promotion (merge into `main` + tag) is the **single mechanism** to reach `main`.
2. **Repository mapping** — `main` → root repository; any other branch → edge repository. No purge in either repository; edge therefore aggregates multiple branches.
3. **pkgrel policy** (summary; full detail in [release.md](../../development/release.md)) — a version bump (pkgver) resets pkgrel to r0 on the source branch; a rebuild of the same pkgver on the same branch bumps pkgrel; **never bump pkgrel on a branch that will not be merged to `main` before the branch's pkgver is superseded** (an unmerged branch's high-pkgrel build would win in edge, since `apk` picks the highest pkgrel regardless of date). Keep feature branches' pkgrel at or below the target branch's last build, or re-publish a higher pkgrel from `main`/the version branch after merging.
4. **Tagging strategy** — semver tags `vX.Y.Z` on `main` for **every** promotion, including patch/fix releases. The current `main` baseline is tagged before the first promotion (baseline `v1.4.2` for the 1.4.x series (`safecor-core` `1.4-r2`); `v2.0.0` for the `version-2` merge).

## Consequences

- **Fast-forward-only promotion**: `main` is merged with `--ff-only` semantics; if not possible, the source branch is reconciled with `main` first (merge `origin/main` in, re-run the gates).
- **No direct commits on `main`**: `main` is protected; changes arrive only by promotion, which keeps the root repository aligned with tagged, gated states.
- **Edge aggregation accepted without purge**: edge lists several entries per package; the pkgrel policy makes unmerged-branch builds inert (their pkgrel never exceeds the merged branch's) instead of letting them win.
- **`archived/iso/` for ISO rollback**: the superseded ISO files are copied into `archived/iso/` (kept for rollback, not indexed). ISOs have fixed, versionless filenames, so they are archived before each promotion push to avoid the in-place overwrite by rsync. The `.apk` series is **not** archived: superseded `.apk` files stay in the root standard repository (no purge; `apk` picks the highest pkgrel). Tags on `main` allow rebuilding any previous state via `workflow_dispatch`.
- The December 2026 incident is **closed by this policy**: no purge performed; the 1.4-rX series is kept in the root standard repository.

## References

- [release.md](../../development/release.md) — the full release procedure.
- [packaging.md](../../development/packaging.md) — repository publication: edge vs main, incident report.
- [../knowledge-base/diagnose-apk-repo-version-inconsistency.md](../../knowledge-base/diagnose-apk-repo-version-inconsistency.md) — diagnostic procedure.