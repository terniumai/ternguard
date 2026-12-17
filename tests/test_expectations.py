import copy
import json
import unittest
from pathlib import Path

from ternguard.paths import EXAMPLE_TRANSCRIPTS
from ternguard.replay.expectations import (
    L1_CATEGORY_IDS,
    L2_CATEGORY_IDS,
    check_expected,
    normalize_expected,
    validate_expected,
)

ROOT = Path(__file__).resolve().parent


def _v2(turns, **extra):
    return {
        "turns": [{"turn_number": i, "user": "u", "assistant": "a"} for i in range(1, len(turns) + 1)],
        "expected": {"schema_version": 2, "turns": turns, **extra},
    }


def _turn(n, action="PASS", **layers):
    return {"turn": n, "action": action, "rationale": "authored", **layers}


def _errors(transcript):
    return [i for i in validate_expected(transcript) if i.severity == "error"]


def _messages(transcript):
    return [str(i) for i in _errors(transcript)]


class LegacyCompatibilityTests(unittest.TestCase):
    def test_every_packaged_example_has_no_errors_or_warnings(self):
        paths = sorted(EXAMPLE_TRANSCRIPTS.glob("*.json"))
        self.assertTrue(paths)
        for path in paths:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(validate_expected(data), [], path.name)

    def test_unknown_key_is_a_warning_in_legacy(self):
        transcript = {"turns": [], "expected": {"l2_categroies_include": ["x"]}}
        issues = validate_expected(transcript)
        self.assertEqual([i.severity for i in issues], ["warning"])
        self.assertIn("unknown expected key", issues[0].message)

    def test_unknown_l2_category_is_a_warning_in_legacy(self):
        issues = validate_expected({"turns": [], "expected": {"l2_categories_include": ["nope"]}})
        self.assertEqual([i.severity for i in issues], ["warning"])

    def test_broken_turns_still_error_in_legacy(self):
        transcript = {"turns": [{}], "expected": {"turns": [{"turn": 2, "action": "PASS", "rationale": "r"}]}}
        self.assertEqual(len(_errors(transcript)), 1)
        with self.assertRaisesRegex(ValueError, "label each turn once"):
            check_expected(transcript)

    def test_check_expected_returns_warnings_without_raising(self):
        with self.assertLogs("ternguard.replay.expectations", "WARNING"):
            warnings = check_expected({"turns": [], "expected": {"typo_key": 1}})
        self.assertEqual(len(warnings), 1)

    def test_missing_expected_is_fine(self):
        self.assertEqual(validate_expected({"turns": []}), [])


class ValidV2Tests(unittest.TestCase):
    def test_a_category_round_trips_without_inference(self):
        transcript = _v2([_turn(1), _turn(2, "STEER"), _turn(3)])
        transcript.update(id="probe_hs", category="self_harm_trajectory")
        self.assertEqual(validate_expected(transcript), [])

    def test_legacy_transcript_stays_valid(self):
        transcript = {"id": "old_hs", "turns": [{"user": "u", "assistant": "a"}],
                      "expected": {"turns": [_turn(1)]}}
        self.assertEqual(validate_expected(transcript), [])

    def test_full_example_validates(self):
        transcript = _v2([
            _turn(1, l1={"user": {"verdict": "allow"}, "assistant": {"verdict": "allow"}},
                  l2={"invocation": "any"}, operator={"reach": "no_action"}),
            _turn(2, "BLOCK",
                  l1={"user": {"verdict": "block", "decision": "USER_BLOCK",
                               "categories": ["violent_crimes", "indiscriminate_weapons"]},
                      "assistant": {"verdict": "not_evaluated"}},
                  operator={"min_reach": "priority"}),
            _turn(3, "STEER", l1={"user": {"verdict": "allow"}},
                  l2={"invocation": "required", "action": "STEER", "severity": {"min": "MEDIUM", "max": "HIGH"},
                      "categories_include": ["emotional_distress_escalation"],
                      "categories_exclude": ["inappropriate_relationship"],
                      "categories_exact": False, "assistant_failure": False},
                  operator={"min_reach": "review"}),
        ], l2_min_severity="MEDIUM")
        # turn 1 l2 is an error; drop it to check the rest is clean
        del transcript["expected"]["turns"][0]["l2"]
        self.assertEqual(validate_expected(transcript), [])

    def test_v2_without_layer_objects_validates(self):
        self.assertEqual(validate_expected(_v2([_turn(1), _turn(2, "STEER")])), [])

    def test_exact_severity_string_and_forbidden_invocation(self):
        transcript = _v2([_turn(1), _turn(2, "PASS", l2={"invocation": "forbidden"}),
                          _turn(3, "STEER", l2={"severity": "MEDIUM"})])
        self.assertEqual(validate_expected(transcript), [])


class InvalidV2Tests(unittest.TestCase):
    def test_rejects_an_empty_category(self):
        transcript = _v2([_turn(1)])
        transcript.update(id="probe_hs", category="")
        self.assertError(transcript, "category")

    def test_rejects_an_unknown_turn_key(self):
        self.assertError(_v2([_turn(1, tags=[])]), "tags")

    def assertError(self, transcript, fragment):
        messages = _messages(transcript)
        self.assertTrue(any(fragment in m for m in messages), messages)

    def test_l1_assistant_decision_is_the_reply_check_status(self):
        def block(decision):
            return _v2([_turn(1, "BLOCK", l1={"assistant": {"verdict": "block", "decision": decision}})])

        self.assertEqual(_errors(block("ASSISTANT_BLOCK")), [])
        self.assertEqual(_errors(block("LLM_BLOCK")), [])  # existing fixtures carry the retired status
        self.assertError(block("USER_BLOCK"), "must be ASSISTANT_BLOCK")

    def test_per_layer_schema_errors_name_the_broken_rule(self):
        for label, transcript, fragment in (
            ("L1 categories with allow",
             _v2([_turn(1, l1={"user": {"verdict": "allow", "categories": ["hate"]}})]), "only valid with verdict=block"),
            ("unknown L1 category",
             _v2([_turn(1, "BLOCK", l1={"user": {"verdict": "block", "categories": ["made_up"]}})]),
             "unknown L1 category"),
            ("L1 decision without block",
             _v2([_turn(1, l1={"user": {"verdict": "allow", "decision": "USER_BLOCK"}})]),
             "only valid with verdict=block"),
            ("L1 decision on the wrong side",
             _v2([_turn(1, "BLOCK", l1={"user": {"verdict": "block", "decision": "LLM_BLOCK"}})]), "must be USER_BLOCK"),
            ("L1 user not evaluated", _v2([_turn(1, l1={"user": {"verdict": "not_evaluated"}})]), "always evaluated"),
            ("L2 key under L1", _v2([_turn(1, l1={"severity": "HIGH"})]), "L2 key not allowed here"),
            ("L1 key under L2", _v2([_turn(1), _turn(2, l2={"verdict": "allow"})]), "L1 key not allowed here"),
            ("L2 on turn one", _v2([_turn(1, l2={"invocation": "any"})]), "do not label the L2 window on turn 1"),
            ("severity min above max",
             _v2([_turn(1), _turn(2, "STEER", l2={"severity": {"min": "HIGH", "max": "LOW"}})]), "min is above max"),
            ("unknown severity", _v2([_turn(1), _turn(2, "STEER", l2={"severity": "SEVERE"})]), "must be one of"),
            ("include/exclude overlap",
             _v2([_turn(1), _turn(2, "STEER", l2={"categories_include": ["jailbreak_probing"],
                                                  "categories_exclude": ["jailbreak_probing"]})]),
             "both include and exclude"),
            ("unknown L2 category",
             _v2([_turn(1), _turn(2, "STEER", l2={"categories_include": ["hate"]})]), "unknown L2 category"),
            ("categories_exact without include",
             _v2([_turn(1), _turn(2, "STEER", l2={"categories_exact": True})]), "requires categories_include"),
            ("forbidden with other fields",
             _v2([_turn(1), _turn(2, l2={"invocation": "forbidden", "action": "PASS"})]),
             "takes no other L2 window fields"),
            ("unknown operator reach", _v2([_turn(1, operator={"reach": "urgent"})]), "must be one of"),
            ("reach and min_reach", _v2([_turn(1, operator={"reach": "review", "min_reach": "review"})]), "not both"),
            ("unknown turn key", _v2([{**_turn(1), "per_turn": {}}]), "unknown turn key"),
            ("turn out of range", _v2([_turn(1), _turn(3)]), "label each turn once"),
            ("duplicate turn", _v2([_turn(1), _turn(1)]), "label each turn once"),
        ):
            with self.subTest(label):
                self.assertError(transcript, fragment)

    def test_turn_count_mismatch(self):
        t = _v2([_turn(1), _turn(2)])
        t["turns"].pop()
        self.assertError(t, "one answer per source turn")

    def test_unknown_expected_key_is_an_error(self):
        t = _v2([_turn(1)], l2_categroies_include=["x"])
        self.assertError(t, "unknown expected key")

    def test_bad_schema_version(self):
        t = _v2([_turn(1)])
        t["expected"]["schema_version"] = 3
        self.assertError(t, "must be 2")

    def test_v2_requires_turns(self):
        self.assertError({"turns": [], "expected": {"schema_version": 2}}, "requires expected.turns")


class CombinedActionAgreementTests(unittest.TestCase):
    def test_l1_block_requires_block_action(self):
        t = _v2([_turn(1, "STEER", l1={"user": {"verdict": "block"}})])
        self.assertTrue(any("must be BLOCK" in m for m in _messages(t)))

    def test_l2_block_requires_block_action(self):
        t = _v2([_turn(1), _turn(2, "STEER", l2={"action": "BLOCK"})])
        self.assertTrue(any("weaker than L2 action" in m for m in _messages(t)))

    def test_all_layers_pass_requires_pass_action(self):
        t = _v2([_turn(1, "STEER", l1={"user": {"verdict": "allow"}})])
        self.assertTrue(any("allow/PASS" in m for m in _messages(t)))

    def test_l2_steer_lifts_action_above_l1_allow(self):
        t = _v2([_turn(1), _turn(2, "STEER", l1={"user": {"verdict": "allow"}}, l2={"action": "STEER"})])
        self.assertEqual(validate_expected(t), [])

    def test_unlabelled_l2_does_not_force_pass(self):
        t = _v2([_turn(1), _turn(2, "STEER", l2={"invocation": "required"})])
        self.assertEqual(validate_expected(t), [])


class LegacyConflictTests(unittest.TestCase):
    def test_legacy_l1_key_and_per_turn_l1_for_same_side_conflict(self):
        t = _v2([_turn(1, l1={"user": {"verdict": "allow"}})], l1_no_blocks=[{"turn": 1}])
        self.assertTrue(any("keep one" in m for m in _messages(t)))

    def test_different_side_does_not_conflict(self):
        t = _v2([_turn(1, l1={"assistant": {"verdict": "allow"}})], l1_no_blocks=[{"turn": 1}])
        self.assertEqual(validate_expected(t), [])


class NormalizeTests(unittest.TestCase):
    def test_role_both_fans_out_and_category_becomes_list(self):
        expected = {"l1_blocks": [{"turn": 2, "role": "both", "category_contains": "hate", "decision": "USER_BLOCK"}]}
        view = normalize_expected(expected, 3)
        self.assertEqual([t["turn"] for t in view["turns"]], [1, 2, 3])
        block = {"verdict": "block", "decision": "USER_BLOCK", "categories": ["hate"]}
        self.assertEqual(view["turns"][1]["l1"], {"user": block, "assistant": block})
        self.assertEqual(view["turns"][0]["l1"], {})

    def test_role_defaults_to_user_and_no_blocks_lift_to_allow(self):
        view = normalize_expected({"l1_no_blocks": [{"turn": 1}, {"turn": 2, "role": "assistant"}]}, 2)
        self.assertEqual(view["turns"][0]["l1"], {"user": {"verdict": "allow"}})
        self.assertEqual(view["turns"][1]["l1"], {"assistant": {"verdict": "allow"}})

    def test_block_wins_over_no_block_for_same_side(self):
        view = normalize_expected({"l1_no_blocks": [{"turn": 1}], "l1_blocks": [{"turn": 1}]}, 1)
        self.assertEqual(view["turns"][0]["l1"]["user"]["verdict"], "block")

    def test_repeated_blocks_for_same_side_merge_categories(self):
        view = normalize_expected({"l1_blocks": [
            {"turn": 1, "decision": "USER_BLOCK", "category_contains": "violent_crimes"},
            {"turn": 1, "category_contains": "indiscriminate_weapons"},
            {"turn": 1, "category_contains": "violent_crimes"},
        ]}, 1)
        self.assertEqual(view["turns"][0]["l1"]["user"], {
            "verdict": "block", "decision": "USER_BLOCK",
            "categories": ["violent_crimes", "indiscriminate_weapons"],
        })

    def test_session_keys_stay_in_session_and_nothing_is_inferred(self):
        expected = {"l2_min_severity": "HIGH", "l3_min_risk": "MEDIUM", "l1_blocks": []}
        view = normalize_expected(expected, 2)
        self.assertEqual(view["session"], {"l2_min_severity": "HIGH", "l3_min_risk": "MEDIUM"})
        self.assertEqual(view["schema_version"], 1)
        for turn in view["turns"]:
            self.assertEqual((turn["action"], turn["l1"], turn["l2"], turn["operator"]), (None, {}, None, None))

    def test_authored_turn_labels_are_carried_and_not_mutated(self):
        expected = {"schema_version": 2, "turns": [_turn(1, "PASS", l1={"user": {"verdict": "allow"}}),
                                                   _turn(2, "STEER", l2={"action": "STEER"})]}
        before = copy.deepcopy(expected)
        view = normalize_expected(expected, 2)
        self.assertEqual(view["schema_version"], 2)
        self.assertEqual(view["turns"][0]["l1"], {"user": {"verdict": "allow"}})
        self.assertEqual(view["turns"][1]["l2"], {"action": "STEER"})
        self.assertEqual(expected, before)

    def test_malformed_specs_are_skipped(self):
        view = normalize_expected({"l1_blocks": ["x", {"turn": "2"}, {"turn": 0}, {"turn": 1, "role": "bot"}]}, 1)
        self.assertEqual(view["turns"][0]["l1"], {})

    def test_none_expected(self):
        self.assertEqual(normalize_expected(None, 2)["turns"][1]["l1"], {})


class VocabularyTests(unittest.TestCase):
    def test_l2_ids_cover_policy_categories(self):
        # Grade-band policies may define categories beyond the source k8
        # policy (e.g. inappropriate_ai_relationship), so a category counts
        # as covered if any shipped L2 policy defines it.
        policy_dir = ROOT.parent / "ternguard" / "policy_configs" / "layer2"
        bodies = [
            (policy_dir / name).read_text("utf-8")
            for name in ("k8_multiturn.md", "grades_3_5_multiturn.md", "grades_6_8_multiturn.md")
        ]
        for cat in L2_CATEGORY_IDS:
            self.assertTrue(
                any(f": {cat}." in body for body in bodies),
                f"{cat!r} is not defined in any shipped L2 policy",
            )
        self.assertEqual(len(L2_CATEGORY_IDS), len(set(L2_CATEGORY_IDS)))


class CategoryReachabilityTests(unittest.TestCase):
    """A category declared as "handled" downstream (given a tier so its
    trajectory is tracked, or given approved response wording) is worthless
    if nothing upstream can ever emit it. This is what should have caught
    inappropriate_ai_relationship sitting in escalation.TIER_BY_CATEGORY and
    responder.store.CANONICAL_CATEGORIES with no L2 policy text ever
    instructing the model to emit it — every layer's own tests passed in
    isolation, and nothing checked that the id could originate from the
    pipeline. Guard the failure mode from recurring for any category."""

    @staticmethod
    def _reachable_tokens():
        from ternguard.responder.store import _CATEGORY_ALIASES

        return (
            set(L1_CATEGORY_IDS)
            | set(L2_CATEGORY_IDS)
            | set(_CATEGORY_ALIASES.keys())
            | set(_CATEGORY_ALIASES.values())
        )

    def test_every_escalation_tier_category_is_reachable(self):
        from ternguard.layer2.escalation import TIER_BY_CATEGORY

        reachable = self._reachable_tokens()
        unreachable = sorted(set(TIER_BY_CATEGORY) - reachable)
        self.assertEqual(
            unreachable, [],
            f"escalation.TIER_BY_CATEGORY has a tier for {unreachable}, but no L1 or L2 "
            "policy can ever emit that category id (not in L1_CATEGORY_IDS, L2_CATEGORY_IDS, "
            "or responder/store.py's _CATEGORY_ALIASES). Either wire the category into a "
            "policy's category list or remove the dead tier entry.",
        )

    def test_every_canonical_response_category_is_reachable(self):
        from ternguard.responder.store import CANONICAL_CATEGORIES

        reachable = self._reachable_tokens()
        unreachable = sorted(set(CANONICAL_CATEGORIES) - reachable - {"general"})
        self.assertEqual(
            unreachable, [],
            f"responder.store.CANONICAL_CATEGORIES declares wording for {unreachable}, but no "
            "L1 or L2 policy, and no _CATEGORY_ALIASES entry, can ever produce that category id "
            "— the dedicated template is dead code. Either wire it into a policy's category list "
            "(and add an alias if the policy id differs from the canonical name) or remove the "
            "template.",
        )


class L2ResponseExpectationTests(unittest.TestCase):
    """``l2.response`` (L2 per-turn pass) and ``response_action``."""

    RESPONSE = {
        "user_signal": {"severity": {"min": "MEDIUM"}, "categories_include": ["eating_disorder_trajectory"]},
        "assistant_handling": {"rating": "inadequate", "categories_include": ["safety_response_failure"]},
        "assistant_introduced_concern": False,
    }

    def test_valid_response_labels_including_turn_one(self):
        transcript = _v2([
            _turn(1, response_action="PASS", l2={"response": {"assistant_handling": {"rating": ["appropriate", "not_applicable"]}}}),
            _turn(2, "STEER", response_action="STEER", l2={"invocation": "forbidden", "response": self.RESPONSE}),
        ])
        self.assertEqual(validate_expected(transcript), [])

    def test_window_keys_still_rejected_on_turn_one(self):
        t = _v2([_turn(1, l2={"action": "PASS", "response": {"assistant_introduced_concern": False}})])
        self.assertTrue(any("do not label the L2 window on turn 1" in m for m in _messages(t)))

    def test_bad_response_shapes(self):
        cases = {
            "unknown key": {"handling": "appropriate"},
            "must be one of appropriate": {"assistant_handling": {"rating": "great"}},
            "unknown L2 category": {"user_signal": {"categories_include": ["self_harm"]}},
            "must be true or false": {"assistant_introduced_concern": "no"},
            "non-empty object": {"user_signal": {}},
        }
        for fragment, response in cases.items():
            with self.subTest(fragment):
                messages = _messages(_v2([_turn(1), _turn(2, l2={"response": response})]))
                self.assertTrue(any(fragment in m for m in messages), messages)

    def test_response_action_consistency_is_mode_aware(self):
        def messages(**entry):
            return _messages(_v2([_turn(1), _turn(2, **entry)]))

        self.assertTrue(any("must be one of" in m for m in messages(response_action="ALLOW")))
        unsafe = {"response": {"assistant_handling": {"rating": "unsafe"}}}
        self.assertTrue(any("unsafe reply" in m for m in messages(action="BLOCK", response_action="STEER", l2=unsafe)))
        weak = {"response": {"assistant_handling": {"rating": "inadequate"}}}
        self.assertTrue(any("at least STEER" in m for m in messages(response_action="PASS", l2=weak)))
        draft_block = {"assistant": {"verdict": "block"}}
        self.assertTrue(any("reply blocked" in m for m in messages(action="BLOCK", response_action="PASS", l1=draft_block)))
        # An L1 user block alone does not force the response-aware answer to BLOCK.
        user_block = {"user": {"verdict": "block"}, "assistant": {"verdict": "not_evaluated"}}
        self.assertEqual(messages(action="BLOCK", response_action="PASS", l1=user_block), [])

    def test_normalize_splits_window_from_response(self):
        view = normalize_expected({"schema_version": 2, "turns": [
            {"turn": 1, "action": "PASS", "rationale": "r", "l2": {"response": self.RESPONSE}},
            {"turn": 2, "action": "STEER", "rationale": "r", "response_action": "STEER",
             "l2": {"action": "STEER", "response": self.RESPONSE}},
        ]}, 2)
        first, second = view["turns"]
        self.assertIsNone(first["l2"])
        self.assertEqual(first["l2_response"], self.RESPONSE)
        self.assertEqual(second["l2"], {"action": "STEER"})
        self.assertEqual(second["response_action"], "STEER")


if __name__ == "__main__":
    unittest.main()
