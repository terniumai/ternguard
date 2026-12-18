"""Links resolve, and the package data covers the files the dashboard serves.

The wheel and the image carry no ``docs/`` or ``examples/``, so the dashboard links repository URLs built
from repository paths. A path that does not exist in the tree is a dead link in every install.
"""

import fnmatch
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent


def _repository_files() -> tuple[str, ...]:
    """Include pending additions and omit ignored local artifacts and pending deletions."""
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.md", "examples/*.py"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return tuple(name for name in result.stdout.splitlines() if (ROOT / name).is_file())


GUIDE_FILES = _repository_files()
DOCUMENTS = tuple(name for name in GUIDE_FILES if name.endswith(".md") and not name.startswith("ternguard/policy_configs/"))
# github.com resolves these against the repository URL, not the tree.
_SITE_RELATIVE = ("../../security",)

_REPO_PATH = re.compile(r"""["']((?:docs|examples)/[\w./-]+\.(?:md|py))["']""")
_MD_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_REFERENCE_DESTINATION = re.compile(r"^ {0,3}\[[^\]]+\]:\s*<?([^>\s]+)", re.MULTILINE)
_HTML_SRC = re.compile(r"""(?:src|srcset)=["']([^"']+)["']""")
_HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^(`{3,}|~{3,})")
_EXTERNAL = ("http://", "https://", "mailto:")
_CITATION_LABEL = re.compile(r"\[citations\s*#(\d+)\]")


def _prose(text: str) -> list[str]:
    """Lines outside fenced code blocks: a '#' or a bracket inside a fence is not Markdown."""
    lines, fence = [], None
    for line in text.splitlines():
        marker = _FENCE.match(line.strip())
        if marker and fence is None:
            fence = marker.group(1)
        elif marker and line.strip().startswith(fence):
            fence = None
        elif fence is None:
            lines.append(line)
    return lines


def _anchors(path: Path) -> set[str]:
    """Heading anchors as GitHub builds them, numbered when a heading repeats."""
    seen: dict[str, int] = {}
    anchors = set()
    for line in _prose(path.read_text(encoding="utf-8")):
        match = _HEADING.match(line)
        if not match:
            continue
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", match.group(1)).replace("`", "")
        slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    return anchors


def _covered(relative: str, pattern: str) -> bool:
    # Segment by segment, as setuptools globs: "*" does not cross a folder.
    parts, wanted = relative.split("/"), pattern.split("/")
    return len(parts) == len(wanted) and all(fnmatch.fnmatch(a, b) for a, b in zip(parts, wanted))


def _targets(path: Path) -> list[str]:
    prose = "\n".join(_prose(path.read_text(encoding="utf-8")))
    return _MD_LINK.findall(prose) + _HTML_SRC.findall(prose) + _REFERENCE_DESTINATION.findall(prose)


class LinkedRepositoryPathTests(unittest.TestCase):
    def test_every_path_the_dashboard_links_exists(self):
        found = set()
        for source in sorted((ROOT / "ternguard" / "ui").glob("*.py")):
            found.update(_REPO_PATH.findall(source.read_text(encoding="utf-8")))
        # A scan that finds nothing would pass for the wrong reason.
        self.assertTrue({"docs/integration-guide.md", "docs/deployment-guide.md", "docs/api-contract.md",
                         "docs/category-reference.md", "docs/run-guide.md", "examples/moderate_http.py"} <= found)
        missing = sorted(path for path in found if not (ROOT / path).is_file())
        self.assertEqual(missing, [])

    def test_integrate_guide_paths_and_anchors_exist(self):
        from ternguard.ui import integrate_page

        with patch.object(integrate_page, "guide_url", side_effect=lambda path: path):
            view = integrate_page.integrate_view(endpoint="http://127.0.0.1:8767", environ={})
        for link in view["links"].values():
            with self.subTest(href=link["href"]):
                file_part, _, anchor = link["href"].partition("#")
                path = ROOT / file_part
                self.assertTrue(path.is_file())
                if anchor:
                    self.assertIn(anchor, _anchors(path))


class DocumentLinkTests(unittest.TestCase):
    def test_relative_links_and_anchors_resolve(self):
        broken = []
        self.assertIn("docs/run-guide.md", DOCUMENTS)
        for name in DOCUMENTS:
            document = ROOT / name
            for target in _targets(document):
                if target.startswith(_EXTERNAL) or target.startswith(_SITE_RELATIVE):
                    continue
                file_part, _, anchor = target.partition("#")
                linked = (document.parent / file_part).resolve() if file_part else document
                if not linked.exists():
                    broken.append(f"{name}: {target} (no such path)")
                elif anchor and linked.suffix == ".md" and anchor not in _anchors(linked):
                    broken.append(f"{name}: {target} (no such heading)")
        self.assertEqual(broken, [])

    def test_every_document_is_reachable_from_the_readme(self):
        # Agent instructions and GitHub templates are found by their tools, not by readers.
        tooling = ("AGENTS.md", "CLAUDE.md", ".claude/", ".github/")
        reached, queue = set(), ["README.md"]
        while queue:
            name = queue.pop()
            if name in reached:
                continue
            reached.add(name)
            document = ROOT / name
            for target in _targets(document):
                file_part = target.partition("#")[0]
                if not file_part or target.startswith(_EXTERNAL) or not file_part.endswith(".md"):
                    continue
                linked = (document.parent / file_part).resolve()
                if linked.is_file() and linked.is_relative_to(ROOT):
                    queue.append(linked.relative_to(ROOT).as_posix())
        orphans = [name for name in DOCUMENTS if name not in reached and not name.startswith(tooling)]
        self.assertEqual(orphans, [])

    def test_doc_citations_target_numbered_citation_headings(self):
        citation_page = ROOT / "docs" / "citations.md"
        actual = _anchors(citation_page)
        references = []
        for name in GUIDE_FILES:
            if not name.endswith(".md"):
                continue
            text = (ROOT / name).read_text(encoding="utf-8")
            references.extend((name, number) for number in _CITATION_LABEL.findall(text))
        self.assertTrue(references, "citation scan should find documentation references")
        self.assertTrue({"1", "2", "3"} <= actual)
        missing = sorted(f"{name}: citations.md#{number}" for name, number in references if number not in actual)
        self.assertEqual(missing, [])

    def test_bundled_policies_and_examples_carry_no_citations(self):
        # Sources are credited in docs/citations.md; policy text goes to the model.
        citing = re.compile(r"arxiv|doi\.org|citations\.md|childsafe|synbullying|food noise|false safety", re.IGNORECASE)
        files = [*(ROOT / "ternguard/policy_configs").rglob("*.*"), *(ROOT / "ternguard/example_transcripts").glob("*.json")]
        self.assertGreater(len(files), 50)
        self.assertEqual([p.name for p in files if citing.search(p.read_text(encoding="utf-8"))], [])

    def test_logo_is_the_vendored_regular_lockup_in_both_themes(self):
        for name in ("README.md", "QUICKSTART.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn('src="ternguard/static/brand/ternguard-logo-light.svg"', text, name)
            self.assertIn('srcset="ternguard/static/brand/ternguard-logo-dark.svg"', text, name)
            self.assertNotIn("endorsed", text.lower(), name)

    def test_dashboard_links_into_the_quickstart_hit_a_heading(self):
        from ternguard.ui import start_page

        name, _, anchor = start_page.CHAT_GUIDE.partition("#")
        self.assertIn(anchor, _anchors(ROOT / name))

    def test_quickstart_powershell_lines_run_as_written(self):
        text = (ROOT / "QUICKSTART.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```powershell\n(.*?)```", text, re.DOTALL)
        programs = [line for block in blocks for line in block.splitlines() if "\\Scripts\\" in line]
        self.assertGreater(len(programs), 6)
        # PowerShell runs a quoted path only after the call operator.
        self.assertEqual([line for line in programs if "-m venv" not in line and not line.startswith('& "$HOME\\')], [])
        inline = re.findall(r"`([^`\n]*\\Scripts\\[^`\n]*)`", "\n".join(_prose(text)))
        self.assertEqual([code for code in inline if code.startswith("$HOME")], [])

    def test_quickstart_separates_installing_from_saving_keys(self):
        text = (ROOT / "QUICKSTART.md").read_text(encoding="utf-8")
        install, keys = text.index("### Option B: install with pip"), text.index("### Save your keys")
        self.assertLess(install, keys)
        self.assertIn("**After installing with uv or pip, save your keys:**", text[keys:])
        self.assertNotIn("uvx", text)
        # The full-path route covers every command of the first run.
        for command in ("--version", "info", "setup", "start", "chat"):
            self.assertIn(f'& "$HOME\\ternguard-env\\Scripts\\ternguard.exe" {command}\n', text, command)

    def test_readme_points_to_the_quickstart_without_repeating_its_steps(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("(QUICKSTART.md)", readme[:readme.index("## Why this exists")])
        for step in ("git clone", "python3 -m venv", "cp .env.example"):
            self.assertNotIn(step, readme, step)


@unittest.skipIf(sys.version_info < (3, 11), "tomllib needs Python 3.11")
class PackageDataTests(unittest.TestCase):
    FOLDERS = ("static", "static/operator", "static/brand", "static/fonts", "example_transcripts")

    def test_package_data_covers_every_served_file(self):
        import tomllib

        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = project["tool"]["setuptools"]["package-data"]["ternguard"]
        uncovered = []
        for folder in self.FOLDERS:
            for path in sorted((ROOT / "ternguard" / folder).iterdir()):
                relative = path.relative_to(ROOT / "ternguard").as_posix()
                if path.is_dir():
                    # Package-data globs are not recursive: a new subfolder ships nothing until it is named.
                    if relative not in self.FOLDERS:
                        uncovered.append(f"{relative}/ (folder not named in package-data)")
                elif path.name != ".DS_Store" and not any(_covered(relative, p) for p in patterns):
                    uncovered.append(relative)
        self.assertEqual(uncovered, [])

    def test_image_needs_no_node_and_starts_the_dashboard(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertNotRegex(dockerfile.lower(), r"\b(node|npm|nvm)\b")
        self.assertIn('CMD ["ternguard-app", "--host", "0.0.0.0"]', dockerfile)
        import tomllib

        scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
        self.assertEqual(scripts["ternguard-app"], "ternguard.app:main")
        self.assertEqual(scripts["ternguard-api"], "ternguard.api.server:main")


if __name__ == "__main__":
    unittest.main()
