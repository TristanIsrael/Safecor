# Rapport — Incohérences de versions/pkgrels dans le dépôt binaire Safecor

**ID** : `pkg-version-consistency` · **Workspace** : `.opencode/investigations/pkg-version-consistency/`
**Statut final** : `COMPLETED` · **Root cause** : **CONFIRMÉE**

## 1. Problème

Symptôme rapporté sur l'appareil : « certaines versions avec un pkgrel plus élevé sont plus anciennes que des pkgrel plus récents ». Mission : expliquer les incohérences entre les paquets du dépôt distant `https://alefbet.net/github/safecor/edge/x86_64` et les sources locales `setup/packages/safecor/*/APKBUILD` (`version-2` = `ed93f74`). Investigation strictement en lecture seule.

## 2. Environnement

- Local : macOS, branche `fix/disk-state-remount` (= `version-2` = `ed93f74`, working tree identique).
- Distant edge : `APKINDEX.tar.gz` téléchargé (HTTP 200, 3 519 o, index horodaté 2026-12-11 21:38 UTC, 26 entrées) → `apkindex-parsed.txt`.
- Dépôt racine `https://alefbet.net/github/safecor/` (index du 07-déc-2026, 45 entrées, builds branche `main`, série 1.4-rX) → `root-apkindex-parsed.txt`.

## 3. Faits confirmés (preuves)

1. **`safecor-domu-base` possède deux entrées dans l'index edge** : `2.0-r0` (build `t:` 11-déc 21:38) et `2.0-r1` (build `t:` 07-déc 20:58). Les deux .apk sont présents dans `edge/x86_64/` (r0 : 7,2 Ko du 11-déc ; r1 : 10 Ko du 07-déc).
2. **Le r1 provient d'une branche de fonctionnalité non mergée** : `pkgrel=1` introduit par `99f4153` (06-déc 23:25 +0100, « supervise the input vchan client »), contenu uniquement par `fix/domu-sshfs-event-heal` ; `git merge-base --is-ancestor 99f4153 version-2` → **non**.
3. **Le r1 est matériellement plus ancien que le r0** : la branche feature diverge de version-2 en `0263b5f` (05-déc) ; le commit version-2 `d289adf` (11-déc) qui modifie `setup/packages/safecor/safecor-domu-base/` est absent du build r1. Le r0 du 11-déc 21:38 est issu de version-2 (même lot de rebuild que core/lib/sys-usb/hardening/syslog, tous horodatés 21:38).
4. **`apk` choisit la plus haute version** → l'appareil installe `2.0-r1`, c.-à-d. le build du 07-déc (branche feature), alors que le build version-2 du 11-déc (`2.0-r0`) est plus récent : reproduction exacte du symptôme.
5. **Pas d'anomalie sur `safecor-lib` (2.0-r0→r4) et `safecor-sys-usb` (2.0-r0→r3)** : les 5 et 4 entrées edge sont monotones dans le temps (03-déc → 11-déc 21:38) et correspondent aux commits de bump (`704c16d` r1, `80eb4df` r2, `2eba86e` r3, `20dd3ab` r4 — tous dans version-2). La dernière version locale est publiée.
6. **Checksums sha512 sains** sur les 3 APKBUILD vérifiés : sys-usb 13/13, core 61/61 (+1 source URL non vérifiable), gui-base 12/12 (`logs/EXP-checksums.txt`). domu-base et lib n'ont pas de `source=`/checksums (build depuis l'arborescence).
7. **Paquets absents d'edge** : `safecor-splash` 1.4-r0 (existe en 1.4-r0 dans le dépôt racine, 05-nov), `safecor-tests` et `safecor-tests-gui` 1.4-r0 (jamais publiés dans aucun dépôt ; racine max = 1.2-r0).
8. **Collision 1.4-r0** : `gui-base`/`hardening`/`syslog` (+ splash/tests/tests-gui/diag) portent la même version 1.4-r0 dans le dépôt racine (builds `main`, 05–08-nov) et dans edge (builds version-2, 09–11-déc) avec des resources différentes (`git diff --stat main version-2` : 14 fichiers, +65/−19).

## 4. Hypothèses — statut final

| # | Hypothèse | Statut |
|---|---|---|
| H1 | Dépôt edge alimenté par plusieurs branches avec numérotation pkgrel indépendante | **CONFIRMÉE** (cause de l'anomalie domu-base) |
| H2 | Paquets non rebuildés après bump de version (bump sans republication) | **REJETÉE** pour lib/sys-usb (r4/r3 bien publiés, monotones) ; **CONFIRMÉE uniquement** pour splash/tests/tests-gui 1.4-r0 absents d'edge |
| H3 | pkgrel incrémenté sur du code périmé | **REJETÉE** (les pkgrel lib/sys-usb suivent des commits récents dans version-2) |
| H4 | Checksums sha512 périmés | **REJETÉE** (86/86 vérifiés OK) |
| H5 | Index APKINDEX régénéré sans purge des anciens .apk → coexistence de plusieurs versions par paquet | **CONFIRMÉE** (mecanisme : 5 entrées lib, 4 sys-usb, 2 domu-base dans le même index) |

## 5. Expériences significatives

| ID | Commande (résumé) | Résultat | Log |
|---|---|---|---|
| EXP-001 | Inventaire `grep pkgname/pkgver/pkgrel` sur 14 APKBUILD + 6 deprecated | 14 paquets actifs, versions relevées | (sortie en session, recopiée dans comparison.md) |
| EXP-002 | `curl` edge APKINDEX.tar.gz + extraction + parse python | 26 entrées ; double entrée domu-base détectée | `logs/APKINDEX.tar.gz`, `logs/APKINDEX.raw.txt`, `apkindex-parsed.txt` |
| EXP-003 | `git log -G 'pkgrel=1' --all` sur domu-base + `branch --contains` + `merge-base --is-ancestor` | `99f4153` hors version-2, branche feature seule | `logs/EXP-gitlog-safecor.txt` (partiel) + sortie session |
| EXP-004 | `git show <commit>:APKBUILD | grep pkgrel` sur 704c16d/80eb4df/2eba86e/20dd3ab (lib) et 704c16d/80eb4df/2eba86e (sys-usb) | r1→r4 / r1→r3 cohérents, tous dans version-2 | sortie session |
| EXP-005 | `curl` dépôt racine APKINDEX + parse | 45 entrées ; lib max 1.4-r1, sys-usb 1.4-r0, tests 1.2-r0 | `logs/root-APKINDEX.txt`, `root-apkindex-parsed.txt` |
| EXP-006 | `verify_checksums.py` sur sys-usb/core/gui-base | 86 OK, 0 MISMATCH | `logs/verify_checksums.py`, `logs/EXP-checksums.txt` |
| EXP-007 | `git diff --stat main version-2` sur dossiers paquets 1.4-r0 | resources divergentes à version identique | sortie session |

## 6. Root cause (confirmée)

**Le processus de publication edge fusionne les builds de plusieurs branches git dans un même dépôt sans purger les anciens .apk, et l'index APKINDEX listait alors toutes les versions en parallèle. Quand la branche `fix/domu-sshfs-event-heal` a publié `safecor-domu-base 2.0-r1` (07-déc) puis que version-2 (sans ce commit, pkgrel resté à 0) a été rebuild en `2.0-r0` (11-déc), l'index a conservé les deux entrées. `apk` résout r1 > r0 et installe donc le build du 07-déc — plus ancien que le r0 du 11-déc — d'où le symptôme « pkgrel élevé = version ancienne ».**

Mécanisme aggravant : deux branches numérotent indépendamment le même pkgver 2.0 (feature : r1 ; version-2 : repart de r0), ce qui inverse l'ordre chronologique des pkgrels.

## 7. Incertitudes et limites

- La provenance exacte du build r1 (branche vs commit précis `99f4153`) est déduite de la corrélation date de build (07-déc 20:58, ~21 h après le commit du 06-déc 23:25) + contenu du .apk (10 Ko, supervise-vchan-input) + unicité du commit bumpant pkgrel=1 ; le serveur de build n'a pas été inspecté (hors périmètre lecture seule HTTP).
- Le contenu binaire des .apk n'a pas été extrait/diffé (pas d'`apk` sous macOS) ; la comparaison r0/r1 repose sur taille, horodatage et git.
- `safecor-alpine-iso` 3.21-r3 (deprecated localement) toujours présent dans edge : non investigué, sans impact sur le symptôme.
- Seule la date de l'index racine (07-déc) est connue ; la logique de build de ce dépôt (branch `main` ?) est déduite des versions 1.4-rX.

## 8. Actions recommandées

1. **Immédiat (appareil)** : supprimer `safecor-domu-base-2.0-r1.apk` du dépôt edge **et** régénérer `APKINDEX.tar.gz` (ne garder que r0), ou publier un `2.0-r2` de version-2 contenant la fonctionnalité vchan-input mergée — au choix selon l'intention pour `fix/domu-sshfs-event-heal`.
2. **Processus de publication** : purger les .apk obsolètes de même `pkgname` avant régénération de l'index, ou n'autoriser qu'une branche à publier dans edge (version-2), les branches feature publiant dans un dépôt séparé.
3. **Numérotation** : si plusieurs branches doivent publier, incrémenter pkgrel depuis la dernière version publiée (pas de repartition à r0 en parallèle).
4. **Paquets manquants** : rebuild/publier dans edge `safecor-splash`, `safecor-tests`, `safecor-tests-gui` 1.4-r0 si l'appareil edge en dépend (`safecor-tests` dépend de `safecor-sys-gui`, package deprecated — à clarifier d'abord).
5. **Checksums** : aucune recalcul nécessaire (86/86 OK) ; rappeler la règle existante (building.md §APKBUILD) car non violée ici.
6. **Collision 1.4-r0** : si les deux dépôts (racine + edge) peuvent être activés ensemble, bump de pkgver/pkgrel pour distinguer les contenus (ou n'activer qu'un dépôt à la fois).

## 9. Artefacts

- `comparison.md` — tableau comparatif complet avec drapeaux.
- `apkindex-parsed.txt` / `root-apkindex-parsed.txt` — parse brut des deux index.
- `logs/` — APKINDEX.tar.gz (edge), APKINDEX.raw.txt, root-APKINDEX.tar.gz/.txt, verify_checksums.py, EXP-checksums.txt, EXP-gitlog-safecor.txt.
- `objective.md`, `plan.md`, `hypotheses.md`, `commands.md`, `findings.md` — suivi de l'investigation.
