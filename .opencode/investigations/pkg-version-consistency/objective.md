# Objective — pkg-version-consistency

**Problème** : sur l'appareil, « certaines versions avec un pkgrel plus élevé sont plus anciennes que des pkgrel plus récents ». Les versions/pkgrels du dépôt binaire distant `https://alefbet.net/github/safecor/edge/x86_64` semblent incohérents avec les sources locales `setup/packages/safecor/*/APKBUILD`.

**Objectif** : identifier la cause racine de ces incohérences et recommander les corrections (rebuilds, republications, recalculs de checksums le cas échéant).

**Périmètre** :
- Local : `setup/packages/safecor/*/APKBUILD` (14 paquets actifs + 6 deprecated), branche de référence `version-2` = `ed93f74` (working tree `fix/disk-state-remount` identique en contenu).
- Distant : dépôt edge (`APKINDEX.tar.gz` + listings) et dépôt racine `https://alefbet.net/github/safecor/` (contexte).

**Contraintes** :
- Lecture seule stricte : aucun commit/push, aucune modification de sources ou de packages.
- Seul `.opencode/investigations/pkg-version-consistency/` est écrit.
- Pas de changement de branche.
- Livrables : `apkindex-parsed.txt`, `comparison.md`, `report.md` ; sorties volumineuses dans `logs/` ; message final au coordinateur ≤ 30 lignes.

**Environnement** : macOS (darwin), repo git local, accès HTTP au dépôt alefbet.net vérifié (HTTP 200).
