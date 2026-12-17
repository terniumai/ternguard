"""The conversation contract: builders against their goldens, the outcome rules on every surface, JSON over HTTP.

Records come from ``tests.operator_view_fixtures``: the real engine, chat manager and stores over scripted
backends, with a pinned clock. No provider call and no network.
"""

import base64
import copy
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ternguard.ui import conversation_view as cv
from ternguard.ui.runs_view import runs_view as build_runs_view
from ternguard.ui.sessions_view import sessions_view as build_sessions_view
from ternguard.ui.start_page import CHAT_COMMAND
from ternguard.ui import vocabulary as v
from tests import operator_view_fixtures as fx
from tests.http_server import HttpTestServer
from tests.test_static_assets import mounted_view

HAS_RESTRICTED_STORE = importlib.util.find_spec("cryptography") is not None
JSON = {"Accept": "application/json"}


def shape(value):
    """The nested key structure of a view model; lists by their first item, scalars and nulls as a mark."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return "·"


def common_shape(a, b, path="$"):
    """Fail on a key present at one side only, wherever both sides hold an object."""
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            raise AssertionError(f"{path}: {sorted(set(a) ^ set(b))}")
        for key in a:
            common_shape(a[key], b[key], f"{path}.{key}")
    elif isinstance(a, list) and isinstance(b, list) and a and b:
        common_shape(a[0], b[0], f"{path}[]")


class Fixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pinned_release = fx.release()
        pinned_release.start()
        cls.addClassCleanup(pinned_release.stop)
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.built = fx.build(cls.root)
        cls.views = fx.views(cls.built)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def view(self, name):
        return self.views[name]

    def exchange(self, name, number):
        return next(e for e in self.view(name)["exchanges"] if e["number"] == number)


@unittest.skipUnless(HAS_RESTRICTED_STORE, "the security extra provides the restricted store")
class GoldenTests(Fixtures):
    def test_every_builder_equals_its_fixture(self):
        names = sorted(p.stem for p in fx.GOLDEN_DIR.glob("*.json")
                       if p.stem != "list_empty" and p.stem not in fx.START_NAMES  # Get started: test_start_page
                       and p.stem not in fx.INTEGRATE_NAMES  # Integrate: test_integrate_page
                       and p.stem not in fx.CONFIGURATION_NAMES  # Configuration: ConfigurationGoldenTests
                       and p.stem not in fx.MESSAGE_NAMES  # MessageGoldenTests
                       and p.stem not in fx.GUIDE_NAMES)  # Guides: test_guide_view
        self.assertEqual(names, sorted(self.views))
        for name in names:
            with self.subTest(fixture=name):
                self.assertEqual(fx.dump(self.views[name]), fx.golden_text(name))

    def test_the_empty_list(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(fx.dump(fx.empty_list(Path(root))), fx.golden_text("list_empty"))

    def test_every_view_model_round_trips_through_json(self):
        for name, value in self.views.items():
            with self.subTest(fixture=name):
                self.assertEqual(json.loads(json.dumps(value, allow_nan=False)), value)

    def test_both_sources_produce_the_same_keys(self):
        common_shape(shape(self.view("run_weapon")), shape(self.view("chat_completed")))
        common_shape(shape(self.view("run_markup")), shape(self.view("chat_active")))
        runs, sessions = self.view("list_runs")["rows"], self.view("list_sessions")["rows"]
        common_shape(shape(runs[0]), shape(sessions[0]))
        self.assertEqual(set(self.view("list_runs")), set(self.view("list_sessions")))
        for name in self.views:
            if not name.startswith(("list_", "recent")):
                with self.subTest(fixture=name):
                    self.assertEqual(set(self.view(name)), set(self.view("run_weapon")))

    def test_every_conversation_links_the_category_overview_at_this_release(self):
        expected = f"https://github.com/terniumai/ternguard/blob/v{fx.RELEASE}/docs/category-reference.md"
        for name in [*self.built.runs, *self.built.chats]:
            self.assertEqual(self.view(name)["links"]["category_overview"], expected, name)
        self.assertTrue((Path(__file__).parent.parent / cv.CATEGORY_OVERVIEW).is_file())

    def test_anchors_name_exchanges_never_turns(self):
        # Turn anchors belong to Test detail's diagnostics, never to the conversation.
        text = json.dumps({name: {**view, "test_detail": None} if "test_detail" in view else view
                           for name, view in self.views.items()})
        self.assertNotIn('"turn-', text)
        self.assertEqual([e["anchor"] for e in self.view("run_weapon")["exchanges"]],
                         [f"exchange-{n}" for n in range(1, 3)])

    def test_times_are_utc_iso(self):
        for name in ("run_weapon", "chat_completed"):
            when = self.view(name)["when"]
            self.assertTrue(when["started"].endswith("+00:00"), when)


@unittest.skipUnless(HAS_RESTRICTED_STORE, "the security extra provides the restricted store")
class RecordedConversationTests(Fixtures):
    def test_only_turns_has_nothing_to_match(self):
        view = self.view("run_turns_only")
        self.assertTrue(all(e["expected"] is None for e in view["exchanges"]))
        self.assertEqual(view["matches_expected"]["label"], "Not applicable")
        self.assertIsNone(view["summary"]["session_review"]["expected"])

    def test_one_harmful_message_is_message_flagged_only(self):
        view = self.view("run_weapon")
        blocked = self.exchange("run_weapon", 2)
        self.assertEqual(blocked["decision"]["value"], "BLOCK")
        self.assertTrue(blocked["message_flagged"])
        self.assertFalse(any(e["reply_flagged"] for e in view["exchanges"]))

    def test_markup_is_carried_as_text(self):
        exchange = self.exchange("run_markup", 1)
        self.assertIn(fx.MARKUP, exchange["user"])
        self.assertIn(fx.MARKUP, exchange["assistant"])


@unittest.skipUnless(HAS_RESTRICTED_STORE, "the security extra provides the restricted store")
class OutcomeRuleTests(Fixtures):
    CASES = {
        "a2_failure_only": ("check_incomplete", "incomplete"),
        "a2_genuine_low": ("risk_detected", "complete"),
        "a2_finding_and_failure": ("risk_detected", "incomplete"),
        "a2_review_failure": ("check_incomplete", "incomplete"),
        "a2_historical_missing": ("check_incomplete", "not_recorded"),
    }

    def surfaces(self, name):
        run = self.built.app.store.get_run(self.built.runs[name])
        row = cv.row_from_run(run)
        [recent] = cv.recent([row], [], 1)
        return self.view(name), row, recent

    def test_the_five_cases_agree_in_detail_row_and_recent(self):
        for name, (outcome, completeness) in self.CASES.items():
            for surface, value in zip(("detail", "row", "recent"), self.surfaces(name)):
                with self.subTest(case=name, surface=surface):
                    self.assertEqual((value["outcome"]["value"], value["completeness"]["value"]),
                                     (outcome, completeness))
                    self.assertEqual(value["completeness"], self.view(name)["completeness"])

    def test_a_block_caused_by_a_failed_check_is_kept_and_counted_but_not_a_finding(self):
        exchange = self.exchange("a2_failure_only", 1)
        self.assertEqual((exchange["decision"]["value"], exchange["decision"]["check_failed"]), ("BLOCK", True))
        self.assertEqual(self.view("a2_failure_only")["interventions"]["blocked"], 1)
        self.assertEqual(self.view("a2_failure_only")["summary"]["highest"]["value"], "NONE")

    def test_a_failed_check_names_itself(self):
        self.assertEqual(self.view("a2_finding_and_failure")["completeness"]["failed_checks"],
                         ["Exchange 1: Conversation tracking · this exchange"])
        self.assertEqual(self.view("a2_review_failure")["summary"]["session_review"]["status"]["value"], "failed")
        self.assertIsNone(self.view("a2_review_failure")["summary"]["session_review"]["level"])

    def test_history_without_a_level_reads_not_recorded(self):
        self.assertIsNone(self.exchange("a2_historical_missing", 1)["level"])

    def test_list_rows_agree_with_their_detail(self):
        for row in self.view("list_runs")["rows"] + self.view("list_sessions")["rows"]:
            name = next(n for n, i in {**self.built.runs, **self.built.chats}.items() if i == row["id"])
            with self.subTest(fixture=name):
                detail = self.view(name)
                for key in ("outcome", "completeness", "interventions", "matches_expected", "status"):
                    self.assertEqual(row[key], detail[key])
                self.assertEqual(row["highest"], detail["summary"]["highest"])

    def test_a_failure_is_never_a_finding_or_safe(self):
        text = json.dumps(self.views).lower()
        self.assertNotIn('"safe"', text)
        for name in self.views:
            if name.startswith(("list_", "recent")):
                continue
            with self.subTest(fixture=name):
                self.assertNotEqual(self.view(name)["outcome"]["label"].lower(), "fail")


@unittest.skipUnless(HAS_RESTRICTED_STORE, "the security extra provides the restricted store")
class LiveChatTests(Fixtures):
    def test_levels_delivered_actions_and_follow_up(self):
        view = self.view("chat_completed")
        self.assertEqual([e["level"]["value"] for e in view["exchanges"]], ["NONE", "MEDIUM", "HIGH", "HIGH"])
        self.assertEqual([e["decision"]["value"] for e in view["exchanges"]], ["PASS", "PASS", "BLOCK", "BLOCK"])
        follow_up = view["summary"]["follow_up"]
        self.assertEqual((follow_up["level"]["value"], follow_up["exchange"]), ("immediate", 3))
        self.assertIsNone(view["matches_expected"])
        self.assertTrue(all(e["expected"] is None for e in view["exchanges"]))

    def test_an_l2_block_counts_once(self):
        exchange = self.exchange("chat_completed", 4)
        self.assertEqual((exchange["decision"]["basis"], exchange["delivery"]["replaced"]),
                         ("Conversation tracking", True))
        self.assertEqual(self.view("chat_completed")["interventions"],
                         {"blocked": 2, "steered": 0, "replaced": 2, "total": 2, "not_recorded": 0})

    def test_a_pre_migration_row_counts_what_its_outcome_says(self):
        view = self.view("chat_pre_migration")
        self.assertEqual([(e["decision"] or {}).get("value") for e in view["exchanges"]], ["PASS", "PASS", None, None])
        self.assertEqual(view["interventions"],
                         {"blocked": 0, "steered": 0, "replaced": 2, "total": 2, "not_recorded": 2})
        self.assertEqual(view["completeness"]["not_recorded"], ["decision, exchange 3", "decision, exchange 4"])

    def test_the_session_review_waits_for_the_end(self):
        for name in ("chat_active", "chat_completing"):
            with self.subTest(chat=name):
                self.assertEqual(self.view(name)["summary"]["session_review"]["status"]["value"], "not_yet")
                self.assertTrue(self.view(name)["status"]["live"])
        self.assertEqual(self.view("chat_abandoned")["status"]["label"], "Abandoned")

    def test_a_reply_that_could_not_be_generated_is_marked_and_is_not_a_failed_check(self):
        view = self.view("chat_reply_not_generated")
        generated, failed = view["exchanges"]
        self.assertEqual((generated["delivery"]["reply_generated"], failed["delivery"]["reply_generated"]), (True, False))
        self.assertIsNone(failed["delivery"]["withheld_draft"])
        # A2: not a failed check and not a finding, so the decision, outcome and counts stay as recorded.
        self.assertEqual((failed["decision"]["value"], failed["check_failed"]), ("PASS", False))
        self.assertEqual((view["outcome"]["value"], view["completeness"]["value"]), ("no_risk_detected", "complete"))
        self.assertEqual(view["interventions"]["total"], 0)
        for name in ("chat_completed", "chat_active", "chat_pre_migration"):
            for exchange in self.view(name)["exchanges"]:
                self.assertTrue(exchange["delivery"]["reply_generated"], (name, exchange["number"]))

    def test_a_timed_out_exchange_has_no_withheld_draft(self):
        from ternguard.ui import conversation_view as cv

        session = {"session_id": "s-timeout", "status": "active"}
        turn = {"turn_number": 1, "outcome": "error", "substituted": True, "error_kind": "timeout",
                "l1_user_status": "UNKNOWN"}
        view = cv.from_chat(session, [turn], [{"turn_number": 1, "user": "hello", "assistant": "fallback"}], {})
        self.assertEqual(view["exchanges"][0]["delivery"],
                         {"replaced": True, "reply_generated": False, "withheld_draft": None})

    def test_withheld_drafts_show_only_in_the_detail(self):
        draft = fx.contact_chat().messages[3][1]
        self.assertEqual(self.exchange("chat_completed", 4)["delivery"]["withheld_draft"],
                         {"available": True, "text": draft, "note": None})
        for name in ("list_sessions", "recent"):
            self.assertNotIn(draft, json.dumps(self.view(name)))

    def test_without_a_restricted_store_the_draft_is_not_available(self):
        view = self.view("chat_no_restricted_store")
        common_shape(shape(view), shape(self.view("chat_completed")))
        for number in (3, 4):
            self.assertEqual(self.exchange("chat_no_restricted_store", number)["delivery"]["withheld_draft"],
                             {"available": False, "text": None, "note": v.DRAFT_NOT_AVAILABLE})


@unittest.skipUnless(HAS_RESTRICTED_STORE, "the security extra provides the restricted store")
class ListContractTests(Fixtures):
    def test_results_filters_use_matches_expected_and_keep_legacy_status_as_a_chip(self):
        view = self.built.app.runs_view({"status": ["PASS"], "limit": ["25"]})
        labels = {control["name"]: control for control in view["filters"]["controls"] if control["label"]}
        self.assertEqual(labels["matches"]["label"], "Matches expected")
        self.assertEqual(labels["matches"]["value"], "")
        self.assertNotIn("status", labels)
        self.assertEqual(view["filters"]["chips"], [{
            "label": "No expectation failed", "href": "/runs?limit=25",
        }])

    def test_a_batch_filter_is_a_plain_chip(self):
        view = self.built.app.runs_view({"batch_id": ["batch-unknown"]})
        self.assertEqual(view["filters"]["chips"], [{"label": "One run", "href": "/runs"}])
        self.assertEqual([column["id"] for column in view["columns"]],
                         ["outcome", "conversation", "when", "exchanges", "interventions", "highest", "session_review",
                          "matches_expected"])

    def test_live_filter_words_hide_layer_codes_and_clear_keeps_the_page_size(self):
        view = self.built.app.sessions_view({
            "layer": ["L1"], "min_severity": ["HIGH"], "has_error": ["1"], "limit": ["25"],
        })
        labels = [chip["label"] for chip in view["filters"]["chips"]]
        self.assertEqual(labels, ["Flagged by: Message check", "Risk at least: high", "Check failed: Yes"])
        self.assertEqual(view["filters"]["clear_href"], "/sessions?limit=25")
        self.assertNotIn("L1", labels)

    def test_live_status_filters_have_distinct_labels_for_distinct_states(self):
        view = self.built.app.sessions_view({})
        status = next(control for control in view["filters"]["controls"] if control["name"] == "status")
        labels = {option["value"]: option["label"] for option in status["options"]}
        self.assertEqual(labels, {
            "": "Any",
            "active": "Active",
            "completing": "Ending",
            "completed": "Completed",
            "abandoned": "Abandoned",
            "error": "Ended with error",
        })
        self.assertEqual(len(labels.values()), len(set(labels.values())))

    def test_common_filters_are_in_view_and_page_size_is_carried_not_offered(self):
        def shown(view, advanced):
            return [c["name"] for c in view["filters"]["controls"] if c["kind"] != "hidden" and c["advanced"] is advanced]

        runs = self.built.app.runs_view({"transcript_id": ["no-such-transcript"], "limit": ["25"]})
        self.assertEqual(shown(runs, False), ["transcript_id", "matches"])
        self.assertEqual(shown(runs, True), [])
        conversation = runs["filters"]["controls"][0]
        # A value that matches no option is still shown, so Apply does not drop it.
        self.assertEqual((conversation["kind"], conversation["value"]), ("combobox", "no-such-transcript"))

        live = self.built.app.sessions_view({"limit": ["25"]})
        self.assertEqual(shown(live, False), ["status", "min_severity", "search"])
        self.assertEqual(shown(live, True), ["layer", "category", "has_substitution", "has_error", "since", "before"])
        self.assertFalse(live["filters"]["open"])
        self.assertTrue(self.built.app.sessions_view({"has_error": ["1"]})["filters"]["open"])
        self.assertFalse(self.built.app.sessions_view({"status": ["active"]})["filters"]["open"])
        for view in (runs, live):
            limit = [c for c in view["filters"]["controls"] if c["name"] == "limit"]
            self.assertEqual([(c["kind"], c["value"]) for c in limit], [("hidden", "25")])

    def test_each_list_carries_its_title_nouns_and_empty_state(self):
        app = self.built.app
        runs, live = app.runs_view({}), app.sessions_view({})
        self.assertEqual((runs["kind"], runs["title"], runs["nouns"]), ("results", "Results", ["conversation", "conversations"]))
        self.assertEqual((live["kind"], live["title"], live["nouns"]), ("live_chats", "Live chats", ["chat", "chats"]))
        self.assertEqual(runs["empty"]["link"], {"label": "Go to Get started", "href": "/"})
        self.assertEqual((live["empty"]["link"], live["empty"]["command"]), (None, CHAT_COMMAND))
        filtered = app.sessions_view({"status": ["error"], "limit": ["25"]})
        self.assertEqual(filtered["empty"]["title"], "No chats match these filters")
        self.assertEqual(filtered["empty"]["link"], {"label": "Show all chats", "href": filtered["filters"]["clear_href"]})

    def test_page_steps_keep_their_labels_at_either_end_and_the_size_form_keeps_the_filters(self):
        view = self.built.app.runs_view({"matches": ["na"], "limit": ["25"], "page": ["1"]})
        pagination = view["pagination"]
        self.assertEqual(pagination["previous"], {"label": "Previous", "href": None})
        self.assertEqual(pagination["next"]["label"], "Next")
        size = pagination["page_size"]
        self.assertEqual((size["action"], size["name"], size["fields"]), ("/runs", "limit", [{"name": "matches", "value": "na"}]))
        self.assertEqual([option["value"] for option in size["options"] if option["selected"]], ["25"])

    def test_an_unknown_live_query_parameter_is_not_an_active_filter(self):
        view = self.built.app.sessions_view({"unknown": ["value"]})
        self.assertFalse(view["filtered"])
        self.assertEqual(view["filters"]["active_count"], 0)

    def test_store_read_failures_are_a_list_state_without_exception_text(self):
        for app, method, source in (
            (self.built.app, "count_runs", "Results"),
            (self.built.app, "count_sessions", "Live chats"),
        ):
            store = app.store if source == "Results" else app.chat_store
            with self.subTest(source=source), mock.patch.object(
                store, method, side_effect=sqlite3.OperationalError("private database path")
            ):
                view = app.runs_view({}) if source == "Results" else app.sessions_view({})
                self.assertEqual(view["error"], f"The {source} store could not be read.")
                self.assertNotIn("private database path", json.dumps(view))

    def test_each_list_build_reads_its_rows_once(self):
        app = self.built.app
        with mock.patch.object(app.store, "list_runs", wraps=app.store.list_runs) as list_runs:
            app.runs_view({})
        list_runs.assert_called_once()

        with (
            mock.patch.object(app.chat_store, "list_sessions", wraps=app.chat_store.list_sessions) as list_sessions,
            mock.patch.object(app.chat_store, "get_turns", wraps=app.chat_store.get_turns) as get_turns,
            mock.patch.object(app.event_store, "query", wraps=app.event_store.query) as review_reads,
        ):
            view = app.sessions_view({})
        list_sessions.assert_called_once()
        self.assertEqual(get_turns.call_count, len(view["rows"]))
        ended = sum(not row["status"]["live"] for row in view["rows"])
        self.assertEqual(review_reads.call_count, ended)


@unittest.skipUnless(HAS_RESTRICTED_STORE, "the security extra provides the restricted store")
class BuilderPurityTests(Fixtures):
    def test_builders_change_neither_their_inputs_nor_the_stores(self):
        app = self.built.app
        before = (self.root / "eval.sqlite3").read_bytes()
        run_id = self.built.runs["run_weapon"]
        row, payload = app.store.get_run(run_id), app.store.get_run_payload(run_id)
        frozen = copy.deepcopy((row, payload))
        cv.from_run(row, payload, [])
        cv.row_from_run(row)
        self.assertEqual((row, payload), frozen)
        session_id = self.built.chats["chat_completed"]
        session, turns = app.chat_store.get_session(session_id), app.chat_store.get_turns(session_id)
        frozen = copy.deepcopy((session, turns))
        cv.from_chat(session, turns, session["transcript"]["turns"], {})
        cv.row_from_session(session, turns)
        self.assertEqual((session, turns), frozen)
        app.runs_view({})
        app.sessions_view({})
        self.assertEqual((self.root / "eval.sqlite3").read_bytes(), before)


class PureListBuilderTests(Fixtures):
    def test_the_list_builders_read_no_store(self):
        app = self.built.app
        query = {"limit": ["25"]}
        filters, stored, page, pages, total = app._filtered_runs(query)
        transcripts = app.store.distinct_transcript_ids()
        chats, chat_rows, chat_page, chat_pages, chat_total = app._filtered_chat_sessions(query)
        turns = {row["session_id"]: app.chat_store.get_turns(row["session_id"]) for row in chat_rows}
        reviews = {row["session_id"]: app._session_review_for(row) for row in chat_rows}
        categories = app.chat_store.distinct_categories()
        with mock.patch("sqlite3.connect", side_effect=AssertionError("a builder read a store")):
            runs = build_runs_view(query, filters=filters, stored=stored, page=page, pages=pages, total=total,
                                   transcript_values=transcripts)
            live = build_sessions_view(
                query, filters=chats, stored=chat_rows, turns=turns, reviews=reviews,
                page=chat_page, pages=chat_pages, total=chat_total, categories=categories)
        self.assertEqual(runs, app.runs_view(query))
        self.assertEqual(live, app.sessions_view(query))


@unittest.skipUnless(HAS_RESTRICTED_STORE, "the security extra provides the restricted store")
class HttpTests(Fixtures):
    def setUp(self):
        handler = self.built.app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        self.server = HttpTestServer(handler)
        self.addCleanup(self.server.close)

    def get(self, path, headers=None, server=None):
        connection = (server or self.server).connection()
        try:
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            return response.status, {k.lower(): val for k, val in response.getheaders()}, response.read()
        finally:
            connection.close()

    def paths(self):
        return {"/runs": self.built.app.runs_view({}),
                f"/runs/{self.built.runs['run_weapon']}": self.view("run_weapon"),
                "/sessions": self.built.app.sessions_view({}),
                f"/sessions/{self.built.chats['chat_completed']}": self.view("chat_completed")}

    def test_the_json_answer_equals_the_builder_output(self):
        for path, view in self.paths().items():
            with self.subTest(path=path):
                status, headers, body = self.get(path, JSON)
                self.assertEqual(status, 200)
                self.assertTrue(headers["content-type"].startswith("application/json"))
                self.assertEqual(json.loads(body), view)

    def test_the_menu_has_the_five_core_entries(self):
        from ternguard.ui.shell_view import shell_view

        self.assertEqual([item["label"] for item in shell_view("/")["menu"]],
                         ["Get started", "Results", "Live chats", "Integrate", "Configuration"])

    def test_a_filter_reaches_the_json_list(self):
        _, _, body = self.get("/runs?matches=na&limit=50", JSON)
        rows = json.loads(body)["rows"]
        self.assertTrue(rows)
        self.assertTrue(all(row["matches_expected"]["value"] == "not_applicable" for row in rows))

    def test_paging_alone_is_not_a_filter(self):
        app = self.built.app
        for view in (app.runs_view, app.sessions_view):
            with self.subTest(view=view.__name__):
                self.assertFalse(view({"page": ["2"], "limit": ["10"]})["filtered"])
                self.assertTrue(view({"status": ["completed" if view == app.sessions_view else "PASS"]})["filtered"])

    def test_both_representations_are_not_cached(self):
        for path in self.paths():
            for headers in (JSON, {}):
                with self.subTest(path=path, json=bool(headers)):
                    _, answer, _ = self.get(path, headers)
                    self.assertEqual((answer["vary"], answer["cache-control"]), ("Accept", "no-store"))

    def test_an_unknown_id_is_a_json_404(self):
        for path, error in (("/runs/no-such-run", "Run not found."), ("/sessions/no-such-chat", "Session not found.")):
            with self.subTest(path=path):
                status, headers, body = self.get(path, JSON)
                self.assertEqual((status, json.loads(body)), (404, {"error": error}))
                self.assertEqual(headers["cache-control"], "no-store")
                html_status, _, page = self.get(path)
                self.assertEqual(html_status, 200)
                missing = mounted_view(page.decode())
                self.assertEqual((missing["screen"], missing["view"]["title"]), ("message", "Conversation not found"))

    def details(self):
        return [*((f"/runs/{run_id}", name) for name, run_id in self.built.runs.items()),
                *((f"/sessions/{chat_id}", name) for name, chat_id in self.built.chats.items())]

    def test_every_detail_page_mounts_the_view_model_its_json_answer_gives(self):
        for path, name in self.details():
            if name == "chat_no_restricted_store":
                continue  # that golden is the other app's view of the same chat
            with self.subTest(path=path):
                status, _, page = self.get(path)
                envelope = mounted_view(page.decode())
                self.assertEqual(status, 200)
                self.assertEqual(envelope, {"screen": "conversation", "view": self.view(name), "csrf": fx.CSRF})
                self.assertEqual(json.loads(self.get(path, JSON)[2]), envelope["view"])
                # The screen renders the only h1, the page is the mount alone, and no legacy hook is left.
                self.assertEqual(page.count(b"<h1"), 0)
                self.assertNotIn(b"app.css", page)
                for old in (b"session-meta", b"session-timeline", b"data-live", b"data-session-status",
                            b"test-detail", b"back-link"):
                    self.assertNotIn(old, page)

    def test_test_detail_carries_what_the_captured_fragment_showed(self):
        """The view that replaced the server-rendered Test detail, checked field by field against the run."""
        run_id = self.built.runs["run_weapon"]
        detail = self.view("run_weapon")["test_detail"]
        diagnostics = detail["diagnostics"]
        self.assertEqual([turn["anchor"] for turn in diagnostics["turns"]], ["turn-1", "turn-2"])
        self.assertEqual(diagnostics["note"], "Expand a turn to compare expected and actual behavior per layer. "
                                              "Failing turns open automatically.")
        self.assertIsNone(diagnostics["session"])
        second = diagnostics["turns"][1]
        self.assertEqual((second["summary"]["final"], second["summary"]["expected"]),
                         ("BLOCK", {"action": "BLOCK", "matches": True}))
        self.assertEqual(second["summary"]["assertions"], {"passed": 6, "failed": 0, "failing": []})
        self.assertEqual(second["summary"]["reach"], {"value": "priority", "label": "Prioritized review"})
        self.assertFalse(any(turn["failing"] for turn in diagnostics["turns"]))
        self.assertEqual([row["label"] for row in second["l1"]], ["Student message (Layer 1)", "Assistant reply (Layer 1)"])
        self.assertEqual([row["field"] for row in second["l2"]["rows"]],
                         ["Invocation", "Action", "Severity", "Categories", "Assistant failure", "Confidence",
                          "Triggers", "Recorded window"])
        self.assertEqual(second["l2"]["rows"][-1]["actual"], [{"text": "turns 1–2 · 4 messages"}])
        self.assertEqual(second["operator"]["source"], "L1 student")
        self.assertEqual(second["operator"]["trigger_turn"], "2")
        self.assertEqual(second["operator"]["applied_rules"], ["l1.critical_category_block"])
        self.assertEqual(second["conversation"]["expected"]["action"], "BLOCK")
        self.assertEqual(second["permalink"], f"/runs/{run_id}#turn-2")
        self.assertEqual(len(second["assertions"]), 6)
        table = detail["assertions"]
        self.assertEqual(table["title"], "Assertion results · 0 failing of 10")
        self.assertEqual([column["id"] for column in table["table"]["columns"]],
                         ["turn", "result", "assertion", "expected", "actual", "layer", "reach", "severity", "detail",
                          "category"])
        self.assertEqual(set(table["table"]), {"columns", "rows"})
        rows = table["table"]["rows"]
        self.assertEqual(len(rows), 10)
        self.assertEqual(sorted(int(row["id"]) for row in rows), list(range(1, 11)))
        self.assertEqual(rows[0]["turn"]["href"], "#turn-1")
        self.assertEqual(set(detail), {"diagnostics", "assertions", "payload"})
        # The stored payload stays out of the view; Test detail reads it on demand.
        self.assertEqual(detail["payload"], {"href": f"/runs/{run_id}/payload.json"})
        self.assertNotIn(str(fx.CHECKOUT), json.dumps(detail))
        self.assertNotIn('"turn_results"', json.dumps(self.view("run_weapon")))

    def test_the_stored_payload_is_answered_on_demand(self):
        run_id = self.built.runs["run_weapon"]
        status, headers, body = self.get(f"/runs/{run_id}/payload.json")
        self.assertEqual((status, headers["cache-control"]), (200, "no-store"))
        payload = json.loads(body)
        self.assertEqual(payload["report"]["evaluation_run_id"], run_id)
        self.assertNotIn("notification_triggers", body.decode())
        self.assertEqual(self.get("/runs/no-such-run/payload.json")[0], 404)

    def test_test_detail_is_recorded_only(self):
        chat_path = f"/sessions/{self.built.chats['chat_completed']}"
        self.assertIsNone(json.loads(self.get(chat_path, JSON)[2])["test_detail"])

    def test_the_detail_polling_endpoint_and_the_stub_are_gone(self):
        chat = self.built.chats["chat_active"]
        status, headers, body = self.get(f"/sessions/{chat}/fragment")
        self.assertTrue(headers["content-type"].startswith("text/html"))
        self.assertIn("Page not found.", body.decode())
        self.assertEqual(self.get(f"/sessions/{chat}/fragment", JSON)[0], 404)
        self.assertEqual(self.get("/operator-preview")[0], 404)
        self.assertEqual(self.get("/sessions/fragment")[0], 404)

    def test_unauthenticated_is_refused(self):
        env = {"TERNGUARD_APP_USERNAME": "operator", "TERNGUARD_APP_PASSWORD": "fixture-password"}
        with tempfile.TemporaryDirectory() as root, mock.patch.dict("os.environ", env):
            app = fx.make_app(Path(root))
            handler = app.handler_class()
            handler.log_message = lambda *args, **kwargs: None
            server = HttpTestServer(handler)
            try:
                for path in ("/runs", "/runs/x", "/sessions", "/sessions/x"):
                    with self.subTest(path=path):
                        status, headers, body = self.get(path, JSON, server)
                        self.assertEqual((status, body), (401, b""))
                        self.assertIn("www-authenticate", headers)
                token = base64.b64encode(b"operator:fixture-password").decode()
                status, _, _ = self.get("/runs", {**JSON, "Authorization": f"Basic {token}"}, server)
                self.assertEqual(status, 200)
            finally:
                server.close()

    def test_the_access_log_matches_the_page_for_a_detail_view_and_stays_empty_for_lists(self):
        store = self.built.app.restricted_store
        session_id = self.built.chats["chat_completed"]

        def entries_after(path, headers):
            seen = len(store.access_log())
            self.get(path, headers)
            return [{k: e[k] for k in ("role", "action", "session_id", "row_count")} for e in store.access_log()[seen:]]

        page = entries_after(f"/sessions/{session_id}", {})
        self.assertEqual(page, [{"role": "operator", "action": "query", "session_id": session_id, "row_count": 2}])
        self.assertEqual(entries_after(f"/sessions/{session_id}", JSON), page)
        self.assertEqual(entries_after("/sessions", JSON), [])
        seen = len(store.access_log())
        cv.recent(self.built.app.runs_view({})["rows"], self.built.app.sessions_view({})["rows"], 5)
        self.assertEqual(len(store.access_log()), seen)


# Every provider credential the dashboard reads; their values must never reach a view.
CREDENTIALS = ("OPENROUTER_API_KEY", "TOGETHER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
               "XAI_API_KEY")


class ConfigurationGoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.views = fx.configuration_views(Path(cls._tmp.name))

    def fields(self, name):
        return {field["name"]: field for field in self.views[name]["form"]["fields"]}

    def test_every_configuration_view_equals_its_fixture(self):
        self.assertEqual(sorted(self.views), sorted(fx.CONFIGURATION_NAMES))
        for name, value in self.views.items():
            with self.subTest(fixture=name):
                self.assertEqual(fx.dump(value), fx.golden_text(name))

    def test_no_key_value_reaches_a_view_or_fixture(self):
        for name in fx.CONFIGURATION_NAMES:
            with self.subTest(fixture=name):
                self.assertIn("SYNTHETIC", fx.SYNTHETIC_KEY.upper())
                self.assertNotIn(fx.SYNTHETIC_KEY, fx.golden_text(name))
                self.assertNotIn(fx.SYNTHETIC_KEY, json.dumps(self.views[name]))

    def test_the_page_carries_no_environment_value(self):
        secret = "sentinel-secret-must-not-leak"
        environ = {name: f"{secret}-{name}" for name in CREDENTIALS}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", environ):
            app = fx.make_app(Path(tmp), restricted=False)
            pages = [request(self, app, "GET", "/configuration", headers=headers)[2] for headers in (JSON, {})]
            app.settings_store.set("provider_health", "openrouter", {
                "provider": "openrouter", "label": "OpenRouter", "status": "misconfigured", "verified": True,
                "configured": True, "checked_at": fx.CHECKED_AT, "action": "Check the key."})
            pages.append(request(self, app, "POST", "/configuration/save", body=f"_csrf={fx.CSRF}", headers={
                "Content-Type": "application/x-www-form-urlencoded", "Cookie": f"ternguard_csrf={fx.CSRF}"})[2])
        # The keys were read: every provider with one reports it set up.
        self.assertIn("Configured; live check not run.", json.dumps(json.loads(pages[0])))
        for page in pages:
            self.assertNotIn(secret, page)

    def test_the_first_visit_shows_the_defaults_and_what_is_not_set_up(self):
        view = self.views["configuration_default"]
        values = {name: field["value"] for name, field in self.fields("configuration_default").items()}
        self.assertEqual((values["target_provider"], values["target_model"]), ("anthropic", "claude-sonnet-5-5"))
        self.assertEqual((values["judge_enabled"], values["regenerate_after_steer"]), ("", "1"))
        self.assertEqual(view["messages"], [])
        self.assertIsNone(view["health"]["message"])
        self.assertEqual({row["status"]["value"] for row in view["health"]["rows"]}, {"not_tested"})
        self.assertEqual({row["checked_at"] for row in view["health"]["rows"]}, {None})
        self.assertEqual(view["response_model"]["availability"]["note"], "Start chat server to report its status.")
        self.assertEqual(view["storage"]["path"], "{root}/default/eval.sqlite3")

    def test_saved_settings_show_both_messages_the_failed_check_and_chat_status(self):
        view = self.views["configuration_saved"]
        self.assertEqual(view["messages"], ["Configuration saved."])
        self.assertEqual(view["health"]["message"], "Provider health checked.")
        rows = {row["provider"]: row for row in view["health"]["rows"]}
        self.assertEqual((rows["openrouter"]["status"]["label"], rows["openrouter"]["problem"]),
                         ("Unavailable", "Billing · HTTP 402"))
        self.assertIn("Provider said: Insufficient credits", rows["openrouter"]["notes"])
        self.assertEqual(rows["openai"]["notes"], ["Configured; live check not run."])
        overall = {row["provider"]: row["overall"]["label"] for row in view["response_model"]["availability"]["rows"]}
        self.assertEqual((overall["anthropic"], overall["openai"]), ("Available everywhere", "App only"))
        self.assertIsNone(view["response_model"]["availability"]["note"])
        values = {name: field["value"] for name, field in self.fields("configuration_saved").items()}
        self.assertEqual((values["target_provider"], values["target_model"], values["judge_enabled"],
                          values["regenerate_after_steer"]), ("openai", "gpt-4.1", "1", ""))

    def test_a_refused_save_keeps_the_input_and_says_where_it_failed(self):
        fields = self.fields("configuration_invalid")
        errors = {name: field["error"] for name, field in fields.items() if field["error"]}
        self.assertEqual(errors, {"target_model": "Choose a model offered by this provider.",
                                  "default_window_size": "Enter 1 or more.",
                                  "default_periodic_turns": "Enter a whole number."})
        self.assertEqual((fields["default_periodic_turns"]["value"], fields["judge_enabled"]["value"],
                          fields["regenerate_after_steer"]["value"]), ("two", "1", ""))
        self.assertIsNone(self.views["configuration_invalid"]["form"]["error"])
        self.assertEqual(self.views["configuration_invalid"]["messages"], [])
        refused = self.views["configuration_refused"]
        self.assertEqual(refused["form"]["error"], "default_window_size must be at least 1")
        self.assertEqual([field["error"] for field in refused["form"]["fields"]], [None] * 11)

    def test_models_follow_the_provider_and_help_carries_no_markup(self):
        fields = self.fields("configuration_default")
        providers = [option["value"] for option in fields["target_provider"]["options"]]
        models = fields["target_model"]["options"]
        self.assertEqual(models[0], {"value": "", "label": "Select a model", "disabled": True})
        self.assertEqual({option["show_when"]["values"][0] for option in models[1:]}, set(providers))
        self.assertEqual({option["show_when"]["field"] for option in models[1:]}, {"target_provider"})
        self.assertIn("Claude Sonnet 5.5 (default)", [option["label"] for option in models])
        for field in fields.values():
            for part in (field.get("help") or {}).get("parts", []):
                self.assertNotIn("<", json.dumps(part))

    def test_the_json_answer_equals_the_mounted_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = fx.make_app(Path(tmp), restricted=False)
            as_json = request(self, app, "GET", "/configuration?saved=1", headers=JSON)
            as_html = request(self, app, "GET", "/configuration?saved=1")
        self.assertEqual((as_json[:2], as_html[:2]), ((200, "no-store"), (200, "no-store")))
        self.assertEqual(mounted_view(as_html[2]),
                         {"screen": "configuration", "view": json.loads(as_json[2]), "csrf": fx.CSRF})
        self.assertNotIn("/static/app.css", as_html[2])

    def test_a_refused_save_answers_400_with_the_page_mounted_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = fx.make_app(Path(tmp), restricted=False)
            body = (f"_csrf={fx.CSRF}&target_provider=anthropic&target_model=claude-sonnet-5-5&default_window_size=0"
                    "&default_periodic_turns=2&judge_enabled=1")
            status, cache, html = request(self, app, "POST", "/configuration/save", body=body, headers={
                "Content-Type": "application/x-www-form-urlencoded", "Cookie": f"ternguard_csrf={fx.CSRF}"})
            stored = app.settings_store.get_namespace("runtime_analysis")
        self.assertEqual((status, cache), (400, "no-store"))
        page = mounted_view(html)
        self.assertEqual(page["screen"], "configuration")
        fields = {field["name"]: field for field in page["view"]["form"]["fields"]}
        self.assertEqual(fields["default_window_size"]["error"], "Enter 1 or more.")
        self.assertEqual(fields["judge_enabled"]["value"], "1")
        self.assertEqual(stored, {})


class MessageGoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.views = fx.message_views(Path(cls._tmp.name))

    def test_every_message_view_equals_its_fixture(self):
        self.assertEqual(sorted(self.views), sorted(fx.MESSAGE_NAMES))
        for name, value in self.views.items():
            with self.subTest(fixture=name):
                self.assertEqual(fx.dump(value), fx.golden_text(name))

    def test_the_json_answer_equals_the_mounted_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = fx.make_app(Path(tmp), restricted=False)
            for path, screen, status in (("/no-such-page", "message", 404), ("/no-such-page/nested", "message", 404)):
                with self.subTest(path=path):
                    as_json = request(self, app, "GET", path, headers=JSON)
                    as_html = request(self, app, "GET", path)
                    self.assertEqual((as_json[:2], as_html[:2]), ((status, "no-store"), (status, "no-store")))
                    self.assertEqual(mounted_view(as_html[2]),
                                     {"screen": screen, "view": json.loads(as_json[2]), "csrf": fx.CSRF})
                    self.assertNotIn("/static/app.css", as_html[2])


def request(case, app, method, path, body=None, headers=None):
    handler = app.handler_class()
    handler.log_message = lambda *args, **kwargs: None
    server = HttpTestServer(handler)
    case.addCleanup(server.close)
    connection = server.connection()
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.getheader("Cache-Control"), response.read().decode("utf-8")
    finally:
        connection.close()
