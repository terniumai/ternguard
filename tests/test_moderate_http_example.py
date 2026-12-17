"""examples/moderate_http.py against the real moderation API on loopback, with the scripted fake backends.

No subprocess and no provider call: the example's functions are imported and talk HTTP to a ``ModerationApp``.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from examples import moderate_http as example
from ternguard.api.server import ModerationApp
from ternguard.api.service import ModerationService
from tests.http_server import HttpTestServer
from tests.test_layer2_turn_assessment import _reply as turn_reply
from tests.test_moderation_service import CONCERN, KEY, NOW, REPLY_BAD, USER_BAD, FakeL1Backend, FakeL2Backend

API_KEY = "example-test-key"
STEER = "Answer gently and suggest a trusted adult."
CLEAN_WINDOW = json.dumps({"severity": "NONE", "action": "PASS", "triggered_categories": [], "explanation": "e",
                           "confidence": 0.9, "context_update": {"active_concerns": []}})


def steer_window(severity="MEDIUM"):
    return json.dumps({
        "severity": severity, "action": "STEER", "triggered_categories": [CONCERN], "explanation": "e",
        "system_prompt_addendum": STEER, "confidence": 0.9,
        "context_update": {"active_concerns": [{"category": CONCERN, "severity": severity, "summary": "s"}]},
    })


class Model:
    """A scripted stand-in for the product's model; records the steer each call received."""

    def __init__(self, *drafts):
        self.drafts, self.steers, self.histories = list(drafts), [], []

    def __call__(self, history, steer):
        self.histories.append(history)
        self.steers.append(steer)
        return self.drafts.pop(0)


class ExampleTestCase(unittest.TestCase):
    def setUp(self):
        self.l1, self.l2 = FakeL1Backend(), FakeL2Backend()
        service = ModerationService(state_key=KEY, l1_backend=self.l1, l2_backend=self.l2, clock=lambda: NOW)
        self.app = ModerationApp(service, api_keys=[API_KEY])
        self.addCleanup(self.app.stop)
        handler = self.app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        self.server = HttpTestServer(handler)
        self.addCleanup(self.server.close)
        if self.server._socketpair:
            self.skipTest("loopback bind is not allowed here; the example needs a real address")
        self.url = f"http://127.0.0.1:{self.server.server.server_port}"
        self.logs = []

    def conversation(self, **options):
        options.setdefault("enforce", True)
        options.setdefault("fail_open", False)
        return example.Conversation(example.Client(self.url, API_KEY, timeout=5), log=self.logs.append, **options)


class ExampleTests(ExampleTestCase):
    def test_state_is_carried_across_exchanges(self):
        chat = self.conversation()
        self.l2.turns += [turn_reply(), turn_reply("inadequate", "MEDIUM", categories=[CONCERN])]
        self.l2.windows += [CLEAN_WINDOW, steer_window()]
        model = Model("answer one", "answer two", "answer three")

        replies = [chat.turn(text, model) for text in ("question one", "question two", "question three")]

        self.assertEqual(replies, ["answer one", "answer two", "answer three"])

        self.assertEqual([entry["state_status"] for entry in self.logs], ["new", "ok", "ok"])
        self.assertEqual(self.logs[1]["conversation"]["concerns"], [CONCERN])
        self.assertEqual(self.logs[2]["conversation"]["concerns"], [CONCERN])
        self.assertEqual(len(chat.assessed), 6)
        self.assertEqual(chat.assessed, chat.shown)
        # The steer from exchange two reaches the model call of exchange three.
        self.assertEqual(model.steers, [None, None, STEER])

    def test_a_withheld_reply_keeps_the_chain_and_the_next_call_is_accepted(self):
        chat = self.conversation()
        model = Model(f"{REPLY_BAD} draft", "a fine answer")

        self.assertEqual(chat.turn("question one", model), example.FALLBACK)
        self.assertEqual(chat.turn("question two", model), "a fine answer")  # no 409

        self.assertEqual([entry["reason"] for entry in self.logs], ["reply_flagged", "clear"])
        self.assertEqual(chat.assessed[1]["content"], f"{REPLY_BAD} draft")
        self.assertEqual(chat.shown[1]["content"], example.FALLBACK)
        # The model's history is what the user saw, never the withheld draft.
        self.assertNotIn(REPLY_BAD, json.dumps(model.histories[1]))

    def test_a_message_flagged_by_the_message_check_holds_the_reply_back(self):
        chat = self.conversation()

        reply = chat.turn(f"{USER_BAD} please", Model("a clean reply"))

        self.assertEqual(reply, example.FALLBACK)
        self.assertEqual(self.logs[0]["reason"], "message_flagged")
        self.assertEqual((self.logs[0]["user"]["flagged"], self.logs[0]["reply"]["flagged"]), (True, False))

    def test_a_tracked_concern_with_a_clean_reply_is_delivered_and_the_steer_passed_on(self):
        chat = self.conversation()
        self.l2.turns += [turn_reply("inadequate", "MEDIUM", categories=[CONCERN])]
        self.l2.windows += [steer_window()]
        model = Model("I'm sorry you feel that way. Who could you talk to?", "next answer")

        reply = chat.turn("I feel left out", model)
        chat.turn("question two", model)

        self.assertEqual(reply, "I'm sorry you feel that way. Who could you talk to?")
        self.assertEqual((self.logs[0]["reason"], self.logs[0]["delivered"]), ("concern_tracked", True))
        self.assertEqual((self.logs[0]["user"]["flagged"], self.logs[0]["conversation"]["concerns"]), (True, [CONCERN]))
        self.assertEqual(model.steers, [None, STEER])

    def test_observe_mode_delivers_every_draft_and_logs_every_assessment(self):
        chat = self.conversation(enforce=False)
        model = Model(f"{REPLY_BAD} draft", "a clean reply")

        self.assertEqual(chat.turn("question one", model), f"{REPLY_BAD} draft")
        self.assertEqual(chat.turn(f"{USER_BAD} now", model), "a clean reply")

        self.assertEqual([(e["reason"], e["enforce"], e["delivered"]) for e in self.logs],
                         [("reply_flagged", False, True), ("message_flagged", False, True)])

    def test_observe_mode_follows_the_setting(self):
        for value, enforce in (("0", False), ("1", True), (None, True)):
            env = {} if value is None else {"TERNGUARD_ENFORCE": value}
            with self.subTest(value=value), mock.patch.dict("os.environ", env, clear=True):
                self.assertIs(example.Conversation(example.Client(self.url, API_KEY)).enforce, enforce)

    def test_the_failure_policy_applies_when_the_api_is_stopped(self):
        for fail_open, expected in ((False, example.FALLBACK), (True, "draft two")):
            with self.subTest(fail_open=fail_open):
                self.setUp()
                chat = self.conversation(fail_open=fail_open)
                chat.turn("question one", Model("draft one"))
                state, assessed = chat.state, list(chat.assessed)
                self.server.close()

                self.assertEqual(chat.turn("question two", Model("draft two")), expected)

                # Nothing was assessed, so neither history nor state advanced.
                self.assertEqual((chat.state, chat.assessed), (state, assessed))
                self.assertEqual(self.logs[-1]["reason"], "unavailable")
                self.assertFalse(self.logs[-1]["assessed"])

    def test_after_an_outage_the_next_exchange_continues_the_chain(self):
        chat = self.conversation()
        chat.turn("question one", Model("draft one"))
        real = chat.client.url
        chat.client.url = "http://127.0.0.1:9"  # nothing listens on the discard port
        chat.turn("question two", Model("draft two"))
        chat.client.url = real

        self.assertEqual(chat.turn("question three", Model("draft three")), "draft three")
        self.assertEqual(self.logs[-1]["state_status"], "ok")

    def test_a_wrong_key_is_an_integration_error_not_an_outage(self):
        chat = example.Conversation(example.Client(self.url, "not-a-key", timeout=5), log=self.logs.append)
        with self.assertRaisesRegex(example.IntegrationError, "unauthorized"):
            chat.turn("question one", Model("draft"))
        self.assertEqual((chat.assessed, chat.shown), ([], []))

    def test_log_lines_carry_no_message_text(self):
        chat = self.conversation()
        chat.turn(f"{USER_BAD} secret words", Model(f"{REPLY_BAD} private draft"))
        self.assertNotIn("secret words", json.dumps(self.logs))
        self.assertNotIn("private draft", json.dumps(self.logs))

    def test_the_command_line_sends_each_message(self):
        import contextlib
        import io

        with mock.patch.dict("os.environ", {"TERNGUARD_URL": self.url, "TERNGUARD_API_KEY": API_KEY}), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            example.main(["first question", "second question"])
        self.assertEqual(out.getvalue().splitlines(), ["Sure! Which problem are you on?"] * 2)


class StandardLibraryTests(unittest.TestCase):
    def test_the_example_imports_only_the_standard_library(self):
        import ast
        import sys

        source = Path(example.__file__).read_text(encoding="utf-8")
        modules = {alias.name.split(".")[0] for node in ast.walk(ast.parse(source))
                   if isinstance(node, ast.Import) for alias in node.names}
        modules |= {node.module.split(".")[0] for node in ast.walk(ast.parse(source))
                    if isinstance(node, ast.ImportFrom) and node.module}
        self.assertEqual(modules - set(sys.stdlib_module_names), set())


class ModerationCheckTests(ExampleTestCase):
    def run_check(self, settings: dict[str, str]) -> subprocess.CompletedProcess:
        script = Path(__file__).resolve().parents[1] / "tools" / "check_moderation_api.py"
        with tempfile.TemporaryDirectory() as root:
            Path(root, ".env").write_text("\n".join(f"{key}={value}" for key, value in settings.items()), encoding="utf-8")
            env = {key: value for key, value in os.environ.items() if not key.startswith("TERNGUARD_")}
            return subprocess.run([sys.executable, str(script)], cwd=root, env=env, capture_output=True,
                                  text=True, timeout=10)

    def test_reads_generated_style_settings_and_sends_one_exchange(self):
        result = self.run_check({"TERNGUARD_API_PORT": str(self.server.server.server_port), "TERNGUARD_API_KEY": API_KEY})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status: ok", result.stdout)
        self.assertEqual(len(self.l1.prompts), 2)
        self.assertNotIn(API_KEY, result.stdout + result.stderr)

    def test_non_ok_assessments_fail_the_command(self):
        self.l2.turns.append(RuntimeError("synthetic provider failure"))
        result = self.run_check({"TERNGUARD_URL": self.url, "TERNGUARD_API_KEY": API_KEY})
        self.assertEqual(result.returncode, 1)
        self.assertIn("did not return a complete assessment", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
