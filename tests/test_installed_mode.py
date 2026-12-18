"""Running from an installed wheel: data folder, the ``ternguard`` command, Host check, port and shutdown.

The built artefact itself is checked by ``tools/smoke_installed.py``; these cover the same rules in a checkout.
"""

import io
import os
import socket
import sqlite3
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from ternguard import _dotenv, cli, paths
from ternguard.app import SafetyApp
from ternguard.core import serving
from ternguard.ui import start_page
from tests.http_server import HttpTestServer

ROOT = Path(__file__).resolve().parents[1]


def installed():
    """Run as an installed wheel would: no source checkout above the package."""
    return mock.patch.object(paths, "checkout_root", return_value=None)


class DataFolderTests(unittest.TestCase):
    def test_concurrent_wal_initialization_retries_only_the_lock(self):
        from ternguard.core.sqlite import connect

        db = mock.Mock()
        db.execute.side_effect = [None, sqlite3.OperationalError("database is locked"), None, None]
        with mock.patch("sqlite3.connect", return_value=db), mock.patch("time.sleep"):
            with connect(":memory:"):
                pass
        self.assertEqual(db.execute.call_args_list.count(mock.call("PRAGMA journal_mode = WAL")), 2)
        db.commit.assert_called_once()
        db.close.assert_called_once()

        db.execute.side_effect = [None, sqlite3.OperationalError("disk I/O error")]
        with mock.patch("sqlite3.connect", return_value=db), self.assertRaisesRegex(sqlite3.OperationalError, "disk I/O"):
            with connect(":memory:"):
                self.fail("connection should not be yielded")

    def test_platform_folders(self):
        env = {"LOCALAPPDATA": r"C:\Users\pat\AppData\Local", "XDG_DATA_HOME": "/xdg"}
        self.assertEqual(paths.platform_data_home(env, "win32"), Path(r"C:\Users\pat\AppData\Local") / "TernGuard")
        self.assertEqual(paths.platform_data_home(env, "darwin"),
                         Path.home() / "Library" / "Application Support" / "TernGuard")
        self.assertEqual(paths.platform_data_home(env, "linux"), Path("/xdg/ternguard"))
        self.assertEqual(paths.platform_data_home({}, "linux"), Path.home() / ".local" / "share" / "ternguard")

    def test_a_checkout_keeps_todays_relative_defaults(self):
        self.assertEqual(paths.checkout_root(), ROOT)
        env: dict[str, str] = {}
        self.assertFalse(paths.uses_data_home(env))
        self.assertEqual(paths.evaluation_store(env), "reports/evaluations.sqlite3")
        self.assertEqual(paths.restricted_store(env), "./logs/chat-restricted.sqlite3")
        self.assertEqual(paths.dotenv_file(env), Path(".env"))
        self.assertEqual(paths.policy_write_root(env), Path.cwd() / "policies")
        self.assertEqual(paths.legacy_runtime_config(env), Path("reports/runtime_config.json"))
        self.assertEqual(paths.transcript_dir(), paths.EXAMPLE_TRANSCRIPTS)
        self.assertIsNone(paths.ensure_data_home(env))

    def test_an_install_keeps_everything_in_one_folder(self):
        with tempfile.TemporaryDirectory() as tmp, installed():
            home = Path(tmp) / "home"
            env = {paths.HOME_ENV: str(home)}
            self.assertEqual(paths.evaluation_store(env), str(home / "evaluations.sqlite3"))
            self.assertEqual(paths.restricted_store(env), str(home / "restricted" / "chat-restricted.sqlite3"))
            self.assertEqual(paths.dotenv_file(env), home / ".env")
            self.assertEqual(paths.policy_write_root(env), home / "policies")
            self.assertEqual(paths.transcript_dir(), paths.EXAMPLE_TRANSCRIPTS)
            self.assertFalse(home.exists(), "resolving a path creates nothing")
            self.assertEqual(paths.ensure_data_home(env), home)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
            self.assertEqual(paths.platform_data_home({}), paths.data_home({}))

    def test_a_checkout_database_left_in_the_working_folder_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd, home = Path(tmp), Path(tmp) / "home"
            env = {paths.HOME_ENV: str(home)}
            store = paths.evaluation_store(env)
            self.assertIsNone(paths.unused_checkout_store(store, env, cwd))
            (cwd / "reports").mkdir()
            (cwd / "reports" / paths.DATABASE_NAME).write_bytes(b"")
            note = paths.unused_checkout_store(store, env, cwd)
            self.assertIn(str(cwd / "reports" / paths.DATABASE_NAME), note)
            self.assertIn("--store", note)
            self.assertIsNone(paths.unused_checkout_store(cwd / "reports" / paths.DATABASE_NAME, env, cwd))
            self.assertIsNone(paths.unused_checkout_store("reports/evaluations.sqlite3", {}, cwd), "checkout mode")

    def test_ternguard_home_applies_in_a_checkout_too(self):
        env = {paths.HOME_ENV: "~/tg-home"}
        self.assertTrue(paths.uses_data_home(env))
        self.assertEqual(paths.data_home(env), Path.home() / "tg-home")

    def test_a_new_database_is_owner_only(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions")
        from ternguard.replay.store import EvaluationStore

        with tempfile.TemporaryDirectory() as tmp:
            store = EvaluationStore(Path(tmp) / "e.sqlite3")
            self.assertEqual(stat.S_IMODE(store.path.stat().st_mode), 0o600)


class HostCheckTests(unittest.TestCase):
    def test_loopback_binds_accept_loopback_names_only(self):
        allowed = serving.allowed_hosts("127.0.0.1")
        for header in ("127.0.0.1:8765", "localhost:8765", "LOCALHOST", "[::1]:8765", "127.0.0.1"):
            self.assertTrue(serving.host_allowed(header, allowed), header)
        for header in ("evil.example", "evil.example:8765", "127.0.0.1.evil.example", "", None, "[::1"):
            self.assertFalse(serving.host_allowed(header, allowed), header)
        self.assertTrue(serving.host_allowed("tg.internal:443", serving.allowed_hosts("::1", ["tg.internal"])))

    def test_network_binds_check_only_configured_names(self):
        self.assertIsNone(serving.allowed_hosts("0.0.0.0"))
        self.assertTrue(serving.host_allowed("anything", None))
        allowed = serving.allowed_hosts("0.0.0.0", serving.configured_hosts(["TG.example"], "a.example, ,b.example"))
        self.assertEqual(allowed, frozenset({"tg.example", "a.example", "b.example"}))
        self.assertFalse(serving.host_allowed("other.example", allowed))

    def test_the_dashboard_refuses_a_foreign_host_before_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "e.sqlite3", config_path=None,
                            allowed_hosts=serving.allowed_hosts("127.0.0.1"))
            server = HttpTestServer(app.handler_class())
            self.addCleanup(server.close)
            for method, host, expected in (("GET", "evil.example", 403), ("POST", "evil.example:8765", 403),
                                           ("GET", "localhost:8765", 200)):
                connection = server.connection()
                connection.putrequest(method, "/", skip_host=True)
                connection.putheader("Host", host)
                connection.putheader("Content-Length", "0")
                connection.endheaders()
                with redirect_stderr(io.StringIO()):
                    response = connection.getresponse()
                response.read()
                connection.close()
                self.assertEqual(response.status, expected, (method, host))


class LifecycleTests(unittest.TestCase):
    def test_a_busy_port_exits_with_one_line(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        try:
            holder = socket.socket()
            holder.bind(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("sandbox forbids bind")
        holder.listen()
        self.addCleanup(holder.close)
        port = holder.getsockname()[1]

        class Server(ThreadingHTTPServer):
            allow_reuse_address = serving.REUSE_ADDRESS

        with self.assertRaises(SystemExit) as stop:
            serving.bind(Server, "127.0.0.1", port, BaseHTTPRequestHandler, "ternguard")
        self.assertIn(f"Port {port} is already in use", stop.exception.code)
        self.assertIn(f"http://127.0.0.1:{port}", stop.exception.code)

    def test_binding_does_not_look_up_the_host_name(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Server(ThreadingHTTPServer):
            server_bind = serving.bind_without_name_lookup

        with mock.patch("socket.getfqdn", side_effect=AssertionError("reverse DNS lookup")):
            try:
                server = serving.bind(Server, "127.0.0.1", 0, BaseHTTPRequestHandler, "ternguard")
            except SystemExit as exc:
                self.skipTest(f"sandbox forbids bind: {exc}")
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_name, "127.0.0.1")
        self.assertEqual(server.server_port, server.socket.getsockname()[1])

    def test_stopping_closes_the_server_and_restores_signal_handlers(self):
        import signal

        events = []

        class Server:
            def serve_forever(self):
                events.append(signal.getsignal(signal.SIGTERM) is not before)
                raise KeyboardInterrupt

            def server_close(self):
                events.append("closed")

        before = signal.getsignal(signal.SIGTERM)
        with redirect_stdout(io.StringIO()):
            serving.serve(Server(), "ternguard", on_stop=lambda: events.append("stopped"))
        self.assertEqual(events, [True, "stopped", "closed"])
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_addresses(self):
        self.assertEqual(serving.url("127.0.0.1", 8765), "http://127.0.0.1:8765")
        self.assertEqual(serving.url("::1", 8765), "http://[::1]:8765")
        self.assertEqual(serving.url("0.0.0.0", 8765), "http://127.0.0.1:8765")


class CommandTests(unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            cli.main(list(argv))
        return stop.exception.code, out.getvalue()

    def test_version_and_help(self):
        code, out = self.run_cli("--version")
        self.assertEqual((code, out.strip()), (0, f"ternguard {cli.version()}"))
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main([])
        for command in ("start", "chat", "api", "setup", "info"):
            self.assertIn(command, out.getvalue())

    def test_servers_get_their_own_arguments(self):
        with tempfile.TemporaryDirectory() as tmp, installed(), \
                mock.patch.dict(os.environ, {paths.HOME_ENV: tmp}, clear=True), redirect_stdout(io.StringIO()), \
                mock.patch("ternguard.app.main") as start, mock.patch("ternguard.chat.app.main") as chat, \
                mock.patch("ternguard.api.server.main") as api:
            cli.main(["start", "--port", "9000", "--no-browser"])
            cli.main(["chat", "--port", "9001"])
            cli.main(["api"])
        start.assert_called_once_with(["--port", "9000", "--no-browser"], prog="ternguard start", open_browser=True)
        chat.assert_called_once_with(["--port", "9001"], prog="ternguard chat")
        api.assert_called_once_with([], prog="ternguard api")

    def test_setup_saves_keys_owner_only_and_info_reports_them(self):
        with tempfile.TemporaryDirectory() as tmp, installed():
            home = Path(tmp) / "home"
            env = {paths.HOME_ENV: str(home)}
            with mock.patch.dict(os.environ, env, clear=True):
                answers = iter(["sk-or-synthetic", ""])
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.setup(prompt=lambda _text: next(answers)), 0)
                self.assertEqual(_dotenv.read_dotenv(home / ".env"), {"OPENROUTER_API_KEY": "sk-or-synthetic"})
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE((home / ".env").stat().st_mode), 0o600)
                answers = iter(["sk-or-replaced", "sk-ant-synthetic"])
                with redirect_stdout(io.StringIO()) as shown:
                    cli.setup(prompt=lambda _text: next(answers))
                # Setup is run before the dashboard and before the chat app, so it names neither.
                self.assertNotIn("ternguard start", shown.getvalue())
                self.assertEqual(_dotenv.read_dotenv(home / ".env"),
                                 {"OPENROUTER_API_KEY": "sk-or-replaced", "ANTHROPIC_API_KEY": "sk-ant-synthetic"})
                code, out = self.run_cli("info")
            self.assertEqual(code, 0)
            self.assertIn(f"Data folder: {home}", out)
            self.assertIn("OpenRouter key (OPENROUTER_API_KEY): saved", out)
            self.assertNotIn("synthetic", out)

    def test_chat_reads_the_keys_setup_saved_in_another_terminal(self):
        from ternguard.chat.app import main as chat_main

        class PastTheKeyCheck(Exception):
            pass

        with tempfile.TemporaryDirectory() as tmp, installed():
            home = {paths.HOME_ENV: str(Path(tmp) / "home")}
            answers = iter(["sk-or-synthetic", "sk-ant-synthetic"])
            with mock.patch.dict(os.environ, home, clear=True), redirect_stdout(io.StringIO()):
                cli.setup(prompt=lambda _text: next(answers))
            # `export NAME=` and a Compose passthrough leave a blank variable behind.
            for extra in ({}, {"OPENROUTER_API_KEY": "", "ANTHROPIC_API_KEY": " "}):
                with self.subTest(extra=extra), mock.patch.dict(os.environ, {**home, **extra}, clear=True), \
                        mock.patch("importlib.util.find_spec", return_value=object()), \
                        mock.patch("ternguard.chat.app.paths.ensure_data_home", side_effect=PastTheKeyCheck), \
                        self.assertRaises(PastTheKeyCheck):
                    chat_main([])
                with mock.patch.dict(os.environ, {**home, **extra}, clear=True):
                    code, out = self.run_cli("info")
                self.assertIn("OpenRouter key (OPENROUTER_API_KEY): saved", out)

    def test_setup_says_when_a_key_exists_only_in_this_terminal(self):
        with tempfile.TemporaryDirectory() as tmp, installed():
            env = {paths.HOME_ENV: tmp, "OPENROUTER_API_KEY": "sk-or-exported"}
            prompts = []
            with mock.patch.dict(os.environ, env, clear=True):
                with redirect_stdout(io.StringIO()) as shown:
                    self.assertEqual(cli.setup(prompt=lambda text: prompts.append(text) or ""), 0)
                code, out = self.run_cli("info")
            self.assertEqual(_dotenv.read_dotenv(Path(tmp) / ".env"), {})
            self.assertIn("not saved", prompts[0])
            self.assertIn("OPENROUTER_API_KEY is set only in this terminal's environment and is not saved",
                          shown.getvalue())
            self.assertIn("OpenRouter key (OPENROUTER_API_KEY): set in the environment only, not saved", out)
            self.assertNotIn("exported", shown.getvalue() + out)

    def test_setup_says_when_an_exported_key_differs_from_the_saved_one(self):
        with tempfile.TemporaryDirectory() as tmp, installed():
            home = {paths.HOME_ENV: tmp}
            answers = iter(["sk-or-synthetic", "sk-ant-synthetic"])
            with mock.patch.dict(os.environ, home, clear=True), redirect_stdout(io.StringIO()):
                cli.setup(prompt=lambda _text: next(answers))
            exported = {**home, "OPENROUTER_API_KEY": "sk-or-exported", "ANTHROPIC_API_KEY": "sk-ant-synthetic"}
            with mock.patch.dict(os.environ, exported, clear=True), redirect_stdout(io.StringIO()) as shown:
                self.assertEqual(cli.setup(prompt=lambda _text: ""), 0)
            out = shown.getvalue()
            self.assertEqual(_dotenv.read_dotenv(Path(tmp) / ".env")["OPENROUTER_API_KEY"], "sk-or-synthetic")
            self.assertIn("OPENROUTER_API_KEY is set in this terminal's environment to a different value", out)
            self.assertIn("other terminals use the saved one", out)
            self.assertIn("ANTHROPIC_API_KEY is also set in the environment", out)
            self.assertNotIn("exported", out)
            self.assertNotIn("synthetic", out)

    def test_setup_asks_again_for_a_value_that_cannot_be_a_key(self):
        with tempfile.TemporaryDirectory() as tmp, installed():
            answers = iter(["OPENROUTER_API_KEY=sk-or-synthetic", "sk-or-synthetic sk-or-synthetic",
                            "\x1b[200~sk-or-synthetic", "sk-or-synthetic", ""])
            with mock.patch.dict(os.environ, {paths.HOME_ENV: tmp}, clear=True), \
                    redirect_stdout(io.StringIO()) as shown:
                self.assertEqual(cli.setup(prompt=lambda _text: next(answers)), 0)
            self.assertEqual(_dotenv.read_dotenv(Path(tmp) / ".env"), {"OPENROUTER_API_KEY": "sk-or-synthetic"})
            self.assertEqual(shown.getvalue().count("Not saved:"), 3)
            self.assertIn("OpenRouter key (OPENROUTER_API_KEY): saved", shown.getvalue())
            self.assertIn("Anthropic key (ANTHROPIC_API_KEY): missing", shown.getvalue())

    def test_the_api_command_saves_missing_local_keys_once(self):
        keys = {"TERNGUARD_STATE_KEY", "TERNGUARD_API_KEYS", "TERNGUARD_DIAGNOSTIC_API_KEYS", "TERNGUARD_API_KEY"}
        with tempfile.TemporaryDirectory() as tmp, installed(), \
                mock.patch.dict(os.environ, {paths.HOME_ENV: str(Path(tmp) / "home")}, clear=True), \
                mock.patch("ternguard.api.server.main") as api:
            env_file = Path(tmp) / "home" / ".env"
            out = io.StringIO()
            with redirect_stdout(out):
                cli.main(["api", "--help"])
            self.assertFalse(env_file.exists())
            with redirect_stdout(out):
                cli.main(["api", "--port", "9100"])
            saved = _dotenv.read_dotenv(env_file)
            self.assertEqual(set(saved), keys)
            self.assertIn(f"in {env_file} (values not shown)", out.getvalue())
            self.assertNotIn(saved["TERNGUARD_STATE_KEY"], out.getvalue())
            with redirect_stdout(io.StringIO()) as again:
                cli.main(["api"])
            self.assertEqual((_dotenv.read_dotenv(env_file), again.getvalue()), (saved, ""))
            self.assertEqual(api.call_count, 3)

    def test_api_command_uses_generated_values_for_existing_blank_lines(self):
        names = ("TERNGUARD_STATE_KEY", "TERNGUARD_API_KEYS", "TERNGUARD_DIAGNOSTIC_API_KEYS", "TERNGUARD_API_KEY")
        with tempfile.TemporaryDirectory() as tmp, installed(), \
                mock.patch.dict(os.environ, {paths.HOME_ENV: str(Path(tmp) / "home")}, clear=True), \
                mock.patch("ternguard.api.server.build_app", side_effect=SystemExit) as build, \
                redirect_stdout(io.StringIO()):
            env_file = Path(tmp) / "home" / ".env"
            env_file.parent.mkdir(parents=True)
            env_file.write_text("\n".join(f"{name}=" for name in names))
            with self.assertRaises(SystemExit):
                cli.main(["api"])
            saved = _dotenv.read_dotenv(env_file)
            self.assertTrue(all(saved[name] for name in names))
            self.assertEqual({name: build.call_args.args[0][name] for name in names}, saved)

    def test_api_command_does_not_save_external_server_keys_as_client_keys(self):
        external = "operator-secret,second-secret"
        with tempfile.TemporaryDirectory() as tmp, installed(), \
                mock.patch.dict(os.environ, {paths.HOME_ENV: str(Path(tmp) / "home"),
                                             "TERNGUARD_API_KEYS": external}, clear=True), \
                mock.patch("ternguard.api.server.main"):
            cli.main(["api"])
            saved = _dotenv.read_dotenv(Path(tmp) / "home" / ".env")
            self.assertNotIn("TERNGUARD_API_KEY", saved)
            self.assertNotIn(external, "\n".join(saved.values()))
            self.assertEqual(os.environ["TERNGUARD_API_KEYS"], external)

    def test_data_folder_points_to_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "not a folder"
            path.touch()
            with mock.patch.dict(os.environ, {paths.HOME_ENV: str(path)}):
                for command in ("setup", "api", "start"):
                    with self.subTest(command=command), redirect_stderr(io.StringIO()) as err:
                        code, _ = self.run_cli(command)
                        self.assertEqual(code, 1)
                        self.assertIn("data folder is writable", err.getvalue())
                        self.assertEqual(len(err.getvalue().splitlines()), 1)

    def test_an_unwritable_data_folder_exits_with_one_line(self):
        unwritable = sqlite3.OperationalError("attempt to write a readonly database")
        with mock.patch("ternguard.app.main", side_effect=unwritable), redirect_stderr(io.StringIO()) as err, \
                self.assertRaises(SystemExit) as stop:
            cli.main(["start"])
        self.assertEqual(stop.exception.code, 1)
        self.assertIn("data folder is writable", err.getvalue())
        with mock.patch("ternguard.app.main", side_effect=sqlite3.OperationalError("no such table: runs")), \
                self.assertRaises(sqlite3.OperationalError):
            cli.main(["start"])

    def test_missing_keys_name_the_fix(self):
        from ternguard.api.server import StartupError, build_app

        for environ, expected in (({}, '"ternguard api" creates local keys'),
                                  ({"TERNGUARD_STATE_KEY": "s", "TERNGUARD_API_KEYS": "k"}, 'Run "ternguard setup"')):
            with self.assertRaisesRegex(StartupError, expected):
                build_app(environ)
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stderr(io.StringIO()) as err, \
                self.assertRaises(SystemExit):
            from ternguard.chat.app import main as chat_main

            with mock.patch("ternguard.chat.app.paths.dotenv_file", return_value=Path(os.devnull)):
                chat_main([])
        self.assertIn('Run "ternguard setup"', err.getvalue())
        self.assertIn(f"Keys file: {os.path.abspath(os.devnull)}", err.getvalue())

    def test_setup_makes_an_existing_keys_file_owner_only(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions")
        with tempfile.TemporaryDirectory() as tmp, installed(), \
                mock.patch.dict(os.environ, {paths.HOME_ENV: tmp}, clear=True), redirect_stdout(io.StringIO()):
            env_file = Path(tmp) / ".env"
            env_file.write_text("OPENROUTER_API_KEY=sk-or-synthetic\n", encoding="utf-8")
            env_file.chmod(0o644)
            self.assertEqual(cli.setup(prompt=lambda _text: ""), 0)
            self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

    def test_cancelled_setup_saves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, installed(), \
                mock.patch.dict(os.environ, {paths.HOME_ENV: tmp}, clear=True), redirect_stdout(io.StringIO()):
            def interrupted(_text):
                raise KeyboardInterrupt

            self.assertEqual(cli.setup(prompt=interrupted), 1)
            self.assertFalse((Path(tmp) / ".env").exists())

    def test_output_a_code_page_cannot_encode_is_escaped(self):
        stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with mock.patch.object(sys, "stdout", stream), mock.patch.object(sys, "stderr", stream):
            serving.safe_console()
            print("Data: C:\\Users\\用户\\AppData")
            stream.flush()
        self.assertIn(b"\\u7528\\u6237", stream.buffer.getvalue())

    def test_importing_the_main_module_does_not_run_the_command(self):
        import importlib

        with mock.patch.object(cli, "main") as run:
            importlib.reload(importlib.import_module("ternguard.__main__"))
        run.assert_not_called()

    def test_python_dash_m_runs_the_command(self):
        import subprocess

        result = subprocess.run([sys.executable, "-m", "ternguard", "--version"], capture_output=True, text=True,
                                cwd=ROOT, timeout=60)
        self.assertEqual(result.stdout.strip(), f"ternguard {cli.version()}")


class PackagedExampleTests(unittest.TestCase):
    def test_the_packaged_examples_are_exactly_the_catalog(self):
        shipped = sorted(p.name for p in paths.EXAMPLE_TRANSCRIPTS.glob("*.json"))
        self.assertEqual(shipped, sorted(entry.file for entry in start_page.CATALOG))

    def test_every_example_can_run_from_the_packaged_folder(self):
        for entry in start_page.CATALOG:
            self.assertTrue(start_page.example_available(paths.EXAMPLE_TRANSCRIPTS, entry), entry.id)

    def test_the_chat_command_follows_the_installation(self):
        self.assertEqual(start_page.chat_command(), "make chat")
        with installed():
            self.assertEqual(start_page.chat_command(), "ternguard chat")

    def test_install_hints_follow_the_installation(self):
        self.assertIn('pip install -e ".[openrouter]"', start_page.install_command("openrouter"))
        with installed():
            with tempfile.TemporaryDirectory() as prefix, mock.patch.object(sys, "prefix", prefix):
                self.assertIn('-m pip install "ternguard[openrouter]"', start_page.install_command("openrouter"))
                (Path(prefix) / "uv-receipt.toml").write_text("[tool]\n", encoding="utf-8")
                self.assertEqual(start_page.install_command("openrouter"), 'uv tool install "ternguard[openrouter]"')


if __name__ == "__main__":
    unittest.main()
