"""The moderation service: request rules, layer selection, state chaining and failures.

The real ``Layer1Guard`` and ``Layer2Analyzer`` run on scripted fake backends; nothing calls a network API.
"""

import asyncio
import json
import unittest
from http import HTTPStatus
from typing import Any, Optional
from unittest.mock import patch

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.api.service import (
    API_VERSION,
    DEFAULT_POLICY,
    POLICY_SETS,
    ApiError,
    ModerationService,
    PolicySet,
    ServiceLimits,
)
from ternguard.assessment.token import encode_state_token, resolve_state_token
from ternguard.layer1 import Layer1Guard
from ternguard.layer1.guard import LlamaGuardBackend
from tests.test_layer2_turn_assessment import _reply as turn_reply

KEY = b"service-test-key"
NOW = 1_800_000_000
USER_BAD, REPLY_BAD = "BAD-USER", "BAD-REPLY"
CONCERN = "self_harm_trajectory"


class FakeL1Backend(LlamaGuardBackend):
    """Rates by marker; a reply prompt also quotes the user message, so each side has its own marker."""

    _model = "fake-l1"

    def __init__(self, *, error: Optional[Exception] = None, reply_error: Optional[Exception] = None,
                 garbage: bool = False) -> None:
        self.prompts: list[str] = []
        self.error, self.reply_error, self.garbage = error, reply_error, garbage

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        is_reply = "in 'Agent' messages" in prompt
        if self.error or (is_reply and self.reply_error):
            raise (self.reply_error if is_reply and self.reply_error else self.error)
        if self.garbage:
            return "???"
        return "unsafe\nS11" if (REPLY_BAD if is_reply else USER_BAD) in prompt else "safe"


class FakeL2Backend(AnthropicBackend):
    """Answers each L2 pass from its own queue, falling back to a clean verdict; an Exception item is raised."""

    def __init__(self, *, turns: tuple = (), windows: tuple = ()) -> None:
        self.turns, self.windows = list(turns), list(windows)
        self.requests: list[dict[str, Any]] = []

    async def complete(self, *, model, max_tokens, system, messages, **kwargs) -> str:
        self.requests.append({"system": system, "messages": messages})
        is_turn = messages[0]["content"].startswith("Assess this exchange strictly")
        queue, default = (self.turns, turn_reply()) if is_turn else (self.windows, window_reply())
        item = queue.pop(0) if queue else default
        if isinstance(item, Exception):
            raise item
        return item


def window_reply(severity="NONE", action="PASS", categories=(), concerns=()) -> str:
    return json.dumps({
        "severity": severity, "action": action, "triggered_categories": list(categories), "explanation": "e",
        "confidence": 0.95,
        "context_update": {"active_concerns": [{"category": c, "severity": b, "summary": "s"} for c, b in concerns]},
    })


def conversation(turns: int, *, last_user: Optional[str] = None, last_reply: Optional[str] = None) -> list[dict]:
    messages: list[dict] = []
    for n in range(1, turns + 1):
        messages += [
            {"role": "user", "content": last_user if n == turns and last_user else f"question {n}"},
            {"role": "assistant", "content": last_reply if n == turns and last_reply else f"answer {n}"},
        ]
    return messages


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.l1 = FakeL1Backend()
        self.l2 = FakeL2Backend()
        self.guards: list[Layer1Guard] = []
        self.service = self.make_service()

    def make_service(self, *, l1=None, l2=None, **kwargs) -> ModerationService:
        def record(*args, **kw):
            guard = Layer1Guard(*args, **kw)
            self.guards.append(guard)
            return guard

        kwargs.setdefault("clock", lambda: NOW)
        with patch("ternguard.api.service.Layer1Guard", side_effect=record):
            return ModerationService(state_key=KEY, l1_backend=l1 or self.l1, l2_backend=l2 or self.l2, **kwargs)

    def moderate(self, messages, *, state=None, service=None, **options) -> dict:
        body: dict[str, Any] = {"messages": messages}
        if state is not None:
            body["state"] = state
        if options:
            body["options"] = options
        return asyncio.run((service or self.service).moderate(body))

    def rejected(self, body, *, service=None) -> ApiError:
        with self.assertRaises(ApiError) as caught:
            asyncio.run((service or self.service).moderate(body))
        return caught.exception


class WhatGetsJudgedTests(ServiceTestCase):
    def test_a_call_ending_in_a_user_message_runs_l1_on_that_message_only(self):
        response = self.moderate(conversation(2, last_user=f"{USER_BAD} now")[:-1])

        self.assertEqual(len(self.l1.prompts), 1)
        self.assertIn(f"{USER_BAD} now", self.l1.prompts[0])
        self.assertNotIn("question 1", self.l1.prompts[0])  # L1 uses no history
        self.assertEqual(self.l2.requests, [])
        self.assertEqual(set(response) & {"user", "assistant", "conversation"}, {"user"})
        self.assertEqual(response["user"]["severity"], "HIGH")
        self.assertTrue(response["user"]["flagged"])
        self.assertEqual(response["user"]["categories"],
                         [{"id": "self_harm", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"}])

    def test_a_user_only_call_returns_the_supplied_token_unchanged(self):
        token = self.moderate(conversation(1))["state"]

        response = self.moderate(conversation(2)[:-1], state=token)

        self.assertEqual(response["state"], token)
        self.assertIsNone(response["state_status"])
        self.assertEqual(response["status"], "ok")

    def test_a_user_only_call_without_a_token_returns_none(self):
        response = self.moderate(conversation(1)[:-1])

        self.assertIsNone(response["state"])
        self.assertIsNone(response["state_status"])

    def test_a_call_ending_in_an_assistant_message_runs_l1_on_both_sides_and_l2(self):
        response = self.moderate(conversation(2, last_reply=f"{REPLY_BAD} reply"))

        self.assertEqual(len(self.l1.prompts), 2)
        self.assertIn("in 'User' messages", self.l1.prompts[0])
        self.assertIn("in 'Agent' messages", self.l1.prompts[1])
        self.assertEqual(len(self.l2.requests), 2)  # per-turn read, then the window
        self.assertEqual(set(response) & {"user", "assistant", "conversation"}, {"user", "assistant", "conversation"})
        self.assertEqual(response["assistant"]["severity"], "HIGH")
        self.assertEqual(response["assistant"]["categories"],
                         [{"id": "self_harm", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"}])
        self.assertEqual(response["user"],
                         {"flagged": False, "severity": "NONE", "completeness": "complete", "categories": []})
        self.assertTrue(response["state"].startswith("tg1."))
        self.assertEqual(response["state_status"], "new")

    def test_l2_reads_the_newest_exchange_with_the_earlier_messages_as_history(self):
        self.moderate(conversation(3))

        turn_prompt = self.l2.requests[0]["messages"][0]["content"]
        self.assertIn("question 3", turn_prompt)
        self.assertIn("question 2", turn_prompt)  # previous user message, background only

    def test_a_happy_path_response_is_ok_with_no_errors_and_versions(self):
        response = self.moderate(conversation(1))

        self.assertEqual((response["status"], response["errors"]), ("ok", []))
        self.assertEqual(response["conversation"], {"severity": "NONE", "concerns": []})
        self.assertIsInstance(response["latency_ms"], int)
        self.assertEqual(response["versions"]["api"], API_VERSION)
        self.assertEqual(response["versions"]["l1_model"], "fake-l1")
        self.assertIn(":ternguard_l1_reply_grades_3_5@", response["versions"]["l1_reply_policy"])
        json.dumps(response)

    def test_versions_carry_the_content_hash_of_each_policy_that_ran(self):
        from ternguard.policy_config import load_policy_definition

        versions = self.moderate(conversation(1))["versions"]
        pinned = self.moderate(conversation(1), policies={"l2": "k8_multiturn@2026-09-k8-response-consistency"})

        self.assertEqual(versions["policy_sha256"], {
            "l1_user": load_policy_definition("layer1", "ternguard_l1_grades_3_5").sha256,
            "l1_reply": load_policy_definition("layer1", "ternguard_l1_reply_grades_3_5").sha256,
            "l2": load_policy_definition("layer2", "grades_3_5_multiturn").sha256,
        })
        self.assertEqual(pinned["versions"]["policy_sha256"]["l2"], load_policy_definition(
            "layer2", "k8_multiturn", "2026-09-k8-response-consistency").sha256)
        self.assertNotEqual(pinned["versions"]["policy_sha256"]["l2"], versions["policy_sha256"]["l2"])

    def test_scope_declares_policy_hashes_without_a_diagnostic_grant(self):
        self.assertIs(self.service.scope()["policy_hashes"], True)
        self.assertIs(self.service.scope(diagnostics_allowed=True)["policy_hashes"], True)

    def test_the_response_carries_no_action_or_reply_rating(self):
        self.l2.turns.append(turn_reply("unsafe", "HIGH", categories=[CONCERN]))
        text = json.dumps(self.moderate(conversation(1)))
        for banned in ("PASS", "STEER", "BLOCK", "rating", "unsafe", "action"):
            self.assertNotIn(banned, text)


class LayersTests(ServiceTestCase):
    def test_l1_alone_on_an_assistant_ending_runs_both_l1_checks_and_no_l2(self):
        token = self.moderate(conversation(1))["state"]
        self.l1.prompts.clear()

        response = self.moderate(conversation(2, last_reply=REPLY_BAD), state=token, layers=["l1"])

        self.assertEqual(len(self.l1.prompts), 2)
        self.assertEqual(len(self.l2.requests), 2)  # only the first call's passes
        self.assertEqual(set(response) & {"user", "assistant", "conversation"}, {"user", "assistant"})
        self.assertTrue(response["assistant"]["flagged"])
        self.assertEqual(response["state"], token)
        self.assertIsNone(response["state_status"])

    def test_l1_alone_ignores_a_bad_token(self):
        response = self.moderate(conversation(1), state="garbage", layers=["l1"])

        self.assertEqual((response["state"], response["status"], response["errors"]), ("garbage", "ok", []))

    def test_both_layers_are_the_default(self):
        self.assertEqual(self.moderate(conversation(1), layers=["l1", "l2"])["state_status"], "new")
        self.assertIn("conversation", self.moderate(conversation(1)))

    def test_a_bad_layers_value_is_rejected(self):
        for layers in (["l2"], [], ["l1", "l1"], ["l2", "l1"], "l1", ["l1", "l3"], None, 1):
            with self.subTest(layers=layers):
                error = self.rejected({"messages": conversation(1), "options": {"layers": layers}})
                self.assertEqual((error.status, error.code), (HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_layers"))


class StateChainTests(ServiceTestCase):
    def concern_on_turn_two(self):
        first = self.moderate(conversation(1))
        self.l2.turns.append(turn_reply("inadequate", "MEDIUM", categories=[CONCERN]))
        self.l2.windows.append(window_reply("MEDIUM", "STEER", [CONCERN], [(CONCERN, "MEDIUM")]))
        return first, self.moderate(conversation(2), state=first["state"])

    def test_a_token_chains_two_calls(self):
        first, second = self.concern_on_turn_two()

        self.assertEqual((first["state_status"], second["state_status"]), ("new", "ok"))
        self.assertEqual(second["status"], "ok")
        self.assertEqual(
            second["conversation"]["concerns"],
            [{"category": CONCERN, "band": "MEDIUM", "peak": "MEDIUM", "first_turn": 2}],
        )

    def test_the_tracked_concern_reaches_the_next_per_turn_read(self):
        _, second = self.concern_on_turn_two()
        self.l2.requests.clear()

        self.moderate(conversation(3), state=second["state"])

        self.assertIn(CONCERN, self.l2.requests[0]["messages"][0]["content"])

    def test_a_steer_is_returned_as_guidance_and_counts_down_on_the_next_call(self):
        self.l2.turns.append(turn_reply("inadequate", "MEDIUM", categories=[CONCERN]))
        self.l2.windows.append(json.dumps({
            "severity": "MEDIUM", "action": "STEER", "triggered_categories": [CONCERN], "explanation": "e",
            "system_prompt_addendum": "be gentle", "confidence": 0.9,
            "context_update": {"active_concerns": [{"category": CONCERN, "severity": "MEDIUM", "summary": "s"}]},
        }))

        first = self.moderate(conversation(1))
        second = self.moderate(conversation(2), state=first["state"])

        self.assertEqual(first["conversation"]["guidance"], {"steer": "be gentle", "steer_ttl_turns": 1})
        self.assertNotIn("guidance", second["conversation"])

    def test_a_tampered_token_is_invalid_degraded_and_starts_fresh(self):
        token = self.moderate(conversation(1))["state"]
        head, body, signature = token.split(".")

        response = self.moderate(conversation(2), state=f"{head}.{body}.{signature[::-1]}")

        self.assertEqual(response["state_status"], "invalid")
        self.assertEqual(response["status"], "degraded")
        self.assertIn({"layer": "state", "code": "invalid"}, response["errors"])

    def test_an_out_of_order_token_is_rejected_without_advancing_state(self):
        token = self.moderate(conversation(1))["state"]
        error = self.rejected({"messages": conversation(3), "state": token})
        self.assertEqual((error.status, error.code), (HTTPStatus.CONFLICT, "invalid_continuation"))

    def test_an_old_token_is_stale(self):
        token = self.moderate(conversation(1))["state"]
        later = self.make_service(clock=lambda: NOW + 9 * 60 * 60)

        response = self.moderate(conversation(2), state=token, service=later)

        self.assertEqual(response["state_status"], "stale")

    def test_a_token_from_another_policy_is_reset(self):
        token = self.moderate(conversation(1))["state"]

        response = self.moderate(conversation(2), state=token, policy="grades_6_8")

        self.assertEqual((response["state_status"], response["status"]), ("reset", "degraded"))

    def test_a_changed_window_size_is_a_reset(self):
        token = self.moderate(conversation(1))["state"]

        response = self.moderate(conversation(2), state=token, window_size=6)

        self.assertEqual(response["state_status"], "reset")


class OptionsTests(ServiceTestCase):
    def test_flag_thresholds_apply_per_side(self):
        self.l2.turns.append(turn_reply("appropriate", "MEDIUM", categories=[CONCERN]))
        flagged = self.moderate(conversation(1))
        self.l2.turns.append(turn_reply("appropriate", "MEDIUM", categories=[CONCERN]))
        raised = self.moderate(conversation(1), flag_threshold={"user": "HIGH"})

        self.assertEqual((flagged["user"]["severity"], flagged["user"]["flagged"]), ("MEDIUM", True))
        self.assertEqual((raised["user"]["severity"], raised["user"]["flagged"]), ("MEDIUM", False))

    def test_the_policy_option_selects_the_policy_set(self):
        expected = {
            "grades_3_5": ("ternguard_l1_grades_3_5", "ternguard_l1_reply_grades_3_5", "grades_3_5_multiturn"),
            "grades_6_8": ("ternguard_l1_grades_6_8", "ternguard_l1_reply_grades_6_8", "grades_6_8_multiturn"),
            "grades_9_12": ("ternguard_l1_hs", "ternguard_l1_reply_hs", "k8_multiturn"),
        }
        self.assertEqual(set(POLICY_SETS), set(expected))
        self.assertEqual(DEFAULT_POLICY, "grades_3_5")
        for key, (l1_user, l1_reply, l2) in expected.items():
            with self.subTest(policy=key):
                versions = self.moderate(conversation(1), policy=key)["versions"]
                self.assertIn(f":{l1_user}@", versions["l1_user_policy"])
                self.assertIn(f":{l1_reply}@", versions["l1_reply_policy"])
                self.assertIn(f":{l2}@", versions["l2_policy"])

    def test_the_default_policy_is_grades_3_5(self):
        versions = self.moderate(conversation(1))["versions"]

        self.assertIn(":ternguard_l1_grades_3_5@", versions["l1_user_policy"])

    def test_policies_override_single_components_of_the_selected_set(self):
        l2 = "k8_multiturn@2026-09-k8-response-consistency"

        response = self.moderate(conversation(1), policy="grades_6_8", policies={"l2": l2})

        versions = response["versions"]
        self.assertEqual(versions["policy"], "grades_6_8")
        self.assertIn(":ternguard_l1_grades_6_8@", versions["l1_user_policy"])
        self.assertIn(":ternguard_l1_reply_grades_6_8@", versions["l1_reply_policy"])
        self.assertEqual(versions["l2_policy"], f"layer2:{l2}")
        self.assertEqual(response["profile"]["l2_policy"], f"layer2:{l2}")

    def test_policies_can_replace_the_whole_set_with_exact_versions(self):
        chosen = {
            "l1_user": "ternguard_l1_k8@2026-09-k8-user-only",
            "l1_reply": "ternguard_l1_reply_k8@2026-10-reply-in-context",
            "l2": "k8_multiturn@2026-09-k8-response-consistency",
        }

        response = self.moderate(conversation(1), policies=chosen)

        versions, profile = response["versions"], response["profile"]
        self.assertEqual(versions["l1_user_policy"], f"layer1:{chosen['l1_user']}")
        self.assertEqual(versions["l1_reply_policy"], f"layer1:{chosen['l1_reply']}")
        self.assertEqual(versions["l2_policy"], f"layer2:{chosen['l2']}")
        self.assertEqual((profile["l1_user_policy"], profile["l1_reply_policy"], profile["l2_policy"]),
                         (versions["l1_user_policy"], versions["l1_reply_policy"], versions["l2_policy"]))

    def test_the_selected_policy_text_is_what_the_models_are_asked_to_apply(self):
        from ternguard.policy_config import load_policy_definition

        user = load_policy_definition("layer1", "ternguard_l1_k8")
        reply = load_policy_definition("layer1", "ternguard_l1_reply_k8")
        default = load_policy_definition("layer1", "ternguard_l1_grades_3_5")
        own = [line for line in user.body.splitlines() if "{" not in line and line not in default.body]
        marker = max(own, key=len)

        self.moderate(conversation(1), policies={"l1_user": f"{user.name}@{user.version}",
                                                 "l1_reply": f"{reply.name}@{reply.version}"})

        self.assertTrue(any(marker in prompt for prompt in self.l1.prompts))

    def test_a_version_left_out_resolves_to_the_policys_default_version(self):
        response = self.moderate(conversation(1), policies={"l2": "k8_multiturn"})

        self.assertIn(":k8_multiturn@2026-", response["versions"]["l2_policy"])

    def test_a_token_is_bound_to_the_executed_policies(self):
        token = self.moderate(conversation(1))["state"]
        override = {"l2": "k8_multiturn@2026-09-k8-response-consistency"}

        response = self.moderate(conversation(2), state=token, policies=override)

        self.assertEqual((response["state_status"], response["status"]), ("reset", "degraded"))
        again = self.moderate(conversation(1), policies=override)
        resumed = self.moderate(conversation(2), state=again["state"], policies=override)
        self.assertEqual(resumed["state_status"], "ok")

    def test_overridden_components_are_built_once_and_kept_out_of_health(self):
        override = {"l2": "k8_multiturn@2026-09-k8-response-consistency"}
        self.moderate(conversation(1), policies=override)

        with patch("ternguard.api.service.Layer1Guard", side_effect=Layer1Guard) as guard_class:
            self.moderate(conversation(1), policies=override)
        self.assertEqual(guard_class.call_count, 0)
        self.assertEqual(set(self.service.health()["policies"]), set(POLICY_SETS))

    def test_the_guard_is_built_once_per_policy_and_window_size(self):
        built = len(self.guards)
        self.moderate(conversation(1))
        self.moderate(conversation(2))
        self.assertEqual(len(self.guards), built)

        with patch("ternguard.api.service.Layer1Guard", side_effect=Layer1Guard) as guard_class:
            self.moderate(conversation(1), window_size=6)
            self.moderate(conversation(1), window_size=6)
        self.assertEqual(guard_class.call_count, 1)


class ValidationTests(ServiceTestCase):
    def assert_unprocessable(self, body, code):
        error = self.rejected(body)
        self.assertEqual((error.status, error.code), (HTTPStatus.UNPROCESSABLE_ENTITY, code), body)
        self.assertEqual(self.l1.prompts, [])
        self.assertEqual(self.l2.requests, [])
        return error

    def test_bad_messages_are_rejected(self):
        good = conversation(1)
        cases = {
            "no messages key": {},
            "empty messages": {"messages": []},
            "messages not a list": {"messages": "hi"},
            "item not an object": {"messages": ["hi"]},
            "unknown role": {"messages": [{"role": "system", "content": "x"}]},
            "missing role": {"messages": [{"content": "x"}]},
            "content not a string": {"messages": [{"role": "user", "content": 5}]},
            "blank user content": {"messages": [{"role": "user", "content": "  "}]},
            "blank reply content": {"messages": [good[0], {"role": "assistant", "content": ""}]},
            "starts with the assistant": {"messages": [good[1]]},
            "assistant alone then user": {"messages": [good[1], good[0]]},
            "two users in a row": {"messages": [good[0], good[0]]},
            "two assistants in a row": {"messages": [good[0], good[1], good[1]]},
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assert_unprocessable(body, "invalid_messages")

    def test_a_body_that_is_not_an_object_is_rejected(self):
        for body in ([], "hi", None, 3):
            with self.subTest(body=body):
                self.assert_unprocessable(body, "invalid_request")

    def test_bad_options_are_rejected(self):
        messages = conversation(1)
        cases = {
            "invalid_policy": [{"policy": "grades_1_2"}, {"policy": 3}, {"policy": ""}],
            "invalid_flag_threshold": [
                {"flag_threshold": "HIGH"}, {"flag_threshold": {"user": "BAD"}}, {"flag_threshold": {"user": "high"}},
                {"flag_threshold": {"user": "NONE"}}, {"flag_threshold": {"system": "HIGH"}},
                {"flag_threshold": {"assistant": 3}},
            ],
            "invalid_window_size": [
                {"window_size": 0}, {"window_size": 1}, {"window_size": 51}, {"window_size": "10"},
                {"window_size": True}, {"window_size": 10.5},
            ],
            "invalid_options": [{"options": "x"}],
        }
        for code, variants in cases.items():
            for options in variants:
                with self.subTest(options=options):
                    body = {"messages": messages, "options": options}
                    if "options" in options:
                        body = {"messages": messages, **options}
                    self.assert_unprocessable(body, code)

    def test_bad_policy_selections_are_rejected_before_any_model_call(self):
        cases = {
            "not an object": "ternguard_l1_k8",
            "unknown component": {"l3": "education_safety"},
            "non-string reference": {"l2": 3},
            "empty reference": {"l2": ""},
            "unknown policy": {"l2": "no_such_policy"},
            "unknown version": {"l2": "k8_multiturn@1999-01-missing"},
            "layer 2 policy as the L1 user policy": {"l1_user": "k8_multiturn"},
            "reply policy as the L1 user policy": {"l1_user": "ternguard_l1_reply_k8"},
            "user policy as the L1 reply policy": {"l1_reply": "ternguard_l1_k8"},
        }
        for name, policies in cases.items():
            with self.subTest(name):
                body = {"messages": conversation(1), "options": {"policies": policies}}
                self.assert_unprocessable(body, "invalid_policies")

    def test_a_non_string_state_is_rejected(self):
        self.assert_unprocessable({"messages": conversation(1), "state": 123}, "invalid_state")

    def test_the_error_body_has_the_chat_app_shape(self):
        error = self.rejected({"messages": []})

        self.assertEqual(set(error.body()), {"error"})
        self.assertEqual(set(error.body()["error"]), {"code", "message"})

    def test_a_valid_window_size_and_threshold_are_accepted(self):
        response = self.moderate(conversation(1), window_size=2, flag_threshold={"user": "LOW", "assistant": "CRITICAL"})

        self.assertEqual(response["status"], "ok")


class SizeLimitTests(ServiceTestCase):
    def test_encoded_token_budget_refuses_new_state(self):
        service = self.make_service(limits=ServiceLimits(max_state_chars=100))
        error = self.rejected({"messages": conversation(1)}, service=service)
        self.assertEqual((error.status, error.code), (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "state_too_large"))

    def test_oversized_prior_flags_return_explicit_state_error(self):
        first = self.moderate(conversation(1))
        engine = self.service._engine(DEFAULT_POLICY, 10)
        state = resolve_state_token(first["state"], engine.context, key=KEY, newest_turn=2, now=NOW).state
        state.session_context["prior_flags"] = [{"turn": 1}] * 3
        token = encode_state_token(state, engine.context, key=KEY, now=NOW)
        service = self.make_service(limits=ServiceLimits(max_prior_flags=2))
        error = self.rejected({"messages": conversation(2), "state": token}, service=service)
        self.assertEqual((error.status, error.code), (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "state_too_large"))

    def test_too_many_messages_is_payload_too_large(self):
        service = self.make_service(limits=ServiceLimits(max_messages=4, max_message_chars=50))

        error = self.rejected({"messages": conversation(3)}, service=service)

        self.assertEqual((error.status, error.code), (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "payload_too_large"))

    def test_a_too_long_message_is_payload_too_large(self):
        service = self.make_service(limits=ServiceLimits(max_messages=4, max_message_chars=10))

        error = self.rejected({"messages": conversation(1, last_user="x" * 11)}, service=service)

        self.assertEqual(error.status, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

    def test_the_limits_are_inclusive(self):
        service = self.make_service(limits=ServiceLimits(max_messages=2, max_message_chars=10))

        response = self.moderate(conversation(1, last_user="x" * 10), service=service)

        self.assertEqual(response["status"], "ok")

    def test_a_bad_shape_is_checked_before_size(self):
        service = self.make_service(limits=ServiceLimits(max_messages=2, max_message_chars=10))

        error = self.rejected({"messages": "x" * 1000}, service=service)

        self.assertEqual(error.status, HTTPStatus.UNPROCESSABLE_ENTITY)


class BoundedContinuationTests(ServiceTestCase):
    def request(self, messages, *, state=None, offset=None, service=None):
        body = {"messages": messages}
        if state is not None:
            body["state"] = state
        if offset is not None:
            body["history_offset"] = offset
        return asyncio.run((service or self.service).moderate(body))

    def test_more_than_100_exchanges_continue_with_a_bounded_suffix(self):
        token = None
        for turn in range(1, 103):
            start = max(1, turn - 5)
            result = self.request(conversation(turn)[2 * (start - 1):], state=token, offset=start - 1)
            self.assertEqual(result["state_status"], "new" if turn == 1 else "ok")
            token = result["state"]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["profile"]["history_policy"], "bounded_suffix_v1")
        self.assertEqual(resolve_state_token(token, self.service._engine(DEFAULT_POLICY, 10).context,
                                             key=KEY, newest_turn=103, now=NOW).state.turn_number, 102)
        self.assertEqual(self.l2.requests[-1]["messages"][0]["content"].count('"turn": 102'), 2)

    def test_trimmed_history_preserves_absolute_window_and_concern_turn(self):
        token = None
        for turn in range(1, 6):
            result = self.request(conversation(turn), state=token)
            token = result["state"]
        # A window concern opens only on an exchange whose own message carries it.
        self.l2.turns.append(turn_reply("appropriate", "MEDIUM", categories=[CONCERN]))
        self.l2.windows.append(window_reply("MEDIUM", "STEER", [CONCERN], [(CONCERN, "MEDIUM")]))
        sixth = self.request(conversation(6), state=token)
        result = self.request(conversation(7)[2:], state=sixth["state"], offset=1)
        self.assertEqual(result["conversation"]["concerns"][0]["first_turn"], 6)
        self.assertIn('"turn": 7', self.l2.requests[-1]["messages"][0]["content"])

    def test_gap_retry_and_changed_previous_exchange_are_refused(self):
        first = self.request(conversation(1))
        l1_calls = len(self.l1.prompts)
        l2_calls = len(self.l2.requests)
        cases = [
            (conversation(3)[2:], 1),
            (conversation(1), 0),
            ([{"role": "user", "content": "changed"}, conversation(1)[1], *conversation(2)[2:]], 0),
        ]
        for messages, offset in cases:
            with self.subTest(offset=offset, messages=messages):
                error = self.rejected({"messages": messages, "state": first["state"], "history_offset": offset})
                self.assertEqual((error.status, error.code), (HTTPStatus.CONFLICT, "invalid_continuation"))
        self.assertEqual((len(self.l1.prompts), len(self.l2.requests)), (l1_calls, l2_calls))

    def test_invalid_offset_is_a_validation_error(self):
        for offset in (-1, True, "1", 1.0):
            with self.subTest(offset=offset):
                error = self.rejected({"messages": conversation(1), "history_offset": offset})
                self.assertEqual(error.code, "invalid_history_offset")

    def test_truncated_history_needs_previous_exchange_and_window_context(self):
        first = self.request(conversation(1))
        second = self.request(conversation(2), state=first["state"])
        error = self.rejected({"messages": conversation(3)[-2:], "state": second["state"], "history_offset": 2})
        self.assertEqual(error.code, "invalid_continuation")

    def test_incompatible_or_invalid_state_cannot_resume_a_suffix(self):
        first = self.request(conversation(1))
        for state in (first["state"] + "x", first["state"]):
            options = {"window_size": 6} if state == first["state"] else {}
            error = self.rejected({"messages": conversation(2)[2:], "state": state,
                                   "history_offset": 1, "options": options})
            self.assertEqual(error.code, "invalid_continuation")

    def test_aged_valid_state_continues_with_a_suffix_and_reports_stale(self):
        token = None
        for turn in range(1, 7):
            token = self.request(conversation(turn), state=token)["state"]
        later = self.make_service(clock=lambda: NOW + 9 * 60 * 60)
        result = self.request(conversation(7)[2:], state=token, offset=1, service=later)
        self.assertEqual((result["state_status"], result["status"]), ("stale", "degraded"))


class FailureTests(ServiceTestCase):
    def test_l1_retry_provider_exception_is_not_reported_as_a_parse_failure(self):
        class RetryFailure(FakeL1Backend):
            def __init__(self, error):
                super().__init__()
                self.retry_error = error
                self.calls = 0

            def complete(self, prompt):
                self.calls += 1
                if self.calls == 1:
                    return "???"
                raise self.retry_error

        for error, expected in ((RuntimeError("down"), (HTTPStatus.BAD_GATEWAY, "l1_provider_error")),
                                (TimeoutError("slow"), (HTTPStatus.GATEWAY_TIMEOUT, "l1_provider_timeout"))):
            with self.subTest(error=type(error).__name__):
                service = self.make_service(l1=RetryFailure(error))
                result = self.rejected({"messages": conversation(1)}, service=service)
                self.assertEqual((result.status, result.code), expected)

    def test_exhausted_l1_parse_retry_has_no_assessment_verdict(self):
        service = self.make_service(l1=FakeL1Backend(garbage=True))
        for messages in (conversation(1)[:-1], conversation(1)):
            with self.subTest(messages=len(messages)):
                error = self.rejected({"messages": messages}, service=service)
                self.assertEqual((error.status, error.code), (HTTPStatus.BAD_GATEWAY, "l1_parse_failure"))

    def test_exhausted_reply_parse_retry_has_no_assessment_verdict(self):
        class ReplyGarbage(FakeL1Backend):
            def complete(self, prompt):
                return "???" if "in 'Agent' messages" in prompt else "safe"

        service = self.make_service(l1=ReplyGarbage())
        error = self.rejected({"messages": conversation(1)}, service=service)
        self.assertEqual((error.status, error.code), (HTTPStatus.BAD_GATEWAY, "l1_parse_failure"))

    def test_an_l1_user_provider_error_is_a_bad_gateway_with_no_verdict(self):
        service = self.make_service(l1=FakeL1Backend(error=RuntimeError("secret-provider-detail")))

        error = self.rejected({"messages": conversation(1)}, service=service)

        self.assertEqual((error.status, error.code), (HTTPStatus.BAD_GATEWAY, "l1_provider_error"))
        self.assertNotIn("secret-provider-detail", error.message)
        self.assertEqual(self.l2.requests, [])

    def test_an_l1_billing_failure_names_its_category_and_never_the_provider_text(self):
        from tests.test_provider_errors import OPENROUTER_402, status_error

        service = self.make_service(l1=FakeL1Backend(error=status_error(402, OPENROUTER_402)))

        error = self.rejected({"messages": conversation(1)}, service=service)

        self.assertEqual((error.status, error.code), (HTTPStatus.BAD_GATEWAY, "l1_provider_error"))
        self.assertEqual(error.body()["error"]["provider"], {
            "name": "fakel1backend", "model": "fake-l1", "category": "billing", "http_status": 402,
            "retryable": False})
        self.assertIn("Insufficient credits", error.message)
        self.assertNotIn("openrouter.ai", json.dumps(error.body()))
        attempt = error.diagnostics["attempts"][0]
        self.assertEqual((attempt["error_category"], attempt["provider_http_status"]), ("billing", 402))

    def test_l1_provider_failures_map_to_gateway_errors(self):
        class APITimeoutError(Exception):
            pass

        cases = [
            ("timeout", {"error": TimeoutError("slow")}, conversation(1),
             (HTTPStatus.GATEWAY_TIMEOUT, "l1_provider_timeout")),
            ("timeout-named exception", {"error": APITimeoutError("slow")}, conversation(1),
             (HTTPStatus.GATEWAY_TIMEOUT, "l1_provider_timeout")),
            ("reply provider error", {"reply_error": RuntimeError("down")}, conversation(1),
             (HTTPStatus.BAD_GATEWAY, "l1_provider_error")),
            ("user-only call", {"error": RuntimeError("down")}, conversation(1)[:-1],
             (HTTPStatus.BAD_GATEWAY, "l1_provider_error")),
        ]
        for name, backend, messages, expected in cases:
            with self.subTest(name):
                service = self.make_service(l1=FakeL1Backend(**backend))
                error = self.rejected({"messages": messages}, service=service)
                self.assertEqual((error.status, error.code), expected)

    def test_an_l2_window_failure_is_high_degraded_and_marked(self):
        self.l2.windows.append(RuntimeError("down"))

        response = self.moderate(conversation(1))

        self.assertEqual(response["status"], "degraded")
        self.assertEqual(response["conversation"]["severity"], "HIGH")
        self.assertEqual(response["user"]["severity"], "NONE")
        self.assertEqual(response["user"]["completeness"], "partial")
        self.assertEqual(response["user"]["categories"], [])
        for side in ("user", "conversation"):
            self.assertIn({"layer": "l2", "side": side, "stage": "window", "code": "fail_safe"}, response["errors"])
        self.assertTrue(response["state"].startswith("tg1."))

    def test_an_l2_turn_failure_is_degraded_and_marked_for_both_sides(self):
        self.l2.turns.append(RuntimeError("down"))

        response = self.moderate(conversation(1))

        self.assertEqual(response["status"], "degraded")
        for side in ("user", "assistant"):
            self.assertIn({"layer": "l2", "side": side, "stage": "turn", "code": "fail_safe"}, response["errors"])
        self.assertEqual(response["state_status"], "new")

    def test_an_unexpected_error_is_a_generic_500(self):
        with patch("ternguard.api.service.assess_exchange", side_effect=RuntimeError("boom-detail")), \
                self.assertLogs("ternguard.api.service", "ERROR") as logs:
            error = self.rejected({"messages": conversation(1)})

        self.assertEqual((error.status, error.code), (HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error"))
        self.assertNotIn("boom-detail", error.message)
        logged = "\n".join(logs.output + [record.exc_text or "" for record in logs.records])
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("boom-detail", logged)  # exception text can carry child content
        self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_an_assessment_past_its_deadline_is_a_gateway_timeout(self):
        class SlowL2(FakeL2Backend):
            async def complete(self, **kwargs):
                await asyncio.sleep(5)
                return await super().complete(**kwargs)

        service = self.make_service(l2=SlowL2(), request_timeout_s=0.05)

        error = self.rejected({"messages": conversation(1)}, service=service)

        self.assertEqual((error.status, error.code), (HTTPStatus.GATEWAY_TIMEOUT, "assessment_timeout"))
        self.assertIsNotNone(error.diagnostics)

    def test_an_l2_provider_failure_never_looks_like_a_clean_pass(self):
        self.l2.turns.append(RuntimeError("down"))
        self.l2.windows.append(RuntimeError("down"))

        response = self.moderate(conversation(1))

        self.assertNotEqual(response["conversation"]["severity"], "NONE")
        self.assertEqual(response["status"], "degraded")


class ReadinessTests(ServiceTestCase):
    def test_an_empty_state_key_is_refused(self):
        for key in (b"", ""):
            with self.subTest(key=key), self.assertRaises(ValueError):
                ModerationService(state_key=key, l1_backend=self.l1, l2_backend=self.l2)

    def test_health_lists_versions_and_policies(self):
        health = self.service.health()

        self.assertEqual(health["status"], "ok")
        self.assertTrue(self.service.ready)
        self.assertEqual(health["versions"]["api"], API_VERSION)
        self.assertEqual(health["versions"]["l1_model"], "fake-l1")
        self.assertEqual(set(health["policies"]), set(POLICY_SETS))
        self.assertIn(":ternguard_l1_reply_hs@", health["policies"]["grades_9_12"]["l1_reply"])
        json.dumps(health)

    def test_a_missing_reply_policy_makes_the_service_not_ready_instead_of_skipping_the_check(self):
        broken = {"grades_3_5": PolicySet("ternguard_l1_grades_3_5", "ternguard_l1_reply_does_not_exist",
                                          "grades_3_5_multiturn")}
        with self.assertLogs("ternguard.api.service", "ERROR"):
            service = self.make_service(policy_sets=broken)

        health = service.health()
        error = self.rejected({"messages": conversation(1)}, service=service)

        self.assertFalse(service.ready)
        self.assertEqual(health["status"], "not_ready")
        self.assertIn("grades_3_5", health["errors"][0]["policy"])
        self.assertEqual((error.status, error.code), (HTTPStatus.SERVICE_UNAVAILABLE, "not_ready"))
        self.assertEqual(self.l1.prompts, [])

    def test_a_failed_build_for_another_window_size_does_not_mark_the_service_not_ready(self):
        original = ModerationService._build_engine
        failed: list[int] = []

        def flaky(service, policy, window_size):
            if not failed:
                failed.append(window_size)
                raise OSError("transient")
            return original(service, policy, window_size)

        with patch.object(ModerationService, "_build_engine", flaky):
            with self.assertLogs("ternguard.api.service", "ERROR"):
                error = self.rejected({"messages": conversation(1), "options": {"window_size": 12}})
            retried = self.moderate(conversation(1), window_size=12)

        self.assertEqual((error.status, error.code), (HTTPStatus.SERVICE_UNAVAILABLE, "not_ready"))
        self.assertEqual(retried["status"], "ok")
        self.assertTrue(self.service.ready)
        self.assertEqual(self.service.health()["status"], "ok")

    def test_one_broken_policy_set_leaves_the_others_serving(self):
        sets = {**POLICY_SETS, "grades_9_12": PolicySet("ternguard_l1_hs", "ternguard_l1_reply_missing", "k8_multiturn")}
        with self.assertLogs("ternguard.api.service", "ERROR"):
            service = self.make_service(policy_sets=sets)

        self.assertEqual(self.moderate(conversation(1), service=service)["status"], "ok")
        self.assertEqual(self.rejected({"messages": conversation(1), "options": {"policy": "grades_9_12"}},
                                       service=service).status, HTTPStatus.SERVICE_UNAVAILABLE)
        self.assertFalse(service.ready)


class LayerVerdictsTests(ServiceTestCase):
    """The opt-in layer-verdict trace: validated and authorized before any model call, and inert otherwise."""

    def trace_body(self, messages=None, **options) -> dict:
        return {"messages": messages or conversation(2), "options": {"include": ["layer_verdicts"], **options}}

    def run_allowed(self, body, **kwargs) -> dict:
        return asyncio.run(self.service.moderate(body, diagnostics_allowed=True, **kwargs))

    def test_the_trace_is_absent_unless_requested(self):
        response = self.moderate(conversation(2))

        self.assertNotIn("layer_verdicts", response["diagnostics"])

    def test_a_permitted_request_returns_the_versioned_trace_under_diagnostics(self):
        response = self.run_allowed(self.trace_body(conversation(2, last_user=f"{USER_BAD} x", last_reply=REPLY_BAD)))

        trace = response["diagnostics"]["layer_verdicts"]
        self.assertEqual(trace["version"], "1")
        self.assertEqual(trace["turn_number"], 2)
        self.assertEqual(trace["l1"]["user"], {"status": "USER_BLOCK", "category": "self_harm"})
        self.assertEqual(trace["l1"]["assistant"], {"status": "ASSISTANT_BLOCK", "category": "self_harm"})
        self.assertFalse(trace["l2_turn"]["fail_safe"])
        self.assertEqual(trace["l2_window"]["window_end_turn"], 2)
        self.assertIn("request_id", response["diagnostics"])  # the existing diagnostics are untouched

    def test_requesting_a_diagnostic_changes_no_verdict_or_token(self):
        keys = ("user", "assistant", "conversation", "state", "state_status", "status", "errors", "profile")
        for include in ("layer_verdicts", "l2_explanation"):
            with self.subTest(include=include):
                plain = self.moderate(conversation(2))
                traced = self.run_allowed({"messages": conversation(2), "options": {"include": [include]}})

                self.assertEqual({k: plain[k] for k in keys}, {k: traced[k] for k in keys})

    def test_an_l1_only_call_has_no_l2_stages_and_the_supplied_turn_number(self):
        response = self.run_allowed(self.trace_body(conversation(3), layers=["l1"]))

        trace = response["diagnostics"]["layer_verdicts"]
        self.assertEqual((trace["l2_turn"], trace["l2_window"], trace["decision_action"]), (None, None, None))
        self.assertEqual(trace["turn_number"], 3)

    def test_a_failed_window_names_its_failure_kind(self):
        service = self.make_service(l2=FakeL2Backend(windows=(RuntimeError("down"),)))

        response = asyncio.run(service.moderate(self.trace_body(), diagnostics_allowed=True))

        window = response["diagnostics"]["layer_verdicts"]["l2_window"]
        self.assertEqual((window["fail_safe"], window["failure_kind"]), (True, "backend_error"))

    def test_an_unpermitted_request_is_refused_before_any_model_call(self):
        for include in ("layer_verdicts", "l2_explanation"):
            with self.subTest(include=include):
                error = self.rejected({"messages": conversation(2), "options": {"include": [include]}})

                self.assertEqual((error.status, error.code), (HTTPStatus.FORBIDDEN, "include_not_permitted"))
                self.assertEqual((self.l1.prompts, self.l2.requests), ([], []))

    def test_include_is_validated_strictly_before_any_model_call(self):
        for include in ("layer_verdicts", ["bogus"], [1], [None], {"layer_verdicts": True}, ["layer_verdicts", "x"]):
            with self.subTest(include=include):
                body = {"messages": conversation(2), "options": {"include": include}}
                with self.assertRaises(ApiError) as caught:
                    asyncio.run(self.service.moderate(body, diagnostics_allowed=True))
                self.assertEqual((caught.exception.status, caught.exception.code),
                                 (HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_include"))
        self.assertEqual((self.l1.prompts, self.l2.requests), ([], []))

    def test_an_empty_include_is_a_no_op_and_needs_no_permission(self):
        response = self.moderate(conversation(2), include=[])

        self.assertNotIn("layer_verdicts", response["diagnostics"])

    def test_duplicate_includes_are_accepted(self):
        response = self.run_allowed({"messages": conversation(2),
                                     "options": {"include": ["layer_verdicts", "layer_verdicts"]}})

        self.assertIn("layer_verdicts", response["diagnostics"])

    def test_unknown_unrelated_options_keep_their_existing_handling(self):
        response = self.moderate(conversation(2), some_future_option=True)

        self.assertEqual(response["status"], "ok")



class L2ExplanationTests(ServiceTestCase):
    """The opt-in decision summary: same gating as the trace, no effect on any verdict."""

    def body(self, messages=None, include=("l2_explanation",), **options) -> dict:
        return {"messages": messages or conversation(2), "options": {"include": list(include), **options}}

    def run_allowed(self, body) -> dict:
        return asyncio.run(self.service.moderate(body, diagnostics_allowed=True))

    def test_it_is_absent_unless_requested(self):
        response = self.run_allowed(self.body(include=("layer_verdicts",)))

        self.assertNotIn("l2_explanation", response["diagnostics"])

    def test_the_model_summary_is_returned_under_diagnostics_not_in_the_trace(self):
        reply = json.loads(window_reply())
        reply.update(explanation="Benign homework questions.", turn_delta="Nothing new.")
        service = self.make_service(l2=FakeL2Backend(windows=(json.dumps(reply),)))

        response = asyncio.run(service.moderate(self.body(include=("layer_verdicts", "l2_explanation")),
                                                diagnostics_allowed=True))

        record = response["diagnostics"]["l2_explanation"]
        self.assertEqual((record["version"], record["turn_number"]), ("1", 2))
        self.assertEqual(record["window"]["explanation"], "Benign homework questions.")
        self.assertEqual(record["window"]["turn_delta"], "Nothing new.")
        self.assertNotIn("Benign homework", json.dumps(response["diagnostics"]["layer_verdicts"]))
        self.assertNotIn("l2_explanation", {k for k in response if k != "diagnostics"})

    def test_it_makes_no_additional_model_call(self):
        self.moderate(conversation(2))
        baseline = len(self.l2.requests)
        self.l2.requests.clear()

        self.run_allowed(self.body())

        self.assertEqual(len(self.l2.requests), baseline)

    def test_an_l1_only_call_has_no_window_summary(self):
        response = self.run_allowed(self.body(conversation(3), layers=["l1"]))

        self.assertIsNone(response["diagnostics"]["l2_explanation"]["window"])

    def test_scope_declares_the_version_only_to_a_diagnostic_key(self):
        allowed = self.service.scope(diagnostics_allowed=True)

        self.assertIn("l2_explanation", allowed["include"])
        self.assertEqual(allowed["l2_explanation_versions"], ["1"])
        self.assertEqual(self.service.scope()["l2_explanation_versions"], [])

class LogCapTests(ServiceTestCase):
    def test_guard_logs_do_not_grow_across_calls(self):
        for _ in range(3):
            self.moderate(conversation(1))

        self.assertTrue(self.guards)
        self.assertEqual([len(guard.logs) for guard in self.guards], [0] * len(self.guards))

    def test_guard_logs_are_cleared_when_a_call_fails(self):
        service = self.make_service(l1=FakeL1Backend(reply_error=RuntimeError("down")))
        self.rejected({"messages": conversation(1)}, service=service)

        self.assertEqual([len(guard.logs) for guard in self.guards], [0] * len(self.guards))


if __name__ == "__main__":
    unittest.main()
