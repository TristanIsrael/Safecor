"""Unit tests for SysUsbController.

Covers the SFTP channel logic of the direct USB mount (the module-level
functions integrated from the former safecor-vchan-sftp script) and the
``safecor_direct_mount`` component state machine.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import fcntl
import json
import os
import shlex
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from safecor import ComponentState, Constants, MountMode, Topics
from safecor import _sys_usb_controller as suc
from safecor._sys_usb_controller import SysUsbController

MANGLED = "_SysUsbController"


def make_context():
    """A sandbox context with the Alpine 3.24 values."""
    return suc.SandboxContext(
        setpriv="/bin/setpriv",
        setpriv_libs=["/usr/lib/libeconf.so.0", "/usr/lib/libcap-ng.so.0"],
        passwd=suc.SANDBOX_PASSWD,
        bwrap="/usr/bin/bwrap",
    )


class TestSftpChannelFunctions(unittest.TestCase):
    """The SFTP channel logic (module-level functions of the controller)."""

    def test_constants(self):
        self.assertEqual(suc.SFTP_ROOT, "/media/usb")
        self.assertEqual(suc.SFTP_SERVER, "/usr/lib/ssh/sftp-server")
        self.assertEqual(suc.MUSL_LOADER, "/lib/ld-musl-x86_64.so.1")
        self.assertEqual(suc.SFTP_USER, "svc-sys-usb-sftp")
        self.assertEqual(suc.SFTP_RUNTIME_DIR, "/var/run/safecor/direct-mount")
        self.assertEqual(
            suc.SANDBOX_PASSWD,
            "/var/run/safecor/direct-mount/sftp-sandbox-passwd",
        )
        self.assertEqual(suc.SANDBOX_WRAPPER_DIR, "/usr/lib/safecor/tmp")
        self.assertEqual(
            suc.DM_CHANNELS_HELPER, "/usr/lib/safecor/bin/safecor-dm-channels.py"
        )

    def test_parse_direct_mount_domains(self):
        response = {
            "domains": [
                {"name": "sys-usb", "direct_mount": False},
                {"name": "app1", "direct_mount": {"mode": "ro"}},
                {"name": "app2", "direct_mount": {"mode": "rw"}},
            ]
        }
        self.assertEqual(
            suc.parse_direct_mount_domains(response),
            [("app1", MountMode.RO), ("app2", MountMode.RW)],
        )

    def test_parse_direct_mount_domains_falsy_is_disabled(self):
        # A falsy direct_mount (False, None, {}) is "not enabled", as in the
        # DirectMountManager reference implementation.
        response = {
            "domains": [
                {"name": "app1", "direct_mount": {}},
                {"name": "app2", "direct_mount": None},
            ]
        }
        self.assertEqual(suc.parse_direct_mount_domains(response), [])

    def test_parse_direct_mount_domains_invalid_mode_defaults_to_rw(self):
        response = {"domains": [{"name": "app1", "direct_mount": {"mode": "weird"}}]}
        self.assertEqual(
            suc.parse_direct_mount_domains(response), [("app1", MountMode.RW)]
        )

    def test_parse_direct_mount_domains_non_dict_defaults_to_rw(self):
        response = {"domains": [{"name": "app1", "direct_mount": True}]}
        self.assertEqual(
            suc.parse_direct_mount_domains(response), [("app1", MountMode.RW)]
        )

    def test_parse_direct_mount_domains_empty(self):
        self.assertEqual(suc.parse_direct_mount_domains({}), [])
        self.assertEqual(suc.parse_direct_mount_domains({"domains": []}), [])

    def test_sftp_server_args_rw(self):
        self.assertEqual(suc.sftp_server_args(MountMode.RW), ["-u", "077"])

    def test_sftp_server_args_ro(self):
        self.assertEqual(suc.sftp_server_args(MountMode.RO), ["-u", "077", "-R"])

    def test_sftp_credentials(self):
        with mock.patch.object(suc.pwd, "getpwnam") as m:
            m.return_value = mock.Mock(pw_uid=1002, pw_gid=2000)
            self.assertEqual(suc.sftp_credentials(), (1002, 2000))
            m.assert_called_once_with("svc-sys-usb-sftp")

    def test_sftp_credentials_missing_account(self):
        with mock.patch.object(suc.pwd, "getpwnam", side_effect=KeyError):
            with self.assertRaises(KeyError):
                suc.sftp_credentials()

    def test_bwrap_args_rw(self):
        self.assertEqual(
            suc.bwrap_args(MountMode.RW, 1002, 2000, make_context()),
            [
                "/usr/bin/bwrap",
                "--tmpfs",
                "/",
                "--dir",
                "/media/usb",
                "--bind",
                "/media/usb",
                "/media/usb",
                "--dir",
                "/etc",
                "--ro-bind",
                "/var/run/safecor/direct-mount/sftp-sandbox-passwd",
                "/etc/passwd",
                "--dir",
                "/bin",
                "--ro-bind",
                "/bin/setpriv",
                "/bin/setpriv",
                "--dir",
                "/lib",
                "--ro-bind",
                "/lib/ld-musl-x86_64.so.1",
                "/lib/ld-musl-x86_64.so.1",
                "--dir",
                "/usr",
                "--dir",
                "/usr/lib",
                "--ro-bind",
                "/usr/lib/libeconf.so.0",
                "/usr/lib/libeconf.so.0",
                "--ro-bind",
                "/usr/lib/libcap-ng.so.0",
                "/usr/lib/libcap-ng.so.0",
                "--dir",
                "/usr/lib/ssh",
                "--ro-bind",
                "/usr/lib/ssh/sftp-server",
                "/usr/lib/ssh/sftp-server",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CAP_SETUID",
                "--cap-add",
                "CAP_SETGID",
                "--cap-add",
                "CAP_SETPCAP",
                "--dev",
                "/dev",
                "--unshare-pid",
                "--unshare-ipc",
                "--unshare-uts",
                "--unshare-net",
                "--die-with-parent",
                "--chdir",
                "/media/usb",
                "--",
                "/bin/setpriv",
                "--reuid",
                "1002",
                "--regid",
                "2000",
                "--clear-groups",
                "--no-new-privs",
                "/usr/lib/ssh/sftp-server",
                "-u",
                "077",
            ],
        )

    def test_bwrap_args_ro(self):
        # The only deltas between the RO and the RW command lines are the
        # read-only bind of /media/usb and the -R sftp-server argument.
        rw = suc.bwrap_args(MountMode.RW, 1002, 2000, make_context())
        ro = suc.bwrap_args(MountMode.RO, 1002, 2000, make_context())
        self.assertEqual(ro[:5], rw[:5])
        self.assertEqual(ro[5:8], ["--ro-bind", "/media/usb", "/media/usb"])
        self.assertEqual(ro[8:-1], rw[8:])
        self.assertEqual(ro[-1], "-R")

    def test_parse_ldd_output(self):
        # A setpriv 2.42 (util-linux) ldd output on a musl system.
        output = (
            "\tld-linux-x86-64.so.2 => /lib/ld-musl-x86_64.so.1 (0x7f0000000000)\n"
            "\tlibcap-ng.so.0 => /usr/lib/libcap-ng.so.0 (0x7f0000001000)\n"
            "\tlibeconf.so.0 => /usr/lib/libeconf.so.0 (0x7f0000002000)\n"
            "\tlibc.musl-x86_64.so.1 => /lib/ld-musl-x86_64.so.1 "
            "(0x7f0000003000)\n"
            "\tlibmissing.so.0 => not found\n"
        )
        self.assertEqual(
            suc.parse_ldd_output(output),
            ["/usr/lib/libcap-ng.so.0", "/usr/lib/libeconf.so.0"],
        )

    def test_parse_ldd_output_skips_musl_and_dedups(self):
        output = (
            "\tlibfoo.so.0 => /usr/lib/libfoo.so.0 (0x1)\n"
            "\tlibfoo.so.0 => /usr/lib/libfoo.so.0 (0x1)\n"
            "\tlibc.so.0 => /lib/libc.so.0 (0x2)\n"
            "statically linked\n"
        )
        self.assertEqual(
            suc.parse_ldd_output(output),
            ["/usr/lib/libfoo.so.0", "/lib/libc.so.0"],
        )

    def test_parse_ldd_output_empty(self):
        self.assertEqual(suc.parse_ldd_output(""), [])
        self.assertEqual(suc.parse_ldd_output("statically linked\n"), [])

    def test_setpriv_library_paths(self):
        ldd_output = (
            "\tld-linux-x86-64.so.2 => /lib/ld-musl-x86_64.so.1 (0x1)\n"
            "\tlibcap-ng.so.0 => /usr/lib/libcap-ng.so.0 (0x2)\n"
        )
        with mock.patch.object(
            suc.subprocess, "run", return_value=mock.Mock(stdout=ldd_output)
        ) as m:
            self.assertEqual(
                suc.setpriv_library_paths("/bin/setpriv"),
                ["/usr/lib/libcap-ng.so.0"],
            )
            m.assert_called_once()
            self.assertEqual(m.call_args.args[0], ["ldd", "/bin/setpriv"])

    def test_bind_dirs(self):
        self.assertEqual(
            suc.bind_dirs(
                ["/etc/passwd", "/usr/lib/ssh/sftp-server", "/usr/lib/libfoo.so.0"]
            ),
            ["/etc", "/usr", "/usr/lib", "/usr/lib/ssh"],
        )

    def test_bind_dirs_shallow_and_empty(self):
        self.assertEqual(suc.bind_dirs(["/setpriv"]), [])
        self.assertEqual(suc.bind_dirs([]), [])

    def test_write_sandbox_passwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "safecor" / "passwd")
            result = suc.write_sandbox_passwd(1002, 2000, path)
            self.assertEqual(result, path)
            self.assertEqual(
                Path(path).read_text(),
                "svc-sys-usb-sftp:x:1002:2000::/:/sbin/nologin\n",
            )
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o644)

    def test_sandbox_wrapper_path(self):
        self.assertEqual(
            suc.sandbox_wrapper_path("app1"),
            "/usr/lib/safecor/tmp/sandbox-app1",
        )

    def test_write_sandbox_wrapper(self):
        with mock.patch.object(
            suc, "SANDBOX_WRAPPER_DIR", tempfile.mkdtemp()
        ) as tmpdir:
            path = suc.write_sandbox_wrapper(
                "app1", ["/usr/bin/bwrap", "--ro-bind", "/tmp/my bwrap", "/"]
            )
            self.assertEqual(path, f"{tmpdir}/sandbox-app1")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o755)
            content = Path(path).read_text()
            self.assertTrue(content.startswith("#!/bin/sh\nexec "))
            # Verify the argument with a space is shlex-quoted
            self.assertIn(shlex.quote("/tmp/my bwrap"), content)

    def test_stop_sftp_channel_removes_wrapper(self):
        with (
            mock.patch.object(suc, "SANDBOX_WRAPPER_DIR", tempfile.mkdtemp()) as tmpdir,
            mock.patch("safecor._sys_usb_controller.subprocess.run"),
        ):
            # Create a wrapper file
            wrapper_path = os.path.join(tmpdir, "sandbox-app1")
            Path(wrapper_path).touch()
            self.assertTrue(Path(wrapper_path).exists())
            suc.stop_sftp_channel("app1")
            self.assertFalse(Path(wrapper_path).exists())

    def test_stop_sftp_channel_no_wrapper_ok(self):
        with (
            mock.patch.object(suc, "SANDBOX_WRAPPER_DIR", tempfile.mkdtemp()),
            mock.patch("safecor._sys_usb_controller.subprocess.run"),
        ):
            # No wrapper to remove — should not raise
            suc.stop_sftp_channel("app1")

    def test_start_sftp_channel_uses_short_address(self):
        with (
            mock.patch.object(suc, "SANDBOX_WRAPPER_DIR", tempfile.mkdtemp()) as tmpdir,
            mock.patch("safecor._sys_usb_controller.subprocess.run") as run_mock,
        ):
            suc.start_sftp_channel(
                "app1",
                domid=5,
                mode=MountMode.RW,
                uid=1002,
                gid=2000,
                ctx=make_context(),
            )
            # Check that the socat start command uses the short wrapper address
            # start_sftp_channel calls subprocess.run twice: once for socat,
            # once for vchan-socket-proxy. We filter for the socat call.
            socat_calls = [
                c
                for c in run_mock.call_args_list
                if any("/usr/bin/socat" in str(a) for a in c.args)
            ]
            self.assertEqual(len(socat_calls), 1)
            argv = socat_calls[0].args[0]
            # The EXEC address should be short (wrapper path)
            exec_addr = [a for a in argv if a.startswith("EXEC:")]
            self.assertEqual(len(exec_addr), 1)
            self.assertIn(f'EXEC:"{tmpdir}/sandbox-app1"', exec_addr)
            # The full bwrap command should NOT be in argv
            full_cmd = " ".join(argv)
            self.assertNotIn("/usr/bin/bwrap --tmpfs", full_cmd)
            # The wrapper file should exist and contain the full command
            wrapper_path = os.path.join(tmpdir, "sandbox-app1")
            self.assertTrue(Path(wrapper_path).exists())
            content = Path(wrapper_path).read_text()
            self.assertIn("/usr/bin/bwrap --tmpfs", content)


class TestSftpChannelLocking(unittest.TestCase):
    """Per-channel lock of the SFTP channel (un)start (issue #279).

    start_sftp_channel / stop_sftp_channel are serialized by an exclusive
    flock on ``{SFTP_RUNTIME_DIR}/vchan-<name>.lock``; the start re-checks
    the channel liveness under the lock (skip when the requested domid
    already owns the channel, re-pin restart otherwise).
    """

    def _classify(self, argv):
        """Classify one start-stop-daemon argv: stop / socat / vchan."""
        if "--stop" in argv:
            return "stop"
        if "/usr/bin/socat" in argv:
            return "socat"
        if "/usr/bin/vchan-socket-proxy" in argv:
            return "vchan"
        return "other"

    def _alive_channel(self, runtime):
        """Fake a live channel (pidfiles naming this process + socket)."""
        pid = os.getpid()
        Path(f"{runtime}/socat-app1.pid").write_text(f"{pid}\n")
        Path(f"{runtime}/vchan-app1.pid").write_text(f"{pid}\n")
        Path(f"{runtime}/vchan-app1.sock").touch()

    def test_concurrent_starts_are_serialized(self):
        """Two concurrent starts of the same channel collapse into
        contiguous, non-interleaved stop/start blocks (the lock
        serializes the whole stop+start sequence)."""
        with (
            tempfile.TemporaryDirectory() as runtime,
            tempfile.TemporaryDirectory() as wrappers,
            mock.patch.object(suc, "SFTP_RUNTIME_DIR", runtime),
            mock.patch.object(suc, "SANDBOX_WRAPPER_DIR", wrappers),
        ):
            calls = []
            calls_lock = threading.Lock()
            barrier = threading.Barrier(2)

            def fake_run(argv, **kwargs):
                with calls_lock:
                    calls.append(list(argv))
                time.sleep(0.02)  # widen the race window
                return mock.Mock(returncode=0)

            def worker():
                barrier.wait()
                suc.start_sftp_channel(
                    "app1",
                    domid=5,
                    mode=MountMode.RW,
                    uid=1002,
                    gid=2000,
                    ctx=make_context(),
                )

            with mock.patch(
                "safecor._sys_usb_controller.subprocess.run",
                side_effect=fake_run,
            ):
                threads = [threading.Thread(target=worker) for _ in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()

            self.assertEqual(len(calls), 8)
            # Each block (the first 4 calls and the last 4) must be a
            # contiguous stop/start sequence: no interleaving.
            for block in (calls[:4], calls[4:]):
                self.assertEqual(
                    [self._classify(argv) for argv in block],
                    ["stop", "stop", "socat", "vchan"],
                )

    def test_start_skips_when_already_alive_same_domid(self):
        """A live channel with the requested domid is not restarted: only
        the (ineffective) stop runs and the skip is logged."""
        with (
            tempfile.TemporaryDirectory() as runtime,
            tempfile.TemporaryDirectory() as wrappers,
            tempfile.TemporaryDirectory() as logs,
            mock.patch.object(suc, "SFTP_RUNTIME_DIR", runtime),
            mock.patch.object(suc, "SANDBOX_WRAPPER_DIR", wrappers),
            mock.patch.object(suc, "SFTP_CHANNEL_LOG", f"{logs}/direct-mount.log"),
        ):
            self._alive_channel(runtime)
            # The stop does not take the channel down: the live processes
            # keep running (os.remove is inert for the socket).
            with (
                mock.patch("os.remove"),
                mock.patch(
                    "os.path.exists",
                    side_effect=lambda p: p.startswith("/proc/") or p.endswith(".sock"),
                ),
                mock.patch("safecor._sys_usb_controller.subprocess.run") as run_mock,
                mock.patch.object(suc, "channel_vchan_domid", return_value=5),
            ):
                suc.start_sftp_channel(
                    "app1",
                    domid=5,
                    mode=MountMode.RW,
                    uid=1002,
                    gid=2000,
                    ctx=make_context(),
                )
            argvs = [c.args[0] for c in run_mock.call_args_list]
            self.assertEqual([self._classify(a) for a in argvs], ["stop", "stop"])
            log_content = Path(f"{logs}/direct-mount.log").read_text()
            self.assertIn("skipping start", log_content)

    def test_start_restarts_when_alive_with_other_domid(self):
        """A live channel pinned to another domid is stopped again and
        restarted (re-pin): stop x2 (first stop, retry stop) then start."""
        with (
            tempfile.TemporaryDirectory() as runtime,
            tempfile.TemporaryDirectory() as wrappers,
            mock.patch.object(suc, "SFTP_RUNTIME_DIR", runtime),
            mock.patch.object(suc, "SANDBOX_WRAPPER_DIR", wrappers),
        ):
            self._alive_channel(runtime)
            with (
                mock.patch("os.remove"),
                mock.patch(
                    "os.path.exists",
                    side_effect=lambda p: p.startswith("/proc/") or p.endswith(".sock"),
                ),
                mock.patch("safecor._sys_usb_controller.subprocess.run") as run_mock,
                mock.patch.object(suc, "channel_vchan_domid", return_value=7),
            ):
                suc.start_sftp_channel(
                    "app1",
                    domid=5,
                    mode=MountMode.RW,
                    uid=1002,
                    gid=2000,
                    ctx=make_context(),
                )
            argvs = [c.args[0] for c in run_mock.call_args_list]
            self.assertEqual(
                [self._classify(a) for a in argvs],
                ["stop", "stop", "stop", "stop", "socat", "vchan"],
            )

    def test_stop_sftp_channel_serialized_by_lock(self):
        """stop_sftp_channel holds the per-channel lock while stopping."""
        with (
            tempfile.TemporaryDirectory() as runtime,
            tempfile.TemporaryDirectory() as wrappers,
            mock.patch.object(suc, "SFTP_RUNTIME_DIR", runtime),
            mock.patch.object(suc, "SANDBOX_WRAPPER_DIR", wrappers),
            mock.patch("safecor._sys_usb_controller._do_stop_sftp_channel") as stop,
            mock.patch("safecor._sys_usb_controller.fcntl.flock") as flock,
        ):
            suc.stop_sftp_channel("app1")
            stop.assert_called_once_with("app1")
            self.assertEqual(
                [c.args[1] for c in flock.call_args_list],
                [fcntl.LOCK_EX, fcntl.LOCK_UN],
            )

    def test_acquire_channel_lock_returns_none_without_runtime_dir(self):
        """A missing runtime directory degrades to no lock (None)."""
        with mock.patch.object(
            suc, "SFTP_RUNTIME_DIR", "/nonexistent/safecor/direct-mount"
        ):
            self.assertIsNone(suc._acquire_channel_lock("app1"))

    def test_acquire_channel_lock_flock_failure_returns_none(self):
        """A flock failure degrades to no lock (None, fd closed)."""
        with (
            tempfile.TemporaryDirectory() as runtime,
            mock.patch.object(suc, "SFTP_RUNTIME_DIR", runtime),
            mock.patch("safecor._sys_usb_controller.fcntl.flock", side_effect=OSError),
            mock.patch("safecor._sys_usb_controller.os.close") as close,
        ):
            self.assertIsNone(suc._acquire_channel_lock("app1"))
            close.assert_called_once()

    def test_release_channel_lock(self):
        """None is a no-op; a real fd is unlocked and closed."""
        suc._release_channel_lock(None)  # must not raise
        with (
            tempfile.TemporaryDirectory() as runtime,
            mock.patch("safecor._sys_usb_controller.fcntl.flock") as flock,
        ):
            fd = os.open(f"{runtime}/vchan-app1.lock", os.O_CREAT | os.O_RDWR, 0o644)
            with mock.patch("safecor._sys_usb_controller.os.close") as close:
                suc._release_channel_lock(fd)
            flock.assert_called_once_with(fd, fcntl.LOCK_UN)
            close.assert_called_once_with(fd)


class TestDirectMountComponentState(unittest.TestCase):
    """The safecor_direct_mount component published by the controller."""

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)

    def test_initial_states(self):
        self.assertEqual(
            self.controller._SysUsbController__controller_state,
            ComponentState.READY,
        )
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        self.assertEqual(self.controller._SysUsbController__sftp_channels, [])

    def _published_states(self) -> dict:
        self.assertEqual(self.mqtt_client.publish.call_count, 1)
        topic, payload = self.mqtt_client.publish.call_args.args
        self.assertEqual(topic, f"{Topics.DISCOVER_COMPONENTS}/response")
        return {comp["id"]: comp["state"] for comp in payload["components"]}

    def test_publish_component_states_carries_direct_mount_state(self):
        self.controller._SysUsbController__publish_component_states()
        states = self._published_states()
        self.assertEqual(states[Constants.SAFECOR_DISK_CONTROLLER], "ready")
        self.assertEqual(states[Constants.SAFECOR_INPUT_CONTROLLER], "ready")
        self.assertEqual(states[Constants.SAFECOR_DIRECT_MOUNT], "starting")

    def test_handle_discover_components_reports_current_state(self):
        self.controller._SysUsbController__handle_discover_components()
        self.assertEqual(
            self._published_states()[Constants.SAFECOR_DIRECT_MOUNT], "starting"
        )

    def test_set_direct_mount_state_publishes(self):
        self.controller._SysUsbController__set_direct_mount_state(ComponentState.READY)
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )
        self.assertEqual(
            self._published_states()[Constants.SAFECOR_DIRECT_MOUNT], "ready"
        )


class TestMyConfigOneShot(unittest.TestCase):
    """The one-shot my_config query of the channel thread."""

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)

    def test_on_mqtt_message_routes_my_config_response(self):
        payload = {
            "domains": [
                {"name": "sys-usb", "direct_mount": False},
                {"name": "app1", "direct_mount": {"mode": "ro"}},
            ]
        }
        self.controller._SysUsbController__on_mqtt_message(
            f"{Topics.MY_CONFIG}/response", payload
        )
        self.assertEqual(self.controller._SysUsbController__my_config_result, payload)
        self.assertTrue(self.controller._SysUsbController__my_config_event.is_set())

    def test_on_mqtt_message_ignores_filtered_response(self):
        # A response filtered for another domain never lists sys-usb
        # itself: it is not the one we asked for.
        payload = {"domains": [{"name": "app1", "direct_mount": {"mode": "ro"}}]}
        self.controller._SysUsbController__on_mqtt_message(
            f"{Topics.MY_CONFIG}/response", payload
        )
        self.assertIsNone(self.controller._SysUsbController__my_config_result)
        self.assertFalse(self.controller._SysUsbController__my_config_event.is_set())

    def test_on_mqtt_message_rejects_malformed_response(self):
        # A malformed payload (a non-dict domain entry) must not raise in
        # the MQTT callback: the response is not accepted, so the
        # in-flight query times out and the topology stays unknown.
        payload = {"domains": [42], "direct_mount_domains": ["app1"]}
        self.controller._SysUsbController__on_mqtt_message(
            f"{Topics.MY_CONFIG}/response", payload
        )
        self.assertIsNone(self.controller._SysUsbController__my_config_result)
        self.assertFalse(self.controller._SysUsbController__my_config_event.is_set())

    def test_accept_my_config_response(self):
        full = {
            "domains": [
                {"name": "sys-usb", "direct_mount": False},
                {"name": "app1", "direct_mount": {"mode": "rw"}},
            ]
        }
        filtered = {"domains": [{"name": "app1", "direct_mount": {"mode": "rw"}}]}
        self.assertTrue(
            self.controller._SysUsbController__accept_my_config_response(full)
        )
        self.assertFalse(
            self.controller._SysUsbController__accept_my_config_response(filtered)
        )

    def test_accept_my_config_response_malformed_not_accepted(self):
        # A malformed payload (a non-dict domain entry) must not raise:
        # it is not a definitive answer, the topology stays unknown.
        malformed = {"domains": [42], "direct_mount_domains": ["app1"]}
        self.assertFalse(
            self.controller._SysUsbController__accept_my_config_response(malformed)
        )
        non_iterable = {"domains": "app1", "direct_mount_domains": []}
        self.assertFalse(
            self.controller._SysUsbController__accept_my_config_response(non_iterable)
        )

    def test_accept_my_config_response_with_direct_mount_domains(self):
        # Full topology WITH direct_mount_domains → accepted.
        full = {
            "domains": [
                {"name": "sys-usb"},
                {"name": "saphir-av-clamav"},
                {"name": "saphir-av-eset"},
            ],
            "direct_mount_domains": ["saphir-av-clamav", "saphir-av-eset"],
        }
        self.assertTrue(
            self.controller._SysUsbController__accept_my_config_response(full)
        )

    def test_accept_my_config_response_filtered_for_sysusb_rejected(self):
        # The bug: response filtered for sys-usb (no other domains in
        # domains, but direct_mount_domains still global) → rejected.
        filtered = {
            "domains": [{"name": "sys-usb"}],
            "direct_mount_domains": ["saphir-av-clamav", "saphir-av-eset"],
        }
        self.assertFalse(
            self.controller._SysUsbController__accept_my_config_response(filtered)
        )

    def test_accept_my_config_response_filtered_for_other_domain_rejected(self):
        # Filtered for a non-sys-usb direct-mount domain → rejected
        # (no sys-usb in domains).
        filtered = {
            "domains": [{"name": "saphir-av-clamav"}],
            "direct_mount_domains": ["saphir-av-clamav", "saphir-av-eset"],
        }
        self.assertFalse(
            self.controller._SysUsbController__accept_my_config_response(filtered)
        )

    def test_accept_my_config_response_no_direct_mount_domains_accepted(self):
        # Degenerate case: no direct-mount domains in topology, empty
        # list → accepted (parses to empty pair list — correct).
        empty = {
            "domains": [{"name": "sys-usb"}],
            "direct_mount_domains": [],
        }
        self.assertTrue(
            self.controller._SysUsbController__accept_my_config_response(empty)
        )

    def test_query_direct_mount_domains(self):
        # The query clears its state, publishes the request and waits for
        # the routed response: the mock publish simulates that response
        # (as __on_mqtt_message does in production).
        def publish(topic, payload):
            self.assertEqual(topic, f"{Topics.MY_CONFIG}/request")
            self.assertEqual(payload, {})
            self.controller._SysUsbController__my_config_result = {
                "domains": [{"name": "app1", "direct_mount": {"mode": "ro"}}]
            }
            self.controller._SysUsbController__my_config_event.set()

        self.mqtt_client.publish = mock.Mock(side_effect=publish)
        self.assertEqual(
            self.controller._SysUsbController__query_direct_mount_domains(),
            [("app1", MountMode.RO)],
        )
        self.mqtt_client.publish.assert_called_once()

    def test_query_direct_mount_domains_timeout(self):
        with mock.patch.object(
            self.controller._SysUsbController__my_config_event,
            "wait",
            return_value=False,
        ):
            self.assertIsNone(
                self.controller._SysUsbController__query_direct_mount_domains()
            )

    def test_query_response_routed_from_another_thread(self):
        # The response arrives on the MQTT callback thread while the query
        # waits on the channel thread (the production handoff; the lock pins
        # the shared fields to the in-flight query).
        def publish(topic, payload):
            def route():
                time.sleep(0.05)  # the MQTT round-trip
                self.controller._SysUsbController__on_mqtt_message(
                    f"{Topics.MY_CONFIG}/response",
                    {
                        "domains": [
                            {"name": "sys-usb", "direct_mount": False},
                            {"name": "app1", "direct_mount": {"mode": "ro"}},
                        ]
                    },
                )

            threading.Thread(target=route, daemon=True).start()

        self.mqtt_client.publish = mock.Mock(side_effect=publish)
        result = self.controller._SysUsbController__query_direct_mount_domains()
        self.assertEqual(result, [("app1", MountMode.RO)])

    def test_query_lock_pins_in_flight_query(self):
        # While a query is in flight, the shared fields are owned by it: a
        # concurrent caller blocks on the lock instead of issuing a
        # duplicate request.
        lock = self.controller._SysUsbController__my_config_query_lock
        in_flight = {"domains": [{"name": "app1", "direct_mount": {"mode": "rw"}}]}
        started = threading.Event()

        def second_query():
            started.set()
            self.controller._SysUsbController__query_direct_mount_domains()

        with mock.patch.object(
            self.controller._SysUsbController__my_config_event,
            "wait",
            return_value=True,
        ):
            lock.acquire()
            try:
                # The in-flight query owns the shared fields:
                self.controller._SysUsbController__my_config_result = in_flight
                thread = threading.Thread(target=second_query, daemon=True)
                thread.start()
                self.assertTrue(started.wait(2))
                # Give the second query time to reach the lock, then check
                # it is still blocked: no duplicate request was published.
                deadline = time.monotonic() + 0.5
                while time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertFalse(self.mqtt_client.publish.called)
                self.assertIs(
                    self.controller._SysUsbController__my_config_result, in_flight
                )
            finally:
                lock.release()
            thread.join(5)
            # Once released, the second query ran its own (single) request.
            self.mqtt_client.publish.assert_called_once()


class TestStartDirectMountChannels(unittest.TestCase):
    """The channel start pass (dedicated thread)."""

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)
        self.controller._SysUsbController__run_channels_helper = mock.MagicMock(
            return_value=True
        )

    def test_query_failed_stays_starting(self):
        """Timeout → STARTING, cache stays UNKNOWN (None), no query repeated.

        The unknown state must not be conflated with a known empty topology:
        the supervisor keeps retrying the query (reconciliation armed).
        """
        with mock.patch.object(
            SysUsbController,
            "_SysUsbController__query_direct_mount_domains",
            return_value=None,
        ):
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        self.assertIsNone(self.controller._SysUsbController__direct_mount_pairs)
        self.controller._SysUsbController__run_channels_helper.assert_not_called()

    def test_zero_domains_ready(self):
        """Known empty topology → READY immediately, cache is [] (not None)."""
        with mock.patch.object(
            SysUsbController,
            "_SysUsbController__query_direct_mount_domains",
            return_value=[],
        ):
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )
        self.assertEqual(self.controller._SysUsbController__direct_mount_pairs, [])
        self.controller._SysUsbController__run_channels_helper.assert_not_called()

    def test_missing_domid_skipped_still_ready(self):
        """Missing domid (timeout) → channel skipped, component stays STARTING."""
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW)],
            ),
            mock.patch("safecor._sys_usb_controller.XenStore") as xs,
        ):
            xs.return_value.read.return_value = None
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        self.controller._SysUsbController__run_channels_helper.assert_not_called()

    def test_normal_case_starts_channels(self):
        """All channels start and pass liveness → READY."""
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW), ("app2", MountMode.RO)],
            ),
            mock.patch("safecor._sys_usb_controller.XenStore"),
            mock.patch("os.path.exists", return_value=True),
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
            mock.patch("time.sleep"),
        ):
            # Pre-seed the domid cache: the watch-driven __wait_for_domid
            # returns the cached value immediately (no polling).
            self.controller._SysUsbController__channels_domids = {
                "app1": 5,
                "app2": 6,
            }
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )
        self.assertEqual(
            self.controller._SysUsbController__sftp_channels, ["app1", "app2"]
        )
        self.assertEqual(
            self.controller._SysUsbController__run_channels_helper.call_args_list,
            [
                mock.call(
                    {
                        "action": "start",
                        "name": "app1",
                        "domid": 5,
                        "mode": "rw",
                    }
                ),
                mock.call(
                    {
                        "action": "start",
                        "name": "app2",
                        "domid": 6,
                        "mode": "ro",
                    }
                ),
            ],
        )

    def test_helper_failure_channel_not_tracked(self):
        """Helper failure → channel skipped, component stays STARTING."""
        self.controller._SysUsbController__run_channels_helper.return_value = False
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW)],
            ),
            mock.patch("safecor._sys_usb_controller.XenStore") as xs,
        ):
            xs.return_value.read.return_value = "5"
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        self.assertEqual(self.controller._SysUsbController__sftp_channels, [])


class TestChannelsHelper(unittest.TestCase):
    """The doas invocation of the root channels helper."""

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)

    def test_run_channels_helper_success(self):
        with mock.patch(
            "safecor._sys_usb_controller.subprocess.run",
            return_value=mock.Mock(returncode=0, stderr=""),
        ) as run:
            ok = self.controller._SysUsbController__run_channels_helper(
                {"action": "start", "name": "app1", "domid": 5, "mode": "rw"}
            )
        self.assertTrue(ok)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[0], "/usr/bin/doas")
        self.assertEqual(cmd[1], suc.DM_CHANNELS_HELPER)
        self.assertEqual(
            json.loads(cmd[2]),
            {"action": "start", "name": "app1", "domid": 5, "mode": "rw"},
        )

    def test_run_channels_helper_failure(self):
        with mock.patch(
            "safecor._sys_usb_controller.subprocess.run",
            return_value=mock.Mock(returncode=1, stderr="boom"),
        ):
            ok = self.controller._SysUsbController__run_channels_helper(
                {"action": "stop", "name": "app1"}
            )
        self.assertFalse(ok)

    def test_run_channels_helper_oserror(self):
        with mock.patch(
            "safecor._sys_usb_controller.subprocess.run",
            side_effect=OSError("doas not found"),
        ):
            ok = self.controller._SysUsbController__run_channels_helper(
                {"action": "stop", "name": "app1"}
            )
        self.assertFalse(ok)

    def test_stop_direct_mount_channels(self):
        self.controller._SysUsbController__sftp_channels = ["app1", "app2"]
        with mock.patch.object(
            SysUsbController,
            "_SysUsbController__run_channels_helper",
            return_value=True,
        ) as helper:
            self.controller._SysUsbController__stop_direct_mount_channels()
        self.assertEqual(
            helper.call_args_list,
            [
                mock.call({"action": "stop", "name": "app1"}),
                mock.call({"action": "stop", "name": "app2"}),
            ],
        )
        self.assertEqual(self.controller._SysUsbController__sftp_channels, [])


class TestShutdown(unittest.TestCase):
    """The OFF state on stop (best-effort channel stop)."""

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)

    def test_stop(self):
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__stop_direct_mount_channels",
            ) as stop_channels,
            mock.patch("safecor._sys_usb_controller.InputsDaemon"),
        ):
            self.controller.stop()
        self.assertFalse(self.controller._SysUsbController__can_run)
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.OFF,
        )
        stop_channels.assert_called_once()


class TestStartChannelsAllOrNothingReady(unittest.TestCase):
    """F1: READY only when ALL channels are started and verified alive."""

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)
        self.controller._SysUsbController__run_channels_helper = mock.MagicMock(
            return_value=True
        )
        # Patch the wait_for_domid so domid resolution is instant.
        self.controller._SysUsbController__wait_for_domid = mock.Mock(return_value=5)

    def test_all_channels_fail_helper(self):
        """All helper calls fail → component stays STARTING."""
        self.controller._SysUsbController__run_channels_helper.return_value = False
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW), ("app2", MountMode.RO)],
            ),
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__log_channel_event",
            ),
        ):
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        # No channels tracked (all failed)
        self.assertEqual(self.controller._SysUsbController__sftp_channels, [])

    def test_partial_failure(self):
        """1 of 2 domains fails → component stays STARTING."""
        self.controller._SysUsbController__run_channels_helper.side_effect = [
            False,  # app1 fails
            True,  # app2 succeeds
        ]
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW), ("app2", MountMode.RO)],
            ),
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists") as mock_exists,
            mock.patch("pathlib.Path.read_text") as mock_read,
        ):
            # Make liveness verification pass for app2 (the one that succeeded)
            mock_exists.return_value = True
            mock_read.return_value = "9999\n"
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        # Only app2 should be tracked
        self.assertEqual(self.controller._SysUsbController__sftp_channels, ["app2"])

    def test_all_channels_verified_alive(self):
        """All channels start and pass liveness → READY."""
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW), ("app2", MountMode.RO)],
            ),
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists") as mock_exists,
            mock.patch("pathlib.Path.read_text") as mock_read,
            mock.patch("time.sleep"),
        ):
            mock_exists.return_value = True
            mock_read.return_value = "9999\n"
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )
        self.assertEqual(
            self.controller._SysUsbController__sftp_channels,
            ["app1", "app2"],
        )

    def test_domid_returns_none_then_value(self):
        """Domid appears after a delay: the bounded wait finds it.

        Simulates __wait_for_domid eventually resolving a domid (3) for
        "app1", exercising the all-or-nothing READY logic.
        """
        # Reset the setUp mock's call count so assertion works.
        self.controller._SysUsbController__run_channels_helper.reset_mock()
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW)],
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__wait_for_domid",
                return_value=3,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
            mock.patch("time.sleep"),
        ):
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )
        self.controller._SysUsbController__run_channels_helper.assert_called_once_with(
            {"action": "start", "name": "app1", "domid": 3, "mode": "rw"}
        )

    def test_empty_pairs_ready(self):
        """Empty pairs → READY (backward compatible)."""
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[],
            ),
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__log_channel_event",
            ),
        ):
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )

    def test_liveness_verification_passes(self):
        """Pidfiles exist, procs alive, socket exists → verification passes."""
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW)],
            ),
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists") as mock_exists,
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
            mock.patch("time.sleep"),
        ):
            mock_exists.return_value = True
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )

    def test_liveness_verification_fails_missing_socket(self):
        """Socket doesn't exist → liveness fails → channel not tracked."""
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW)],
            ),
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists") as mock_exists,
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
            mock.patch("time.sleep"),
        ):
            # pidfile procs exist, but vchan socket doesn't
            mock_exists.side_effect = lambda p: not p.endswith(".sock")
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        self.assertEqual(self.controller._SysUsbController__sftp_channels, [])

    def test_liveness_verification_fails_missing_pidfile(self):
        """Pidfile doesn't exist → liveness fails."""
        with (
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__query_direct_mount_domains",
                return_value=[("app1", MountMode.RW)],
            ),
            mock.patch.object(
                SysUsbController,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists") as mock_exists,
            mock.patch("pathlib.Path.read_text", side_effect=FileNotFoundError),
            mock.patch("time.sleep"),
        ):
            mock_exists.return_value = True
            self.controller._SysUsbController__start_direct_mount_channels()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        self.assertEqual(self.controller._SysUsbController__sftp_channels, [])


# ---------------------------------------------------------------------------
# Supervisor thread tests (ADR 0006 — self-heal after domain self-restart)
# ---------------------------------------------------------------------------


class TestChannelSupervisor(unittest.TestCase):
    """Unit tests for the SFTP channel supervisor thread."""

    def setUp(self):
        self.mqtt = mock.MagicMock()
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)
        self.controller._SysUsbController__can_run = True

    # --- __update_cached_domids ----------------------------------------

    def test_update_cached_domids_arms_watch(self):
        """__update_cached_domids registers a XenStore watch (no periodic reads)."""
        with mock.patch.object(suc, "XenStore") as xs:
            self.controller._SysUsbController__update_cached_domids(
                [("sys-usb", MountMode.RW)]
            )
        # A watch is registered, not a read.
        xs.return_value.monitor.assert_called_once()
        xs.return_value.read.assert_not_called()

    def test_update_cached_domids_ignores_none(self):
        """None domid → last known value kept, not deleted."""
        self.controller._SysUsbController__channels_domids = {"sys-usb": 10}
        with mock.patch.object(suc, "XenStore"):
            self.controller._SysUsbController__update_cached_domids(
                [("sys-usb", MountMode.RW)]
            )
        # Value unchanged (watch callback would update it).
        self.assertEqual(
            self.controller._SysUsbController__channels_domids,
            {"sys-usb": 10},
        )

    def test_update_cached_domids_updates_on_difference(self):
        """Different domid → updated in cache (via watch callback)."""
        self.controller._SysUsbController__channels_domids = {"sys-usb": 10}
        with mock.patch.object(suc, "XenStore") as xs:
            self.controller._SysUsbController__update_cached_domids(
                [("sys-usb", MountMode.RW)]
            )
            # Simulate the watch callback delivering a new domid.
            callback = xs.return_value.monitor.call_args[0][3]
            callback("20")
        self.assertEqual(
            self.controller._SysUsbController__channels_domids,
            {"sys-usb": 20},
        )

    def test_update_cached_domids_skips_unchanged(self):
        """Same domid → no write-back (watch callback would keep it)."""
        self.controller._SysUsbController__channels_domids = {"sys-usb": 10}
        with mock.patch.object(suc, "XenStore") as xs:
            self.controller._SysUsbController__update_cached_domids(
                [("sys-usb", MountMode.RW)]
            )
            # Simulate the watch callback delivering the same domid.
            callback = xs.return_value.monitor.call_args[0][3]
            callback("10")
        self.assertEqual(
            self.controller._SysUsbController__channels_domids,
            {"sys-usb": 10},
        )

    def test_update_cached_domids_no_domains(self):
        """No direct_mount domains → no watch registered."""
        with mock.patch.object(suc, "XenStore") as xs:
            self.controller._SysUsbController__update_cached_domids([])
        xs.return_value.monitor.assert_not_called()
        self.assertEqual(self.controller._SysUsbController__channels_domids, {})

    # --- __is_channel_alive -------------------------------------------

    def test_is_channel_alive_all_present(self):
        """Both pidfiles + socket present → True."""
        with (
            mock.patch("os.path.exists", return_value=True),
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
        ):
            self.assertTrue(
                self.controller._SysUsbController__is_channel_alive("app1", 10)
            )

    def test_is_channel_alive_missing_socket(self):
        """Socket missing → False."""
        with (
            mock.patch("os.path.exists", side_effect=lambda p: not p.endswith(".sock")),
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
        ):
            self.assertFalse(
                self.controller._SysUsbController__is_channel_alive("app1", 10)
            )

    def test_is_channel_alive_missing_pidfile(self):
        """Pidfile missing → False."""
        with (
            mock.patch("os.path.exists", return_value=True),
            mock.patch("pathlib.Path.read_text", side_effect=FileNotFoundError),
        ):
            self.assertFalse(
                self.controller._SysUsbController__is_channel_alive("app1", 10)
            )

    def test_is_channel_alive_dead_process(self):
        """Pidfile exists but /proc/<pid> missing → False."""
        with (
            mock.patch(
                "os.path.exists",
                side_effect=lambda p: p != "/proc/9999" and not p.endswith(".sock"),
            ),
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
        ):
            self.assertFalse(
                self.controller._SysUsbController__is_channel_alive("app1", 10)
            )

    # --- __reconcile_channels -----------------------------------------

    def test_reconcile_starts_missing_channel(self):
        """Domain in cache but not in sftp_channels → channel started.

        The channel is alive with the cached domid (no re-pin, no restart):
        only the missing-channel start branch must fire.
        """
        self.controller._SysUsbController__channels_domids = {"app1": 10}
        self.controller._SysUsbController__sftp_channels = []
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__get_channel_domid",
                return_value=10,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            self.assertIn("app1", self.controller._SysUsbController__sftp_channels)
            # Helper was called for the missing channel.
            call_list = (
                self.controller._SysUsbController__run_channels_helper.call_args_list
            )
            self.assertEqual(len(call_list), 1)
            self.assertEqual(call_list[0][0][0]["action"], "start")

    def test_reconcile_restarts_dead_channel(self):
        """Dead channel → restarted with cached domid, no duplicate entry."""
        self.controller._SysUsbController__channels_domids = {"app1": 10}
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=False,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            # Only one entry (no duplicate from append).
            self.assertEqual(self.controller._SysUsbController__sftp_channels, ["app1"])
            # Verify the call spec includes mode.
            call_spec = (
                self.controller._SysUsbController__run_channels_helper.call_args_list[
                    0
                ][0][0]
            )
            self.assertEqual(call_spec["action"], "start")
            self.assertEqual(call_spec["domid"], 10)
            self.assertEqual(call_spec["mode"], "rw")

    def test_reconcile_two_ticks_healthy_no_extra_calls(self):
        """Two consecutive ticks with healthy channel → no duplicate entries."""
        self.controller._SysUsbController__channels_domids = {"app1": 10}
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__get_channel_domid",
                return_value=10,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            # Tick 1: healthy → no action.
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            count_after_1 = (
                self.controller._SysUsbController__run_channels_helper.call_count
            )
            # Tick 2: healthy → no extra calls.
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            count_after_2 = (
                self.controller._SysUsbController__run_channels_helper.call_count
            )
            self.assertEqual(count_after_1, 0)
            self.assertEqual(count_after_2, 0)
            self.assertEqual(self.controller._SysUsbController__sftp_channels, ["app1"])

    def test_reconcile_supervisor_order_update_before_reconcile(self):
        """update, reconcile and ready run in that order on a tick."""
        order = []
        # The topology is known (the startup query answered): no query is
        # issued on the tick.
        self.controller._SysUsbController__direct_mount_pairs = [("app1", MountMode.RW)]

        def patched_update(pairs):
            order.append("update")
            # Stop the loop after the first tick.
            self.controller._SysUsbController__can_run = False

        def patched_reconcile(pairs):
            order.append("reconcile")

        def patched_ready(pairs):
            order.append("ready")

        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__update_cached_domids",
                side_effect=patched_update,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__reconcile_channels",
                side_effect=patched_reconcile,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__check_direct_mount_ready",
                side_effect=patched_ready,
            ),
            mock.patch("time.sleep"),
        ):
            self.controller._SysUsbController__channel_supervisor()
            self.assertEqual(order, ["update", "reconcile", "ready"])

    # --- __get_channel_domid --------------------------------------------

    def test_get_channel_domid_success(self):
        """Parses cmdline → returns the domid after 'server'."""
        cmdline = b"vchan-socket-proxy\x00-m\x00server\x0042\x00/local/foo\x00/tmp/sock"
        with (
            mock.patch("pathlib.Path.read_text", return_value="100\n"),
            mock.patch("os.path.exists", return_value=True),
            mock.patch("pathlib.Path.read_bytes", return_value=cmdline),
        ):
            result = self.controller._SysUsbController__get_channel_domid("app1")
            self.assertEqual(result, 42)

    def test_get_channel_domid_process_gone(self):
        """/proc/<pid> missing → None."""
        with (
            mock.patch("pathlib.Path.read_text", return_value="9999\n"),
            mock.patch("os.path.exists", return_value=False),
        ):
            result = self.controller._SysUsbController__get_channel_domid("app1")
            self.assertIsNone(result)

    def test_get_channel_domid_pidfile_bad(self):
        """Corrupt pidfile → None."""
        with mock.patch("pathlib.Path.read_text", return_value="not-a-pid\n"):
            result = self.controller._SysUsbController__get_channel_domid("app1")
            self.assertIsNone(result)

    def test_get_channel_domid_no_server_token(self):
        """No 'server' token in cmdline → None."""
        cmdline = b"vchan-socket-proxy\x00-m\x00client\x0042\x00/local/foo\x00/tmp/sock"
        with (
            mock.patch("pathlib.Path.read_text", return_value="100\n"),
            mock.patch("os.path.exists", return_value=True),
            mock.patch("pathlib.Path.read_bytes", return_value=cmdline),
        ):
            result = self.controller._SysUsbController__get_channel_domid("app1")
            self.assertIsNone(result)

    # --- __reconcile_channels: re-pin ----------------------------------

    def test_reconcile_repin_on_domid_change(self):
        """Alive channel with stale cmdline domid → re-pin with new domid."""
        self.controller._SysUsbController__channels_domids = {"app1": 42}
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__get_channel_domid",
                return_value=10,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            # Exactly one call (re-pin), no append to sftp_channels
            self.assertEqual(
                self.controller._SysUsbController__run_channels_helper.call_count, 1
            )
            self.assertEqual(self.controller._SysUsbController__sftp_channels, ["app1"])
            call_spec = (
                self.controller._SysUsbController__run_channels_helper.call_args_list[
                    0
                ][0][0]
            )
            self.assertEqual(call_spec["domid"], 42)
            self.assertEqual(call_spec["mode"], "rw")

    def test_reconcile_repin_no_action_when_matching(self):
        """Alive channel with matching cmdline domid → no helper call."""
        self.controller._SysUsbController__channels_domids = {"app1": 42}
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__get_channel_domid",
                return_value=42,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            self.assertEqual(
                self.controller._SysUsbController__run_channels_helper.call_count, 0
            )

    def test_reconcile_repin_unparseable_cmdline_restart(self):
        """Unparseable cmdline → treated as dead → restart."""
        self.controller._SysUsbController__channels_domids = {"app1": 42}
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__get_channel_domid",
                return_value=None,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            self.assertEqual(
                self.controller._SysUsbController__run_channels_helper.call_count, 1
            )

    def test_reconcile_dead_channel_includes_mode(self):
        """Dead-channel restart includes the mode from topology."""
        self.controller._SysUsbController__channels_domids = {"app1": 10}
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=False,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RO)]
            )
            call_spec = (
                self.controller._SysUsbController__run_channels_helper.call_args_list[
                    0
                ][0][0]
            )
            self.assertEqual(call_spec["action"], "start")
            self.assertEqual(call_spec["domid"], 10)
            self.assertEqual(call_spec["mode"], "ro")

    def test_reconcile_default_mode_rw(self):
        """When mode is absent from topology, defaults to 'rw'."""
        self.controller._SysUsbController__channels_domids = {"app1": 10}
        self.controller._SysUsbController__sftp_channels = ["app1"]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=False,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__run_channels_helper",
                return_value=True,
            ),
            mock.patch.object(
                self.controller,
                "_SysUsbController__log_channel_event",
            ),
            mock.patch("os.path.exists", return_value=True),
        ):
            self.controller._SysUsbController__reconcile_channels(
                [("app1", MountMode.RW)]
            )
            call_spec = (
                self.controller._SysUsbController__run_channels_helper.call_args_list[
                    0
                ][0][0]
            )
            self.assertEqual(call_spec["mode"], "rw")


class TestChannelSupervisorPairCache(unittest.TestCase):
    """The supervisor tick over the pair cache (F2, issue #275).

    The my_config query is one-shot (NFR-3): while the topology is unknown
    (``__direct_mount_pairs is None``) the supervisor issues exactly one
    query per tick; once a definitive answer is cached (possibly empty) it is
    never queried again and every tick reconciles from the cache.
    """

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)

    def _mock_tick_steps(self):
        """Mocks the tick steps (update, reconcile, ready) for counting."""
        self.controller._SysUsbController__update_cached_domids = mock.Mock()
        self.controller._SysUsbController__reconcile_channels = mock.Mock()
        self.controller._SysUsbController__check_direct_mount_ready = mock.Mock()

    def test_unknown_topology_one_query_per_tick(self):
        """(a) While unknown: one my_config query per tick, never duplicated."""
        self._mock_tick_steps()
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__query_direct_mount_domains",
                return_value=None,
            ) as query,
            mock.patch("time.sleep"),
        ):
            # Tick 1: timeout → warning, sleep, no reconciliation.
            self.controller._SysUsbController__can_run = True
            self._run_supervisor_ticks(1)
            self.assertEqual(query.call_count, 1)
            self.assertIsNone(self.controller._SysUsbController__direct_mount_pairs)
            self.controller._SysUsbController__update_cached_domids.assert_not_called()
            self.controller._SysUsbController__reconcile_channels.assert_not_called()

    def test_query_returns_none_on_unparseable_answer(self):
        """(m-1) The answer is accepted (sys-usb listed, every
        direct_mount_domains covered) but cannot be parsed (a domain
        entry without a "name"): the query returns None — the topology
        stays unknown, no garbage pair leaks."""
        payload = {
            "domains": [
                {"name": "sys-usb"},
                {"direct_mount": {"mode": "ro"}},
            ],
            "direct_mount_domains": ["sys-usb"],
        }

        def publish(topic, arg):
            self.controller._SysUsbController__on_mqtt_message(
                f"{Topics.MY_CONFIG}/response", payload
            )

        self.mqtt_client.publish = mock.Mock(side_effect=publish)
        with (
            mock.patch.object(suc, "MY_CONFIG_QUERY_TIMEOUT", 0.05),
            mock.patch.object(self.controller, "_SysUsbController__log_channel_event"),
        ):
            pairs = self.controller._SysUsbController__query_direct_mount_domains()
        self.assertIsNone(pairs)
        self.assertIsNone(self.controller._SysUsbController__direct_mount_pairs)

    def test_malformed_answer_supervisor_retries(self):
        """(m-1) Dom0 answers a malformed payload ("domains": [42]): the
        response is not accepted, the query times out, the cache stays
        unknown, the supervisor survives the malformed answer and
        re-queries on the next tick — no READY with garbage."""
        self._mock_tick_steps()
        self.controller._SysUsbController__direct_mount_state = ComponentState.STARTING

        def publish(topic, arg):
            # Dom0 answers with a malformed topology (a non-dict domain
            # entry): the acceptance check must not raise in the MQTT
            # callback and must not accept the answer.
            self.controller._SysUsbController__on_mqtt_message(
                f"{Topics.MY_CONFIG}/response", {"domains": [42]}
            )

        self.mqtt_client.publish = mock.Mock(side_effect=publish)
        with (
            mock.patch.object(suc, "MY_CONFIG_QUERY_TIMEOUT", 0.05),
            mock.patch.object(self.controller, "_SysUsbController__log_channel_event"),
            mock.patch("time.sleep"),
        ):
            self._run_supervisor_ticks(3)

        self.assertIsNone(self.controller._SysUsbController__direct_mount_pairs)
        self.controller._SysUsbController__update_cached_domids.assert_not_called()
        self.controller._SysUsbController__reconcile_channels.assert_not_called()
        self.controller._SysUsbController__check_direct_mount_ready.assert_not_called()
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )
        # One my_config request per tick (the supervisor retried).
        requests = [
            c
            for c in self.mqtt_client.publish.call_args_list
            if c.args and c.args[0] == f"{Topics.MY_CONFIG}/request"
        ]
        self.assertEqual(len(requests), 3)

    def test_handoff_after_first_timeout_then_known(self):
        """(a)/(b) Timeout, then answer: the answer is cached, never re-queried."""
        self._mock_tick_steps()
        answers = [None, [("app1", MountMode.RW)]]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__query_direct_mount_domains",
                side_effect=answers,
            ) as query,
            mock.patch("time.sleep"),
        ):
            self._run_supervisor_ticks(3)
            # Tick 1: None (timeout). Tick 2: the answer. Tick 3: cache only.
            self.assertEqual(query.call_count, 2)
            self.assertEqual(
                self.controller._SysUsbController__direct_mount_pairs,
                [("app1", MountMode.RW)],
            )
            # From tick 2 on, update + reconcile run on the cached pairs.
            self.assertEqual(
                self.controller._SysUsbController__update_cached_domids.call_count, 2
            )
            self.assertEqual(
                self.controller._SysUsbController__reconcile_channels.call_count, 2
            )
            self.assertEqual(
                self.controller._SysUsbController__update_cached_domids.call_args_list[
                    0
                ][0][0],
                [("app1", MountMode.RW)],
            )

    def test_known_topology_never_queries(self):
        """(b) Known topology (startup answered): zero queries on the ticks."""
        self._mock_tick_steps()
        self.controller._SysUsbController__direct_mount_pairs = [("app1", MountMode.RW)]
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__query_direct_mount_domains",
            ) as query,
            mock.patch("time.sleep"),
        ):
            self._run_supervisor_ticks(3)
            query.assert_not_called()
            self.assertEqual(
                self.controller._SysUsbController__update_cached_domids.call_count, 3
            )
            self.assertEqual(
                self.controller._SysUsbController__reconcile_channels.call_count, 3
            )
            self.assertEqual(
                self.controller._SysUsbController__check_direct_mount_ready.call_count,
                3,
            )

    def test_ready_after_late_query_and_alive(self):
        """(c) Startup query timed out; the supervisor recovers: READY once
        the topology is known, the domids cached and the channel alive."""
        self.controller._SysUsbController__direct_mount_state = ComponentState.STARTING
        answers = iter([None, [("app1", MountMode.RW)]])
        with mock.patch.object(
            self.controller,
            "_SysUsbController__query_direct_mount_domains",
            side_effect=lambda: next(answers),
        ):
            # The real update/reconcile/ready: domid cached from the Dom0
            # XenStore cache, the channel alive.
            self.controller._SysUsbController__update_cached_domids = mock.Mock(
                side_effect=lambda pairs: (
                    self.controller._SysUsbController__channels_domids.update(
                        {name: 10 for name, _ in pairs}
                    )
                )
            )
            self.controller._SysUsbController__reconcile_channels = mock.Mock()
            with (
                mock.patch.object(
                    self.controller,
                    "_SysUsbController__is_channel_alive",
                    return_value=True,
                ),
                mock.patch.object(
                    self.controller,
                    "_SysUsbController__log_channel_event",
                ),
                mock.patch("time.sleep"),
            ):
                self._run_supervisor_ticks(2)
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_pairs,
            [("app1", MountMode.RW)],
        )

    def test_ready_not_published_until_channel_alive(self):
        """(c) Known topology but the channel is not alive → still STARTING."""
        self.controller._SysUsbController__direct_mount_pairs = [("app1", MountMode.RW)]
        self.controller._SysUsbController__channels_domids = {"app1": 10}
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=False,
            ),
            mock.patch.object(self.controller, "_SysUsbController__log_channel_event"),
        ):
            self.controller._SysUsbController__check_direct_mount_ready(
                [("app1", MountMode.RW)]
            )
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.STARTING,
        )

    def test_ready_with_known_empty_pairs(self):
        """Known empty topology → READY immediately, zero channels."""
        self.controller._SysUsbController__direct_mount_state = ComponentState.STARTING
        with mock.patch.object(self.controller, "_SysUsbController__log_channel_event"):
            self.controller._SysUsbController__check_direct_mount_ready([])
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )

    def test_ready_guard_no_duplicate_transition(self):
        """Already READY (startup verified) → the transition is idempotent."""
        self.controller._SysUsbController__direct_mount_state = ComponentState.READY
        with mock.patch.object(
            self.controller, "_SysUsbController__set_direct_mount_state"
        ) as set_state:
            self.controller._SysUsbController__check_direct_mount_ready([])
            self.controller._SysUsbController__check_direct_mount_ready(
                [("app1", MountMode.RW)]
            )
        set_state.assert_not_called()

    def test_supervisor_tick_uses_shared_fields_from_both_threads(self):
        """(e) The response is intercepted on the MQTT thread and consumed by
        the supervisor tick: the two threads share the same result/event."""
        # The MQTT callback stores the answer while the supervisor's query is
        # waiting (the in-flight query owns the fields through the lock).
        payload = {
            "domains": [
                {"name": "sys-usb", "direct_mount": False},
                {"name": "app1", "direct_mount": {"mode": "rw"}},
            ]
        }

        def publish(topic, arg):
            self.controller._SysUsbController__on_mqtt_message(
                f"{Topics.MY_CONFIG}/response", payload
            )

        self.mqtt_client.publish = mock.Mock(side_effect=publish)
        self.controller._SysUsbController__update_cached_domids = mock.Mock(
            side_effect=lambda pairs: (
                self.controller._SysUsbController__channels_domids.update(
                    {name: 7 for name, _ in pairs}
                )
            )
        )
        self.controller._SysUsbController__reconcile_channels = mock.Mock()
        with (
            mock.patch.object(
                self.controller,
                "_SysUsbController__is_channel_alive",
                return_value=True,
            ),
            mock.patch.object(self.controller, "_SysUsbController__log_channel_event"),
            mock.patch("time.sleep"),
        ):
            self._run_supervisor_ticks(1)
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_pairs,
            [("app1", MountMode.RW)],
        )
        self.assertEqual(
            self.controller._SysUsbController__direct_mount_state,
            ComponentState.READY,
        )
        # The tick consumed the intercepted answer, not a second request
        # (the second publish is the component-state publication of the
        # READY transition).
        requests = [
            c
            for c in self.mqtt_client.publish.call_args_list
            if c.args and c.args[0] == f"{Topics.MY_CONFIG}/request"
        ]
        self.assertEqual(len(requests), 1)

    def _run_supervisor_ticks(self, n: int):
        """Runs the supervisor thread and lets it complete *n* ticks.

        Each iteration of the supervisor loop ends with a sleep; the patch
        below counts the sleeps and stops the loop after *n* ticks.
        """
        done = threading.Event()
        ticks = 0

        def counting_sleep(seconds):
            nonlocal ticks
            ticks += 1
            if ticks >= n:
                self.controller._SysUsbController__can_run = False
                done.set()

        with mock.patch("time.sleep", side_effect=counting_sleep):
            thread = threading.Thread(
                target=self.controller._SysUsbController__channel_supervisor,
                daemon=True,
            )
            thread.start()
            self.assertTrue(done.wait(10))
            thread.join(5)


class TestXenStoreConnectionReuse(unittest.TestCase):
    """Shared XenStore connection (wrl-flood-source-code FS-3/FS-5/FS-6/FS-7).

    A single XenStore instance is created on first use and reused for the
    lifetime of the controller.  stop() releases the connection.
    """

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)

    def test_get_xs_creates_once(self):
        """First call creates the connection; subsequent calls reuse it."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.assertIsNone(self.controller._SysUsbController__xs)
            first = self.controller._SysUsbController__get_xs()
            self.assertIs(first, instance)
            xs_cls.assert_called_once()
            second = self.controller._SysUsbController__get_xs()
            self.assertIs(second, instance)
            xs_cls.assert_called_once()

    def test_get_xs_returns_none_when_unavailable(self):
        """XenStore import failure → __get_xs returns None."""
        with mock.patch.object(suc, "XenStore", None):
            self.assertIsNone(self.controller._SysUsbController__get_xs())

    def test_get_xs_returns_none_on_connection_error(self):
        """XenStore() raises → __get_xs returns None, no instance stored."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            xs_cls.side_effect = Exception("no xenstore")
            self.assertIsNone(self.controller._SysUsbController__get_xs())
            self.assertIsNone(self.controller._SysUsbController__xs)

    def test_stop_releases_xs(self):
        """stop() calls XenStore.stop() and clears the instance."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.controller._SysUsbController__get_xs()
            self.assertIs(self.controller._SysUsbController__xs, instance)
            with mock.patch.object(suc, "InputsDaemon", mock.MagicMock()):
                self.controller.stop()
            instance.stop.assert_called_once()
            self.assertIsNone(self.controller._SysUsbController__xs)

    def test_stop_idempotent(self):
        """Calling stop() twice does not raise (xs already None)."""
        with mock.patch.object(suc, "XenStore"):
            self.controller._SysUsbController__get_xs()
            with mock.patch.object(suc, "InputsDaemon", mock.MagicMock()):
                self.controller.stop()
                self.controller.stop()
            self.assertIsNone(self.controller._SysUsbController__xs)

    def test_read_cached_domid_uses_shared_connection(self):
        """__read_cached_domid reads through the shared XenStore instance."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            instance.read.return_value = "42"
            domid = self.controller._SysUsbController__read_cached_domid("app1")
            self.assertEqual(domid, 42)
            instance.read.assert_called_once_with("system", "domids/app1")
            # Only one XenStore instance created.
            xs_cls.assert_called_once()

    def test_read_cached_domid_none_when_unavailable(self):
        """XenStore unavailable → None."""
        with mock.patch.object(suc, "XenStore", None):
            self.assertIsNone(
                self.controller._SysUsbController__read_cached_domid("app1")
            )


class TestWatchDrivenDomid(unittest.TestCase):
    """Watch-driven domid updates (wrl-flood-source-code FS-3).

    The XenStore monitor() API replaces the 1 s polling loop: the watch
    callback updates the domid cache and sets a per-domain event so that
    a concurrent __wait_for_domid is released immediately.
    """

    def setUp(self):
        self.mqtt_client = mock.MagicMock()
        self.controller = SysUsbController(self.mqtt_client)

    def test_register_domid_watch_idempotent(self):
        """Registering the same domain twice → monitor called once."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.controller._SysUsbController__register_domid_watch("app1")
            self.controller._SysUsbController__register_domid_watch("app1")
            instance.monitor.assert_called_once()

    def test_register_domid_watch_registers_per_domain(self):
        """Two different domains → two monitor calls."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.controller._SysUsbController__register_domid_watch("app1")
            self.controller._SysUsbController__register_domid_watch("app2")
            self.assertEqual(instance.monitor.call_count, 2)
            calls = {c[0][1] for c in instance.monitor.call_args_list}
            self.assertIn("domids/app1", calls)
            self.assertIn("domids/app2", calls)

    def test_watch_callback_updates_domid_cache(self):
        """The monitor callback stores the domid in __channels_domids."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.controller._SysUsbController__register_domid_watch("app1")
            # Retrieve the callback passed to monitor().
            callback = instance.monitor.call_args[0][3]
            callback("42")
            self.assertEqual(
                self.controller._SysUsbController__channels_domids, {"app1": 42}
            )

    def test_watch_callback_ignores_invalid_value(self):
        """Non-integer value → cache unchanged, event still set."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.controller._SysUsbController__register_domid_watch("app1")
            callback = instance.monitor.call_args[0][3]
            callback("not-a-number")
            self.assertNotIn("app1", self.controller._SysUsbController__channels_domids)

    def test_watch_callback_none_value(self):
        """None value (key absent) → cache unchanged, event set."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.controller._SysUsbController__register_domid_watch("app1")
            callback = instance.monitor.call_args[0][3]
            callback(None)
            self.assertNotIn("app1", self.controller._SysUsbController__channels_domids)

    def test_wait_for_domid_returns_cached(self):
        """Domid already in cache → returned immediately, no watch."""
        self.controller._SysUsbController__channels_domids = {"app1": 10}
        with mock.patch.object(suc, "XenStore") as xs_cls:
            domid = self.controller._SysUsbController__wait_for_domid("app1")
            self.assertEqual(domid, 10)
            xs_cls.return_value.monitor.assert_not_called()

    def test_wait_for_domid_initial_read_when_node_already_present(self):
        """REV-001: the domid node already exists in XenStore (normal boot)
        and is never modified, so the watch never fires.

        The cache is empty (the trap the other tests bypass by pre-seeding
        it): without the initial read, __wait_for_domid would block the full
        timeout and return None.  With the initial read, the domid is found
        immediately.
        """
        # The domid cache is empty (not pre-seeded).
        self.controller._SysUsbController__channels_domids = {}
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            # The node is already present in the fake XenStore and is never
            # modified: the watch callback is never invoked.
            instance.read.return_value = "7"
            start = time.monotonic()
            domid = self.controller._SysUsbController__wait_for_domid(
                "app1", timeout=2.0
            )
            elapsed = time.monotonic() - start
        self.assertEqual(domid, 7)
        # The initial read found it: no full timeout, and the cache is
        # populated for the later consumers.
        self.assertLess(elapsed, 1.0)
        self.assertEqual(
            self.controller._SysUsbController__channels_domids, {"app1": 7}
        )

    def test_wait_for_domid_timeout(self):
        """No domid (initial read empty), no watch event → None after timeout."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            # The initial read finds nothing (the node is absent).
            xs_cls.return_value.read.return_value = None
            domid = self.controller._SysUsbController__wait_for_domid(
                "app1", timeout=0.1
            )
            self.assertIsNone(domid)

    def test_wait_for_domid_watch_fires(self):
        """Watch fires before timeout → domid returned."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            # The initial read finds nothing: the domid appears only when
            # the watch fires.
            instance.read.return_value = None
            # Register the watch first to capture the callback.
            self.controller._SysUsbController__register_domid_watch("app1")
            callback = instance.monitor.call_args[0][3]

            # Fire the callback in a thread after a short delay.
            def fire():
                time.sleep(0.05)
                callback("42")

            t = threading.Thread(target=fire, daemon=True)
            t.start()
            domid = self.controller._SysUsbController__wait_for_domid(
                "app1", timeout=5.0
            )
            t.join(2)
            self.assertEqual(domid, 42)
            self.assertEqual(
                self.controller._SysUsbController__channels_domids, {"app1": 42}
            )

    def test_update_cached_domids_arms_watches(self):
        """__update_cached_domids registers watches (no more periodic reads)."""
        with mock.patch.object(suc, "XenStore") as xs_cls:
            instance = xs_cls.return_value
            self.controller._SysUsbController__update_cached_domids(
                [("app1", MountMode.RW), ("app2", MountMode.RO)]
            )
            self.assertEqual(instance.monitor.call_count, 2)
            # No read() calls (the old polling behaviour is gone).
            instance.read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
