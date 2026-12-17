import re
import unittest
from pathlib import Path

from tools.pypi_readme import rewrite

ROOT = Path(__file__).resolve().parent.parent


class PypiReadmeTests(unittest.TestCase):
    def test_images_use_raw_urls_and_links_use_blob_urls(self):
        text = ('<img src="ternguard/static/brand/logo.svg">\n'
                '<source srcset="brand/dark.png">\n'
                "[Quickstart](QUICKSTART.md) [deploy](docs/deployment-guide.md#what-is-not-provided)\n")
        out = rewrite(text, "v1.2.3")
        self.assertIn('src="https://raw.githubusercontent.com/terniumai/ternguard/v1.2.3/ternguard/static/brand/logo.svg"', out)
        self.assertIn('srcset="https://raw.githubusercontent.com/terniumai/ternguard/v1.2.3/brand/dark.png"', out)
        self.assertIn("(https://github.com/terniumai/ternguard/blob/v1.2.3/QUICKSTART.md)", out)
        self.assertIn("(https://github.com/terniumai/ternguard/blob/v1.2.3/docs/deployment-guide.md#what-is-not-provided)", out)

    def test_absolute_urls_are_kept(self):
        text = "[a](https://ternium.ai) [c](mailto:x@example.com) ![d](https://img.shields.io/x.svg)"
        self.assertEqual(rewrite(text, "v1"), text)

    def test_in_page_anchors_point_at_the_readme_on_github(self):
        out = rewrite('[b](#limits) <a href="#top">t</a>', "v1")
        self.assertEqual(out, "[b](https://github.com/terniumai/ternguard/blob/v1/README.md#limits) "
                              '<a href="https://github.com/terniumai/ternguard/blob/v1/README.md#top">t</a>')

    def test_readme_has_no_relative_paths_left(self):
        out = rewrite((ROOT / "README.md").read_text(encoding="utf-8"), "v0")
        left = re.findall(r'\]\((?!https?:|mailto:)[^)]+\)|(?:src|srcset|href)="(?!https?:)[^"]+"', out)
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()
