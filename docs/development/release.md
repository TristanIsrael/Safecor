# Release

> **Scope**: the production release process — branch model, repository publication, pkgrel versioning policy, promotion procedure, rollback.
>
> **Last updated**: 2026-12-20
>
> **Companion**: [building.md](building.md) for the build rules (versioning, APKBUILD, checksums) and [packaging.md](packaging.md) for the packaging rules. The decision record is [ADR 0008](../architecture/decisions/0008-branch-strategy-and-release.md).

## Branch model

| Branch | Role |
|--------|------|
| `main` | Protected production branch. **Never committed directly**: every update arrives by promotion (merge + tag). |
| `version-N` | Major refactorings only (e.g. `version-2`). Short-lived: merged into `main`, then abandoned. |
| `feature/*`, `fix/*` | Short-lived branches for regular work. |

- Promotion (merge into `main` + tag) is the **single mechanism** to reach `main`.
- A `version-N` branch is promoted as a whole: merge into `main` (fast-forward only), tag the promoted head with the new major/minor version (e.g. `v2.0.0`).
- Feature and fix branches never touch `main` directly: they are merged into their target branch (`version-N` or `main`), which carries the promotion.
- The `usb` git mirror (`/Volumes/GIT/Safecor.git`) is **out of the release process**: it never publishes packages and must never be used for promotion.

## Repository mapping

| Git branch | Alpine repository |
|------------|-------------------|
| `main` | Root repository: `https://alefbet.net/github/safecor` |
| Any other branch | Edge repository: `https://alefbet.net/github/safecor/edge` |

- Publication is automated by `.github/workflows/build-all.yml`: the publish action (`.github/actions/publish/action.yml`) rsyncs the `.apk` files, then rebuilds and signs `APKINDEX.tar.gz` via Docker on `alefbet.net:222`.
- **Push does not build packages**: a push to `main` or any branch only triggers the detect+prepare phase (no `.apk` built or published). Publication requires a manual `workflow_dispatch` run with the per-package `force-*` inputs selected by the maintainer (verified during the v2.0.0 release: push run built nothing; dispatch runs built and published the packages).
- **Root repository: append-only** — obsolete `.apk` files are never removed from it; it serves only `main` builds and keeps the superseded series as the rollback path.
- **Edge repository: pruned at release time** — `promote_edge_to_main.sh` (skill `release-packages`) promotes the latest version of each package from edge to the root repository, then prunes edge to the latest version of each package. After a manual edge cleanup, `rebuild_apkindex.sh` (skill `rebuild-apkindex`) rebuilds and re-signs `APKINDEX.tar.gz` from the `.apk` files present.
- ISO images are published the same way (`https://alefbet.net/github/safecor/iso`, edge: `.../edge/iso`).

## Versioning policy (pkgrel rules)

This policy closes the December 2026 edge incident (duplicate `safecor-domu-base` 2.0-r0/r1 from two branches; see [packaging.md](packaging.md)). Verified `apk` behavior: **`apk` selects the highest pkgrel regardless of build date** — a high-pkgrel build from an unmerged branch wins over a newer build of the same version.

Rules:

1. **A version bump (pkgver) resets pkgrel to r0** on the source branch.
2. **A rebuild of the same pkgver on the same branch bumps pkgrel** (r0 → r1 → ...).
3. **Never bump pkgrel on a branch that will not be merged to `main` before the branch's pkgver is superseded.** Since `apk` picks the highest pkgrel regardless of date, an unmerged branch's high-pkgrel build would win in edge over the merged branch's builds.
4. When a feature branch is abandoned, its edge builds become **inert** only if its pkgrel is not higher than the merged branch's.

Recommendation: keep feature branches' pkgrel at or below the pkgrel of the target branch's last build, or re-publish a higher pkgrel from `main`/the version branch after merging.

## Release procedure

Prerequisites (all quality gates green on the source branch):

- `ruff format` + `ruff check` clean; full `pytest` run; coverage >= 85%.
- APKBUILD `sha512` checksums recalculated when package resources changed (see [building.md](building.md)).
- `docs/` and `README.md`/`README.fr.md` up to date; GitHub issues and kanban updated.

Steps:

1. **Reconcile** the source branch with `main`: merge `origin/main` into the source branch, resolve conflicts, re-run the gates.
2. **Bump versions consistently**: `python/lib/pyproject.toml` + `safecor/__init__.py` (`__version__`), and the APKBUILD `pkgver`/`pkgrel`, per the versioning rules in [building.md](building.md) (bug fix = patch bump; new feature = minor bump + patch reset; major only by the product maintainer).
3. **Baseline tag**: ensure the current `main` head has its tag (e.g. `v1.4.2`, from `safecor-core` `1.4-r2`) before promotion if it lacks one.
4. **Archive the current ISOs**: before pushing the promotion, copy the current ISO files from the root repository `iso/` folder into `archived/iso/` (e.g. via ssh to alefbet.net). ISO filenames carry no version (fixed names like `safecor-<profile>-x86_64.iso`), so any rebuilt ISO published from `main` overwrites the previous one in place; archive before the push to preserve the previous series. The `.apk` files are **not** archived: the superseded series stays in the root standard repository (no purge; `apk` picks the highest pkgrel).
5. **Promote**: merge the source branch into `main` with `--ff-only` semantics (fast-forward only; if not possible, reconcile first), then push `main`:
   ```console
   git checkout main
   git merge --ff-only <source-branch>
   git push origin main
   ```
6. **Tag** `vX.Y.Z` on the promoted `main` head and push the tag. The tag version comes from the `safecor-core` APKBUILD (abuild scheme): `X.Y` is the `pkgver` and `Z` the `pkgrel` (e.g. `pkgver=2.0` + `pkgrel=0` → `v2.0.0`). A tag is created for **every** promotion, including patch/fix releases:
   ```console
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   git push origin vX.Y.Z
   ```
7. **Verify publication**: after the `workflow_dispatch` build completes (push alone does not build — see [Repository mapping](#repository-mapping)), verify:
   - `APKINDEX.tar.gz` is present and updated in the root repository; its `root:root` ownership is correct (consistent with all `.apk` files in the docker publish pattern; an earlier suspicion of an ownership defect was a false positive);
   - its signature verifies against the repository key (`abuild-sign` embeds the signature `.SIGN.RSA.safecor.rsa.pub` **inside** `APKINDEX.tar.gz` and each individual `.apk` — there is no separate `.sign` file; this is normal and expected);
   - smoke-test on a test appliance: `apk update` picks the promoted version, `apk add` succeeds, the installed version matches the tag.
8. **Post-release**: update `docs/project-status.md`, `README.md`/`README.fr.md`, GitHub issues and kanban.

## Rollback

- The root repository keeps the previous series: the superseded `.apk` files stay in the standard repository (no purge, no archiving), and the superseded ISO files are archived in `archived/iso/` (not indexed, kept for rollback).
- Rollback options: reinstall the previous `.apk` series still present in the repository, rebuild it from the previous tag via `workflow_dispatch`, or point the appliances at the archived ISO series.
- Tags on `main` allow rebuilding any previous state via `workflow_dispatch`.

## References

- [ADR 0008 — Branch strategy and release process](../architecture/decisions/0008-branch-strategy-and-release.md)
- [building.md](building.md) — versioning, APKBUILD, checksums.
- [packaging.md](packaging.md) — repository publication, edge vs main.
- [../knowledge-base/diagnose-apk-repo-version-inconsistency.md](../knowledge-base/diagnose-apk-repo-version-inconsistency.md) — diagnostic procedure for repository version inconsistencies.