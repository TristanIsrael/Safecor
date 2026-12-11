# Findings — pkg-version-consistency

## Observations vérifiées (faits)

1. Index edge (11-déc 21:38 UTC, 26 entrées) : `safecor-domu-base` y figure **deux fois** — `2.0-r0` (t=11-déc 21:38) et `2.0-r1` (t=07-déc 20:58). Les deux .apk existent dans `edge/x86_64/`.
2. `pkgrel=1` de domu-base vient de `99f4153` (06-déc 23:25 +0100), seulement sur `fix/domu-sshfs-event-heal`, **pas** dans `version-2`. Merge-base avec version-2 : `0263b5f` (05-déc).
3. `d289adf` (11-déc, version-2) modifie `setup/packages/safecor/safecor-domu-base/` → contenu du r0 (11-déc) plus récent que celui du r1 (07-déc), qui lui contient en plus les fichiers `supervise-vchan-input` (d'où sa taille 10 Ko vs 7,2 Ko).
4. `safecor-lib` 2.0-r0→r4 et `safecor-sys-usb` 2.0-r0→r3 : 5+4 entrées edge monotones (03→11-déc), dernière version locale publiée ; bumps corrélés aux commits 704c16d/80eb4df/2eba86e/20dd3ab (tous dans version-2).
5. Checksums sha512 : sys-usb 13/13, core 61/61, gui-base 12/12 OK. domu-base et lib : pas de `source=`/checksums.
6. Absents d'edge : `safecor-splash` 1.4-r0 (present dans dépôt racine, 05-nov), `safecor-tests`/`safecor-tests-gui` 1.4-r0 (jamais publiés ; racine max 1.2-r0).
7. Collision 1.4-r0 : gui-base/hardening/syslog (+ splash/tests/tests-gui/diag) ont des resources différentes entre `main` (dépôt racine) et `version-2` (edge) à version identique (14 fichiers, +65/−19).
8. Dépôt racine = builds branche `main` (série 1.4-rX, index 07-déc 20:03, 45 entrées) ; edge = builds version-2 (série 2.0) + paquets plateforme.

## Interprétations (basées sur les preuves)

- `apk` résout la plus haute version → l'appareil installe domu-base `2.0-r1` (07-déc, branche feature) au détriment du `2.0-r0` (11-déc, version-2) : **reproduction du symptôme rapporté**.
- Le mécanisme de publication (ajout de .apk sans purge + régénération d'index complet) explique la coexistence de plusieurs versions par paquet dans le même index (lib ×5, sys-usb ×4, domu-base ×2).

## Conclusion

Root cause **confirmée** : publication multi-branches dans un même dépôt edge + absence de purge des anciens .apk + numérotation pkgrel indépendante par branche → `safecor-domu-base 2.0-r1` (plus ancien, branche non mergée) prime sur `2.0-r0` (plus récent). Pas de problème de checksums ; lib/sys-usb sains. Détails et recommandations : `report.md`.

## Connaissances réutilisables (pour Memory Manager)

- Procédure de diagnostic « incohérence de versions APK » : télécharger APKINDEX.tar.gz, parser P/V/t, détecter les doublons de P:, corréler `t:` avec `git log -G pkgrel` et `branch --contains`. Réutilisable telle quelle.
- Fait projet : le dépôt `alefbet.net/github/safecor/edge` accepte des builds de plusieurs branches sans purge ; le dépôt racine sert les builds `main` (1.4-rX).
- Limite à documenter : corrélation build↔commit déduite (dates/taille), serveurs de build non inspectés.
