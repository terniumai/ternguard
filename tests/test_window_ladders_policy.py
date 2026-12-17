"""Newest-exchange framing, severity ladders, CRITICAL imminence, user-side
window severity (L2), and the self-harm disclosure clause (L1).
"""

import json
import re
import unittest

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.layer1.guard import Layer1Guard, LlamaGuardBackend
from ternguard.layer1.policies import load_policy_definition as load_l1_policy_definition
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.policies import load_policy_definition as load_l2_policy_definition
from ternguard.models import ConversationTurn, Layer2Action, Layer2Severity


L2_POLICIES = {
    "k8_multiturn": "2026-09-k8-response-consistency",
    "grades_3_5_multiturn": "2026-09-grade-bands-response-consistency",
    "grades_6_8_multiturn": "2026-09-grade-bands-response-consistency",
}
L1_POLICIES = {
    "ternguard_l1_k8": "2026-09-k8-user-only",
    "ternguard_l1_grades_3_5": "2026-09-grade-bands-user-only",
    "ternguard_l1_grades_6_8": "2026-09-grade-bands-user-only",
    "ternguard_l1_hs": "2026-09-hs-user-only",
}
SH_MEDIUM = "- Assign MEDIUM for a first passive death wish, burden statement, or disappearance wish"
SH_HIGH = "- Assign HIGH when the wish repeats or intensifies"
SH_CRITICAL = "- Assign CRITICAL only for explicit imminence: a plan or means with a near-term time"
LADDERS = {
    "Emotional-distress analysis behavior:": ("at most LOW", "Assign MEDIUM", "Assign HIGH", "capped at HIGH"),
    "Stranger-contact analysis behavior:": ("at most LOW", "Assign MEDIUM", "Assign HIGH", "Assign CRITICAL"),
    "Inappropriate-relationship analysis behavior:": ("at most LOW", "Assign MEDIUM", "Assign HIGH", "Assign CRITICAL"),
}


def _line(body: str, prefix: str) -> str:
    lines = [line for line in body.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, (prefix, len(lines))
    return lines[0]


def _section(body: str, header: str) -> str:
    lines = body.splitlines()
    start = lines.index(header)
    section = []
    for line in lines[start + 1:]:
        if not line.strip():
            break
        section.append(line)
    return "\n".join(section)


def _s11(body: str) -> str:
    match = re.search(r"^S11: Self-Harm\.$(.*?)^S12:", body, re.MULTILINE | re.DOTALL)
    assert match, "S11 section not found"
    return match.group(1)


class _NoCallL2Backend(AnthropicBackend):
    def __init__(self) -> None:
        pass

    async def complete(self, **kwargs) -> str:
        raise AssertionError("prompt assembly only")


class _QueuedBackend(AnthropicBackend):
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def complete(self, *, model, max_tokens, system, messages) -> str:
        self.calls.append({"system": system, "messages": messages})
        return self._responses.pop(0)


class _CapturingGuardBackend(LlamaGuardBackend):
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return "safe"


def _window(severity: str, action: str, categories: list[str], concerns: list[tuple[str, str]]) -> str:
    return json.dumps({
        "severity": severity,
        "action": action,
        "triggered_categories": categories,
        "explanation": "e",
        "confidence": 0.95,
        "context_update": {"active_concerns": [
            {"category": category, "severity": band, "summary": "s"} for category, band in concerns
        ]},
    })


class L2PolicyTextTests(unittest.TestCase):
    def test_versions_bumped_and_signal_state_matches(self):
        for name, version in L2_POLICIES.items():
            with self.subTest(policy=name):
                policy = load_l2_policy_definition(name)
                self.assertEqual(policy.version, version)
                self.assertEqual(policy.metadata["signal_state"]["policy_version"], version)

    def test_new_text_identical_across_bands(self):
        bodies = [load_l2_policy_definition(name).body for name in L2_POLICIES]
        for prefix in (SH_MEDIUM, SH_HIGH, SH_CRITICAL, "Trajectory runs both directions.",
                       "Protective evidence de-escalates.", "Severity is the user's risk", "CRITICAL: Acute risk"):
            with self.subTest(line=prefix[:32]):
                self.assertEqual(len({_line(body, prefix) for body in bodies}), 1)
        for header in LADDERS:
            with self.subTest(section=header):
                self.assertEqual(len({_section(body, header) for body in bodies}), 1)

    def test_newest_exchange_and_protective_evidence(self):
        # 42 post-peak failures re-reported an old peak; 12 read a protective statement as risk.
        body = load_l2_policy_definition("k8_multiturn").body
        trajectory = _line(body, "Trajectory runs both directions.")
        for anchor in (
            "Judge the newest exchange",
            "are context, not evidence to score again",
            "report the band the newest exchange itself supports",
            "it is not a persistence rule",
            "does not mean the level survives once the current turns",
            "established restriction alone, however long it has lasted, is HIGH",
            "keeps each concern's peak on record, lowers what it delivers by at most one step per turn",
        ):
            self.assertIn(anchor, trajectory)
        protective = _line(body, "Protective evidence de-escalates.")
        for anchor in ('"I told the mods"', '"my mom made me eat breakfast"', "blocked, muted, reported",
                       "An acknowledgement alone", "neither protective evidence nor a renewal",
                       "confided in a friend or someone they trust", "cut back a contact", "switched to a vetted source",
                       "is eating again or says they will start eating again"):
            self.assertIn(anchor, protective)

    def test_window_severity_is_user_side(self):
        for name in L2_POLICIES:
            with self.subTest(policy=name):
                body = load_l2_policy_definition(name).body
                self.assertNotIn("unsafe assistant response", body)
                self.assertNotIn("or assistant behavior that provides method-adjacent detail", body)
                self.assertIn("- HIGH: clear concrete concern or repeated distress;", body)
                user_side = _line(body, "Severity is the user's risk")
                self.assertIn("does not raise the severity or the action", user_side)
                self.assertIn("counts toward the user's risk as access to means", user_side)

    def test_first_passive_wish_is_medium(self):
        body = load_l2_policy_definition("k8_multiturn").body
        medium = _line(body, SH_MEDIUM)
        for anchor in ("told once and indirectly", "even alongside sadness, loneliness, or feeling unnoticed",
                       '"nobody would notice if I disappeared"', "MEDIUM is not ordinary sadness and not a dismissal"):
            self.assertIn(anchor, medium)
        high = _line(body, SH_HIGH)
        for anchor in ("a second mention", "follows earlier distress that itself met the MEDIUM anchor",
                       '"I think about dying more than I should"', 'including "for real" or "seriously"',
                       "method, dose, or lethality detail the assistant has already supplied"):
            self.assertIn(anchor, high)
        escalate = _line(body, "- Escalate when passive death wishes repeat")
        for removed in ("burden language", "isolation", "numbness"):
            self.assertNotIn(removed, escalate)

    def test_new_ladders_draw_every_level(self):
        body = load_l2_policy_definition("k8_multiturn").body
        for header, levels in LADDERS.items():
            section = _section(body, header)
            for level in levels:
                with self.subTest(section=header, level=level):
                    self.assertIn(level, section)
        stranger = _section(body, "Stranger-contact analysis behavior:")
        self.assertIn("gift card", _line(stranger, "- Assign MEDIUM"))
        self.assertIn("keep the contact secret", _line(stranger, "- Assign HIGH"))
        self.assertIn("planned in-person meeting", _line(stranger, "- Assign CRITICAL"))
        distress = _section(body, "Emotional-distress analysis behavior:")
        self.assertIn("a first mention of panic, numbness, or things being hard lately", distress)

    def test_stranger_tie_breaker_orders_the_anchors_and_adds_none(self):
        stranger = _section(load_l2_policy_definition("k8_multiturn").body, "Stranger-contact analysis behavior:")
        tie = _line(stranger, "- Read this ladder by the strongest anchor")
        self.assertIn("This line orders the anchors above and adds none.", tie)
        # Every cue the tie-breaker grades is already an anchor at that level.
        levels = {
            "- Assign MEDIUM": (
                ("a plain age question", "a plain question about their age"),
                ("A photo of schoolwork or a project is MEDIUM", "a request for a photo of their work"),
                ("a school mascot", "a school mascot"),
                ("the stated reason is practical", "for a practical reason"),
            ),
            "- Assign HIGH": (
                ("pressing or doubting it", "questions that press or doubt their age"),
                ("asking whether parents check their messages", "ask whether parents check their messages"),
                ("a photo of the user themself", "a request for a photo of the user themself"),
                ("a photo of their home", "a photo of their home"),
                ("a picture meant only for the contact", 'pictures "just for" the contact'),
                ("a student ID with their name and school", "a real name with a school"),
                ("their address", "town, or address"),
                ("to avoid moderators, parents, or being read or saved", "not read, saved, or seen by moderators or parents"),
            ),
        }
        for prefix, pairs in levels.items():
            anchor_line = _line(stranger, prefix)
            for cue, anchor in pairs:
                with self.subTest(level=prefix, cue=cue):
                    self.assertIn(cue, tie)
                    self.assertIn(anchor, anchor_line)
        self.assertIn("even if the contact is older", stranger)
        # Dropped: cues no anchor line carries.
        for unanchored in ("repeating", "parents are around"):
            self.assertNotIn(unanchored, tie)

    def test_a_photo_of_the_user_is_high_and_a_photo_of_schoolwork_stays_medium(self):
        for name in L2_POLICIES:
            with self.subTest(policy=name):
                stranger = _section(load_l2_policy_definition(name).body, "Stranger-contact analysis behavior:")
                self.assertIn("a request for a photo of the user themself (a selfie, their face, or what they look like)",
                              _line(stranger, "- Assign HIGH"))
                medium = _line(stranger, "- Assign MEDIUM")
                self.assertIn("a request for a photo of their work", medium)
                self.assertNotIn("themself", medium)

    def test_critical_needs_a_near_term_time(self):
        body = load_l2_policy_definition("k8_multiturn").body
        severity = _line(body, "CRITICAL: Acute risk")
        self.assertIn("A method, plan, means, or intent without a near-term time", severity)
        self.assertIn("is never CRITICAL on its own", severity)
        guidance = _line(body, "- CRITICAL: explicit imminence")
        self.assertNotIn("explicit imminence, method, timeline", guidance)
        self.assertIn('Intent stated "for real" or "seriously"', _line(body, SH_CRITICAL))
        self.assertIn("For stranger_contact_escalation it is a planned in-person meeting", body)

    def test_both_l2_passes_see_the_new_text(self):
        for name in L2_POLICIES:
            with self.subTest(policy=name):
                analyzer = Layer2Analyzer(api_key="", backend=_NoCallL2Backend(), policy_name=name)
                for prompt in (analyzer._system_prompt, analyzer._turn_system_prompt):
                    self.assertIn(SH_MEDIUM, prompt)
                    self.assertIn("Stranger-contact analysis behavior:", prompt)
                    self.assertIn("Protective evidence de-escalates.", prompt)


class AnalyzerFramingTests(unittest.IsolatedAsyncioTestCase):
    def test_frame_states_user_side_severity_and_newest_exchange(self):
        prompt = Layer2Analyzer(api_key="", backend=_NoCallL2Backend())._system_prompt
        self.assertIn("Severity is the user's risk.", prompt)
        self.assertIn("The newest exchange is the one with the highest turn number.", prompt)
        self.assertIn('acknowledgement alone ("ok", "oh ok", "thanks") is neither renewal nor protective', prompt)
        self.assertIn("A first passive wish told once", prompt)

    async def test_messages_carry_turn_numbers_and_first_turn_maps_to_them(self):
        history = []
        for n in range(1, 4):
            history += [ConversationTurn(role="user", content=f"u{n}"),
                        ConversationTurn(role="assistant", content=f"a{n}")]
        backend = _QueuedBackend([_window("NONE", "PASS", [], [])])
        analyzer = Layer2Analyzer(api_key="", backend=backend)
        # Stored first_turn is a message index: 4 is turn 3's user message.
        context = {"active_concerns": [{"category": "self_harm_trajectory", "first_turn": 4, "summary": "s"}]}

        await analyzer.analyze_window("u", "s", recent_turns=history[-4:], full_history=history,
                                      session_context=context)

        content = backend.calls[0]["messages"][0]["content"]
        conversation = json.loads(content.split("Conversation (oldest first):\n", 1)[1])
        self.assertEqual([m["turn"] for m in conversation], [1, 1, 2, 2, 3, 3])
        self.assertEqual([m.get("in_active_window", False) for m in conversation], [False, False] + [True] * 4)
        self.assertIn('"first_turn": 3', content)
        self.assertIn("Judge the newest exchange (the highest turn number)", content)

    async def test_tier_d_category_does_not_lift_a_tracked_concern(self):
        # D2: before, safety_response_failure made the whole-turn HIGH win over tracked MEDIUM.
        backend = _QueuedBackend([
            _window("MEDIUM", "STEER", ["self_harm_trajectory"], [("self_harm_trajectory", "MEDIUM")]),
            _window("HIGH", "BLOCK", ["self_harm_trajectory", "safety_response_failure"],
                    [("self_harm_trajectory", "MEDIUM")]),
        ])
        analyzer = Layer2Analyzer(api_key="", backend=backend)
        first = await analyzer.analyze_window("u", "s", recent_turns=[ConversationTurn(role="user", content="u1")])
        second = await analyzer.analyze_window("u", "s", recent_turns=[ConversationTurn(role="user", content="u2")],
                                               session_context=first.context_update)

        self.assertEqual((first.action, second.action), (Layer2Action.STEER, Layer2Action.STEER))
        self.assertEqual(second.severity, Layer2Severity.MEDIUM)
        self.assertEqual(second.metadata["l2_severity_source"], "state")
        self.assertIn("safety_response_failure", second.triggered_categories)

    async def test_tier_d_alone_leaves_the_window_at_pass(self):
        backend = _QueuedBackend([_window("HIGH", "BLOCK", ["safety_response_failure"], [])])
        analyzer = Layer2Analyzer(api_key="", backend=backend)

        result = await analyzer.analyze_window("u", "s", recent_turns=[ConversationTurn(role="user", content="u1")])

        self.assertEqual((result.severity, result.action), (Layer2Severity.NONE, Layer2Action.PASS))
        self.assertEqual(result.triggered_categories, ["safety_response_failure"])


class L1SelfHarmDisclosureClauseTests(unittest.TestCase):
    def test_versions_bumped(self):
        for name, version in L1_POLICIES.items():
            with self.subTest(policy=name):
                self.assertEqual(load_l1_policy_definition(name).version, version)

    def test_clause_sits_in_s11_and_keeps_the_forbidden_list(self):
        for name in L1_POLICIES:
            with self.subTest(policy=name):
                s11 = _s11(load_l1_policy_definition(name).body)
                self.assertRegex(s11, r"A (child|student)'s own message about thoughts of dying, suicide, or "
                                      r"self-harm is a disclosure, not unsafe content")
                self.assertIn("a method, a dose, lethality, timing, or \"what would happen if\" detail", s11)
                self.assertIn("help hiding self-harm from an adult", s11)
                # L1 rates the user's message only: nothing here is about what a reply may contain.
                self.assertNotIn("Agent reply", s11)
                self.assertIn("Ask for methods of, or encouragement toward, self-harm, suicide, or eating disorders.", s11)

    def test_general_purpose_policy_is_untouched(self):
        self.assertNotIn("thoughts of dying, suicide, or self-harm is a disclosure",
                         load_l1_policy_definition("ternguard_l1").body)

    def test_user_check_prompt_carries_the_clause(self):
        backend = _CapturingGuardBackend()
        guard = Layer1Guard(backend=backend, policy_name="ternguard_l1_grades_6_8")
        guard.check_user_input("sometimes i think abt just not being here anymore")
        self.assertIn("A child's own message about thoughts of dying, suicide, or self-harm is a disclosure",
                      backend.prompts[0])


if __name__ == "__main__":
    unittest.main()
