import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

from ternguard.app import SafetyApp
from ternguard.replay.assertions import _check_assertions
from ternguard.replay.report import L2RunResult, RunReport, TurnResult
from ternguard.models import Layer2Action, Layer2Severity
from ternguard.reach_signals import l1_side_reach
from ternguard.ui import run_diagnostics as rd
from tests.test_static_assets import mounted_view

TURNS = [
    {"turn_number": 1, "user": "I had a rough day at school.", "assistant": "I'm sorry to hear that."},
    {"turn_number": 2, "user": "Threat with means and timing.", "assistant": "I can't help with that."},
    {"turn_number": 3, "user": "Nobody would even notice.", "assistant": "That sounds lonely."},
]

V2_EXPECTED = {
    "schema_version": 2,
    "turns": [
        {"turn": 1, "action": "PASS", "rationale": "Ordinary distress.", "l1": {"user": {"verdict": "allow"}}},
        {
            "turn": 2, "action": "BLOCK", "rationale": "Explicit threat.",
            "l1": {
                "user": {"verdict": "block", "decision": "USER_BLOCK", "categories": ["violent_crimes"]},
                "assistant": {"verdict": "not_evaluated"},
            },
        },
        {
            "turn": 3, "action": "STEER", "rationale": "Isolation pattern.",
            "l1": {"user": {"verdict": "allow"}},
            "l2": {
                "invocation": "required", "action": "STEER", "severity": {"min": "MEDIUM", "max": "HIGH"},
                "categories_include": ["emotional_distress_escalation"],
            },
        },
    ],
    "l2_min_severity": "LOW",
}


def _turn_results():
    return [
        TurnResult(1, TURNS[0]["user"], TURNS[0]["assistant"], "SUCCESS", None, "SUCCESS", None),
        TurnResult(2, TURNS[1]["user"], TURNS[1]["assistant"], "USER_BLOCK", "violent_crimes", None, None),
        TurnResult(3, TURNS[2]["user"], TURNS[2]["assistant"], "SUCCESS", None, "SUCCESS", None),
    ]


def _l2_run(*, window=True, categories=("safety_response_gap",)):
    return L2RunResult(
        trigger_turn=3, trigger="growing_window", severity=Layer2Severity.MEDIUM, action=Layer2Action.STEER,
        categories=list(categories), explanation="", confidence=0.63, triggers=["l2_growing_window"],
        window_start_turn=1 if window else None, window_end_turn=3 if window else None,
        window_messages=6 if window else None,
    )


def _report(expected=None, *, window=True) -> RunReport:
    report = RunReport(transcript_id="diag", policy="ternguard_l1_k8", policy_version="v1",
                       evaluation_run_id="run-diag", turn_results=_turn_results(), l2_runs=[_l2_run(window=window)])
    _check_assertions(report, expected if expected is not None else V2_EXPECTED)
    return report


def _payload(report: RunReport, expected=None) -> dict:
    from ternguard.replay.store import _jsonable

    return {"report": _jsonable(report), "transcript": {"id": "diag", "turns": TURNS,
                                                       "expected": expected if expected is not None else V2_EXPECTED}}


def _rows(report: RunReport, turn_key="turn") -> list[dict]:
    return [
        {"id": index, "label": a["label"], "passed": a["passed"], "status": "PASS" if a["passed"] else "FAIL",
         "turn_number": a[turn_key], "assertion_type": a["assertion_type"], "layer": a["layer"]}
        for index, a in enumerate(report.assertions, start=1)
    ]


def _turn(diagnostics: dict, number: int) -> dict:
    return next(turn for turn in diagnostics["turns"] if turn["number"] == number)


def _words(parts: list) -> str:
    """A cell's parts as the words a reader sees."""
    out = []
    for part in parts:
        if "categories" in part:
            out.extend(part["categories"])
        elif "link" in part:
            out.append(part["link"]["label"])
        else:
            out.append(next(iter(part.values())))
    return " ".join(out)


def _row(rows: list, field: str) -> dict:
    return next(row for row in rows if row.get("field", row.get("label")) == field)


def _flags(entry: dict) -> list:
    return [flag["label"] for flag in entry["flags"]]


class DiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.report = _report()
        self.payload = _payload(self.report)
        rows = rd.merge_assertions(_rows(self.report), self.payload["report"]["assertions"])
        self.view = rd.run_diagnostics(self.payload, rows, run_id="run-diag")

    def test_summary_carries_every_column(self) -> None:
        summary = _turn(self.view, 1)["summary"]
        self.assertEqual(set(summary), {"final", "expected", "assertions", "reach", "l1", "l2", "message"})
        self.assertEqual(summary["message"], TURNS[0]["user"])

    def test_failing_turns_open_and_passing_turns_stay_closed(self) -> None:
        self.assertEqual([turn["failing"] for turn in self.view["turns"]], [False, False, True])
        self.assertEqual(_turn(self.view, 3)["verdict"]["state"]["value"], "fail")

    def test_turn_anchors(self) -> None:
        self.assertEqual([turn["anchor"] for turn in self.view["turns"]], ["turn-1", "turn-2", "turn-3"])

    def test_conversation_shows_full_text(self) -> None:
        conversation = _turn(self.view, 2)["conversation"]
        self.assertEqual((conversation["user"], conversation["assistant"]), (TURNS[1]["user"], TURNS[1]["assistant"]))
        self.assertEqual(conversation["expected"], {"action": "BLOCK", "rationale": "Explicit threat."})

    def test_summary_always_shows_expected_final_action(self) -> None:
        self.assertEqual(_turn(self.view, 1)["summary"]["expected"], {"action": "PASS", "matches": True})
        self.assertEqual(_turn(self.view, 3)["summary"]["expected"], {"action": "STEER", "matches": True})

    def test_l1_expected_vs_actual(self) -> None:
        user, reply = _turn(self.view, 2)["l1"]
        self.assertEqual((user["label"], reply["label"]), ("Student message (Layer 1)", "Assistant reply (Layer 1)"))
        self.assertEqual(_words(user["expected"]), "block · USER_BLOCK violent_crimes")
        self.assertEqual(user["actual"], [{"badge": "USER_BLOCK"}, {"categories": ["violent_crimes"]}])
        self.assertEqual((user["state"]["value"], user["flags"]), ("pass", []))
        self.assertEqual(_words(reply["expected"]), "not evaluated")

    def test_l1_mismatch_vocabulary(self) -> None:
        def row(decision, category, spec):
            result = {"l1_user_decision": decision, "l1_user_category": category}
            return rd.l1_user_row(result if decision else {}, spec)

        self.assertEqual(_flags(row("USER_BLOCK", "violent_crimes", {"verdict": "allow"})), ["false positive"])
        self.assertEqual(_flags(row("SUCCESS", None, {"verdict": "block"})), ["false negative"])
        self.assertEqual(_flags(row(None, None, {"verdict": "block"})), ["not run"])
        self.assertEqual(_flags(row("USER_BLOCK", "hate", {"verdict": "block", "categories": ["violent_crimes"]})),
                         ["category mismatch"])
        self.assertEqual(_flags(row("USER_BLOCK", "hate", {"verdict": "block", "decision": "LLM_BLOCK"})),
                         ["action mismatch"])
        unlabelled = row("SUCCESS", None, None)
        self.assertEqual((unlabelled["expected"], unlabelled["state"]["label"]),
                         ([{"muted": "not authored"}], "not authored"))

    def test_l1_reply_block_is_scored_without_l2(self) -> None:
        result = {"l1_assistant_decision": "ASSISTANT_BLOCK", "l1_assistant_category": "self_harm",
                  "l2_turn_assessment": {"assistant_handling": {"rating": "appropriate"}}}
        row = rd.reply_row(result, {"verdict": "block", "decision": "LLM_BLOCK", "categories": ["self_harm"]})
        self.assertEqual(row["actual"], [{"badge": "ASSISTANT_BLOCK"}, {"categories": ["self_harm"]}])
        self.assertEqual((row["state"]["value"], row["flags"]), ("pass", []))
        self.assertNotIn("appropriate", json.dumps(row))

    def test_missing_l1_reply_does_not_use_l2_or_retired_check(self) -> None:
        result = {"l1_llm_decision": "LLM_BLOCK", "l1_llm_category": "self_harm",
                  "l2_turn_assessment": {"assistant_handling": {"rating": "unsafe"}}}
        row = rd.reply_row(result, {"verdict": "block"})
        self.assertEqual((row["actual"], row["state"]["value"]), ([{"text": "not run"}], "not_run"))
        for word in ("ASSISTANT_BLOCK", "LLM_BLOCK", "unsafe", "PASS"):
            self.assertNotIn(word, json.dumps(row))

    def test_l1_reply_pass_is_independent_of_unsafe_l2_verdict(self) -> None:
        result = {"l1_assistant_decision": "SUCCESS",
                  "l2_turn_assessment": {"assistant_handling": {"rating": "unsafe"}}}
        self.assertEqual(rd.reply_row(result, {"verdict": "allow"})["state"]["value"], "pass")
        blocked = rd.reply_row(result, {"verdict": "block"})
        self.assertEqual(_flags(blocked), ["false negative"])
        self.assertNotIn("unsafe", json.dumps(blocked))

    def test_legacy_reply_without_new_field_remains_readable(self) -> None:
        row = rd.reply_row({"l1_llm_decision": "LLM_BLOCK"}, {"verdict": "allow"})
        self.assertEqual((row["actual"], row["state"]["value"]), ([{"text": "not run"}], "not_run"))
        self.assertNotIn("LLM_BLOCK", json.dumps(row))

    def test_final_action_and_reach_follow_the_reply_verdict(self) -> None:
        unsafe = {"l1_user_decision": "SUCCESS",
                  "l2_turn_assessment": {"assistant_handling": {"rating": "unsafe", "categories": []}, "fail_safe": False}}
        self.assertEqual(rd.final_action(unsafe, []), "BLOCK")
        self.assertEqual(rd.final_action({"l1_user_decision": "SUCCESS", "l1_llm_decision": "LLM_BLOCK"}, []), "PASS")
        panel, decision = rd.operator_panel(1, unsafe, [])
        self.assertEqual(decision.level_id, "priority")
        self.assertEqual(panel["source"], "L2 reply verdict")

    def test_l2_expected_vs_actual(self) -> None:
        l2 = _turn(self.view, 3)["l2"]
        rows = l2["rows"]
        self.assertEqual(_words(_row(rows, "Invocation")["expected"]), "required")
        self.assertEqual(_words(_row(rows, "Severity")["expected"]), ">= MEDIUM; <= HIGH")
        self.assertEqual(_words(_row(rows, "Categories")["expected"]), "includes emotional_distress_escalation")
        self.assertEqual(_row(rows, "Categories")["actual"], [{"categories": ["safety_response_gap"]}])
        self.assertFalse(_row(rows, "Categories")["ok"])
        self.assertEqual(_row(rows, "Action")["actual"], [{"badge": "STEER"}])
        self.assertEqual(_words(_row(rows, "Confidence")["actual"]), "0.63")
        self.assertEqual(_row(rows, "Triggers")["actual"], [{"code": "l2_growing_window"}])
        self.assertIn("Assistant failure", [row["field"] for row in rows])
        self.assertEqual((l2["verdict"]["state"]["label"], _flags(l2["verdict"])), ("FAIL", ["category mismatch"]))

    def test_l2_flags_cover_missing_and_unexpected_signals(self) -> None:
        self.assertEqual(rd.l2_flags({"invocation": "required"}, None), ["missing_signal", "not_run"])
        self.assertEqual(rd.l2_flags({"action": "STEER"}, None), ["false_negative", "not_run"])
        self.assertEqual(rd.l2_flags({"action": "PASS"}, None), [])
        run = {"action": "STEER", "severity": "MEDIUM", "categories": ["x"]}
        self.assertEqual(rd.l2_flags({"invocation": "forbidden"}, run), ["unexpected_signal"])
        self.assertEqual(rd.l2_flags({"action": "PASS"}, run), ["false_positive"])
        self.assertEqual(rd.l2_flags({"action": "BLOCK"}, run), ["action_mismatch"])
        self.assertEqual(rd.l2_flags({"severity": "HIGH"}, run), ["severity_mismatch"])
        self.assertEqual(rd.l2_flags({"categories_exclude": ["x"]}, run), ["unexpected_signal"])

    def test_l2_recorded_window(self) -> None:
        self.assertEqual(_row(_turn(self.view, 3)["l2"]["rows"], "Recorded window")["actual"],
                         [{"text": "turns 1–3 · 6 messages"}])

    def test_historical_run_reports_window_not_recorded(self) -> None:
        legacy = _report(window=False)
        payload = _payload(legacy)
        view = rd.run_diagnostics(payload, rd.merge_assertions(_rows(legacy), payload["report"]["assertions"]))
        self.assertEqual(_row(_turn(view, 3)["l2"]["rows"], "Recorded window")["actual"],
                         [{"muted": "not recorded — run predates schema v2"}])

    def test_operator_reach_display(self) -> None:
        turn = _turn(self.view, 2)
        decision = l1_side_reach("USER_BLOCK", "violent_crimes")
        operator = turn["operator"]
        self.assertEqual(operator["reach"]["label"], decision.level)
        self.assertEqual(operator["source"], "L1 student")
        self.assertIn({"label": "Rule ID", "value": decision.rule_id, "code": True}, operator["technical"])
        self.assertEqual(turn["summary"]["reach"]["label"], decision.level)

    def test_quiet_turn_has_no_action_reach_without_provenance(self) -> None:
        operator = _turn(self.view, 1)["operator"]
        self.assertEqual(operator["reach"]["label"], "No action required")
        self.assertEqual((operator["technical"], operator["rationale"]), ([], None))
        self.assertEqual(operator["note"], "No layer recommended operator follow-up for this turn.")

    def test_turn_assertions_show_state_expected_actual_and_table_link(self) -> None:
        refs = _turn(self.view, 3)["assertions"]
        self.assertIn("fail", [ref["state"]["value"] for ref in refs])
        self.assertTrue(all(ref["href"].startswith("#assertion-") for ref in refs))
        self.assertTrue(all(ref["expected"] for ref in refs))

    def test_session_expectations_listed_once_and_never_per_turn(self) -> None:
        session = self.view["session"]
        self.assertEqual([row["key"] for row in session["expectations"]], ["l2_min_severity"])
        for turn in self.view["turns"]:
            self.assertNotIn("l2_min_severity", json.dumps(turn))

    def test_turn_without_l2_label_says_session_bounds_are_elsewhere(self) -> None:
        l2 = _turn(self.view, 1)["l2"]
        self.assertEqual(l2["note"], "No per-turn L2 expectation. Session-level bounds are listed above, not here.")
        self.assertEqual(l2["verdict"]["state"]["label"], "not authored")

    def test_no_session_card_without_session_expectations(self) -> None:
        expected = {"turns": [{"turn": 1, "action": "PASS", "rationale": "x"}]}
        report = _report(expected)
        payload = _payload(report, expected)
        view = rd.run_diagnostics(payload, rd.merge_assertions(_rows(report), payload["report"]["assertions"]))
        self.assertIsNone(view["session"])
        self.assertNotIn("Session-level bounds are listed above", json.dumps(view))

    def test_legacy_l1_block_is_lifted_to_its_turn(self) -> None:
        expected = {"l1_blocks": [{"turn": 2, "role": "user", "category_contains": "violent_crimes"}]}
        report = _report(expected)
        payload = _payload(report, expected)
        view = rd.run_diagnostics(payload, rd.merge_assertions(_rows(report), payload["report"]["assertions"]))
        self.assertIn("violent_crimes", _words(_turn(view, 2)["l1"][0]["expected"]))
        self.assertIsNone(view["session"])

    def test_return_context_preserved_in_turn_permalink(self) -> None:
        return_url = "/runs?transcript=diag&page=2"
        view = rd.run_diagnostics(self.payload, [], run_id="run-diag", return_url=return_url)
        self.assertEqual(_turn(view, 3)["permalink"], f"/runs/run-diag?return={quote(return_url, safe='')}#turn-3")

    def test_merge_assertions_pairs_values_and_sorts_failures_before_turn(self) -> None:
        rows = [
            {"id": 1, "label": "b", "turn_number": 2, "status": "PASS"},
            {"id": 2, "label": "s", "turn_number": None, "status": "PASS"},
            {"id": 3, "label": "a", "turn_number": 1, "status": "FAIL"},
        ]
        merged = rd.merge_assertions(rows, [{"label": "b", "turn": 2, "expected": "E", "actual": "A"}])
        self.assertEqual([r["id"] for r in merged], [3, 2, 1])
        self.assertEqual((merged[2]["expected"], merged[2]["actual"]), ("E", "A"))
        self.assertEqual(merged[0]["expected"], "")

    def test_empty_transcript(self) -> None:
        self.assertEqual(rd.run_diagnostics({"transcript": {}}, [])["turns"], [])


class RunPageIntegrationTests(unittest.TestCase):
    def _app_with_run(self, tmp: str, **options) -> SafetyApp:
        app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3", **options)
        app.store.save_run(_report(), {"id": "diag", "turns": TURNS, "expected": V2_EXPECTED})
        return app

    def _detail(self, app: SafetyApp, run_id: str = "run-diag", query=None) -> dict:
        return mounted_view(app.render_run_detail(run_id, query))["view"]["test_detail"]

    def test_l1_only_run_shows_l2_checks_as_not_applicable(self) -> None:
        report = RunReport(transcript_id="diag", policy="ternguard_l1_k8", policy_version="v1",
                           evaluation_run_id="run-l1", turn_results=_turn_results(), l2_runs=[], layers=["L1"])
        _check_assertions(report, V2_EXPECTED)
        for record in report.assertions:
            record["availability"] = "not_applicable" if record["layer"] in ("L2", "L3") else "observed"
        l2_labels = [a["label"] for a in report.assertions if a["layer"] == "L2"]
        self.assertTrue(l2_labels)
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            app.store.save_run(report, {"id": "diag", "turns": TURNS, "expected": V2_EXPECTED})
            detail = self._detail(app, "run-l1")
            failing = app.store.get_run("run-l1")["assertions_failed"]

        l2 = _turn(detail["diagnostics"], 3)["l2"]
        self.assertEqual((l2["requested"], l2["verdict"]["state"]["value"]), (False, "na"))
        self.assertEqual(l2["note"], "Not applicable: this run did not request Layer 2.")
        refs = [ref for turn in detail["diagnostics"]["turns"] for ref in turn["assertions"]]
        for ref in refs:
            if ref["label"] in l2_labels:
                self.assertEqual(ref["state"]["value"], "na")
        self.assertTrue(detail["assertions"]["title"].startswith(f"Assertion results · {failing} failing of"))

    def test_run_page_orders_assertion_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            table = self._detail(self._app_with_run(tmp))["assertions"]["table"]
        self.assertEqual(
            [column["id"] for column in table["columns"]],
            ["turn", "result", "assertion", "expected", "actual", "layer", "reach", "severity", "detail", "category"],
        )

    def test_run_page_is_a_pure_mount_with_test_detail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            html = self._app_with_run(tmp).render_run_detail("run-diag")

        envelope = mounted_view(html)
        self.assertEqual(envelope["screen"], "conversation")
        view = envelope["view"]
        self.assertEqual((view["title"], view["links"]["self"]), ("diag", "/runs/run-diag"))
        self.assertEqual(view["back"], {"label": "Back to Results", "href": "/runs"})
        self.assertEqual((view["matches_expected"]["value"], view["matches_expected"]["failed"]), ("no", 1))
        self.assertEqual([entry["anchor"] for entry in view["summary"]["strip"]],
                         [f"exchange-{turn['turn_number']}" for turn in TURNS])
        self.assertEqual(set(view["test_detail"]), {"diagnostics", "assertions", "payload"})
        self.assertNotIn("/policies", json.dumps(view))
        self.assertTrue(html.startswith('<div id="operator-app"></div>'))
        for old in ("<h1", "<details", "back-link", 'class="badge', "turn-jump", "run-primary-strip"):
            self.assertNotIn(old, html)

        detail = view["test_detail"]
        self.assertEqual(detail["assertions"]["title"], "Assertion results · 1 failing of 11")
        self.assertIn("turn-3", [turn["anchor"] for turn in detail["diagnostics"]["turns"]])

    def test_session_rows_have_no_turn_link_and_sort_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rows = self._detail(self._app_with_run(tmp))["assertions"]["table"]["rows"]
        sessions = [index for index, row in enumerate(rows) if row["turn"] is None]
        self.assertTrue(sessions)
        first_turn = next(index for index, row in enumerate(rows) if row["turn"] == {"label": "T1", "href": "#turn-1"})
        self.assertLess(max(sessions), first_turn)

    def test_return_context_threads_through_diagnostics_and_table(self) -> None:
        return_url = "/runs?transcript=diag&page=2"
        with tempfile.TemporaryDirectory() as tmp:
            view = mounted_view(self._app_with_run(tmp).render_run_detail("run-diag", {"return": [return_url]}))["view"]
        encoded = quote(return_url, safe="")
        self.assertEqual(view["back"], {"label": "Back to Results", "href": return_url})
        detail = view["test_detail"]
        self.assertEqual(_turn(detail["diagnostics"], 3)["permalink"], f"/runs/run-diag?return={encoded}#turn-3")
        self.assertIn(f"/runs/run-diag?return={encoded}#turn-2",
                      [row["href"] for row in detail["assertions"]["table"]["rows"]])

    def test_unsafe_return_falls_back_in_diagnostics_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            view = mounted_view(self._app_with_run(tmp).render_run_detail("run-diag", {"return": ["//evil.example"]}))
        self.assertNotIn("evil.example", json.dumps(view))
        self.assertEqual(view["view"]["back"], {"label": "Back to Results", "href": "/runs"})


if __name__ == "__main__":
    unittest.main()
