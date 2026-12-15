"""Response payload factory.

Builds JSON response payloads for the Safecor MQTT protocol.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

from . import BenchmarkId, ComponentState, Topology


class ResponseFactory:
    """This class helps generating commands for API reponses."""

    @staticmethod
    def create_response_disks_list(disks_list: list = None) -> dict:
        if disks_list is None:
            disks_list = []
        payload = {"disks": disks_list}
        return payload

    @staticmethod
    def create_response_list_files(disk: str, files: list = None) -> dict:
        if files is None:
            files = []
        payload = {"disk": disk, "files": files}
        return payload

    @staticmethod
    def create_reponse_benchmark_inputs(duree: int, iterations: int) -> dict:
        payload = {
            "id": BenchmarkId.INPUTS,
            "duration": duree,
            "iterations": iterations,
        }
        return payload

    @staticmethod
    def create_reponse_benchmark_fichiers_demarre() -> dict:
        payload = {"id": BenchmarkId.FILES, "state": "started"}
        return payload

    @staticmethod
    def create_reponse_benchmark_fichiers_termine(metrics: list) -> dict:
        payload = {"id": BenchmarkId.FILES, "estatetat": "finished", "metrics": metrics}
        return payload

    @staticmethod
    def create_reponse_benchmark_fichiers_erreur(erreur: str) -> dict:
        payload = {"id": BenchmarkId.FILES, "state": "error", "message": erreur}
        return payload

    @staticmethod
    def create_response_file_fingerprint(
        filepath: str, disk: str, fingerprint: str
    ) -> dict:
        payload = {"filepath": filepath, "disk": disk, "fingerprint": fingerprint}
        return payload

    @staticmethod
    def create_response_create_file(
        filepath: str, disk: str, fingerprint: str, success: bool
    ) -> dict:
        payload = {
            "filepath": filepath,
            "disk": disk,
            "fingerprint": fingerprint,
            "success": success,
        }
        return payload

    @staticmethod
    def create_entry_component_state(
        component_id: str,
        component_label: str,
        domain_name: str,
        state: ComponentState,
        component_type="core",
    ) -> dict:
        return {
            "id": component_id,
            "domain_name": domain_name,
            "label": component_label,
            "type": component_type,
            "state": state.value,
        }

    @staticmethod
    def create_response_component_state(components: list[dict]) -> dict:
        payload = {"components": components}

        return payload

    @staticmethod
    def create_response_copy_file(
        filepath: str, disk: str, success: bool, fingerprint: str
    ) -> dict:
        payload = {
            "filepath": filepath,
            "status": "ok" if success else "error",
            "fingerprint": fingerprint,
        }
        return payload

    @staticmethod
    def create_response_shutdown(accepted: bool) -> dict:
        payload = {"state": "accepted" if accepted else "refused", "reason": ""}

        return payload

    @staticmethod
    def create_response_restart_domain(
        domain_name: str, accepted: bool, reason: str
    ) -> dict:
        payload = {
            "domain_name": domain_name,
            "state": "accepted" if accepted else "refused",
            "reason": reason,
        }

        return payload

    @staticmethod
    def create_response_ping(ping_id, source_name, data, sent_at) -> dict:
        return {"id": ping_id, "source": source_name, "data": data, "sent_at": sent_at}

    @staticmethod
    def create_response_languages_list(languages: list) -> dict:
        return {"languages": languages}

    @staticmethod
    def create_response_language_default(language: str) -> dict:
        return {"language": language}

    @staticmethod
    def create_response_get_setting(key: str, value) -> dict:
        return {"key": key, "value": value}

    @staticmethod
    def create_response_set_setting(key: str, value) -> dict:
        return {"key": key, "value": value}

    @staticmethod
    def create_response_switch_gui(accepted: bool, reason: str) -> dict:
        return {"state": "accepted" if accepted else "refused", "reason": reason}

    @staticmethod
    def create_my_config(topology: Topology, domain_name: str = "") -> dict:
        """Serializes the topology for the my_config response.

        If domain_name is provided, only that domain's entry is included.
        Additionally, a ``direct_mount_domains`` list contains the names of all
        domains that have direct_mount enabled (needed by sys-usb).
        """
        domains = []
        direct_mount_domains = []
        for d in topology.domains:
            if d.direct_mount:
                direct_mount_domains.append(d.name)
            if domain_name and d.name != domain_name:
                continue
            domains.append(
                {
                    "name": d.name,
                    "domain_type": d.domain_type.value,
                    "direct_mount": d.direct_mount,
                }
            )
        return {
            "product_name": topology.product_name,
            "use_usb": topology.use_usb,
            "repository_disabled": topology.repository_disabled,
            "domains": domains,
            "direct_mount_domains": direct_mount_domains,
            "screen": {
                "width": topology.screen.width,
                "height": topology.screen.height,
                "rotation": topology.screen.rotation,
                "enabled": topology.screen.enabled,
                "default_focus": topology.screen.default_focus,
            },
            "languages": topology.languages,
            "default_language": topology.default_language,
            "pci_blacklist": topology.pci.blacklist,
        }

    @staticmethod
    def create_response_repository_path(path: str) -> dict:
        return {"path": path}
