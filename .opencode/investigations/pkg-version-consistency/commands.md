# Commands — pkg-version-consistency

Toutes commandes exécutées depuis `/Users/tristanisrael/Documents/Sources/Safecor` (lecture seule + écritures limitées au workspace).

| ID | Commande | Exit | Sortie | Interprétation |
|---|---|---|---|---|
| EXP-001 | `grep -E '^(pkgname\|pkgver\|pkgrel\|_pkgver\|_pkgname)=' setup/packages/safecor/*/APKBUILD` (+ `deprecated/`) | 0 | inventaire en session | 14 paquets actifs ; lib 2.0-r4, sys-usb 2.0-r3, domu-base 2.0-r0 |
| EXP-002 | `curl -sS -o logs/APKINDEX.tar.gz https://alefbet.net/github/safecor/edge/x86_64/APKINDEX.tar.gz` ; `tar -xzf` ; parse python | 0 (HTTP 200, 3519 o) | `logs/APKINDEX.tar.gz`, `logs/APKINDEX.raw.txt`, `apkindex-parsed.txt` | 26 entrées ; **2 entrées `safecor-domu-base` (r0 11-déc, r1 07-déc)** |
| EXP-003 | `git log --format=... -6 -- setup/packages/safecor/<p>/APKBUILD` pour 11 paquets ; `git log -G 'pkgrel=1' --all -- .../safecor-domu-base/APKBUILD` ; `git branch -a --contains 99f4153` ; `git merge-base --is-ancestor 99f4153 version-2` | 0 | `logs/EXP-gitlog-safecor.txt` (partiel, redirects bloqués une partie des tentatives) + sorties session | `99f4153` (06-déc) seul porteur de pkgrel=1 ; hors version-2 ; branche `fix/domu-sshfs-event-heal` uniquement |
| EXP-004 | `git show <c>:setup/packages/safecor/safecor-{lib,sys-usb}/APKBUILD \| grep -m1 '^pkgrel='` pour c ∈ {704c16d, 80eb4df, 2eba86e, 20dd3ab} + `merge-base --is-ancestor` | 0 | sorties session | lib r1→r4, sys-usb r1→r3, tous les commits dans version-2 → progression saine |
| EXP-005 | `webfetch` listings `https://alefbet.net/github/safecor/{,x86_64/,noarch/,edge/,edge/x86_64/}` ; `curl` + parse `x86_64/APKINDEX.tar.gz` racine | 0 | `logs/root-APKINDEX.tar.gz`, `logs/root-APKINDEX.txt`, `root-apkindex-parsed.txt` | dépôt racine = builds `main` (1.4-rX, index 07-déc) ; edge/x86_64 contient les 2 .apk domu-base (r0 11-déc 7258 o, r1 07-déc 10 Ko) ; lib max racine 1.4-r1, tests 1.2-r0 |
| EXP-006 | `python3 logs/verify_checksums.py safecor-sys-usb safecor-core safecor-gui-base` | 0 | `logs/verify_checksums.py`, `logs/EXP-checksums.txt` | 86/86 OK, 0 MISMATCH (1 source URL ignorée : ISO core) |
| EXP-007 | `git diff --stat main version-2 -- setup/packages/safecor/{gui-base,hardening,syslog,splash,tests,tests-gui,diag}/` | 0 | sortie session | 14 fichiers +65/−19 : mêmes versions 1.4-r0, resources divergentes |
| EXP-008 | `git merge-base fix/domu-sshfs-event-heal version-2` ; `git log -1 --format=%ad 99f4153` ; `git log version-2 --since=2026-12-06 -- .../safecor-domu-base/` | 0 | sorties session | base commune 0263b5f (05-déc) ; 99f4153 daté 06-déc 23:25 ; d289adf (11-déc) modifie domu-base après le build r1 |

**Note environnement** : les commandes avec heredoc `python3 - <<EOF` et certains `tee`/redirects complexes ont été refusées par les permissions shell ; contournement : scripts écrits dans `logs/` puis exécutés, ou redirections simples. Aucune sortie inventée ; les résultats non capturés en fichier sont recopiés dans `comparison.md`/`report.md`.
