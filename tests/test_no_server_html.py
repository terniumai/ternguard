"""Python writes data for the operator pages; only the document and the brand write markup."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "ternguard"
# The page document and its mount, and the brand pictures (the chat page uses them).
# The guide parser only reads the tags a Markdown file may hold; it writes blocks, not markup.
ALLOWED = {"ui/page_mount.py", "ui/brand.py", "ui/guide_view.py"}
_TAG = re.compile(
    r"</?(?:a|article|aside|b|body|br|button|caption|code|details|dd|div|dl|dt|em|fieldset|figure|footer|form|"
    r"h[1-6]|head|header|html|img|input|label|legend|li|link|main|meta|nav|ol|option|p|picture|pre|q|script|"
    r"section|select|small|source|span|strong|style|summary|svg|table|tbody|td|template|textarea|th|thead|"
    r"time|title|tr|ul|wbr)(?=[\s>/])")


class NoServerHtmlTests(unittest.TestCase):
    def test_no_html_tag_outside_the_allow_list(self):
        paths = [ROOT / "app.py", *sorted((ROOT / "ui").glob("*.py"))]
        found = {}
        for path in paths:
            name = path.relative_to(ROOT).as_posix()
            if name in ALLOWED:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _TAG.search(line) and not line.lstrip().startswith("#"):
                    found.setdefault(name, []).append(number)
        self.assertEqual(found, {})

    def test_every_allowed_module_still_exists(self):
        for name in ALLOWED:
            self.assertTrue((ROOT / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
