import inspect
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class AnthropicBoundTests(unittest.TestCase):
    """anthropic 2.x drops `temperature` from messages.create, so every L2 call raises TypeError."""

    def test_the_declared_requirement_stays_below_1(self):
        declared = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(declared, re.compile(r'^\s*"anthropic>=0\.40\.0,<1",', re.M))

    def test_the_installed_sdk_accepts_temperature(self):
        try:
            from anthropic.resources.messages import AsyncMessages
        except ImportError:
            self.skipTest("anthropic is not installed")
        self.assertIn("temperature", inspect.signature(AsyncMessages.create).parameters)


if __name__ == "__main__":
    unittest.main()
