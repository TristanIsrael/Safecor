# Hypothèses — pkg-version-consistency

| # | Hypothèse | Statut | Preuve / motif |
|---|---|---|---|
| H1 | Le dépôt edge est alimenté par plusieurs branches git avec une numérotation pkgrel indépendante | **CONFIRMÉE** | `99f4153` (pkgrel=1, 06-déc) uniquement sur `fix/domu-sshfs-event-heal`, absent de version-2 ; build r1 publié 07-déc ; version-2 repart de r0 et publie 11-déc. |
| H2 | Bump de version sans rebuild/republication (paquet local plus récent que tout ce qui est distant) | **REJETÉE** pour lib/sys-usb/domu-base/core (dernières versions publiées, horodatages 11-déc 21:38) ; **PARTIELLEMENT CONFIRMÉE** pour splash/tests/tests-gui 1.4-r0 absents d'edge (tests/tests-gui jamais publiés nulle part) | `apkindex-parsed.txt` vs inventaire local. |
| H3 | pkgrel incrémenté sur du code périmé (bump sans commit correspondant récent) | **REJETÉE** | lib r1→r4 et sys-usb r1→r3 corrélés aux commits 704c16d/80eb4df/2eba86e/20dd3ab (04–11-déc, tous dans version-2). |
| H4 | Checksums sha512 périmés dans les APKBUILD | **REJETÉE** | 86/86 vérifiés OK (sys-usb 13, core 61, gui-base 12) ; domu-base/lib sans source/checksums. |
| H5 | Publication sans purge des anciens .apk → index contenant plusieurs versions d'un même paquet, apk résolvant vers la plus ancienne | **CONFIRMÉE** (mecanisme de l'anomalie) | edge : lib ×5 entrées, sys-usb ×4, domu-base ×2 (r0 11-déc + r1 07-déc) ; les deux .apk domu-base présents dans le répertoire. |

**Conséquence** : `apk` installe `safecor-domu-base 2.0-r1` (build du 07-déc, branche feature) au lieu du `2.0-r0` du 11-déc (version-2, plus récent) → symptôme « pkgrel élevé = version ancienne ».
