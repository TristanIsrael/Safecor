"""Run 26 — forced API restart of saphir-av-clamav (stuck DomU recovery, run-24 pattern)."""

import time

from safecor import Api, MqttFactory

api = Api()
api.start(MqttFactory.create_mqtt_client_dom0("id"), domain_identifier="Dom0")
api.restart_domain("saphir-av-clamav", forced=True)
print("RESTART_REQUESTED", flush=True)
time.sleep(3)
api.stop()
print("DONE", flush=True)
