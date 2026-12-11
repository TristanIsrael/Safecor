# Comparaison locale (version-2 @ ed93f74) vs dépôts distants

Sources de vérité (fichiers téléchargés, pas de listings HTML tronqués) :
- **edge** : `logs/APKINDEX.tar.gz` + `logs/APKINDEX.raw.txt` → parse : `apkindex-parsed.txt` (26 entrées, index du 11-déc-2026 21:38 UTC, fichier 3519 octets, HTTP 200).
- **racine** (dépôt historique, index du 07-déc-2026 20:03) : `logs/root-APKINDEX.tar.gz` → parse : `root-apkindex-parsed.txt` (45 entrées).
- Local : `setup/packages/safecor/*/APKBUILD` sur `version-2` = `ed93f74` (= HEAD).

Légende : ✅ cohérent | 🔴 anomalie | 🟠 même version, contenu divergent | ⚪ un seul côté

## Paquets Safecor principaux

| Paquet | Local (ver-rel) | edge (ver-rel, build `t:`) | racine | Verdict |
|---|---|---|---|---|
| fuse-archive | 1.22-r0 | 1.22-r0 (11-déc 15:28) | 1.22-r0 | ✅ |
| py3-paho-mqtt2 | 2.1.0-r0 | 2.1.0-r0 (11-déc 15:28) | 2.1.0-r0/r3 | ✅ |
| safecor-container-debian | 1.0-r1 | 1.0-r1 (18-jun) | 1.0-r1 | ✅ |
| safecor-core | 2.0-r0 | 2.0-r0 (11-déc 21:38) | — | ✅ |
| safecor-diag | 1.1-r0 | 1.1-r0 (12-nov) | — | ✅ |
| **safecor-domu-base** | **2.0-r0** | **2 entrées : 2.0-r0 (11-déc 21:38) ET 2.0-r1 (07-déc 20:58)** | — | 🔴 **r1 > r0 mais r1 plus ancien** |
| safecor-gui-base | 1.4-r0 | 1.4-r0 (09-déc 23:31) | 1.4-r0 (05-nov) | 🟠 même version, resources divergentes main vs version-2 |
| safecor-hardening | 1.4-r0 | 1.4-r0 (11-déc 21:38) | 1.4-r0 (08-nov) | 🟠 idem |
| safecor-syslog | 1.4-r0 | 1.4-r0 (11-déc 21:38) | 1.4-r0 (08-nov) | 🟠 idem |
| safecor-lib | 2.0-r4 | r0 (03-déc), r1 (04-déc), r2 (09-déc), r3 (11-déc 10:42), **r4 (11-déc 21:38)** | 1.4-r1 max | ✅ progression cohérente, r4 publié |
| safecor-sys-usb | 2.0-r3 | r0 (03-déc), r1 (04-déc), r2 (09-déc), **r3 (11-déc 21:38)** | 1.4-r0 max | ✅ progression cohérente, r3 publié |
| safecor-splash | 1.4-r0 | **absent** | 1.4-r0 (05-nov) | ⚪ absent d'edge |
| safecor-tests | 1.4-r0 | **absent** | 1.2-r0 max | ⚪ 1.4 jamais publié nulle part |
| safecor-tests-gui | 1.4-r0 | **absent** | 1.2-r0 max | ⚪ 1.4 jamais publié nulle part |

Hors périmètre Safecor (edge) : `linux-safecor-virt{,-dev,-doc}` 6.18.63-r0 (14-nov), `xtables-addons-safecor-virt` 6.18.63-r0, `safecor-alpine-iso` 3.21-r3 (fév, package deprecated localement), `fuse-archive-doc` : ✅ cohérents entre edge et racine.

## Anomalie principale : double entrée safecor-domu-base dans edge

Faits vérifiés :
1. `edge/x86_64/APKINDEX` contient **deux** blocs `P:safecor-domu-base` : `V:2.0-r0` (`t:` 2026-12-11 21:38) et `V:2.0-r1` (`t:` 2026-12-07 20:58).
2. Le répertoire edge contient bien les deux .apk : `safecor-domu-base-2.0-r0.apk` (11-déc 21:04, 7 258 o) et `safecor-domu-base-2.0-r1.apk` (07-déc 20:05, 10 Ko — plus gros : contient en plus `supervise-vchan-input.sh`/`.initd`).
3. `pkgrel=1` vient du commit `99f4153` (2026-12-06 23:25 +0100, « domu-base: supervise the input vchan client in the DomU »), **uniquement sur la branche `fix/domu-sshfs-event-heal`, PAS dans `version-2`** (`git merge-base --is-ancestor 99f4153 version-2` → faux ; `git branch -a --contains 99f4153` → seulement `fix/domu-sshfs-event-heal` + origin).
4. La base de cette branche divergence : merge-base avec version-2 = `0263b5f` (05-déc). Les changements version-2 postérieurs (`d289adf` 11-déc « unify sshfs recovery… », qui modifie `setup/packages/safecor/safecor-domu-base/`) sont **absents du build r1**.
5. Le build r0 du 11-déc 21:38 provient de version-2 (même lot que core r0, lib r4, sys-usb r3, hardening, syslog — tous horodatés 21:38), mais l'ancien r1 du 07-déc n'a pas été supprimé et l'index régénéré liste les deux.
6. `apk` résout `2.0-r1 > 2.0-r0` → **l'appareil installe le build du 07-déc (branche feature), plus ancien que le r0 du 11-déc** : c'est exactement le symptôme signalé (« pkgrel plus élevé = plus ancien »).

## §Divergence 1.4-r0 : même version, contenu différent (🟠)

`git diff --stat main version-2` sur les dossiers des paquets 1.4-r0 (gui-base, hardening, syslog, splash, tests, tests-gui, diag) : 14 fichiers, +65/−19 (APKBUILD modifiés + resources : `configure-x.sh`, `hardening.sh`, `safecor-logger-daemon.py` +19/−5, scripts splash…). Les 1.4-r0 du dépôt racine (builds `main`, 05–08-nov) et les 1.4-r0 d'edge (builds version-2, 09–11-déc) portent la même version avec des contenus différents → collision de provenance si les deux dépôts sont activés sur le même appareil.

## Checksums sha512 (vérifiés sur 3 APKBUILD, dont un paquet à l'anomalie)

Script : `logs/verify_checksums.py`, sortie : `logs/EXP-checksums.txt`.
- `safecor-sys-usb` : 13/13 OK
- `safecor-core` : 61/61 OK (1 source URL ignorée : ISO distante)
- `safecor-gui-base` : 12/12 OK
- `safecor-domu-base` et `safecor-lib` : pas de `source=`/`sha512sums=` (construction depuis l'arborescence du repo) → pas de checksum à vérifier.
→ Aucune checksum périmée détectée localement ; le problème n'est pas là.
