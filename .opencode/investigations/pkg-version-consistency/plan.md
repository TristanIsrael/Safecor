# Plan — pkg-version-consistency

1. [x] Créer le workspace et vérifier l'état git (version-2 = HEAD = ed93f74).
2. [x] Inventorier les APKBUILD locaux (pkgname/pkgver/pkgrel), y compris `deprecated/`.
3. [x] Télécharger et parser l'APKINDEX edge (`apkindex-parsed.txt`, 26 entrées).
4. [x] Construire `comparison.md` (local vs edge vs dépôt racine, avec drapeaux).
5. [x] Analyser l'historique git des paquets suspects (`-S/-G pkgrel`, branches contenedrices, merge-base).
6. [x] Télécharger et parser l'APKINDEX du dépôt racine (`root-apkindex-parsed.txt`, 45 entrées).
7. [x] Vérifier les checksums sha512 de 3 APKBUILD (sys-usb, core, gui-base) via script.
8. [x] Corréler bumps git ↔ builds distants (dates `t:`, provenance des branches).
9. [x] Rédiger `report.md` (root cause, preuves, limites, recommandations).

**Statut : TERMINÉ.** Root cause confirmée : double entrée `safecor-domu-base` (r1 du 07-déc issu de la branche feature `fix/domu-sshfs-event-heal`, non mergée, vs r0 du 11-déc issu de version-2) dans l'index edge sans purge des anciens .apk.
