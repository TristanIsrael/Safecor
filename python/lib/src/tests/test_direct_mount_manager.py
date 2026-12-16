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

DOMAIN = "app1"

# The name-mangled prefix of the DirectMountManager private attributes.
MANGLE = "_DirectMountManager"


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
        # The watchdog delegates the whole recovery (kill + unmount +
        # relaunch) to __restart_sshfs (issue #280): patch it to observe
        # the call without running the real kill/unmount/mount.
        restart = MagicMock()
        m._DirectMountManager__restart_sshfs = restart
        m._DirectMountManager__work_event.clear()
        return m, proc, restart

    def test_restart_triggered_on_death(self):
        m, proc, restart = self._setup(ComponentState.READY)
        m._DirectMountManager__watchdog()
        proc.wait.assert_called_once()
        restart.assert_called_once()

    def test_no_restart_when_worker_already_replaced_process(self):
        # Double-remount coordination: the worker's DISK_STATE restart
        # also ends this process and already mounted a fresh one (the
        # current process is no longer the one this watchdog waited on):
        # the watchdog must not restart a second time.
        #
        # The guard compares the process captured at watchdog entry with
        # the current process after wait() returns. The race is simulated
        # by replacing __sshfs_process inside wait()'s side_effect — the
        # same moment the worker's restart would swap the process in a
        # real-thread scenario.
        m, proc, restart = self._setup(ComponentState.READY)
        new_proc = MagicMock()

        def wait_side_effect():
            m._DirectMountManager__sshfs_process = new_proc
            return 0

        proc.wait.side_effect = wait_side_effect
        m._DirectMountManager__watchdog()
        restart.assert_not_called()

    def test_no_restart_when_off(self):
        m, proc, restart = self._setup(ComponentState.OFF)
        m._DirectMountManager__watchdog()
        proc.wait.assert_called_once()
        restart.assert_not_called()
        self.assertTrue(m._DirectMountManager__mounted)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_no_restart_when_disabled(self):
        m, proc, restart = self._setup(ComponentState.READY, disabled=True)
        m._DirectMountManager__watchdog()
        restart.assert_not_called()
        self.assertTrue(m._DirectMountManager__mounted)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_no_restart_when_stopped(self):
        m, proc, restart = self._setup(ComponentState.READY, running=False)
        m._DirectMountManager__watchdog()
        restart.assert_not_called()
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_no_process_is_noop(self):
        m = self.manager
        m._DirectMountManager__work_event.clear()
        m._DirectMountManager__watchdog()
        self.assertFalse(m._DirectMountManager__work_event.is_set())


class TestRestartSshfs(DirectMountManagerBase):
    """__restart_sshfs: the single recovery procedure shared by the
    watchdog (a sshfs death) and the worker (the DISK_STATE events):
    kill the sshfs process group, clean the residual FUSE mount with a
    single best-effort ``fusermount3 -u``, then relaunch sshfs and mount
    (issue #280)."""

    def _armed(self, m):
        """A manager in the "mounted with a live sshfs" state, with the
        side-effecting primitives patched so the sequence is observable."""
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()
        return m, proc

    def _restart(self, m, run_side_effect=None):
        """Runs __restart_sshfs with os.killpg / subprocess.run scripted."""
        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.subprocess, "run", side_effect=run_side_effect) as run,
        ):
            m._DirectMountManager__restart_sshfs()
        return killpg, run

    def test_kill_then_unmount_then_relaunch(self):
        # The full sequence: killpg(SIGKILL) on the session group, one
        # fusermount3 -u on the residual mount, then sshfs relaunch.
        m, proc = self._armed(self.manager)
        killpg, run = self._restart(m, _run_result(0))
        killpg.assert_called_once_with(4242, signal.SIGKILL)
        run.assert_called_once_with(
            ["fusermount3", "-u", Constants.USB_MOUNT_POINT], timeout=10
        )
        m._DirectMountManager__mount_locked.assert_called_once()
        # The old process handle is cleared (the restart mounts a fresh one).
        self.assertIsNone(m._DirectMountManager__sshfs_process)
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()
        # The worker is woken up by the restart.
        self.assertTrue(m._DirectMountManager__work_event.is_set())

    def test_mount_failure_stays_unmounted(self):
        # Mount failure: logged, no watchdog, and the worker retries on
        # its next 1 s wake (__mounted stays False).
        m, proc = self._armed(self.manager)
        m._DirectMountManager__mount_locked = MagicMock(return_value=False)
        self._restart(m, _run_result(0))
        self.assertFalse(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_not_called()

    def test_vchan_script_failure_skips_mount(self):
        # The vchan script cannot be written: no mount attempt at all.
        m, proc = self._armed(self.manager)
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=False)
        self._restart(m, _run_result(0))
        m._DirectMountManager__mount_locked.assert_not_called()
        self.assertFalse(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_not_called()

    def test_fusermount_failure_is_tolerated(self):
        # Best-effort unmount (issue #279/#280): a failing fusermount3 -u
        # (rc != 0) is logged but does not abort the restart — the mount
        # attempt proceeds and detects the conflict.
        m, proc = self._armed(self.manager)
        killpg, run = self._restart(m, _run_result(1))
        killpg.assert_called_once()
        run.assert_called_once()  # still attempted, once, no retry
        m._DirectMountManager__mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()

    def test_fusermount_timeout_is_tolerated(self):
        # A timed-out fusermount3 -u is tolerated the same way.
        m, proc = self._armed(self.manager)
        killpg, run = self._restart(m, subprocess.TimeoutExpired("fusermount3", 10))
        killpg.assert_called_once()
        run.assert_called_once()
        m._DirectMountManager__mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_dead_process_is_not_killed_but_still_unmounted(self):
        # proc.poll() != None (already dead): no killpg, but the residual
        # mount is still cleaned and the relaunch proceeds.
        m, proc = self._armed(self.manager)
        proc.poll.return_value = 1  # dead
        killpg, run = self._restart(m, _run_result(0))
        killpg.assert_not_called()
        run.assert_called_once()
        m._DirectMountManager__mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_no_process_skips_kill_but_still_unmounts(self):
        # __sshfs_process is None (e.g. the process already exited and the
        # handle was cleared): no kill, the residual mount is cleaned.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = None
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()
        killpg, run = self._restart(m, _run_result(0))
        killpg.assert_not_called()
        run.assert_called_once()
        m._DirectMountManager__mount_locked.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_killpg_race_is_tolerated(self):
        # The process disappears between poll() and killpg (ProcessLookup
        # Error): the unmount cleanup still runs.
        m, proc = self._armed(self.manager)
        with (
            patch.object(dmm.os, "killpg", side_effect=ProcessLookupError),
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.subprocess, "run", return_value=_run_result(0)),
            patch.object(
                m, "_DirectMountManager__generate_vchan_script", return_value=True
            ),
            patch.object(
                m, "_DirectMountManager__mount_locked", return_value=True
            ) as mount,
        ):
            m._DirectMountManager__restart_sshfs()
        mount.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_runs_under_mount_lock(self):
        # The whole kill -> unmount -> relaunch sequence holds the mount
        # lock: a concurrent __mount_if_not_mounted cannot interleave.
        m, proc = self._armed(self.manager)
        held = []

        def mount_locked():
            # Inside the mount body the lock must already be held.
            held.append(m._DirectMountManager__mount_lock.locked())
            return True

        m._DirectMountManager__mount_locked = mount_locked
        with (
            patch.object(dmm.os, "killpg"),
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.subprocess, "run", return_value=_run_result(0)),
            patch.object(
                m, "_DirectMountManager__generate_vchan_script", return_value=True
            ),
        ):
            m._DirectMountManager__restart_sshfs()
        self.assertEqual(held, [True])


class TestRestartRaceConditions(DirectMountManagerBase):
    """The two restart races the mount lock and the process-handle
    clearing must close: a watchdog restart superseded by the worker's
    DISK_STATE restart (no double restart), and a restart waiting on the
    lock while the component goes OFF (no transient mount under OFF)."""

    def test_no_second_restart_when_worker_replaced_waited_process(self):
        # Double-restart race: the worker's DISK_STATE restart holds the
        # mount lock and kills the session the watchdog is blocked on.
        # __unmount_mount_locked clears the process handle before the
        # killpg, so when the watchdog wakes up the field already reads
        # None: its identity guard detects the replacement and the watchdog
        # does not restart a second time. The worker's fresh session
        # survives: exactly one kill, one mount, one watchdog.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True

        waiting = threading.Event()  # the watchdog reached proc.wait()
        death = threading.Event()  # the worker's killpg ended the session
        proc1 = MagicMock()
        proc1.pid = 4242
        proc1.poll.return_value = None  # alive

        def wait_side_effect(timeout=None):
            waiting.set()
            death.wait(timeout)
            return -9  # killed by SIGKILL

        proc1.wait.side_effect = wait_side_effect
        m._DirectMountManager__sshfs_process = proc1
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        proc2 = MagicMock()
        proc2.poll.return_value = None

        def mount_locked_side_effect():
            # The real __mount_locked installs the fresh sshfs handle here.
            m._DirectMountManager__sshfs_process = proc2
            return True

        mount_locked = MagicMock(side_effect=mount_locked_side_effect)
        m._DirectMountManager__mount_locked = mount_locked
        start_watchdog = MagicMock()
        m._DirectMountManager__start_watchdog = start_watchdog
        m._DirectMountManager__work_event.clear()

        watchdog_done = threading.Event()

        def run_watchdog():
            m._DirectMountManager__watchdog()
            watchdog_done.set()

        watchdog_thread = threading.Thread(target=run_watchdog, daemon=True)
        watchdog_thread.start()
        self.assertTrue(
            waiting.wait(timeout=5), "the watchdog never reached proc.wait()"
        )

        # The worker's restart holds the mount lock for its whole sequence;
        # its killpg ends the session the watchdog is blocked on.
        with (
            patch.object(
                dmm.os, "killpg", side_effect=lambda *args: death.set()
            ) as killpg,
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.subprocess, "run", return_value=_run_result(0)),
        ):
            restart_thread = threading.Thread(
                target=m._DirectMountManager__restart_sshfs, daemon=True
            )
            restart_thread.start()
            restart_thread.join(timeout=10)
            self.assertFalse(restart_thread.is_alive(), "the worker restart hung")

        # The watchdog woke up on a process it no longer owns (the handle
        # was cleared before the kill): it returned at its guard instead of
        # blocking on the lock and restarting a second time.
        self.assertTrue(
            watchdog_done.wait(timeout=5),
            "the watchdog blocked: it restarted a second time",
        )
        watchdog_thread.join(timeout=5)
        self.assertFalse(watchdog_thread.is_alive())

        # The worker's fresh session survived: one kill, one mount, one
        # watchdog start — no second restart tore it down.
        killpg.assert_called_once_with(4242, signal.SIGKILL)
        mount_locked.assert_called_once()
        start_watchdog.assert_called_once()
        self.assertIs(m._DirectMountManager__sshfs_process, proc2)
        self.assertTrue(m._DirectMountManager__mounted)

    def test_no_mount_when_component_goes_off_while_restart_waits_on_lock(self):
        # OFF-window race: the watchdog's guard is evaluated outside the
        # mount lock. If the component goes OFF while the restart waits on
        # the lock (a DISK_STATE restart in flight), the authoritative
        # re-check under the lock refuses the restart: no transient mount
        # while the component is OFF.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = mount_locked
        start_watchdog = MagicMock()
        m._DirectMountManager__start_watchdog = start_watchdog
        m._DirectMountManager__work_event.clear()

        done = threading.Event()

        def run_restart():
            # expected_proc: the process the watchdog was waiting on.
            m._DirectMountManager__restart_sshfs(expected_proc=proc)
            done.set()

        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.subprocess, "run", return_value=_run_result(0)) as run,
        ):
            lock = m._DirectMountManager__mount_lock
            lock.acquire()  # the restart will block on the lock
            try:
                restart_thread = threading.Thread(target=run_restart, daemon=True)
                restart_thread.start()
                # The component goes OFF after the caller's guard, while
                # the restart is blocked on the lock.
                m._DirectMountManager__component_state = ComponentState.OFF
            finally:
                lock.release()

            restart_thread.join(timeout=5)
            self.assertTrue(done.is_set(), "the restart never returned")

        # The re-check under the lock saw OFF: no kill, no unmount, no
        # mount, no watchdog, and the worker is not woken.
        killpg.assert_not_called()
        run.assert_not_called()
        mount_locked.assert_not_called()
        start_watchdog.assert_not_called()
        self.assertTrue(m._DirectMountManager__mounted)  # untouched
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_restart_refused_under_lock_when_expected_process_replaced(self):
        # The authoritative re-check under the lock — the second line of
        # defense behind the watchdog's fast-path guard: a restart called
        # for a process that is no longer the current one (the worker
        # already replaced it) is abandoned: no kill, no remount of the
        # fresh session.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None
        fresh = MagicMock()  # the process the worker installed in the meantime
        m._DirectMountManager__sshfs_process = fresh
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = mount_locked
        start_watchdog = MagicMock()
        m._DirectMountManager__start_watchdog = start_watchdog
        m._DirectMountManager__work_event.clear()

        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.subprocess, "run", return_value=_run_result(0)) as run,
        ):
            m._DirectMountManager__restart_sshfs(expected_proc=proc)

        # The expected process is no longer the current one: the restart
        # is abandoned before any kill, unmount or mount.
        killpg.assert_not_called()
        run.assert_not_called()
        mount_locked.assert_not_called()
        start_watchdog.assert_not_called()
        self.assertIs(m._DirectMountManager__sshfs_process, fresh)
        self.assertTrue(m._DirectMountManager__mounted)
        self.assertFalse(m._DirectMountManager__work_event.is_set())

    def test_restart_refused_when_stopped_or_disabled(self):
        # The re-check under the lock also refuses a restart while the
        # manager is stopped or the component invalidated (a teardown may
        # race the restart): no kill, no unmount, no mount. Both cases
        # match expected_proc with the current process: guard 1 passes
        # and the second guard (running / disabled) is what refuses.
        m = self.manager
        for running, disabled in ((False, False), (True, True)):
            with self.subTest(running=running, disabled=disabled):
                m._DirectMountManager__running = running
                m._DirectMountManager__disabled = disabled
                m._DirectMountManager__component_state = ComponentState.READY
                m._DirectMountManager__mount_mode = MountMode.RW
                m._DirectMountManager__mounted = True
                proc = MagicMock()
                proc.pid = 4242
                proc.poll.return_value = None
                m._DirectMountManager__sshfs_process = proc
                m._DirectMountManager__generate_vchan_script = MagicMock(
                    return_value=True
                )
                mount_locked = MagicMock(return_value=True)
                m._DirectMountManager__mount_locked = mount_locked
                start_watchdog = MagicMock()
                m._DirectMountManager__start_watchdog = start_watchdog
                m._DirectMountManager__work_event.clear()

                with (
                    patch.object(dmm.os, "killpg") as killpg,
                    patch.object(dmm.os, "getpgid", return_value=4242),
                    patch.object(
                        dmm.subprocess, "run", return_value=_run_result(0)
                    ) as run,
                ):
                    m._DirectMountManager__restart_sshfs(expected_proc=proc)

                killpg.assert_not_called()
                run.assert_not_called()
                mount_locked.assert_not_called()
                start_watchdog.assert_not_called()
                self.assertIs(m._DirectMountManager__sshfs_process, proc)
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
            # Issue #289: the mount point must be readable by the other
            # users of the DomU (requires user_allow_other in /etc/fuse.conf).
            "allow_other",
        ):
            self.assertIn(expected, opts.split(","))

    def test_ro_keeps_allow_other(self):
        # Issue #289: allow_other must survive the ro combination (the
        # DomU users lose access to the mount point without it).
        opts = self._opts(MountMode.RO)
        self.assertIn("allow_other", opts.split(","))
        self.assertEqual(opts.split(",")[-1], "ro")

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
        # Issue #289: pin the content as well — the equality above only
        # proves the wiring, it would still pass if allow_other were
        # dropped from the production opts.
        self.assertIn("allow_other", opts.split(","))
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


class TestNoMountPointProbe(DirectMountManagerBase):
    """The mount body no longer probes the mount point.

    The pre-mount ``mountpoint -q`` guard (and the ``__is_mount_point_busy``
    helper) were removed together with the XenStore identity monitor: the
    residual-mount cleanup is the responsibility of the single recovery
    procedure ``__restart_sshfs`` (kill the session group, then one
    best-effort ``fusermount3 -u``), never of the mount path itself.
    ``__mount_locked`` therefore goes straight to ``Popen`` and lets sshfs
    report a conflict if the point is still busy.
    """

    def _run(self):
        """Runs __mount_locked with subprocess.run scripted to fail if
        called (the mount path must not shell out at all)."""
        m = self.manager
        m._DirectMountManager__mount_mode = MountMode.RW
        proc = MagicMock()
        proc.poll.return_value = None
        with (
            patch.object(dmm.subprocess, "Popen", return_value=proc),
            patch.object(dmm.subprocess, "run") as run,
            patch.object(dmm.time, "sleep"),
            patch.object(dmm.os, "makedirs"),
        ):
            result = m._DirectMountManager__mount_locked()
        return m, result, run

    def test_mount_does_not_shell_out(self):
        # No mountpoint probe, no fusermount: the mount path only spawns
        # sshfs (subprocess.Popen) and never calls subprocess.run. The
        # old guard called ``mountpoint -q`` before Popen; the mount now
        # proceeds unconditionally and lets sshfs report a conflict.
        m, result, run = self._run()
        self.assertTrue(result)
        run.assert_not_called()


class TestUnmount(DirectMountManagerBase):
    """The unmount body: a single SIGKILL of the sshfs session group
    (issue #279: the PID-only kill orphaned the vchan-socket-proxy
    child) and a single best-effort ``fusermount3 -u`` for the residual
    FUSE mount (no lazy-umount fallback chain)."""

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
                side_effect=[_run_result(0)],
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
        # The FUSE cleanup runs exactly once (fusermount3 -u, timeout 10).
        run.assert_called_once_with(
            ["fusermount3", "-u", Constants.USB_MOUNT_POINT], timeout=10
        )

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
        # No live sshfs: no kill, but the residual mount is still cleaned
        # with a single fusermount3 -u.
        m = self.manager
        m._DirectMountManager__mounted = True
        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0)],
            ) as run,
        ):
            m._DirectMountManager__unmount_mount()
        killpg.assert_not_called()
        self.assertFalse(m.is_mounted())
        run.assert_called_once_with(
            ["fusermount3", "-u", Constants.USB_MOUNT_POINT], timeout=10
        )

    def test_fusermount_failure_is_tolerated_without_retry(self):
        # Best-effort semantics (issue #279/#280): a failing fusermount3 -u
        # (rc != 0, e.g. EBUSY) is logged once and never retried — no
        # lazy-umount fallback chain. The mount attempt that follows will
        # detect the conflict.
        m = self.manager
        with (
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(1)],
            ) as run,
            patch.object(dmm.Logger, "warning") as warning,
        ):
            m._DirectMountManager__unmount()  # must not raise
        run.assert_called_once()
        warning.assert_called_once()

    def test_fusermount_timeout_is_tolerated(self):
        # A timed-out fusermount3 -u is tolerated the same way: logged,
        # no retry, no raise.
        m = self.manager
        with (
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("fusermount3", 10),
            ),
            patch.object(dmm.Logger, "warning") as warning,
        ):
            m._DirectMountManager__unmount()  # must not raise
        warning.assert_called_once()

    def test_success_logs_info(self):
        # A successful fusermount3 -u logs at info level.
        m = self.manager
        with (
            patch.object(
                dmm.subprocess,
                "run",
                side_effect=[_run_result(0)],
            ),
            patch.object(dmm.Logger, "info") as info,
            patch.object(dmm.Logger, "warning") as warning,
        ):
            m._DirectMountManager__unmount()
        info.assert_called_once()
        warning.assert_not_called()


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
                side_effect=[_run_result(0)],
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

    def test_routes_retained_component_state(self):
        """Migration: the dedicated retained topic of the component drives
        the same state machine as the legacy discovery response."""
        self.manager._DirectMountManager__on_message(
            f"system/components/{Constants.SAFECOR_DIRECT_MOUNT}/state",
            {"id": Constants.SAFECOR_DIRECT_MOUNT, "state": ComponentState.READY.value},
        )
        self.assertEqual(
            self.manager._DirectMountManager__component_state, ComponentState.READY
        )

    def test_ignores_retained_state_of_other_component(self):
        self.manager._DirectMountManager__on_message(
            "system/components/clamav/state",
            {"id": "ClamAV", "state": ComponentState.READY.value},
        )
        self.assertEqual(
            self.manager._DirectMountManager__component_state, ComponentState.UNKNOWN
        )
        self.assertFalse(self.manager._DirectMountManager__work_event.is_set())

    def test_ignores_malformed_retained_component_state(self):
        # A payload without an id cannot be fed to the helper: it is ignored
        # (the legacy discovery channel keeps working).
        self.manager._DirectMountManager__on_message(
            f"system/components/{Constants.SAFECOR_DIRECT_MOUNT}/state",
            {"label": "no id"},
        )
        self.assertEqual(
            self.manager._DirectMountManager__component_state, ComponentState.UNKNOWN
        )
        self.assertFalse(self.manager._DirectMountManager__work_event.is_set())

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
        # Migration: the dedicated retained topic of the component is also
        # subscribed (the broker delivers the last state on subscription).
        self.assertIn(
            f"system/components/{Constants.SAFECOR_DIRECT_MOUNT}/state", topics
        )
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
    order, one recovery per event (only while the mount is live)."""

    def _armed(self, m, mounted=True):
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = mounted
        m._DirectMountManager__restart_sshfs = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        return m

    def _enqueue(self, m, *states):
        for state in states:
            m._DirectMountManager__pending_disk_events.put(state)

    def test_restarts_per_event_sequentially(self):
        m = self._armed(self.manager)
        self._enqueue(m, "connected", "disconnected")
        m._DirectMountManager__do_work()
        self.assertEqual(m._DirectMountManager__restart_sshfs.call_count, 2)
        self.assertEqual(self._queue_size(m), 0)

    def test_events_preserve_order(self):
        m = self._armed(self.manager)
        self._enqueue(m, "disconnected", "connected")
        m._DirectMountManager__do_work()
        # The recovery is one per event; the queue order is the event
        # order (drained FIFO).
        self.assertEqual(m._DirectMountManager__restart_sshfs.call_count, 2)

    def test_event_without_mount_is_dropped(self):
        # No live mount: nothing to restart, the event is dropped and
        # the READY branch creates the mount from scratch.
        m = self._armed(self.manager, mounted=False)
        self._enqueue(m, "connected")
        m._DirectMountManager__do_work()
        m._DirectMountManager__restart_sshfs.assert_not_called()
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
        m._DirectMountManager__restart_sshfs.assert_not_called()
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
    """Notification to restart: the full path (callback → queue → worker
    → __restart_sshfs) and the worker/watchdog double-restart coordination."""

    def test_notification_triggers_restart_of_live_mount(self):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        restart = MagicMock()
        m._DirectMountManager__restart_sshfs = restart
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        m._DirectMountManager__on_message(
            Topics.DISK_STATE, disk_state_payload("connected")
        )
        m._DirectMountManager__do_work()
        restart.assert_called_once()
        self.assertTrue(m._DirectMountManager__mounted)

    def test_notification_then_off_unmounts_without_restart(self):
        # The DISK_STATE event is pending, then the component goes OFF
        # before the worker wakes: the unmount wins, no restart.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.OFF
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        unmount = MagicMock(side_effect=lambda: setattr(m, f"{MANGLE}__mounted", False))
        m._DirectMountManager__unmount_mount = unmount
        restart = MagicMock()
        m._DirectMountManager__restart_sshfs = restart
        m._DirectMountManager__work_event.clear()

        m._DirectMountManager__on_message(
            Topics.DISK_STATE, disk_state_payload("connected")
        )
        m._DirectMountManager__do_work()
        unmount.assert_called_once()
        restart.assert_not_called()
        self.assertFalse(m._DirectMountManager__mounted)

    def test_worker_restart_supersedes_watchdog_restart(self):
        # The worker's DISK_STATE restart kills the sshfs process the
        # watchdog is blocked on: when the watchdog wakes, the current
        # process is the fresh one (not the one it waited on), so it
        # must not restart a second time.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True

        old_proc = MagicMock()
        m._DirectMountManager__sshfs_process = old_proc
        # The worker restarts: it replaces the process with a fresh one.
        new_proc = MagicMock()
        restart = MagicMock(
            side_effect=lambda: setattr(m, f"{MANGLE}__sshfs_process", new_proc)
        )
        m._DirectMountManager__restart_sshfs = restart
        m._DirectMountManager__pending_disk_events.put("connected")
        m._DirectMountManager__do_work()
        restart.assert_called_once()
        self.assertIs(m._DirectMountManager__sshfs_process, new_proc)

        # The old process dies: the watchdog wakes and sees the fresh
        # process is the current one — no second restart. The race is
        # simulated by replacing __sshfs_process inside wait()'s
        # side_effect (the worker's restart swapping the process at the
        # same moment the old one exits).
        restart.reset_mock()
        m._DirectMountManager__sshfs_process = old_proc
        m._DirectMountManager__work_event.clear()

        def wait_side_effect():
            m._DirectMountManager__sshfs_process = new_proc
            return 0

        old_proc.wait.side_effect = wait_side_effect
        m._DirectMountManager__watchdog()
        restart.assert_not_called()


class TestMountIfNotMountedRace(DirectMountManagerBase):
    """CRITICAL-1: the worker READY branch and the watchdog __restart_sshfs
    must not double-mount. The "check-not-mounted + mount + set
    __mounted" sequence is atomic under the mount lock."""

    def test_worker_sees_watchdog_restart_already_mounted(self):
        # The watchdog's __restart_sshfs holds the lock across the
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

        # Simulate the watchdog's __restart_sshfs: it set __mounted=False,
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


class TestRestartFailureMidDrain(DirectMountManagerBase):
    """LOW-2 (2): if __restart_sshfs fails (mount_locked returns False)
    while draining __pending_disk_events, __mounted stays False;
    subsequent queued events are dropped (no live mount to restart) and
    the READY branch re-mounts from scratch."""

    def test_restart_failure_drops_subsequent_events(self):
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        # The real __unmount_mount_locked sets __mounted=False; mock it
        # with the same observable effect (the kill itself is irrelevant
        # here: the mount attempt is what fails).
        m._DirectMountManager__unmount_mount_locked = MagicMock(
            side_effect=lambda: setattr(m, f"{MANGLE}__mounted", False)
        )
        # The restart's mount_locked fails: __mounted stays False.
        mount_locked = MagicMock(return_value=False)
        m._DirectMountManager__mount_locked = mount_locked
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        # Two events queued: the first triggers a restart that fails,
        # the second is dropped (no live mount).
        m._DirectMountManager__pending_disk_events.put("connected")
        m._DirectMountManager__pending_disk_events.put("disconnected")
        m._DirectMountManager__do_work()

        # The first event called __restart_sshfs (which called
        # mount_locked once and failed). The second event was dropped
        # (no live mount). Then the READY branch called
        # __mount_if_not_mounted, which called mount_locked a second time
        # (also failed).
        self.assertEqual(mount_locked.call_count, 2)
        self.assertFalse(m._DirectMountManager__mounted)
        # The queue is empty (both events consumed).
        self.assertEqual(m._DirectMountManager__pending_disk_events.qsize(), 0)

    def test_restart_failure_then_success_on_next_wake(self):
        # After a failed restart, the next worker wake (with a fresh
        # mount_locked that succeeds) re-mounts from scratch via the
        # READY branch.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        m._DirectMountManager__sshfs_process = MagicMock()
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__unmount_mount_locked = MagicMock(
            side_effect=lambda: setattr(m, f"{MANGLE}__mounted", False)
        )
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__work_event.clear()

        # First wake: the restart's mount fails.
        m._DirectMountManager__mount_locked = MagicMock(return_value=False)
        m._DirectMountManager__pending_disk_events.put("connected")
        m._DirectMountManager__do_work()
        self.assertFalse(m._DirectMountManager__mounted)

        # Second wake: no pending events, READY branch re-mounts.
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__do_work()
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()


class TestRestartSshfsLockSafety(DirectMountManagerBase):
    """MEDIUM-1: __restart_sshfs's state mutations (kill, unmount,
    __sshfs_process, __mounted) are atomic under the mount lock: the
    worker's READY branch (__mount_if_not_mounted) and the watchdog
    cannot interleave a mount with the restart sequence."""

    def test_restart_holds_mount_lock_across_sequence(self):
        # The mount lock (a non-reentrant threading.Lock) is held for the
        # whole sequence (kill + unmount + relaunch): a non-blocking
        # acquire from inside the sequence must fail, proving that no
        # other actor (the worker's READY branch, the watchdog) can
        # interleave a mount with the restart.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 12345
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__unmount = MagicMock()
        m._DirectMountManager__log = lambda *a: None
        m._DirectMountManager__start_watchdog = MagicMock()

        lock = m._DirectMountManager__mount_lock
        lock_state = []

        def vchan_side_effect():
            # Mid-sequence: the lock must already be held by the restart.
            lock_state.append(lock.acquire(blocking=False))
            return True

        m._DirectMountManager__generate_vchan_script = vchan_side_effect
        new_proc = MagicMock()

        def mount_locked_side_effect():
            # Still mid-sequence: the lock must still be held.
            lock_state.append(lock.acquire(blocking=False))
            setattr(m, f"{MANGLE}__sshfs_process", new_proc)
            return True

        m._DirectMountManager__mount_locked = mount_locked_side_effect

        # Patch os.killpg to avoid real signals.
        with patch("os.killpg"), patch("os.getpgid", return_value=12345):
            m._DirectMountManager__restart_sshfs()

        # Two observations mid-sequence, both with the lock held (the
        # non-blocking acquires returned False).
        self.assertEqual(lock_state, [False, False])
        # The sequence completed under the lock: fresh process, mounted,
        # watchdog started.
        self.assertIs(m._DirectMountManager__sshfs_process, new_proc)
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()

    def test_mount_if_not_mounted_blocks_during_restart(self):
        # The READY branch's __mount_if_not_mounted cannot mount while the
        # restart holds the lock: it blocks until the restart completes,
        # then sees __mounted=True and returns without starting a second
        # sshfs.
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = MountMode.RW
        m._DirectMountManager__mounted = False
        # A MagicMock process whose poll() returns a non-None value: the
        # kill is skipped (no real signal to send), the rest of the
        # sequence runs unchanged.
        m._DirectMountManager__sshfs_process = MagicMock()
        m._DirectMountManager__unmount = MagicMock()
        m._DirectMountManager__log = lambda *a: None
        m._DirectMountManager__start_watchdog = MagicMock()
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)

        restart_started = threading.Event()
        release = threading.Event()
        result = []

        def vchan_side_effect():
            restart_started.set()
            release.wait(timeout=5)
            return True

        m._DirectMountManager__generate_vchan_script = vchan_side_effect

        def restart_thread():
            m._DirectMountManager__restart_sshfs()

        t = threading.Thread(target=restart_thread, daemon=True)
        t.start()
        self.assertTrue(restart_started.wait(timeout=5))

        # The restart is mid-sequence (lock held): the worker's READY
        # branch would block on __mount_if_not_mounted.
        done = threading.Event()

        def worker():
            result.append(m._DirectMountManager__mount_if_not_mounted())
            done.set()

        w = threading.Thread(target=worker, daemon=True)
        w.start()
        # Give the worker time to block on the lock: it must NOT complete
        # while the restart is mid-sequence.
        self.assertFalse(done.wait(timeout=0.3))

        release.set()
        t.join(timeout=5)
        w.join(timeout=5)

        # The restart completed and mounted; the worker then saw
        # __mounted=True and did not mount a second time.
        self.assertEqual(result, [False])
        m._DirectMountManager__mount_locked.assert_called_once()


####
# Remount event (Topics.DIRECT_MOUNT_STATE): every successful mount
# publishes a remounted event with a monotonic generation, so consumers
# holding a stale view of the mount point (e.g. a bind mount inside an
# LXC container, established once at container start) can detect the
# remount and refresh it.


class TestRemountEvent(DirectMountManagerBase):
    """The remount event published on Topics.DIRECT_MOUNT_STATE after
    every successful mount (initial and restart): payload contract,
    monotonic generation, and the never-break-the-mount guarantee."""

    def _remount_events(self) -> list:
        """The (topic, payload) pairs published on the remount topic."""
        return [
            c.args
            for c in self.api.publish.call_args_list
            if c.args[0] == Topics.DIRECT_MOUNT_STATE
        ]

    def _mount_setup(self, mode: MountMode = MountMode.RO) -> DirectMountManager:
        m = self.manager
        m._DirectMountManager__running = True
        m._DirectMountManager__component_state = ComponentState.READY
        m._DirectMountManager__mount_mode = mode
        m._DirectMountManager__generate_vchan_script = MagicMock(return_value=True)
        m._DirectMountManager__mount_locked = MagicMock(return_value=True)
        m._DirectMountManager__start_watchdog = MagicMock()
        return m

    def _armed_restart_setup(self) -> DirectMountManager:
        """A manager in the "mounted with a live sshfs" state, with the
        side-effecting primitives patched so the restart sequence is
        observable (as in TestRestartSshfs)."""
        m = self._mount_setup(MountMode.RW)
        m._DirectMountManager__mounted = True
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None  # alive
        m._DirectMountManager__sshfs_process = proc
        m._DirectMountManager__work_event.clear()
        return m

    def _restart(self, m):
        """Runs __restart_sshfs with os.killpg / subprocess.run scripted."""
        with (
            patch.object(dmm.os, "killpg") as killpg,
            patch.object(dmm.os, "getpgid", return_value=4242),
            patch.object(dmm.subprocess, "run", return_value=_run_result(0)),
        ):
            m._DirectMountManager__restart_sshfs()
        return killpg

    def test_initial_mount_publishes_remount_event(self):
        m = self._mount_setup(MountMode.RO)
        self.assertTrue(m._DirectMountManager__mount_if_not_mounted())
        events = self._remount_events()
        self.assertEqual(len(events), 1)
        _topic, payload = events[0]
        self.assertEqual(
            payload,
            {
                "event": "remounted",
                "mount_point": Constants.USB_MOUNT_POINT,
                "mode": "ro",
                "generation": 1,
            },
        )

    def test_restart_publishes_incremented_generation(self):
        # Two consecutive successful restarts: the generation is strictly
        # monotonic (1, then 2) — one event per successful remount.
        m = self._armed_restart_setup()
        self._restart(m)
        self._restart(m)
        generations = [
            payload["generation"] for _topic, payload in self._remount_events()
        ]
        self.assertEqual(generations, [1, 2])
        self.assertEqual(m._DirectMountManager__mount_generation, 2)

    def test_no_event_on_mount_failure(self):
        m = self._mount_setup(MountMode.RO)
        m._DirectMountManager__mount_locked = MagicMock(return_value=False)
        self.assertFalse(m._DirectMountManager__mount_if_not_mounted())
        self.assertEqual(self._remount_events(), [])
        self.assertEqual(m._DirectMountManager__mount_generation, 0)

    def test_no_event_on_restart_failure(self):
        m = self._armed_restart_setup()
        m._DirectMountManager__mount_locked = MagicMock(return_value=False)
        self._restart(m)
        self.assertEqual(self._remount_events(), [])
        self.assertEqual(m._DirectMountManager__mount_generation, 0)

    def test_no_event_when_component_off(self):
        m = self._mount_setup(MountMode.RO)
        m._DirectMountManager__component_state = ComponentState.OFF
        m._DirectMountManager__unmount_mount = MagicMock()
        m._DirectMountManager__do_work()
        self.assertEqual(self._remount_events(), [])

    def test_no_event_when_disabled(self):
        m = self._mount_setup(MountMode.RO)
        m._DirectMountManager__disabled = True
        m.stop = MagicMock()
        m._DirectMountManager__do_work()
        m.stop.assert_called_once()
        self.assertEqual(self._remount_events(), [])

    def test_publish_happens_under_mount_lock(self):
        # The generation increment and the publish are atomic with respect
        # to the other mount paths: the publish runs with the mount lock
        # held.
        m = self._mount_setup(MountMode.RO)
        held = []

        def publish_side_effect(topic, payload):
            held.append(m._DirectMountManager__mount_lock.locked())

        self.api.publish.side_effect = publish_side_effect
        m._DirectMountManager__mount_if_not_mounted()
        self.assertEqual(held, [True])

    def test_publish_failure_does_not_break_initial_mount(self):
        # The publish must never break the mount flow: a failing publish
        # (broker gone) is logged and swallowed, the mount stays in place.
        m = self._mount_setup(MountMode.RO)
        self.api.publish.side_effect = RuntimeError("broker gone")
        self.assertTrue(m._DirectMountManager__mount_if_not_mounted())
        self.assertTrue(m._DirectMountManager__mounted)
        # The generation was still incremented (the mount succeeded).
        self.assertEqual(m._DirectMountManager__mount_generation, 1)

    def test_publish_failure_does_not_break_restart(self):
        m = self._armed_restart_setup()
        self.api.publish.side_effect = RuntimeError("broker gone")
        self._restart(m)
        self.assertTrue(m._DirectMountManager__mounted)
        m._DirectMountManager__start_watchdog.assert_called_once()
        self.assertEqual(m._DirectMountManager__mount_generation, 1)


if __name__ == "__main__":
    unittest.main()
