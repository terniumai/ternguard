"""The changelog section for the packaged version can be published as the GitHub Release text."""

import re
import unittest
from pathlib import Path

from tools.pypi_readme import rewrite

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
PACKAGED = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
# A release candidate rehearses the release it is named after and shares its section.
VERSION = re.match(r"\d+(?:\.\d+)*", PACKAGED).group(0)


def _release_notes(version: str) -> str:
    # Same rule as the "Extract release notes" step in .github/workflows/release.yml.
    lines, on = [], False
    for line in CHANGELOG.splitlines():
        if line.startswith(f"## [{version}]"):
            on = True
        elif on and line.startswith("## "):
            break
        elif on and not re.match(r"\[.*\]: http", line):
            lines.append(line)
    return "\n".join(lines).strip()


class ReleaseNotesTests(unittest.TestCase):
    def test_packaged_version_has_one_section_with_entries(self):
        self.assertEqual(len(re.findall(rf"^## \[{re.escape(VERSION)}\]", CHANGELOG, re.M)), 1)
        self.assertRegex(_release_notes(VERSION), r"(?m)^- ")

    def test_section_fits_a_github_release(self):
        self.assertLessEqual(len(_release_notes(VERSION).encode("utf-8")), 125_000)

    def test_section_ends_with_known_issues(self):
        headings = re.findall(r"(?m)^### (.+)$", _release_notes(VERSION))
        self.assertEqual(headings[-1], "Known issues")

    def test_links_are_absolute_once_pinned_to_the_tag(self):
        out = rewrite(_release_notes(VERSION), f"v{VERSION}")
        self.assertEqual(re.findall(r"\]\((?!https?:|#|mailto:)[^)]+\)", out), [])


if __name__ == "__main__":
    unittest.main()
