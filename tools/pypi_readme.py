#!/usr/bin/env python3
"""Rewrite README.md's relative links and images to absolute GitHub URLs before a PyPI build.

PyPI renders the README without the repository, so relative paths (the logo, the guides) break
there. The release workflow runs this on its throwaway checkout; the committed README keeps
relative paths, which work on GitHub and in local viewers.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

REPO_URL = "https://github.com/terniumai/ternguard"
RAW_URL = "https://raw.githubusercontent.com/terniumai/ternguard"

_IMAGE_EXT = (".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp")
_LINK = re.compile(r"(\]\()([^)\s]+)(\))")
_ATTR = re.compile(r'((?:src|srcset|href)=")([^"]+)(")')


def _absolute(target: str, ref: str) -> str:
    if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("/"):
        return target
    # PyPI renders headings without ids, so in-page anchors only work on GitHub.
    if target.startswith("#"):
        return f"{REPO_URL}/blob/{ref}/README.md{target}"
    path, sep, anchor = target.partition("#")
    if path.lower().endswith(_IMAGE_EXT):
        url = f"{RAW_URL}/{ref}/{path}"
    else:
        url = f"{REPO_URL}/blob/{ref}/{path}"
    return url + sep + anchor


def rewrite(text: str, ref: str) -> str:
    def swap(match: re.Match) -> str:
        return match.group(1) + _absolute(match.group(2), ref) + match.group(3)

    return _ATTR.sub(swap, _LINK.sub(swap, text))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ref", required=True, help="tag or commit the URLs point at, e.g. v0.2.0")
    parser.add_argument("--readme", type=Path, default=Path(__file__).resolve().parent.parent / "README.md")
    args = parser.parse_args(argv)
    args.readme.write_text(rewrite(args.readme.read_text(encoding="utf-8"), args.ref), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
