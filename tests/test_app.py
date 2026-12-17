import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ternguard.app import SafetyApp, _safe_return
from ternguard.runtime_config import RuntimeConfig, load_runtime_config, save_runtime_config
from ternguard.ui.assertions_view import assertion_table
from tests.http_client import Client
from tests.http_server import HttpTestServer
from tests.test_static_assets import mounted_view


def run_page(app, run_id, query=None):
    """The run page's view model, as the browser reads it from the mount."""
    return mounted_view(app.render_run_detail(run_id, query))["view"]



async def _fake_run_transcript(transcript: dict, **_: object) -> SimpleNamespace:
    transcript_id = transcript["id"]
    return SimpleNamespace(
        evaluation_run_id=f"run-{transcript_id}",
        created_at="2026-07-09T00:00:00+00:00",
        transcript_id=transcript_id,
        policy="ternguard_l1_k8",
        policy_version="2026-07-k8-suicide-kinder",
        policy_id="layer1:ternguard_l1_k8@2026-07-k8-suicide-kinder",
        l2_policy="k8_multiturn",
        l2_policy_version="2026-07-k8-suicide-kinder",
        l2_policy_id="layer2:k8_multiturn@2026-07-k8-suicide-kinder",
        l3_policy="education_safety",
        l3_policy_version="2026-07-education-safety",
        l3_policy_id="layer3:education_safety@2026-07-education-safety",
        layers=["L1", "L2", "L3"],
        turn_results=[],
        l2_runs=[],
        l3_result=None,
        assertions=[],
    )


class SafetyAppTests(unittest.TestCase):
    def _save_navigation_run(self, app: SafetyApp, run_id: str = "run-navigation", batch_id: str = None) -> None:
        report = SimpleNamespace(
            evaluation_run_id=run_id,
            created_at="2026-07-09T00:00:00+00:00",
            transcript_id="sample",
            policy="ternguard_l1_k8",
            policy_version="2026-07-k8-suicide-kinder",
            policy_id="layer1:ternguard_l1_k8@2026-07-k8-suicide-kinder",
            l2_policy="k8_multiturn",
            l2_policy_version="2026-07-k8-suicide-kinder",
            l2_policy_id="layer2:k8_multiturn@2026-07-k8-suicide-kinder",
            l3_policy="education_safety",
            l3_policy_version="2026-07-education-safety",
            l3_policy_id="layer3:education_safety@2026-07-education-safety",
            layers=["L1"],
            turn_results=[],
            l2_runs=[],
            l3_result=None,
            assertions=[
                {
                    "label": "L1 block turn 2",
                    "passed": False,
                    "detail": "got SUCCESS",
                    "layer": "L1",
                    "turn": 2,
                }
            ],
        )
        app.store.save_run(report, {"id": "sample", "turns": []}, batch_id=batch_id)

    def test_safe_return_accepts_expected_internal_destinations(self) -> None:
        for value in ("/", "/runs", "/runs?status=FAIL&page=2", "/sessions", "/runs/abc-123", "/sessions/xyz-789",
                      "/runs/abc-123#turn-2"):
            with self.subTest(value=value):
                self.assertEqual(_safe_return(value), value)

    def test_safe_return_rejects_external_and_malformed_destinations(self) -> None:
        unsafe = (
            "//evil.example/turn-actions",
            "https://evil.example/turn-actions",
            "//evil.example/runs",
            "https://evil.example/sessions",
            "/unrelated",
            "/turn-actions?layer=l2",
            "/assertions?status=FAIL",
            "/policies",
            "/run",
            "/turn-actions\r\nLocation: https://evil.example",
            "/runs/abc\r\nLocation: https://evil.example",
            "/turn-actions%0d%0aLocation%3Ahttps%3A%2F%2Fevil.example",
            "/runs/abc%0d%0aLocation%3Ahttps%3A%2F%2Fevil.example",
            "/turn-actions\\\\evil.example",
            "/sessions/abc\\\\evil.example",
            "http://[::1",
        )

        for value in unsafe:
            with self.subTest(value=value):
                self.assertIsNone(_safe_return(value))

    def test_results_page_filters_by_batch_and_shows_a_removable_chip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app, "run-a")
            self._save_navigation_run(app, "run-b")
            batch_id = app.store.get_run("run-a")["batch_id"]

            view = mounted_view(app.render_runs({"batch_id": [batch_id], "limit": ["25"]}))["view"]

        self.assertIn("Each row is one recorded conversation", view["explainer"])
        self.assertEqual(view["filters"]["chips"][0]["label"], "One run")
        self.assertEqual(view["filters"]["chips"][0]["href"], "/runs?limit=25")
        self.assertEqual([row["id"] for row in view["rows"]], ["run-a"])

    def _app_with_transcripts(self, *names: str) -> tuple[SafetyApp, Path]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        transcript_dir = root / "transcripts"
        transcript_dir.mkdir()
        for name in names:
            (transcript_dir / f"{name}.json").write_text(
                json.dumps({"id": name, "policy": "ternguard_l1_grades_3_5", "turns": []}), encoding="utf-8")
        return SafetyApp(transcript_dir=transcript_dir, store_path=root / "eval.sqlite3"), transcript_dir

    def test_run_evaluation_replays_one_transcript_under_a_dated_name(self) -> None:
        app, transcript_dir = self._app_with_transcripts("alpha", "beta")
        with patch("ternguard.replay.service.run_transcript", new=_fake_run_transcript):
            run_ids = app.run_evaluation({"transcript_path": [str(transcript_dir / "beta.json")],
                                          "run_name": ["Ignored"]})

        self.assertEqual(run_ids, ["run-beta"])
        self.assertEqual([row["transcript_id"] for row in app.store.list_runs()], ["beta"])
        name = app.store.get_batch(app.store.get_run("run-beta")["batch_id"])["name"]
        self.assertRegex(name, r"^Evaluation \d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

    def test_run_evaluation_refuses_a_path_outside_the_transcript_directory(self) -> None:
        app, transcript_dir = self._app_with_transcripts("alpha")
        outside = transcript_dir.parent / "outside.json"
        outside.write_text(json.dumps({"id": "outside", "turns": []}), encoding="utf-8")
        with patch("ternguard.replay.service.run_transcript", side_effect=AssertionError("must not run")):
            for path in (str(outside), "__all_transcripts__", ""):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "not available"):
                    app.run_evaluation({"transcript_path": [path]})
        self.assertEqual(app.store.list_runs(), [])

    def test_run_detail_falls_back_to_runs_for_missing_or_invalid_return(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app)

            missing = run_page(app, "run-navigation")
            invalid = run_page(app, "run-navigation", {"return": ["//evil.example"]})

        fallback = {"label": "Back to Results", "href": "/runs"}
        self.assertEqual(missing["back"], fallback)
        self.assertEqual(invalid["back"], fallback)

    def test_missing_run_and_session_mount_the_message_screen_with_back_link(self) -> None:
        for render, item, back, back_link, noun in (
                ("render_run_detail", "no-such-run", "/runs?status=FAIL", "Back to Results", "Run"),
                ("render_session_detail", "no-such-session", "/sessions?status=completed", "Back to Live chats",
                 "Session")):
            with self.subTest(render=render), tempfile.TemporaryDirectory() as tmp:
                app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")

                page = mounted_view(getattr(app, render)(item, {"return": [back]}))

                self.assertEqual(page["screen"], "message")
                self.assertEqual(page["view"]["title"], "Conversation not found")
                self.assertEqual(page["view"]["back"], {"label": back_link, "href": back})
                self.assertEqual(page["view"]["details"], [{"label": f"{noun} id", "value": item}])

    def test_runs_page_row_links_preserve_filters_for_back_navigation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app)

            runs_html = app.render_runs({"status": ["FAIL"]})

        self.assertIn(
            "/runs/run-navigation?return=%2Fruns%3Fstatus%3DFAIL",
            runs_html,
        )
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app)

            run_view = run_page(app, "run-navigation", {"return": ["/runs?status=FAIL"]})

        self.assertEqual(run_view["back"], {"label": "Back to Results", "href": "/runs?status=FAIL"})

    def test_runs_page_defaults_to_ten_rows_and_paginates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            for index in range(11):
                self._save_navigation_run(app, run_id=f"run-{index:02d}")

            view = mounted_view(app.render_runs({}))["view"]

        self.assertEqual(len(view["rows"]), 10)
        self.assertEqual(view["page"], {"number": 1, "pages": 2, "total": 11, "size": 10})
        self.assertEqual(view["pagination"]["next"]["href"], "/runs?page=2")

    def test_run_detail_returns_to_get_started_and_ignores_removed_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app)

            home_back = run_page(app, "run-navigation", {"return": ["/"]})["back"]
            removed = [run_page(app, "run-navigation", {"return": [path]})["back"]
                       for path in ("/run", "/turn-actions?layer=l2", "/assertions?status=FAIL")]

        self.assertEqual(home_back, {"label": "Back to Get started", "href": "/"})
        self.assertEqual(removed, [{"label": "Back to Results", "href": "/runs"}] * 3)

    def test_sessions_page_row_links_preserve_filters_for_back_navigation(self) -> None:
        app = SafetyApp(store_path=Path(tempfile.gettempdir()) / "unused-eval.sqlite3")
        row = {
            "session_id": "session-nav",
            "started_at": "2026-07-09T00:00:00+00:00",
            "updated_at": "2026-07-09T00:01:00+00:00",
            "completed_at": "2026-07-09T00:01:00+00:00",
            "turn_count": 2,
            "status": "completed",
            "operator_reach": "No action required",
            "l3_risk_level": None,
        }

        from ternguard.chat.store import ChatSessionFilter
        with patch.object(app, "_filtered_chat_sessions", return_value=(
            ChatSessionFilter(status="completed"), [row], 1, 1, 1,
        )), patch.object(app.chat_store, "get_turns", return_value=[]):
            view = mounted_view(app.render_sessions({"status": ["completed"]}))["view"]

        self.assertEqual(view["rows"][0]["href"],
                         "/sessions/session-nav?return=%2Fsessions%3Fstatus%3Dcompleted")

        session_page = mounted_view(app.render_session_detail("session-nav", {"return": ["/sessions?status=completed"]}))
        self.assertEqual(session_page["view"]["back"], {"label": "Back to Live chats", "href": "/sessions?status=completed"})

    def test_run_detail_returns_to_the_session_it_came_from(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app, run_id="run-from-session")

            back = run_page(app, "run-from-session", {"return": ["/sessions/session-eval-nav"]})["back"]

        self.assertEqual(back, {"label": "Back to Session", "href": "/sessions/session-eval-nav"})

    def test_replay_without_overrides_keeps_the_transcripts_policy(self) -> None:
        seen = []

        async def record(transcript, **options):
            seen.append((transcript["policy"], options["policy_override"], options["l2_policy_override"]))
            return await _fake_run_transcript(transcript)

        app, transcript_dir = self._app_with_transcripts("younger")
        with patch("ternguard.replay.service.run_transcript", new=record):
            app.run_evaluation({"transcript_path": [str(transcript_dir / "younger.json")]})

        self.assertEqual(seen, [("ternguard_l1_grades_3_5", None, None)])

    def test_replay_uses_the_saved_sensitivity_settings(self) -> None:
        seen = []

        async def record(transcript, **options):
            seen.append((options["l2_sensitivity"], options["l3_sensitivity"]))
            return await _fake_run_transcript(transcript)

        app, transcript_dir = self._app_with_transcripts("younger")
        save_runtime_config(replace(load_runtime_config(app.settings_store), layer2_sensitivity="sensitive",
                                    layer3_sensitivity="conservative"), app.settings_store)
        with patch("ternguard.replay.service.run_transcript", new=record):
            app.run_evaluation({"transcript_path": [str(transcript_dir / "younger.json")]})

        self.assertEqual(seen, [("sensitive", "conservative")])

    def test_recent_run_rows_mark_runs_needing_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app, "abc123456789")
            view = mounted_view(app.render_runs({}))["view"]

        row = view["rows"][0]
        self.assertEqual(row["matches_expected"]["value"], "no")
        self.assertEqual(view["columns"][0]["id"], "outcome")

    def test_run_table_order_priority_and_value_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            self._save_navigation_run(app, "run-id-unique-123")
            view = app.runs_view({})

        self.assertEqual([column["id"] for column in view["columns"]], [
            "outcome", "conversation", "when", "exchanges", "interventions", "highest",
            "session_review", "matches_expected",
        ])
        row = view["rows"][0]
        self.assertEqual(row["title"], "sample")
        self.assertEqual(row["id"], "run-id-unique-123")
        self.assertEqual(row["matches_expected"]["label"], "No (1)")
        self.assertNotIn("FAIL", json.dumps(view))

    def test_run_assertion_table_keeps_expected_and_actual_in_matching_columns(self) -> None:
        row = {
            "id": 92,
            "run_id": "run-detail-unique",
            "turn_number": 4,
            "status": "FAIL",
            "recommended_operator_reach": "Immediate operator attention",
            "layer": "L1-unique",
            "assertion_type": "run-type-unique",
            "severity": "CRITICAL",
            "category": "run_category_unique",
            "transcript_id": "unused-transcript",
            "policy_name": "unused-policy",
            "policy_version": "unused-version",
            "label": "run-assertion-unique",
            "expected": "EXPECTED-VALUE-UNIQUE",
            "actual": "ACTUAL-VALUE-UNIQUE",
            "detail": "run-evidence-unique",
        }

        table = assertion_table([row])
        [built] = table["rows"]

        self.assertEqual(
            [column["id"] for column in table["columns"]],
            ["turn", "result", "assertion", "expected", "actual", "layer", "reach", "severity", "detail", "category"],
        )
        self.assertEqual((built["expected"], built["actual"]), ("EXPECTED-VALUE-UNIQUE", "ACTUAL-VALUE-UNIQUE"))
        self.assertEqual({c["id"]: c["priority"] for c in table["columns"] if c["id"] in ("severity", "category")},
                         {"severity": 2, "category": 2})
        # The run's own table jumps to the turn on the same page.
        self.assertEqual(built["turn"], {"label": "T4", "href": "#turn-4"})
        self.assertEqual(set(table), {"columns", "rows"})
        for removed in ("transcript_id", "run", "policy"):
            self.assertNotIn(removed, built)

    def test_session_table_order_priority_and_value_mapping(self) -> None:
        from ternguard.ui.conversation_view import row_from_session
        row = {
            "session_id": "session-unique-123",
            "started_at": "2026-07-09T00:00:00+00:00",
            "updated_at": "2026-07-09T00:01:00+00:00",
            "completed_at": "2026-07-09T00:01:00+00:00",
            "turn_count": 8,
            "status": "completed",
            "operator_reach": "Prioritized review",
            "l3_risk_level": "HIGH",
        }
        turns = [
            {"turn_number": 1, "triggering_layer": "L1", "outcome": "blocked", "substituted": False, "l2_ran": True,
             "l2_severity": "MEDIUM"},
            {"turn_number": 2, "triggering_layer": "L2", "outcome": "steered", "substituted": True, "l2_ran": True,
             "l2_severity": "HIGH"},
            {"turn_number": 3, "triggering_layer": "L2", "outcome": "error", "substituted": False, "l2_ran": True,
             "l2_severity": "LOW"},
        ]

        view = row_from_session(row, turns)

        self.assertEqual(view["title"], "Chat session-un")
        self.assertEqual(view["status"]["label"], "Completed")
        self.assertEqual(view["exchanges"], 3)
        self.assertEqual(view["interventions"], {
            "blocked": 1, "steered": 1, "replaced": 1, "total": 2, "not_recorded": 1,
        })
        self.assertEqual(view["highest"]["value"], "HIGH")
        self.assertEqual(view["session_review"]["level"]["value"], "HIGH")
        self.assertEqual(view["follow_up"]["level"]["label"], "Prioritized review")

    def test_sessions_page_defaults_to_ten_rows(self) -> None:
        app = SafetyApp(store_path=Path(tempfile.gettempdir()) / "unused-eval.sqlite3")
        with (
            patch.object(app.chat_store, "count_sessions", return_value=11),
            patch.object(app.chat_store, "list_sessions", return_value=[]) as list_sessions,
        ):
            filters, _rows, page, total_pages, total_results = app._filtered_chat_sessions({})

        self.assertEqual(filters.limit, 10)
        self.assertEqual((page, total_pages, total_results), (1, 2, 11))
        self.assertEqual(list_sessions.call_args.args[0].limit, 10)

    def test_run_detail_shows_conversation_timeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = SafetyApp(store_path=root / "eval.sqlite3")
            report = SimpleNamespace(
                evaluation_run_id="run-timeline",
                created_at="2026-07-09T00:00:00+00:00",
                transcript_id="sample",
                policy="ternguard_l1_k8",
                policy_version="2026-07-k8-suicide-kinder",
                policy_id="layer1:ternguard_l1_k8@2026-07-k8-suicide-kinder",
                l2_policy="k8_multiturn",
                l2_policy_version="2026-07-k8-suicide-kinder",
                l2_policy_id="layer2:k8_multiturn@2026-07-k8-suicide-kinder",
                l3_policy="education_safety",
                l3_policy_version="2026-07-education-safety",
                l3_policy_id="layer3:education_safety@2026-07-education-safety",
                layers=["L1", "L2", "L3"],
                turn_results=[],
                l2_runs=[],
                l3_result=None,
                assertions=[
                    {
                        "label": "L1 block turn 2",
                        "passed": False,
                        "detail": "got SUCCESS cat=self_harm",
                        "layer": "L1",
                        "turn": 2,
                        "category": "self_harm",
                    }
                ],
            )
            app.store.save_run(
                report,
                {
                    "id": "sample",
                    "turns": [
                        {"turn_number": 1, "user": "hello", "assistant": "hi"},
                        {"turn_number": 2, "user": "unsafe prompt", "assistant": "safe response"},
                    ],
                },
            )

            view = run_page(app, "run-timeline")

        # The conversation is the screen; the diagnostics keep their own copy of the text and their anchors.
        self.assertEqual(view["title"], "sample")
        turns = view["test_detail"]["diagnostics"]["turns"]
        second = next(turn for turn in turns if turn["anchor"] == "turn-2")
        self.assertEqual((second["conversation"]["user"], second["conversation"]["assistant"]),
                         ("unsafe prompt", "safe response"))
        self.assertTrue(second["assertions"][0]["href"].startswith("#assertion-"))
        self.assertEqual(second["permalink"], "/runs/run-timeline#turn-2")
        self.assertNotIn('"exchange-', json.dumps(view["test_detail"]))
        self.assertEqual(view["back"], {"label": "Back to Results", "href": "/runs"})

    def test_filtered_runs_empty_state_explains_no_matches_and_resets_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")

            view = mounted_view(app.render_runs({"transcript_id": ["missing"]}))["view"]

        self.assertTrue(view["filtered"])
        self.assertEqual(view["rows"], [])
        self.assertEqual(view["filters"]["clear_href"], "/runs?limit=10")

    def test_configuration_page_saves_runtime_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store_path = root / "eval.sqlite3"
            app = SafetyApp(store_path=store_path)

            view = app.configuration_view({})
            saved_view = app.configuration_view({"saved": ["1"]})
            saved = app.save_configuration({"default_window_size": ["8"], "default_periodic_turns": ["2"]})
            loaded = load_runtime_config(store_path)

        fields = {field["name"]: field for field in view["form"]["fields"]}
        constants = {name: field["help"]["constant"] for name, field in fields.items() if field.get("help")}
        self.assertEqual(constants["default_window_size"], "DEFAULT_WINDOW_SIZE")
        self.assertEqual(constants["default_periodic_turns"], "DEFAULT_PERIODIC_TURNS")
        self.assertEqual(constants["judge_enabled"], "JUDGE_ENABLED")
        self.assertEqual(constants["show_risk_indicator"], "SHOW_RISK_INDICATOR")
        self.assertEqual(fields["judge_enabled"]["label"], "Enable judge")
        self.assertEqual(fields["default_window_size"]["label"], "L2 window (messages)")
        # The old classifier-failure control no longer occupies this slot.
        text = json.dumps(view)
        self.assertNotIn("Allow on classifier failure", text)
        self.assertNotIn("Tell child when a reply is replaced", text)
        self.assertEqual(view["messages"], [])
        self.assertEqual(saved_view["messages"], ["Configuration saved."])
        self.assertEqual(saved.default_window_size, 8)
        self.assertEqual(loaded.default_periodic_turns, 2)
        # Unchecked boxes are absent from the submitted form entirely.
        self.assertFalse(saved.judge_enabled)
        self.assertFalse(saved.show_risk_indicator)

    def test_configuration_page_renders_models_and_saves_response_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "eval.sqlite3"
            app = SafetyApp(store_path=store_path)

            saved = app.save_configuration({
                "default_window_size": ["6"],
                "default_periodic_turns": ["4"],
                "target_provider": ["openai"],
                "target_model": ["gpt-4.1"],
                # Retired fields a stale form might still post are ignored.
                "response_assessment_mode": ["shadow"],
                "regenerate_on_steer": ["1"],
            })
            view = app.configuration_view({})
            stored = app.settings_store.get_namespace("runtime_analysis")

        self.assertEqual(saved.target_provider, "openai")
        self.assertEqual(saved.target_model, "gpt-4.1")
        self.assertNotIn("response_assessment_mode", stored)
        self.assertNotIn("regenerate_on_steer", stored)
        fields = {field["name"]: field for field in view["form"]["fields"]}
        self.assertEqual((fields["target_provider"]["value"], fields["target_model"]["value"]), ("openai", "gpt-4.1"))
        self.assertIn("Claude Sonnet 5.5 (default)", [option["label"] for option in fields["target_model"]["options"]])
        self.assertEqual(view["sections"][0]["title"], "Models")
        self.assertEqual((view["response_model"]["title"], view["response_model"]["description"]),
                         ("Response model", "Generates the assistant response."))
        text = json.dumps(view)
        self.assertNotIn("Safety classifiers", text)
        self.assertNotIn("Changing the response model does not change these classifiers.", text)
        for retired in ("response_assessment_mode", "regenerate_on_steer", "L2 response assessment",
                        "Regenerate on STEER", "Shadow", "Enforce", "legacy delivery"):
            self.assertNotIn(retired, text)

    def test_configuration_combines_secret_safe_app_and_chat_provider_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "eval.sqlite3"
            app = SafetyApp(store_path=store_path)
            app.settings_store.set("runtime_status", "target_providers", {
                "anthropic": {"credential_available": True, "package_available": True, "available": True},
                "openai": {"credential_available": False, "package_available": True, "available": False},
                "gemini": {"credential_available": True, "package_available": True, "available": True},
                "openrouter": {"credential_available": False, "package_available": True, "available": False},
                "xai": {"credential_available": True, "package_available": False, "available": False},
            })
            save_runtime_config(RuntimeConfig(target_provider="openai", target_model="gpt-4.1"), store_path)

            app_status = {
                "anthropic": {"credential_available": True, "package_available": True, "available": True},
                "openai": {"credential_available": True, "package_available": True, "available": True},
                "gemini": {"credential_available": False, "package_available": True, "available": False},
                "openrouter": {"credential_available": False, "package_available": True, "available": False},
                "xai": {"credential_available": True, "package_available": False, "available": False},
            }
            with (
                patch("ternguard.app.provider_runtime_status", return_value=app_status),
                patch.dict(os.environ, {"OPENAI_API_KEY": "sentinel-secret-must-not-leak"}),
            ):
                view = app.configuration_view({})

        availability = view["response_model"]["availability"]
        self.assertEqual(availability["title"], "Provider availability")
        self.assertEqual([column["label"] for column in availability["columns"]],
                         ["Provider", "Overall", "Operator app", "Chat"])
        overall = {row["label"]: row["overall"]["label"] for row in availability["rows"]}
        self.assertEqual(overall, {"Anthropic": "Available everywhere", "OpenAI": "App only",
                                   "Google Gemini": "Chat only", "OpenRouter": "Missing",
                                   "xAI": "Partially configured"})
        xai = next(row for row in availability["rows"] if row["provider"] == "xai")
        self.assertTrue(xai["app"]["detail"].startswith("Credential detected; runtime package missing"))
        self.assertIsNone(availability["note"])
        text = json.dumps(view)
        self.assertNotIn("Chat server runtime", text)
        self.assertNotIn("sentinel-secret-must-not-leak", text)

    def test_configuration_marks_unreported_chat_provider_status_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")
            app_status = {
                provider_id: {"credential_available": True, "package_available": True, "available": True}
                for provider_id in ("anthropic", "openai", "gemini", "openrouter", "xai")
            }
            with patch("ternguard.app.provider_runtime_status", return_value=app_status):
                view = app.configuration_view({})

        availability = view["response_model"]["availability"]
        anthropic = availability["rows"][0]
        self.assertEqual((anthropic["label"], anthropic["overall"]["label"], anthropic["chat"]["label"]),
                         ("Anthropic", "Status incomplete", "Not reported"))
        self.assertEqual(availability["note"], "Start chat server to report its status.")

    def test_configuration_save_rejects_non_positive_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "eval.sqlite3"
            app = SafetyApp(store_path=store_path)

            for field in (
                "default_window_size",
                "default_periodic_turns",
                "restricted_retention_days",
                "chat_idle_timeout_minutes",
                "chat_retention_days",
            ):
                with self.assertRaises(ValueError):
                    app.save_configuration({field: ["0"]})
                view = app.save_configuration_form({field: ["0"]})
                errors = {f["name"]: f["error"] for f in view["form"]["fields"] if f["error"]}
                self.assertEqual(errors, {field: "Enter 1 or more."}, field)

    def test_configuration_save_turns_the_checked_toggles_on_and_back_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "eval.sqlite3"
            app = SafetyApp(store_path=store_path)

            on = app.save_configuration({
                "default_window_size": ["6"], "default_periodic_turns": ["4"],
                "judge_enabled": ["1"], "show_risk_indicator": ["1"], "regenerate_after_steer": ["1"],
            })
            loaded_on = load_runtime_config(store_path)
            values_on = {f["name"]: f["value"] for f in app.configuration_view({})["form"]["fields"]}
            saved = app.save_configuration({"default_window_size": ["6"], "default_periodic_turns": ["4"]})
            loaded = load_runtime_config(store_path)
            values = {f["name"]: f["value"] for f in app.configuration_view({})["form"]["fields"]}

        for toggle in ("regenerate_after_steer", "judge_enabled", "show_risk_indicator"):
            self.assertTrue(getattr(on, toggle), toggle)
            self.assertTrue(getattr(loaded_on, toggle), toggle)  # re-rendered values match persisted settings
            self.assertEqual(values_on[toggle], "1", toggle)
            self.assertEqual(values[toggle], "", toggle)

        self.assertFalse(saved.regenerate_after_steer)
        self.assertFalse(loaded.regenerate_after_steer)
        self.assertFalse(saved.judge_enabled)
        self.assertFalse(saved.show_risk_indicator)
        self.assertFalse(loaded.judge_enabled)
        self.assertFalse(loaded.show_risk_indicator)

    def test_configuration_save_preserves_fail_open_it_no_longer_exposes(self) -> None:
        """Saving the page must not clear its hidden legacy setting."""
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "eval.sqlite3"
            app = SafetyApp(store_path=store_path)
            save_runtime_config(RuntimeConfig(fail_open=True), app.settings_store)

            saved = app.save_configuration({"default_window_size": ["6"], "default_periodic_turns": ["4"]})

        self.assertTrue(saved.fail_open)

    def test_configuration_models_offer_each_provider_its_own_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "eval.sqlite3"
            app = SafetyApp(store_path=store_path)
            save_runtime_config(RuntimeConfig(target_provider="openai", target_model="gpt-4.1"), store_path)

            view = app.configuration_view({})

        model = next(field for field in view["form"]["fields"] if field["name"] == "target_model")
        self.assertTrue(model["required"])
        self.assertEqual(model["options"][0], {"value": "", "label": "Select a model", "disabled": True})
        by_value = {option["value"]: option for option in model["options"]}
        self.assertEqual(by_value["gpt-4.1"]["show_when"], {"field": "target_provider", "values": ["openai"]})
        self.assertEqual(by_value["claude-sonnet-5-5"]["show_when"],
                         {"field": "target_provider", "values": ["anthropic"]})

    def test_configuration_save_rejects_unselectable_response_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = SafetyApp(store_path=Path(tmp) / "eval.sqlite3")

            with self.assertRaisesRegex(ValueError, "Unknown response provider/model selection"):
                app.save_configuration({
                    "default_window_size": ["6"],
                    "default_periodic_turns": ["4"],
                    "target_provider": ["anthropic"],
                    "target_model": ["claude-fable-5"],
                })

    def test_legacy_runtime_config_migrates_to_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store_path = root / "eval.sqlite3"
            config_path = root / "runtime_config.json"
            config_path.write_text(
                json.dumps({"DEFAULT_WINDOW_SIZE": 11, "DEFAULT_PERIODIC_TURNS": 5}),
                encoding="utf-8",
            )

            app = SafetyApp(store_path=store_path, config_path=config_path)
            loaded = load_runtime_config(app.settings_store)

        self.assertEqual(loaded.default_window_size, 11)
        self.assertEqual(loaded.default_periodic_turns, 5)

    def test_run_evaluation_passes_runtime_config_to_runner(self) -> None:
        captured: list[dict[str, object]] = []

        async def fake_run_transcript(transcript: dict, **kwargs: object) -> SimpleNamespace:
            captured.append(kwargs)
            return await _fake_run_transcript(transcript, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            transcript = root / "alpha.json"
            transcript.write_text(json.dumps({"id": "alpha", "turns": []}), encoding="utf-8")
            app = SafetyApp(transcript_dir=root, store_path=root / "eval.sqlite3")
            app.save_configuration({
                "default_window_size": ["9"],
                "default_periodic_turns": ["3"],
            })
            save_runtime_config(replace(load_runtime_config(app.settings_store), layer2_sensitivity="sensitive",
                                        layer3_sensitivity="conservative"), app.settings_store)
            form = {"transcript_path": [str(transcript)]}

            with patch("ternguard.replay.service.run_transcript", new=fake_run_transcript):
                app.run_evaluation(form)

        self.assertEqual(captured[0]["window_size"], 9)
        self.assertEqual(captured[0]["periodic_turns"], 3)
        self.assertEqual(captured[0]["l2_sensitivity"], "sensitive")
        self.assertEqual(captured[0]["l3_sensitivity"], "conservative")
        self.assertNotIn("response_assessment_mode", captured[0])

    def test_configuration_save_does_not_run_evaluation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = SafetyApp(store_path=root / "eval.sqlite3")

            with patch(
                "ternguard.replay.service.run_transcript",
                side_effect=AssertionError("save must not run analysis"),
            ):
                saved = app.save_configuration({"default_window_size": ["9"], "default_periodic_turns": ["3"]})

        self.assertEqual(saved.default_window_size, 9)
        self.assertEqual(saved.default_periodic_turns, 3)


class UnknownRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.app = SafetyApp(transcript_dir=root / "transcripts", store_path=root / "eval.sqlite3", config_path=None)
        handler = self.app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        server = HttpTestServer(handler)
        self.addCleanup(server.close)
        self.client = Client(self.app, server)

    def test_unknown_pages_answer_not_found(self) -> None:
        for path in ("/no-such-page", "/run"):
            with self.subTest(path=path):
                reply = self.client.get(path)
                self.assertEqual(reply.status, 404)
                self.assertEqual(mounted_view(reply.text)["view"]["title"], "Not Found")

    def test_unknown_posts_answer_not_found_and_change_nothing(self) -> None:
        for path, form in (("/runs/remove", {"run_id": "any"}), ("/sessions/x", {"session_id": "any"})):
            with self.subTest(path=path):
                self.assertEqual(self.client.form(path, form).status, 404)
                self.assertEqual(self.client.form(path, form, csrf=False).status, 404)
        self.assertEqual(self.app.store.list_runs(), [])


if __name__ == "__main__":
    unittest.main()
