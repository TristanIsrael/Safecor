---
name: Release Packages
description: Promote the latest edge APK packages to the main repository, prune the edge repository to the latest version of each package, and update the documents mentioning versions. Use when the user asks to release, to promote packages from edge to main, to publish the new version to the official repository, or to clean the edge repository.
---

# Release Packages

Promote the latest `edge` packages of the Safecor product to the root APK
repository, prune the edge repository, and update the documents that mention
versions. This skill covers the **APK repository side** of a release; the
git-side promotion described in [docs/development/release.md](../../../docs/development/release.md)
(merge into `main` with `--ff-only` + tag `vX.Y.Z`) remains required and is
not replaced by it.

## Hard rules

- The root repository receives **only the latest version of each package**
  from edge. Superseded development builds are dropped from edge.
- **Never delete anything in the root repository**: it is append-only.
  Superseded packages already present stay in place (they remain the rollback
  path described in release.md *Rollback*).
- After a successful run, the **edge repository keeps only the latest version
  of each package**. This supersedes the former "no purge" policy for edge:
  `docs/development/release.md` (Repository mapping) and
  `docs/development/packaging.md` must be updated accordingly when the first
  release using this procedure is made.
- The promotion script **runs on the server** (`alefbet.net`). Signing keys
  stay on the server: no key is copied to development machines. Direct SSH
  from a dev machine to `github-safecor@alefbet.net` is not available; the
  maintainer runs the script on the server.
- Never commit, push or create issues without an explicit user request.

## Prerequisites

- Packages built and validated in the edge repository: a `workflow_dispatch`
  run on the source branch (`force-*` inputs). A push alone does not build or
  publish anything.
- Server shell access on `alefbet.net` with:
  - write access to `/var/www/www.alefbet.net/github/safecor` (and `edge/`),
  - read access to `/home/github-safecor` (signing keys `safecor.rsa*`).
- `docker` available on the server: the script reuses the publish action
  mechanism (`alpine:3.24` container, `apk index` + `abuild-sign`).

## Procedure

### 1. Inventory the repositories

Fetch the definitive package list from each `APKINDEX.tar.gz` (HTML directory
listings truncate); the `.apk` file listing is a quick overview. For the
diagnostic procedure (duplicate entries, stale versions), see
[docs/knowledge-base/diagnose-apk-repo-version-inconsistency.md](../../../docs/knowledge-base/diagnose-apk-repo-version-inconsistency.md):

```console
curl -s https://alefbet.net/github/safecor/x86_64/ | grep -oE '[a-z0-9.-]+\.apk' | sort -u
curl -s https://alefbet.net/github/safecor/edge/x86_64/ | grep -oE '[a-z0-9.-]+\.apk' | sort -u
```

### 2. Verify the edge content

Compare the latest edge versions against the `pkgver`/`pkgrel` of
`setup/packages/safecor/*/APKBUILD` on the branch being released. The edge
latest of each package must be the version the release is supposed to carry
(pkgrel rules: a pkgver bump resets pkgrel to r0; never leave an unmerged
branch with a higher pkgrel than the merged branch).

### 3. Dry run

Copy the script to the server (scp as the user with access) and run:

```console
sh promote_edge_to_main.sh safecor --dry-run
```

Review the plan printed by the script:

- `Promote to main`: files copied into the root repository (latest only);
- `Already in main, skipped`: same version already published;
- `Delete from edge`: superseded development builds removed from edge.

Nothing in the root repository is ever listed for deletion.

### 4. Live run

```console
sh promote_edge_to_main.sh safecor
```

The script rebuilds and signs `APKINDEX.tar.gz` in both repositories with the
server-side key. It is idempotent: re-running after a failure is safe.

### 5. Verify the publication

- `APKINDEX.tar.gz` freshly timestamped in both repositories; the signature is
  embedded inside the index and inside each `.apk` (no separate `.sign` file);
  `root:root` ownership is expected (docker publish pattern);
- the `apk index` "unsatisfiable package names" warning is informational, not
  a defect;
- the promoted `.apk` is served: HTTP 200 and matching sha256;
- smoke test on a test appliance: `apk update` picks the promoted version,
  `apk add --simulate --no-scripts <pkg>=<version>` exits 0.

### 6. Update the documents mentioning versions

- `docs/development/release.md`: Repository mapping section — record the
  edge pruning policy (edge keeps only the latest version of each package;
  the root repository is never purged) and reference this procedure.
- `docs/development/packaging.md`: repository publication section and any
  version inventory.
- `docs/project-status.md`: current released versions.
- `README.md` and `README.fr.md`: keep both languages in sync.
- Write documentation in English; markdown file names lowercase-kebab-case.

### 7. Report

Report to the user: promoted versions, edge packages deleted, documents
updated, verification results. Remind the maintainer of the git-side steps
they own: merge into `main` (`--ff-only`), tag `vX.Y.Z` (from `safecor-core`
`pkgver`/`pkgrel`), and ISO archiving per release.md *Release procedure*.

## Close the increment: memory consolidation

After the repository promotion and documentation updates are done, run the
end-of-session memory rule (see `AGENTS.md` *Memory management* and
`docs/memory/index.md`): consolidate `docs/memory/` with the verified
knowledge of the released increment (synthesized, no logs) and purge the
obsolete investigation artifacts whose conclusions are now captured.

## Notes

- `--arch=ARCH` targets another architecture directory (default `x86_64`).
- ISO images are **out of scope** of this script: follow release.md step 4
  (archive the current ISOs into `archived/iso/` before any new publication
  overwrites them).
- The `usb` git mirror (`/Volumes/GIT/Safecor.git`) is out of the release
  process (release.md *Branch model*).
