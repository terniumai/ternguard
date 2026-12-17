"""Provider health checks: configuration states, live outcomes, storage, and isolation from moderation."""

import os
import ssl
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import openai

from ternguard import provider_errors as pe
from ternguard import provider_health as ph
from ternguard.settings_store import SettingsStore
from tests.test_provider_errors import OPENROUTER_402, anthropic_error, httpx, status_error

KEY = "sk-or-v1-sentinel-secret-must-not-leak-0123456789"


def check(probe, *, envs=("FAKE_API_KEY",), package="json"):
    return ph.ProviderCheck("fake", "Fake", ("L1 guard",), "fake-model", envs, package, probe)


def raising(error):
    def probe(environ):
        raise error
    return probe


class RunCheckTests(unittest.TestCase):
    env = {"FAKE_API_KEY": KEY}

    def test_no_key_or_config_only_is_not_tested_and_not_called(self):
        cases = [({}, {}, False), (self.env, {"live": False}, True)]
        for env, kwargs, configured in cases:
            with self.subTest(configured=configured):
                probe = mock.Mock()
                result = ph.run_check(check(probe), env, **kwargs)
                self.assertEqual((result.status, result.configured, result.verified),
                                 (ph.NOT_TESTED, configured, False))
                if not configured:
                    self.assertIn("FAKE_API_KEY", result.action)
                probe.assert_not_called()

    def test_a_key_without_its_package_is_misconfigured(self):
        result = ph.run_check(check(mock.Mock(), package="not_installed"), self.env,
                              package_available=lambda name: False)
        self.assertEqual((result.status, result.configured), (ph.MISCONFIGURED, True))

    def test_a_working_provider_is_healthy(self):
        result = ph.run_check(check(lambda env: {"credits_remaining_usd": 12.5}), self.env)
        self.assertEqual((result.status, result.verified, result.category), (ph.HEALTHY, True, None))
        self.assertIsNotNone(result.latency_ms)
        self.assertTrue(result.checked_at)

    def test_live_failures_map_to_a_status(self):
        request = httpx.Request("POST", "https://x")
        cases = [
            (status_error(402, OPENROUTER_402), ph.UNAVAILABLE, pe.BILLING, 402),
            (status_error(401, {"message": "No auth credentials found", "code": 401}), ph.MISCONFIGURED, pe.AUTH, 401),
            (status_error(429, {"message": "Rate limit exceeded", "code": 429}), ph.DEGRADED, pe.RATE_LIMIT, 429),
            (status_error(404, {"message": "No endpoints found for x", "code": 404}), ph.MISCONFIGURED,
             pe.MODEL_UNAVAILABLE, 404),
            (anthropic_error(529, "overloaded_error", "Overloaded"), ph.UNAVAILABLE, pe.UPSTREAM, 529),
            (status_error(503, {"message": "No available providers", "code": 503}), ph.UNAVAILABLE, pe.UPSTREAM, 503),
            (openai.APITimeoutError(request=request), ph.UNAVAILABLE, pe.TIMEOUT, None),
            (openai.APIConnectionError(request=request), ph.UNAVAILABLE, pe.CONNECTION, None),
        ]
        for error, status, category, http_status in cases:
            with self.subTest(category=category, http_status=http_status):
                result = ph.run_check(check(raising(error)), self.env)
                self.assertEqual((result.status, result.category, result.http_status),
                                 (status, category, http_status))
                self.assertEqual(result.action, pe.MESSAGES[category])
                self.assertEqual(result.group, pe.GROUPS[category])

    def test_a_certificate_failure_is_its_own_reason_with_a_next_step(self):
        tls = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")
        wrapped = openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
        wrapped.__cause__ = tls
        for error in (tls, urllib.error.URLError(tls), wrapped):
            with self.subTest(error=type(error).__name__):
                result = ph.run_check(check(raising(error)), self.env)
                self.assertEqual((result.status, result.category, result.group),
                                 (ph.UNAVAILABLE, pe.CONNECTION, "Certificate"))
                self.assertIn("certifi", result.action)
                self.assertIn("SSL_CERT_FILE", result.action)

    def test_an_ordinary_connection_failure_stays_a_network_problem(self):
        result = ph.run_check(check(raising(urllib.error.URLError(ConnectionRefusedError(61, "refused")))), self.env)
        self.assertEqual((result.category, result.group, result.action),
                         (pe.CONNECTION, pe.GROUPS[pe.CONNECTION], pe.MESSAGES[pe.CONNECTION]))

    def test_the_urllib_probe_verifies_with_certifi_when_it_is_installed(self):
        import certifi

        with mock.patch.object(ph.ssl, "create_default_context", return_value="context") as create, \
                mock.patch.object(ph.urllib.request, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b"{}"
            ph._get_json("https://provider.example/key", {})
        create.assert_called_once_with(cafile=certifi.where())
        self.assertEqual(urlopen.call_args.kwargs["context"], "context")

    def test_the_urllib_probe_uses_the_default_bundle_without_certifi(self):
        with mock.patch.dict(sys.modules, {"certifi": None}), mock.patch.object(ph.urllib.request, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b"{}"
            ph._get_json("https://provider.example/key", {})
        self.assertIsNone(urlopen.call_args.kwargs["context"])

    def test_the_provider_message_is_kept_without_secrets(self):
        error = status_error(401, {"error": {"message": f"Invalid key {KEY}"}})
        result = ph.run_check(check(raising(error)), self.env)
        self.assertEqual(result.provider_message, "Invalid key [redacted]")
        self.assertNotIn(KEY, str(result.to_dict()))

    def test_a_low_balance_or_a_broken_secondary_model_is_degraded(self):
        low = ph.run_check(check(lambda env: {"credits_remaining_usd": 0.4}), self.env)
        self.assertEqual((low.status, low.category), (ph.DEGRADED, pe.BILLING))
        secondary = ph.run_check(check(lambda env: {"secondary_model": "m2", "secondary_category": pe.MODEL_UNAVAILABLE,
                                                    "secondary_http_status": 404}), self.env)
        self.assertEqual(secondary.status, ph.DEGRADED)
        self.assertIn("m2", secondary.action)

    def test_a_probe_failure_without_a_request_keeps_its_wording(self):
        failure = ph.ProbeFailure(pe.ProviderError(pe.INVALID_REQUEST), "ENDPOINT is not set")
        result = ph.run_check(check(raising(failure)), self.env)
        self.assertEqual((result.status, result.provider_message), (ph.MISCONFIGURED, "ENDPOINT is not set"))

    def test_run_checks_selects_providers(self):
        results = ph.run_checks(["openai", "anthropic"], {}, live=False)
        self.assertEqual([r.provider for r in results], ["openai", "anthropic"])
        with self.assertRaises(KeyError):
            ph.run_checks(["nope"], {}, live=False)

    def test_every_check_names_its_components(self):
        for item in ph.CHECKS:
            self.assertTrue(item.components and item.model, item.id)


class OpenRouterProbeTests(unittest.TestCase):
    """The real probe: free key and balance reads, then one 1-token call with retries off."""

    def test_an_exhausted_balance_reports_the_providers_own_402(self):
        reads = {"https://openrouter.ai/api/v1/key": {"data": {"usage": 25.0}},
                 "https://openrouter.ai/api/v1/credits": {"data": {"total_credits": 25, "total_usage": 25.0016}}}
        calls = []

        def handler(request):
            calls.append(request)
            self.assertEqual(request.headers["authorization"], f"Bearer {KEY}")
            return httpx.Response(402, json={"error": OPENROUTER_402})

        def fake_with_options(client, **kwargs):
            self.assertEqual(kwargs, {"max_retries": 0})
            return openai.OpenAI(api_key=KEY, base_url="https://openrouter.ai/api/v1", max_retries=0,
                                 http_client=httpx.Client(transport=httpx.MockTransport(handler)))

        with mock.patch.object(ph, "_get_json", side_effect=lambda url, headers: reads[url]), \
                mock.patch.object(openai.OpenAI, "with_options", fake_with_options):
            result = ph.run_check(ph.CHECKS_BY_ID["openrouter"], {"OPENROUTER_API_KEY": KEY})

        self.assertEqual(len(calls), 1)
        self.assertEqual((result.status, result.category, result.http_status), (ph.UNAVAILABLE, pe.BILLING, 402))
        self.assertIn("Insufficient credits", result.provider_message)
        self.assertNotIn(KEY, str(result.to_dict()))

    def test_a_rejected_key_stops_before_any_completion(self):
        def denied(url, headers):
            raise ph.HTTPFailure(401, {"error": {"message": "User not found.", "code": 401}})

        with mock.patch.object(ph, "_get_json", side_effect=denied), \
                mock.patch("ternguard.layer1.guard.OpenRouterBackend") as backend:
            result = ph.run_check(ph.CHECKS_BY_ID["openrouter"], {"OPENROUTER_API_KEY": KEY})

        backend.assert_not_called()
        self.assertEqual((result.status, result.category, result.http_status), (ph.MISCONFIGURED, pe.AUTH, 401))
        self.assertEqual(result.provider_message, "User not found.")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(Path(self.tmp.name) / "s.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_config_only_result_never_replaces_a_live_one(self):
        env = {"FAKE_API_KEY": KEY}
        live = ph.run_check(check(raising(status_error(402, OPENROUTER_402))), env)
        ph.save_results(self.store, [live])
        ph.save_results(self.store, [ph.run_check(check(mock.Mock()), env, live=False)])
        stored = ph.load_results(self.store)["fake"]
        self.assertEqual((stored["status"], stored["verified"]), (ph.UNAVAILABLE, True))


class IsolationTests(unittest.TestCase):
    def test_the_moderation_path_never_imports_health_checks(self):
        code = ("import sys, ternguard.api.service, ternguard.api.server, ternguard.layer1.guard, "
                "ternguard.layer2.l2_analyzer, ternguard.replay.engine; "
                "print('ternguard.provider_health' in sys.modules)")
        output = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                                cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHONPATH": "."})
        self.assertEqual(output.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
