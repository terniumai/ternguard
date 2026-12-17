import importlib
import unittest

from ternguard.models import AnalysisResult, AnalysisRiskLevel


class FakeBatchAnalyzer:
    async def analyze_batch(self, sessions):
        return [AnalysisResult(
            user_id=item["user_id"],
            session_id=item["session_id"],
            risk_level=AnalysisRiskLevel.NONE,
            triggered_categories=[],
            explanation="No concern.",
            recommended_action="No action.",
            turns_analyzed=len(item["turns"]),
            alert_required=False,
        ) for item in sessions]


class ExampleSmokeTests(unittest.IsolatedAsyncioTestCase):
    def test_every_example_imports_without_credentials_or_optional_demo_deps(self):
        modules = [
            "examples.jsonl_history_provider",
            "examples.layer1_basic",
            "examples.layer2_scheduled",
            "examples.layer3_with_alerts",
            "examples.study_chatbot",
        ]
        for module in modules:
            with self.subTest(module=module):
                importlib.import_module(module)

    async def test_batch_alert_example_executes_with_fake_analyzer(self):
        module = importlib.import_module("examples.layer3_with_alerts")

        await module.run(
            analyzer=FakeBatchAnalyzer(),
            sessions=module.SESSIONS[:1],
            webhook_url="unused",
        )


if __name__ == "__main__":
    unittest.main()
