"""Entry point for the sys-usb Domain controller: manages USB storage passthrough and MQTT notifications.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import signal
import threading

from safecor import MqttFactory, SysUsbController

if __name__ == "__main__":
    mqtt_client = MqttFactory.create_mqtt_client_domu("sys-usb")

    lock = threading.Event()

    c = SysUsbController(mqtt_client)
    c.start()

    def _on_sigterm(signum, frame):
        """SIGTERM handler (initd graceful stop).

        stop() publishes the components OFF state on their retained topics
        (so consumers never see a stale READY after a restart) and stops the
        direct-mount SFTP channels; releasing the lock lets the main thread
        return so the process exits cleanly (the MQTT network loop thread is
        a daemon thread).
        """
        c.stop()
        lock.set()

    signal.signal(signal.SIGTERM, _on_sigterm)

    lock.wait()
