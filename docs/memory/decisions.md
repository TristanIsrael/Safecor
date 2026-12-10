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
