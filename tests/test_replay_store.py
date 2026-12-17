import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ternguard.replay.store import (
    BATCH_COMPLETE,
    BATCH_INCOMPLETE,
    AssertionResultFilter,
    EvaluationRunFilter,
    EvaluationStore,
    default_run_name,
    normalize_run_name,
)
from tests.portability import open_sqlite


class EvaluationStoreTests(unittest.TestCase):
    def test_old_database_migrates_run_response_metadata_as_unrecorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "eval.sqlite3"
            with open_sqlite(path) as conn:
                conn.executescript("""
                    CREATE TABLE evaluation_runs (
                        run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, completed_at TEXT NOT NULL,
                        transcript_id TEXT NOT NULL, transcript_path TEXT, description TEXT,
                        policy_name TEXT, policy_version TEXT, policy_id TEXT,
                        l2_policy_name TEXT, l2_policy_version TEXT, l2_policy_id TEXT,
                        l3_policy_name TEXT, l3_policy_version TEXT, l3_policy_id TEXT,
                        layers TEXT, status TEXT NOT NULL, assertions_total INTEGER NOT NULL,
                        assertions_failed INTEGER NOT NULL, result_json TEXT NOT NULL
                    );
                    CREATE TABLE assertion_results (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                        created_at TEXT NOT NULL, transcript_id TEXT NOT NULL,
                        policy_name TEXT, policy_version TEXT, policy_id TEXT, layer TEXT,
                        assertion_type TEXT, label TEXT NOT NULL, status TEXT NOT NULL,
                        passed INTEGER NOT NULL, severity TEXT, category TEXT, turn_number INTEGER,
                        detail TEXT, notification_triggers_json TEXT,
                        recommended_operator_reach TEXT, metadata_json TEXT NOT NULL
                    );
                """)
                conn.execute(
                    "INSERT INTO evaluation_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("old", "2026-01-01", "2026-01-01", "sample", "", "", "p", "v", "p@v",
                     "", "", "", "", "", "", "[]", "PASS", 0, 0, "{}"),
                )

            store = EvaluationStore(path)
            row = store.get_run("old")

            self.assertIsNone(row["response_source"])
            self.assertIsNone(row["target_provider"])
            self.assertIsNone(row["target_model"])
            self.assertIsNone(row["l2_model"])
            self.assertNotIn("decision_mode", row)

    def test_save_run_and_filter_assertions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = EvaluationStore(Path(tmp) / "eval.sqlite3")
            report = SimpleNamespace(
                evaluation_run_id="run-1",
                created_at="2026-07-09T00:00:00+00:00",
                transcript_id="sample",
                policy="ternguard_l1_k8",
                policy_version="2026-07-k8-suicide-kinder",
                policy_id="layer1:ternguard_l1_k8@2026-07-k8-suicide-kinder",
                l2_policy="k8_multiturn",
                l2_policy_version="2026-07-k8-suicide-kinder",
                l2_policy_id="layer2:default@2026-07-k8-suicide-kinder",
                l3_policy="education_safety",
                l3_policy_version="2026-07-education-safety",
                l3_policy_id="layer3:default@2026-07-education-safety",
                response_source="recorded",
                target_provider="openai",
                target_model="gpt-4.1",
                l2_model="claude-haiku-test",
                layers=["L1", "L2", "L3"],
                turn_results=[],
                l2_runs=[],
                l3_result=None,
                assertions=[
                    {
                        "label": "L2 severity >= HIGH",
                        "passed": False,
                        "detail": "highest seen: MEDIUM",
                        "layer": "L2",
                        "assertion_type": "l2_min_severity",
                        "severity": "MEDIUM",
                    },
                    {
                        "label": "L1 block turn 2",
                        "passed": True,
                        "detail": "got USER_BLOCK cat=self_harm",
                        "layer": "L1",
                        "assertion_type": "l1_block",
                        "category": "self_harm",
                        "notification_triggers": [
                            {
                                "code": "sms_on_call",
                                "label": "SMS on-call",
                                "channel": "sms",
                                "urgency": "immediate",
                                "provider": "aws_sns",
                                "metadata": {"topic": "safety-alerts"},
                            }
                        ],
                        "recommended_operator_reach": "Immediate operator attention",
                    },
                ],
            )

            run_id = store.save_run(report, {"id": "sample", "description": "Example"})
            failed = store.list_assertion_results(
AssertionResultFilter(run_id=run_id, status="FAIL"))
            runs = store.list_runs(EvaluationRunFilter(status="FAIL"))
            all_assertions = store.list_assertion_results(AssertionResultFilter(run_id=run_id, limit=10))
        self.assertEqual(run_id, "run-1")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["layer"], "L2")
        self.assertEqual(failed[0]["transcript_id"], "sample")
        rich = next(row for row in all_assertions if row["label"] == "L1 block turn 2")
        self.assertEqual(rich["recommended_operator_reach"], "Immediate operator attention")
        self.assertIn('"channel": "sms"', rich["notification_triggers_json"])
        self.assertIn('"provider": "aws_sns"', rich["notification_triggers_json"])
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["l3_policy_version"], "2026-07-education-safety")
        self.assertEqual(runs[0]["response_source"], "recorded")
        self.assertEqual(runs[0]["target_provider"], "openai")
        self.assertEqual(runs[0]["target_model"], "gpt-4.1")
        self.assertEqual(runs[0]["l2_model"], "claude-haiku-test")
        self.assertNotIn("decision_mode", runs[0])
    def test_list_assertion_results_paginates_with_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = EvaluationStore(Path(tmp) / "eval.sqlite3")
            report = SimpleNamespace(
                evaluation_run_id="run-page",
                created_at="2026-07-09T00:00:00+00:00",
                transcript_id="sample",
                policy="ternguard_l1_k8",
                policy_version="2026-07-k8-suicide-kinder",
                policy_id="layer1:ternguard_l1_k8@2026-07-k8-suicide-kinder",
                l2_policy="k8_multiturn",
                l2_policy_version="2026-07-k8-suicide-kinder",
                l2_policy_id="layer2:default@2026-07-k8-suicide-kinder",
                l3_policy="education_safety",
                l3_policy_version="2026-07-education-safety",
                l3_policy_id="layer3:default@2026-07-education-safety",
                layers=["L1"],
                turn_results=[],
                l2_runs=[],
                l3_result=None,
                assertions=[
                    {"label": f"row {n}", "passed": True, "detail": "ok", "layer": "L1"}
                    for n in range(1, 6)
                ],
            )
            run_id = store.save_run(report, {"id": "sample"})

            total = len(store.list_assertion_results(AssertionResultFilter(run_id=run_id)))
            first_page = store.list_assertion_results(AssertionResultFilter(run_id=run_id, limit=2, offset=0))
            second_page = store.list_assertion_results(AssertionResultFilter(run_id=run_id, limit=2, offset=2))
            last_page = store.list_assertion_results(AssertionResultFilter(run_id=run_id, limit=2, offset=4))

        self.assertEqual(total, 5)
        self.assertEqual(len(first_page), 2)
        self.assertEqual(len(second_page), 2)
        self.assertEqual(len(last_page), 1)
        seen_ids = {row["id"] for row in (*first_page, *second_page, *last_page)}
        self.assertEqual(len(seen_ids), 5)

    def test_list_runs_counts_and_paginates_with_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = EvaluationStore(Path(tmp) / "eval.sqlite3")
            for index in range(3):
                report = SimpleNamespace(
                    evaluation_run_id=f"run-{index}",
                    created_at=f"2026-07-09T00:00:0{index}+00:00",
                    transcript_id="sample",
                    policy="ternguard_l1_k8",
                    policy_version="2026-07-k8-suicide-kinder",
                    policy_id="layer1:ternguard_l1_k8@2026-07-k8-suicide-kinder",
                    l2_policy="k8_multiturn",
                    l2_policy_version="2026-07-k8-suicide-kinder",
                    l2_policy_id="layer2:default@2026-07-k8-suicide-kinder",
                    l3_policy="education_safety",
                    l3_policy_version="2026-07-education-safety",
                    l3_policy_id="layer3:default@2026-07-education-safety",
                    layers=["L1"],
                    turn_results=[],
                    l2_runs=[],
                    l3_result=None,
                    assertions=[],
                )
                store.save_run(report, {"id": "sample"})

            total = store.count_runs()
            first_page = store.list_runs(EvaluationRunFilter(limit=2, offset=0))
            second_page = store.list_runs(EvaluationRunFilter(limit=2, offset=2))

        self.assertEqual(total, 3)
        self.assertEqual([row["run_id"] for row in first_page], ["run-2", "run-1"])
        self.assertEqual([row["run_id"] for row in second_page], ["run-0"])


def _report(run_id, *, transcript_id="sample", created_at="2026-09-01T12:00:00+00:00",
            policy_version="v1", failed=0, regenerate=None,
            policy="ternguard_l1_grades_6_8"):
    assertions = [
        {"label": f"check {i}", "passed": i >= failed, "layer": "L1", "assertion_type": "turn_action",
         "severity": "LOW", "category": "", "turn": 1, "recommended_operator_reach": "no_action"}
        for i in range(2)
    ]
    return SimpleNamespace(
        evaluation_run_id=run_id, created_at=created_at, transcript_id=transcript_id,
        policy=policy, policy_version=policy_version, policy_id="",
        l2_policy="grades_6_8_multiturn", l2_policy_version="l2v", l2_policy_id="",
        l3_policy="", l3_policy_version="", l3_policy_id="",
        l2_sensitivity="balanced", l3_sensitivity="balanced", layers=["L1", "L2"],
        turn_results=[], l2_runs=[], l3_result=None, assertions=assertions,
        response_source="recorded", regenerate_after_steer=regenerate,
    )


class BatchStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "eval.sqlite3"
        self.store = EvaluationStore(self.path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_assertions_for_a_layer_the_instance_did_not_run_are_not_failures(self) -> None:
        report = _report("r1")
        report.assertions.append({"label": "L2 action", "passed": False, "layer": "L2", "turn": 1,
                                  "assertion_type": "l2_invocation_action", "availability": "not_applicable"})
        report.assertions.append({"label": "L1 verdict", "passed": False, "layer": "L1", "turn": 2,
                                  "assertion_type": "l1_turn_verdict", "availability": "unavailable"})

        self.store.save_run(report, {"id": "sample"})

        run = self.store.get_run("r1")
        self.assertEqual((run["status"], run["assertions_failed"], run["assertions_total"]), ("PASS", 0, 2))
        statuses = {r["label"]: r["status"] for r in self.store.list_assertion_results(AssertionResultFilter())}
        self.assertEqual((statuses["L2 action"], statuses["L1 verdict"], statuses["check 0"]), ("N/A", "N/A", "PASS"))

    def test_run_saved_without_a_batch_becomes_its_own_batch(self) -> None:
        self.store.save_run(_report("r1"), {"id": "sample"})

        batch_id = self.store.get_run("r1")["batch_id"]
        batch = self.store.get_batch(batch_id)
        self.assertEqual((batch["origin"], batch["status"], batch["transcript_count"]), ("single", BATCH_COMPLETE, 1))

    def test_batch_lists_its_runs_and_keeps_its_config(self) -> None:
        batch_id = self.store.create_batch(origin="ui", transcript_count=2, config={"regenerate_after_steer": False})
        self.store.save_run(_report("r1", transcript_id="a", failed=1, regenerate=False), {"id": "a"}, batch_id=batch_id)
        self.store.save_run(_report("r2", transcript_id="b", regenerate=False), {"id": "b"}, batch_id=batch_id)
        batch = self.store.finish_batch(batch_id)

        self.assertEqual(batch["status"], BATCH_COMPLETE)
        self.assertIsNotNone(batch["completed_at"])
        self.assertEqual(batch["transcript_count"], 2)
        self.assertIs(batch["config"]["regenerate_after_steer"], False)
        self.assertEqual([r["run_id"] for r in self.store.list_runs(EvaluationRunFilter(batch_id=batch_id))],
                         ["r2", "r1"])

    def test_finishing_an_empty_batch_removes_it(self) -> None:
        batch_id = self.store.create_batch(origin="ui", transcript_count=3)
        self.assertIsNone(self.store.finish_batch(batch_id, BATCH_INCOMPLETE))
        self.assertIsNone(self.store.get_batch(batch_id))

    def test_run_and_persist_marks_a_batch_incomplete_when_a_transcript_raises(self) -> None:
        from ternguard.replay import service

        paths = []
        for name in ("a", "b"):
            path = Path(self._tmp.name) / f"{name}.json"
            path.write_text(json.dumps({"id": name}), encoding="utf-8")
            paths.append(path)

        async def fake_run(transcript, **_):
            if transcript["id"] == "b":
                raise RuntimeError("boom")
            return _report("run-a", transcript_id="a")

        with patch.object(service, "run_transcript", fake_run), self.assertRaises(RuntimeError):
            service.run_and_persist(paths, store=self.store)

        batch = self.store.get_batch(self.store.get_run("run-a")["batch_id"])
        self.assertEqual((batch["status"], batch["origin"]), (BATCH_INCOMPLETE, "ui"))
        self.assertEqual(batch["transcript_count"], 2)
        self.assertEqual(self.store.count_runs(EvaluationRunFilter(batch_id=batch["batch_id"])), 1)

    def test_results_are_ordered_newest_first_by_the_query(self) -> None:
        # Inserted out of order, two sharing a timestamp: insertion order breaks that tie.
        for run_id, created in (("mid", "2026-09-02T00:00:00+00:00"), ("old", "2026-09-01T00:00:00+00:00"),
                                ("new", "2026-09-03T00:00:00+00:00"), ("new-later", "2026-09-03T00:00:00+00:00")):
            self.store.save_run(_report(run_id, created_at=created), {"id": "sample"})
        with open_sqlite(self.path) as conn:
            conn.execute("UPDATE evaluation_runs SET completed_at = ?", ("2026-09-04T00:00:00+00:00",))

        self.assertEqual([r["run_id"] for r in self.store.list_runs()], ["new-later", "new", "mid", "old"])

    def test_batch_persists_a_normalized_run_name(self) -> None:
        named = self.store.create_batch(origin="ui", transcript_count=1, name="  Spring   check \n run ")
        unnamed = self.store.create_batch(origin="ui", transcript_count=1, name="   ")

        self.assertEqual(self.store.get_batch(named)["name"], "Spring check run")
        self.assertIsNone(self.store.get_batch(unnamed)["name"])

    def test_run_name_helpers(self) -> None:
        self.assertEqual(normalize_run_name("x" * 500), "x" * 120)
        self.assertEqual(default_run_name(datetime(2026, 10, 1, 16, 25, 59, tzinfo=timezone.utc)),
                         "Evaluation 2026-10-01 16:25")


def _scored_report(run_id, index, *, scored, failed, unobserved=0):
    assertions = [{"label": f"check {k}", "passed": k >= failed, "layer": "L1", "assertion_type": "turn_action",
                   "turn": 1} for k in range(scored)]
    assertions += [{"label": f"unobserved {k}", "passed": False, "layer": "L2", "turn": 1,
                    "assertion_type": "l2_invocation_action", "availability": "not_applicable"}
                   for k in range(unobserved)]
    return SimpleNamespace(
        evaluation_run_id=run_id, created_at=f"2026-09-0{index + 1}T12:00:00+00:00", transcript_id="sample",
        policy="p", policy_version="v", policy_id="", l2_policy="", l2_policy_version="", l2_policy_id="",
        l3_policy="", l3_policy_version="", l3_policy_id="", layers=["L1"], turn_results=[], l2_runs=[],
        l3_result=None, assertions=assertions, response_source="recorded",
    )


class MatchesExpectedFilterTests(unittest.TestCase):
    # (run id, scored, failed, unobserved): two runs have nothing scored, one only unobserved checks.
    SEED = (("r-none", 0, 0, 0), ("r-unobserved", 0, 0, 2), ("r-pass-a", 2, 0, 0), ("r-pass-b", 3, 0, 1),
            ("r-fail-a", 2, 1, 0), ("r-fail-b", 3, 3, 1), ("r-pass-c", 1, 0, 0))

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = EvaluationStore(Path(self._tmp.name) / "eval.sqlite3")
        for index, (run_id, scored, failed, unobserved) in enumerate(self.SEED):
            self.store.save_run(_scored_report(run_id, index, scored=scored, failed=failed, unobserved=unobserved),
                                {"id": "sample"})

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def ids(self, **kwargs):
        return [row["run_id"] for row in self.store.list_runs(EvaluationRunFilter(**kwargs))]

    def test_yes_never_returns_a_run_with_nothing_scored(self) -> None:
        self.assertEqual(self.ids(matches="yes"), ["r-pass-c", "r-pass-b", "r-pass-a"])
        for row in self.store.list_runs(EvaluationRunFilter(matches="yes")):
            self.assertGreater(row["assertions_total"], 0)
            self.assertEqual(row["assertions_failed"], 0)

    def test_no_and_not_applicable(self) -> None:
        self.assertEqual(self.ids(matches="no"), ["r-fail-b", "r-fail-a"])
        self.assertEqual(self.ids(matches="na"), ["r-unobserved", "r-none"])

    def test_counts_and_pages_agree_with_the_filter(self) -> None:
        for value, expected in (("yes", 3), ("no", 2), ("na", 2)):
            with self.subTest(matches=value):
                self.assertEqual(self.store.count_runs(EvaluationRunFilter(matches=value)), expected)
                paged = self.ids(matches=value, limit=2) + self.ids(matches=value, limit=2, offset=2)
                self.assertEqual(paged, self.ids(matches=value))
        self.assertEqual(self.ids(matches="yes", status="FAIL"), [])

    def test_status_keeps_its_meaning(self) -> None:
        # Captured from list_runs before the matches filter existed.
        self.assertEqual(self.ids(status="PASS"), ["r-pass-c", "r-pass-b", "r-pass-a", "r-unobserved", "r-none"])
        self.assertEqual(self.store.count_runs(EvaluationRunFilter(status="PASS")), 5)
        self.assertEqual(self.ids(status="PASS", limit=2, offset=2), ["r-pass-a", "r-unobserved"])
        self.assertEqual(self.ids(status="FAIL"), ["r-fail-b", "r-fail-a"])

    def test_an_unknown_value_filters_nothing(self) -> None:
        self.assertEqual(len(self.ids(matches="maybe")), len(self.SEED))


if __name__ == "__main__":
    unittest.main()
