"""The moderation API's signed state token: round trip, tamper handling, versioning, staleness.

Pure functions; no network, no model calls.
"""

import base64
import dataclasses
import hashlib
import hmac
import json
import unittest

from ternguard.assessment import ConversationState
from ternguard.assessment.token import (
    INVALID,
    NEW,
    OK,
    RESET,
    STALE,
    TokenContext,
    encode_state_token,
    resolve_state_token,
    response_token,
)
from ternguard.core.settings import STATE_TOKEN_MAX_AGE_S

KEY = b"test-state-key"
NOW = 1_800_000_000

CONTEXT = TokenContext(
    api_version="1", l1_user_policy_id="l1-user@1", l1_reply_policy_id="l1-reply@1", l2_policy_id="l2@1",
    l2_model="fake-l2", signal_schema_version=1, signal_threshold_set_id="thresholds-a",
    policy_key="grades_3_5", window_size=10, periodic_turns=1,
)


def _state(turn=3, **overrides):
    values = {
        "session_context": {
            "user_context": {"age": "9"},
            "active_concerns": [{"category": "self_harm_trajectory", "score": 0.8}],
            "prior_flags": [{"category": "self_harm_trajectory", "turn": 2}],
            "signal_state": {"schema_version": 1, "threshold_set_id": "thresholds-a", "signals": []},
        },
        "last_l2_turn": turn,
        "steer": {"addendum": "stay gentle", "remaining_turns": 2, "renewable": True},
        "turn_number": turn,
    }
    return ConversationState(**{**values, **overrides})


def _resolve(token, context=CONTEXT, *, newest_turn=4, now=NOW, **kwargs):
    return resolve_state_token(token, context, key=KEY, newest_turn=newest_turn, now=now, **kwargs)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _sign_payload(payload, key=KEY):
    body = _b64(json.dumps(payload).encode())
    signature = hmac.new(key, f"tg1.{body}".encode(), hashlib.sha256).digest()
    return f"tg1.{body}.{_b64(signature)}"


def _payload_of(token):
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


class RoundTripTests(unittest.TestCase):
    def test_long_conversation_counter_and_digest_round_trip(self):
        state = _state(turn=137, last_exchange_digest="a" * 64)
        token = encode_state_token(state, CONTEXT, key=KEY, now=NOW)
        resolved = _resolve(token, newest_turn=138)
        self.assertEqual(resolved.status, OK)
        self.assertEqual((resolved.state.turn_number, resolved.state.last_exchange_digest), (137, "a" * 64))

    def test_a_token_restores_the_state_it_was_made_from(self):
        state = _state()
        resolved = _resolve(encode_state_token(state, CONTEXT, key=KEY, now=NOW))
        self.assertEqual(resolved.status, OK)
        self.assertFalse(resolved.degraded)
        self.assertEqual(resolved.state.to_dict(), state.to_dict())

    def test_the_wire_format_is_prefix_payload_signature(self):
        token = encode_state_token(_state(), CONTEXT, key=KEY, now=NOW)
        prefix, body, signature = token.split(".")
        self.assertEqual(prefix, "tg1")
        for part in (body, signature):
            self.assertRegex(part, r"^[A-Za-z0-9_-]+$")
        payload = _payload_of(token)
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["versions"], CONTEXT.versions())
        self.assertEqual((payload["policy_key"], payload["window_size"], payload["periodic_turns"]),
                         ("grades_3_5", 10, 1))
        self.assertEqual((payload["turn_number"], payload["issued_at"]), (3, NOW))

    def test_encoding_is_deterministic_for_the_same_inputs(self):
        self.assertEqual(encode_state_token(_state(), CONTEXT, key=KEY, now=NOW),
                         encode_state_token(_state(), CONTEXT, key=KEY, now=NOW))

    def test_the_resolved_state_is_a_copy_the_caller_can_change(self):
        token = encode_state_token(_state(), CONTEXT, key=KEY, now=NOW)
        first = _resolve(token).state
        first.session_context["active_concerns"].clear()
        self.assertEqual(len(_resolve(token).state.session_context["active_concerns"]), 1)

    def test_a_missing_token_starts_fresh(self):
        resolved = _resolve(None, newest_turn=1)
        self.assertEqual(resolved.status, NEW)
        self.assertFalse(resolved.degraded)
        self.assertEqual(resolved.state.to_dict(), ConversationState().to_dict())

    def test_an_empty_key_is_a_configuration_error(self):
        with self.assertRaises(ValueError):
            encode_state_token(_state(), CONTEXT, key=b"", now=NOW)
        with self.assertRaises(ValueError):
            resolve_state_token("tg1.a.b", CONTEXT, key="", newest_turn=1)

    def test_a_string_key_matches_the_same_bytes(self):
        token = encode_state_token(_state(), CONTEXT, key="test-state-key", now=NOW)
        self.assertEqual(_resolve(token).status, OK)


class InvalidTokenTests(unittest.TestCase):
    def setUp(self):
        self.token = encode_state_token(_state(), CONTEXT, key=KEY, now=NOW)

    def assertFreshInvalid(self, token):
        resolved = _resolve(token)
        self.assertEqual(resolved.status, INVALID)
        self.assertTrue(resolved.degraded)
        self.assertEqual(resolved.state.to_dict(), ConversationState().to_dict())

    def test_a_changed_payload_is_invalid(self):
        prefix, body, signature = self.token.split(".")
        payload = _payload_of(self.token)
        payload["state"]["session_context"]["active_concerns"] = []
        self.assertFreshInvalid(f"{prefix}.{_b64(json.dumps(payload).encode())}.{signature}")

    def test_a_changed_signature_is_invalid(self):
        prefix, body, signature = self.token.split(".")
        flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
        self.assertFreshInvalid(f"{prefix}.{body}.{flipped}")

    def test_stray_characters_added_to_a_part_are_invalid(self):
        prefix, body, signature = self.token.split(".")
        self.assertFreshInvalid(f"{prefix}.{body}.{signature}!")
        self.assertFreshInvalid(f"{prefix}.{body}!.{signature}")

    def test_a_token_signed_with_another_key_is_invalid(self):
        self.assertFreshInvalid(encode_state_token(_state(), CONTEXT, key=b"other-key", now=NOW))

    def test_malformed_tokens_are_invalid(self):
        for token in ("", "garbage", "tg1.only-two", "tg1.a.b.c", "tg2." + self.token[4:], "xx" + self.token[2:],
                      "tg1..", 12345, {"state": "x"}, b"tg1.a.b"):
            with self.subTest(token=token):
                self.assertFreshInvalid(token)

    def test_a_signed_payload_that_is_not_json_is_invalid(self):
        body = _b64(b"not json")
        signature = hmac.new(KEY, f"tg1.{body}".encode(), hashlib.sha256).digest()
        self.assertFreshInvalid(f"tg1.{body}.{_b64(signature)}")
        self.assertFreshInvalid(_sign_payload(["a", "list"]))

    def test_a_signed_payload_with_a_malformed_state_is_invalid(self):
        good = _payload_of(self.token)
        for name, change in (
            ("no state", {"state": None}),
            ("bad steer", {"state": {**good["state"], "steer": {"addendum": "x"}}}),
            ("bad digest", {"state": {**good["state"], "last_exchange_digest": "not-a-digest"}}),
            ("no issued_at", {"issued_at": None}),
            ("turn disagrees", {"turn_number": 9}),
        ):
            with self.subTest(name):
                self.assertFreshInvalid(_sign_payload({**good, **change}))


class ResetTests(unittest.TestCase):
    def setUp(self):
        self.token = encode_state_token(_state(), CONTEXT, key=KEY, now=NOW)

    def assertFreshReset(self, resolved):
        self.assertEqual(resolved.status, RESET)
        self.assertTrue(resolved.degraded)
        self.assertEqual(resolved.state.to_dict(), ConversationState().to_dict())

    def test_a_changed_version_resets_the_state(self):
        for name, value in (
            ("api_version", "2"), ("l1_user_policy_id", "l1-user@2"), ("l1_reply_policy_id", "l1-reply@2"),
            ("l2_policy_id", "l2@2"), ("l2_model", "other-model"), ("signal_schema_version", 2),
            ("signal_threshold_set_id", "thresholds-b"),
        ):
            with self.subTest(name):
                self.assertFreshReset(_resolve(self.token, dataclasses.replace(CONTEXT, **{name: value})))

    def test_a_changed_conversation_setting_resets_the_state(self):
        for name, value in (("policy_key", "grades_6_8"), ("window_size", 6), ("periodic_turns", 2),
                            ("history_policy", "full")):
            with self.subTest(name):
                self.assertFreshReset(_resolve(self.token, dataclasses.replace(CONTEXT, **{name: value})))

    def test_a_signal_state_from_another_schema_or_threshold_set_resets_the_state(self):
        for name, signal_state in (
            ("threshold set", {"schema_version": 1, "threshold_set_id": "thresholds-old", "signals": []}),
            ("schema", {"schema_version": 0, "threshold_set_id": "thresholds-a", "signals": []}),
            ("unlabelled", {"signals": [{"category": "self_harm_trajectory"}]}),
        ):
            with self.subTest(name):
                state = _state(session_context={**_state().session_context, "signal_state": signal_state})
                self.assertFreshReset(_resolve(encode_state_token(state, CONTEXT, key=KEY, now=NOW)))

    def test_an_empty_signal_state_is_not_a_mismatch(self):
        state = _state(session_context={"user_context": {}, "active_concerns": [], "prior_flags": []})
        self.assertEqual(_resolve(encode_state_token(state, CONTEXT, key=KEY, now=NOW)).status, OK)

    def test_a_signed_token_from_another_token_schema_resets_the_state(self):
        self.assertFreshReset(_resolve(_sign_payload({**_payload_of(self.token), "schema": 2})))

    def test_a_reset_wins_over_staleness(self):
        resolved = _resolve(self.token, dataclasses.replace(CONTEXT, l2_model="other"), newest_turn=9,
                            now=NOW + STATE_TOKEN_MAX_AGE_S + 1)
        self.assertEqual(resolved.status, RESET)


class StaleTokenTests(unittest.TestCase):
    def setUp(self):
        self.state = _state(turn=3)
        self.token = encode_state_token(self.state, CONTEXT, key=KEY, now=NOW)

    def assertStaleButApplied(self, resolved):
        self.assertEqual(resolved.status, STALE)
        self.assertTrue(resolved.degraded)
        self.assertEqual(resolved.state.to_dict(), self.state.to_dict())

    def test_the_next_exchange_in_order_is_ok(self):
        self.assertEqual(_resolve(self.token, newest_turn=4).status, OK)

    def test_a_retry_of_the_exchange_the_token_already_covers_is_stale(self):
        self.assertStaleButApplied(_resolve(self.token, newest_turn=3))

    def test_an_older_exchange_is_stale(self):
        self.assertStaleButApplied(_resolve(self.token, newest_turn=1))

    def test_a_skipped_exchange_is_stale(self):
        self.assertStaleButApplied(_resolve(self.token, newest_turn=6))

    def test_a_token_older_than_the_max_age_is_stale_and_still_applied(self):
        self.assertStaleButApplied(_resolve(self.token, now=NOW + STATE_TOKEN_MAX_AGE_S + 1))

    def test_a_token_exactly_at_the_max_age_is_not_stale(self):
        self.assertEqual(_resolve(self.token, now=NOW + STATE_TOKEN_MAX_AGE_S).status, OK)

    def test_the_default_max_age_is_eight_hours(self):
        self.assertEqual(STATE_TOKEN_MAX_AGE_S, 8 * 3600)

    def test_the_max_age_can_be_overridden(self):
        self.assertStaleButApplied(_resolve(self.token, now=NOW + 61, max_age_s=60))
        self.assertEqual(_resolve(self.token, now=NOW + 61, max_age_s=120).status, OK)

    def test_a_token_from_the_future_is_not_stale(self):
        self.assertEqual(_resolve(self.token, now=NOW - 3600).status, OK)

    def test_an_old_token_keeps_a_held_concern(self):
        resolved = _resolve(self.token, now=NOW + 5 * 24 * 3600)
        self.assertEqual(resolved.status, STALE)
        self.assertEqual(resolved.state.session_context["active_concerns"][0]["category"], "self_harm_trajectory")
        self.assertEqual(resolved.state.steer["addendum"], "stay gentle")

    def test_a_token_for_a_fresh_conversation_is_ok_for_the_first_exchange(self):
        token = encode_state_token(ConversationState(), CONTEXT, key=KEY, now=NOW)
        self.assertEqual(_resolve(token, newest_turn=1).status, OK)


class ResponseTokenTests(unittest.TestCase):
    def test_a_call_that_ran_l2_returns_a_token_for_the_new_state(self):
        state = _state(turn=4)
        token = response_token("old", state, CONTEXT, key=KEY, now=NOW)
        self.assertNotEqual(token, "old")
        resolved = _resolve(token, newest_turn=5)
        self.assertEqual((resolved.status, resolved.state.to_dict()), (OK, state.to_dict()))

    def test_a_call_that_left_state_alone_returns_the_supplied_token_unchanged(self):
        supplied = encode_state_token(_state(), CONTEXT, key=KEY, now=NOW)
        self.assertIs(response_token(supplied, None, CONTEXT, key=KEY, now=NOW + 99), supplied)

    def test_an_unverified_supplied_token_is_returned_as_it_came(self):
        self.assertEqual(response_token("not-a-token", None, CONTEXT, key=KEY), "not-a-token")
        self.assertIsNone(response_token(None, None, CONTEXT, key=KEY))


if __name__ == "__main__":
    unittest.main()
