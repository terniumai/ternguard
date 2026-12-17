"""Provider failure classification, its client reading, and L1 backend retry/timeout behaviour."""

import json
import os
import unittest
from unittest import mock

import importlib

import anthropic
import openai

from ternguard import provider_errors as pe
from ternguard.api.client import FINAL, SCOPE, TRANSIENT, TernGuardClient, TransportResponse
from ternguard.layer1.guard import DEFAULT_L1_TIMEOUT_S, OpenRouterBackend

URL = "https://openrouter.ai/api/v1/chat/completions"


def sdk_http(client_cls):
    """The HTTP library the installed SDK is built on (``httpx`` or its ``httpx2`` successor)."""
    client = client_cls(api_key="unused")
    for klass in type(client._client).__mro__:
        root = klass.__module__.split(".")[0]
        if root.startswith("httpx"):
            return importlib.import_module(root)
    raise unittest.SkipTest(f"{client_cls.__module__} uses an unrecognised HTTP library")


httpx = sdk_http(openai.OpenAI)
anthropic_http = sdk_http(anthropic.Anthropic)


def status_error(status, body):
    response = httpx.Response(status, request=httpx.Request("POST", URL), json=body)
    return openai.APIStatusError("x", response=response, body=body)


OPENROUTER_402 = {"message": "Insufficient credits. Add more using https://openrouter.ai/settings/credits",
                  "code": 402, "metadata": {"limit_source": "openrouter_credits"}}


class ClassifyTests(unittest.TestCase):
    def test_categories(self):
        request = httpx.Request("POST", URL)
        cases = [
            (status_error(401, {"message": "No auth credentials found", "code": 401}), pe.AUTH, 401),
            (status_error(403, {"message": "Key disabled", "code": 403}), pe.AUTH, 403),
            (status_error(402, OPENROUTER_402), pe.BILLING, 402),
            (status_error(400, {"message": "Your credit balance is too low", "code": 400}), pe.BILLING, 400),
            (status_error(429, {"message": "Rate limit exceeded: free-models-per-day", "code": 429}),
             pe.RATE_LIMIT, 429),
            (status_error(429, {"error": {"code": "insufficient_quota", "message": "You exceeded your quota"}}),
             pe.QUOTA, 429),
            (status_error(404, {"message": "No endpoints found for x/y", "code": 404}), pe.MODEL_UNAVAILABLE, 404),
            (status_error(400, {"message": "x/y is not a valid model ID", "code": 400}), pe.MODEL_UNAVAILABLE, 400),
            (status_error(400, {"message": "max_tokens must be positive", "code": 400}), pe.INVALID_REQUEST, 400),
            (status_error(502, {"message": "Provider returned error", "code": 502}), pe.UPSTREAM, 502),
            (status_error(503, {"message": "No available providers", "code": 503}), pe.UPSTREAM, 503),
            (status_error(504, None), pe.UPSTREAM, 504),
            (status_error(408, None), pe.TIMEOUT, 408),
            (openai.APITimeoutError(request=request), pe.TIMEOUT, None),
            (openai.APIConnectionError(request=request), pe.CONNECTION, None),
            (TimeoutError("slow"), pe.TIMEOUT, None),
            (ConnectionRefusedError(), pe.CONNECTION, None),
            (RuntimeError("down"), pe.UNKNOWN, None),
        ]
        for error, category, status in cases:
            with self.subTest(error=type(error).__name__, category=category):
                result = pe.classify_provider_error(error)
                self.assertEqual(result, pe.ProviderError(category, status))
                self.assertEqual(result.retryable, category in pe.RETRYABLE)
        # Only waiting fixes are retryable.
        self.assertFalse(pe.ProviderError(pe.BILLING).retryable)
        self.assertFalse(pe.ProviderError(pe.AUTH).retryable)
        self.assertTrue(pe.ProviderError(pe.RATE_LIMIT).retryable)
        self.assertTrue(pe.ProviderError(pe.UPSTREAM).retryable)

    def test_a_wrapped_error_is_found_through_its_cause(self):
        try:
            try:
                raise status_error(402, OPENROUTER_402)
            except openai.APIStatusError as exc:
                raise RuntimeError("wrapped") from exc
        except RuntimeError as outer:
            self.assertEqual(pe.classify_provider_error(outer).category, pe.BILLING)

    def test_the_dict_form_carries_no_provider_text(self):
        info = pe.classify_provider_error(status_error(402, OPENROUTER_402))
        self.assertEqual(info.as_dict(), {"category": "billing", "http_status": 402, "retryable": False})


def anthropic_error(status, kind, message):
    response = anthropic_http.Response(
        status, request=anthropic_http.Request("POST", "https://api.anthropic.com/v1/messages"))
    body = {"type": "error", "error": {"type": kind, "message": message}}
    return anthropic.APIStatusError(message, response=response, body=body)


class ProviderSpecificTests(unittest.TestCase):
    """The same status means different things per provider; the body decides."""

    def test_category_by_provider(self):
        flagged = status_error(403, {"message": "Input was flagged by moderation", "code": 403})
        cases = [
            (anthropic_error(401, "authentication_error", "invalid x-api-key"), "anthropic", pe.AUTH),
            (anthropic_error(400, "invalid_request_error",
                             "Your credit balance is too low to access the Anthropic API."), "anthropic", pe.BILLING),
            (anthropic_error(429, "rate_limit_error", "Number of requests has exceeded your rate limit"),
             "anthropic", pe.RATE_LIMIT),
            (anthropic_error(404, "not_found_error", "model: claude-nope"), "anthropic", pe.MODEL_UNAVAILABLE),
            (anthropic_error(529, "overloaded_error", "Overloaded"), "anthropic", pe.UPSTREAM),
            # OpenRouter's moderation 403 is the input, not the key.
            (flagged, "openrouter", pe.INVALID_REQUEST),
            (flagged, None, pe.AUTH),
            # SDK class names without a status.
            (type("MissingCredentialError", (Exception,), {})(), None, pe.MISSING_CREDENTIALS),
            (type("AuthenticationError", (Exception,), {})(), None, pe.AUTH),
            (type("RateLimitError", (Exception,), {})(), None, pe.RATE_LIMIT),
            (type("APIConnectionError", (Exception,), {})(), None, pe.CONNECTION),
            (type("ServiceUnavailableError", (Exception,), {})(), None, pe.UPSTREAM),
        ]
        for error, provider, category in cases:
            with self.subTest(error=type(error).__name__, provider=provider, category=category):
                args = (error,) if provider is None else (error, provider)
                self.assertEqual(pe.classify_provider_error(*args).category, category)


class SanitizedMessageTests(unittest.TestCase):
    def test_sensitive_values_are_removed_from_provider_messages(self):
        key_suffix = "example" * 3
        token = "01234567" * 4
        for detail, sensitive_part in (
            ("sk-proj-" + key_suffix, key_suffix),
            ("Authorization: Bearer demo.payload", "demo.payload"),
            ("token=" + token, token),
            ("contact ops@example.com", "ops@example.com"),
        ):
            with self.subTest(detail=detail):
                error = status_error(401, {"error": {"message": f"Request rejected. {detail}"}})
                message = pe.sanitized_message(error)
                self.assertIn("Request rejected.", message)
                self.assertNotIn(sensitive_part, message)

    def test_long_messages_are_cut_and_absent_ones_are_none(self):
        self.assertLessEqual(len(pe.sanitized_message(status_error(500, {"message": "x " * 400}))), 240)
        self.assertIsNone(pe.sanitized_message(RuntimeError("raw text is not a provider message")))


def provider_502(category=None, status=None):
    error = {"code": "l1_provider_error", "message": "x"}
    if category is not None:
        error["provider"] = {"name": "openrouter", "model": "meta-llama/llama-guard-4-12b",
                             "category": category, "http_status": status, "retryable": category in pe.RETRYABLE}
    return TransportResponse(502, {}, json.dumps({"error": error}).encode())


class ClientTests(unittest.TestCase):
    def classify(self, response):
        return TernGuardClient._classify(response, 1.0)

    def test_billing_and_credentials_stop_the_instance(self):
        for category, status in ((pe.BILLING, 402), (pe.AUTH, 401), (pe.QUOTA, 429), (pe.MODEL_UNAVAILABLE, 404)):
            with self.subTest(category=category):
                outcome = self.classify(provider_502(category, status))
                self.assertEqual((outcome.kind, outcome.error_code), (SCOPE, f"l1_provider_{category}"))
                self.assertEqual(outcome.provider, {"name": "openrouter", "model": "meta-llama/llama-guard-4-12b",
                                                    "category": category, "http_status": status})

    def test_retryable_final_and_unrecognised_categories(self):
        cases = [
            # Load and outages are retried.
            ((pe.RATE_LIMIT, 429), TRANSIENT, "l1_provider_rate_limit", True),
            ((pe.UPSTREAM, 503), TRANSIENT, "l1_provider_upstream", True),
            ((pe.CONNECTION, None), TRANSIENT, "l1_provider_connection", True),
            # A rejected input fails only its turn.
            ((pe.INVALID_REQUEST, 400), FINAL, "l1_provider_invalid_request", True),
            # An older server without a category stays transient.
            ((), TRANSIENT, "l1_provider_error", False),
            # An unknown category is ignored.
            (("made_up", 418), TRANSIENT, "l1_provider_error", False),
        ]
        for args, kind, error_code, has_provider in cases:
            with self.subTest(args=args):
                outcome = self.classify(provider_502(*args))
                self.assertEqual((outcome.kind, outcome.error_code), (kind, error_code))
                self.assertEqual(outcome.provider is not None, has_provider)


class BackendRetryTests(unittest.TestCase):
    """The OpenAI SDK retries 429/5xx/connection failures and never a 401/402."""

    def backend(self, responses):
        calls = []

        def handler(request):
            calls.append(request)
            self.assertNotIn("sk-test", request.url.query.decode())
            return responses[min(len(calls), len(responses)) - 1]

        with mock.patch.dict(os.environ, {"TERNGUARD_API_MAX_RETRIES": "1"}):
            backend = OpenRouterBackend(api_key="sk-test")
        backend._client = backend._client.with_options(
            http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        return backend, calls

    def test_the_default_timeout_is_bounded(self):
        self.assertEqual(OpenRouterBackend(api_key="sk-test")._client.timeout, DEFAULT_L1_TIMEOUT_S)

    def test_billing_and_auth_are_sent_once(self):
        for status, body in ((402, OPENROUTER_402), (401, {"message": "User not found.", "code": 401})):
            with self.subTest(status=status):
                backend, calls = self.backend([httpx.Response(status, json={"error": body})])
                with self.assertRaises(openai.APIStatusError) as caught:
                    backend.complete("hi")
                self.assertEqual(len(calls), 1)
                self.assertEqual(pe.classify_provider_error(caught.exception).http_status, status)

    def test_an_upstream_failure_is_retried_within_the_budget(self):
        ok = httpx.Response(200, json={"id": "x", "object": "chat.completion", "created": 0, "model": "m",
                                       "choices": [{"index": 0, "finish_reason": "stop",
                                                    "message": {"role": "assistant", "content": "safe"}}]})
        backend, calls = self.backend([httpx.Response(502, json={"error": {"message": "x", "code": 502}}), ok])
        with mock.patch("time.sleep"):
            self.assertEqual(str(backend.complete("hi")), "safe")
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
