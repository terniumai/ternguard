"""Tests for tools/ensure_api_keys.py — `make moderation-api` fills blank local keys in .env."""

import contextlib
import io
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ternguard._dotenv import fill_blank_values, load_dotenv, read_dotenv
from ternguard.api.local_keys import missing_api_keys
from tools.ensure_api_keys import main
from tests.portability import POSIX_PERMISSIONS

KEYS = ("TERNGUARD_STATE_KEY", "TERNGUARD_API_KEYS", "TERNGUARD_DIAGNOSTIC_API_KEYS", "TERNGUARD_API_KEY")


def parse(path):
    """The values load_dotenv would read, quotes stripped."""
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {key: value.strip().strip("'\"") for key, value in pairs}


class LoadDotenvTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows read-only attribute")
    def test_read_only_keys_do_not_leave_a_temporary_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("EXISTING=original\n")
            path.chmod(stat.S_IREAD)
            try:
                with self.assertRaises(PermissionError):
                    fill_blank_values(path, {"NEW": "synthetic"})
                self.assertEqual(list(path.parent.iterdir()), [path])
                self.assertEqual(read_dotenv(path), {"EXISTING": "original"})
            finally:
                path.chmod(stat.S_IWRITE)

    def test_fills_gaps_only_and_strips_quotes_comments_and_blanks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("# comment\n\nTG_DOTENV_NEW = 'quoted'\nTG_DOTENV_SET=from-file\nnot a pair\n=orphan\n")
            with mock.patch.dict(os.environ, {"TG_DOTENV_SET": "real"}):
                load_dotenv(path)
                load_dotenv(Path(tmp) / "missing.env")
                self.assertEqual((os.environ["TG_DOTENV_NEW"], os.environ["TG_DOTENV_SET"]), ("quoted", "real"))
                self.assertNotIn("", os.environ)

    def test_a_blank_variable_does_not_hide_a_saved_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("TG_DOTENV_EMPTY=from-file\nTG_DOTENV_SPACE=from-file\nTG_DOTENV_SET=from-file\n")
            with mock.patch.dict(os.environ, {"TG_DOTENV_EMPTY": "", "TG_DOTENV_SPACE": " ", "TG_DOTENV_SET": "real"}):
                load_dotenv(path)
                self.assertEqual([os.environ[f"TG_DOTENV_{name}"] for name in ("EMPTY", "SPACE", "SET")],
                                 ["from-file", "from-file", "real"])


    def test_reads_a_byte_order_mark_crlf_and_utf16_as_windows_editors_write_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_bytes(b"\xef\xbb\xbfOPENROUTER_API_KEY=sk-or-bom\r\nANTHROPIC_API_KEY=sk-ant-crlf\r\n")
            self.assertEqual(read_dotenv(path), {"OPENROUTER_API_KEY": "sk-or-bom", "ANTHROPIC_API_KEY": "sk-ant-crlf"})
            path.write_text("OPENROUTER_API_KEY=sk-or-utf16\r\n", encoding="utf-16")
            self.assertEqual(read_dotenv(path), {"OPENROUTER_API_KEY": "sk-or-utf16"})
            fill_blank_values(path, {"TERNGUARD_STATE_KEY": "s"})
            self.assertEqual(read_dotenv(path), {"OPENROUTER_API_KEY": "sk-or-utf16", "TERNGUARD_STATE_KEY": "s"})


class MissingKeysTests(unittest.TestCase):
    def test_a_blank_environment_gets_every_key_and_one_shared_diagnostic_client_key(self):
        generated = missing_api_keys({})

        self.assertEqual(set(generated), set(KEYS))
        self.assertEqual(generated["TERNGUARD_API_KEYS"], generated["TERNGUARD_DIAGNOSTIC_API_KEYS"])
        self.assertEqual(generated["TERNGUARD_API_KEY"], generated["TERNGUARD_API_KEYS"])

    def test_operator_values_are_kept_and_the_client_key_follows_them(self):
        generated = missing_api_keys({"TERNGUARD_STATE_KEY": "s", "TERNGUARD_API_KEYS": "a,b",
                                      "TERNGUARD_DIAGNOSTIC_API_KEYS": "b"})

        self.assertEqual(generated, {"TERNGUARD_API_KEY": "b"})

    def test_nothing_is_generated_when_everything_is_set(self):
        self.assertEqual(missing_api_keys({"TERNGUARD_STATE_KEY": "s", "TERNGUARD_API_KEYS": "a",
                                           "TERNGUARD_API_KEY": "a"}), {})


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = Path(self.tmp.name) / ".env"

    def run_main(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--env-file", str(self.env)], environ={}), 0)
        return output.getvalue()

    def test_blank_lines_are_filled_in_place_and_other_lines_are_kept(self):
        self.env.write_text("# comment\nOPENROUTER_API_KEY=sk-or-x\nTERNGUARD_STATE_KEY=\nTERNGUARD_API_KEYS=''\n")
        self.env.chmod(0o640)

        output = self.run_main()

        values = parse(self.env)
        self.assertTrue(self.env.read_text().startswith("# comment\nOPENROUTER_API_KEY=sk-or-x\nTERNGUARD_STATE_KEY="))
        self.assertTrue(all(values[key] for key in KEYS))
        self.assertEqual(sum(line.startswith("TERNGUARD_STATE_KEY=") for line in self.env.read_text().splitlines()), 1)
        if POSIX_PERMISSIONS:
            self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o640)
        self.assertNotIn(values["TERNGUARD_STATE_KEY"], output)  # names only, never values

    def test_local_server_keys_still_supply_a_local_client_key(self):
        self.env.write_text("TERNGUARD_API_KEYS=a,b\nTERNGUARD_DIAGNOSTIC_API_KEYS=b\n")
        self.run_main()
        self.assertEqual(parse(self.env)["TERNGUARD_API_KEY"], "b")

    def test_a_second_run_changes_nothing(self):
        self.run_main()
        first = self.env.read_text()

        self.assertEqual(self.run_main(), "")
        self.assertEqual(self.env.read_text(), first)

    @unittest.skipUnless(POSIX_PERMISSIONS, "needs POSIX file modes")
    def test_a_new_file_is_owner_only(self):
        self.run_main()

        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600)

    def test_a_set_value_is_never_overwritten(self):
        self.env.write_text("TERNGUARD_STATE_KEY=keep\n")

        fill_blank_values(self.env, {"TERNGUARD_STATE_KEY": "new", "OTHER": "x"})

        self.assertEqual(self.env.read_text(), "TERNGUARD_STATE_KEY=keep\nOTHER=x\n")
        self.assertFalse([name for name in os.listdir(self.tmp.name) if name.endswith(".tmp")])


if __name__ == "__main__":
    unittest.main()
