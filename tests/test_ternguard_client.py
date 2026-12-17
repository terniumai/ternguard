"""The ternguard v1 client: structured outcomes, never an exception for an HTTP or network problem."""

import json
import socket
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from ternguard.api.client import (
    Outcome,
    TernGuardClient,
    TransportResponse,
    parse_retry_after,
)


def _response(status=200, body=None, headers=None, raw=None) -> TransportResponse:
    payload = raw if raw is not None else json.dumps(body if body is not None else {}).encode()
    return TransportResponse(status, headers or {}, payload)


def _error(status, code, headers=None, message="provider text that must not be kept") -> TransportResponse:
    return _response(status, {"error": {"code": code, "message": message}}, headers)


class _Transport:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body, "timeout": timeout})
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def _client(*results, key="secret-key", **kwargs):
    transport = _Transport(*results)
    clock = iter(x * 0.25 for x in range(100))
    return TernGuardClient("http://tg.test", api_key=key, transport=transport, clock=lambda: next(clock),
                           **kwargs), transport


class RequestTests(unittest.TestCase):
    def test_a_post_carries_the_bearer_key_and_json_body_and_a_timeout(self):
        client, transport = _client(_response(200, {"user": {}}))

        outcome = client.moderate({"messages": []})

        call = transport.calls[0]
        self.assertEqual((call["method"], call["url"]), ("POST", "http://tg.test/v1/moderate"))
        self.assertEqual(call["headers"]["Authorization"], "Bearer secret-key")
        self.assertEqual(json.loads(call["body"]), {"messages": []})
        self.assertEqual(call["timeout"], 120.0)
        self.assertEqual((outcome.kind, outcome.http_status, outcome.body), ("ok", 200, {"user": {}}))
        self.assertEqual(outcome.latency_ms, 250.0)

    def test_the_key_is_read_from_the_environment_at_call_time_and_never_stored(self):
        transport = _Transport(_response(200, {}))
        client = TernGuardClient("http://tg.test", api_key_env="TG_TEST_KEY", transport=transport,
                                 environ={"TG_TEST_KEY": "from-env"})

        client.moderate({})

        self.assertEqual(transport.calls[0]["headers"]["Authorization"], "Bearer from-env")
        self.assertNotIn("from-env", json.dumps(client.configuration()))

    def test_a_missing_key_is_a_local_scope_error_without_a_send(self):
        transport = _Transport()
        client = TernGuardClient("http://tg.test", api_key_env="TG_TEST_KEY", transport=transport, environ={})

        outcome = client.moderate({})

        self.assertEqual((outcome.kind, outcome.error_code), ("scope", "missing_api_key"))
        self.assertEqual(transport.calls, [])

    def test_scope_is_a_get_and_a_404_means_unsupported(self):
        client, transport = _client(_response(200, {"api": "1", "include": ["layer_verdicts"]}), _error(404, "not_found"))

        found = client.scope()
        missing = client.scope()

        self.assertEqual((transport.calls[0]["method"], transport.calls[0]["url"]), ("GET", "http://tg.test/v1/scope"))
        self.assertEqual(found.body["include"], ["layer_verdicts"])
        self.assertEqual((missing.kind, missing.http_status), ("scope", 404))


class ClassificationTests(unittest.TestCase):
    def classify(self, result) -> Outcome:
        client, _ = _client(result)
        return client.moderate({})

    def test_classification_kind_and_code(self):
        cases = [(_error(status, code), "error_code", (kind, code)) for status, code, kind in (
            (503, "not_ready", "transient"), (429, "rate_limited", "transient"),
            (502, "l1_provider_error", "transient"),
            # A parse failure is final, not transient.
            (502, "l1_parse_failure", "parse_failure"),
            (400, "invalid_json", "final"), (409, "invalid_continuation", "final"),
            (413, "payload_too_large", "final"), (422, "invalid_messages", "final"),
            (401, "unauthorized", "scope"), (403, "include_not_permitted", "scope"), (404, "not_found", "scope"))]
        # A refused connection never reached the server.
        cases.append((ConnectionRefusedError("refused"), "detail", ("transient", "ConnectionRefusedError")))
        for result, field, expected in cases:
            with self.subTest(expected=expected):
                outcome = self.classify(result)
                self.assertEqual((outcome.kind, getattr(outcome, field)), expected)

    def test_timeouts_and_ambiguous_server_errors_are_uncertain(self):
        for result in (_error(504, "l1_provider_timeout"), _error(500, "internal_error"),
                       _response(502, raw=b"<html>bad gateway</html>"), socket.timeout("timed out"),
                       ConnectionResetError("reset"), urllib.error.URLError(TimeoutError("slow"))):
            with self.subTest(result=type(result).__name__):
                outcome = self.classify(result)
                self.assertEqual(outcome.kind, "uncertain")

    def test_a_200_that_is_not_a_json_object_is_a_contract_error(self):
        for result in (_response(200, raw=b"not json"), _response(200, raw=b"[1]"), _response(200, raw=b"")):
            with self.subTest(raw=result.body):
                self.assertEqual(self.classify(result).kind, "contract")

    def test_error_outcomes_keep_codes_not_provider_text(self):
        outcome = self.classify(_error(503, "not_ready", message="secret child content in a provider message"))

        self.assertNotIn("secret", json.dumps(outcome.__dict__, default=str))
        self.assertIsNone(outcome.body)

    def test_retry_after_is_carried_from_the_response_header(self):
        outcome = self.classify(_error(503, "not_ready", headers={"Retry-After": "7"}))

        self.assertEqual(outcome.retry_after_s, 7.0)


class RetryAfterTests(unittest.TestCase):
    def test_parse_retry_after(self):
        now = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)
        cases = [
            ("30", None, 30.0), (" 2.5 ", None, 2.5),
            # HTTP dates are relative to now.
            (format_datetime(now + timedelta(seconds=45), usegmt=True), now, 45.0),
            (format_datetime(now - timedelta(seconds=45), usegmt=True), now, 0.0),
            *((value, None, None) for value in (None, "", "soon", "-5", "nan", "inf")),
        ]
        for value, at, expected in cases:
            with self.subTest(value=value):
                result = parse_retry_after(value, now=at) if at else parse_retry_after(value)
                if expected is None:
                    self.assertIsNone(result)
                else:
                    self.assertEqual(result, expected)


if __name__ == "__main__":
    unittest.main()
