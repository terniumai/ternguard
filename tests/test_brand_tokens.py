"""Provenance, CSS color boundaries and contrast for the operator design system."""

import hashlib
import json
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "ternguard" / "static"
BRAND = STATIC / "brand"

_COMMENTS = re.compile(r"/\*[\s\S]*?\*/")
_STRINGS = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*" """, re.VERBOSE)
_NAMED_COLORS = """
aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood
cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod
darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon
darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray
dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green
greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon
lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen magenta
maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen
mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite navy oldlace olive olivedrab
orange orangered orchid palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum
powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna
silver skyblue slateblue slategray slategrey snow springgreen steelblue tan teal thistle tomato transparent
turquoise violet wheat white whitesmoke yellow yellowgreen
"""
_COLOR_LITERAL = re.compile(
    r"#[0-9a-f]{8}\b|#[0-9a-f]{6}\b|#[0-9a-f]{4}\b|#[0-9a-f]{3}\b"
    r"|(?<![\w-])(?:rgba?|hsla?|hwb|(?:ok)?lab|(?:ok)?lch|color|device-cmyk)\s*\([^()]*\)"
    r"|(?<![\w-])(?:" + "|".join(_NAMED_COLORS.split()) + r")(?![\w-])",
    re.IGNORECASE,
)
_VARIABLE = re.compile(r"var\((--[\w-]+)\)")
_HEX = re.compile(r"#[0-9a-f]{6}", re.IGNORECASE)

_LIGHT_BRAND = {
    "surface": "white",
    "surface-tint": "orange-light",
    "surface-subtle": "gray-light",
    "surface-inverse": "charcoal",
    "text": "charcoal",
    "text-muted": "gray",
    "text-inverse": "white",
    "text-on-tint": "charcoal",
    "text-on-accent": "charcoal",
    "text-on-accent-strong": "white",
    "border": "gray-light",
    "border-control": "gray",
    "accent": "orange",
    "accent-strong": "orange-dark",
    "focus": "orange",
    "focus-on-tint": "orange-dark",
    "tint-rule": "gray-light",
}
_DARK_BRAND = {
    "surface": "charcoal",
    "surface-tint": "charcoal",
    "surface-subtle": "charcoal",
    "text": "white",
    "text-muted": "gray-light",
    "text-on-tint": "white",
    "border-control": "gray-light",
    "focus-on-tint": "orange",
    "tint-rule": "orange",
}

# Brand kit contrast table, plus the documented dark and functional color assumptions.
# 4.5 covers captions, labels and body text. 3 covers large bold text and control indicators.
_TEXT_PAIRS = (
    ("text", "surface", 4.5),
    ("text-muted", "surface", 4.5),
    ("text", "surface-subtle", 4.5),
    ("text-muted", "surface-subtle", 3),  # Chat typing indicator and disabled send icon.
    ("text-muted", "surface-tint", 4.5),
    ("text-on-tint", "surface-tint", 4.5),
    ("text-on-tint", "surface", 4.5),
    ("text-inverse", "surface-inverse", 4.5),
    ("text-on-accent", "accent", 4.5),
    ("text-on-accent-strong", "accent-strong", 3),
    ("status-danger", "surface", 4.5),
    ("focus", "surface", 3),
    ("focus-on-tint", "surface-tint", 3),
    ("focus", "surface-inverse", 3),
    ("accent-strong", "surface", 3),
    ("border-control", "surface", 3),
)
_FUNCTIONAL_PAIRS = (
    "status-neutral", "status-success", "status-warning", "status-danger",
    "risk-none", "risk-low", "risk-medium", "risk-high", "risk-critical",
)


def _read(path):
    return path.read_text(encoding="utf-8")


def raw_colors(css):
    values = _STRINGS.sub("", _COMMENTS.sub("", css))
    # Restrict the scan to declaration values. A hex-like ID selector is still a selector.
    return [
        literal.group()
        for block in re.findall(r"\{[^{}]*\}", values)
        for declaration in re.split(r"\s*;\s*", block[1:-1])
        if ":" in declaration
        for literal in _COLOR_LITERAL.finditer(declaration.split(":", 1)[1])
    ]


def _declarations(block):
    # Search the opening brace or the previous semicolon without consuming the separator.
    return {
        name: value.strip()
        for name, value in re.findall(r"(?<=[{;])\s*(--[\w-]+)\s*:\s*([^;{}]+)", block)
    }


def _tokens():
    clean = _COMMENTS.sub("", _read(STATIC / "tokens.css"))
    roots = re.fullmatch(
        r"\s*(?:@font-face\s*\{[^{}]+\}\s*)?:root\s*(\{[^{}]+\})\s*@media \(prefers-color-scheme: dark\)\s*\{\s*:root\s*(\{[^{}]+\})\s*\}\s*",
        clean,
    )
    if roots is None:
        raise ValueError("Expected light tokens followed by dark tokens inside their media query")
    light, dark = map(_declarations, roots.groups())
    return light, light | dark


def _resolve(values, name):
    value = values[name]
    if reference := _VARIABLE.fullmatch(value):
        return _resolve(values, reference[1])
    return value


def _rgb(value):
    return tuple(bytes.fromhex(value[1:]))


def _luminance(value):
    def linear(channel):
        srgb = channel / 255
        return srgb / 12.92 if srgb <= .04045 else ((srgb + .055) / 1.055) ** 2.4

    return sum(weight * linear(channel) for weight, channel in zip((.2126, .7152, .0722), _rgb(value)))


def _contrast(foreground, background):
    low, high = sorted((_luminance(foreground), _luminance(background)))
    return (high + .05) / (low + .05)


class BrandTokenTests(unittest.TestCase):
    def test_vendored_font_matches_its_checksum_and_the_stylesheet_version(self):
        fonts = STATIC / "fonts"
        (checksum, name), = re.findall(r"^([0-9a-f]{64})  (\S+)$", _read(fonts / "SOURCE"), re.MULTILINE)
        self.assertEqual(hashlib.sha256((fonts / name).read_bytes()).hexdigest(), checksum)
        self.assertTrue((fonts / "OFL.txt").is_file())
        tokens = _read(STATIC / "tokens.css")
        self.assertIn(f'url("fonts/{name}?v={checksum[:12]}")', tokens)
        self.assertRegex(tokens, r'--tg-font-sans:\s*"Raleway"')

    def test_vendored_files_match_source_checksums(self):
        note = _read(BRAND / "SOURCE")
        self.assertIn("2026-11-22", note)
        recorded = re.findall(r"^([0-9a-f]{64})  (\S+)$", note, re.MULTILINE)
        self.assertEqual(sorted(name for _, name in recorded), sorted(path.name for path in BRAND.iterdir()
                                                                     if path.name != "SOURCE"))
        for checksum, name in recorded:
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((BRAND / name).read_bytes()).hexdigest(), checksum)

    def test_kit_css_json_and_semantic_brand_roles_agree(self):
        data = json.loads(_read(BRAND / "ternium-colors.json"))
        palette = _declarations(_COMMENTS.sub("", _read(BRAND / "ternium-colors.css")))
        self.assertEqual(palette, {f"--ternium-{name}": color["hex"] for name, color in data.items()})
        self.assertEqual({name: tuple(color["rgb"]) for name, color in data.items()},
                         {name: _rgb(color["hex"]) for name, color in data.items()})
        for theme, roles in zip(_tokens(), (_LIGHT_BRAND, _LIGHT_BRAND | _DARK_BRAND)):
            with self.subTest(roles=roles):
                self.assertEqual({name: value for name, value in theme.items() if "--ternium-" in value},
                                 {f"--tg-{name}": f"var(--ternium-{brand})" for name, brand in roles.items()})

    def test_operator_css_uses_only_token_colors(self):
        css = _read(STATIC / "operator.css")
        self.assertEqual(raw_colors(css), [])
        self.assertNotIn("--ternium-", _COMMENTS.sub("", css))

    def test_text_and_control_token_pairs_meet_contrast_in_both_themes(self):
        palette = _declarations(_COMMENTS.sub("", _read(BRAND / "ternium-colors.css")))
        # White on dark orange is only used for large bold labels and the chat send icon.
        for file, selector in (("operator.css", ".op-button"),):
            css = _read(STATIC / file)
            base = re.search(rf"^{re.escape(selector)}\s*\{{([^}}]+)\}}", css, re.MULTILINE)[1]
            primary = re.search(rf"^{re.escape(selector)}(?:--primary|\.primary)\s*\{{([^}}]+)\}}",
                                css, re.MULTILINE)[1]
            self.assertRegex(base, r"(?:font-weight:\s*|font:\s*)700\b")
            self.assertIn("font-size: var(--tg-text-20);", primary)
        pairs = (*_TEXT_PAIRS, *((name, f"{name}-bg", 4.5) for name in _FUNCTIONAL_PAIRS))
        for scheme, theme in zip(("light", "dark"), _tokens()):
            self.assertEqual(theme["--tg-text-20"], "1.25rem")
            values = palette | theme
            for ink, surface, minimum in pairs:
                with self.subTest(theme=scheme, foreground=ink, background=surface):
                    foreground = _resolve(values, f"--tg-{ink}")
                    background = _resolve(values, f"--tg-{surface}")
                    self.assertRegex(foreground, _HEX)
                    self.assertRegex(background, _HEX)
                    ratio = _contrast(foreground, background)
                    self.assertGreaterEqual(ratio, minimum, f"{foreground} on {background}: {ratio:.2f}:1")
