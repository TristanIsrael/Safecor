# Diagnosing version inconsistencies in an APK repository

Reusable procedure, demonstrated useful on the `safecor-domu-base` duplicate-entry incident (December 2026, investigation `pkg-version-consistency`).

## Procedure

1. **Download the index**: fetch the `APKINDEX.tar.gz` of each repository with `curl` (do not rely on HTML directory listings — they truncate). Extract and parse it.
2. **Parse** the `P:` (package name), `V:` (version-pkgrel) and `t:` (build timestamp) fields into a flat table.
3. **Detect duplicates**: more than one `P:` block for the same package name in a single index (e.g. `2.0-r0` and `2.0-r1` both present).
4. **Compare with local sources**: grep `pkgname`/`pkgver`/`pkgrel` on the local `APKBUILD`s; check that the latest local version is actually published.
5. **Correlate with git**: `git log -G 'pkgrel=N' --all` on the package folder, then `git branch --contains <commit>` and `git merge-base --is-ancestor <commit> <branch>` to identify which branch introduced each pkgrel bump.
6. **Compare build timestamps** (`t:` fields) across the duplicate entries and with the branch divergence dates.

## Verified outcome of this incident

- `apk` resolves the **highest pkgrel regardless of build date**: an old build from a feature branch with a bumped `pkgrel` wins over a newer build of the same version with a lower `pkgrel` (observed: `safecor-domu-base 2.0-r1` built 2026-12-07 winning over `2.0-r0` built 2026-12-11).
- Root cause is on the publication side; see the repository publication rules in [../development/packaging.md](../development/packaging.md) ("Repository publication: edge vs main").
- Checksum verification (script-based `sha512sums` check) ruled out stale checksums early (86/86 OK).

## Limits observed

- Without a local `apk` binary (e.g. macOS host), the binary content of `.apk` files cannot be extracted; comparison then relies on size, timestamp and git history.
