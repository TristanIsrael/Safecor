"""MQTT topic definitions.

Defines all MQTT topics used by the Safecor protocol.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import re

# Character set accepted in a component id used as a topic segment.
_COMPONENT_ID_RE = re.compile(r"[a-z0-9_-]+")


class Topics:
    """This class defines MQTT topics for the API"""

    # Groups
    SYSTEM = "system"
    DISKS = f"{SYSTEM}/disks"
    MISC = f"{SYSTEM}/misc"
    EVENTS = f"{SYSTEM}/events"
    DISCOVER = f"{SYSTEM}/discover"
    WORKFLOW = f"{SYSTEM}/workflow"
    ENERGY = f"{SYSTEM}/energy"
    SYS_USB = f"{SYSTEM}/sys-usb"
    SETTINGS = f"{SYSTEM}/settings"
    GUI = f"{SYSTEM}/gui"
    TOPOLOGY = f"{SYSTEM}/topology"
    DIRECT_MOUNT = f"{SYSTEM}/direct-mount"
    COMPONENTS = f"{SYSTEM}/components"

    DEBUGGING = f"{SYSTEM}/debugging"

    # Disks and files management
    LIST_DISKS = f"{DISKS}/list_disks"
    LIST_FILES = f"{DISKS}/list_files"
    READ_FILE = f"{DISKS}/read_file"
    COPY_FILE = f"{DISKS}/copy_file"
    DELETE_FILE = f"{DISKS}/delete_file"
    FILE_FINGERPRINT = f"{DISKS}/file_fingerprint"
    CREATE_FILE = f"{DISKS}/create_file"
    NEW_FILE = f"{DISKS}/new_file"
    DISK_STATE = f"{DISKS}/state"
    MOUNT_FILE = f"{DISKS}/mount_file"
    UNMOUNT = f"{DISKS}/unmount"
    DELETED_FILE = f"{DISKS}/deleted_file"
    REPOSITORY_PATH = f"{DISKS}/repository_path"

    # Workflow management
    SHUTDOWN = f"{WORKFLOW}/shutdown"
    RESTART_DOMAIN = f"{WORKFLOW}/restart_domain"
    GUI_READY = f"{WORKFLOW}/gui_ready"

    # Miscellaneous
    DISCOVER_COMPONENTS = f"{DISCOVER}/components"
    KEEPALIVE = f"{MISC}/ping"
    ENERGY_STATE = f"{ENERGY}/state"
    SYSTEM_INFO = f"{SYSTEM}/info"
    BENCHMARK = f"{MISC}/benchmark"
    SYS_USB_CLEAR_QUEUES = f"{SYS_USB}/clear-queues"
    DIRECT_MOUNT_STATE = f"{DIRECT_MOUNT}/state"

    # Logging
    ERROR = f"{EVENTS}/error"
    WARNING = f"{EVENTS}/warning"
    INFO = f"{EVENTS}/info"
    DEBUG = f"{EVENTS}/debug"
    SET_LOG_LEVEL = f"{EVENTS}/set_loglevel"
    SAVE_LOG = f"{EVENTS}/save_log"

    # Debugging
    PING = f"{DEBUGGING}/ping"

    # Settings
    SETTING_CHANGED = f"{SETTINGS}/changed"
    LANGUAGES = f"{SETTINGS}/languages"
    LIST_LANGUAGES = f"{LANGUAGES}/list"
    DEFAULT_LANGUAGE = f"{LANGUAGES}/default"
    CURRENT_LANGUAGE = f"{LANGUAGES}/current"
    SET_LANGUAGE = f"{LANGUAGES}/set"

    # GUI
    SWITCH_GUI = f"{GUI}/switch"

    # Topology
    MY_CONFIG = f"{TOPOLOGY}/my_config"

    @staticmethod
    def component_state_topic(component_id: str) -> str:
        """Return the retained per-component state topic for a component id.

        The topic segment is the component id lowercased, e.g. ``"ClamAV"``
        maps to ``"system/components/clamav/state"``. Each component owns
        one retained slot holding its latest state payload, so consumers
        subscribed to this topic receive the current state immediately on
        subscription, even if the component published before the consumer
        started.

        Args:
            component_id(str): The component identifier as used in the
                ``"id"`` field of component state payloads.

        Returns:
            str: The retained state topic for the given component id.

        Raises:
            ValueError: If the id (lowercased) contains characters outside
                ``[a-z0-9_-]+``: topic segments cannot hold the wildcards
                (``+``, ``#``) or the hierarchy separator (``/``), and an
                invalid id is a programming error rather than runtime data,
                so this fails fast. Note that two ids differing only by case
                (``"ClamAV"`` vs ``"clamav"``) map to the same topic.
        """
        lower = component_id.lower()
        if not _COMPONENT_ID_RE.fullmatch(lower):
            raise ValueError(
                f"Invalid component id for a topic segment: {component_id!r} "
                "(allowed after lowercasing: [a-z0-9_-]+)"
            )
        return f"{Topics.COMPONENTS}/{lower}/state"
