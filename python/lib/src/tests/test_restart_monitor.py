import unittest
import unittest.mock as mock

import safecor._restart_monitor as _restart
from safecor import RestartMonitor, Topics


class TestRestartMonitor(unittest.TestCase):
    def setUp(self):
        self._patchers = [
            mock.patch.object(_restart, "Logger", mock.MagicMock()),
            mock.patch.object(_restart, "System", mock.MagicMock()),
            mock.patch.object(_restart, "MqttFactory", mock.MagicMock()),
            mock.patch.object(_restart, "subprocess", mock.MagicMock()),
            mock.patch.object(_restart, "time", mock.MagicMock()),
            mock.patch.object(_restart, "signal", mock.MagicMock()),
        ]
        for p in self._patchers:
            p.start()
        self.addCleanup(self._stop_all)

        _restart.System.domain_name.return_value = "my-domain"
        self.mqtt = mock.MagicMock()
        _restart.MqttFactory.create_mqtt_client_domu.return_value = self.mqtt

        self.reboot = ["reboot-test"]
        self.monitor = RestartMonitor(reboot_command=self.reboot)
        # Wire the client the same way run() does (bypass the blocking loop)
        self.monitor._RestartMonitor__mqtt_client = self.mqtt

    def _stop_all(self):
        for p in self._patchers:
            p.stop()

    def _handle(self, payload):
        self.monitor._RestartMonitor__handle_restart(payload)

    # --- restart handling --------------------------------------------------

    def test_self_restart_publishes_accepted_then_reboots(self):
        self._handle({"domain_name": "my-domain", "forced": False})
        self.mqtt.publish.assert_called_once_with(
            f"{Topics.RESTART_DOMAIN}/response",
            {"domain_name": "my-domain", "state": "accepted", "reason": ""},
        )
        _restart.subprocess.run.assert_called_once_with(self.reboot, check=False)

    def test_ignores_other_domain(self):
        self._handle({"domain_name": "other-domain", "forced": False})
        self.mqtt.publish.assert_not_called()
        _restart.subprocess.run.assert_not_called()

    def test_ignores_forced_request(self):
        """forced=True is Dom0's path: a self-reboot would race with xl reboot."""
        self._handle({"domain_name": "my-domain", "forced": True})
        self.mqtt.publish.assert_not_called()
        _restart.subprocess.run.assert_not_called()

    def test_ignores_other_domain_even_forced(self):
        self._handle({"domain_name": "other-domain", "forced": True})
        self.mqtt.publish.assert_not_called()
        _restart.subprocess.run.assert_not_called()

    def test_missing_domain_name(self):
        self._handle({"forced": False})
        self.mqtt.publish.assert_not_called()
        _restart.subprocess.run.assert_not_called()
        _restart.Logger().error.assert_called_once()

    def test_default_reboot_command(self):
        monitor = RestartMonitor()
        monitor._RestartMonitor__mqtt_client = self.mqtt
        monitor._RestartMonitor__handle_restart(
            {"domain_name": "my-domain", "forced": False}
        )
        _restart.subprocess.run.assert_called_once_with(
            _restart.REBOOT_COMMAND, check=False
        )

    def test_response_published_before_reboot(self):
        """The response must leave before the reboot tears the bus down."""
        order = []

        def publish_side_effect(topic, payload):
            order.append("publish")

        def sleep_side_effect(seconds):
            order.append("sleep")

        def run_side_effect(cmd, check=False):
            order.append("reboot")

        self.mqtt.publish.side_effect = publish_side_effect
        _restart.time.sleep.side_effect = sleep_side_effect
        _restart.subprocess.run.side_effect = run_side_effect

        self._handle({"domain_name": "my-domain", "forced": False})
        self.assertEqual(order, ["publish", "sleep", "reboot"])

    # --- message dispatch --------------------------------------------------

    def test_on_message_dispatches_restart_request(self):
        with mock.patch.object(
            self.monitor, "_RestartMonitor__handle_restart"
        ) as handle:
            self.monitor._RestartMonitor__on_mqtt_message(
                f"{Topics.RESTART_DOMAIN}/request",
                {"domain_name": "my-domain"},
            )
        handle.assert_called_once_with({"domain_name": "my-domain"})

    def test_on_message_ignores_other_topics(self):
        with mock.patch.object(
            self.monitor, "_RestartMonitor__handle_restart"
        ) as handle:
            self.monitor._RestartMonitor__on_mqtt_message(
                f"{Topics.PING}/request", {"id": 1}
            )
        handle.assert_not_called()

    # --- lifecycle ---------------------------------------------------------

    def test_on_connected_subscribes_and_sets_up_logger(self):
        self.monitor._RestartMonitor__on_mqtt_connected()
        _restart.Logger().setup.assert_called_once_with("Restart monitor", self.mqtt)
        self.mqtt.subscribe.assert_called_once_with(f"{Topics.RESTART_DOMAIN}/request")

    def test_run_starts_client_and_blocks_until_stop(self):
        def sleep_side_effect(seconds):
            self.monitor.stop()  # break the loop after the first tick

        _restart.time.sleep.side_effect = sleep_side_effect

        self.monitor.run()

        _restart.MqttFactory.create_mqtt_client_domu.assert_called_once_with(
            "restart-monitor"
        )
        self.mqtt.start.assert_called_once()
        self.mqtt.stop.assert_called_once()
        _restart.signal.signal.assert_any_call(_restart.signal.SIGTERM, mock.ANY)
        _restart.signal.signal.assert_any_call(_restart.signal.SIGINT, mock.ANY)

    def test_stop_disconnects(self):
        self.monitor.stop()
        self.mqtt.stop.assert_called_once()

    def test_signal_handler_stops(self):
        self.monitor._RestartMonitor__handle_signal(_restart.signal.SIGTERM, None)
        self.mqtt.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
