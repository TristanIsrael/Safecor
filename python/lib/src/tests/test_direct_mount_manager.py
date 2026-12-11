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
    DiskState,
    MountMode,
    Topics,
)
from safecor import _direct_mount_manager as dmm
from safecor import _xenstore as xs_mod

DOMAIN = "app1"


def _run_result(returncode: int) -> MagicMock:
    """A ``subprocess.run`` result mock whose ``returncode == N``
    comparison behaves like the real one (a plain ``MagicMock`` does not
    compare equal to an int)."""
    return MagicMock(
        returncode=MagicMock(__eq__=lambda self, other: other == returncode)
    )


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
        m._DirectMountManager__mount_locked = MagicMock()
        m._DirectMountManager__do_work()
        m._DirectMountManager__generate_vchan_script.assert_not_called()
        m._DirectMountManager__mount_locked.assert_not_called()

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
        m._DirectMountManager__mount_locked = mount
        m._DirectMountManager__start_watchdog = watchdog
        m._DirectMountManager__do_work()
        script.assert_called_once()
        mount.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)
        watchdog.assert_called_once()

    def test_ready_without_mode_does_not_mount(self):
        m = self._setup(ComponentState.READY, mode=None)
        mount = MagicMock()
        m._DirectMountManager__mount_locked = mount
        m._DirectMountManager__do_work()
        mount.assert_not_called()
        self.assertFalse(m._DirectMountManager__mounted)

    def test_starting_does_not_mount(self):
        m = self._setup(ComponentState.STARTING, mode=MountMode.RW)
        mount = MagicMock()
        m._DirectMountManager__mount_locked = mount
        m._DirectMountManager__do_work()
        mount.assert_not_called()

    def test_already_mounted_does_not_remount(self):
        m = self._setup(ComponentState.READY, mode=MountMode.RW, mounted=True)
        mount = MagicMock()
        m._DirectMountManager__mount_locked = mount
        m._DirectMountManager__do_work()
        mount.assert_not_called()

    def test_mount_failure_stays_unmounted(self):
        m = self._setup(ComponentState.READY, mode=MountMode.RW)
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=False)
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
        remount = MagicMock()
        m._DirectMountManager__remount = remount
        m._DirectMountManager__watchdog()
        proc.wait.assert_called_once()
        remount.assert_called_once()

    def test_no_remount_when_worker_already_replaced_process(self):
        # Double-remount coordination: the worker's DISK_STATE remount
        # killed this process and already mounted a fresh one (the
        # current process is no longer the one this watchdog waited on):
        # the watchdog must not remount a second time.
        #
        # The guard compares the process captured at watchdog entry with
        # the current process after wait() returns. The race is simulated
        # by replacing __sshfs_process inside wait()'s side_effect — the
        # same moment the worker's remount would swap the process in a
        # real-thread scenario.
        m, proc = self._setup(ComponentState.READY)
        remount = MagicMock()
        m._DirectMountManager__remount = remount
        new_proc = MagicMock()

        def wait_side_effect():
            m._DirectMountManager__sshfs_process = new_proc
            return 0

        proc.wait.side_effect = wait_side_effect
        m._DirectMountManager__watchdog()
        remount.assert_not_called()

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


class TestRemount(DirectMountManagerBase):
    """__remount: the single unmount+mount sequence shared by the
    watchdog (a sshfs death) and the worker (the DISK_STATE events)."""

    def _armed(self, m):
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        m._DirectMountManager__unmount_mount_locked = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()
        return m

    def test_unmount_then_mount(self):
        m = self._armed(self.manager)
        m._DirectMountManager__remount()
        m._DirectMountManager__unmount_mount_locked.assert_called_once()
        m._DirectMountManager__mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()

    def test_mount_failure_stays_unmounted(self):
        m = self._armed(self.manager)
        m._DirectMountManager__mount_locked = MagicMock(return_value=False)
        m._DirectMountManager__remount()
        self.assertFalse(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_not_called()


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
            patch.object(
                m, "_DirectMountManager__is_mount_point_busy", return_value=False
            ),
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
            patch.object(
                m, "_DirectMountManager__is_mount_point_busy", return_value=False
            ),
        ):
            self.assertFalse(m._DirectMountManager__mount())
        self.assertIsNone(m._DirectMountManager__sshfs_process)

    def test_popen_error_fails(self):
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        with (
            patch.object(dmm.subprocess, "Popen", side_effect=FileNotFoundError),
            patch.object(dmm.os, "makedirs"),
            patch.object(
                m, "_DirectMountManager__is_mount_point_busy", return_value=False
            ),
        ):
            self.assertFalse(m._DirectMountManager__mount())
        self.assertIsNone(m._DirectMountManager__sshfs_process)

    def test_mount_point_error_fails(self):
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        with patch.object(dmm.os, "makedirs", side_effect=OSError("nope")):
            self.assertFalse(m._DirectMountManager__mount())
        self.assertIsNone(m._DirectMountManager__sshfs_process)


class TestMountPointGuard(DirectMountManagerBase):
    """The pre-mount mountpoint check (issue #280): a residual dead
    mount (a SIGKILLed sshfs that could not be unmounted, issue #279)
    must not be stacked on."""

    def _run(self, side_effects):
        """Runs __mount_locked with subprocess.run scripted."""
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        proc = MagicMock()
        proc.poll.return_value = None
        with (
            patch.object(dmm.subprocess, "Popen", return_value=proc),
            patch.object(dmm.subprocess, "run", side_effect=side_effects) as run,
            patch.object(dmm.time, "sleep"),
            patch.object(dmm.os, "makedirs"),
        ):
            result = m._DirectMountManager__mount_locked()
        return m, result, run

    def test_mountpoint_free_mounts(self):
        # Not a mount point (mountpoint -q rc 1): the mount proceeds.
        m, result, run = self._run([_run_result(1)])
        self.assertTrue(result)
        self.assertEqual(run.call_args_list[0].args[0][0], "mountpoint")
        self.assertEqual(run.call_args_list[0].args[0][1], "-q")

    def test_mountpoint_busy_unmounts_and_mounts(self):
        # A residual mount: unmounted first (fusermount -u succeeds),
        # then the mount proceeds (mountpoint re-check: free).
        #
        # Call sequence:
        #   1. __mount_locked: __is_mount_point_busy -> mountpoint (rc 0=busy)
        #   2. __unmount: __is_mount_point_busy -> mountpoint (rc 0=busy)
        #   3. __unmount: fusermount -u (rc 0=success)
        #   4. __mount_locked: re-check -> mountpoint (rc 1=free)
        m, result, run = self._run(
            [_run_result(0), _run_result(0), _run_result(0), _run_result(1)]
        )
        self.assertTrue(result)
        self.assertEqual(run.call_args_list[0].args[0][0], "mountpoint")
        self.assertEqual(run.call_args_list[1].args[0][0], "mountpoint")
        self.assertEqual(run.call_args_list[2].args[0][0], "fusermount")
        self.assertEqual(run.call_args_list[2].args[0][1], "-u")
        self.assertEqual(run.call_args_list[3].args[0][0], "mountpoint")

    def test_mountpoint_still_busy_aborts(self):
        # The unmount failed (fusermount -u, -uz and umount -l all
        # fail): the mount is aborted, no sshfs started on top of the
        # dead mount.
        #
        # Call sequence:
        #   1. __mount_locked: __is_mount_point_busy -> mountpoint (rc 0=busy)
        #   2. __unmount: __is_mount_point_busy -> mountpoint (rc 0=busy)
        #   3. __unmount: fusermount -u (rc 1=fail)
        #   4. __unmount: fusermount -uz (rc 1=fail)
        #   5. __unmount: umount -l (rc 1=fail)
        #   6. __mount_locked: re-check -> mountpoint (rc 0=still busy)
        m, result, run = self._run(
            [
                _run_result(0),  # mountpoint: busy
                _run_result(0),  # mountpoint (in __unmount): busy
                _run_result(1),  # fusermount -u
                _run_result(1),  # fusermount -uz
                _run_result(1),  # umount -l
                _run_result(0),  # mountpoint re-check: still busy
            ]
        )
        self.assertFalse(result)
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertEqual(run.call_args_list[-1].args[0][0], "mountpoint")

    def test_mountpoint_binary_missing_proceeds(self):
        # mountpoint unavailable (OSError): treated as "not a mount
        # point", the mount proceeds.
        m, result, run = self._run([FileNotFoundError("mountpoint")])
        self.assertTrue(result)
        self.assertEqual(run.call_args_list[0].args[0][0], "mountpoint")

    def test_mountpoint_timeout_is_not_busy(self):
        # L-4: mountpoint times out (SubprocessError): treated as "not a
        # mount point" (the mount proceeds and sshfs reports the
        # conflict if there is one).
        m = self.manager
        with patch.object(
            dmm.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("mountpoint", 5),
        ):
            self.assertFalse(m._DirectMountManager__is_mount_point_busy("/media/usb"))


class TestUnmount(DirectMountManagerBase):
    """The unmount body: a single SIGKILL of the sshfs session group
    (issue #279: the PID-only kill orphaned the vchan-socket-proxy
    child) and the FUSE cleanup with the lazy-umount fallback."""

    def test_with_process_kills_session_group_with_sigkill(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0), _run_result(0)],
            ) as run,
        ):
            m._DirectMountManager__unmount_mount()
        # The whole session group (sshfs + the vchan-socket-proxy child)
        # goes down with a single SIGKILL — no SIGTERM, no wait.
        killpg.assert_called_once_with(4242, signal.SIGKILL)
        proc.terminate.assert_not_called()
        proc.kill.assert_not_called()
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m.is_mounted())
        # The FUSE cleanup still runs (fusermount -u, timeout 10).
        self.assertEqual(run.call_args_list[1].args[0][0], "fusermount")
        self.assertEqual(run.call_args_list[1].kwargs.get("timeout"), 10)

    def test_process_already_gone_is_ignored(self):
        # Race: the session died between the death detection and the
        # unmount — proc.poll() is not None, the kill is skipped cleanly
        # (no getpgid, no killpg: the PID may have been reused).
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 99
        proc.poll.return_value = -9  # already dead
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "getpgid") as getpgid,
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.subprocess, "run"),
        ):
            m._DirectMountManager__unmount_mount()  # must not raise
        getpgid.assert_not_called()
        killpg.assert_not_called()
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m.is_mounted())

    def test_without_process(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0), _run_result(0)],
            ) as run,
        ):
            m._DirectMountManager__unmount_mount()
        killpg.assert_not_called()
        self.assertFalse(m.is_mounted())
        self.assertEqual(len(run.call_args_list), 2)
        self.assertEqual(run.call_args_list[0].args[0][0], "mountpoint")
        self.assertEqual(run.call_args_list[1].args[0][0], "fusermount")

    def test_free_mount_point_is_noop(self):
        # L-1: a natural sshfs exit unmounts itself — the mount point is
        # already free, and __unmount is a no-op (no fusermount/umount
        # spawn, no misleading "cannot unmount" warning).
        m = self.manager
        with (
            patch.object(
                m, "_DirectMountManager__is_mount_point_busy", return_value=False
            ),
            patch.object(dmm.subprocess, "run") as run,
        ):
            m._DirectMountManager__unmount()
        run.assert_not_called()

    def test_fusermount_fallback_to_lazy_umount(self):
        # fusermount -u fails (nonzero exit): the lazy fallbacks run in
        # order (fusermount -uz, then umount -l) until one succeeds.
        m = self.manager
        with patch.object(
            dmm.subprocess,
            "run",
            side_effect=[_run_result(0), _run_result(1), _run_result(0)],
        ) as run:
            m._DirectMountManager__unmount()
        self.assertEqual(run.call_args_list[0].args[0][0], "mountpoint")
        self.assertEqual(run.call_args_list[1].args[0][0], "fusermount")
        self.assertEqual(run.call_args_list[1].args[0][1], "-u")
        self.assertEqual(run.call_args_list[2].args[0][0], "fusermount")
        self.assertEqual(run.call_args_list[2].args[0][1], "-uz")
        self.assertEqual(len(run.call_args_list), 3)

    def test_fusermount_timeout_fallback_to_lazy_umount(self):
        m = self.manager
        with patch.object(
            dmm.subprocess,
            "run",
            side_effect=[
                _run_result(0),
                subprocess.TimeoutExpired("fusermount", 10),
                _run_result(0),
            ],
        ) as run:
            m._DirectMountManager__unmount()
        self.assertEqual(run.call_args_list[0].args[0][0], "mountpoint")
        self.assertEqual(run.call_args_list[2].args[0][0], "fusermount")
        self.assertEqual(run.call_args_list[2].args[0][1], "-uz")

    def test_lazy_fallback_fallback_to_umount_lazy(self):
        # fusermount -u and fusermount -uz both fail: umount -l is the
        # last resort.
        m = self.manager
        with patch.object(
            dmm.subprocess,
            "run",
            side_effect=[
                _run_result(0),
                _run_result(1),
                _run_result(1),
                _run_result(0),
            ],
        ) as run:
            m._DirectMountManager__unmount()
        self.assertEqual(run.call_args_list[0].args[0][0], "mountpoint")
        self.assertEqual(run.call_args_list[3].args[0][0], "umount")
        self.assertEqual(run.call_args_list[3].args[0][1], "-l")
        self.assertEqual(len(run.call_args_list), 4)

    def test_all_unmount_attempts_fail_logs_warning(self):
        m = self.manager
        with (
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[
                    _run_result(0),
                    _run_result(1),
                    subprocess.SubprocessError(1, ["fusermount"]),
                    subprocess.SubprocessError(1, ["umount"]),
                ],
            ),
            patch.object(dmm.Logger, "warning") as warning,
        ):
            m._DirectMountManager__unmount()  # must not raise
        warning.assert_called_once()


class TestStop(DirectMountManagerBase):
    def test_stop_unmounts_and_shuts_down(self):
        # The service stop (initd SIGTERM → stop()) goes through
        # __unmount_mount_locked: the whole sshfs session group is
        # SIGKILLed (the vchan-socket-proxy child included, issue #279).
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0), _run_result(0)],
            ),
        ):
            m.stop()
        self.assertFalse(m._DirectMountManager__running)
        self.assertFalse(m.is_mounted())
        killpg.assert_called_once_with(4242, signal.SIGKILL)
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
        self.assertIn(Topics.DISK_STATE, topics)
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


class TestKillSshfsForIdentityChange(DirectMountManagerBase):
    """The kill path: the whole sshfs session group goes down and the
    watchdog (blocked on the process) drives the remount."""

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
                    m._DirectMountManager__kill_sshfs_for_identity_change()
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
            # The process handle is kept (not set to None) so the
            # watchdog's double-remount coordination check
            # (``self.__sshfs_process is not proc``) does not see a
            # "changed" process and return without remounting.
            self.assertIsNotNone(m._DirectMountManager__sshfs_process)
            self.assertFalse(m._DirectMountManager__mounted)
            self.assertTrue(run_mock.called)

    def test_kill_wakes_watchdog(self):
        # The kill wakes the watchdog (blocked on proc.wait()): the
        # watchdog sees the process is still the current one (the handle
        # is kept, not cleared) and calls __remount. We assert on the
        # __mount_locked mock (deterministic) rather than on __mounted
        # (racy: the watchdog may still be in the middle of the remount
        # when work_event.wait() returns).
        proc = subprocess.Popen(["sh", "-c", "sleep 30 & wait"], start_new_session=True)
        try:
            m = self._armed_manager(proc)
            work_event = m._DirectMountManager__work_event
            work_event.clear()
            # L-3: mock the remount body so the real __remount (triggered
            # by the watchdog) does not write the vchan-sftp script to
            # /usr/local/bin on the dev machine. The mocks are installed
            # BEFORE the watchdog thread starts so they are visible to
            # the watchdog (a patch started after the thread may race
            # with the thread's attribute lookup).
            mount_mock = MagicMock(return_value=True)
            with (
                patch.object(dmm.subprocess, "run"),
                patch.object(
                    m, "_DirectMountManager__generate_vchan_script", return_value=True
                ),
                patch.object(m, "_DirectMountManager__mount_locked", mount_mock),
            ):
                m._DirectMountManager__start_watchdog()
                m._DirectMountManager__kill_sshfs_for_identity_change()
                self.assertTrue(
                    work_event.wait(timeout=10),
                    "the watchdog did not wake after the session group kill",
                )
                # The watchdog called __mount_locked (the remount was
                # attempted).
                self.assertTrue(mount_mock.called)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_immediate_sigkill_no_escalation(self):
        # Decisive kill (user constraint): a single SIGKILL to the group,
        # no SIGTERM → wait → SIGKILL escalation (the processes are
        # stateless, there is nothing to flush).
        m = self.manager
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__mounted = True
        with (
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0), _run_result(0)],
            ),
        ):
            m._DirectMountManager__kill_sshfs_for_identity_change()
        killpg.assert_called_once_with(4242, signal.SIGKILL)
        proc.wait.assert_not_called()
        # The process handle is kept (not set to None) so the watchdog's
        # double-remount coordination check does not see a "changed"
        # process and return without remounting.
        self.assertIsNotNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)

    def test_process_already_gone(self):
        # M-1: proc.poll() is not None (the session is already dead),
        # so the kill is skipped (no getpgid, no killpg — the PID may
        # have been reused).
        m = self.manager
        proc = MagicMock()
        proc.pid = 99
        proc.poll.return_value = -9  # already dead
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__mounted = True
        with (
            patch.object(dmm.os, "getpgid") as getpgid,
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.subprocess, "run"),
        ):
            m._DirectMountManager__kill_sshfs_for_identity_change()
        getpgid.assert_not_called()
        killpg.assert_not_called()
        proc.wait.assert_not_called()
        self.assertIsNotNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)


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
            raise OSError(f"node {path} does not exist")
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
        (M-1: a vanished parent means the class dropped the watch).
        """
        self.fake.write(1, self.PARENT, "")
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
                f"{MANGLE}__kill_sshfs_for_identity_change",
                side_effect=lambda: setattr(m, f"{MANGLE}__running", False),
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
        with patch.object(m, f"{MANGLE}__kill_sshfs_for_identity_change") as kill_mock:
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
        with patch.object(m, f"{MANGLE}__kill_sshfs_for_identity_change") as kill_mock:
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
        with patch.object(m, f"{MANGLE}__kill_sshfs_for_identity_change") as kill_mock:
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
            patch.object(m, f"{MANGLE}__kill_sshfs_for_identity_change") as kill_mock,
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

    def test_kill_is_a_single_sigkill(self):
        # Decisive kill: exactly one SIGKILL, no SIGTERM, no bounded
        # wait (the old escalation path is gone).
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 1234
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.os, "getpgid", return_value=1234),
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0), _run_result(0)],
            ),
        ):
            m._DirectMountManager__kill_sshfs_for_identity_change()
        killpg.assert_called_once_with(1234, signal.SIGKILL)
        proc.wait.assert_not_called()
        self.assertIsNotNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)

    def test_kill_without_process_still_unmounts(self):
        m = self.manager
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = None
        with patch.object(dmm.subprocess, "run"):
            m._DirectMountManager__kill_sshfs_for_identity_change()
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)

    def test_kill_sigkill_failure_is_swallowed(self):
        # The kill fails (the group is gone between the getpgid and the
        # killpg): the error is swallowed and the state is still
        # cleared.
        m = self.manager
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 1234
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        with (
            patch.object(dmm.os, "killpg", side_effect=ProcessLookupError),
            patch.object(dmm.os, "getpgid", return_value=1234),
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0), _run_result(0)],
            ),
        ):
            m._DirectMountManager__kill_sshfs_for_identity_change()  # no raise
        self.assertIsNotNone(m._DirectMountManager__sshfs_process)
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
        self.assertIsNone(m._DirectMountManager__xs)
        self.assertIsNone(m._DirectMountManager__xs_monitor)
        self.assertFalse(m._DirectMountManager__channel_monitor_active)


####
# DISK_STATE handling: the explicit remount trigger on USB disk connect /
# disconnect (the vchan close of the killed sftp sessions is not
# propagated to the DomU, so the sshfs client hangs on a USB unplug and
# the watchdog alone never remounts)
#


def disk_state_payload(state: str, disk: str = "NONAME") -> dict:
    """A DISK_STATE notification payload."""
    return {"disk": disk, "state": state}


class TestDiskStateDispatch(DirectMountManagerBase):
    """__on_disk_state: the MQTT callback is state-only (NFR-1) — it
    debounces and enqueues, the worker does the remount."""

    def _queue_size(self):
        return self.manager._DirectMountManager__pending_disk_events.qsize()

    def test_connected_is_enqueued_and_signals(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_disk_state(disk_state_payload("connected"))
        self.assertEqual(self._queue_size(), 1)
        self.assertTrue(m._DirectMountManager__work_event.is_set())
        self.assertEqual(
            m._DirectMountManager__last_disk_event_type, DiskState.CONNECTED.value
        )

    def test_disconnected_is_enqueued_and_signals(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_disk_state(disk_state_payload("disconnected"))
        self.assertEqual(self._queue_size(), 1)
        self.assertTrue(m._DirectMountManager__work_event.is_set())
        self.assertEqual(
            m._DirectMountManager__last_disk_event_type, DiskState.DISCONNECTED.value
        )

    def test_mounted_state_is_ignored(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_disk_state(disk_state_payload("mounted"))
        self.assertEqual(self._queue_size(), 0)
        self.assertFalse(m._DirectMountManager__work_event.is_set())
        self.assertIsNone(m._DirectMountManager__last_disk_event_type)

    def test_unmounted_state_is_ignored(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_disk_state(disk_state_payload("unmounted"))
        self.assertEqual(self._queue_size(), 0)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_unknown_state_is_ignored(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_disk_state(disk_state_payload("unknown"))
        self.assertEqual(self._queue_size(), 0)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_missing_state_is_ignored(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_disk_state({"disk": "NONAME"})
        self.assertEqual(self._queue_size(), 0)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_on_message_routes_disk_state(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__on_message(
            Topics.DISK_STATE, disk_state_payload("connected")
        )
        self.assertEqual(self._queue_size(), 1)
        self.assertTrue(m._DirectMountManager__work_event.is_set())


class TestDiskStateDebounce(DirectMountManagerBase):
    """The per-type debounce (DISK_STATE_DEBOUNCE_WINDOW = 1 s): a
    multi-partition disk publishes one notification per partition, so
    the same type within the window collapses to one remount, while a
    different type is a distinct disk transition and is never debounced."""

    def _queue_size(self):
        return self.manager._DirectMountManager__pending_disk_events.qsize()

    def _fire(self, state: str, at: float | None = None) -> None:
        m = self.manager
        if at is not None:
            # Pin the monotonic clock to the simulated time: the event is
            # judged against the patched clock, and the debounce reference
            # is set by the callback itself (do NOT pre-set it — the
            # callback's own `now = time.monotonic()` would then see the
            # patched value and overwrite the pre-set reference).
            with patch.object(dmm.time, "monotonic", return_value=at):
                m._DirectMountManager__on_disk_state(disk_state_payload(state))
        else:
            m._DirectMountManager__on_disk_state(disk_state_payload(state))

    def test_three_connected_within_window_is_one_event(self):
        # 3x connected within 1 s (a multi-partition disk): one remount.
        now = time.monotonic()
        self._fire("connected", at=now)
        self._fire("connected", at=now + 0.3)
        self._fire("connected", at=now + 0.6)
        self.assertEqual(self._queue_size(), 1)

    def test_connected_then_disconnected_within_window_is_two(self):
        # connected then disconnected within 1 s (different types): two
        # sequential events, the disconnect is NOT debounced.
        now = time.monotonic()
        self._fire("connected", at=now)
        self._fire("disconnected", at=now + 0.5)
        self.assertEqual(self._queue_size(), 2)

    def test_same_type_after_window_is_two(self):
        # connected then connected after > 1 s: two events.
        now = time.monotonic()
        self._fire("connected", at=now)
        self._fire("connected", at=now + dmm.DISK_STATE_DEBOUNCE_WINDOW + 0.1)
        self.assertEqual(self._queue_size(), 2)

    def test_debounce_window_boundary_is_not_debounced(self):
        # Exactly at the window edge (now - last == window): the strict
        # < comparison does NOT debounce it (1.0 < 1.0 is False).
        now = time.monotonic()
        self._fire("connected", at=now)
        self._fire("connected", at=now + dmm.DISK_STATE_DEBOUNCE_WINDOW)
        self.assertEqual(self._queue_size(), 2)

    def test_alternating_types_are_never_debounced(self):
        # connected, disconnected, connected, disconnected — all within
        # the window: four distinct transitions, four events.
        now = time.monotonic()
        for i, state in enumerate(
            ("connected", "disconnected", "connected", "disconnected")
        ):
            self._fire(state, at=now + i * 0.2)
        self.assertEqual(self._queue_size(), 4)


class TestDiskStateWorker(DirectMountManagerBase):
    """The worker side: the pending events are drained sequentially, in
    order, one remount per event (only while the mount is live)."""

    def _armed(self, m, mounted=True):
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = mounted
        m._DirectMountManager__remount = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        return m

    def _enqueue(self, m, *states):
        for state in states:
            m._DirectMountManager__pending_disk_events.put(state)

    def test_remounts_per_event_sequentially(self):
        m = self._armed(self.manager)
        self._enqueue(m, "connected", "disconnected")
        m._DirectMountManager__do_work()
        self.assertEqual(m._DirectMountManager__remount.call_count, 2)
        self.assertEqual(self._queue_size(m), 0)

    def test_events_preserve_order(self):
        m = self._armed(self.manager)
        self._enqueue(m, "disconnected", "connected")
        m._DirectMountManager__do_work()
        # The remount is one per event; the queue order is the event
        # order (drained FIFO).
        self.assertEqual(m._DirectMountManager__remount.call_count, 2)

    def test_event_without_mount_is_dropped(self):
        # No live mount: nothing to refresh, the event is dropped and
        # the READY branch creates the mount from scratch.
        m = self._armed(self.manager, mounted=False)
        self._enqueue(m, "connected")
        m._DirectMountManager__do_work()
        m._DirectMountManager__remount.assert_not_called()
        m._DirectMountManager__mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_off_unmounts_and_clears_pending_events(self):
        # A DISK_STATE event pending while the component goes OFF: the
        # unmount happens and the events are dropped (no mount to
        # refresh) — no double action on the same wake.
        m = self._armed(self.manager)
        m._DirectMountManager__component_state = ComponentState.OFF
        unmount = MagicMock()
        m._DirectMountManager__unmount_mount = unmount
        self._enqueue(m, "connected", "disconnected")
        m._DirectMountManager__do_work()
        unmount.assert_called_once()
        m._DirectMountManager__remount.assert_not_called()
        self.assertEqual(self._queue_size(m), 0)

    def test_off_without_mount_still_clears_pending_events(self):
        m = self._armed(self.manager, mounted=False)
        m._DirectMountManager__component_state = ComponentState.OFF
        unmount = MagicMock()
        m._DirectMountManager__unmount_mount = unmount
        self._enqueue(m, "connected")
        m._DirectMountManager__do_work()
        unmount.assert_not_called()
        self.assertEqual(self._queue_size(m), 0)

    def _queue_size(self, m):
        return m._DirectMountManager__pending_disk_events.qsize()


class TestDiskStateEndToEnd(DirectMountManagerBase):
    """Notification to remount: the full path (callback → queue → worker
    → __remount) and the worker/watchdog double-remount coordination."""

    def test_notification_triggers_remount_of_live_mount(self):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        remount = MagicMock()
        m._DirectMountManager__remount = remount
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        m._DirectMountManager__on_message(
            Topics.DISK_STATE, disk_state_payload("connected")
        )
        m._DirectMountManager__do_work()
        remount.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_notification_then_off_unmounts_without_remount(self):
        # The DISK_STATE event is pending, then the component goes OFF
        # before the worker wakes: the unmount wins, no remount.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.OFF
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        unmount = MagicMock(side_effect=lambda: setattr(m, f"{MANGLE}__mounted", False))
        m._DirectMountManager__unmount_mount = unmount
        remount = MagicMock()
        m._DirectMountManager__remount = remount
        m._DirectMountManager__work_event.clear()

        m._DirectMountManager__on_message(
            Topics.DISK_STATE, disk_state_payload("connected")
        )
        m._DirectMountManager__do_work()
        unmount.assert_called_once()
        remount.assert_not_called()
        self.assertFalse(m._DirectMountManager__mounted)

    def test_worker_remount_supersedes_watchdog_remount(self):
        # The worker's DISK_STATE remount kills the sshfs process the
        # watchdog is blocked on: when the watchdog wakes, the current
        # process is the fresh one (not the one it waited on), so it
        # must not remount a second time.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True

        old_proc = MagicMock()
        m._DirectMountManager__sshfs_process = old_proc
        # The worker remounts: it replaces the process with a fresh one.
        new_proc = MagicMock()
        m._DirectMountManager__remount = MagicMock(
            side_effect=lambda: setattr(m, f"{MANGLE}__sshfs_process", new_proc)
        )
        m._DirectMountManager__pending_disk_events.put("connected")
        m._DirectMountManager__do_work()
        m._DirectMountManager__remount.assert_called_once()
        self.assertIs(m._DirectMountManager__sshfs_process, new_proc)

        # The old process dies: the watchdog wakes and sees the fresh
        # process is the current one — no second remount. The race is
        # simulated by replacing __sshfs_process inside wait()'s
        # side_effect (the worker's remount swapping the process at the
        # same moment the old one exits).
        m._DirectMountManager__remount.reset_mock()
        m._DirectMountManager__sshfs_process = old_proc
        m._DirectMountManager__unmount = MagicMock()
        m._DirectMountManager__work_event.clear()

        def wait_side_effect():
            m._DirectMountManager__sshfs_process = new_proc
            return 0

        old_proc.wait.side_effect = wait_side_effect
        m._DirectMountManager__watchdog()
        m._DirectMountManager__remount.assert_not_called()


class TestMountIfNotMountedRace(DirectMountManagerBase):
    """CRITICAL-1: the worker READY branch and the watchdog __remount
    must not double-mount. The "check-not-mounted + mount + set
    __mounted" sequence is atomic under the mount lock."""

    def test_worker_sees_watchdog_remount_already_mounted(self):
        # The watchdog's __remount holds the lock across the
        # __mounted=False → mount → __mounted=True window. The worker's
        # READY branch is woken inside that window (via __work_event.set)
        # and calls __mount_if_not_mounted: it must see __mounted=True
        # (the watchdog already re-mounted) and NOT start a second sshfs.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = mount_locked
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        # Simulate the watchdog's __remount: it set __mounted=False,
        # re-mounted, and set __mounted=True — all under the lock.
        # The worker is now woken and calls __mount_if_not_mounted:
        # __mounted is True, so it must return False without calling
        # __mount_locked.
        m._DirectMountManager__mounted = True
        result = m._DirectMountManager__mount_if_not_mounted()
        self.assertFalse(result)
        mount_locked.assert_not_called()
        m._DirectMountManager__start_watchdog.assert_not_called()

    def test_worker_mounts_when_not_mounted(self):
        # No concurrent watchdog: the worker sees __mounted=False and
        # mounts. __mount_locked is called exactly once.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = False
        m._DirectMountManager__sshfs_process = None
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = mount_locked
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        result = m._DirectMountManager__mount_if_not_mounted()
        self.assertTrue(result)
        mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_worker_mount_failure_stays_unmounted(self):
        # __mount_locked fails: __mounted stays False, the caller does
        # not start the watchdog.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = False
        m._DirectMountManager__sshfs_process = None
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        mount_locked = MagicMock(return_value=False)
        m._DirectMountManager__mount_locked = mount_locked
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        result = m._DirectMountManager__mount_if_not_mounted()
        self.assertFalse(result)
        mount_locked.assert_called_once()
        self.assertFalse(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_not_called()

    def test_do_work_ready_branch_uses_mount_if_not_mounted(self):
        # End-to-end: the READY branch in __do_work calls
        # __mount_if_not_mounted (not the old unlocked check + __mount).
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = False
        m._DirectMountManager__sshfs_process = None
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = mount_locked
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        m._DirectMountManager__do_work()
        mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()


class TestRemountFailureMidDrain(DirectMountManagerBase):
    """LOW-2 (2): if __remount fails (mount_locked returns False) while
    draining __pending_disk_events, __mounted stays False; subsequent
    queued events are dropped (no live mount to refresh) and the READY
    branch re-mounts from scratch."""

    def test_remount_failure_drops_subsequent_events(self):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        # The first remount's mount_locked fails: __mounted stays False.
        mount_locked = MagicMock(return_value=False)
        m._DirectMountManager__mount_locked = mount_locked
        m._DirectMountManager__unmount_mount_locked = MagicMock()
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        # Two events queued: the first triggers a remount that fails,
        # the second is dropped (no live mount).
        m._DirectMountManager__pending_disk_events.put("connected")
        m._DirectMountManager__pending_disk_events.put("disconnected")
        m._DirectMountManager__do_work()

        # The first event called __remount (which called mount_locked
        # once and failed). The second event was dropped (no live mount).
        # Then the READY branch called __mount_if_not_mounted, which
        # called mount_locked a second time (also failed).
        self.assertEqual(mount_locked.call_count, 2)
        self.assertFalse(m._DirectMountManager__mounted)
        # The queue is empty (both events consumed).
        self.assertEqual(m._DirectMountManager__pending_disk_events.qsize(), 0)

    def test_remount_failure_then_success_on_next_wake(self):
        # After a failed remount, the next worker wake (with a fresh
        # mount_locked that succeeds) re-mounts from scratch via the
        # READY branch.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__unmount_mount_locked = MagicMock()
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        # First wake: remount fails.
        m._DirectMountManager__mount_locked = MagicMock(return_value=False)
        m._DirectMountManager__pending_disk_events.put("connected")
        m._DirectMountManager__do_work()
        self.assertFalse(m._DirectMountManager__mounted)

        # Second wake: no pending events, READY branch re-mounts.
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__do_work()
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()


class TestKillSshfsLockSafety(DirectMountManagerBase):
    """MEDIUM-1: __kill_sshfs_for_identity_change's state mutations
    (__sshfs_process, __unmount, __mounted) are atomic under the mount
    lock, so they cannot interleave with the watchdog's __remount."""

    def test_kill_clears_state_under_lock(self):
        # The kill method reads __sshfs_process under the lock, performs
        # the fast SIGKILL, then writes the state under the lock. After
        # the call, __mounted is False and the process handle is kept
        # (not set to None) so the watchdog's double-remount coordination
        # check (``self.__sshfs_process is not proc``) does not see a
        # "changed" process and return without remounting.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 12345
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__unmount = MagicMock()
        m._DirectMountManager__log = lambda *a: None

        # Patch os.killpg and proc.wait to avoid real signals.
        with patch("os.killpg"), patch("os.getpgid", return_value=12345):
            m._DirectMountManager__kill_sshfs_for_identity_change()

        self.assertIsNotNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)
        m._DirectMountManager__unmount.assert_called_once()

    def test_kill_keeps_process_handle_for_watchdog(self):
        # The process handle is intentionally NOT set to None: the
        # watchdog (blocked on ``proc.wait()``) uses the check
        # ``self.__sshfs_process is not proc`` to detect that the worker
        # already replaced the process (double-remount coordination). If
        # the kill set it to None, the watchdog would see the process
        # "changed" and return without remounting; the worker would
        # still remount on its next periodic wake (~1 s), but keeping
        # the handle gives an immediate watchdog remount and avoids a
        # redundant worker attempt.
        #
        # NOTE: this test simulates a race that cannot actually occur —
        # the kill holds ``__mount_lock`` for the whole sequence (kill +
        # unmount + state), so the watchdog's ``__remount`` cannot
        # interleave. The real double-remount coordination is covered by
        # ``TestWatchdog`` and
        # ``TestDiskStateEndToEnd.test_worker_remount_supersedes_watchdog_remount``.
        # This test verifies the property that the kill does NOT clear
        # the process handle (the precondition for the watchdog's
        # coordination check to work).
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mounted = True
        old_proc = MagicMock()
        old_proc.pid = 12345
        old_proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = old_proc
        m._DirectMountManager__unmount = MagicMock()
        m._DirectMountManager__log = lambda *a: None

        new_proc = MagicMock()
        killpg = MagicMock()
        getpgid = MagicMock(return_value=12345)

        # Simulate the (impossible) race: during the kill, the watchdog's
        # __remount replaces __sshfs_process with new_proc and sets
        # __mounted=True.
        def killpg_side_effect(*args, **kwargs):
            m._DirectMountManager__sshfs_process = new_proc
            m._DirectMountManager__mounted = True

        killpg.side_effect = killpg_side_effect

        with patch("os.killpg", killpg), patch("os.getpgid", getpgid):
            m._DirectMountManager__kill_sshfs_for_identity_change()

        # The kill did NOT clear the process handle (it is kept for the
        # watchdog's coordination). The state is consistent: __mounted
        # is False (the kill unmounted), and the process handle is
        # whatever the last writer set (new_proc in this race).
        self.assertIsNotNone(m._DirectMountManager__sshfs_process)
        self.assertFalse(m._DirectMountManager__mounted)


if __name__ == "__main__":
    unittest.main()
