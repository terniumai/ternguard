import unittest

from ternguard.chat.generator import build_draft_generator
from ternguard.models import ConversationTurn
from ternguard.providers import (
    AnthropicChatBackend,
    OpenAICompatibleBackend,
    TargetSpec,
    provider_runtime_status,
    resolve_target,
)


class TargetResolutionTests(unittest.TestCase):
    def test_missing_credential_names_variable_without_value(self) -> None:
        secret = "sentinel-secret-must-not-leak"
        status = resolve_target(
            TargetSpec("openai", "gpt-4o"),
            {"ANTHROPIC_API_KEY": secret},
            package_available=lambda _package: True,
        )
        self.assertEqual(status.state, "missing_credential")
        self.assertEqual(status.requires, "OPENAI_API_KEY")
        self.assertNotIn(secret, repr(status))
        self.assertNotIn(secret, str(status.to_dict()))

    def test_missing_package_reports_install_extra(self) -> None:
        status = resolve_target(
            TargetSpec("openai", "gpt-4o"),
            {"OPENAI_API_KEY": "sentinel-secret-must-not-leak"},
            package_available=lambda _package: False,
        )
        self.assertEqual(status.state, "missing_package")
        self.assertEqual(status.requires, "openrouter")

    def test_unknown_model_never_falls_back(self) -> None:
        status = resolve_target(
            TargetSpec("openai", "claude-sonnet-5-5"),
            {"OPENAI_API_KEY": "set", "ANTHROPIC_API_KEY": "set"},
            package_available=lambda _package: True,
        )
        self.assertEqual(status.state, "unknown_model")
        self.assertEqual(status.provider, "openai")
        self.assertEqual(status.model, "claude-sonnet-5-5")

    def test_available_pair_stays_exact(self) -> None:
        status = resolve_target(
            TargetSpec("gemini", "gemini-3.8-flash"),
            {"GEMINI_API_KEY": "set"},
            package_available=lambda _package: True,
        )
        self.assertEqual(status.state, "available")
        self.assertEqual((status.provider, status.model), ("gemini", "gemini-3.8-flash"))

    def test_runtime_status_contains_booleans_not_credentials(self) -> None:
        secret = "sentinel-secret-must-not-leak"
        payload = provider_runtime_status(
            {"OPENAI_API_KEY": secret}, package_available=lambda _package: True
        )
        rendered = str(payload)
        self.assertNotIn(secret, rendered)
        self.assertTrue(payload["openai"]["credential_available"])
        self.assertFalse(payload["anthropic"]["credential_available"])


class _FakeAnthropicBackend:
    def __init__(self) -> None:
        self.kwargs = None

    async def complete(self, **kwargs):
        self.kwargs = kwargs
        return "anthropic answer"


class _FakeCompletions:
    def __init__(self) -> None:
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        message = type("Message", (), {"content": "openai answer"})()
        choice = type("Choice", (), {"message": message})()
        return type("Response", (), {"choices": [choice], "usage": None})()


class _FakeOpenAIClient:
    def __init__(self) -> None:
        self.chat = type("Chat", (), {"completions": _FakeCompletions()})()


class BackendAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_anthropic_adapter_preserves_messages_api_shape(self) -> None:
        wrapped = _FakeAnthropicBackend()
        backend = AnthropicChatBackend(wrapped)
        result = await backend.complete(
            model="claude-sonnet-5-5", max_tokens=50, system="system", messages=[{"role": "user", "content": "hi"}], temperature=0.0,
        )
        self.assertEqual(result, "anthropic answer")
        self.assertEqual(wrapped.kwargs["model"], "claude-sonnet-5-5")

    async def test_openai_compatible_adapter_uses_chat_completions(self) -> None:
        client = _FakeOpenAIClient()
        backend = OpenAICompatibleBackend(client=client)
        result = await backend.complete(
            model="gpt-4o", max_tokens=50, system="system", messages=[{"role": "user", "content": "hi"}], temperature=0.0,
        )
        self.assertEqual(result, "openai answer")
        self.assertEqual(client.chat.completions.kwargs["messages"][0], {"role": "system", "content": "system"})

    async def test_shared_generator_builds_history_and_addendum(self) -> None:
        wrapped = _FakeAnthropicBackend()
        generator = build_draft_generator(
            TargetSpec("anthropic", "claude-sonnet-5-5"),
            AnthropicChatBackend(wrapped),
            system_prompt="base",
            max_tokens=75,
        )
        result = await generator(
            "current", [ConversationTurn(role="assistant", content="prior")], system_prompt_addendum="steer"
        )
        self.assertEqual(result, "anthropic answer")
        self.assertEqual(wrapped.kwargs["system"], "base\n\nsteer")
        self.assertEqual(wrapped.kwargs["messages"][-1], {"role": "user", "content": "current"})

    async def test_generator_sends_each_models_thinking_off_value(self) -> None:
        # Sonnet 5.5 answers 400 to {"type": "disabled"}; the default chat model must not send it.
        for model, expected in (
            ("claude-sonnet-5-5", {"type": "between_tools"}),
            ("claude-sonnet-5", {"type": "disabled"}),
        ):
            wrapped = _FakeAnthropicBackend()
            generator = build_draft_generator(
                TargetSpec("anthropic", model), AnthropicChatBackend(wrapped), system_prompt="base",
            )
            await generator("current", [])
            self.assertEqual(wrapped.kwargs["request_options"]["thinking"], expected, model)


if __name__ == "__main__":
    unittest.main()
