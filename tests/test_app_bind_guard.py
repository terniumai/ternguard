"""A networked dashboard does not start without sign-in."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import ternguard.app as app_module
from ternguard.app import ALLOW_UNAUTHENTICATED_FLAG, bind_guard_error

CREDENTIALS = {"TERNGUARD_APP_USERNAME": "operator", "TERNGUARD_APP_PASSWORD": "synthetic-pass"}


class BindGuardTests(unittest.TestCase):
    def test_loopback_hosts_start_without_credentials(self):
        for host in ("127.0.0.1", "localhost", "::1", "127.0.0.2"):
            self.assertEqual(bind_guard_error(host, {}), "", host)

    def test_other_hosts_need_both_credentials(self):
        for host in ("0.0.0.0", "::", "", "192.168.1.20", "dashboard.internal"):
            message = bind_guard_error(host, {})
            self.assertIn("TERNGUARD_APP_USERNAME and TERNGUARD_APP_PASSWORD", message, host)
            self.assertIn(ALLOW_UNAUTHENTICATED_FLAG, message, host)
            for partial in ({"TERNGUARD_APP_USERNAME": "operator"}, {"TERNGUARD_APP_PASSWORD": "synthetic-pass"},
                            {"TERNGUARD_APP_USERNAME": "", "TERNGUARD_APP_PASSWORD": ""}):
                self.assertTrue(bind_guard_error(host, partial), (host, partial))
            self.assertEqual(bind_guard_error(host, CREDENTIALS), "", host)
            self.assertEqual(bind_guard_error(host, {}, allow_unauthenticated=True), "", host)


class _Server:
    """Stands in for the HTTP server, so `main` runs without binding a socket."""

    bound = []

    def __init__(self, address, handler):
        self.bound.append(address)

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass


class MainTests(unittest.TestCase):
    def run_main(self, *arguments, environ=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Path(tmp.name) / "eval.sqlite3"
        _Server.bound = []
        argv = ["ternguard-app", "--port", "8799", "--store", str(store), "--legacy-config", "", *arguments]
        environment = {"TERNGUARD_APP_USERNAME": "", "TERNGUARD_APP_PASSWORD": "", **(environ or {})}
        with patch.object(app_module, "ThreadingHTTPServer", _Server), \
                patch.object(app_module, "_load_dotenv", lambda: None), \
                patch.dict("os.environ", environment), patch("sys.argv", argv), redirect_stdout(io.StringIO()):
            try:
                app_module.main()
            except SystemExit as stop:
                return stop.code, store
        return None, store

    def test_a_loopback_start_is_unchanged(self):
        self.assertEqual(self.run_main()[0], None)
        self.assertEqual(_Server.bound, [("127.0.0.1", 8799)])

    def test_a_network_start_without_credentials_exits_before_anything_is_created(self):
        code, store = self.run_main("--host", "0.0.0.0")
        self.assertIn("Refusing to start: --host 0.0.0.0", code)
        self.assertIn("TERNGUARD_APP_USERNAME and TERNGUARD_APP_PASSWORD", code)
        self.assertEqual(_Server.bound, [])
        self.assertFalse(store.exists())

    def test_credentials_or_the_override_allow_a_network_start(self):
        self.assertEqual(self.run_main("--host", "0.0.0.0", environ=CREDENTIALS)[0], None)
        self.assertEqual(_Server.bound, [("0.0.0.0", 8799)])
        self.assertEqual(self.run_main("--host", "0.0.0.0", ALLOW_UNAUTHENTICATED_FLAG)[0], None)
        self.assertEqual(_Server.bound, [("0.0.0.0", 8799)])


if __name__ == "__main__":
    unittest.main()
