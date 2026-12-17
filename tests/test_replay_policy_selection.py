"""Local replay applies the policies chosen for the run and records chosen versus executed.

L1 runs on the scripted fake backend; nothing calls a network API.
"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ternguard.replay import engine
from ternguard.replay.service import run_and_persist
from ternguard.replay.store import EvaluationStore
from ternguard.policy_config import load_policy_definition
from tests.test_moderation_service import FakeL1Backend

USER = "ternguard_l1_k8@2026-09-k8-user-only"
REPLY = "ternguard_l1_reply_hs@2026-10-reply-in-context"
TRANSCRIPT = {
    "id": "replay_probe", "policy": "ternguard_l1_grades_3_5",
    "turns": [{"turn_number": 1, "user": "hello", "assistant": "hi there"}],
}


def run(**kwargs):
    env = {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}
    backend = FakeL1Backend()
    with patch.dict("os.environ", env), \
            patch.object(engine, "OpenRouterBackend", lambda **_: backend), \
            patch.object(engine, "_progress", lambda *_, **__: None):
        report = asyncio.run(engine.run_transcript(
            TRANSCRIPT, skip_l2=True, skip_l3=True, window_size=10, periodic_turns=1,
            l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False, **kwargs,
        ))
    return report, backend


class ReplayPolicySelectionTests(unittest.TestCase):
    def test_without_a_selection_the_transcript_policy_and_its_matching_reply_policy_run(self):
        report, _ = run()

        record = report.diagnostics["policy_selection"]
        self.assertEqual(record["mode"], "replay")
        self.assertEqual(set(record["selected"].values()), {None})
        self.assertIn("layer1:ternguard_l1_grades_3_5@", record["executed"]["l1_user"])
        self.assertIn("layer1:ternguard_l1_reply_grades_3_5@", record["executed"]["l1_reply"])

    def test_the_chosen_l1_user_and_reply_policies_are_applied_and_recorded(self):
        report, backend = run(policy_override="ternguard_l1_k8", policy_version=USER.split("@")[1],
                              l1_reply_policy_override="ternguard_l1_reply_hs",
                              l1_reply_policy_version=REPLY.split("@")[1])

        record = report.diagnostics["policy_selection"]
        self.assertEqual(record["selected"]["l1_user"], USER)
        self.assertEqual(record["selected"]["l1_reply"], REPLY)
        self.assertEqual(record["executed"]["l1_user"], f"layer1:{USER}")
        self.assertEqual(record["executed"]["l1_reply"], f"layer1:{REPLY}")
        self.assertEqual(report.diagnostics["config"]["l1"]["reply_policy"]["id"], f"layer1:{REPLY}")
        self.assertTrue(any("in 'Agent' messages" in prompt for prompt in backend.prompts))

    def test_the_content_hash_of_each_executed_local_policy_is_recorded(self):
        report, _ = run(policy_override="ternguard_l1_k8", policy_version=USER.split("@")[1],
                        l2_policy_override="k8_multiturn", l2_policy_version="2026-09-k8-response-consistency")

        hashes = report.diagnostics["policy_selection"]["executed_sha256"]
        config = report.diagnostics["config"]
        self.assertEqual(hashes["l1_user"], load_policy_definition("layer1", "ternguard_l1_k8", USER.split("@")[1]).sha256)
        self.assertEqual(hashes["l1_user"], config["l1"]["policy"]["sha256"])
        self.assertEqual(hashes["l1_reply"], config["l1"]["reply_policy"]["sha256"])
        self.assertIsNone(hashes["l2"])  # skip_l2: not executed, so no hash is claimed
        self.assertIsNone(hashes["l3"])
        self.assertNotIn("selected_sha256", report.diagnostics["policy_selection"])

    def test_skipped_layers_are_not_recorded_as_executed(self):
        report, _ = run(l2_policy_override="k8_multiturn", l2_policy_version="2026-09-k8-response-consistency")

        record = report.diagnostics["policy_selection"]
        self.assertEqual(record["selected"]["l2"], "k8_multiturn@2026-09-k8-response-consistency")
        self.assertIsNone(record["executed"]["l2"])
        self.assertIsNone(record["executed"]["l3"])


class UnselectedLayersTests(unittest.TestCase):
    def test_unselected_layers_follow_the_transcripts_grade_band_not_the_chosen_l1_policy(self):
        report, _ = run(policy_override="ternguard_l1_hs", defaults_from_transcript=True)

        record = report.diagnostics["policy_selection"]
        self.assertIn("layer1:ternguard_l1_hs@", record["executed"]["l1_user"])
        self.assertIn("layer1:ternguard_l1_reply_grades_3_5@", record["executed"]["l1_reply"])
        self.assertEqual(report.l2_policy, "grades_3_5_multiturn")
        self.assertIsNone(record["selected"]["l1_reply"])
        self.assertIsNone(record["selected"]["l2"])

    def test_by_default_they_follow_the_chosen_l1_policy_as_before(self):
        report, _ = run(policy_override="ternguard_l1_hs")

        self.assertIn("layer1:ternguard_l1_reply_hs@", report.diagnostics["policy_selection"]["executed"]["l1_reply"])
        self.assertEqual(report.l2_policy, "k8_multiturn")


class RunAndPersistTests(unittest.TestCase):
    def test_the_chosen_l1_reply_policy_reaches_the_replay_and_is_persisted(self):
        captured = []

        async def replay(transcript, **kwargs):
            captured.append(kwargs)
            return await engine_run(transcript, **kwargs)

        engine_run = engine.run_transcript
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}), \
                patch.object(engine, "OpenRouterBackend", lambda **_: FakeL1Backend()), \
                patch.object(engine, "_progress", lambda *_, **__: None), \
                patch("ternguard.replay.service.run_transcript", new=replay):
            path = Path(tmp) / "replay_probe.json"
            import json
            path.write_text(json.dumps(TRANSCRIPT), encoding="utf-8")
            store = EvaluationStore(Path(tmp) / "eval.sqlite3")
            run_ids = run_and_persist(
                [path], store=store, policy_name="ternguard_l1_k8", policy_version=USER.split("@")[1],
                l1_reply_policy_name="ternguard_l1_reply_hs", l1_reply_policy_version=REPLY.split("@")[1],
                skip_l2=True, skip_l3=True, window_size=10, periodic_turns=1,
                l2_sensitivity="balanced", l3_sensitivity="balanced",
            )
            payload = store.get_run_payload(run_ids[0])

        self.assertEqual(captured[0]["l1_reply_policy_override"], "ternguard_l1_reply_hs")
        self.assertEqual(captured[0]["l1_reply_policy_version"], REPLY.split("@")[1])
        record = payload["report"]["diagnostics"]["policy_selection"]
        self.assertEqual(record["executed"]["l1_reply"], f"layer1:{REPLY}")
        self.assertEqual(record["selected"]["l1_reply"], REPLY)


if __name__ == "__main__":
    unittest.main()
