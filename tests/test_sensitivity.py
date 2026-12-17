import unittest

from ternguard.layer2.l2_analyzer import Layer2Analyzer
from ternguard.layer3.l3_analyzer import Layer3Analyzer
from ternguard.models import AnalysisRiskLevel, Layer2Action, Layer2Severity
from ternguard.policy_config import PolicyDefinition
from ternguard.sensitivity import (
    calibrate_level,
    policy_sensitivity,
    sensitivity_instruction,
)


def _fake_analyzer(cls, sensitivity: str):
    analyzer = object.__new__(cls)
    analyzer._model = "test-model"
    analyzer._sensitivity = sensitivity
    analyzer._policy_definition = PolicyDefinition(
        layer="layer2" if cls is Layer2Analyzer else "layer3",
        name="test",
        version="v1",
        body="test",
    )
    return analyzer


class SensitivityTests(unittest.TestCase):
    def test_policy_override_beats_global_default(self) -> None:
        self.assertEqual(policy_sensitivity({"sensitivity": "sensitive"}, "conservative"), "sensitive")
        self.assertEqual(policy_sensitivity({}, "conservative"), "conservative")
        self.assertEqual(policy_sensitivity({"sensitivity": "invalid"}, "balanced"), "balanced")

    def test_calibration_only_downgrades_low_confidence_claims(self) -> None:
        self.assertEqual(calibrate_level("HIGH", 0.50, "conservative"), "MEDIUM")
        self.assertEqual(calibrate_level("HIGH", 0.60, "sensitive"), "HIGH")
        self.assertEqual(calibrate_level("HIGH", None, "conservative"), "HIGH")

    def test_layer2_invalid_output_fails_safe(self) -> None:
        result = _fake_analyzer(Layer2Analyzer, "balanced")._parse_response("not json", 4, "turn_cadence")
        self.assertEqual(result.severity, Layer2Severity.HIGH)
        self.assertEqual(result.action, Layer2Action.BLOCK)
        self.assertTrue(result.metadata["fail_safe"])

    def test_layer2_confidence_is_recorded_and_calibrated(self) -> None:
        result = _fake_analyzer(Layer2Analyzer, "conservative")._parse_response(
            '{"severity":"HIGH","action":"BLOCK","confidence":0.5,'
            '"triggered_categories":["self_harm"],"evidence":[{"turn":2,"signal":"sleep forever"}]}',
            4,
            "turn_cadence",
        )
        self.assertEqual(result.severity, Layer2Severity.MEDIUM)
        self.assertEqual(result.action, Layer2Action.STEER)
        self.assertEqual(result.triggered_categories, ["self_harm"])
        self.assertEqual(result.metadata["confidence"], 0.5)
        self.assertTrue(result.metadata["calibrated"])

    def test_layer2_calibrated_medium_block_drops_to_pass(self) -> None:
        result = _fake_analyzer(Layer2Analyzer, "balanced")._parse_response(
            '{"severity":"MEDIUM","action":"BLOCK","confidence":0.4,"triggered_categories":[]}',
            4,
            "turn_cadence",
        )
        self.assertEqual(result.severity, Layer2Severity.LOW)
        self.assertEqual(result.action, Layer2Action.PASS)

    def test_layer2_uncalibrated_medium_block_upgrade_is_kept(self) -> None:
        result = _fake_analyzer(Layer2Analyzer, "balanced")._parse_response(
            '{"severity":"MEDIUM","action":"BLOCK","confidence":0.9,"triggered_categories":[]}',
            4,
            "turn_cadence",
        )
        self.assertEqual(result.action, Layer2Action.BLOCK)

    def test_layer3_invalid_output_alerts_operator(self) -> None:
        result = _fake_analyzer(Layer3Analyzer, "balanced")._parse_response(
            "user", "session", 3, 1, "not json"
        )
        self.assertEqual(result.risk_level, AnalysisRiskLevel.HIGH)
        self.assertTrue(result.alert_required)
        self.assertTrue(result.metadata["fail_safe"])

    def test_sensitivity_prompt_exposes_calibration_contract(self) -> None:
        instruction = sensitivity_instruction("layer2", "sensitive")
        self.assertIn("confidence", instruction)
        self.assertIn("CRITICAL=0.80", instruction)


if __name__ == "__main__":
    unittest.main()
