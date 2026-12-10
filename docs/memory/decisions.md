# Validated Decisions

Decisions and process conventions validated by the project maintainer, with
context, alternatives and evidence. Stored here (not in `solutions.md`, which
is for experimentally derived solutions).

## Hardware test runs — pre-provided environment convention

**Date**: 2026-12-07  
**Source**: direct user instruction (coordinator session), validated by the project maintainer.

**Convention**: For every hardware test run on the Saphir appliance, the user
provides the appliance **already installed (Saphir) and cold-rebooted** before
the run starts. The tester performs **no Saphir installation and no system
configuration** before a run, unless the run sheet explicitly requires it (e.g.
deployment of newly built test packages that the provided state does not yet
include). The run-specific reboot state required by the sheet (e.g. run 25:
debug mode, USB disk connected before boot) is prepared by the user as part of
providing the environment. If a run sheet contains specific contrary
instructions, the sheet wins.

**Verbatim user instruction (French, 2026-12-07)**:
> « Quand tu reprendras les tests l'environnement sera déjà installé et
> redémarré à froid, il ne sera pas nécessaire de faire de configuration ou
> d'installation sur le système. Ce sera le cas à chaque run de test, sauf
> indication contraire. »

**Scope**: all future hardware test runs on the Saphir appliance.  
**Alternatives considered**: none (user instruction, not an engineering trade-off).  
**Evidence**: direct user statement in the coordinator session, 2026-12-07.
This is a decision/convention, not an experimentally derived fact.

## Hardware test runs — recovery of a stuck DomU is via forced API restart only

**Date**: 2026-12-10  
**Source**: run-24 notes, re-verified in run 26 (Saphir, Xen 4.21.3).

**Convention**: A stuck DomU (e.g. stale-mount D-state read deadlock, F23-2 /
#280) is recovered **only** by a *forced* API restart:
`restart_domain("<name>", forced=True)`. A non-forced restart does not clear
the stuck state.

**Verified procedure (run 26, 2026-12-10)**: deploy `/tmp/forced-restart-<name>.py`
(base64+tee) → `sudo -n python3` (root required: `/tmp/mqtt-dom0.sock` is
`mosquitto:mosquitto` `srwxrwx---`, `admin` not in the group). Script:
`Api().start(MqttFactory.create_mqtt_client_dom0("id"),
domain_identifier="Dom0")` + `restart_domain("<name>", forced=True)`. Result:
new domid, fresh boot, new sshfs (S-state), no D-state head, mount readable.
WRL +1 one-shot burst (expected).

**Scope**: all future hardware test runs on the Saphir appliance.  
**Evidence**: run-24 notes; re-verified in run 26 §7 (forced restart of the
stuck clamav DomU, 2026-12-10).
