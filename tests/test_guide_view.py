"""Guides served from the source checkout: which paths, how links resolve, and the Markdown the screen gets."""

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote
from unittest import mock

from ternguard import app_features
from ternguard.ui import brand
from ternguard.ui.guide_view import guide_view, plain_text
from tests import operator_view_fixtures as fx
from tests.test_docs_links import GUIDE_FILES, _anchors
from tests.test_operator_view_contracts import JSON, request
from tests.test_static_assets import mounted_view

ROOT = Path(__file__).resolve().parent.parent


def _checkout(root: Path):
    return mock.patch.object(brand, "guide_root", lambda: root.resolve())


def _blocks(markdown: str) -> list:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "docs").mkdir()
        (root / "docs" / "page.md").write_text(markdown, encoding="utf-8")
        with _checkout(root):
            return guide_view("docs/page.md")["blocks"]


def _walk(blocks):
    for block in blocks:
        yield block
        yield from _walk(block.get("blocks", []))
        for item in block.get("items", []):
            yield from _walk(item)


def _links(nodes):
    for node in nodes:
        if node["type"] == "link":
            yield node["href"]
        yield from _links(node.get("content", []))


def _all_links(blocks):
    for block in _walk(blocks):
        for key in ("content", "summary"):
            yield from _links(block.get(key, []))
        for cell in block.get("head", []):
            yield from _links(cell)
        for row in block.get("rows", []):
            for cell in row:
                yield from _links(cell)


class GuideUrlTests(unittest.TestCase):
    def test_a_checkout_serves_its_guides_and_an_install_links_the_release_tag(self):
        with mock.patch.object(brand, "package_version", lambda: "9.9.9"):
            with _checkout(ROOT):
                self.assertEqual(brand.guide_url("docs/category-reference.md"), "/guides/docs/category-reference.md")
                self.assertEqual(brand.guide_url("docs/integration-guide.md#policies"),
                                 "/guides/docs/integration-guide.md#policies")
                self.assertEqual(brand.guide_url("examples/moderate_http.py"), "/guides/examples/moderate_http.py")
                # Not a guide, so not served, even though the checkout has it.
                self.assertEqual(brand.guide_url("ternguard/app.py"),
                                 f"{brand.repository_url()}/blob/v9.9.9/ternguard/app.py")
            with mock.patch.object(brand, "guide_root", lambda: None):
                self.assertEqual(brand.guide_url("docs/integration-guide.md#policies"),
                                 f"{brand.repository_url()}/blob/v9.9.9/docs/integration-guide.md#policies")

    def test_this_checkout_is_found_without_configuration(self):
        self.assertEqual(brand.guide_root(), ROOT)

    def test_only_guides_are_servable(self):
        for path in ("docs/category-reference.md", "docs/nested/page.md", "README.md", "examples/moderate_http.py"):
            self.assertTrue(brand.servable_guide(path), path)
        for path in ("", "docs", "docs/../pyproject.toml", "../docs/run-guide.md", "/docs/run-guide.md",
                     "docs//run-guide.md", "docs\\run-guide.md", "docs/./run-guide.md", ".env", "CLAUDE.local.md",
                     "pyproject.toml", "docs/nested/x.json", "examples/sub/x.py", "ternguard/app.py"):
            self.assertFalse(brand.servable_guide(path), path)

    def test_a_link_out_of_the_checkout_is_not_served(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            (root / "docs").mkdir()
            (Path(outside) / "secret.md").write_text("# Secret\n", encoding="utf-8")
            link = root / "docs" / "linked"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 1314:
                    raise
                # A directory junction exercises the same escape check on
                # Windows without Developer Mode or symlink privileges.
                import _winapi

                _winapi.CreateJunction(outside, str(link))
            with _checkout(root):
                self.assertIsNone(brand.local_guide("docs/linked/secret.md"))
                self.assertIsNone(guide_view("docs/linked/secret.md"))
                self.assertIsNone(guide_view("docs/missing.md"))


class MarkdownTests(unittest.TestCase):
    def test_a_line_ending_in_two_spaces_breaks_and_one_newline_does_not(self):
        content = _blocks("one  \ntwo\nthree\n")[0]["content"]
        self.assertEqual(content, [{"type": "text", "text": "one"}, {"type": "break"},
                                   {"type": "text", "text": "two three"}])

    def test_raw_html_and_images_reach_the_screen_as_words(self):
        content = _blocks('Say <b onclick="x()">hi</b> ![logo](https://example.org/l.png).\n')[0]["content"]
        self.assertEqual(content, [{"type": "text", "text": 'Say <b onclick="x()">hi</b> logo.'}])

    def test_underscores_inside_words_are_not_emphasis(self):
        content = _blocks("Set `x` in policy_configs and _this_ only.\n")[0]["content"]
        self.assertEqual([node["type"] for node in content], ["text", "code", "text", "em", "text"])
        self.assertEqual(content[2]["text"], " in policy_configs and ")

    def test_links_resolve_against_the_guide_and_web_links_stay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs" / "nested").mkdir(parents=True)
            (root / "examples").mkdir()
            (root / "README.md").write_text("# Read me\n", encoding="utf-8")
            (root / "examples" / "a.py").write_text("", encoding="utf-8")
            (root / "docs" / "nested" / "page.md").write_text(
                "[a](../../README.md) [b](../../examples/a.py#L1) [c](/README.md) [d](../../pyproject.toml) "
                "[e](https://example.org) [f](#here) [g](../../../outside.md) [h](mailto:x@example.org)\n",
                encoding="utf-8")
            with _checkout(root):
                blocks = guide_view("docs/nested/page.md")["blocks"]
        repo = brand.repository_url()
        self.assertEqual(list(_all_links(blocks)), [
            "/guides/README.md", "/guides/examples/a.py#L1", "/guides/README.md", f"{repo}/blob/main/pyproject.toml",
            "https://example.org", "#here", "../../../outside.md", "mailto:x@example.org"])


class CheckoutGuideTests(unittest.TestCase):
    """The real docs: served guides render, and GitHub links land on dashboard headings."""

    LINKED = ("docs/category-reference.md", "docs/run-guide.md", "docs/api-contract.md",
              "docs/integration-guide.md", "docs/deployment-guide.md", "docs/citations.md")

    def test_heading_ids_match_the_anchors_github_builds(self):
        for path in self.LINKED:
            with self.subTest(path=path):
                view = guide_view(path)
                ids = {block["id"] for block in _walk(view["blocks"]) if block["type"] == "heading"}
                self.assertEqual(ids, _anchors(ROOT / path) - {view["title"].lower().replace(" ", "-")})

    def test_all_served_markdown_links_and_fragments_resolve(self):
        pages = {path: guide_view(path) for path in GUIDE_FILES if brand.servable_guide(path)}
        ids = {path: {block["id"] for block in _walk(view["blocks"]) if block["type"] == "heading"}
               for path, view in pages.items()}
        broken = []
        checked = 0
        for source, view in pages.items():
            for href in _all_links(view["blocks"]):
                if href.startswith("#"):
                    target, anchor = source, href[1:]
                elif href.startswith(brand.GUIDE_ROUTE):
                    target, _, anchor = href[len(brand.GUIDE_ROUTE):].partition("#")
                    target = unquote(target)
                else:
                    continue
                self.assertIn(target, pages, f"{source}: {href}")
                if anchor:
                    checked += 1
                    if target not in ids or anchor not in ids[target]:
                        broken.append(f"{source}: {href}")
        self.assertGreater(checked, 50)
        self.assertEqual(broken, [])

    def test_the_title_comes_from_the_first_heading(self):
        view = guide_view("docs/category-reference.md")
        self.assertEqual(view["title"], "Category reference")
        self.assertNotEqual(view["blocks"][0]["type"], "heading")
        self.assertIn("checks for", plain_text(view["blocks"][0]["content"]))


class GuideRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = fx.make_app(Path(tmp.name), restricted=False)

    def test_a_guide_mounts_the_guide_screen_and_answers_json(self):
        status, cache, page = request(self, self.app, "GET", "/guides/docs/category-reference.md")
        self.assertEqual((status, cache), (200, "no-store"))
        mounted = mounted_view(page)
        self.assertEqual(mounted["screen"], "guide")
        self.assertEqual(mounted["view"], guide_view("docs/category-reference.md"))
        status, _, body = request(self, self.app, "GET", "/guides/docs/category-reference.md", headers=JSON)
        self.assertEqual((status, json.loads(body)["title"]), (200, "Category reference"))

    def test_other_files_are_not_found(self):
        for path in ("/guides/pyproject.toml", "/guides/docs/../pyproject.toml", "/guides/docs/%2E%2E/pyproject.toml",
                     "/guides/ternguard/app.py", "/guides/docs/no-such-guide.md", "/guides/"):
            with self.subTest(path=path):
                status, _, page = request(self, self.app, "GET", path)
                self.assertEqual(status, 404)
                self.assertEqual(mounted_view(page)["screen"], "message")

    def test_guides_are_a_core_route(self):
        self.assertTrue(app_features.is_core("GET", "/guides/docs/run-guide.md"))
        self.assertEqual(brand.GUIDE_ROUTE, "/guides/")
        self.assertEqual(request(self, self.app, "GET", "/guides/docs/run-guide.md")[0], 200)


class GuideGoldenTests(unittest.TestCase):
    def test_every_guide_view_equals_its_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            views = fx.guide_views(Path(tmp))
        self.assertEqual(sorted(views), sorted(fx.GUIDE_NAMES))
        for name, value in views.items():
            with self.subTest(fixture=name):
                self.assertEqual(fx.dump(value), fx.golden_text(name))


if __name__ == "__main__":
    unittest.main()
