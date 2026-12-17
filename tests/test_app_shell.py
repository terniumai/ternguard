"""Application shell: the document around every screen, the shell data React draws, and the brand files."""

import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from ternguard.app import _html
from ternguard.ui import brand
from ternguard.ui.page_mount import mount
from ternguard.ui.shell_view import shell_view
from ternguard.ui.static_assets import STATIC_ASSETS
from tests.test_static_assets import AppCase, mounted_view

ROOT = Path(__file__).resolve().parent.parent
_BRAND_FILE = re.compile(r"tern(?:guard|ium)-(?:logo|mark)[\w-]*\.(?:svg|png)")
_SHELL = re.compile(r'<script type="application/json" id="operator-shell-data">(.*?)</script>', re.S)
# Markup a Python renderer would write; a page is now the document head, the mount and the shell data.
_LEGACY = re.compile(r"<(?:header|main|section|form|table|details|nav|footer|h1|h2|button|select)[\s>]")

# Every GET page of the dashboard, plus paths that answer not found.
PAGES = ("/", "/runs", "/runs/run-seeded", "/runs/missing", "/sessions", "/sessions/missing", "/integrate",
         "/configuration", "/run", "/no-such-page")


def shell_of(page: str) -> dict:
    return json.loads(_SHELL.search(page).group(1))


def _pictured(picture: dict) -> set[str]:
    return {source["src"] for source in picture["sources"]} | {picture["img"]["src"]}


class BrandTests(unittest.TestCase):
    def test_only_the_brand_module_names_a_logo_file(self):
        allowed = {ROOT / "ternguard" / "ui" / "brand.py", ROOT / "ternguard" / "ui" / "static_assets.py"}
        for path in (ROOT / "ternguard").rglob("*.py"):
            if path not in allowed:
                self.assertIsNone(_BRAND_FILE.search(path.read_text(encoding="utf-8")), path)

    def test_every_file_the_brand_names_is_in_the_static_table(self):
        markup = brand.favicon_links() + brand.mark() + brand.footer()
        names = set(re.findall(r'"/static/([^"?]+)', markup))
        names |= {src.removeprefix("/static/").split("?")[0]
                  for src in _pictured(brand.header_logo()) | _pictured(brand.footer_data()["logo"])}
        self.assertEqual(len(names), 7)
        self.assertLessEqual(names, set(STATIC_ASSETS))

    def test_header_logo_switches_with_the_theme_and_the_width(self):
        logo = brand.header_logo()
        self.assertEqual(logo["img"]["alt"], "ternguard")
        self.assertRegex(logo["img"]["src"], r"ternguard-logo-light\.svg")
        media = {source["media"]: source["src"] for source in logo["sources"]}
        self.assertRegex(media["(prefers-color-scheme: dark)"], r"ternguard-logo-dark\.svg")
        self.assertRegex(media["(max-width: 639px)"], r"ternguard-mark-light\.svg")

    def test_only_a_final_release_links_to_its_tag(self):
        self.assertEqual([brand.release_ref(v) for v in ("0.1.0", "1.2", "0.1.0rc1", "0.2.0.dev3", "")],
                         ["v0.1.0", "v1.2", "main", "main", "main"])

    def test_guide_links_point_at_the_checkout_or_the_release_tag_in_the_repository(self):
        declared = re.search(r'^Repository = "([^"]+)"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
        self.assertEqual(declared.group(1), brand.REPOSITORY_URL)
        self.assertEqual(brand.guide_url("docs/run-guide.md"), "/guides/docs/run-guide.md")
        with patch.object(brand, "guide_root", lambda: None):
            version = brand.package_version()
            ref = f"v{version}" if version and version.replace(".", "").isdigit() else "main"
            self.assertEqual(brand.guide_url("docs/run-guide.md"),
                             f"{brand.repository_url()}/blob/{ref}/docs/run-guide.md")
        guides = {guide["href"] for guide in brand.footer_data()["guides"]}
        for _, path in brand.GUIDES:
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertIn(brand.guide_url(path), guides)
            self.assertIn(f'href="{brand.guide_url(path)}"', brand.footer())
        self.assertNotIn("<nav", brand.footer(guides=False))


class DocumentTests(unittest.TestCase):
    def test_the_document_is_the_head_the_mount_and_the_shell_data(self):
        page = _html("Results <x>", mount("message", {"title": "t"}, "token")).decode("utf-8")
        self.assertIn("<title>Results &lt;x&gt; - ternguard</title>", page)
        self.assertIn(brand.favicon_links(), page)
        self.assertIn('<div id="operator-app"></div>', page)
        self.assertEqual(shell_of(page), json.loads(json.dumps(shell_view("/"))))
        self.assertIsNone(_LEGACY.search(page))
        self.assertNotIn("<script>", page)
        self.assertNotIn("app.css", page)


class UnknownPageTests(AppCase):
    def test_unknown_pages_are_a_not_found_message_with_no_current_entry(self):
        for path in ("/no-such-page", "/run"):
            reply = self.get(path)
            self.assertEqual(reply.status, 404, path)
            self.assertFalse(any(item["current"] for item in shell_of(reply.text)["menu"]), path)
            self.assertEqual(mounted_view(reply.text)["screen"], "message", path)


class ShellTests(AppCase):
    def setUp(self):
        super().setUp()
        self.seed_run()

    def test_every_page_mounts_one_screen_inside_the_same_shell_and_no_legacy_markup(self):
        shells = set()
        for path in PAGES:
            page = self.get(path).text
            self.assertIn('<div id="operator-app"></div>', page, path)
            self.assertIn(mounted_view(page)["screen"], page, path)
            self.assertIsNone(_LEGACY.search(page), path)
            self.assertNotIn("<script>", page, path)
            shell = shell_of(page)
            shells.add(json.dumps({**shell, "menu": [{**item, "current": False} for item in shell["menu"]]}))
            self.assertLessEqual(sum(item["current"] for item in shell["menu"]), 1, path)
        self.assertEqual(len(shells), 1)
        shell = json.loads(shells.pop())
        self.assertEqual(shell["logo"], brand.header_logo())
        self.assertEqual(shell["footer"], brand.footer_data())

    def test_brand_files_named_by_a_page_are_served(self):
        shell = shell_of(self.get("/configuration").text)
        urls = _pictured(shell["logo"]) | _pictured(shell["footer"]["logo"])
        urls |= set(re.findall(r'href="(/static/brand/[^"]+)"', brand.favicon_links()))
        self.assertEqual(len(urls), 7)
        for url in urls:
            reply = self.get(url)
            self.assertEqual(reply.status, 200, url)
            self.assertRegex(reply.headers["content-type"], r"^image/(svg\+xml|png)$")

    def menu(self, path):
        shell = shell_of(self.get(path).text)
        return [item["label"] for item in shell["menu"]], [item["label"] for item in shell["menu"] if item["current"]]

    def test_the_menu_has_five_entries_and_marks_nested_pages(self):
        labels = ["Get started", "Results", "Live chats", "Integrate", "Configuration"]
        for path, active in (("/", "Get started"), ("/runs", "Results"), ("/runs/abc", "Results"),
                             ("/integrate", "Integrate"), ("/sessions", "Live chats"), ("/sessions/abc", "Live chats"),
                             ("/configuration", "Configuration")):
            self.assertEqual(self.menu(path), (labels, [active]), path)
        for path in ("/no-such-page", "/run"):
            self.assertEqual(self.menu(path), (labels, []), path)


if __name__ == "__main__":
    unittest.main()
