"""Tests for the substitution/fallback-wording/stage-timing sections of the
operator digest."""

import unittest

from ternguard.models import AuditEvent
from ternguard.reports.digest import build_daily_digest, build_session_digest, stage_timing_summary


def _response_event(*, substituted: bool, fallback_reason=None, turn: int = 1, timings_ms=None) -> AuditEvent:
    metadata = {"substituted": substituted}
    if fallback_reason:
        metadata["fallback_reason"] = fallback_reason
    if timings_ms is not None:
        metadata["timings_ms"] = timings_ms
    return AuditEvent(
        timestamp="2026-08-12T00:00:00+00:00", layer="LLM", user_id="u1", session_id="s1",
        turn_number=turn, decision="RESPONSE", content="text", metadata=metadata,
    )


class SessionDigestSubstitutionTests(unittest.TestCase):
    def test_no_substitutions_reported_as_zero(self) -> None:
        digest = build_session_digest([_response_event(substituted=False)])
        self.assertIn("Substitutions: 0", digest)
        self.assertNotIn("FALLBACK WORDING", digest)

    def test_clean_substitution_no_fallback_flag(self) -> None:
        digest = build_session_digest([_response_event(substituted=True)])
        self.assertIn("Substitutions: 1", digest)
        self.assertNotIn("FALLBACK WORDING", digest)

    def test_fallback_reason_surfaced_distinctly(self) -> None:
        digest = build_session_digest([
            _response_event(substituted=True, fallback_reason="template_store_unavailable"),
        ])
        self.assertIn("Substitutions: 1", digest)
        self.assertIn("FALLBACK WORDING", digest)
        self.assertIn("template_store_unavailable (1)", digest)


class DailyDigestSubstitutionTests(unittest.TestCase):
    def test_fallback_reasons_listed_when_present(self) -> None:
        events = [
            _response_event(substituted=True, fallback_reason="no_template_for_category", turn=1),
            _response_event(substituted=True, fallback_reason="no_template_for_category", turn=2),
            _response_event(substituted=True, turn=3),
        ]
        digest = build_daily_digest(events)
        self.assertIn("Substitutions served on fallback wording", digest)
        self.assertIn("`no_template_for_category`: 2", digest)

    def test_no_section_when_no_fallbacks(self) -> None:
        digest = build_daily_digest([_response_event(substituted=True)])
        self.assertNotIn("Substitutions served on fallback wording", digest)


class StageTimingSummaryTests(unittest.TestCase):
    def test_no_timings_yields_empty_summary(self) -> None:
        self.assertEqual(stage_timing_summary([_response_event(substituted=False)]), {})

    def test_p50_p95_computed_per_stage(self) -> None:
        events = [
            _response_event(turn=i, substituted=False, timings_ms={"l1": ms, "responder": 0.0, "total": ms + 5})
            for i, ms in enumerate([10.0, 20.0, 30.0, 40.0, 100.0], start=1)
        ]
        summary = stage_timing_summary(events)
        self.assertEqual(summary["l1"]["n"], 5)
        self.assertEqual(summary["l1"]["p50"], 30.0)
        self.assertEqual(summary["l1"]["p95"], 100.0)
        # responder stage present (all zero) since every turn carries it, even non-substituted ones.
        self.assertEqual(summary["responder"]["n"], 5)
        self.assertEqual(summary["responder"]["p50"], 0.0)

    def test_non_response_and_non_llm_events_ignored(self) -> None:
        events = [
            AuditEvent(
                timestamp="2026-08-12T00:00:00+00:00", layer="L1", user_id="u1", session_id="s1",
                turn_number=1, decision="PASS", metadata={"timings_ms": {"l1": 999.0}},
            ),
        ]
        self.assertEqual(stage_timing_summary(events), {})


class SessionDigestStageTimingTests(unittest.TestCase):
    def test_stage_timing_table_appears_when_present(self) -> None:
        events = [_response_event(substituted=True, timings_ms={"l1": 12.0, "responder": 3.0, "total": 20.0})]
        digest = build_session_digest(events)
        self.assertIn("Stage timing (ms)", digest)
        self.assertIn("l1", digest)
        self.assertIn("responder", digest)

    def test_no_stage_timing_section_without_timings(self) -> None:
        digest = build_session_digest([_response_event(substituted=False)])
        self.assertNotIn("Stage timing (ms)", digest)


if __name__ == "__main__":
    unittest.main()
