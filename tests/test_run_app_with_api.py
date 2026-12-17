"""Tests for tools/run_app_with_api.py — `make app` starts the moderation API before the operator UI.

Readiness probes are injected; child processes are real so stop/cleanup is exercised for real.
"""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from tools import run_app_with_api as launcher

SLEEP_FOREVER = "import time; time.sleep(60)"
EXIT_WITH_1 = "raise SystemExit(1)"
IGNORE_SIGTERM = (
    "import pathlib, signal, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "pathlib.Path(sys.argv[1]).write_text('ready')\n"
    "time.sleep(60)\n"
)


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _ChildTestCase(unittest.TestCase):
    def spawn_child(self, code=SLEEP_FOREVER, *args):
        proc = subprocess.Popen([sys.executable, "-c", code, *args])
        self.addCleanup(self._reap, proc)
        return proc

    @staticmethod
    def _reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait()


class ResolveEndpointTests(unittest.TestCase):
    def test_defaults_to_the_api_default_port(self):
        self.assertEqual(launcher.resolve_endpoint({}), "http://127.0.0.1:8767")

    def test_follows_api_port(self):
        self.assertEqual(
            launcher.resolve_endpoint({"TERNGUARD_API_PORT": "9000"}), "http://127.0.0.1:9000"
        )

    def test_the_configured_url_wins(self):
        env = {"TERNGUARD_URL": " http://127.0.0.1:9100/ ", "TERNGUARD_API_PORT": "9000"}
        self.assertEqual(launcher.resolve_endpoint(env), "http://127.0.0.1:9100")

    def test_a_blank_url_falls_back_to_api_port(self):
        env = {"TERNGUARD_URL": " ", "TERNGUARD_API_PORT": "9000"}
        self.assertEqual(launcher.resolve_endpoint(env), "http://127.0.0.1:9000")

    def test_non_numeric_api_port_is_a_launch_error(self):
        with self.assertRaisesRegex(launcher.LaunchError, "TERNGUARD_API_PORT"):
            launcher.resolve_endpoint({"TERNGUARD_API_PORT": "abc"})


class LoopbackPortTests(unittest.TestCase):
    def test_loopback_endpoints_are_managed(self):
        for endpoint in ("http://127.0.0.1:8767", "http://localhost:9000", "http://[::1]:9001"):
            with self.subTest(endpoint=endpoint):
                self.assertIsNotNone(launcher.loopback_port(endpoint))
        self.assertEqual(launcher.loopback_port("http://localhost:9000"), 9000)

    def test_remote_or_portless_endpoints_are_not_managed(self):
        for endpoint in ("https://api.example.com:8443", "http://127.0.0.1"):
            with self.subTest(endpoint=endpoint):
                self.assertIsNone(launcher.loopback_port(endpoint))


class UiOverridesTests(unittest.TestCase):
    ENDPOINT = "http://127.0.0.1:9000"

    def test_points_ui_at_the_api_when_no_endpoint_is_configured(self):
        overrides = launcher.ui_overrides({}, self.ENDPOINT, managed=True)
        self.assertEqual(overrides["TERNGUARD_URL"], self.ENDPOINT)

    def test_keeps_the_configured_url(self):
        env = {"TERNGUARD_URL": "http://127.0.0.1:9100"}
        self.assertNotIn(
            "TERNGUARD_URL", launcher.ui_overrides(env, "http://127.0.0.1:9100", managed=True)
        )

    def test_api_key_prefers_the_first_diagnostic_key(self):
        env = {"TERNGUARD_API_KEYS": "plain-1,diag-1", "TERNGUARD_DIAGNOSTIC_API_KEYS": " diag-1 ,diag-2"}
        overrides = launcher.ui_overrides(env, self.ENDPOINT, managed=True)
        self.assertEqual(overrides["TERNGUARD_API_KEY"], "diag-1")

    def test_api_key_falls_back_to_the_first_api_key(self):
        overrides = launcher.ui_overrides({"TERNGUARD_API_KEYS": "plain-1,plain-2"}, self.ENDPOINT, managed=True)
        self.assertEqual(overrides["TERNGUARD_API_KEY"], "plain-1")

    def test_explicit_api_key_is_kept(self):
        env = {"TERNGUARD_API_KEY": "mine", "TERNGUARD_API_KEYS": "plain-1"}
        self.assertNotIn("TERNGUARD_API_KEY", launcher.ui_overrides(env, self.ENDPOINT, managed=True))

    def test_blank_api_key_is_filled(self):
        env = {"TERNGUARD_API_KEY": "", "TERNGUARD_API_KEYS": "plain-1"}
        self.assertEqual(launcher.ui_overrides(env, self.ENDPOINT, managed=True)["TERNGUARD_API_KEY"], "plain-1")

    def test_unmanaged_endpoint_never_gets_a_local_key(self):
        env = {"TERNGUARD_API_KEYS": "plain-1"}
        overrides = launcher.ui_overrides(env, "https://api.example.com:8443", managed=False)
        self.assertNotIn("TERNGUARD_API_KEY", overrides)


class TemporarySecretsTests(unittest.TestCase):
    def test_generates_everything_the_operator_left_unset(self):
        generated = launcher.temporary_api_secrets({})
        self.assertEqual(
            set(generated), {"TERNGUARD_STATE_KEY", "TERNGUARD_API_KEYS", "TERNGUARD_DIAGNOSTIC_API_KEYS"}
        )
        self.assertTrue(all(len(value) >= 24 for value in generated.values()))
        self.assertEqual(generated["TERNGUARD_API_KEYS"], generated["TERNGUARD_DIAGNOSTIC_API_KEYS"])
        self.assertNotEqual(generated["TERNGUARD_STATE_KEY"], generated["TERNGUARD_API_KEYS"])

    def test_values_differ_between_launches(self):
        self.assertNotEqual(launcher.temporary_api_secrets({}), launcher.temporary_api_secrets({}))

    def test_blank_values_count_as_unset(self):
        env = {"TERNGUARD_STATE_KEY": "  ", "TERNGUARD_API_KEYS": " , "}
        self.assertEqual(
            set(launcher.temporary_api_secrets(env)),
            {"TERNGUARD_STATE_KEY", "TERNGUARD_API_KEYS", "TERNGUARD_DIAGNOSTIC_API_KEYS"},
        )

    def test_operator_values_are_never_replaced(self):
        env = {"TERNGUARD_STATE_KEY": "state", "TERNGUARD_API_KEYS": "api-1"}
        self.assertEqual(launcher.temporary_api_secrets(env), {})

    def test_only_the_missing_state_key_is_generated(self):
        generated = launcher.temporary_api_secrets({"TERNGUARD_API_KEYS": "api-1"})
        self.assertEqual(set(generated), {"TERNGUARD_STATE_KEY"})

    def test_operator_diagnostic_keys_are_left_alone(self):
        env = {"TERNGUARD_STATE_KEY": "state", "TERNGUARD_DIAGNOSTIC_API_KEYS": "diag-1"}
        generated = launcher.temporary_api_secrets(env)
        self.assertEqual(set(generated), {"TERNGUARD_API_KEYS"})


class ApiCommandTests(unittest.TestCase):
    def test_runs_the_standalone_script_on_loopback(self):
        command = launcher.api_command(9000)
        self.assertEqual(command[0], sys.executable)
        self.assertTrue(command[1].endswith(os.path.join("tools", "run_moderation_api.py")))
        self.assertEqual(command[2:], ["--host", "127.0.0.1", "--port", "9000"])


class StartApiTests(_ChildTestCase):
    def test_child_sees_the_env_overlay(self):
        probe_env = "import os, sys; sys.exit(7 if os.environ.get('TERNGUARD_STATE_KEY') == 'x' else 1)"
        child = launcher.start_api(
            0, {"TERNGUARD_STATE_KEY": "x"}, command=[sys.executable, "-c", probe_env]
        )
        self.addCleanup(self._reap, child)
        self.assertEqual(child.wait(timeout=10), 7)


class WaitReadyTests(_ChildTestCase):
    def test_returns_once_the_probe_succeeds(self):
        child = self.spawn_child()
        answers = iter([False, False, True])
        clock = _Clock()
        launcher.wait_ready(
            child, "http://127.0.0.1:9", timeout=5, probe=lambda _: next(answers), sleep=clock.sleep, clock=clock
        )

    def test_reports_an_early_child_exit(self):
        child = self.spawn_child("raise SystemExit(3)")
        child.wait()
        with self.assertRaisesRegex(launcher.LaunchError, "exited with code 3"):
            launcher.wait_ready(child, "http://127.0.0.1:9", timeout=5, probe=lambda _: False)

    def test_times_out_when_never_healthy(self):
        child = self.spawn_child()
        clock = _Clock()
        with self.assertRaisesRegex(launcher.LaunchError, "not healthy after 5"):
            launcher.wait_ready(
                child, "http://127.0.0.1:9", timeout=5, probe=lambda _: False, sleep=clock.sleep, clock=clock
            )


class StopApiTests(_ChildTestCase):
    def test_terminates_a_running_child(self):
        child = self.spawn_child()
        launcher.stop_api(child)
        self.assertIsNotNone(child.poll())

    def test_exited_child_is_a_no_op(self):
        child = self.spawn_child("pass")
        child.wait()
        launcher.stop_api(child)

    @unittest.skipUnless(hasattr(signal, "SIGKILL"), "needs SIGKILL")
    def test_kills_a_child_that_ignores_sigterm(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        marker = os.path.join(directory.name, "ready")
        child = self.spawn_child(IGNORE_SIGTERM, marker)
        deadline = time.monotonic() + 5
        while not os.path.exists(marker) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(marker), "child never installed its SIGTERM handler")
        launcher.stop_api(child, grace=0.1)
        self.assertEqual(child.poll(), -signal.SIGKILL)


class MainTests(_ChildTestCase):
    def run_main(self, argv=(), environ=None, **hooks):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = launcher.main(list(argv), environ={} if environ is None else environ, **hooks)
        return code, stdout.getvalue(), stderr.getvalue()

    def never(self, what):
        def fail(*_args, **_kwargs):
            self.fail(f"{what} must not be called")

        return fail

    def test_reuses_a_healthy_api_without_starting_or_stopping_one(self):
        ui_calls = []
        code, out, _ = self.run_main(
            probe=lambda _: True,
            port_open=self.never("port_open"),
            spawn=self.never("spawn"),
            run_ui=lambda args, overrides: ui_calls.append((args, overrides)) or 0,
        )
        self.assertEqual(code, 0)
        self.assertEqual(ui_calls, [([], {"TERNGUARD_URL": "http://127.0.0.1:8767"})])
        self.assertIn("already running", out)

    def test_starts_the_api_runs_the_ui_then_stops_the_api(self):
        child = self.spawn_child()
        probes = iter([False, True])
        alive_during_ui = []

        def ui(args, overrides):
            alive_during_ui.append(child.poll() is None)
            return 0

        code, _, _ = self.run_main(
            probe=lambda _: next(probes), port_open=lambda _: False, spawn=lambda port, env: child, run_ui=ui
        )
        self.assertEqual(code, 0)
        self.assertEqual(alive_during_ui, [True])
        self.assertIsNotNone(child.poll())

    def test_starts_the_api_on_the_configured_port(self):
        child = self.spawn_child()
        ports = []
        probes = iter([False, True])

        def spawn(port, env):
            ports.append(port)
            return child

        ui_calls = []
        self.run_main(
            environ={"TERNGUARD_API_PORT": "9000"},
            probe=lambda _: next(probes),
            port_open=lambda _: False,
            spawn=spawn,
            run_ui=lambda args, overrides: ui_calls.append(overrides) or 0,
        )
        self.assertEqual(ports, [9000])
        self.assertEqual(ui_calls[0]["TERNGUARD_URL"], "http://127.0.0.1:9000")

    def test_generates_temporary_keys_for_a_started_api_and_hands_the_key_to_the_ui(self):
        child = self.spawn_child()
        probes = iter([False, True])
        spawned, ui_calls = [], []

        def spawn(port, env):
            spawned.append(dict(env))
            return child

        code, out, err = self.run_main(
            probe=lambda _: next(probes),
            port_open=lambda _: False,
            spawn=spawn,
            run_ui=lambda args, overrides: ui_calls.append(overrides) or 0,
        )
        self.assertEqual(code, 0)
        generated = spawned[0]
        self.assertEqual(
            set(generated), {"TERNGUARD_STATE_KEY", "TERNGUARD_API_KEYS", "TERNGUARD_DIAGNOSTIC_API_KEYS"}
        )
        self.assertEqual(ui_calls[0]["TERNGUARD_API_KEY"], generated["TERNGUARD_API_KEYS"])
        for value in generated.values():
            self.assertNotIn(value, out + err)
        self.assertIn("TERNGUARD_STATE_KEY", out)

    def test_operator_keys_are_passed_through_untouched(self):
        child = self.spawn_child()
        probes = iter([False, True])
        spawned, ui_calls = [], []

        def spawn(port, env):
            spawned.append(dict(env))
            return child

        self.run_main(
            environ={"TERNGUARD_STATE_KEY": "s", "TERNGUARD_API_KEYS": "k1", "TERNGUARD_DIAGNOSTIC_API_KEYS": "k1"},
            probe=lambda _: next(probes),
            port_open=lambda _: False,
            spawn=spawn,
            run_ui=lambda args, overrides: ui_calls.append(overrides) or 0,
        )
        self.assertEqual(spawned, [{}])
        self.assertEqual(ui_calls[0]["TERNGUARD_API_KEY"], "k1")

    def test_reused_api_never_gets_generated_keys(self):
        ui_calls = []
        self.run_main(
            probe=lambda _: True,
            spawn=self.never("spawn"),
            run_ui=lambda args, overrides: ui_calls.append(overrides) or 0,
        )
        self.assertNotIn("TERNGUARD_API_KEY", ui_calls[0])

    def test_ui_crash_still_stops_the_api(self):
        child = self.spawn_child()
        probes = iter([False, True])

        def ui(args, overrides):
            raise RuntimeError("ui crashed")

        with self.assertRaisesRegex(RuntimeError, "ui crashed"):
            self.run_main(
                probe=lambda _: next(probes), port_open=lambda _: False, spawn=lambda port, env: child, run_ui=ui
            )
        self.assertIsNotNone(child.poll())

    def test_ui_does_not_start_when_the_api_fails_to_start(self):
        child = self.spawn_child(EXIT_WITH_1)
        code, _, err = self.run_main(
            probe=lambda _: False,
            port_open=lambda _: False,
            spawn=lambda port, env: child,
            run_ui=self.never("run_ui"),
        )
        self.assertNotEqual(code, 0)
        self.assertIn("exited with code 1", err)
        self.assertIn("make app-only", err)

    def test_api_that_never_becomes_healthy_is_stopped(self):
        child = self.spawn_child()
        code, _, err = self.run_main(
            ["--api-timeout", "0"],
            probe=lambda _: False,
            port_open=lambda _: False,
            spawn=lambda port, env: child,
            run_ui=self.never("run_ui"),
        )
        self.assertNotEqual(code, 0)
        self.assertIn("not healthy", err)
        self.assertIsNotNone(child.poll())

    def test_busy_unhealthy_port_is_reported_not_overwritten(self):
        code, _, err = self.run_main(
            probe=lambda _: False,
            port_open=lambda _: True,
            spawn=self.never("spawn"),
            run_ui=self.never("run_ui"),
        )
        self.assertNotEqual(code, 0)
        self.assertIn("8767", err)
        self.assertIn("not a healthy", err)

    def test_interrupt_while_waiting_stops_the_api(self):
        child = self.spawn_child()
        probes = iter([False])

        def probe(_):
            try:
                return next(probes)
            except StopIteration:
                raise KeyboardInterrupt

        code, _, _ = self.run_main(
            probe=probe, port_open=lambda _: False, spawn=lambda port, env: child, run_ui=self.never("run_ui")
        )
        self.assertEqual(code, 130)
        self.assertIsNotNone(child.poll())

    def test_remote_endpoint_is_used_as_is(self):
        ui_calls = []
        code, _, _ = self.run_main(
            environ={"TERNGUARD_URL": "https://api.example.com:8443", "TERNGUARD_API_KEYS": "k"},
            probe=self.never("probe"),
            port_open=self.never("port_open"),
            spawn=self.never("spawn"),
            run_ui=lambda args, overrides: ui_calls.append(overrides) or 0,
        )
        self.assertEqual(code, 0)
        self.assertEqual(ui_calls, [{}])

    def test_unknown_arguments_pass_through_to_the_ui(self):
        ui_calls = []
        self.run_main(
            ["--port", "9001", "--api-timeout", "7"],
            probe=lambda _: True,
            run_ui=lambda args, overrides: ui_calls.append(args) or 0,
        )
        self.assertEqual(ui_calls, [["--port", "9001"]])


class SignalHandlerTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(signal, "SIGHUP"), "needs POSIX signals")
    def test_termination_signals_unwind_through_finally(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            previous = signal.getsignal(signum)
            self.addCleanup(signal.signal, signum, previous)
        launcher.install_signal_handlers()
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum), self.assertRaises(SystemExit) as caught:
                signal.raise_signal(signum)
            self.assertEqual(caught.exception.code, 128 + signum)


class _Health(BaseHTTPRequestHandler):
    status = 200
    body = {"status": "ok"}

    def do_GET(self):
        payload = json.dumps(self.body).encode()
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


class ProbeTests(unittest.TestCase):
    def serve(self, status=200, body=None):
        handler = type("H", (_Health,), {"status": status, "body": body or {"status": "ok"}})
        try:
            server = HTTPServer(("127.0.0.1", 0), handler)
        except PermissionError:
            self.skipTest("sandbox forbids bind()")
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_healthy_api_is_healthy(self):
        port = self.serve()
        self.assertTrue(launcher.is_healthy(f"http://127.0.0.1:{port}"))
        self.assertTrue(launcher.port_open(port))

    def test_not_ready_api_is_not_healthy_but_port_is_open(self):
        port = self.serve(503, {"status": "not_ready"})
        self.assertFalse(launcher.is_healthy(f"http://127.0.0.1:{port}"))
        self.assertTrue(launcher.port_open(port))

    def test_nothing_listening(self):
        try:
            server = HTTPServer(("127.0.0.1", 0), _Health)
        except PermissionError:
            self.skipTest("sandbox forbids bind()")
        port = server.server_port
        server.server_close()
        self.assertFalse(launcher.is_healthy(f"http://127.0.0.1:{port}"))
        self.assertFalse(launcher.port_open(port))


if __name__ == "__main__":
    unittest.main()
