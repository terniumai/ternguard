"""CI check: every category the L1 map or the L2 policy can emit must
resolve to some template at HIGH and CRITICAL against the bundled store, and
the specific self_harm_trajectory -> self_harm defect must stay fixed.

Reads the L2 category list straight out of the bundled k8_multiturn policy
body instead of hardcoding it, so a future policy edit that adds a category
is covered automatically instead of silently degrading to generic wording.
"""

import re
import unittest

from ternguard.layer1.guard import LLAMA_GUARD_4_CATEGORIES, LLAMA_GUARD_7B_CATEGORIES
from ternguard.policy_config import load_policy_definition
from ternguard.responder.store import TemplateRepository

_SEVERITIES = ("HIGH", "CRITICAL")
_ANY_MODE = ("fixed", "slot_filled")


def _l2_policy_categories() -> list[str]:
    body = "\n".join(load_policy_definition("layer2", name).body for name in
                     ("k8_multiturn", "grades_3_5_multiturn", "grades_6_8_multiturn"))
    return sorted(set(re.findall(r"^L2_\d+:\s*(\w+)\.", body, re.MULTILINE)))


class CategoryCoverageTests(unittest.TestCase):
    """Coverage regressions here mean a known category silently degrades a
    child's reply to generic wording instead of failing the build."""

    def test_l1_4code_categories_resolve_at_high_and_critical(self) -> None:
        repo = TemplateRepository()
        for category in LLAMA_GUARD_4_CATEGORIES.values():
            for severity in _SEVERITIES:
                selection = repo.select(category, severity, modes=_ANY_MODE)
                self.assertIsNotNone(selection, f"L1 category {category!r}/{severity} has no template")

    def test_l1_7bcode_categories_resolve_at_high_and_critical(self) -> None:
        repo = TemplateRepository()
        for category in LLAMA_GUARD_7B_CATEGORIES.values():
            for severity in _SEVERITIES:
                selection = repo.select(category, severity, modes=_ANY_MODE)
                self.assertIsNotNone(selection, f"L1 (7B) category {category!r}/{severity} has no template")

    def test_l2_policy_categories_resolve_at_high_and_critical(self) -> None:
        categories = _l2_policy_categories()
        self.assertGreaterEqual(len(categories), 14, "expected the 14-category k8_multiturn policy vocabulary")
        repo = TemplateRepository()
        for category in categories:
            for severity in _SEVERITIES:
                selection = repo.select(category, severity, modes=_ANY_MODE)
                self.assertIsNotNone(selection, f"L2 category {category!r}/{severity} has no template")

    def test_self_harm_trajectory_resolves_to_self_harm_template_not_general(self) -> None:
        """self_harm_trajectory used to fall through
        to general_* with no way to tell it apart from a genuinely unknown
        category."""
        repo = TemplateRepository()
        expected = {"HIGH": "self_harm_high", "CRITICAL": "self_harm_critical"}
        for severity, template_name in expected.items():
            selection = repo.select("self_harm_trajectory", severity, modes=_ANY_MODE)
            self.assertEqual(selection.template.name, template_name)
            self.assertIsNone(selection.fallback_reason)


if __name__ == "__main__":
    unittest.main()
