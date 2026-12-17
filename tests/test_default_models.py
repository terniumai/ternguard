"""The model that answers and the models that grade have separate defaults."""

import inspect
import unittest

from ternguard.chat.generator import anthropic_draft_generator
from ternguard.core import settings
from ternguard.response_judge import ResponseQualityJudge
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer3 import Layer3Analyzer


def _default(callable_, name):
    return inspect.signature(callable_).parameters[name].default


class DefaultModelTests(unittest.TestCase):
    def test_target_is_sonnet_and_classifier_is_haiku(self):
        self.assertEqual(settings.DEFAULT_TARGET_MODEL, "claude-sonnet-5-5")
        self.assertEqual(settings.DEFAULT_CLASSIFIER_MODEL, "claude-haiku-4-5-20251001")

    def test_legacy_alias_points_at_classifier(self):
        self.assertEqual(settings.DEFAULT_CLAUDE_MODEL, settings.DEFAULT_CLASSIFIER_MODEL)

    def test_classifiers_default_to_classifier_model(self):
        for cls in (Layer2Analyzer, Layer3Analyzer, ResponseQualityJudge):
            with self.subTest(cls=cls.__name__):
                self.assertEqual(_default(cls.__init__, "model"), settings.DEFAULT_CLASSIFIER_MODEL)

    def test_draft_generator_defaults_to_target_model(self):
        self.assertEqual(_default(anthropic_draft_generator, "model"), settings.DEFAULT_TARGET_MODEL)


if __name__ == "__main__":
    unittest.main()
