# Brief run 25 §3 — sys-usb restart (F24-1) + WRL watch

## Context
- Saphir 192.168.1.131, Xen 4.21.3, safecor-lib 2.0-r4 (D1 fix cc1671a). Dom0 root via `sudo -n`.
- Credentials: `. ~/.config/safecor-test/saphir.env && export SSHPASS="$SAPHIR_PASS"`, then `sshpass -e ssh -tt user@192.168.1.131 ...`.
- domids (avant le restart): sys-usb=1, saphir-gui=2, saphir-av-clamav=5, saphir-av-eset=6. Horloge guest = Dom0 - 16 min.
- État résiduel ATTENDU (clôture H1): boucle de re-attach userspace sur dom5/dom6 (EBADF(9) → « connection is dead: EINVAL(22) » → « suspending the monitor for 30s ») pendant que le plan de données sshfs reste sain. La citer dans l'état pré, ne pas la corriger.
- Rapport H1 (local, lecture seule) : `.opencode/investigations/h1-xenstore-storm/report.md`.

## Mission (feuille §3, docs/plans/test-channels-migration/run-25.md)
Relancer sys-usb une fois via l'API, non-forced (même patron que la commande forçée de `.opencode/memory/tester/results/run-25.md` L1608 mais SANS `forced=True`, tag mqtt `s3`). Sous r4, la course de remontage anticipé (F24-1) doit se guérir :
1. Sur les deux DomU business : `ls /media/usb` OK sous 20 s après le restart ; sshfs pid change ; cmdline du worker montre le NOUVEAU domid sys-usb (`-m client <new>`).
2. Côté sys-usb : disque auto-mounté ; exactement un socat par canal ; pas de listeners dupliqués.
3. Pas de stale-ring hang sur aucune des deux DomU.

## Protocole
- t-2 min, baseline : `sudo -n xl list` ; pids sshfs dom5/dom6 + cmdline des workers ; `sudo -n grep -a 'write lock\|affected' /var/log/messages | tail -20`.
- t0 : noter `date -u` juste avant la commande de restart ; exécuter le restart non-forced ; noter le nouveau domid dès qu'il apparaît dans `xl list`.
- t0..t0+120 s : sur Dom0, en arrière-plan : `timeout 150 tail -n0 -f /var/log/messages > /tmp/wrl-s3.log 2>&1 &` (redirection locale du shell local bloquée — la redirection distante est OK). Toutes les 2 s sur chaque DomU : `timeout 5 ls /media/usb` (noter 1er OK + délai), pid sshfs, cmdline du worker.
- Après : contrôle côté sys-usb (mount disque, nb de socats pas canal, pas de listeners dupliqués — commandes dans ta mémoire run-25).
- Console (uniquement si nécessaire), une à la fois, pkill sshpass avant : `( sleep 6; printf 'root\n'; sleep 6; printf 'CMD\n'; sleep 8; printf 'exit\n'; sleep 3 ) | sshpass -e ssh -tt user@192.168.1.131 "sudo -n timeout 40 xl console <name>"`.
- Fallback : si un DomU business hang (console : input écho, pas d'output) ou si une nouvelle ligne WRL « affected » apparaît sur un dom business : capturer d'abord verbatim (fenêtre console, lignes WRL ±5, lignes /var/log/safecor), puis restart FORCÉ d'API de ce DomU (patron L1608 avec `forced=True`).
- Q-OPEN-1 (opportuniste seulement) : si une storm réapparaît, capturer les lignes « affected » avec contexte complet + timestamps dans le fichier de résultats ; ne pas tenter d'analyse de source.

## Livrables
- Section nouvelle (§15 ou prochain numéro libre) append-only à `.opencode/memory/tester/results/run-25.md` : observations horodatées, citations verbatim, timeline WRL, verdict items 1-3, déviations.
- Rapport chat : statut, verdict (OK/PARTIAL/KO) par item, preuves verbatim, events storm/hang. Court.

## Règles
- Pas de changement de code, pas de manipulation manuelle de XenStore, pas de kill de domaine sauf le restart mandaté + le fallback. Pas de commit/push. Fichier de résultats append-only. Noms de fichiers en minuscules. Ne pas éditer la feuille run-25.md.
