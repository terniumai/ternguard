"""A guide from the source checkout as a view: Markdown parsed into blocks the React screen draws.

The docs stay the single source; nothing is copied into the package. Raw HTML is never passed through:
``<details>`` becomes a block, comments and other tag-only lines are dropped, and inline tags stay text.
"""

from __future__ import annotations

import html
import posixpath
import re
import string
from typing import Any, Optional
from urllib.parse import quote, unquote

from . import brand

_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*([^`\s]*)[^`]*$")
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_RULE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_BULLET = re.compile(r"^( {0,3})([-*+])(?:( +)|$)")
_ORDERED = re.compile(r"^( {0,3})(\d{1,9})([.)])(?:( +)|$)")
_QUOTE = re.compile(r"^ {0,3}> ?")
_TAG_LINE = re.compile(r"^ {0,3}</?[A-Za-z][\w-]*(?:\s[^>]*)?/?>[ \t]*$")
_SUMMARY = re.compile(r"^ {0,3}<summary>(.*)</summary>[ \t]*$")
_DETAILS_OPEN = re.compile(r"^ {0,3}<details(?:\s[^>]*)?>[ \t]*$")
_DETAILS_CLOSE = re.compile(r"^ {0,3}</details>[ \t]*$")
_REFDEF = re.compile(r"^ {0,3}\[([^\]]+)\]:[ \t]*<?([^\s>]+)>?(?:[ \t]+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?[ \t]*$")
_DELIMITER_CELL = re.compile(r"^:?-+:?$")
_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^\s<>]+)>")
_BARE_URL = re.compile(r"https?://[^\s<>]+")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_ENTITY = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")
_PUNCTUATION = frozenset(string.punctuation)
_LANGUAGES = {".py": "python"}


def guide_view(path: str) -> Optional[dict[str, Any]]:
    """The guide at this repository path, or None when the checkout does not serve it."""
    file = brand.local_guide(path)
    if file is None:
        return None
    text = file.read_text(encoding="utf-8")
    if not path.endswith(".md"):
        return {"title": posixpath.basename(path), "path": path,
                "blocks": [{"type": "code", "language": _LANGUAGES.get(posixpath.splitext(path)[1]), "text": text}]}
    blocks = _Document(text, path).blocks
    title = posixpath.basename(path)
    # The first heading is the page title, drawn by the page header.
    if blocks and blocks[0]["type"] == "heading" and blocks[0]["level"] == 1:
        title = plain_text(blocks.pop(0)["content"]) or title
    return {"title": title, "path": path, "blocks": blocks}


def plain_text(inlines: list[dict[str, Any]]) -> str:
    return "".join(node.get("text", "") if "content" not in node else plain_text(node["content"]) for node in inlines)


def slug(text: str) -> str:
    """A heading anchor as GitHub builds it, so links written for GitHub land here too."""
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _list_marker(line: str) -> Optional[re.Match[str]]:
    if _RULE.match(line):
        return None
    return _BULLET.match(line) or _ORDERED.match(line)


def _same_list(marker: Optional[re.Match[str]], ordered: bool, kind: str) -> bool:
    """An item of the same list: same kind and the same bullet or delimiter."""
    if not marker or (marker.re is _ORDERED) != ordered:
        return False
    return (marker.group(3) if ordered else marker.group(2)) == kind


def _starts_block(line: str) -> bool:
    return bool(_ATX.match(line) or _FENCE.match(line) or _RULE.match(line) or _QUOTE.match(line)
                or _list_marker(line) or _TAG_LINE.match(line) or line.lstrip().startswith("<!--"))


def _split_row(line: str) -> list[str]:
    row = line.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    cells = re.split(r"(?<!\\)\|", row)
    return [cell.strip().replace("\\|", "|") for cell in cells]


def _delimiter_row(line: str) -> Optional[list[Optional[str]]]:
    if "|" not in line and "-" not in line:
        return None
    cells = _split_row(line)
    if not all(_DELIMITER_CELL.match(cell) for cell in cells):
        return None
    return [("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":")
             else "left" if c.startswith(":") else None) for c in cells]


def _is_table(lines: list[str], i: int) -> bool:
    if "|" not in lines[i] or i + 1 >= len(lines):
        return False
    align = _delimiter_row(lines[i + 1])
    return align is not None and len(align) == len(_split_row(lines[i]))


def _has_blank_between_blocks(lines: list[str]) -> bool:
    """A blank line between two of the item's own blocks, which makes its list loose; nested ones do not count."""
    fence, blank = None, False
    for line in lines:
        marker = _FENCE.match(line)
        if marker and fence is None:
            fence = marker.group(2)[0]
        elif marker and fence and line.strip().startswith(fence * 3):
            fence = None
            continue
        if fence is None and not line.strip():
            blank = True
        elif line.strip():
            if blank and _indent(line) == 0:
                return True
            blank = False
    return False


class _Document:
    def __init__(self, text: str, path: str) -> None:
        self.path = path
        self.references: dict[str, str] = {}
        self.anchors: dict[str, int] = {}
        lines = [line.expandtabs(4).rstrip("\n") for line in text.splitlines()]
        self.blocks = self._blocks(self._collect_references(lines))

    # Block structure.

    def _collect_references(self, lines: list[str]) -> list[str]:
        kept, fence = [], None
        for line in lines:
            marker = _FENCE.match(line)
            if marker and fence is None:
                fence = marker.group(2)[0]
            elif marker and fence and line.strip().startswith(fence * 3):
                fence = None
            elif fence is None:
                ref = _REFDEF.match(line)
                if ref:
                    self.references.setdefault(self._label(ref.group(1)), ref.group(2))
                    continue
            kept.append(line)
        return kept

    @staticmethod
    def _label(text: str) -> str:
        return " ".join(text.split()).lower()

    def _blocks(self, lines: list[str]) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        i, n = 0, len(lines)
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            fence = _FENCE.match(line)
            if fence:
                i = self._fenced(lines, i, fence, blocks)
                continue
            if line.lstrip().startswith("<!--"):
                while i < n and "-->" not in lines[i]:
                    i += 1
                i += 1
                continue
            if _DETAILS_OPEN.match(line):
                i = self._details(lines, i, blocks)
                continue
            if _TAG_LINE.match(line):
                i += 1
                continue
            heading = _ATX.match(line)
            if heading:
                blocks.append(self._heading(len(heading.group(1)), heading.group(2) or ""))
                i += 1
                continue
            if _RULE.match(line):
                blocks.append({"type": "rule"})
                i += 1
                continue
            if _QUOTE.match(line):
                quoted = []
                while i < n and _QUOTE.match(lines[i]):
                    quoted.append(_QUOTE.sub("", lines[i], count=1))
                    i += 1
                blocks.append({"type": "quote", "blocks": self._blocks(quoted)})
                continue
            if _list_marker(line):
                i = self._list(lines, i, blocks)
                continue
            if _is_table(lines, i):
                i = self._table(lines, i, blocks)
                continue
            if _indent(line) >= 4:
                code = []
                while i < n and (not lines[i].strip() or _indent(lines[i]) >= 4):
                    code.append(lines[i][4:])
                    i += 1
                while code and not code[-1].strip():
                    code.pop()
                blocks.append({"type": "code", "language": None, "text": "\n".join(code)})
                continue
            i = self._paragraph(lines, i, blocks)
        return blocks

    def _fenced(self, lines: list[str], i: int, fence: re.Match[str], blocks: list[dict[str, Any]]) -> int:
        indent, marker, language = len(fence.group(1)), fence.group(2), fence.group(3)
        code = []
        i += 1
        while i < len(lines):
            line = lines[i]
            if line.strip().startswith(marker[0] * len(marker)) and not line.strip().strip(marker[0]):
                i += 1
                break
            code.append(line[min(indent, _indent(line)):])
            i += 1
        blocks.append({"type": "code", "language": html.unescape(language) or None, "text": "\n".join(code)})
        return i

    def _details(self, lines: list[str], i: int, blocks: list[dict[str, Any]]) -> int:
        depth, inner = 1, []
        i += 1
        while i < len(lines):
            if _DETAILS_OPEN.match(lines[i]):
                depth += 1
            elif _DETAILS_CLOSE.match(lines[i]):
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            inner.append(lines[i])
            i += 1
        summary: list[dict[str, Any]] = [{"type": "text", "text": "Details"}]
        for index, line in enumerate(inner):
            match = _SUMMARY.match(line)
            if match:
                words = re.sub(r"</?code>", "`", match.group(1))
                summary = self._inlines(re.sub(r"<[^>]+>", "", words).strip())
                del inner[index]
                break
        blocks.append({"type": "details", "summary": summary, "blocks": self._blocks(inner)})
        return i

    def _heading(self, level: int, text: str) -> dict[str, Any]:
        content = self._inlines(text.strip())
        base = slug(plain_text(content))
        count = self.anchors.get(base, 0)
        self.anchors[base] = count + 1
        return {"type": "heading", "level": level, "id": base if count == 0 else f"{base}-{count}",
                "content": content}

    def _paragraph(self, lines: list[str], i: int, blocks: list[dict[str, Any]]) -> int:
        text = [lines[i].lstrip(" ")]
        i += 1
        while i < len(lines) and lines[i].strip():
            line = lines[i]
            setext = _SETEXT.match(line)
            if setext:
                blocks.append(self._heading(1 if setext.group(1)[0] == "=" else 2, "\n".join(text)))
                return i + 1
            if _starts_block(line) or _is_table(lines, i):
                break
            text.append(line.lstrip(" "))
            i += 1
        blocks.append({"type": "paragraph", "content": self._inlines("\n".join(text).rstrip(" "))})
        return i

    def _table(self, lines: list[str], i: int, blocks: list[dict[str, Any]]) -> int:
        head = _split_row(lines[i])
        align = _delimiter_row(lines[i + 1]) or []
        width = len(head)
        rows = []
        i += 2
        while i < len(lines) and lines[i].strip() and "|" in lines[i] and not _starts_block(lines[i]):
            cells = (_split_row(lines[i]) + [""] * width)[:width]
            rows.append([self._inlines(cell) for cell in cells])
            i += 1
        blocks.append({"type": "table", "align": align, "head": [self._inlines(cell) for cell in head],
                       "rows": rows})
        return i

    def _list(self, lines: list[str], i: int, blocks: list[dict[str, Any]]) -> int:
        first = _list_marker(lines[i])
        ordered = first.re is _ORDERED
        kind = first.group(3) if ordered else first.group(2)
        items: list[list[dict[str, Any]]] = []
        loose = False
        n = len(lines)
        while i < n:
            marker = _list_marker(lines[i])
            if not _same_list(marker, ordered, kind):
                break
            spaces = marker.group(4 if ordered else 3) or ""
            # A wider gap than four spaces starts an indented code block, not the text.
            content = marker.end() if 0 < len(spaces) <= 4 else len(marker.group(0)) - len(spaces) + 1
            item = [lines[i][content:]]
            i += 1
            fence = None
            while i < n:
                line = lines[i]
                if not line.strip():
                    item.append("")
                elif _indent(line) >= content:
                    item.append(line[content:])
                elif fence is None and item[-1].strip() and not _starts_block(line) and not _is_table(lines, i):
                    item.append(line.lstrip(" "))
                else:
                    break
                opened = _FENCE.match(item[-1])
                if opened and fence is None:
                    fence = opened.group(2)[0]
                elif opened and fence and item[-1].strip().startswith(fence * 3):
                    fence = None
                i += 1
            trailing = 0
            while item and not item[-1].strip():
                item.pop()
                trailing += 1
            if trailing and i < n and _same_list(_list_marker(lines[i]), ordered, kind):
                loose = True
            parsed = self._blocks(item)
            if len(parsed) > 1 and _has_blank_between_blocks(item):
                loose = True
            items.append(parsed)
        blocks.append({"type": "list", "ordered": ordered,
                       "start": int(first.group(2)) if ordered else None, "tight": not loose, "items": items})
        return i

    # Inline content.

    def _inlines(self, text: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        buffer: list[str] = []

        def flush() -> None:
            if buffer:
                self._text(out, "".join(buffer))
                buffer.clear()

        i, n = 0, len(text)
        while i < n:
            c = text[i]
            if c == "\\" and i + 1 < n:
                if text[i + 1] == "\n":
                    flush()
                    out.append({"type": "break"})
                    i += 2
                    continue
                if text[i + 1] in _PUNCTUATION:
                    buffer.append(text[i + 1])
                    i += 2
                    continue
            if c == "`":
                run = _run_length(text, i, "`")
                close = _closing_run(text, i + run, run)
                if close is None:
                    buffer.append("`" * run)
                    i += run
                    continue
                flush()
                code = text[i + run:close].replace("\n", " ")
                if len(code) > 2 and code.startswith(" ") and code.endswith(" ") and code.strip():
                    code = code[1:-1]
                out.append({"type": "code", "text": code})
                i = close + run
                continue
            if c == "!" and text.startswith("[", i + 1):
                link = self._link_at(text, i + 1)
                if link:
                    # Images stay words: the dashboard loads no third-party badge or picture.
                    label, _href, end = link
                    buffer.append(label)
                    i = end
                    continue
            if c == "[":
                link = self._link_at(text, i)
                if link:
                    label, href, end = link
                    flush()
                    out.append({"type": "link", "href": self._href(href), "content": self._inlines(label)})
                    i = end
                    continue
            if c == "<":
                auto = _AUTOLINK.match(text, i)
                if auto:
                    flush()
                    out.append({"type": "link", "href": auto.group(1),
                                "content": [{"type": "text", "text": auto.group(1).removeprefix("mailto:")}]})
                    i = auto.end()
                    continue
            if c in "*_":
                emphasis = self._emphasis_at(text, i)
                if emphasis:
                    node, end = emphasis
                    flush()
                    out.append(node)
                    i = end
                    continue
            if c in "hH" and (i == 0 or not text[i - 1].isalnum()):
                bare = _BARE_URL.match(text, i)
                if bare:
                    url = bare.group(0).rstrip(".,:;!?'\"*_")
                    if url.endswith(")") and url.count(")") > url.count("("):
                        url = url[:-1]
                    flush()
                    out.append({"type": "link", "href": url, "content": [{"type": "text", "text": url}]})
                    i += len(url)
                    continue
            if c == "\n":
                spaces = 0
                while buffer and buffer[-1] == " ":
                    buffer.pop()
                    spaces += 1
                if spaces >= 2:
                    flush()
                    out.append({"type": "break"})
                else:
                    buffer.append(" ")
                i += 1
                continue
            buffer.append(c)
            i += 1
        flush()
        return out

    @staticmethod
    def _text(out: list[dict[str, Any]], text: str) -> None:
        text = _ENTITY.sub(lambda m: html.unescape(m.group(0)), text)
        if out and out[-1]["type"] == "text":
            out[-1]["text"] += text
        else:
            out.append({"type": "text", "text": text})

    def _link_at(self, text: str, i: int) -> Optional[tuple[str, str, int]]:
        """``[label](target)``, ``[label][ref]``, ``[label][]`` or ``[ref]`` at ``i``: label, target and end."""
        close = _matching_bracket(text, i)
        if close is None:
            return None
        label = text[i + 1:close]
        after = close + 1
        if text.startswith("(", after):
            target = _destination(text, after)
            if target:
                return label, target[0], target[1]
            return None
        if text.startswith("[", after):
            end = text.find("]", after)
            if end != -1:
                ref = self.references.get(self._label(text[after + 1:end] or label))
                if ref:
                    return label, ref, end + 1
            return None
        ref = self.references.get(self._label(label))
        return (label, ref, after) if ref else None

    def _emphasis_at(self, text: str, i: int) -> Optional[tuple[dict[str, Any], int]]:
        char = text[i]
        width = 2 if text.startswith(char * 2, i) else 1
        start = i + width
        if start >= len(text) or text[start].isspace() or text[start] == char:
            return None
        if char == "_" and i > 0 and text[i - 1].isalnum():
            return None
        j = start
        while j < len(text):
            c = text[j]
            if c == "\\":
                j += 2
                continue
            if c == "`":
                run = _run_length(text, j, "`")
                close = _closing_run(text, j + run, run)
                j = close + run if close is not None else j + run
                continue
            if c == char:
                run = _run_length(text, j, char)
                closes = (run == width or (width == 2 and run >= 2)) and not text[j - 1].isspace()
                if closes and char == "_" and j + run < len(text) and text[j + run].isalnum():
                    closes = False
                if closes:
                    inner = self._inlines(text[start:j])
                    return {"type": "strong" if width == 2 else "em", "content": inner}, j + width
                j += run
                continue
            j += 1
        return None

    def _href(self, target: str) -> str:
        """In-page anchors and web links as written; repository paths to the guide here or to GitHub."""
        if target.startswith("#") or _SCHEME.match(target):
            return target
        file, _, anchor = target.partition("#")
        file = unquote(file)
        joined = posixpath.normpath(file.lstrip("/") if file.startswith("/")
                                    else posixpath.join(posixpath.dirname(self.path), file))
        if joined == ".." or joined.startswith("../"):
            return target
        joined = "" if joined == "." else joined
        suffix = f"#{anchor}" if anchor else ""
        if brand.local_guide(joined):
            return f"{brand.GUIDE_ROUTE}{quote(joined)}{suffix}"
        root = brand.guide_root()
        # A checkout may be ahead of any tag, so files the dashboard does not serve link to the main branch.
        kind = "tree" if root is not None and (root / joined).is_dir() else "blob"
        return f"{brand.repository_url()}/{kind}/main/{quote(joined)}{suffix}"


def _run_length(text: str, i: int, char: str) -> int:
    j = i
    while j < len(text) and text[j] == char:
        j += 1
    return j - i


def _closing_run(text: str, start: int, run: int) -> Optional[int]:
    """The next backtick run of exactly ``run`` from ``start``."""
    j = text.find("`" * run, start)
    while j != -1:
        length = _run_length(text, j, "`")
        if length == run:
            return j
        j = text.find("`" * run, j + length)
    return None


def _matching_bracket(text: str, i: int) -> Optional[int]:
    depth, j = 0, i
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "`":
            run = _run_length(text, j, "`")
            close = _closing_run(text, j + run, run)
            j = close + run if close is not None else j + run
            continue
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return None


def _destination(text: str, i: int) -> Optional[tuple[str, int]]:
    """The target of ``(target "title")`` at ``i`` and the index after the closing parenthesis."""
    j = i + 1
    while j < len(text) and text[j] in " \n":
        j += 1
    if text.startswith("<", j):
        end = text.find(">", j)
        if end == -1:
            return None
        target, j = text[j + 1:end], end + 1
    else:
        depth, start = 0, j
        while j < len(text) and not text[j].isspace():
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                if depth == 0:
                    break
                depth -= 1
            j += 1
        target = text[start:j]
    while j < len(text) and text[j] in " \n":
        j += 1
    if j < len(text) and text[j] in "\"'(":
        closer = ")" if text[j] == "(" else text[j]
        end = text.find(closer, j + 1)
        if end == -1:
            return None
        j = end + 1
        while j < len(text) and text[j] in " \n":
            j += 1
    if j >= len(text) or text[j] != ")":
        return None
    return target, j + 1
