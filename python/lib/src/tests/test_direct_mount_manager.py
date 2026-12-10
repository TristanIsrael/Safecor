"""Unit tests for the event-driven DirectMountManager.

The manager reacts to the bus events instead of polling (NFR-3): the
``safecor_direct_mount`` component state triggers the mount (READY) or the
unmount (OFF), and the one-shot my_config query determines the mount mode.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import os
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from safecor import (
    ComponentsHelper,
    ComponentState,
    Constants,
    DirectMountManager,
    MountMode,
    Topics,
)
from safecor import _direct_mount_manager as dmm
from safecor import _xenstore as xs_mod

DOMAIN = "app1"


def components_payload(state: ComponentState) -> dict:
    """A discover_components response with the direct mount component."""
    return {
        "domains": [],
        "components": [
            {
                "id": Constants.SAFECOR_DIRECT_MOUNT,
                "desc": "Direct USB mount (SFTP channels)",
                "domain": "sys-usb",
                "state": state.value,
                "type": "core",
            }
        ],
    }


class DirectMountManagerBase(unittest.TestCase):
    def setUp(self):
        # ComponentsHelper keeps its list at class level: clear it so the
        # tests do not see each other's components.
        ComponentsHelper().clear()

        # The Api (a singleton with class-level callback lists) is mocked:
        # the manager under test never touches a real MQTT client.
        self._api_patcher = patch.object(dmm, "Api")
        self._api_patcher.start()
        self.manager = DirectMountManager()
        self.api = self.manager._DirectMountManager__api

    def tearDown(self):
        self._api_patcher.stop()

    def _state(self, state: ComponentState) -> None:
        self.manager._DirectMountManager__component_state = state


class TestDirectMountManagerBasics(DirectMountManagerBase):
    def test_get_mount_point(self):
        self.assertEqual(self.manager.get_mount_point(), Constants.USB_MOUNT_POINT)

    def test_is_mounted_initially_false(self):
        self.assertFalse(self.manager.is_mounted())

    def test_initial_states(self):
        self.assertIsNone(self.manager._DirectMountManager__mount_mode)
        self.assertEqual(
            self.manager._DirectMountManager__component_state,
            ComponentState.UNKNOWN,
        )
        self.assertFalse(self.manager._DirectMountManager__disabled)
        self.assertFalse(self.manager._DirectMountManager__running)


class TestParseMountMode(DirectMountManagerBase):
    def _parse(self, payload: dict):
        return self.manager._DirectMountManager__parse_mount_mode(payload)

    @patch("safecor._direct_mount_manager.System")
    def test_ro(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        payload = {"domains": [{"name": DOMAIN, "direct_mount": {"mode": "ro"}}]}
        self.assertEqual(self._parse(payload), MountMode.RO)

    @patch("safecor._direct_mount_manager.System")
    def test_rw(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        payload = {"domains": [{"name": DOMAIN, "direct_mount": {"mode": "rw"}}]}
        self.assertEqual(self._parse(payload), MountMode.RW)

    @patch("safecor._direct_mount_manager.System")
    def test_invalid_mode_defaults_to_rw(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        payload = {"domains": [{"name": DOMAIN, "direct_mount": {"mode": "weird"}}]}
        self.assertEqual(self._parse(payload), MountMode.RW)

    @patch("safecor._direct_mount_manager.System")
    def test_dict_without_mode_defaults_to_rw(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        # A truthy dict without a "mode" key defaults to RW.
        payload = {"domains": [{"name": DOMAIN, "direct_mount": {"other": "x"}}]}
        self.assertEqual(self._parse(payload), MountMode.RW)

    @patch("safecor._direct_mount_manager.System")
    def test_empty_dict_is_disabled(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        # A falsy direct_mount (an empty dict) is "not enabled".
        payload = {"domains": [{"name": DOMAIN, "direct_mount": {}}]}
        self.assertIs(self._parse(payload), False)

    @patch("safecor._direct_mount_manager.System")
    def test_non_dict_truthy_defaults_to_rw(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        payload = {"domains": [{"name": DOMAIN, "direct_mount": True}]}
        self.assertEqual(self._parse(payload), MountMode.RW)

    @patch("safecor._direct_mount_manager.System")
    def test_falsy_is_disabled(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        payload = {"domains": [{"name": DOMAIN, "direct_mount": False}]}
        self.assertIs(self._parse(payload), False)

    @patch("safecor._direct_mount_manager.System")
    def test_domain_absent_is_none(self, mock_system):
        # A response for another domain: no definitive answer.
        mock_system.domain_name.return_value = DOMAIN
        payload = {"domains": [{"name": "other", "direct_mount": {"mode": "ro"}}]}
        self.assertIsNone(self._parse(payload))

    @patch("safecor._direct_mount_manager.System")
    def test_empty_payload_is_none(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        self.assertIsNone(self._parse({}))


class TestOnMyConfigResponse(DirectMountManagerBase):
    @patch("safecor._direct_mount_manager.System")
    def test_own_domain_sets_mode(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        self.manager._DirectMountManager__on_my_config_response(
            {"domains": [{"name": DOMAIN, "direct_mount": {"mode": "ro"}}]}
        )
        self.assertEqual(self.manager._DirectMountManager__mount_mode, MountMode.RO)
        self.assertFalse(self.manager._DirectMountManager__disabled)
        self.assertTrue(self.manager._DirectMountManager__my_config_event.is_set())
        self.assertTrue(self.manager._DirectMountManager__work_event.is_set())

    @patch("safecor._direct_mount_manager.System")
    def test_own_domain_falsy_disables(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        self.manager._DirectMountManager__on_my_config_response(
            {"domains": [{"name": DOMAIN, "direct_mount": False}]}
        )
        self.assertIsNone(self.manager._DirectMountManager__mount_mode)
        self.assertTrue(self.manager._DirectMountManager__disabled)
        self.assertTrue(self.manager._DirectMountManager__my_config_event.is_set())
        self.assertTrue(self.manager._DirectMountManager__work_event.is_set())

    @patch("safecor._direct_mount_manager.System")
    def test_other_domain_is_ignored(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        self.manager._DirectMountManager__on_my_config_response(
            {"domains": [{"name": "other", "direct_mount": {"mode": "ro"}}]}
        )
        self.assertIsNone(self.manager._DirectMountManager__mount_mode)
        self.assertFalse(self.manager._DirectMountManager__disabled)
        self.assertFalse(self.manager._DirectMountManager__my_config_event.is_set())
        self.assertFalse(self.manager._DirectMountManager__work_event.is_set())


class TestOnComponentsResponse(DirectMountManagerBase):
    def _fire(self, state: ComponentState, requery: MagicMock) -> MagicMock:
        """Fires a components response with the requery mock installed."""
        self.manager._DirectMountManager__query_my_config = requery
        self.manager._DirectMountManager__on_components_response(
            components_payload(state)
        )
        return requery

    def test_state_update(self):
        self._fire(ComponentState.READY, MagicMock())
        self.assertEqual(
            self.manager._DirectMountManager__component_state, ComponentState.READY
        )
        self.assertTrue(self.manager._DirectMountManager__work_event.is_set())

    def test_unknown_component_is_unknown(self):
        self.manager._DirectMountManager__on_components_response(
            {"components": [{"id": "other", "state": "ready"}]}
        )
        self.assertEqual(
            self.manager._DirectMountManager__component_state, ComponentState.UNKNOWN
        )

    def test_ready_triggers_one_shot_requery(self):
        self._fire(ComponentState.READY, MagicMock()).assert_called_once()

    def test_no_requery_when_mode_known(self):
        self.manager._DirectMountManager__mount_mode = MountMode.RW
        self._fire(ComponentState.READY, MagicMock()).assert_not_called()

    def test_no_requery_when_disabled(self):
        self.manager._DirectMountManager__disabled = True
        self._fire(ComponentState.READY, MagicMock()).assert_not_called()

    def test_requery_is_one_shot(self):
        # READY -> OFF -> READY: the requery must not be issued twice.
        requery = MagicMock()
        self._fire(ComponentState.READY, requery)
        self._fire(ComponentState.OFF, requery)
        self._fire(ComponentState.READY, requery)
        requery.assert_called_once()

    def test_same_state_twice_no_requery(self):
        requery = MagicMock()
        self._fire(ComponentState.READY, requery)
        self._fire(ComponentState.READY, requery)
        requery.assert_called_once()


class TestDoWork(DirectMountManagerBase):
    def _setup(self, state, mode=None, running=True, mounted=False):
        m = self.manager
        m._DirectMountManager__running = running
        m._DirectMountManager__component_state = state
        m._DirectMountManager__mount_mode = mode
        m._DirectMountManager__mounted = mounted
        return m

    def test_not_running_does_nothing(self):
        m = self._setup(ComponentState.READY, mode=MountMode.RW, running=False)
        m._DirectMountManager__generate_vchan_script = MagicMock()
        m._DirectMountManager__mount = MagicMock()
        m._DirectMountManager__do_work()
        m._DirectMountManager__generate_vchan_script.assert_not_called()
        m._DirectMountManager__mount.assert_not_called()

    def test_disabled_stops(self):
        m = self._setup(ComponentState.READY, mode=MountMode.RW)
        m._DirectMountManager__disabled = True
        stop = MagicMock()
        m.stop = stop
        m._DirectMountManager__do_work()
        stop.assert_called_once()

    def test_off_unmounts_when_mounted(self):
        m = self._setup(ComponentState.OFF, mode=MountMode.RW, mounted=True)
        unmount = MagicMock()
        m._DirectMountManager__unmount_mount = unmount
        m._DirectMountManager__do_work()
        unmount.assert_called_once()

    def test_off_without_mount_does_nothing(self):
        m = self._setup(ComponentState.OFF, mode=MountMode.RW)
        unmount = MagicMock()
        m._DirectMountManager__unmount_mount = unmount
        m._DirectMountManager__do_work()
        unmount.assert_not_called()

    def test_ready_with_mode_mounts(self):
        m = self._setup(ComponentState.READY, mode=MountMode.RW)
        script = MagicMock(return_value=True)
        mount = MagicMock(return_value=True)
        watchdog = MagicMock()
        m._DirectMountManager__generate_vchan_script = script
        m._DirectMountManager__mount = mount
        m._DirectMountManager__start_watchdog = watchdog
        m._DirectMountManager__do_work()
        script.assert_called_once()
        mount.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)
        watchdog.assert_called_once()

    def test_ready_without_mode_does_not_mount(self):
        m = self._setup(ComponentState.READY, mode=None)
        mount = MagicMock()
        m._DirectMountManager__mount = mount
        m._DirectMountManager__do_work()
        mount.assert_not_called()
        self.assertFalse(m._DirectMountManager__mounted)

    def test_starting_does_not_mount(self):
        m = self._setup(ComponentState.STARTING, mode=MountMode.RW)
        mount = MagicMock()
        m._DirectMountManager__mount = mount
        m._DirectMountManager__do_work()
        mount.assert_not_called()

    def test_already_mounted_does_not_remount(self):
        m = self._setup(ComponentState.READY, mode=MountMode.RW, mounted=True)
        mount = MagicMock()
        m._DirectMountManager__mount = mount
        m._DirectMountManager__do_work()
        mount.assert_not_called()

    def test_mount_failure_stays_unmounted(self):
        m = self._setup(ComponentState.READY, mode=MountMode.RW)
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount = MagicMock(return_value=False)
        watchdog = MagicMock()
        m._DirectMountManager__start_watchdog = watchdog
        m._DirectMountManager__do_work()
        self.assertFalse(m._DirectMountManager__mounted)
        watchdog.assert_not_called()


class TestWatchdog(DirectMountManagerBase):
    def _setup(self, state, running=True, disabled=False, mounted=True):
        m = self.manager
        m._DirectMountManager__running = running
        m._DirectMountManager__disabled = disabled
        m._DirectMountManager__component_state = state
        m._DirectMountManager__mounted = mounted
        proc = MagicMock()
        m._DirectMountManager__sshfs_process = proc
        # The watchdog unmounts any residual mount before the remount
        # (issue #280); keep it from running fusermount for real.
        m._DirectMountManager__unmount = MagicMock()
        m._DirectMountManager__work_event.clear()
        return m, proc

    def test_remount_triggered_on_death(self):
        m, proc = self._setup(ComponentState.READY)
        m._DirectMountManager__watchdog()
        proc.wait.assert_called_once()
        m._DirectMountManager__unmount.assert_called_once()
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)
        self.assertTrue(m._DirectMountManager__work_event.is_set())

    def test_no_remount_when_off(self):
        m, proc = self._setup(ComponentState.OFF)
        m._DirectMountManager__watchdog()
        proc.wait.assert_called_once()
        m._DirectMountManager__unmount.assert_not_called()
        self.assertTrue(m._DirectMountManager__mounted)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_no_remount_when_disabled(self):
        m, proc = self._setup(ComponentState.READY, disabled=True)
        m._DirectMountManager__watchdog()
        m._DirectMountManager__unmount.assert_not_called()
        self.assertTrue(m._DirectMountManager__mounted)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_no_remount_when_stopped(self):
        m, proc = self._setup(ComponentState.READY, running=False)
        m._DirectMountManager__watchdog()
        m._DirectMountManager__unmount.assert_not_called()
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_no_process_is_noop(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__watchdog()
        self.assertFalse(m._DirectMountManager__work_event.is_set())


class TestSshfsOpts(DirectMountManagerBase):
    def _opts(self, mode):
        self.manager._DirectMountManager__mount_mode = mode
        return self.manager._DirectMountManager__sshfs_opts()

    def test_base_options(self):
        opts = self._opts(MountMode.RW)
        self.assertTrue(opts.startswith(f"ssh_command={dmm.VCHAN_SFTP_SCRIPT_PATH},"))
        for expected in (
            "noexec",
            "nosuid",
            "nodev",
            "default_permissions",
            "max_read=131072",
        ):
            self.assertIn(expected, opts.split(","))

    def test_no_reconnect_option(self):
        # Regression guard (issue #280): the in-process reconnect left
        # the in-flight FUSE requests stranded after a USB replug and
        # deadlocked the mount until a domain restart. Session losses
        # must funnel through the watchdog instead.
        self.assertNotIn("reconnect", self._opts(MountMode.RW).split(","))
        self.assertNotIn("reconnect", self._opts(MountMode.RO).split(","))

    def test_rw_has_no_ro(self):
        self.assertNotIn("ro", self._opts(MountMode.RW).split(","))

    def test_ro_appends_ro(self):
        opts = self._opts(MountMode.RO)
        self.assertEqual(opts.split(",")[-1], "ro")

    def test_unknown_mode_has_no_ro(self):
        self.assertNotIn("ro", self._opts(None).split(","))


class TestGenerateVchanScript(DirectMountManagerBase):
    def test_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = str(Path(tmp) / "vchan-sftp")
            with patch.object(dmm, "VCHAN_SFTP_SCRIPT_PATH", script):
                self.assertTrue(
                    self.manager._DirectMountManager__generate_vchan_script()
                )
            content = Path(script).read_text()
            # The peer domid is resolved at runtime (survives domid changes)
            self.assertIn("xenstore-read /local/domain/system/domids/sys-usb", content)
            # The vchan data lives in the shared xenstore namespace
            self.assertIn("/local/domain/system/vchan/$(hostname)/sftp", content)
            # The Dom0-private namespace must not be used
            self.assertNotIn("/local/domain/0", content)
            self.assertTrue(os.access(script, os.X_OK))

    def test_os_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A regular file where the parent directory should be
            blocker = Path(tmp) / "blocker"
            blocker.write_text("x")
            script = str(blocker / "vchan-sftp")
            with patch.object(dmm, "VCHAN_SFTP_SCRIPT_PATH", script):
                self.assertFalse(
                    self.manager._DirectMountManager__generate_vchan_script()
                )


class TestMount(DirectMountManagerBase):
    def test_success(self):
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        proc = MagicMock()
        proc.poll.return_value = None
        with (
            patch.object(dmm.subprocess, "Popen", return_value=proc) as popen,
            patch.object(dmm.time, "sleep"),
            patch.object(dmm.os, "makedirs"),
        ):
            self.assertTrue(m._DirectMountManager__mount())
        self.assertIs(m._DirectMountManager__sshfs_process, proc)
        args = popen.call_args.args[0]
        self.assertEqual(args[0], "sshfs")
        opts = args[args.index("-o") + 1]
        self.assertEqual(opts, m._DirectMountManager__sshfs_opts())
        self.assertEqual(args[-2], f"none:{Constants.USB_MOUNT_POINT}")
        self.assertEqual(args[-1], Constants.USB_MOUNT_POINT)

    def test_early_exit_fails(self):
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        proc = MagicMock()
        proc.poll.return_value = 1
        proc.returncode = 1
        with (
            patch.object(dmm.subprocess, "Popen", return_value=proc),
            patch.object(dmm.time, "sleep"),
            patch.object(dmm.os, "makedirs"),
        ):
            self.assertFalse(m._DirectMountManager__mount())
        self.assertIsNone(m._DirectMountManager__sshfs_process)

    def test_popen_error_fails(self):
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        with (
            patch.object(dmm.subprocess, "Popen", side_effect=FileNotFoundError),
            patch.object(dmm.os, "makedirs"),
        ):
            self.assertFalse(m._DirectMountManager__mount())
        self.assertIsNone(m._DirectMountManager__sshfs_process)

    def test_mount_point_error_fails(self):
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        with patch.object(dmm.os, "makedirs", side_effect=OSError("nope")):
            self.assertFalse(m._DirectMountManager__mount())
        self.assertIsNone(m._DirectMountManager__sshfs_process)


class TestUnmount(DirectMountManagerBase):
    def test_with_process(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        m._DirectMountManager__sshfs_process = proc
        with patch.object(dmm.subprocess, "run") as run:
            m._DirectMountManager__unmount_mount()
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once()
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m.is_mounted())
        self.assertEqual(run.call_args.args[0][0], "fusermount")

    def test_without_process(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        with patch.object(dmm.subprocess, "run") as run:
            m._DirectMountManager__unmount_mount()
        self.assertFalse(m.is_mounted())
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], "fusermount")

    def test_fusermount_fallback_to_umount(self):
        m = self.manager
        with patch.object(
            dmm.subprocess,
            "run",
            side_effect=[subprocess.SubprocessError(1, ["fusermount"]), MagicMock()],
        ) as run:
            m._DirectMountManager__unmount()
        self.assertEqual(run.call_args_list[0].args[0][0], "fusermount")
        self.assertEqual(run.call_args_list[1].args[0][0], "umount")


class TestStop(DirectMountManagerBase):
    def test_stop_unmounts_and_shuts_down(self):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        m._DirectMountManager__sshfs_process = proc
        with patch.object(dmm.subprocess, "run"):
            m.stop()
        self.assertFalse(m._DirectMountManager__running)
        self.assertFalse(m.is_mounted())
        proc.terminate.assert_called_once()
        self.api.stop.assert_called_once()
        self.assertTrue(m._DirectMountManager__work_event.is_set())

    def test_stop_api_failure_is_swallowed(self):
        m = self.manager
        self.api.stop.side_effect = RuntimeError("broker gone")
        with patch.object(dmm.subprocess, "run"):
            m.stop()  # must not raise

    def test_stop_when_not_mounted(self):
        m = self.manager
        with patch.object(dmm.subprocess, "run"):
            m.stop()
        self.assertFalse(m.is_mounted())


class TestOnMessageRouting(DirectMountManagerBase):
    @patch("safecor._direct_mount_manager.System")
    def test_routes_my_config_response(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        self.manager._DirectMountManager__on_message(
            f"{Topics.MY_CONFIG}/response",
            {"domains": [{"name": DOMAIN, "direct_mount": {"mode": "ro"}}]},
        )
        self.assertEqual(self.manager._DirectMountManager__mount_mode, MountMode.RO)

    def test_routes_components_response(self):
        self.manager._DirectMountManager__on_message(
            f"{Topics.DISCOVER_COMPONENTS}/response",
            components_payload(ComponentState.READY),
        )
        self.assertEqual(
            self.manager._DirectMountManager__component_state, ComponentState.READY
        )

    def test_ignores_other_topics(self):
        self.manager._DirectMountManager__on_message(
            f"{Topics.LIST_DISKS}/response", {"disks": []}
        )
        self.assertFalse(self.manager._DirectMountManager__work_event.is_set())
        self.assertEqual(
            self.manager._DirectMountManager__component_state, ComponentState.UNKNOWN
        )


class TestOnReadyAndQuery(DirectMountManagerBase):
    def test_on_ready_subscribes_and_queries(self):
        m = self.manager
        query = MagicMock()
        m._DirectMountManager__query_my_config = query
        m._DirectMountManager__on_ready()
        topics = [c.args[0] for c in self.api.subscribe.call_args_list]
        self.assertIn(f"{Topics.MY_CONFIG}/response", topics)
        self.assertIn(f"{Topics.DISCOVER_COMPONENTS}/response", topics)
        self.api.discover_components.assert_called_once()
        query.assert_called_once()

    def test_on_ready_skips_query_when_mode_known(self):
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        query = MagicMock()
        m._DirectMountManager__query_my_config = query
        m._DirectMountManager__on_ready()
        query.assert_not_called()

    @patch("safecor._direct_mount_manager.System")
    def test_on_ready_skips_query_when_disabled(self, mock_system):
        m = self.manager
        m._DirectMountManager__disabled = True
        query = MagicMock()
        m._DirectMountManager__query_my_config = query
        m._DirectMountManager__on_ready()
        query.assert_not_called()

    @patch("safecor._direct_mount_manager.System")
    def test_query_my_config_publishes_and_starts_watcher(self, mock_system):
        mock_system.domain_name.return_value = DOMAIN
        m = self.manager
        m._DirectMountManager__my_config_event.set()  # the query clears it
        started = threading.Event()
        m._DirectMountManager__watch_my_config = lambda: started.set()
        m._DirectMountManager__query_my_config()
        topic, payload = self.api.publish.call_args.args
        self.assertEqual(topic, f"{Topics.MY_CONFIG}/request")
        self.assertEqual(payload, {"domain_name": DOMAIN})
        self.assertFalse(m._DirectMountManager__my_config_event.is_set())
        self.assertTrue(started.wait(timeout=2))


####
# SFTP channel identity monitoring (issue #275)
#
MANGLE = "_DirectMountManager"


def _wait_until(condition, timeout=2.0):
    """Polls *condition* (10 ms period) until it is true or the timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


class TestChannelIdentityAction(unittest.TestCase):
    """channel_identity_action: the pure decision over an identity snapshot.

    The identity captured after a successful mount is
    (peer domid, ring ref, event channel); the snapshot is the current
    state of the channel node (the peer domid is the primary
    discriminator).
    """

    @staticmethod
    def _snapshot(domid=7, present=True, ring="ring1", event="evt1", parent=True):
        return {
            "domid": domid,
            "present": present,
            "ring": ring,
            "event": event,
            "parent_present": parent,
        }

    def test_no_identity_yet_is_same(self):
        # No reference identity captured yet: the live mount is the
        # reference, nothing can invalidate it.
        self.assertEqual(dmm.channel_identity_action(None, self._snapshot()), "same")

    def test_present_unchanged_is_same(self):
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), self._snapshot()), "same"
        )

    def test_domid_changed_is_kill(self):
        snapshot = self._snapshot(domid=8)
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), snapshot), "kill"
        )

    def test_ring_changed_is_kill(self):
        snapshot = self._snapshot(ring="ring2")
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), snapshot), "kill"
        )

    def test_event_changed_is_kill(self):
        snapshot = self._snapshot(event="evt2")
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), snapshot), "kill"
        )

    def test_absent_same_domid_is_wait(self):
        # Channel node absent with an unchanged domid: transient (a live
        # restart of the channel), the mount may keep working.
        snapshot = self._snapshot(present=False, ring=None, event=None)
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), snapshot), "wait"
        )

    def test_absent_domid_changed_is_kill(self):
        snapshot = self._snapshot(domid=8, present=False, ring=None, event=None)
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), snapshot), "kill"
        )

    def test_absent_unknown_domid_is_wait(self):
        # Domid cache unreadable (mid-restart): no definitive
        # discriminator, wait.
        snapshot = self._snapshot(domid=None, present=False, ring=None, event=None)
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), snapshot), "wait"
        )

    def test_present_unreadable_domid_is_same(self):
        # Node present, domid unreadable, ring/event unchanged: same.
        snapshot = self._snapshot(domid=None)
        self.assertEqual(
            dmm.channel_identity_action((7, "ring1", "evt1"), snapshot), "same"
        )


class TestKillSshfsSession(DirectMountManagerBase):
    """The kill path (issue #275 / #280): the whole sshfs session group
    goes down and the watchdog (blocked on the process) drives the
    remount."""

    def _armed_manager(self, proc):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__mounted = True
        return m

    def test_kills_whole_session_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = os.path.join(tmp, "child.pid")
            proc = subprocess.Popen(
                ["sh", "-c", f"sleep 30 & echo $! > {pidfile}; wait"],
                start_new_session=True,
            )
            try:
                self.assertTrue(_wait_until(lambda: os.path.exists(pidfile)))
                m = self._armed_manager(proc)
                with patch.object(dmm.subprocess, "run") as run_mock:
                    m._DirectMountManager__kill_sshfs_session("test kill")
                proc.wait(timeout=10)

                # The grandchild (sleep) is in the same session group: it
                # must be dead too (os.kill(pid, 0) raises when the pid is
                # gone; it may still be a zombie until it is reaped).
                child = int(Path(pidfile).read_text())
                self.assertTrue(
                    _wait_until(lambda: _pid_gone(child), timeout=5.0),
                    "the grandchild process survived the session group kill",
                )
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            m = self.manager
            self.assertIsNone(m._DirectMountManager__sshfs_process)
            self.assertFalse(m._DirectMountManager__mounted)
            self.assertTrue(run_mock.called)

    def test_kill_wakes_watchdog(self):
        proc = subprocess.Popen(["sh", "-c", "sleep 30 & wait"], start_new_session=True)
        try:
            m = self._armed_manager(proc)
            work_event = m._DirectMountManager__work_event
            work_event.clear()
            m._DirectMountManager__start_watchdog()
            with patch.object(dmm.subprocess, "run"):
                m._DirectMountManager__kill_sshfs_session("test kill")
            self.assertTrue(
                work_event.wait(timeout=10),
                "the watchdog did not wake after the session group kill",
            )
            self.assertFalse(m._DirectMountManager__mounted)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_sigkill_fallback_after_term_timeout(self):
        m = self.manager
        proc = MagicMock()
        proc.pid = 4242
        proc.wait.side_effect = [subprocess.TimeoutExpired("sshfs", 10), 0]
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__mounted = True
        with (
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.subprocess, "run"),
        ):
            m._DirectMountManager__kill_sshfs_session("test kill")
        signals = [call.args[1] for call in killpg.call_args_list]
        self.assertEqual(signals, [signal.SIGTERM, signal.SIGKILL])
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)

    def test_process_already_gone(self):
        m = self.manager
        proc = MagicMock()
        proc.pid = 99
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__mounted = True
        with (
            patch.object(dmm.os, "getpgid", side_effect=ProcessLookupError),
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.subprocess, "run"),
        ):
            m._DirectMountManager__kill_sshfs_session("test kill")
        killpg.assert_not_called()
        proc.wait.assert_not_called()
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)


####
# DISK_STATE health probe (issue #280)
#


class TestProbeMountPoint(unittest.TestCase):
    """The module-level health probe: an ``ls`` on the mount point.

    A healthy session answers the FUSE request, a dead one blocks until
    the timeout (a pending FUSE request) or fails (a severed transport).
    """

    def test_success_on_first_attempt(self):
        with patch.object(dmm.subprocess, "run") as run:
            run.return_value = MagicMock(returncode=0)
            self.assertTrue(dmm.probe_mount_point("/media/usb"))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ["ls", "/media/usb"])

    def test_success_after_failures(self):
        with patch.object(dmm.subprocess, "run") as run:
            run.side_effect = [
                MagicMock(returncode=1),
                subprocess.TimeoutExpired("ls", dmm.PROBE_TIMEOUT),
                MagicMock(returncode=0),
            ]
            self.assertTrue(dmm.probe_mount_point("/media/usb"))
        self.assertEqual(run.call_count, 3)

    def test_all_attempts_timeout(self):
        with patch.object(dmm.subprocess, "run") as run:
            run.side_effect = subprocess.TimeoutExpired("ls", dmm.PROBE_TIMEOUT)
            self.assertFalse(dmm.probe_mount_point("/media/usb"))
        self.assertEqual(run.call_count, dmm.PROBE_ATTEMPTS)

    def test_all_attempts_fail(self):
        with patch.object(dmm.subprocess, "run") as run:
            run.return_value = MagicMock(returncode=254)
            self.assertFalse(dmm.probe_mount_point("/media/usb"))
        self.assertEqual(run.call_count, dmm.PROBE_ATTEMPTS)

    def test_each_attempt_has_the_timeout(self):
        with patch.object(dmm.subprocess, "run") as run:
            run.return_value = MagicMock(returncode=254)
            dmm.probe_mount_point("/media/usb")
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["timeout"], dmm.PROBE_TIMEOUT)


class TestDiskStateCallback(DirectMountManagerBase):
    """DISK_STATE notifications: deduplication and queueing (NFR-1).

    The MQTT callback is fast (state updates only): the probe itself runs
    on the worker thread (a blocking subprocess call is not allowed on the
    MQTT thread).
    """

    def test_on_ready_subscribes_disk_state(self):
        m = self.manager
        m._DirectMountManager__query_my_config = MagicMock()
        m._DirectMountManager__on_ready()
        topics = [c.args[0] for c in self.api.subscribe.call_args_list]
        self.assertIn(Topics.DISK_STATE, topics)

    def test_connected_event_is_queued(self):
        m = self.manager
        m._DirectMountManager__on_disk_state({"disk": "sda1", "state": "connected"})
        self.assertEqual(
            m._DirectMountManager__pending_disk_events, [("sda1", "connected")]
        )
        self.assertEqual(m._DirectMountManager__disk_states, {"sda1": "connected"})
        self.assertTrue(m._DirectMountManager__work_event.is_set())

    def test_disconnected_event_is_queued(self):
        m = self.manager
        m._DirectMountManager__on_disk_state({"disk": "sda1", "state": "disconnected"})
        self.assertEqual(
            m._DirectMountManager__pending_disk_events, [("sda1", "disconnected")]
        )

    def test_duplicate_state_is_dropped(self):
        m = self.manager
        m._DirectMountManager__on_disk_state({"disk": "sda1", "state": "connected"})
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_disk_state({"disk": "sda1", "state": "connected"})
        self.assertEqual(
            m._DirectMountManager__pending_disk_events, [("sda1", "connected")]
        )
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_state_change_is_requeued(self):
        m = self.manager
        m._DirectMountManager__on_disk_state({"disk": "sda1", "state": "connected"})
        m._DirectMountManager__on_disk_state({"disk": "sda1", "state": "disconnected"})
        self.assertEqual(
            m._DirectMountManager__pending_disk_events,
            [("sda1", "connected"), ("sda1", "disconnected")],
        )
        self.assertEqual(m._DirectMountManager__disk_states, {"sda1": "disconnected"})

    def test_non_actionable_states_are_ignored(self):
        m = self.manager
        for state in ("mounted", "unmounted", "unknown", "weird"):
            m._DirectMountManager__on_disk_state({"disk": "sda1", "state": state})
        self.assertEqual(m._DirectMountManager__pending_disk_events, [])

    def test_missing_disk_is_ignored(self):
        m = self.manager
        m._DirectMountManager__on_disk_state({"state": "connected"})
        self.assertEqual(m._DirectMountManager__pending_disk_events, [])

    def test_non_string_disk_is_ignored(self):
        m = self.manager
        for disk in (123, ["sda1"], {"disk": "sda1"}, b"sda1", None):
            m._DirectMountManager__on_disk_state({"disk": disk, "state": "connected"})
        self.assertEqual(m._DirectMountManager__pending_disk_events, [])
        self.assertEqual(m._DirectMountManager__disk_states, {})

    def test_queue_cap_drops_oldest_events(self):
        m = self.manager
        for i in range(dmm.DISK_EVENT_QUEUE_MAX + 4):
            m._DirectMountManager__on_disk_state(
                {"disk": f"sdz{i}", "state": "connected"}
            )
        queue = m._DirectMountManager__pending_disk_events
        self.assertEqual(len(queue), dmm.DISK_EVENT_QUEUE_MAX)
        self.assertEqual(queue[0], ("sdz4", "connected"))
        self.assertEqual(queue[-1], (f"sdz{dmm.DISK_EVENT_QUEUE_MAX + 3}", "connected"))
        self.assertEqual(m._DirectMountManager__dropped_disk_events, 4)

    def test_dedup_state_reset_on_label_storm(self):
        m = self.manager
        for i in range(dmm.DISK_STATE_TRACK_MAX):
            m._DirectMountManager__on_disk_state(
                {"disk": f"sd{i:02d}", "state": "connected"}
            )
        self.assertEqual(
            len(m._DirectMountManager__disk_states), dmm.DISK_STATE_TRACK_MAX
        )
        # The next unique label resets the dedup state instead of
        # growing it (SEC-103).
        m._DirectMountManager__on_disk_state({"disk": "newdisk", "state": "connected"})
        self.assertEqual(m._DirectMountManager__disk_states, {"newdisk": "connected"})

    def test_dropped_events_logged_once_per_drain(self):
        m = self.manager
        for i in range(dmm.DISK_EVENT_QUEUE_MAX + 2):
            m._DirectMountManager__on_disk_state(
                {"disk": f"sdz{i}", "state": "connected"}
            )
        with patch.object(m, f"{MANGLE}__log") as log:
            m._DirectMountManager__handle_disk_events()
        expected = (
            "2 disk state event(s) dropped "
            f"(event queue full, cap {dmm.DISK_EVENT_QUEUE_MAX})"
        )
        log.assert_any_call("warning", expected)
        self.assertEqual(m._DirectMountManager__dropped_disk_events, 0)

    def test_on_message_routes_disk_state(self):
        m = self.manager
        m._DirectMountManager__on_message(
            Topics.DISK_STATE, {"disk": "sda1", "state": "connected"}
        )
        self.assertEqual(
            m._DirectMountManager__pending_disk_events, [("sda1", "connected")]
        )


class TestDiskStateWorker(DirectMountManagerBase):
    """Worker: the probe decision over the live session.

    Mapping rule (issue #280): the single session serves all the disks of
    sys-usb, so any disk event applies to the single active session — the
    disk label deduplicates the events, it never selects a session.  The
    path never mounts or remounts (the watchdog is the sole remount actor).
    """

    def _armed_manager(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        return m

    def test_unhealthy_probe_kills_on_disconnect(self):
        m = self._armed_manager()
        with (
            patch.object(dmm, "probe_mount_point", return_value=False) as probe,
            patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill,
        ):
            m._DirectMountManager__handle_disk_state("sda1", "disconnected")
        probe.assert_called_once_with(Constants.USB_MOUNT_POINT)
        kill.assert_called_once()
        reason = kill.call_args.args[0]
        self.assertIn("sda1", reason)
        self.assertIn("disconnected", reason)

    def test_unhealthy_probe_kills_on_connect(self):
        m = self._armed_manager()
        with (
            patch.object(dmm, "probe_mount_point", return_value=False),
            patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill,
        ):
            m._DirectMountManager__handle_disk_state("sda1", "connected")
        kill.assert_called_once()
        reason = kill.call_args.args[0]
        self.assertIn("sda1", reason)
        self.assertIn("connected", reason)

    def test_healthy_probe_keeps_session(self):
        m = self._armed_manager()
        with (
            patch.object(dmm, "probe_mount_point", return_value=True) as probe,
            patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill,
        ):
            m._DirectMountManager__handle_disk_state("sda1", "disconnected")
        probe.assert_called_once_with(Constants.USB_MOUNT_POINT)
        kill.assert_not_called()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_not_mounted_does_not_probe(self):
        m = self.manager
        m._DirectMountManager__mounted = False
        m._DirectMountManager__sshfs_process = None
        with (
            patch.object(dmm, "probe_mount_point") as probe,
            patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill,
        ):
            m._DirectMountManager__handle_disk_state("sda1", "disconnected")
        probe.assert_not_called()
        kill.assert_not_called()

    def test_handle_disk_events_drains_queue(self):
        m = self._armed_manager()
        m._DirectMountManager__pending_disk_events = [
            ("sda1", "connected"),
            ("sda2", "disconnected"),
        ]
        with (
            patch.object(dmm, "probe_mount_point", side_effect=[False, True]) as probe,
            patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill,
        ):
            m._DirectMountManager__handle_disk_events()
        self.assertEqual(m._DirectMountManager__pending_disk_events, [])
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(kill.call_count, 1)

    def test_worker_processes_disk_events(self):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__pending_disk_events = [("sda1", "connected")]
        m._DirectMountManager__work_event.set()
        with (
            patch.object(
                m,
                f"{MANGLE}__handle_disk_events",
                side_effect=lambda: setattr(m, f"{MANGLE}__running", False),
            ) as handle,
            patch.object(m, f"{MANGLE}__do_work") as do_work,
            patch.object(m, f"{MANGLE}__ensure_channel_monitor") as ensure_mock,
        ):
            m._DirectMountManager__worker_loop()
        handle.assert_called_once()
        do_work.assert_not_called()
        ensure_mock.assert_not_called()


def _pid_gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False  # exists but is not ours
    return False


class FakeChannelXS:
    """Per-instance in-memory fake of ``xen.lowlevel.xs`` (mirrors the
    emulator fake).

    In addition to the emulator's silent ``write`` (no event), it provides
    ``remove(txn, path)`` (fires the watches of the deleted path or of its
    ancestors) and ``notify(path, token)`` (test helper: simulates the
    creation event that ``write`` does not fire).
    """

    def __init__(self):
        self.tree = {}
        self.watches = {}
        self.events = []

    def transaction_start(self):
        return 1

    def transaction_end(self, txn, abort=False):
        return 0

    def read(self, txn, path):
        val = self.tree.get(path)
        return None if val is None else val.encode()

    def ls(self, txn, path):
        prefix = path.rstrip("/") + "/"
        children = {
            key[len(prefix) :].split("/", 1)[0]
            for key in self.tree
            if key.startswith(prefix)
        }
        return sorted(children) or None

    def write(self, txn, path, value):
        self.tree[path] = value

    def watch(self, path, token):
        self.watches[(path, token)] = True

    def remove(self, txn, path):
        prefix = path.rstrip("/")
        subtree = [k for k in self.tree if k == prefix or k.startswith(prefix + "/")]
        if not subtree:
            # Mirror the emulator fake (which in turn mirrors the real
            # binding): an ``Error`` (``RuntimeError`` subclass), not an
            # ``OSError``.
            raise RuntimeError(f"node {path} does not exist")
        for key in subtree:
            del self.tree[key]
        for wpath, token in list(self.watches):
            wp = wpath.rstrip("/")
            if wp == prefix or prefix.startswith(wp + "/"):
                self.events.append((path, token))

    def notify(self, path, token):
        self.events.append((path, token))

    def read_watch(self):
        # Block (polling the queue) like the real binding; the reader
        # thread is a daemon. Uses Event.wait (not time.sleep): a leaked
        # reader thread must not trip a global time.sleep patch of an
        # unrelated test running later in the suite.
        while True:
            if self.events:
                return self.events.pop(0)
            threading.Event().wait(0.01)


class ChannelMonitorBase(DirectMountManagerBase):
    """Base: a mounted manager with a XenStore over an in-memory fake tree
    (the real XenStore class, issue #275 integration)."""

    SFTP = f"/local/domain/system/vchan/{DOMAIN}/sftp"
    PARENT = f"/local/domain/system/vchan/{DOMAIN}"
    TOKEN = "direct-mount-sftp-channel"

    def setUp(self):
        super().setUp()
        self.fake = FakeChannelXS()
        self._xapi_patcher = patch.object(
            xs_mod, "xapi", MagicMock(xs=MagicMock(return_value=self.fake))
        )
        self._xapi_patcher.start()
        self._system_patcher = patch.object(dmm, "System")
        self._system_patcher.start()
        dmm.System.domain_name.return_value = DOMAIN
        m = self.manager
        m._DirectMountManager__mounted = True
        m._DirectMountManager__running = True
        # Record the identity actions decided by the watch callback.
        self._actions = []
        real_action = dmm.channel_identity_action

        def _record(identity, snapshot):
            action = real_action(identity, snapshot)
            self._actions.append(action)
            return action

        self._action_patcher = patch.object(
            dmm, "channel_identity_action", side_effect=_record
        )
        self._action_patcher.start()

    def tearDown(self):
        self._action_patcher.stop()
        self._system_patcher.stop()
        self.manager._DirectMountManager__stop_channel_monitor()
        self._xapi_patcher.stop()
        super().tearDown()

    def _seed_channel(self, domid="7", ring="ring1", event="evt1"):
        """Seeds the domid cache, the vchan parent node and the sftp channel.

        The parent node is seeded with an empty value, as in the real tree:
        the registration probes its existence with ``read_path(parent)``
        (M-1: a vanished parent means the class dropped the watch). The
        parent is also seeded with a child marker so that the snapshot's
        ``parent_present`` check (the snapshot's ``read_children(parent)``)
        returns True while the parent node exists.
        """
        self.fake.write(1, self.PARENT, "")
        self.fake.write(1, f"{self.PARENT}/present", "1")
        self.fake.write(1, "/local/domain/system/domids/sys-usb", domid)
        self.fake.write(1, f"{self.SFTP}/ring-ref", ring)
        self.fake.write(1, f"{self.SFTP}/event-channel", event)

    def _monitor_active(self):
        return self.manager._DirectMountManager__channel_monitor_active


class TestWorkerIdentityKill(ChannelMonitorBase):
    """Worker loop: a pending change request re-reads the channel snapshot
    on the worker thread (M-1: the flag-only callback does not read
    XenStore) and kills the session when the identity changed (the
    watchdog drives the remount)."""

    def test_worker_processes_kill_request(self):
        m = self.manager
        self._seed_channel()
        m._DirectMountManager__xs = dmm.XenStore()
        m._DirectMountManager__channel_identity = (7, "ring1", "evt1")
        m._DirectMountManager__identity_change_requested = True
        m._DirectMountManager__work_event.set()
        # The channel was recreated with a new identity while the request
        # was pending.
        self.fake.write(1, "/local/domain/system/domids/sys-usb", "8")
        self.fake.write(1, f"{self.SFTP}/ring-ref", "ring2")
        self.fake.write(1, f"{self.SFTP}/event-channel", "evt2")
        with (
            patch.object(
                m,
                f"{MANGLE}__kill_sshfs_session",
                side_effect=lambda reason: setattr(m, f"{MANGLE}__running", False),
            ) as kill_mock,
            patch.object(m, f"{MANGLE}__do_work") as do_work,
            patch.object(m, f"{MANGLE}__ensure_channel_monitor") as ensure_mock,
        ):
            m._DirectMountManager__worker_loop()
        self.assertEqual(self._actions[-1], "kill")
        kill_mock.assert_called_once()
        do_work.assert_not_called()
        ensure_mock.assert_not_called()
        self.assertFalse(m._DirectMountManager__identity_change_requested)

    def test_worker_without_kill_request_does_the_work(self):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__work_event.set()
        with (
            patch.object(
                m,
                f"{MANGLE}__handle_identity_change",
            ) as handle_mock,
            patch.object(m, f"{MANGLE}__do_work") as do_work,
            patch.object(
                m,
                f"{MANGLE}__ensure_channel_monitor",
                side_effect=lambda: setattr(m, f"{MANGLE}__running", False),
            ) as ensure_mock,
        ):
            m._DirectMountManager__worker_loop()
        handle_mock.assert_not_called()
        ensure_mock.assert_called_once()
        do_work.assert_called_once()


class TestChannelMonitorIntegration(ChannelMonitorBase):
    """Deferred watch registration and the change decisions over the fake
    tree (deletion, re-creation, parent loss).

    The watch callback is flag-only (M-1): it wakes the worker, which
    re-reads the channel snapshot on its own XenStore instance and
    decides with the pure ``channel_identity_action``. The tests drive
    the worker explicitly (no live worker loop)."""

    def test_deferred_registration_until_node_present(self):
        # No sftp node yet: the registration is deferred (a watch on a
        # missing subtree would be dropped by the XenStore class).
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertFalse(self._monitor_active())
        self.assertFalse(self.fake.watches)
        self.assertIsNone(self.manager._DirectMountManager__channel_identity)

        # The node appears: the watch is registered and the identity
        # captured.
        self._seed_channel()
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(self._monitor_active())
        # The sftp node has no value: the watch lands on the parent
        # directory (it fires when the node is created or deleted).
        self.assertIn((self.PARENT, self.TOKEN), self.fake.watches)
        self.assertEqual(
            self.manager._DirectMountManager__channel_identity, (7, "ring1", "evt1")
        )

    def test_deletion_same_domid_waits(self):
        self._seed_channel()
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(_wait_until(self._monitor_active))
        m = self.manager
        self._actions.clear()

        # A sys-usb restart tears the channel down: the sftp subtree is
        # deleted, the domid cache is updated on the next cache refresh.
        # The flag-only callback only wakes the worker (M-1).
        self.fake.remove(1, self.SFTP)
        self.assertTrue(
            _wait_until(lambda: m._DirectMountManager__identity_change_requested),
            "the flag-only callback did not wake the worker after the deletion",
        )
        # The worker re-reads the snapshot: same domid for now, node
        # absent → the decision is "wait" (no kill), the mount is kept
        # alive while the channel is absent.
        with patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill_mock:
            m._DirectMountManager__handle_identity_change()
        self.assertEqual(self._actions[-1], "wait")
        kill_mock.assert_not_called()
        self.assertFalse(m._DirectMountManager__identity_change_requested)
        self.assertTrue(m._DirectMountManager__mounted)

    def test_recreation_new_identity_kills(self):
        self._seed_channel()
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(_wait_until(self._monitor_active))
        m = self.manager
        self._actions.clear()

        # sys-usb comes back with a new domid and a new channel: the
        # captured identity (7, ring1, evt1) no longer matches. The
        # flag-only callback wakes the worker (M-1); the re-creation
        # fires the parent watch (the silent write is complemented by
        # the creation event, as in the emulator).
        self.fake.write(1, "/local/domain/system/domids/sys-usb", "8")
        self.fake.write(1, f"{self.SFTP}/ring-ref", "ring2")
        self.fake.write(1, f"{self.SFTP}/event-channel", "evt2")
        self.fake.notify(self.SFTP, self.TOKEN)
        self.assertTrue(
            _wait_until(lambda: m._DirectMountManager__identity_change_requested),
            "the flag-only callback did not wake the worker after the re-creation",
        )
        # The worker re-reads the snapshot and decides "kill": the sshfs
        # session group goes down (the watchdog drives the remount).
        with patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill_mock:
            m._DirectMountManager__handle_identity_change()
        self.assertEqual(self._actions[-1], "kill")
        kill_mock.assert_called_once()
        self.assertFalse(m._DirectMountManager__identity_change_requested)
        self.assertTrue(m._DirectMountManager__work_event.is_set())

    def test_recreation_same_identity_no_kill(self):
        # A transient event with the same identity (e.g. a watch re-sync
        # with unchanged data): the flag-only callback wakes the worker,
        # which re-reads the snapshot and decides "same": no kill.
        self._seed_channel()
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(_wait_until(self._monitor_active))
        m = self.manager
        self._actions.clear()
        self.fake.notify(self.SFTP, self.TOKEN)
        self.assertTrue(
            _wait_until(lambda: m._DirectMountManager__identity_change_requested)
        )
        with patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill_mock:
            m._DirectMountManager__handle_identity_change()
        self.assertEqual(self._actions[-1], "same")
        kill_mock.assert_not_called()
        self.assertFalse(m._DirectMountManager__identity_change_requested)

    def test_parent_absent_resets_monitor(self):
        self._seed_channel()
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(_wait_until(self._monitor_active))
        m = self.manager
        monitor_instance = m._DirectMountManager__xs_monitor

        # The whole per-domain vchan subtree is deleted (the sys-usb
        # domain goes down): the flag-only callback wakes the worker,
        # and the worker's next wake discards the monitor instance (the
        # class may have dropped the watch, M-1) so that a fresh one is
        # registered when the node comes back.
        self.fake.remove(1, self.PARENT)
        self.assertTrue(
            _wait_until(lambda: m._DirectMountManager__identity_change_requested),
            "the flag-only callback did not wake the worker after the parent loss",
        )
        # The parent loss is detected by the worker's own probe (FS-2:
        # the per-wake read_path probe is skipped while the watch is
        # active): the worker re-reads the channel snapshot on its wake
        # and, seeing the node gone, disables the monitor so the next
        # wake re-registers a fresh instance.
        m._DirectMountManager__handle_identity_change()
        m._DirectMountManager__ensure_channel_monitor()
        self.assertFalse(self._monitor_active())
        self.assertIsNone(m._DirectMountManager__xs_monitor)
        self.assertFalse(monitor_instance._XenStore__can_run)
        # The node comes back: the worker registers a fresh instance.
        self._seed_channel()
        m._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(self._monitor_active())
        self.assertIsNot(m._DirectMountManager__xs_monitor, monitor_instance)

    def test_worker_reregisters_after_parent_return(self):
        # The monitor was reset (parent lost), the node is back: the
        # worker wake re-registers the watch.
        self._seed_channel()
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(_wait_until(self._monitor_active))
        self.manager._DirectMountManager__stop_channel_monitor()
        self.assertFalse(self._monitor_active())
        self.manager._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(self._monitor_active())
        self.assertIn((self.PARENT, self.TOKEN), self.fake.watches)

    def test_active_monitor_skips_per_wake_read(self):
        # FS-2: once the watch is active, the per-wake read_path(parent)
        # probe is skipped (a read-only transaction commit, debited by
        # the Xen WRL on every wake) — the watch events drive the
        # identity re-reads.
        m = self.manager
        self._seed_channel()
        m._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(_wait_until(self._monitor_active))
        self.assertIsNotNone(m._DirectMountManager__channel_identity)
        # A second wake: the watch is live, no XenStore read at all.
        m._DirectMountManager__xs = MagicMock()
        m._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(self._monitor_active())
        self.assertIn((self.PARENT, self.TOKEN), self.fake.watches)
        self.assertEqual(m._DirectMountManager__xs.mock_calls, [])

    def test_inactive_monitor_still_probes_parent(self):
        # FS-2: while the monitor is not (yet) active (first wake, or
        # after a reset), the read_path(parent) probe is still performed
        # — it detects the first appearance of the parent node.
        m = self.manager
        self._seed_channel()
        m._DirectMountManager__ensure_channel_monitor()
        self.assertTrue(_wait_until(self._monitor_active))
        # Reset the monitor (as on a parent loss): the next wake must
        # probe the parent again before re-registering.
        m._DirectMountManager__stop_channel_monitor()
        self.assertFalse(self._monitor_active())
        m._DirectMountManager__xs = MagicMock(
            read_path=MagicMock(return_value=""),
            read_children=MagicMock(return_value=["sftp"]),
        )
        m._DirectMountManager__ensure_channel_monitor()
        m._DirectMountManager__xs.read_path.assert_called_once_with(self.PARENT)
        m._DirectMountManager__xs.read_children.assert_called_once_with(self.PARENT)
        self.assertTrue(self._monitor_active())


class TestChannelMonitorEdges(DirectMountManagerBase):
    """Edge branches of the channel monitoring (the deferred registration
    and the change decisions themselves are covered by
    TestChannelMonitorIntegration)."""

    def test_ensure_skips_when_not_mounted(self):
        m = self.manager
        m._DirectMountManager__mounted = False
        m._DirectMountManager__ensure_channel_monitor()
        self.assertFalse(m._DirectMountManager__channel_monitor_active)
        self.assertIsNone(m._DirectMountManager__xs)
        self.assertIsNone(m._DirectMountManager__xs_monitor)

    def test_ensure_survives_xenstore_constructor_failure(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        with patch.object(dmm, "XenStore", side_effect=RuntimeError("no xs")):
            m._DirectMountManager__ensure_channel_monitor()
        self.assertFalse(m._DirectMountManager__channel_monitor_active)
        self.assertIsNone(m._DirectMountManager__xs)

    def test_ensure_survives_xenstore_read_failure(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        m._DirectMountManager__xs = MagicMock(
            read_children=MagicMock(side_effect=RuntimeError("gone")),
        )
        with patch.object(dmm, "System") as system:
            system.domain_name.return_value = DOMAIN
            m._DirectMountManager__ensure_channel_monitor()
        self.assertFalse(m._DirectMountManager__channel_monitor_active)

    def test_callback_is_flag_only(self):
        # M-1: the watch callback must not read XenStore on the watch
        # thread — it only flags the worker, which re-reads the snapshot
        # and decides on its wake.
        m = self.manager
        m._DirectMountManager__xs = MagicMock()
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_channel_event("some-value")  # must not raise
        self.assertTrue(m._DirectMountManager__identity_change_requested)
        self.assertTrue(m._DirectMountManager__work_event.is_set())
        self.assertEqual(m._DirectMountManager__xs.mock_calls, [])

    def test_callback_safety_net_disables_monitor(self):
        # m-2: if the callback body fails (it only sets a flag, so this
        # is a safety net), the monitor is disabled so the worker
        # re-registers a fresh instance — the reader thread survives.
        m = self.manager
        m._DirectMountManager__channel_monitor_active = True
        m._DirectMountManager__xs_monitor = MagicMock()
        m._DirectMountManager__work_event = MagicMock()
        m._DirectMountManager__work_event.set.side_effect = RuntimeError("boom")
        with patch.object(dmm, "SysLogger") as sys_logger:
            m._DirectMountManager__on_channel_event(None)  # must not raise
        self.assertFalse(m._DirectMountManager__channel_monitor_active)
        sys_logger.return_value.warning.assert_called_once()

    def test_snapshot_without_xenstore_is_none(self):
        m = self.manager
        m._DirectMountManager__xs = None
        self.assertIsNone(m._DirectMountManager__read_channel_snapshot())

    def test_snapshot_read_failure_is_none(self):
        m = self.manager
        m._DirectMountManager__xs = MagicMock(
            read_children=MagicMock(side_effect=RuntimeError("gone")),
        )
        with patch.object(dmm, "System") as system:
            system.domain_name.return_value = DOMAIN
            self.assertIsNone(m._DirectMountManager__read_channel_snapshot())

    def test_handle_identity_change_ignored_when_not_mounted(self):
        m = self.manager
        m._DirectMountManager__mounted = False
        m._DirectMountManager__identity_change_requested = True
        m._DirectMountManager__handle_identity_change()  # must not raise
        self.assertFalse(m._DirectMountManager__identity_change_requested)

    def test_handle_identity_change_ignored_without_identity_or_xs(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        m._DirectMountManager__identity_change_requested = True
        m._DirectMountManager__channel_identity = None
        m._DirectMountManager__handle_identity_change()
        self.assertFalse(m._DirectMountManager__identity_change_requested)
        m._DirectMountManager__identity_change_requested = True
        m._DirectMountManager__channel_identity = (7, "ring1", "evt1")
        m._DirectMountManager__xs = None
        m._DirectMountManager__handle_identity_change()
        self.assertFalse(m._DirectMountManager__identity_change_requested)

    def test_handle_identity_change_wait_keeps_mount(self):
        # The node is absent but the domid is unchanged: the pure
        # decision is "wait" — no kill, the mount is kept.
        m = self.manager
        m._DirectMountManager__mounted = True
        m._DirectMountManager__channel_identity = (7, "ring1", "evt1")
        m._DirectMountManager__xs = MagicMock(
            read=MagicMock(return_value="7"),
            read_children=MagicMock(return_value=[]),
            read_path=MagicMock(return_value=None),
        )
        with (
            patch.object(dmm, "System") as system,
            patch.object(m, f"{MANGLE}__kill_sshfs_session") as kill_mock,
        ):
            system.domain_name.return_value = DOMAIN
            m._DirectMountManager__handle_identity_change()
        kill_mock.assert_not_called()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_peer_domid_invalid_value_is_none(self):
        m = self.manager
        m._DirectMountManager__xs = MagicMock(
            read=MagicMock(return_value="not-a-number")
        )
        self.assertIsNone(m._DirectMountManager__read_peer_domid())

    def test_peer_domid_absent_is_none(self):
        m = self.manager
        m._DirectMountManager__xs = MagicMock(read=MagicMock(return_value=None))
        self.assertIsNone(m._DirectMountManager__read_peer_domid())

    def test_capture_keeps_previous_identity_on_read_failure(self):
        m = self.manager
        m._DirectMountManager__channel_identity = (7, "ring1", "evt1")
        m._DirectMountManager__xs = MagicMock(
            read_path=MagicMock(side_effect=RuntimeError("gone"))
        )
        with patch.object(dmm, "System") as system:
            system.domain_name.return_value = DOMAIN
            m._DirectMountManager__capture_channel_identity()
        self.assertEqual(m._DirectMountManager__channel_identity, (7, "ring1", "evt1"))

    def test_capture_skips_without_full_identity(self):
        m = self.manager
        m._DirectMountManager__xs = MagicMock(read_path=MagicMock(return_value=None))
        with patch.object(dmm, "System") as system:
            system.domain_name.return_value = DOMAIN
            m._DirectMountManager__capture_channel_identity()
        self.assertIsNone(m._DirectMountManager__channel_identity)

    def test_kill_escalates_to_sigkill_when_term_ignored(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.wait.side_effect = [subprocess.TimeoutExpired("sshfs", 10), None]
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.os, "getpgid", return_value=1234),
            patch.object(dmm.subprocess, "run"),
        ):
            m._DirectMountManager__kill_sshfs_session("test kill")
        killpg.assert_any_call(1234, signal.SIGTERM)
        killpg.assert_any_call(1234, signal.SIGKILL)
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)

    def test_kill_logs_when_sigkill_ignored(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.wait.side_effect = [
            subprocess.TimeoutExpired("sshfs", 10),
            subprocess.TimeoutExpired("sshfs", 10),
        ]
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "killpg"),
            patch.object(dmm.os, "getpgid", return_value=1234),
            patch.object(dmm.subprocess, "run"),
            patch.object(dmm, "SysLogger") as sys_logger,
        ):
            m._DirectMountManager__kill_sshfs_session("test kill")
        sys_logger.return_value.error.assert_called_once()
        self.assertFalse(m._DirectMountManager__mounted)

    def test_kill_without_process_still_unmounts(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = None
        with patch.object(dmm.subprocess, "run"):
            m._DirectMountManager__kill_sshfs_session("test kill")
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)

    def test_kill_sigkill_failure_is_swallowed(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.wait.side_effect = [subprocess.TimeoutExpired("sshfs", 10), 0]
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "killpg", side_effect=[None, ProcessLookupError]),
            patch.object(dmm.os, "getpgid", return_value=1234),
            patch.object(dmm.subprocess, "run"),
        ):
            m._DirectMountManager__kill_sshfs_session("test kill")  # no raise
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)

    def test_peer_domid_without_xenstore_is_none(self):
        m = self.manager
        m._DirectMountManager__xs = None
        self.assertIsNone(m._DirectMountManager__read_peer_domid())

    def test_peer_domid_read_failure_is_none(self):
        m = self.manager
        m._DirectMountManager__xs = MagicMock(
            read=MagicMock(side_effect=RuntimeError("gone"))
        )
        self.assertIsNone(m._DirectMountManager__read_peer_domid())

    def test_stop_channel_monitor_survives_stop_failure(self):
        m = self.manager
        m._DirectMountManager__xs = MagicMock()
        m._DirectMountManager__xs.stop.side_effect = RuntimeError("gone")
        m._DirectMountManager__xs_monitor = MagicMock()
        m._DirectMountManager__stop_channel_monitor()  # must not raise
        self.assertIsNotNone(m._DirectMountManager__xs)
        self.assertIsNone(m._DirectMountManager__xs_monitor)
        self.assertFalse(m._DirectMountManager__channel_monitor_active)

    def test_unmount_fallback_both_fail(self):
        m = self.manager
        with patch.object(
            dmm.subprocess,
            "run",
            side_effect=[
                subprocess.SubprocessError(1, ["fusermount"]),
                subprocess.SubprocessError(1, ["umount"]),
            ],
        ):
            m._DirectMountManager__unmount()  # must not raise


if __name__ == "__main__":
    unittest.main()
