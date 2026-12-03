"""Domain restart monitor (DomU side).

Watches the ``system/workflow/restart_domain`` request on the local bus and
restarts the domain when a **non-forced** restart request targets it
(issue #278).

Contract:

- Every domain is restartable on demand. A non-forced request (the default)
  is mirrored by the bus to every domain's local broker; the target domain
  answers the requester with ``accepted`` and then reboots itself. This
  monitor is that watcher for every Domain (``sys-usb`` and the business
  Domains alike).
- A forced request (``forced=True``) is handled by Dom0 (``xl reboot``);
  the monitor ignores it, otherwise its own reboot would race with Dom0's.
- The monitor is a standalone process (the ``restart-monitor`` openrc
  service deployed by ``safecor-domu-base``), so the self-restart works even
  when the product application is dead or hung.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import signal
import subprocess
import time

from . import (
    Logger,
    MqttClient,
    MqttFactory,
    MqttHelper,
    ResponseFactory,
    System,
    Topics,
)

# The monitor runs as the svc-restart-monitor user: the reboot needs doas
# (see the doas configuration shipped by safecor-domu-base).
REBOOT_COMMAND = ["/usr/bin/doas", "/sbin/reboot"]

# The response is published at QoS 0 (asynchronous network loop). The reboot
# tears the bus down, so the monitor waits a grace period for the response
# to reach the broker before rebooting — same pattern as the Dom0 shutdown
# handler (which waits before the poweroff so the clients can acknowledge).
RESPONSE_GRACE_SECONDS = 2


class RestartMonitor:
    """Restarts the domain on a non-forced ``restart_domain`` request.

    The monitor subscribes to ``system/workflow/restart_domain/request`` on
    the local broker. The request is mirrored by the bus to every domain,
    so the monitor only acts when the request targets its own domain
    (matched by name) and is not forced.

    Example of usage (the ``restart-monitor`` service launcher)::

        from safecor import RestartMonitor

        RestartMonitor().run()
    """

    def __init__(self, reboot_command: list | None = None):
        """Creates the monitor.

        Args:
            reboot_command (list, optional): The command that reboots the
                domain. Defaults to ``doas /sbin/reboot``; injectable for
                testing.
        """
        self.__mqtt_client: MqttClient | None = None
        self.__running = False
        self.__reboot_command = (
            list(reboot_command) if reboot_command is not None else list(REBOOT_COMMAND)
        )

    def run(self):
        """Entry point for running as a standalone process.

        Connects to the local broker and keeps the process alive until a
        termination signal is received (the openrc ``stop`` action sends
        SIGTERM).
        """
        signal.signal(signal.SIGTERM, self.__handle_signal)
        signal.signal(signal.SIGINT, self.__handle_signal)

        self.__mqtt_client = MqttFactory.create_mqtt_client_domu("restart-monitor")
        self.__mqtt_client.on_connected = self.__on_mqtt_connected
        self.__mqtt_client.on_message = self.__on_mqtt_message

        self.__running = True
        self.__mqtt_client.start()

        while self.__running:
            time.sleep(1)

    def stop(self):
        """Stops the monitor and disconnects from the broker."""
        self.__running = False
        if self.__mqtt_client is not None:
            self.__mqtt_client.stop()

    ####
    # MQTT events
    #
    def __on_mqtt_connected(self):
        Logger().setup("Restart monitor", self.__mqtt_client)
        Logger().info("Restart monitor started")

        self.__mqtt_client.subscribe(f"{Topics.RESTART_DOMAIN}/request")

    def __on_mqtt_message(self, topic: str, payload: dict):
        if topic == f"{Topics.RESTART_DOMAIN}/request":
            self.__handle_restart(payload)

    ####
    # Restart handling
    #
    def __handle_restart(self, payload: dict):
        """Handles a restart request mirrored on the local bus.

        The monitor only acts when the request targets this domain and is
        not forced:

        - another domain's name → ignored (the request is mirrored to
          every domain of the system);
        - ``forced=True`` → ignored: Dom0 owns the forced restart
          (``xl reboot``), a self-reboot would race with it;
        - this domain, non-forced → the monitor is the provider of the
          restart: it answers the requester with ``accepted`` first, then
          reboots the domain.
        """
        if not MqttHelper.check_payload(payload, ["domain_name"]):
            Logger().error(
                f"The command {Topics.RESTART_DOMAIN} misses argument(s)",
                "restart-monitor",
            )
            return

        domain_name = payload.get("domain_name", "")
        forced = payload.get("forced", False)

        if domain_name != System.domain_name():
            return
        if forced:
            return

        # Answer before the reboot: the response is the requester's
        # acknowledgment that the self-restart is under way.
        response = ResponseFactory.create_response_restart_domain(domain_name, True, "")
        self.__mqtt_client.publish(f"{Topics.RESTART_DOMAIN}/response", response)

        # Let the response reach the broker (QoS 0, asynchronous network
        # loop) before the reboot tears the bus down.
        time.sleep(RESPONSE_GRACE_SECONDS)

        Logger().warn(f"Self-restart requested, rebooting the domain {domain_name}")
        subprocess.run(self.__reboot_command, check=False)

    def __handle_signal(self, signum, frame):
        Logger().info("Termination signal received, stopping the restart monitor")
        self.stop()
