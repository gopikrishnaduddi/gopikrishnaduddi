#!/usr/bin/env python3
"""
GopiVerse: animated GitHub profile cards
========================================

Renders every SVG card that README.md shows into profile/cards/.

    python profile/render.py                  # live data when GITHUB_TOKEN is set
    STATIC=1 python profile/render.py         # complete final frames, no CSS/SMIL animation

Environment variables
---------------------
GITHUB_TOKEN             Token for the GitHub GraphQL API. It is only sent to
                         api.github.com and is never printed or written to disk.
STATIC=1                 Render a complete, readable final frame without animation.
GOPIVERSE_CARDS_DIR      Write cards to another folder (tests, previews).
GOPIVERSE_SNAPSHOT       Render from a JSON snapshot instead of the network (tests).
GOPIVERSE_SAVE_SNAPSHOT  Save the fetched inputs to this JSON file for local debugging.
                         Snapshots contain API data: keep them out of git.
GOPIVERSE_OFFLINE=1      Skip every network call (sample / unavailable states).
GOPIVERSE_TODAY          YYYY-MM-DD reference date for sample data (tests).

Every SVG is self-contained: fonts are subset to the exact characters the card
uses and embedded as base64 WOFF, icons are inline paths, and animation uses
only CSS keyframes and SMIL. There is no JavaScript and no external URL.

Each animated card holds two compositions: `.gv-motion` (animated) and
`.gv-still` (a static final frame without any SMIL). A
`prefers-reduced-motion: reduce` media query hides the first and shows the
second. With STATIC=1 only the still composition is written.

File layout
-----------
 1. Paths, environment and configuration
 2. Design tokens
 3. Utilities: XML escaping, numbers, colours, dates
 4. Fonts: hmtx measurement, glyph checks, subsetting, WOFF embedding
 5. SVG document model, animation helpers and reusable components
 6. Data: GitHub GraphQL, avatar, achievements, derived metrics, sample data
 7. Scoring: custom activity rank and trophy tiers
 8. Card renderers
 9. Output: write guards and main()
"""
from __future__ import annotations

import base64
import datetime as dt
import html as htmllib
import io
import json
import math
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

from fontTools import subset as ftsubset
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

# ════════════════════════════════════════════════════════════════════════════
# 1. Paths, environment and configuration
# ════════════════════════════════════════════════════════════════════════════

PROFILE_DIR = Path(__file__).resolve().parent
FONT_DIR = PROFILE_DIR / "fonts"
CARDS_DIR = Path(os.environ.get("GOPIVERSE_CARDS_DIR") or PROFILE_DIR / "cards")
STATIC = os.environ.get("STATIC", "").strip() == "1"
OFFLINE = os.environ.get("GOPIVERSE_OFFLINE", "").strip() == "1"
GRAPHQL_URL = "https://api.github.com/graphql"


def load_json(path: Path | str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


CFG = load_json(PROFILE_DIR / "config.json")
ICONS = load_json(PROFILE_DIR / "icons.json")
USERNAME = CFG["profile"]["username"]


def log(*parts) -> None:
    print("[gopiverse]", *parts, file=sys.stderr, flush=True)


def github_token() -> str:
    """Read the token at call time. It is only ever placed in a request header."""
    return os.environ.get("GITHUB_TOKEN", "").strip()


# ════════════════════════════════════════════════════════════════════════════
# 2. Design tokens
# ════════════════════════════════════════════════════════════════════════════

PAL = {
    "bg": "#0F1012", "border": "#26292E", "text": "#F3EEE6", "muted": "#A29C94",
    "tangerine": "#FF8A3D", "butter": "#FFD45C", "sage": "#8FD694", "blush": "#FF9EB1",
    "ink": "#0F1012", "panel": "#15171A", "panel2": "#1C1E22", "line": "#2A2D33",
    "dim": "#6F6A64", "cream": "#F3EEE6",
}
HEAT = ["#1C1E22", "#2E4429", "#4C7A38", "#8FD694", "#FFD45C", "#FF8A3D"]
FULL_W, HALF_W, RADIUS = 1280, 630, 18

# Easing curves for SMIL keySplines (control points must stay inside 0..1).
EASE = {
    "linear": "0 0 1 1",
    "out": "0.22 1 0.36 1",
    "in": "0.55 0 1 0.45",
    "inout": "0.65 0 0.35 1",
    "soft": "0.4 0 0.2 1",
}

# ════════════════════════════════════════════════════════════════════════════
# 3. Utilities
# ════════════════════════════════════════════════════════════════════════════


def esc(s) -> str:
    """Escape text content for XML."""
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def esc_attr(s) -> str:
    """Escape an attribute value for XML (always double-quoted)."""
    return esc(s).replace('"', "&quot;")


def n(x) -> str:
    """Compact, deterministic number formatting for SVG attributes."""
    if isinstance(x, int):
        return str(x)
    s = f"{x:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "", "-") else s


def pts(*coords) -> str:
    return " ".join(n(c) for c in coords)


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_hex(r, g, b) -> str:
    return "#%02X%02X%02X" % tuple(max(0, min(255, round(v))) for v in (r, g, b))


def mix(a: str, b: str, t: float) -> str:
    ra, ga, ba = hex_rgb(a)
    rb, gb, bb = hex_rgb(b)
    return rgb_hex(ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t)


def shade(c: str, t: float) -> str:
    """t > 0 mixes toward white, t < 0 toward black."""
    return mix(c, "#FFFFFF", t) if t >= 0 else mix(c, "#000000", -t)


def luminance(c: str) -> float:
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = hex_rgb(c)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def group(v: int) -> str:
    return f"{v:,}"


def compact(v: int) -> str:
    if v >= 100_000:
        return f"{v / 1000:.0f}k"
    if v >= 10_000:
        return f"{v / 1000:.1f}k".replace(".0k", "k")
    return f"{v:,}"


def fmt_date(d: dt.date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def fmt_short(d: dt.date) -> str:
    return f"{d:%b} {d.day}"


def accent(name: str) -> str:
    return PAL.get(name, name)


# ════════════════════════════════════════════════════════════════════════════
# 4. Fonts
# ════════════════════════════════════════════════════════════════════════════
# Bricolage Grotesque and Fragment Mono come from the official @fontsource npm
# packages and live in profile/fonts/ with their OFL licences, so the daily
# workflow never needs npm. Each face has a "latin" and a "latin-ext" file;
# characters are taken from whichever file contains them.

FACE_SPECS = {
    # key: (css family, weight, file pattern, generic fallback, css class)
    "display": ("GVDisplay", 800, "bricolage-grotesque/bricolage-grotesque-{sub}-800-normal.woff", "sans-serif", "fd"),
    "bold": ("GVBold", 700, "bricolage-grotesque/bricolage-grotesque-{sub}-700-normal.woff", "sans-serif", "fb"),
    "medium": ("GVMedium", 500, "bricolage-grotesque/bricolage-grotesque-{sub}-500-normal.woff", "sans-serif", "fm"),
    "mono": ("GVMono", 400, "fragment-mono/fragment-mono-{sub}-400-normal.woff", "monospace", "fc"),
}
FONT_SUBSETS = ("latin", "latin-ext")
MISSING_GLYPHS: set[tuple[str, str]] = set()


class Face:
    """One font face: glyph lookup, hmtx-based measurement and WOFF subsetting."""

    def __init__(self, key: str):
        family, weight, pattern, generic, cls = FACE_SPECS[key]
        self.key, self.family, self.weight, self.generic, self.cls = key, family, weight, generic, cls
        self.paths = [FONT_DIR / pattern.format(sub=s) for s in FONT_SUBSETS]
        self.fonts = [TTFont(p, recalcTimestamp=False) for p in self.paths]
        self.cmaps = [f.getBestCmap() for f in self.fonts]
        self.hmtx = [f["hmtx"].metrics for f in self.fonts]
        self.upm = self.fonts[0]["head"].unitsPerEm
        self.cap_height = getattr(self.fonts[0]["OS/2"], "sCapHeight", 700) / self.upm
        self._woff: dict[tuple[int, str], bytes] = {}

    def source(self, ch: str) -> int | None:
        cp = ord(ch)
        for i, cm in enumerate(self.cmaps):
            if cp in cm:
                return i
        return None

    def has(self, ch: str) -> bool:
        return self.source(ch) is not None

    def advance(self, ch: str) -> int:
        i = self.source(ch)
        if i is None:
            MISSING_GLYPHS.add((self.key, ch))
            return self.upm // 2
        return self.hmtx[i][self.cmaps[i][ord(ch)]][0]

    def width(self, s: str, size: float, ls: float = 0.0) -> float:
        """Advance width from the hmtx table, plus letter-spacing between glyphs."""
        if not s:
            return 0.0
        return sum(self.advance(c) for c in s) * size / self.upm + ls * (len(s) - 1)

    def woff(self, idx: int, chars: str) -> bytes:
        key = (idx, chars)
        if key not in self._woff:
            font = TTFont(self.paths[idx], recalcTimestamp=False)
            opts = ftsubset.Options()
            opts.flavor = "woff"
            opts.name_IDs = ["*"]           # keep copyright + licence strings
            opts.name_languages = ["*"]
            opts.name_legacy = True
            opts.notdef_outline = True
            opts.hinting = False
            # Kerning only: no ligatures or contextual alternates, so the browser draws exactly the
            # glyphs that were measured and the subset holds exactly the characters the card uses.
            opts.layout_features = ["kern"]
            wanted = {ord(c) for c in chars}
            sub = ftsubset.Subsetter(opts)
            sub.populate(unicodes=sorted(wanted))
            sub.subset(font)
            # Glyphs kept only as components (Fragment Mono draws ">" from "<") stay in the
            # font but lose their cmap entry, so the subset maps exactly the requested characters.
            for table in font["cmap"].tables:
                table.cmap = {cp: g for cp, g in table.cmap.items() if cp in wanted}
            font.flavor = "woff"
            buf = io.BytesIO()
            font.save(buf, reorderTables=True)
            self._woff[key] = buf.getvalue()
        return self._woff[key]

    def css(self, chars: set[str]) -> str:
        chars = set(chars) | {" "}
        by_src: dict[int, list[str]] = {}
        for ch in sorted(chars):
            i = self.source(ch)
            if i is not None:
                by_src.setdefault(i, []).append(ch)
        rules = []
        for i, chs in sorted(by_src.items()):
            data = base64.b64encode(self.woff(i, "".join(chs))).decode("ascii")
            rng = ";unicode-range:" + unicode_range(chs) if len(by_src) > 1 else ""
            rules.append(
                f"@font-face{{font-family:{self.family};src:url(data:font/woff;base64,{data}) format('woff');"
                f"font-weight:{self.weight};font-style:normal{rng}}}"
            )
        return "".join(rules)


def unicode_range(chars) -> str:
    cps = sorted({ord(c) for c in chars})
    out, start, prev = [], None, None
    for cp in cps + [None]:
        if start is None:
            start = prev = cp
            continue
        if cp is not None and cp == prev + 1:
            prev = cp
            continue
        out.append(f"U+{start:X}" if start == prev else f"U+{start:X}-{prev:X}")
        start = prev = cp
    return ",".join(out)


_FACES: dict[str, Face] = {}


def face(key: str) -> Face:
    if key not in _FACES:
        _FACES[key] = Face(key)
    return _FACES[key]


def clean_text(s: str, face_key: str = "medium") -> str:
    """Make dynamic text (repository names, languages…) safe for the embedded fonts."""
    out = []
    f = face(face_key)
    for ch in str(s):
        if f.has(ch):
            out.append(ch)
            continue
        decomposed = "".join(c for c in unicodedata.normalize("NFKD", ch) if f.has(c) and not unicodedata.combining(c))
        out.append(decomposed or "?")
    return "".join(out)


# ════════════════════════════════════════════════════════════════════════════
# 5. SVG document model, animation helpers and components
# ════════════════════════════════════════════════════════════════════════════


def keyframes(points, dur: float):
    """[(t, value[, ease])] -> (values, keyTimes, keySplines).

    The optional ease on a point describes the segment that *arrives* at it.
    """
    pts_ = sorted(points, key=lambda p: p[0])
    if pts_[0][0] > 0:
        pts_.insert(0, (0, pts_[0][1]))
    if pts_[-1][0] < dur:
        pts_.append((dur, pts_[-1][1]))
    values, kts, splines = [], [], []
    for i, p in enumerate(pts_):
        kt = round(min(max(p[0], 0), dur) / dur, 4)
        if kts and kt < kts[-1]:
            kt = kts[-1]
        values.append(p[1] if isinstance(p[1], str) else n(p[1]))
        kts.append(kt)
        if i:
            splines.append(EASE[p[2] if len(p) > 2 else "linear"])
    kts[0], kts[-1] = 0, 1
    return ";".join(values), ";".join(n(k) for k in kts), ";".join(splines)


def animate(attr: str, points, dur: float, *, begin: str | None = None, repeat: str = "indefinite",
            fill: str | None = None, discrete: bool = False) -> str:
    """SMIL <animate> built from keyframe points."""
    values, kts, spl = keyframes(points, dur)
    a = [f'attributeName="{attr}"', f'values="{values}"', f'keyTimes="{kts}"', f'dur="{n(dur)}s"']
    a.append('calcMode="discrete"' if discrete else f'calcMode="spline" keySplines="{spl}"')
    if begin:
        a.append(f'begin="{begin}"')
    a.append(f'repeatCount="{repeat}"' if repeat else "")
    if fill:
        a.append(f'fill="{fill}"')
    return "<animate " + " ".join(x for x in a if x) + "/>"


def animate_t(kind: str, points, dur: float, *, additive: bool = True, begin: str | None = None,
              repeat: str = "indefinite", fill: str | None = None, discrete: bool = False) -> str:
    """SMIL <animateTransform> (translate | scale | rotate | skewX) from keyframe points."""
    values, kts, spl = keyframes(points, dur)
    a = ['attributeName="transform"', f'type="{kind}"', f'values="{values}"', f'keyTimes="{kts}"', f'dur="{n(dur)}s"']
    a.append('calcMode="discrete"' if discrete else f'calcMode="spline" keySplines="{spl}"')
    if additive:
        a.append('additive="sum"')
    if begin:
        a.append(f'begin="{begin}"')
    if repeat:
        a.append(f'repeatCount="{repeat}"')
    if fill:
        a.append(f'fill="{fill}"')
    return "<animateTransform " + " ".join(a) + "/>"


def spin(cx: float, cy: float, dur: float, direction: int = 1) -> str:
    end = 360 * direction
    return (f'<animateTransform attributeName="transform" type="rotate" values="0 {n(cx)} {n(cy)};{end} {n(cx)} {n(cy)}" '
            f'dur="{n(dur)}s" repeatCount="indefinite" additive="sum"/>')


class Doc:
    """A single SVG card: ids, defs, CSS, text measurement and font subsetting."""

    def __init__(self, key: str, w: int, h: int, title: str, desc: str):
        self.key, self.w, self.h, self.title, self.desc = key, w, h, title, desc
        self.prefix = "gv-" + re.sub(r"[^a-z0-9]+", "", key.lower())
        self._n = 0
        self._defs: dict[str, tuple[str, str]] = {}
        self._css: dict[str, str] = {}
        self.chars: dict[str, set[str]] = {k: set() for k in FACE_SPECS}
        self.status = "static"            # live | sample | unavailable | partial | static
        self.anim = False                 # True while the motion composition is built

    # ── ids, defs and css ──────────────────────────────────────────────────
    def uid(self, name: str) -> str:
        self._n += 1
        return f"{self.prefix}-{name}{self._n}"

    def define(self, key: str, build) -> str:
        """Register a <defs> entry once; build(id) returns its markup."""
        if key not in self._defs:
            i = self.uid(re.sub(r"[^a-z0-9]+", "", key.lower())[:14] or "d")
            self._defs[key] = (i, build(i))
        return self._defs[key][0]

    def css(self, key: str, rule: str) -> None:
        self._css.setdefault(key, rule)

    # ── typography ─────────────────────────────────────────────────────────
    def measure(self, s: str, f: str = "mono", size: float = 14, ls: float = 0) -> float:
        return face(f).width(str(s), size, ls)

    def fit(self, s: str, f: str, size: float, max_w: float, ls: float = 0, min_size: float = 8) -> float:
        while size > min_size and self.measure(s, f, size, ls) > max_w:
            size -= 0.5
        return size

    def wrap(self, s: str, f: str, size: float, max_w: float, ls: float = 0) -> list[str]:
        words, lines, cur = str(s).split(), [], ""
        for w in words:
            cand = (cur + " " + w).strip()
            if cur and self.measure(cand, f, size, ls) > max_w:
                lines.append(cur)
                cur = w
            else:
                cur = cand
        if cur:
            lines.append(cur)
        return lines

    def text(self, x, y, s, f: str = "mono", size: float = 14, fill: str | None = None, anchor: str = "start",
             ls: float = 0, opacity: float | None = None, extra: str = "", inner: str = "", fit: float | None = None,
             cls: str = "") -> str:
        s = str(s)
        if fit:
            size = self.fit(s, f, size, fit, ls)
        self.chars[f].update(s)
        a = [f'x="{n(x)}"', f'y="{n(y)}"', f'class="{face(f).cls}{" " + cls if cls else ""}"', f'font-size="{n(size)}"']
        if fill:
            a.append(f'fill="{fill}"')
        if anchor != "start":
            a.append(f'text-anchor="{anchor}"')
        if ls:
            a.append(f'letter-spacing="{n(ls)}"')
        if opacity is not None:
            a.append(f'opacity="{n(opacity)}"')
        if extra:
            a.append(extra.strip())
        return f'<text {" ".join(a)}>{esc(s)}{inner}</text>'

    def runs(self, x, y, parts, size: float, anchor: str = "start", ls: float = 0, extra: str = "") -> str:
        """One line made of differently styled runs: parts = [(text, face, fill)]."""
        spans = []
        for txt, f, fill in parts:
            self.chars[f].update(txt)
            spans.append(f'<tspan class="{face(f).cls}" fill="{fill}">{esc(txt)}</tspan>')
        a = [f'x="{n(x)}"', f'y="{n(y)}"', f'font-size="{n(size)}"', 'xml:space="preserve"']
        if anchor != "start":
            a.append(f'text-anchor="{anchor}"')
        if ls:
            a.append(f'letter-spacing="{n(ls)}"')
        if extra:
            a.append(extra.strip())
        return f'<text {" ".join(a)}>{"".join(spans)}</text>'

    def runs_width(self, parts, size: float, ls: float = 0) -> float:
        total = sum(self.measure(t, f, size, ls) for t, f, _ in parts)
        return total + ls * max(0, len(parts) - 1)

    # ── output ─────────────────────────────────────────────────────────────
    def render(self, build) -> str:
        """build(anim: bool) -> body markup. Produces the motion + still compositions."""
        if STATIC:
            self.anim = False
            body = build(False)
        else:
            self.anim = True
            motion = build(True)
            self.anim = False
            still = build(False)
            body = f'<g class="gv-motion">{motion}</g><g class="gv-still">{still}</g>'
        css = []
        for k, f in FACE_SPECS.items():
            if self.chars[k]:
                css.append(face(k).css(self.chars[k]))
                css.append(f".{f[4]}{{font-family:{f[0]},{f[3]};font-weight:{f[1]}}}")
        css.append("text{font-kerning:normal}")
        if not STATIC:
            css.extend(self._css.values())
            css.append(".gv-still{display:none}")
            css.append("@media (prefers-reduced-motion:reduce){.gv-motion{display:none}.gv-still{display:inline}"
                       "*{animation:none!important}}")
        defs = "".join(v[1] for v in self._defs.values())
        p = self.prefix
        mode = "static" if STATIC else "animated"
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" viewBox="0 0 {self.w} {self.h}" '
            f'role="img" aria-labelledby="{p}-title {p}-desc">'
            f"<!-- GopiVerse card: {self.key} | data: {self.status} | {mode} | generated by profile/render.py -->"
            f'<title id="{p}-title">{esc(self.title)}</title><desc id="{p}-desc">{esc(self.desc)}</desc>'
            f"<defs><style><![CDATA[{''.join(css)}]]></style>{defs}</defs>"
            f"{body}</svg>\n"
        )


# ── reusable gradients ──────────────────────────────────────────────────────


def lin_grad(doc: Doc, key: str, stops, x1=0, y1=0, x2=1, y2=0, units: str = "objectBoundingBox",
             extra: str = "") -> str:
    def build(i):
        s = "".join(
            f'<stop offset="{n(o)}" stop-color="{c}"{"" if op is None else f" stop-opacity={chr(34)}{n(op)}{chr(34)}"}/>'
            for o, c, op in [(st + (None,))[:3] for st in stops]
        )
        u = "" if units == "objectBoundingBox" else f' gradientUnits="{units}"'
        return f'<linearGradient id="{i}" x1="{n(x1)}" y1="{n(y1)}" x2="{n(x2)}" y2="{n(y2)}"{u}{extra}>{s}</linearGradient>'
    return doc.define(key, build)


def rad_grad(doc: Doc, key: str, stops, cx=0.5, cy=0.5, r=0.5, fx=None, fy=None,
             units: str = "objectBoundingBox", extra: str = "") -> str:
    def build(i):
        s = "".join(
            f'<stop offset="{n(o)}" stop-color="{c}"{"" if op is None else f" stop-opacity={chr(34)}{n(op)}{chr(34)}"}/>'
            for o, c, op in [(st + (None,))[:3] for st in stops]
        )
        f_ = "" if fx is None else f' fx="{n(fx)}" fy="{n(fy)}"'
        u = "" if units == "objectBoundingBox" else f' gradientUnits="{units}"'
        return f'<radialGradient id="{i}" cx="{n(cx)}" cy="{n(cy)}" r="{n(r)}"{f_}{u}{extra}>{s}</radialGradient>'
    return doc.define(key, build)


# ── card shell, headings and chips ──────────────────────────────────────────


def card_frame(doc: Doc, glow: str = "tangerine", glow_at=(0.12, 0.0), glow2: str | None = None,
               glow2_at=(0.95, 1.0), dots: bool = True) -> tuple[str, str]:
    """Background + border. Returns (open_markup, close_markup); content between is clipped."""
    w, h = doc.w, doc.h
    clip = doc.define("cardclip", lambda i: f'<clipPath id="{i}"><rect width="{w}" height="{h}" rx="{RADIUS}"/></clipPath>')
    g1 = rad_grad(doc, f"glow-{glow}", [(0, accent(glow), 0.16), (1, accent(glow), 0)])
    parts = [f'<g clip-path="url(#{clip})">', f'<rect width="{w}" height="{h}" fill="{PAL["bg"]}"/>']
    gx, gy = glow_at
    parts.append(f'<ellipse cx="{n(w * gx)}" cy="{n(h * gy)}" rx="{n(max(w, h) * 0.55)}" ry="{n(max(w, h) * 0.42)}" fill="url(#{g1})"/>')
    if glow2:
        g2 = rad_grad(doc, f"glow-{glow2}", [(0, accent(glow2), 0.12), (1, accent(glow2), 0)])
        parts.append(f'<ellipse cx="{n(w * glow2_at[0])}" cy="{n(h * glow2_at[1])}" rx="{n(max(w, h) * 0.45)}" ry="{n(max(w, h) * 0.35)}" fill="url(#{g2})"/>')
    if dots:
        pat = doc.define("dots", lambda i: (
            f'<pattern id="{i}" width="22" height="22" patternUnits="userSpaceOnUse">'
            f'<circle cx="1.5" cy="1.5" r="1" fill="{PAL["text"]}" fill-opacity="0.05"/></pattern>'))
        parts.append(f'<rect width="{w}" height="{h}" fill="url(#{pat})"/>')
    top = lin_grad(doc, "topline", [(0, PAL["text"], 0), (0.5, PAL["text"], 0.16), (1, PAL["text"], 0)])
    close = (f'<rect x="24" y="0.75" width="{w - 48}" height="1" fill="url(#{top})"/></g>'
             f'<rect x="0.75" y="0.75" width="{w - 1.5}" height="{h - 1.5}" rx="{RADIUS - 0.75}" fill="none" '
             f'stroke="{PAL["border"]}" stroke-width="1.5"/>')
    return "".join(parts), close


def heading(doc: Doc, x, y, index: str, kicker: str, title: str, color: str = "tangerine",
            title_size: float = 28, max_w: float | None = None) -> str:
    """Kicker line ("04 / GITHUB STATS") and a Bricolage title below it."""
    c = accent(color)
    out = [f'<rect x="{n(x)}" y="{n(y - 9)}" width="8" height="8" rx="2" fill="{c}"/>']
    out.append(doc.runs(x + 16, y, [(index + "  /  ", "mono", PAL["muted"]), (kicker.upper(), "mono", c)], 12, ls=1.6))
    out.append(doc.text(x, y + 36, title, "bold", title_size, PAL["text"], fit=max_w))
    return "".join(out)


def chip(doc: Doc, x, y, label: str, *, f: str = "mono", size: float = 11, fg: str | None = None,
         bg: str | None = None, stroke: str | None = None, pad: float = 10, h: float = 24,
         anchor: str = "start", dot: str | None = None, ls: float = 0.8, glyph_name: str | None = None,
         rx: float | None = None) -> tuple[str, float]:
    """Rounded pill. (x, y) is the left (or right/centre) edge and vertical centre."""
    fg = fg or PAL["text"]
    tw = doc.measure(label, f, size, ls)
    extra_l = 14 if dot else (16 if glyph_name else 0)
    w = tw + pad * 2 + extra_l
    x0 = x if anchor == "start" else (x - w if anchor == "end" else x - w / 2)
    s = [f'<rect x="{n(x0)}" y="{n(y - h / 2)}" width="{n(w)}" height="{n(h)}" rx="{n(h / 2 if rx is None else rx)}"'
         f' fill="{bg or "none"}"{f" stroke={chr(34)}{stroke}{chr(34)} stroke-width={chr(34)}1{chr(34)}" if stroke else ""}/>']
    if dot:
        s.append(f'<circle cx="{n(x0 + pad + 3.5)}" cy="{n(y)}" r="3.5" fill="{dot}"/>')
    if glyph_name:
        s.append(glyph(glyph_name, x0 + pad + 5, y, 12, fg))
    s.append(doc.text(x0 + pad + extra_l, y + size * 0.36, label, f, size, fg, ls=ls))
    return "".join(s), w


DATA_LABELS = {
    "live": ("LIVE", "sage"),
    "sample": ("SAMPLE DATA", "blush"),
    "unavailable": ("DATA UNAVAILABLE", "muted"),
    "partial": ("PARTIAL DATA", "butter"),
}


def status_chip(doc: Doc, x_right, y, kind: str, date: dt.date | None = None) -> str:
    """Data-source indicator shown on every card that depends on live data."""
    label, col = DATA_LABELS[kind]
    if kind == "live" and date:
        label = f"LIVE · {fmt_short(date).upper()}"
    c = accent(col)
    markup, _ = chip(doc, x_right, y, label, fg=c, bg=PAL["panel2"], stroke=PAL["border"], anchor="end", dot=c, size=10.5, h=24)
    return markup


def sample_note(doc: Doc, x, y, reason: str, anchor: str = "start", max_w: float | None = None) -> str:
    txt = f"Illustrative sample values: {reason}. Live GitHub data replaces them on the next workflow run."
    size = 11 if max_w is None else doc.fit(txt, "mono", 11, max_w, min_size=8)
    return doc.text(x, y, txt, "mono", size, PAL["blush"], anchor=anchor, opacity=0.9)


# ── icons ───────────────────────────────────────────────────────────────────


def icon_meta(key: str) -> dict:
    if key in ICONS["icons"]:
        return {"kind": "path", **ICONS["icons"][key]}
    if key in ICONS["monograms"]:
        return {"kind": "mono", **ICONS["monograms"][key]}
    raise KeyError(f"unknown icon '{key}' (add it to profile/icons.json)")


def icon(doc: Doc, key: str, cx, cy, size, color: str | None = None, outline: str | None = None) -> str:
    """Brand logo centred at (cx, cy). Simple Icons paths, or a labelled text monogram."""
    meta = icon_meta(key)
    fill = color or "#" + meta["hex"]
    if meta["kind"] == "path":
        pid = doc.define(f"icon-{key}", lambda i: f'<path id="{i}" d="{meta["path"]}"/>')
        s = size / 24
        stroke = ""
        if outline:
            stroke = f' stroke="{outline}" stroke-width="{n(0.9)}" stroke-linejoin="round" paint-order="stroke"'
        return (f'<use href="#{pid}" transform="translate({n(cx - size / 2)} {n(cy - size / 2)}) scale({n(s)})" '
                f'fill="{fill}"{stroke}/>')
    txt = meta["text"]
    fs = doc.fit(txt, "display", size * 0.62, size * 1.05, min_size=6)
    return doc.text(cx, cy + fs * 0.36, txt, "display", fs, fill, anchor="middle", ls=-0.2)


def needs_outline(key: str) -> bool:
    meta = icon_meta(key)
    return luminance("#" + meta["hex"]) > 0.55


# Custom line glyphs drawn for GopiVerse on a 24-unit grid (not brand logos).
GLYPHS = {
    "pin": '<path d="M12 21s-6.5-6.1-6.5-11.2A6.5 6.5 0 0 1 18.5 9.8C18.5 14.9 12 21 12 21Z"/><circle cx="12" cy="9.8" r="2.4"/>',
    "cap": '<path d="M2.5 9 12 4.5 21.5 9 12 13.5Z"/><path d="M6.5 11v4.6c1.4 1.5 3.4 2.3 5.5 2.3s4.1-.8 5.5-2.3V11"/><path d="M21.5 9v5.5"/>',
    "chart": '<path d="M4 20h16"/><path d="M6.5 16.5v-4"/><path d="M11 16.5V8"/><path d="M15.5 16.5v-6"/><path d="M20 16.5V5"/><path d="m5 9.5 5-4 4.5 3 5.5-5"/>',
    "spark": '<path d="M12 3.5 13.9 10l6.6 2-6.6 2L12 20.5 10.1 14l-6.6-2 6.6-2Z"/><path d="M19 3.5v3M17.5 5h3"/>',
    "mail": '<rect x="3" y="5.5" width="18" height="13" rx="2.5"/><path d="m4 7.5 8 6 8-6"/>',
    "globe": '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17"/><path d="M12 3.5c2.4 2.4 3.6 5.2 3.6 8.5s-1.2 6.1-3.6 8.5c-2.4-2.4-3.6-5.2-3.6-8.5S9.6 5.9 12 3.5Z"/>',
    "profile": '<rect x="3" y="3.5" width="18" height="17" rx="3"/><circle cx="12" cy="10" r="3"/><path d="M6.8 17.2c1.1-2 3-3.1 5.2-3.1s4.1 1.1 5.2 3.1"/>',
    "arrow": '<path d="M7 17 17 7"/><path d="M9 7h8v8"/>',
    "star": '<path d="m12 3.6 2.6 5.3 5.8.8-4.2 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8L3.6 9.7l5.8-.8Z"/>',
    "check": '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    "commit": '<circle cx="12" cy="12" r="3.6"/><path d="M3 12h5.4M15.6 12H21"/>',
    "pr": '<circle cx="6.5" cy="5.5" r="2.3"/><circle cx="6.5" cy="18.5" r="2.3"/><circle cx="17.5" cy="18.5" r="2.3"/><path d="M6.5 7.8v8.4"/><path d="M17.5 16.2V9.5a3 3 0 0 0-3-3H11"/><path d="m13 4.5-2 2 2 2"/>',
    "issue": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="1.6"/>',
    "repo": '<path d="M5.5 19V5.5A2 2 0 0 1 7.5 3.5H19v13H7.5a2 2 0 0 0-2 2Z"/><path d="M5.5 19a2 2 0 0 0 2 1.5H19"/><path d="M9.5 3.5v6l2-1.4 2 1.4v-6"/>',
    "users": '<circle cx="9" cy="8.5" r="3.2"/><path d="M3.5 19c.6-3 2.8-4.8 5.5-4.8s4.9 1.8 5.5 4.8"/><circle cx="17" cy="9.5" r="2.4"/><path d="M16.2 14.4c2.3.2 3.8 1.8 4.3 4.6"/>',
    "calendar": '<rect x="3.5" y="5" width="17" height="15.5" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
    "flame": '<path d="M12 21c-3.9 0-6.5-2.6-6.5-6 0-4.2 3.8-6 3.6-11 3.5 2.1 4.6 5 4.4 7.5 1-.7 1.6-2 1.7-3.3 1.9 1.6 3.3 4.1 3.3 6.8 0 3.4-2.6 6-6.5 6Z"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "code": '<path d="m8.5 7-5 5 5 5M15.5 7l5 5-5 5"/>',
    "cube": '<path d="M12 3 20 7.5v9L12 21l-8-4.5v-9Z"/><path d="M12 12 20 7.5M12 12 4 7.5M12 12v9"/>',
}


def glyph(name: str, cx, cy, size, color: str, sw: float = 1.8, fill: str = "none") -> str:
    s = size / 24
    return (f'<g transform="translate({n(cx - size / 2)} {n(cy - size / 2)}) scale({n(s)})" fill="{fill}" stroke="{color}" '
            f'stroke-width="{n(sw)}" stroke-linecap="round" stroke-linejoin="round">{GLYPHS[name]}</g>')


# ── glossy cream sphere (technology orbit, header orbit) ─────────────────────


def sphere_defs(doc: Doc) -> dict:
    return {
        "body": rad_grad(doc, "sph-body", [(0, "#FFFFFF"), (0.38, "#F7F2EA"), (0.72, "#E0D7C9"), (1, "#B7AD9E")],
                         cx=0.42, cy=0.38, r=0.62, fx=0.34, fy=0.28),
        "rim": rad_grad(doc, "sph-rim", [(0, "#3A2E22", 0), (0.78, "#3A2E22", 0), (1, "#3A2E22", 0.42)]),
        "spec": rad_grad(doc, "sph-spec", [(0, "#FFFFFF", 0.95), (1, "#FFFFFF", 0)]),
        "shadow": rad_grad(doc, "sph-shadow", [(0, "#000000", 0.55), (1, "#000000", 0)]),
    }


def sphere(doc: Doc, cx, cy, r, inner: str = "", shadow: bool = True) -> str:
    d = sphere_defs(doc)
    out = []
    if shadow:
        out.append(f'<ellipse cx="{n(cx)}" cy="{n(cy + r * 0.98)}" rx="{n(r * 0.86)}" ry="{n(r * 0.22)}" fill="url(#{d["shadow"]})"/>')
    out.append(f'<circle cx="{n(cx)}" cy="{n(cy)}" r="{n(r)}" fill="url(#{d["body"]})"/>')
    out.append(inner)
    out.append(f'<circle cx="{n(cx)}" cy="{n(cy)}" r="{n(r)}" fill="url(#{d["rim"]})"/>')
    out.append(f'<ellipse cx="{n(cx - r * 0.34)}" cy="{n(cy - r * 0.46)}" rx="{n(r * 0.34)}" ry="{n(r * 0.19)}" '
               f'transform="rotate(-28 {n(cx - r * 0.34)} {n(cy - r * 0.46)})" fill="url(#{d["spec"]})"/>')
    return "".join(out)


def shine(doc: Doc, w, h, dur: float, at: float, length: float = 1.1, opacity: float = 0.22,
          clip: str | None = None, color: str = "#FFFFFF") -> str:
    """Diagonal light sweep crossing a w×h box once per `dur` seconds (motion layer only)."""
    if not doc.anim:
        return ""
    gid = lin_grad(doc, f"shine-{color}", [(0, color, 0), (0.5, color, opacity), (1, color, 0)])
    band = max(w, h) * 0.32
    x0, x1 = -band * 2 - h * 0.6, w + band
    mv = animate_t("translate", [(0, f"{n(x0)} 0"), (at, f"{n(x0)} 0"), (at + length, f"{n(x1)} 0", "inout"),
                                 (dur, f"{n(x1)} 0")], dur)
    cp = f' clip-path="url(#{clip})"' if clip else ""
    return (f'<g{cp}><g>{mv}<rect x="0" y="{n(-h * 0.5)}" width="{n(band)}" height="{n(h * 2)}" '
            f'transform="skewX(-22)" fill="url(#{gid})"/></g></g>')


# ════════════════════════════════════════════════════════════════════════════
# 6. Data
# ════════════════════════════════════════════════════════════════════════════


class DataError(Exception):
    """A recoverable problem retrieving live data. The message never holds secrets."""


class Http:
    """Polite HTTP client: User-Agent, timeouts, small pauses and bounded retries."""

    def __init__(self):
        net = CFG["network"]
        self.ua = net["user_agent"]
        self.timeout = float(net["timeout_seconds"])
        self.retries = int(net["retries"])
        self.pause = float(net["pause_seconds"])

    def request(self, url: str, data: bytes | None = None, headers: dict | None = None, accept: str = "*/*") -> bytes:
        if OFFLINE:
            raise DataError("offline mode (GOPIVERSE_OFFLINE=1)")
        hdrs = {"User-Agent": self.ua, "Accept": accept}
        hdrs.update(headers or {})
        last = "unknown error"
        for attempt in range(self.retries + 1):
            if attempt:
                time.sleep(self.pause * (2 ** attempt))
            req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data is not None else "GET")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read()
                time.sleep(self.pause)
                return body
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if e.code not in (429, 500, 502, 503, 504):
                    break
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = type(e).__name__
        raise DataError(f"{url.split('?')[0]} failed: {last}")


HTTP = Http()


def graphql(query: str, variables: dict) -> dict:
    token = github_token()
    if not token:
        raise DataError("GITHUB_TOKEN is not set")
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    raw = HTTP.request(GRAPHQL_URL, data=body, accept="application/json",
                       headers={"Authorization": f"bearer {token}", "Content-Type": "application/json"})
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("errors"):
        msg = "; ".join(str(e.get("message", "?")) for e in payload["errors"])[:300]
        raise DataError(f"GraphQL error: {msg}")
    if not payload.get("data") or not payload["data"].get("user", True):
        raise DataError("GraphQL returned no data")
    return payload["data"]


Q_PROFILE = """
query($login: String!) {
  user(login: $login) {
    login name avatarUrl(size: 460) createdAt
    followers { totalCount }
    publicRepos: repositories(ownerAffiliations: OWNER, privacy: PUBLIC) { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    repositoriesContributedTo(contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]) { totalCount }
    contributionsCollection {
      contributionYears totalCommitContributions restrictedContributionsCount startedAt endedAt
      contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }
    }
  }
}"""

Q_REPOS = """
query($login: String!, $after: String) {
  user(login: $login) {
    repositories(first: 100, after: $after, ownerAffiliations: OWNER, orderBy: {field: NAME, direction: ASC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name isFork stargazerCount
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          totalCount pageInfo { hasNextPage endCursor } edges { size node { name } }
        }
      }
    }
  }
}"""

Q_REPO_LANGS = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    languages(first: 100, after: $after, orderBy: {field: SIZE, direction: DESC}) {
      pageInfo { hasNextPage endCursor } edges { size node { name } }
    }
  }
}"""

Q_PROJECT = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    isPrivate url
    primaryLanguage { name }
    languages(first: 10, orderBy: {field: SIZE, direction: DESC}) { totalSize edges { size node { name } } }
    repositoryTopics(first: 30) { nodes { topic { name } } }
    packageJson: object(expression: "HEAD:package.json") { ... on Blob { text } }
  }
}"""


@dataclass
class GitHubData:
    """Everything the cards need from GitHub. JSON-serialisable for snapshots."""
    login: str
    name: str
    avatar_url: str
    created_at: str
    followers: int
    public_repos: int
    pull_requests: int
    issues: int
    contributed_to: int
    stars: int
    commits_year: int
    commits_all: int
    total_year: int
    total_all: int
    restricted_year: int
    year_start: str
    year_end: str
    year_days: list = field(default_factory=list)     # [[iso_date, count], …] of the last-year calendar
    days: dict = field(default_factory=dict)          # all-time {iso_date: count}
    languages: list = field(default_factory=list)     # [[name, bytes], …]
    excluded_languages: list = field(default_factory=list)
    projects: dict = field(default_factory=dict)      # repo -> verified metadata
    first_year: int = 0


def _calendar_days(cal: dict) -> list[list]:
    out = []
    for week in cal["weeks"]:
        for d in week["contributionDays"]:
            out.append([d["date"], int(d["contributionCount"])])
    return out


def fetch_github(login: str) -> GitHubData:
    """Live data from the GitHub GraphQL API (paginated where needed)."""
    u = graphql(Q_PROFILE, {"login": login})["user"]
    if u is None:
        raise DataError(f"user '{login}' not found")
    cc = u["contributionsCollection"]
    year_days = _calendar_days(cc["contributionCalendar"])

    # Owned repositories: stars on all of them, language bytes on non-forks.
    stars, lang_bytes, after = 0, {}, None
    while True:
        page = graphql(Q_REPOS, {"login": login, "after": after})["user"]["repositories"]
        for repo in page["nodes"]:
            stars += int(repo["stargazerCount"])
            if repo["isFork"]:
                continue
            langs = repo["languages"]
            edges = list(langs["edges"])
            l_after = langs["pageInfo"]["endCursor"] if langs["pageInfo"]["hasNextPage"] else None
            while l_after:
                more = graphql(Q_REPO_LANGS, {"owner": login, "name": repo["name"], "after": l_after})["repository"]["languages"]
                edges += more["edges"]
                l_after = more["pageInfo"]["endCursor"] if more["pageInfo"]["hasNextPage"] else None
            for e in edges:
                lang_bytes[e["node"]["name"]] = lang_bytes.get(e["node"]["name"], 0) + int(e["size"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]

    # Every contribution year, a few years per request via aliases.
    years = sorted(int(y) for y in cc["contributionYears"]) or [dt.date.today().year]
    days: dict[str, int] = {}
    commits_all = 0
    end_iso = cc["endedAt"]
    for chunk_start in range(0, len(years), 4):
        chunk = years[chunk_start:chunk_start + 4]
        fields = []
        for y in chunk:
            to = f"{y}-12-31T23:59:59Z"
            if to > end_iso:
                to = end_iso
            fields.append(
                f'y{y}: contributionsCollection(from: "{y}-01-01T00:00:00Z", to: "{to}") '
                "{ totalCommitContributions contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } } }")
        q = "query($login: String!) { user(login: $login) { " + " ".join(fields) + " } }"
        data = graphql(q, {"login": login})["user"]
        for y in chunk:
            coll = data[f"y{y}"]
            commits_all += int(coll["totalCommitContributions"])
            for iso, c in _calendar_days(coll["contributionCalendar"]):
                if iso.startswith(str(y)):
                    days[iso] = c
    for iso, c in year_days:          # the rolling calendar is authoritative for recent days
        days[iso] = c

    excluded = [x for x in CFG["languages"]["exclude"] if x in lang_bytes]
    langs = sorted(((k, v) for k, v in lang_bytes.items() if k not in excluded), key=lambda kv: (-kv[1], kv[0]))

    return GitHubData(
        login=u["login"], name=u.get("name") or CFG["profile"]["name"], avatar_url=u["avatarUrl"],
        created_at=u["createdAt"][:10], followers=u["followers"]["totalCount"],
        public_repos=u["publicRepos"]["totalCount"], pull_requests=u["pullRequests"]["totalCount"],
        issues=u["issues"]["totalCount"], contributed_to=u["repositoriesContributedTo"]["totalCount"],
        stars=stars, commits_year=cc["totalCommitContributions"], commits_all=commits_all,
        total_year=cc["contributionCalendar"]["totalContributions"], total_all=sum(days.values()),
        restricted_year=cc["restrictedContributionsCount"], year_start=cc["startedAt"][:10],
        year_end=year_days[-1][0] if year_days else cc["endedAt"][:10], year_days=year_days, days=days,
        languages=[list(x) for x in langs], excluded_languages=excluded, first_year=years[0],
    )


def fetch_project_meta(repo: str) -> dict:
    """Verified metadata of a project repository: visibility, language and detected stack."""
    owner, name = repo.split("/", 1)
    r = graphql(Q_PROJECT, {"owner": owner, "name": name}).get("repository")
    if not r:
        raise DataError(f"repository {repo} not visible")
    tmap = CFG["detect_tech_map"]
    total = max(1, int(r["languages"]["totalSize"] or 0))
    detected: list[str] = []

    def add(k):
        if k and k not in detected:
            detected.append(k)
    pkg = (r.get("packageJson") or {}).get("text")
    if pkg:
        try:
            deps = json.loads(pkg)
            names = {**deps.get("dependencies", {}), **deps.get("devDependencies", {})}
            for dep, k in tmap.get("packages", {}).items():
                if dep in names:
                    add(k)
        except (ValueError, AttributeError):
            pass
    for t in r["repositoryTopics"]["nodes"]:
        add(tmap["topics"].get(t["topic"]["name"].lower()))
    for e in r["languages"]["edges"]:
        if int(e["size"]) / total >= 0.05:
            add(tmap["languages"].get(e["node"]["name"]))
    return {"public": not r["isPrivate"], "url": r["url"],
            "language": (r.get("primaryLanguage") or {}).get("name"), "tech": detected[:6]}


def parse_achievements(page: str) -> list[dict]:
    """Achievement names and tiers from github.com/<user>?tab=achievements."""
    found: dict[str, int] = {}
    order: list[str] = []
    marks = list(re.finditer(r'alt="Achievement: ([^"]+)"', page))
    for i, m in enumerate(marks):
        name = htmllib.unescape(m.group(1)).strip()
        end = marks[i + 1].start() if i + 1 < len(marks) else m.end() + 3000
        window = page[m.end():min(end, m.end() + 3000)]
        t = re.search(r'achievement-tier-label[^"]*"[^>]*>\s*x(\d+)\s*<', window)
        tier = int(t.group(1)) if t else 1
        if not name:
            continue
        if name not in found:
            order.append(name)
            found[name] = tier
        else:
            found[name] = max(found[name], tier)
    return [{"name": k, "tier": found[k]} for k in order]


def fetch_achievements(login: str) -> list[dict]:
    raw = HTTP.request(f"https://github.com/{login}?tab=achievements", accept="text/html")
    items = parse_achievements(raw.decode("utf-8", "replace"))
    if not items:
        raise DataError("no achievements could be read from the public profile page")
    return items


# ── avatar ──────────────────────────────────────────────────────────────────


def woff_to_pil(face_key: str, size: int) -> ImageFont.FreeTypeFont:
    f = TTFont(face(face_key).paths[0], recalcTimestamp=False)
    f.flavor = None
    buf = io.BytesIO()
    f.save(buf)
    buf.seek(0)
    return ImageFont.truetype(buf, size)


class Avatar:
    """Square avatar image plus helpers for embedding and tile sampling."""

    def __init__(self, img: Image.Image, live: bool):
        img = img.convert("RGB")
        side = min(img.size)
        left, top = (img.width - side) // 2, (img.height - side) // 2
        self.img = img.crop((left, top, left + side, top + side)).resize((512, 512), Image.LANCZOS)
        self.live = live

    @staticmethod
    def placeholder() -> "Avatar":
        """Deterministic monogram used when the real avatar cannot be downloaded."""
        S = 512
        img = Image.new("RGB", (S, S), PAL["panel2"])
        px = img.load()
        c1, c2, c3 = hex_rgb(PAL["tangerine"]), hex_rgb(PAL["blush"]), hex_rgb("#2A2018")
        for y in range(S):
            for x in range(S):
                t = min(1.0, math.hypot(x - S * 0.32, y - S * 0.28) / (S * 0.95))
                if t < 0.55:
                    k = t / 0.55
                    col = tuple(c1[i] + (c2[i] - c1[i]) * k for i in range(3))
                else:
                    k = (t - 0.55) / 0.45
                    col = tuple(c2[i] + (c3[i] - c2[i]) * k for i in range(3))
                px[x, y] = tuple(int(v) for v in col)
        d = ImageDraw.Draw(img)
        fnt = woff_to_pil("display", 210)
        d.text((S / 2, S / 2 + 8), "GK", font=fnt, fill=hex_rgb(PAL["ink"]), anchor="mm")
        return Avatar(img, live=False)

    def data_uri(self, size: int, quality: int = 84) -> str:
        buf = io.BytesIO()
        self.img.resize((size, size), Image.LANCZOS).save(buf, "JPEG", quality=quality, optimize=True,
                                                          progressive=False, subsampling=0)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    def tiles(self, radius: float, target: int = 450) -> list[tuple[float, float, float, str]]:
        """~target square tiles covering a circle of `radius`, coloured from the photo."""
        def cells(s):
            k = int(math.ceil(radius / s))
            out = []
            for j in range(-k, k):
                for i in range(-k, k):
                    cx, cy = (i + 0.5) * s, (j + 0.5) * s
                    if math.hypot(cx, cy) <= radius - s * 0.15:
                        out.append((cx, cy))
            return out
        best = min((abs(len(cells(radius * 2 / k)) - target), k) for k in range(16, 32))[1]
        s = radius * 2 / best
        grid = cells(s)
        small = self.img.resize((best * 4, best * 4), Image.BOX)
        scale = best * 4 / (radius * 2)
        out = []
        for cx, cy in grid:
            x0 = int((cx - s / 2 + radius) * scale)
            y0 = int((cy - s / 2 + radius) * scale)
            box = small.crop((x0, y0, x0 + 4, y0 + 4)).resize((1, 1), Image.BOX)
            out.append((cx, cy, s, rgb_hex(*box.getpixel((0, 0)))))
        return out


def fetch_avatar(url: str | None, login: str) -> Avatar:
    for candidate in [u for u in (url, f"https://avatars.githubusercontent.com/{login}?s=460") if u]:
        try:
            raw = HTTP.request(candidate, accept="image/*")
            img = Image.open(io.BytesIO(raw))
            img.load()
            return Avatar(img, live=True)
        except (DataError, OSError) as e:
            log("avatar:", e)
    raise DataError("avatar could not be downloaded")


# ── derived metrics ─────────────────────────────────────────────────────────


@dataclass
class Streak:
    length: int
    start: dt.date | None
    end: dt.date | None


def longest_streak(days: dict[dt.date, int]) -> Streak:
    best = Streak(0, None, None)
    run_start, run_len, prev = None, 0, None
    for d in sorted(days):
        if days[d] > 0:
            if prev is not None and (d - prev).days == 1 and run_len:
                run_len += 1
            else:
                run_start, run_len = d, 1
            if run_len > best.length or (run_len == best.length and run_len):
                best = Streak(run_len, run_start, d)
        else:
            run_len = 0
        prev = d
    return best


def current_streak(days: dict[dt.date, int], today: dt.date) -> Streak:
    """Consecutive active days ending today, or yesterday when today has no contributions yet."""
    end = today if days.get(today, 0) > 0 else today - dt.timedelta(days=1)
    if days.get(end, 0) <= 0:
        return Streak(0, None, None)
    d, length = end, 0
    while days.get(d, 0) > 0:
        length += 1
        d -= dt.timedelta(days=1)
    return Streak(length, d + dt.timedelta(days=1), end)


def quantile_levels(counts: list[int]) -> list[int]:
    """Cut points for heat levels 1-5 from the 20/40/60/80th percentiles of non-zero values."""
    nz = sorted(c for c in counts if c > 0)
    if not nz:
        return [1, 2, 3, 4]
    return [nz[min(len(nz) - 1, int(len(nz) * p))] for p in (0.2, 0.4, 0.6, 0.8)]


def heat_level(c: int, cuts: list[int]) -> int:
    if c <= 0:
        return 0
    for i, cut in enumerate(cuts):
        if c <= cut:
            return i + 1
    return 5


class Metrics:
    """Streaks, weekly sums, recent activity and other values derived from the calendar."""

    def __init__(self, d: GitHubData):
        self.d = d
        self.days = {dt.date.fromisoformat(k): int(v) for k, v in d.days.items()}
        self.year = [(dt.date.fromisoformat(k), int(v)) for k, v in d.year_days]
        self.today = self.year[-1][0] if self.year else max(self.days)
        self.created = dt.date.fromisoformat(d.created_at)
        self.current = current_streak(self.days, self.today)
        self.longest = longest_streak(self.days)
        self.cuts = quantile_levels([c for _, c in self.year])
        self.busiest = max(self.year, key=lambda x: (x[1], x[0])) if self.year else (self.today, 0)
        self.recent = [(self.today - dt.timedelta(days=i), self.days.get(self.today - dt.timedelta(days=i), 0))
                       for i in range(59, -1, -1)]
        sums = []
        for wk in range(52):
            end = self.today - dt.timedelta(days=7 * (51 - wk))
            sums.append(sum(self.days.get(end - dt.timedelta(days=k), 0) for k in range(7)))
        self.weekly = sums
        self.first_day = min(self.days) if self.days else self.created
        years = (self.today - self.created).days / 365.2425
        self.years_on_github = years
        self.full_years = int(years)

    def grid(self) -> list[list[tuple[dt.date, int] | None]]:
        """53 columns × 7 rows (Sunday first) ending with the week that contains today."""
        last_sunday = self.today - dt.timedelta(days=(self.today.weekday() + 1) % 7)
        first_sunday = last_sunday - dt.timedelta(weeks=52)
        lookup = dict(self.year)
        cols = []
        for w in range(53):
            col = []
            for r in range(7):
                day = first_sunday + dt.timedelta(days=7 * w + r)
                col.append((day, lookup.get(day, self.days.get(day, 0))) if day <= self.today and day >= self.year[0][0] else None)
            cols.append(col)
        return cols


# ── sample data (clearly labelled on every card that shows it) ───────────────


def sample_github(today: dt.date) -> GitHubData:
    rng = random.Random("gopiverse-sample-v1")
    created = dt.date(today.year - 3, 8, 14)
    days: dict[str, int] = {}
    d = created
    while d <= today:
        wd = d.weekday()
        base = 0.55 if wd < 5 else 0.3
        season = 0.25 * math.sin((d.toordinal() % 365) / 365 * 2 * math.pi) + 0.25 * ((d - created).days / (today - created).days)
        active = rng.random() < base + season
        c = int(rng.expovariate(1 / (3.2 + 4 * season))) + 1 if active else 0
        if (today - d).days < 11:
            c = max(c, 1 + rng.randint(0, 5))
        days[d.isoformat()] = min(c, 28)
        d += dt.timedelta(days=1)
    start = today - dt.timedelta(days=364)
    start -= dt.timedelta(days=(start.weekday() + 1) % 7)
    year_days = [[k, v] for k, v in sorted(days.items()) if k >= start.isoformat()]
    total_year = sum(v for _, v in year_days)
    return GitHubData(
        login=USERNAME, name=CFG["profile"]["name"], avatar_url="", created_at=created.isoformat(),
        followers=48, public_repos=27, pull_requests=64, issues=19, contributed_to=11, stars=86,
        commits_year=int(total_year * 0.82), commits_all=int(sum(days.values()) * 0.8), total_year=total_year,
        total_all=sum(days.values()), restricted_year=0, year_start=start.isoformat(), year_end=today.isoformat(),
        year_days=year_days, days=days,
        languages=[["JavaScript", 412_000], ["TypeScript", 298_000], ["Python", 176_000], ["CSS", 88_000],
                   ["HTML", 61_000], ["GLSL", 14_000], ["Shell", 5_200]],
        first_year=created.year,
    )


# ── context: everything a card renderer receives ─────────────────────────────


@dataclass
class Ctx:
    gh: GitHubData
    m: Metrics
    source: str                  # "live" | "sample"
    reason: str                  # why live data is missing ("" when live)
    avatar: Avatar
    achievements: list | None
    achievements_reason: str
    projects: dict
    today: dt.date


def reference_today() -> dt.date:
    v = os.environ.get("GOPIVERSE_TODAY")
    return dt.date.fromisoformat(v) if v else dt.datetime.now(dt.timezone.utc).date()


def build_context() -> Ctx:
    snap_path = os.environ.get("GOPIVERSE_SNAPSHOT")
    if snap_path:
        return context_from_snapshot(load_json(snap_path))

    gh, source, reason = None, "sample", ""
    try:
        gh = fetch_github(USERNAME)
        source = "live"
    except DataError as e:
        reason = str(e)
        log("live GitHub data unavailable:", reason)
    if gh is None:
        gh = sample_github(reference_today())
        reason = "GITHUB_TOKEN not set" if "GITHUB_TOKEN" in reason else "GitHub API unavailable"

    projects = {}
    if source == "live":
        for p in CFG["projects"]:
            if p.get("repo"):
                try:
                    projects[p["repo"]] = fetch_project_meta(p["repo"])
                except DataError as e:
                    log(f"project {p['repo']}:", e)

    try:
        avatar = fetch_avatar(gh.avatar_url or None, USERNAME)
    except DataError:
        avatar = Avatar.placeholder()

    try:
        achievements, ach_reason = fetch_achievements(USERNAME), ""
    except DataError as e:
        achievements, ach_reason = None, str(e)
        log("achievements unavailable:", e)

    ctx = Ctx(gh=gh, m=Metrics(gh), source=source, reason=reason, avatar=avatar, achievements=achievements,
              achievements_reason=ach_reason, projects=projects, today=reference_today())
    out = os.environ.get("GOPIVERSE_SAVE_SNAPSHOT")
    if out:
        save_snapshot(ctx, out)
    return ctx


def save_snapshot(ctx: Ctx, path: str) -> None:
    buf = io.BytesIO()
    ctx.avatar.img.save(buf, "PNG")
    snap = {"github": asdict(ctx.gh), "source": ctx.source, "reason": ctx.reason,
            "avatar_png": base64.b64encode(buf.getvalue()).decode("ascii") if ctx.avatar.live else None,
            "achievements": ctx.achievements, "achievements_reason": ctx.achievements_reason,
            "projects": ctx.projects, "today": ctx.today.isoformat()}
    Path(path).write_text(json.dumps(snap, indent=1), encoding="utf-8")
    log("snapshot saved to", path)


def context_from_snapshot(s: dict) -> Ctx:
    gh = GitHubData(**s["github"])
    if s.get("avatar_png"):
        avatar = Avatar(Image.open(io.BytesIO(base64.b64decode(s["avatar_png"]))), live=True)
    else:
        avatar = Avatar.placeholder()
    return Ctx(gh=gh, m=Metrics(gh), source=s["source"], reason=s.get("reason", ""), avatar=avatar,
               achievements=s.get("achievements"), achievements_reason=s.get("achievements_reason", ""),
               projects=s.get("projects", {}), today=dt.date.fromisoformat(s["today"]))


# ════════════════════════════════════════════════════════════════════════════
# 7. Scoring: custom activity rank and trophy tiers (documented in config.json)
# ════════════════════════════════════════════════════════════════════════════


def rank_inputs(gh: GitHubData) -> dict:
    return {"commits": gh.commits_year, "pull_requests": gh.pull_requests, "issues": gh.issues,
            "stars": gh.stars, "contributed_to": gh.contributed_to, "followers": gh.followers}


def activity_rank(values: dict) -> tuple[str, float]:
    """Deterministic custom rank: weighted, log-normalised metrics -> 0..100 -> grade."""
    score = 0.0
    for key, spec in CFG["rank"]["metrics"].items():
        v = max(0, int(values.get(key, 0)))
        score += spec["weight"] * min(1.0, math.log1p(v) / math.log1p(spec["target"]))
    score = round(score * 100, 1)
    for grade, threshold in CFG["rank"]["grades"]:
        if score >= threshold:
            return grade, score
    return CFG["rank"]["grades"][-1][0], score


TIERS = ("bronze", "silver", "gold")


def trophy_values(ctx: Ctx) -> dict:
    gh = ctx.gh
    return {"commits": gh.commits_all, "stars": gh.stars, "pull_requests": gh.pull_requests,
            "repositories": gh.public_repos, "followers": gh.followers, "issues": gh.issues,
            "years": ctx.m.full_years}


def trophy_tier(value: int, cat: dict) -> tuple[str | None, str | None, float, int | None]:
    """(tier, next tier, progress toward next 0..1, next threshold)."""
    tier = None
    for t in TIERS:
        if value >= cat[t]:
            tier = t
    if tier == "gold":
        return tier, None, 1.0, None
    nxt = TIERS[0] if tier is None else TIERS[TIERS.index(tier) + 1]
    lo = 0 if tier is None else cat[tier]
    hi = cat[nxt]
    return tier, nxt, max(0.0, min(1.0, (value - lo) / max(1, hi - lo))), hi


# ════════════════════════════════════════════════════════════════════════════
# 8. Card renderers
# ════════════════════════════════════════════════════════════════════════════
# Each renderer returns a list of (file name, svg text, data status).


def data_status(ctx: Ctx) -> str:
    return "live" if ctx.source == "live" else "sample"


# ── 01 · animated profile header ───────────────────────────────────────────


def typewriter_points(text_len: int, cw: float, t_start: float, t_hold_end: float, type_s: float, del_s: float):
    pts_ = [(0, 0)]
    for k in range(1, text_len + 1):
        pts_.append((t_start + k * type_s, k * cw))
    for j in range(1, text_len + 1):
        pts_.append((t_hold_end + j * del_s, (text_len - j) * cw))
    return pts_


def card_header(ctx: Ctx):
    P = CFG["profile"]
    live = ctx.source == "live"
    m, gh = ctx.m, ctx.gh
    doc = Doc("header", FULL_W, 560, f"{P['name']}: {P['brand']} profile header",
              f"Animated header: circular GitHub avatar assembled from photo tiles inside a spinning tangerine, butter and sage "
              f"ring with 52 weekly contribution bars and eight orbiting technology logos; terminal heading, name, roles "
              f"{' and '.join(P['roles'])}, location and education, and GitHub counters.")
    doc.status = "live" if live and ctx.avatar.live else ("partial" if live or ctx.avatar.live else "unavailable")
    CX, CY, R = 300, 282, 118
    DUR = 14.0
    ORBIT_R = 206
    tiles = ctx.avatar.tiles(R, 450)
    rng = random.Random("gopiverse-header-tiles")
    tile_plan = []
    for (tx, ty, s, col) in tiles:
        q = math.hypot(tx, ty) / R
        ang = math.atan2(ty, tx) + rng.uniform(-0.9, 0.9)
        dist = rng.uniform(150, 330)
        off = (round(math.cos(ang) * dist), round(math.sin(ang) * dist))
        rot = round(rng.uniform(-210, 210))
        ta = 1.0 + 2.1 * q + rng.uniform(0, 0.7)
        td = 10.5 + rng.uniform(0, 0.8) + 0.5 * (1 - q)
        tile_plan.append((tx, ty, s, col, off, rot, ta, td))

    tile_h = tiles[0][2] / 2 - 0.35 if tiles else 6
    tile_id = doc.define("tile", lambda i: f'<rect id="{i}" x="{n(-tile_h)}" y="{n(-tile_h)}" width="{n(2 * tile_h)}" height="{n(2 * tile_h)}" rx="1.4"/>')
    av_uri = ctx.avatar.data_uri(300)
    av_id = doc.define("avatar-img", lambda i: f'<image id="{i}" href="{av_uri}" width="{2 * R}" height="{2 * R}" preserveAspectRatio="xMidYMid slice"/>')
    av_clip = doc.define("avatar-clip", lambda i: f'<clipPath id="{i}"><circle cx="{CX}" cy="{CY}" r="{R}"/></clipPath>')
    ring_g = lin_grad(doc, "ring", [(0, PAL["tangerine"]), (0.5, PAL["butter"]), (1, PAL["sage"])], 0, 0, 1, 1)
    halo = rad_grad(doc, "halo", [(0, PAL["tangerine"], 0.22), (0.55, PAL["tangerine"], 0.06), (1, PAL["tangerine"], 0)])
    scan_g = lin_grad(doc, "scan", [(0, "#FFFFFF", 0), (0.5, "#FFFFFF", 0.38), (1, "#FFFFFF", 0)])
    weekly = m.weekly if live else [0] * 52
    wmax = max(weekly) or 1
    wcuts = quantile_levels(weekly)
    x0 = 588
    roles = P["roles"]

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "tangerine", (0.22, 0.5), glow2="sage", glow2_at=(1.0, 0.0))
        o = [fo]
        o.append(f'<circle cx="{CX}" cy="{CY}" r="250" fill="url(#{halo})"/>')
        # orbit path
        o.append(f'<circle cx="{CX}" cy="{CY}" r="{ORBIT_R}" fill="none" stroke="{PAL["muted"]}" stroke-opacity="0.35" '
                 f'stroke-width="1.2" stroke-dasharray="2 7" stroke-linecap="round"/>')
        # 52 weekly contribution bars
        r0 = R + 25
        for i, v in enumerate(weekly):
            a = math.radians(-90 + (i + 0.5) * 360 / 52)
            ln = 5 + 25 * math.sqrt(v / wmax) if live else 7
            col = HEAT[heat_level(v, wcuts)] if live and v else ("#2B2F35" if live else "#2B2F35")
            x1, y1 = CX + r0 * math.cos(a), CY + r0 * math.sin(a)
            x2, y2 = CX + (r0 + ln) * math.cos(a), CY + (r0 + ln) * math.sin(a)
            an = ""
            if anim and live:
                t = 0.6 + 12.6 * i / 52
                an = animate("opacity", [(0, 0.72), (t - 0.5, 0.72), (t, 1, "out"), (t + 0.9, 0.72, "inout")], DUR)
            o.append(f'<line x1="{n(x1)}" y1="{n(y1)}" x2="{n(x2)}" y2="{n(y2)}" stroke="{col}" stroke-width="4.2" '
                     f'stroke-linecap="round" opacity="{0.72 if anim and live else 0.9}">{an}</line>')
        # spinning gradient ring
        circ = 2 * math.pi * (R + 12)
        o.append(f'<circle cx="{CX}" cy="{CY}" r="{R + 12}" fill="none" stroke="{PAL["border"]}" stroke-width="5"/>')
        o.append(f'<circle cx="{CX}" cy="{CY}" r="{R + 12}" fill="none" stroke="url(#{ring_g})" stroke-width="5" '
                 f'stroke-linecap="round" stroke-dasharray="{n(circ * 0.7)} {n(circ * 0.3)}" '
                 f'transform="rotate(-90 {CX} {CY})">{spin(CX, CY, DUR) if anim else ""}</circle>')
        # avatar: tiles assemble, cross-fade to the photo, light scan, scatter and rebuild
        o.append(f'<circle cx="{CX}" cy="{CY}" r="{R + 1}" fill="{PAL["panel2"]}"/>')
        if anim:
            av_op = animate("opacity", [(0, 0), (4.2, 0), (5.2, 1, "inout"), (9.6, 1), (10.4, 0, "inout")], DUR)
            o.append(f'<g clip-path="url(#{av_clip})" opacity="0">{av_op}<use href="#{av_id}" x="{CX - R}" y="{CY - R}"/>'
                     f'<g>{animate_t("translate", [(0, "-300 0"), (5.6, "-300 0"), (7.0, "300 0", "inout")], DUR)}'
                     f'<rect x="{CX - 60}" y="{CY - R - 40}" width="120" height="{2 * R + 80}" fill="url(#{scan_g})" '
                     f'transform="rotate(18 {CX} {CY})"/></g></g>')
            tile_op = animate("opacity", [(0, 0), (0.6, 1, "out"), (4.6, 1), (5.4, 0, "inout"), (9.6, 0),
                                          (10.2, 1, "inout"), (12.6, 1), (13.6, 0, "inout")], DUR)
            t_markup = [f'<g opacity="0">{tile_op}']
            for (tx, ty, s, col, off, rot, ta, td) in tile_plan:
                offs = f"{n(off[0])} {n(off[1])}"
                tr = animate_t("translate", [(0, offs), (ta - 1.0, offs), (ta, "0 0", "out"), (td, "0 0"),
                                             (td + 1.1, offs, "in")], DUR)
                ro = animate_t("rotate", [(0, n(rot)), (ta - 1.0, n(rot)), (ta, "0", "out"), (td, "0"),
                                          (td + 1.1, n(rot), "in")], DUR)
                t_markup.append(f'<g transform="translate({n(CX + tx)} {n(CY + ty)})"><use href="#{tile_id}" fill="{col}"/>{tr}{ro}</g>')
            t_markup.append("</g>")
            o.append("".join(t_markup))
        else:
            o.append(f'<g clip-path="url(#{av_clip})"><use href="#{av_id}" x="{CX - R}" y="{CY - R}"/></g>')
        o.append(f'<circle cx="{CX}" cy="{CY}" r="{R}" fill="none" stroke="{PAL["text"]}" stroke-opacity="0.12" stroke-width="1"/>')
        # status bubble
        bx, by = CX + R * 0.74, CY + R * 0.74
        if anim:
            o.append(f'<circle cx="{n(bx)}" cy="{n(by)}" r="12" fill="none" stroke="{PAL["sage"]}" stroke-width="2">'
                     f'{animate("r", [(0, 12), (1.8, 26, "out"), (2.4, 26)], 2.4)}'
                     f'{animate("opacity", [(0, 0.8), (1.8, 0, "out"), (2.4, 0)], 2.4)}</circle>')
        o.append(f'<circle cx="{n(bx)}" cy="{n(by)}" r="14" fill="{PAL["sage"]}" stroke="{PAL["bg"]}" stroke-width="5"/>')
        o.append(f'<circle cx="{n(bx - 4)}" cy="{n(by - 4)}" r="3.2" fill="#FFFFFF" opacity="0.55"/>')
        # orbiting technology logos
        orb = [f'<g>{spin(CX, CY, 48) if anim else ""}']
        for k, key in enumerate(P["orbit"]):
            a = math.radians(-90 + k * 360 / len(P["orbit"]) + 22.5)
            px, py = CX + ORBIT_R * math.cos(a), CY + ORBIT_R * math.sin(a)
            counter = spin(0, 0, 48, -1) if anim else ""
            ic = icon(doc, key, 0, 0, 19, outline="#5A4A20" if needs_outline(key) else None)
            orb.append(f'<g transform="translate({n(px)} {n(py)})"><g>{counter}{sphere(doc, 0, 0, 19, ic)}</g></g>')
        orb.append("</g>")
        o.append("".join(orb))

        # ── right column ──
        o.append(doc.runs(x0, 96, [("~/github", "mono", PAL["sage"]), (" $ ", "mono", PAL["tangerine"]),
                                   ("whoami", "mono", PAL["text"])], 19))
        o.append(doc.text(x0, 178, P["name"], "display", 70, PAL["text"], fit=1236 - x0, ls=-1.2))
        o.append(doc.runs(x0, 222, [(P["brand"], "bold", PAL["tangerine"]), (" — ", "medium", PAL["muted"]),
                                    (P["tagline"], "medium", PAL["text"])], 23))
        # typewriter
        size = 24
        cw = doc.measure("M", "mono", size)
        tx = x0 + 2 * cw
        ty = 276
        o.append(doc.text(x0, ty, ">", "mono", size, PAL["tangerine"]))
        if anim:
            p1 = typewriter_points(len(roles[0]), cw, 0.4, 5.6, 0.075, 0.03)
            p2 = typewriter_points(len(roles[1]), cw, 6.6, 12.6, 0.075, 0.03)
            for idx, (role, pp) in enumerate(((roles[0], p1), (roles[1], p2))):
                cid = doc.uid("type")
                o.append(f'<clipPath id="{cid}"><rect x="{n(tx)}" y="{ty - size}" height="{n(size * 1.5)}" width="0">'
                         f'{animate("width", pp, DUR, discrete=True)}</rect></clipPath>')
                o.append(doc.text(tx, ty, role, "mono", size, PAL["text"], extra=f'clip-path="url(#{cid})"'))
            cur = [(t, tx + w) for t, w in p1 if t < 6.4] + [(t, tx + w) for t, w in p2 if t >= 6.4]
            doc.css("blink", ".gv-blink{animation:gvblink 1.05s linear infinite}"
                             "@keyframes gvblink{0%,49%{opacity:1}50%,100%{opacity:0}}")
            o.append(f'<rect class="gv-blink" x="{n(tx)}" y="{n(ty - size * 0.78)}" width="{n(cw * 0.62)}" '
                     f'height="{n(size * 0.98)}" fill="{PAL["tangerine"]}">{animate("x", cur, DUR, discrete=True)}</rect>')
        else:
            line = f"{roles[0]}  ·  {roles[1]}"
            fs = doc.fit(line, "mono", size, 1236 - tx - 16)
            o.append(doc.text(tx, ty, line, "mono", fs, PAL["text"]))
            lw = doc.measure(line, "mono", fs)
            o.append(f'<rect x="{n(tx + lw + 6)}" y="{n(ty - fs * 0.78)}" width="{n(fs * 0.36)}" height="{n(fs * 0.98)}" fill="{PAL["tangerine"]}"/>')
        # info rows with custom glyphs
        cols = [PAL["tangerine"], PAL["butter"], PAL["sage"], PAL["blush"]]
        for i, row in enumerate(P["info_rows"]):
            yy = 330 + i * 32
            o.append(f'<rect x="{x0}" y="{yy - 17}" width="26" height="26" rx="8" fill="{cols[i]}" fill-opacity="0.12"/>')
            o.append(glyph(row["icon"], x0 + 13, yy - 4, 17, cols[i], sw=1.9))
            o.append(doc.text(x0 + 38, yy + 2, row["text"], "medium", 17.5, PAL["text"], opacity=0.92))
        # counters
        stats = [("users", "FOLLOWERS", gh.followers, PAL["tangerine"]), ("star", "STARS EARNED", gh.stars, PAL["butter"]),
                 ("repo", "PUBLIC REPOS", gh.public_repos, PAL["sage"]), ("commit", "CONTRIBS · 12 MO", gh.total_year, PAL["blush"])]
        tw, gap, cy0 = 150, 12, 456
        for i, (gl, label, val, col) in enumerate(stats):
            bx_ = x0 + i * (tw + gap)
            o.append(f'<rect x="{bx_}" y="{cy0}" width="{tw}" height="72" rx="14" fill="{PAL["panel"]}" stroke="{PAL["border"]}"/>')
            o.append(f'<rect x="{bx_ + 16}" y="{cy0}" width="28" height="2.5" rx="1.25" fill="{col}"/>')
            o.append(glyph(gl, bx_ + tw - 22, cy0 + 22, 15, col, sw=1.9))
            o.append(doc.text(bx_ + 16, cy0 + 40, compact(val) if live else "—", "display", 27, PAL["text"]))
            o.append(doc.text(bx_ + 16, cy0 + 59, label, "mono", 10, PAL["muted"], ls=0.8))
        if live:
            o.append(status_chip(doc, 1240, 40, "live", ctx.m.today))
        else:
            o.append(status_chip(doc, 1240, 40, "unavailable"))
            o.append(doc.text(x0, 548, f"GitHub counters and weekly bars appear once the workflow runs with a token ({ctx.reason}).",
                              "mono", 10.5, PAL["muted"], fit=1236 - x0))
        if not ctx.avatar.live:
            o.append(chip(doc, CX, 528, "AVATAR PLACEHOLDER", fg=PAL["muted"], bg=PAL["panel2"], stroke=PAL["border"],
                          anchor="middle", size=10)[0])
        o.append(fc)
        return "".join(o)

    return [("01-header.svg", doc.render(build), doc.status)]


# ── 02 · about me as a chat application ────────────────────────────────────


def rrect_path(x, y, w, h, tl, tr, br, bl) -> str:
    return (f"M{n(x + tl)} {n(y)}H{n(x + w - tr)}A{n(tr)} {n(tr)} 0 0 1 {n(x + w)} {n(y + tr)}"
            f"V{n(y + h - br)}A{n(br)} {n(br)} 0 0 1 {n(x + w - br)} {n(y + h)}H{n(x + bl)}"
            f"A{n(bl)} {n(bl)} 0 0 1 {n(x)} {n(y + h - bl)}V{n(y + tl)}A{n(tl)} {n(tl)} 0 0 1 {n(x + tl)} {n(y)}Z")


def card_about(ctx: Ctx):
    C, P = CFG["chat"], CFG["profile"]
    DUR = 22.0
    probe = Doc("about", FULL_W, 10, "", "")
    fs, lh, padx, pady, maxw = 17.5, 25.0, 20.0, 14.0, 600.0
    layout, y = [], 124.0
    for i, msg in enumerate(C["messages"]):
        base = 0.4 + i * 2.9
        for side, txt, show, typing in (("q", msg["q"], base + 0.7, 0.7), ("a", msg["a"], base + 2.2, 1.1)):
            lines = probe.wrap(txt, "medium", fs, maxw)
            tw = max(probe.measure(l, "medium", fs) for l in lines)
            bw, bh = tw + 2 * padx, 2 * pady + fs * 0.92 + (len(lines) - 1) * lh
            bx = 48 if side == "q" else FULL_W - 48 - bw
            layout.append(dict(side=side, lines=lines, x=bx, y=y, w=bw, h=bh, show=show, typing=typing))
            y += bh + (12 if side == "q" else 22)
    input_y = y + 6
    H = int(input_y + 50 + 34)
    doc = Doc("about", FULL_W, H, f"About {P['name']}: a chat conversation",
              "Chat window with " + P["name"] + ". " + " ".join(f"Q: {m['q']} A: {m['a']}" for m in C["messages"]))
    doc.status = "live" if ctx.avatar.live else "partial"
    av_uri = ctx.avatar.data_uri(96, 86)
    av_id = doc.define("mini-avatar", lambda i: f'<image id="{i}" href="{av_uri}" width="44" height="44"/>')
    av_clip = doc.define("mini-clip", lambda i: f'<clipPath id="{i}"><circle cx="66" cy="52" r="22"/></clipPath>')
    ans_g = lin_grad(doc, "answer", [(0, shade(PAL["tangerine"], 0.08)), (1, shade(PAL["tangerine"], -0.06))], 0, 0, 0, 1)

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "tangerine", (0.85, 0.15), glow2="blush", glow2_at=(0.05, 1.0))
        o = [fo]
        o.append(f'<rect x="0" y="0" width="{FULL_W}" height="96" fill="{PAL["panel"]}" fill-opacity="0.75"/>')
        o.append(f'<line x1="0" y1="96" x2="{FULL_W}" y2="96" stroke="{PAL["border"]}"/>')
        o.append(f'<g clip-path="url(#{av_clip})"><use href="#{av_id}" x="44" y="30"/></g>')
        o.append(f'<circle cx="66" cy="52" r="22" fill="none" stroke="{PAL["tangerine"]}" stroke-width="1.5"/>')
        o.append(f'<circle cx="82" cy="68" r="6.5" fill="{PAL["sage"]}" stroke="{PAL["panel"]}" stroke-width="3"/>')
        o.append(doc.text(102, 48, P["name"], "bold", 20, PAL["text"]))
        o.append(f'<circle cx="106" cy="66" r="3.5" fill="{PAL["sage"]}">'
                 f'{animate("opacity", [(0, 1), (1, 0.35, "inout"), (2, 1, "inout")], 2) if anim else ""}</circle>')
        o.append(doc.text(116, 70, C["status"], "mono", 12.5, PAL["sage"]))
        o.append(doc.runs(FULL_W - 48, 46, [("02  /  ", "mono", PAL["muted"]), ("ABOUT ME", "mono", PAL["tangerine"])], 12,
                          anchor="end", ls=1.6))
        o.append(doc.text(FULL_W - 48, 70, f"{P['brand']} · direct messages", "mono", 11.5, PAL["muted"], anchor="end"))
        for b in layout:
            q = b["side"] == "q"
            path = rrect_path(b["x"], b["y"], b["w"], b["h"], 18, 18, 18 if q else 5, 5 if q else 18)
            fill = PAL["panel2"] if q else f"url(#{ans_g})"
            stroke = f' stroke="{PAL["line"]}"' if q else ""
            col = PAL["text"] if q else PAL["ink"]
            body = [f'<path d="{path}" fill="{fill}"{stroke}/>']
            for li, line in enumerate(b["lines"]):
                body.append(doc.text(b["x"] + padx, b["y"] + pady + fs * 0.78 + li * lh, line, "medium", fs, col))
            if not anim:
                o.append("".join(body))
                continue
            s = b["show"]
            op = animate("opacity", [(0, 0), (s, 0), (s + 0.35, 1, "out"), (20.6, 1), (21.4, 0, "inout")], DUR)
            mv = animate_t("translate", [(0, "0 14"), (s, "0 14"), (s + 0.45, "0 0", "out"), (20.6, "0 0"),
                                         (21.4, "0 8", "inout")], DUR)
            o.append(f'<g opacity="0">{op}<g>{mv}{"".join(body)}</g></g>')
            # typing indicator in the spot where the bubble appears
            t0 = s - b["typing"]
            iw, ih = 64, 38
            ix = b["x"] if q else b["x"] + b["w"] - iw
            ipath = rrect_path(ix, b["y"], iw, ih, 18, 18, 18 if q else 5, 5 if q else 18)
            dots = []
            for d in range(3):
                bounce = animate_t("translate", [(0, "0 0"), (0.25, "0 -4.5", "out"), (0.5, "0 0", "in"), (0.9, "0 0")], 0.9,
                                   begin=f"{n(d * 0.15)}s")
                dots.append(f'<circle cx="{n(ix + 21 + d * 11)}" cy="{n(b["y"] + ih / 2)}" r="3.6" '
                            f'fill="{PAL["muted"] if q else PAL["ink"]}">{bounce}</circle>')
            iop = animate("opacity", [(0, 0), (t0, 0), (t0 + 0.15, 1), (s - 0.05, 1), (s + 0.1, 0)], DUR)
            o.append(f'<g opacity="0">{iop}<path d="{ipath}" fill="{PAL["panel2"] if q else PAL["tangerine"]}"'
                     f'{stroke}/>{"".join(dots)}</g>')
        # message composer
        o.append(f'<rect x="48" y="{n(input_y)}" width="{FULL_W - 96}" height="50" rx="25" fill="{PAL["panel"]}" stroke="{PAL["border"]}"/>')
        o.append(doc.text(76, input_y + 30, "Ask me about GopiVerse…", "mono", 13.5, PAL["muted"]))
        o.append(f'<circle cx="{FULL_W - 74}" cy="{n(input_y + 25)}" r="17" fill="{PAL["tangerine"]}"/>')
        o.append(glyph("arrow", FULL_W - 74, input_y + 25, 16, PAL["ink"], sw=2.4))
        o.append(fc)
        return "".join(o)

    return [("02-about.svg", doc.render(build), doc.status)]


# ── 03 · 3D orbital technology stack ───────────────────────────────────────


def card_stack(ctx: Ctx):
    rings = CFG["stack"]
    total = sum(len(r["items"]) for r in rings)
    W, H = FULL_W, 1010
    names = "; ".join(f"{r['title']}: " + ", ".join(lbl for _, lbl in r["items"]) for r in rings)
    doc = Doc("stack", W, H, f"Technology stack: {total} tools on three orbits",
              f"Three tilted 3D orbital rings of glossy spheres with technology logos. {names}.")
    T, STEPS = 48.0, 36
    RX, RY, R_ICON = 372.0, 64.0, 25.0
    CXR = 812.0
    band_y = [262.0, 548.0, 834.0]
    dagger = "†" if face("mono").has("†") else "*"

    def depth_scale(z):
        return 0.64 + 0.44 * (z + 1) / 2

    def depth_dark(z):
        return 0.55 * (1 - z) / 2

    def label_op(z):
        return max(0.0, min(1.0, (z - 0.25) / 0.35))

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "tangerine", (0.62, 0.25), glow2="sage", glow2_at=(0.7, 0.85))
        o = [fo]
        o.append(heading(doc, 48, 60, "03", "Technology universe", "Three orbits, thirty-six tools"))
        o.append(doc.text(W - 48, 60, "What I build with · no ratings, no certification claims", "mono", 12, PAL["muted"], anchor="end"))
        for ri, ring in enumerate(rings):
            cy = band_y[ri]
            col = accent(ring["color"])
            tilt = math.radians(-7 if ri % 2 == 0 else 7)
            direction = ring["direction"]
            # left column: ring heading + full name list (readable without animation)
            ly = cy - 108
            o.append(doc.text(48, ly, f"RING {ri + 1:02d}", "mono", 12, col, ls=2))
            o.append(doc.text(48, ly + 33, ring["title"], "bold", 26, PAL["text"], fit=300))
            o.append(doc.text(48, ly + 56, f"{len(ring['items'])} tools · {'clockwise' if direction > 0 else 'counter-clockwise'} orbit",
                              "mono", 11.5, PAL["muted"]))
            for k, (key, label) in enumerate(ring["items"]):
                cx_, cy_ = 48 + (k % 2) * 150, ly + 88 + (k // 2) * 22
                mark = dagger if icon_meta(key)["kind"] == "mono" else ""
                o.append(f'<circle cx="{cx_ + 3}" cy="{cy_ - 4}" r="2.6" fill="{col}"/>')
                o.append(doc.text(cx_ + 12, cy_, label + mark, "mono", 12, PAL["text"], opacity=0.86, fit=136))
            # orbit ellipse split into back / front halves around the core
            deg = math.degrees(tilt)
            ring_g = lin_grad(doc, f"ring-{ring['color']}", [(0, col, 0.15), (0.5, col, 0.9), (1, col, 0.15)])
            halves = {}
            for half, (yy, hh) in (("back", (cy - RY - 40, RY + 40)), ("front", (cy, RY + 40))):
                halves[half] = doc.define(f"half-{ri}-{half}", lambda i, yy=yy, hh=hh: (
                    f'<clipPath id="{i}"><rect x="{n(CXR - RX - 40)}" y="{n(yy)}" width="{n(2 * RX + 80)}" height="{n(hh)}" '
                    f'transform="rotate({n(deg)} {n(CXR)} {n(cy)})"/></clipPath>'))
            ell = (f'<ellipse cx="{n(CXR)}" cy="{n(cy)}" rx="{n(RX)}" ry="{n(RY)}" fill="none" stroke="url(#{ring_g})" '
                   f'transform="rotate({n(deg)} {n(CXR)} {n(cy)})"')
            glow_id = rad_grad(doc, f"core-glow-{ring['color']}", [(0, col, 0.35), (1, col, 0)])
            core_id = rad_grad(doc, f"core-{ring['color']}", [(0, shade(col, 0.6)), (0.45, col), (1, shade(col, -0.5))],
                               cx=0.4, cy=0.36, r=0.66, fx=0.32, fy=0.26)
            back, front = [], []
            still_items = []
            for k, (key, label) in enumerate(ring["items"]):
                th0 = math.pi / 2 + 2 * math.pi * k / len(ring["items"]) + (math.pi / 12 if ri == 1 else 0)
                ic = icon(doc, key, 0, 0, R_ICON * 1.04, outline="#5A4A20" if (icon_meta(key)["kind"] == "path" and needs_outline(key)) else None)
                ball = sphere(doc, 0, 0, R_ICON, ic)
                lbl_y = R_ICON + 21

                def pos(th):
                    x, y = RX * math.cos(th), RY * math.sin(th)
                    return (CXR + x * math.cos(tilt) - y * math.sin(tilt), cy + x * math.sin(tilt) + y * math.cos(tilt), math.sin(th))
                if not anim:
                    x, y, z = pos(th0)
                    s = depth_scale(z)
                    lab = doc.text(0, lbl_y, label, "mono", 12.5, PAL["text"], anchor="middle", opacity=round(label_op(z), 2)) if label_op(z) > 0 else ""
                    still_items.append((z, f'<g transform="translate({n(x)} {n(y)}) scale({n(s)})">{ball}'
                                           f'<circle r="{n(R_ICON)}" fill="{PAL["bg"]}" opacity="{n(depth_dark(z))}"/>{lab}</g>'))
                    continue
                samples = [pos(th0 + direction * 2 * math.pi * j / STEPS) for j in range(STEPS + 1)]
                tr = ";".join(f"{n(x)} {n(y)}" for x, y, _ in samples)
                sc = ";".join(n(depth_scale(z)) for _, _, z in samples)
                dk = ";".join(n(depth_dark(z)) for _, _, z in samples)
                lo = ";".join(n(label_op(z)) for _, _, z in samples)
                # exact times at which the sphere crosses from back to front
                omega = 2 * math.pi / T
                crossings = sorted(((m_ * math.pi - th0) * direction / omega) % T for m_ in (0, 1, 2, 3))
                crossings = sorted({round(c, 3) for c in crossings if 0 < c < T})
                z0 = math.sin(th0) >= 0
                vis_front, vis_back, times = [], [], [0.0] + crossings
                state = z0
                for _t in times:
                    vis_front.append("visible" if state else "hidden")
                    vis_back.append("hidden" if state else "visible")
                    state = not state
                kt = ";".join(n(round(t / T, 4)) for t in times)

                def vis(vals):
                    return (f'<animate attributeName="visibility" values="{";".join(vals)}" keyTimes="{kt}" calcMode="discrete" '
                            f'dur="{n(T)}s" repeatCount="indefinite"/>')
                move = f'<animateTransform attributeName="transform" type="translate" values="{tr}" dur="{n(T)}s" repeatCount="indefinite" additive="sum"/>'
                scale = f'<animateTransform attributeName="transform" type="scale" values="{sc}" dur="{n(T)}s" repeatCount="indefinite" additive="sum"/>'
                dark = f'<circle r="{n(R_ICON)}" fill="{PAL["bg"]}"><animate attributeName="opacity" values="{dk}" dur="{n(T)}s" repeatCount="indefinite"/></circle>'
                lab = doc.text(0, lbl_y, label, "mono", 12.5, PAL["text"], anchor="middle", opacity=0,
                               inner=f'<animate attributeName="opacity" values="{lo}" dur="{n(T)}s" repeatCount="indefinite"/>')
                back.append(f'<g visibility="{vis_back[0]}">{vis(vis_back)}<g>{move}<g>{scale}{ball}{dark}</g></g></g>')
                front.append(f'<g visibility="{vis_front[0]}">{vis(vis_front)}<g>{move}<g>{scale}{ball}{dark}{lab}</g></g></g>')
            o.append(f'<ellipse cx="{n(CXR)}" cy="{n(cy)}" rx="140" ry="110" fill="url(#{glow_id})"/>')
            o.append(f'<g clip-path="url(#{halves["back"]})" opacity="0.45">{ell} stroke-width="1.5" stroke-dasharray="3 6"/></g>')
            if anim:
                o.append("".join(back))
            else:
                o.append("".join(s for z, s in sorted(still_items, key=lambda t: t[0]) if z < 0))
            # core planet
            o.append(f'<ellipse cx="{n(CXR)}" cy="{n(cy + 50)}" rx="40" ry="9" fill="url(#{sphere_defs(doc)["shadow"]})"/>')
            o.append(f'<circle cx="{n(CXR)}" cy="{n(cy)}" r="44" fill="url(#{core_id})"/>')
            o.append(f'<circle cx="{n(CXR)}" cy="{n(cy)}" r="44" fill="url(#{sphere_defs(doc)["rim"]})"/>')
            o.append(f'<ellipse cx="{n(CXR - 15)}" cy="{n(cy - 20)}" rx="14" ry="8" transform="rotate(-28 {n(CXR - 15)} {n(cy - 20)})" '
                     f'fill="url(#{sphere_defs(doc)["spec"]})"/>')
            o.append(doc.text(CXR, cy + 8, f"{ri + 1:02d}", "display", 24, PAL["ink"], anchor="middle"))
            o.append(f'<g clip-path="url(#{halves["front"]})">{ell} stroke-width="2"/></g>')
            if anim:
                o.append("".join(front))
            else:
                o.append("".join(s for z, s in sorted(still_items, key=lambda t: t[0]) if z >= 0))
        o.append(doc.text(48, H - 26, f"{dagger} Text monogram: Simple Icons {ICONS['_about']['source'].split('@')[-1]} has no standalone logo for this tool.  "
                          "Logos: Simple Icons (CC0). Trademarks belong to their owners.", "mono", 11, PAL["muted"], fit=W - 96))
        o.append(fc)
        return "".join(o)

    return [("03-tech-stack.svg", doc.render(build), "static")]


# ── 04 · GitHub statistics (half card) ─────────────────────────────────────


def card_stats(ctx: Ctx):
    gh, status = ctx.gh, data_status(ctx)
    W, H = HALF_W, 440
    metrics = [("Commits", gh.commits_year, "tangerine", "commit"), ("Pull reqs", gh.pull_requests, "butter", "pr"),
               ("Issues", gh.issues, "sage", "issue"), ("Stars", gh.stars, "blush", "star"),
               ("Contrib. to", gh.contributed_to, "cream", "repo")]
    grade, score = activity_rank(rank_inputs(gh))
    doc = Doc("stats", W, H, "GitHub statistics" + (" (sample data)" if status != "live" else ""),
              "Isometric bars: " + ", ".join(f"{m[0]} {m[1]}" for m in metrics) +
              f". Custom GopiVerse activity rank {grade} (score {score}/100), not an official GitHub rank.")
    doc.status = status
    floor_y, bw, dx, dy, x_start, gap = 326.0, 44.0, 17.0, -11.0, 46.0, 70.0
    vmax = max(1, max(v for _, v, _, _ in metrics))
    hmin, hmax = 14.0, 170.0

    def height(v):
        return hmin + (hmax - hmin) * (math.log1p(v) / math.log1p(vmax))

    coin_cx, coin_cy, coin_r = 510.0, 210.0, 60.0
    gold = lin_grad(doc, "coin-gold", [(0, "#FFF4C2"), (0.3, "#FFD45C"), (0.62, "#E7A93A"), (1, "#8E5A12")], 0, 0, 1, 1)
    gold_rim = lin_grad(doc, "coin-rim", [(0, "#8E5A12"), (0.5, "#FFE38A"), (1, "#6B420C")], 0, 0, 1, 1)
    gold_in = rad_grad(doc, "coin-inner", [(0, "#FFE9A0"), (0.7, "#F2B847"), (1, "#C98B1E")], cx=0.4, cy=0.35, r=0.75)

    def prism(x, h, col):
        top = shade(col, 0.28)
        side = shade(col, -0.32)
        front_g = lin_grad(doc, f"bar-{col}", [(0, shade(col, 0.1)), (1, shade(col, -0.18))], 0, 0, 0, 1)
        yb, yt = floor_y, floor_y - h
        front = f"M{n(x)} {n(yb)}V{n(yt)}H{n(x + bw)}V{n(yb)}Z"
        right = f"M{n(x + bw)} {n(yb)}V{n(yt)}L{n(x + bw + dx)} {n(yt + dy)}V{n(yb + dy)}Z"
        topf = f"M{n(x)} {n(yt)}L{n(x + dx)} {n(yt + dy)}H{n(x + bw + dx)}L{n(x + bw)} {n(yt)}Z"
        return (front, right, topf), (f"url(#{front_g})", side, top)

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "butter", (0.1, 0.05), dots=True)
        o = [fo]
        o.append(heading(doc, 32, 54, "04", "GitHub stats", "Activity in numbers", "butter", 26, max_w=330))
        o.append(status_chip(doc, W - 28, 50, status, ctx.m.today))
        # floor slab
        fx0, fx1 = 30.0, x_start + gap * 4 + bw + dx + 6
        o.append(f'<path d="M{n(fx0)} {n(floor_y + 10)}L{n(fx0 + 26)} {n(floor_y - 16)}H{n(fx1 + 26)}L{n(fx1)} {n(floor_y + 10)}Z" '
                 f'fill="{PAL["panel2"]}" stroke="{PAL["border"]}"/>')
        o.append(f'<path d="M{n(fx0)} {n(floor_y + 10)}H{n(fx1)}V{n(floor_y + 18)}H{n(fx0)}Z" fill="#141518"/>')
        for g in range(1, 6):
            gx = fx0 + (fx1 - fx0) * g / 6
            o.append(f'<line x1="{n(gx)}" y1="{n(floor_y + 10)}" x2="{n(gx + 26)}" y2="{n(floor_y - 16)}" stroke="{PAL["border"]}" stroke-width="0.8"/>')
        for i, (label, v, cname, gl) in enumerate(metrics):
            col = accent(cname)
            x = x_start + i * gap
            h = height(v)
            o.append(f'<ellipse cx="{n(x + bw / 2 + dx / 2)}" cy="{n(floor_y + 2)}" rx="{n(bw * 0.75)}" ry="7" fill="#000" opacity="0.35"/>')
            (pf, pr, pt), (cf, cr, ct) = prism(x, h, col)
            if anim:
                (f0, r0, t0_), _ = prism(x, 0.5, col)
                b = f"{n(0.35 + i * 0.16)}s"

                def grow(a, b_):
                    return (f'<animate attributeName="d" values="{a};{b_}" keyTimes="0;1" calcMode="spline" keySplines="{EASE["out"]}" '
                            f'dur="1.3s" begin="{b}" fill="freeze"/>')
                o.append(f'<path d="{f0}" fill="{cf}">{grow(f0, pf)}</path><path d="{r0}" fill="{cr}">{grow(r0, pr)}</path>'
                         f'<path d="{t0_}" fill="{ct}">{grow(t0_, pt)}</path>')
                val = doc.text(x + bw / 2 + dx / 2, floor_y - h - 16, compact(v), "display", 19, PAL["text"], anchor="middle", opacity=0,
                               inner=f'<animate attributeName="opacity" values="0;1" dur="0.4s" begin="{n(1.2 + i * 0.16)}s" fill="freeze"/>')
                o.append(f'<g>{animate_t("translate", [(0, f"0 {n(h)}"), (1.3, "0 0", "out")], 1.3, begin=b, repeat="", fill="freeze")}{val}</g>')
            else:
                o.append(f'<path d="{pf}" fill="{cf}"/><path d="{pr}" fill="{cr}"/><path d="{pt}" fill="{ct}"/>')
                o.append(doc.text(x + bw / 2 + dx / 2, floor_y - h - 16, compact(v), "display", 19, PAL["text"], anchor="middle"))
            o.append(glyph(gl, x + bw / 2, floor_y + 38, 15, col, sw=2))
            o.append(doc.text(x + bw / 2, floor_y + 60, label.upper(), "mono", 9.5, PAL["muted"], anchor="middle", ls=0.4, fit=gap - 4))
        # rank coin
        o.append(f'<ellipse cx="{n(coin_cx)}" cy="{n(coin_cy + coin_r + 16)}" rx="{n(coin_r * 0.75)}" ry="7" fill="#000" opacity="0.4"/>')
        coin = [f'<circle r="{n(coin_r)}" fill="url(#{gold_rim})"/>', f'<circle r="{n(coin_r - 6)}" fill="url(#{gold})"/>',
                f'<circle r="{n(coin_r - 13)}" fill="url(#{gold_in})" stroke="#8E5A12" stroke-opacity="0.5" stroke-width="1.2"/>']
        for k in range(24):
            a = 2 * math.pi * k / 24
            coin.append(f'<circle cx="{n((coin_r - 9.5) * math.cos(a))}" cy="{n((coin_r - 9.5) * math.sin(a))}" r="1.3" fill="#7A4A0A" opacity="0.55"/>')
        gs = 46 if len(grade) == 1 else 38
        coin.append(doc.text(0, gs * 0.36 + 1.5, grade, "display", gs, "#FFF4C8", anchor="middle", opacity=0.55))
        coin.append(doc.text(0, gs * 0.36, grade, "display", gs, "#6B3F06", anchor="middle"))
        coin.append(doc.text(0, -coin_r + 27, "GV", "mono", 9, "#6B3F06", anchor="middle", ls=2))
        if anim:
            flip = animate_t("scale", [(0, "1 1"), (0.38, "0.04 1", "in"), (0.76, "1 1", "out"), (6, "1 1")], 6)
            glint = shine(doc, coin_r * 2, coin_r * 2, 6, 1.2, 0.9, 0.5)
            cc = doc.define("coin-clip", lambda i: f'<clipPath id="{i}"><circle r="{n(coin_r - 6)}"/></clipPath>')
            o.append(f'<g transform="translate({n(coin_cx)} {n(coin_cy)})"><g>{flip}{"".join(coin)}'
                     f'<g clip-path="url(#{cc})"><g transform="translate({n(-coin_r)} {n(-coin_r)})">{glint}</g></g></g></g>')
        else:
            o.append(f'<g transform="translate({n(coin_cx)} {n(coin_cy)})">{"".join(coin)}</g>')
        o.append(doc.text(coin_cx, coin_cy + coin_r + 52, "GOPIVERSE ACTIVITY RANK", "mono", 9.5, PAL["butter"], anchor="middle", ls=1))
        o.append(doc.text(coin_cx, coin_cy + coin_r + 70, f"custom · score {score:g}/100", "mono", 10, PAL["muted"], anchor="middle"))
        cuts = " · ".join(f"{g} {t}+" for g, t in CFG["rank"]["grades"][:-1])
        o.append(doc.text(coin_cx, coin_cy + coin_r + 86, cuts, "mono", 9, PAL["dim"], anchor="middle", fit=196))
        note = "Commits: last 12 months · others: all time · rank is custom, not an official GitHub rank"
        if status != "live":
            o.append(sample_note(doc, 32, H - 18, ctx.reason, max_w=W - 64))
        else:
            o.append(doc.text(32, H - 18, note, "mono", 10, PAL["muted"], fit=W - 64))
        o.append(fc)
        return "".join(o)

    return [("04-stats.svg", doc.render(build), status)]


# ── 05 · most used languages (half card) ───────────────────────────────────

LANG_COLORS = [PAL["tangerine"], PAL["butter"], PAL["sage"], PAL["blush"], "#F3EEE6", "#D9B48F", "#9C968E"]
OTHER_COLOR = "#5C5852"


def language_slices(gh: GitHubData) -> list[tuple[str, float, str]]:
    total = sum(b for _, b in gh.languages)
    if total <= 0:
        return []
    spec = CFG["languages"]
    rows = [(name, b / total * 100) for name, b in gh.languages]
    keep = [r for r in rows if r[1] >= spec["min_percent"]][: spec["max_slices"]]
    other = 100 - sum(p for _, p in keep)
    out = [(clean_text(nm), p, LANG_COLORS[i % len(LANG_COLORS)]) for i, (nm, p) in enumerate(keep)]
    if other > 0.05:
        out.append(("Other", other, OTHER_COLOR))
    return out


def card_languages(ctx: Ctx):
    gh, status = ctx.gh, data_status(ctx)
    W, H = HALF_W, 440
    slices = language_slices(gh)
    doc = Doc("languages", W, H, "Most used languages" + (" (sample data)" if status != "live" else ""),
              "Extruded 3D donut of language share by bytes: " + ", ".join(f"{nm} {p:.1f}%" for nm, p, _ in slices) + ".")
    doc.status = status
    CX, CY, RX, RY, IRX, IRY, DEPTH = 182.0, 252.0, 136.0, 78.0, 66.0, 37.0, 26.0
    START = -math.pi / 2

    def pt(rx, ry, a, dy=0.0):
        return CX + rx * math.cos(a), CY + ry * math.sin(a) + dy

    def arc(rx, ry, a0, a1, dy=0.0, sweep=1):
        x1, y1 = pt(rx, ry, a1, dy)
        large = 1 if abs(a1 - a0) > math.pi else 0
        return f"A{n(rx)} {n(ry)} 0 {large} {sweep} {n(x1)} {n(y1)}"

    def top_face(a0, a1):
        x0, y0 = pt(RX, RY, a0)
        xi, yi = pt(IRX, IRY, a1)
        return f"M{n(x0)} {n(y0)}{arc(RX, RY, a0, a1)}L{n(xi)} {n(yi)}{arc(IRX, IRY, a1, a0, sweep=0)}Z"

    def wall(rx, ry, a0, a1):
        x0, y0 = pt(rx, ry, a0)
        x1, y1 = pt(rx, ry, a1, DEPTH)
        return f"M{n(x0)} {n(y0)}{arc(rx, ry, a0, a1)}L{n(x1)} {n(y1)}{arc(rx, ry, a1, a0, DEPTH, sweep=0)}Z"

    def clip_range(a0, a1, lo, hi):
        b0, b1 = max(a0, lo), min(a1, hi)
        return (b0, b1) if b1 - b0 > 1e-4 else None

    parts = []
    a = START
    for i, (nm, p, col) in enumerate(slices):
        a1 = a + 2 * math.pi * p / 100
        parts.append((i, nm, p, col, a, a1))
        a = a1

    def slice_svg(i, nm, p, col, a0, a1, lifted=False):
        g = []
        wall_g = lin_grad(doc, f"lwall-{col}", [(0, shade(col, -0.15)), (0.5, shade(col, -0.38)), (1, shade(col, -0.6))],
                          CX - RX, 0, CX + RX, 0, units="userSpaceOnUse")
        for lo, hi in ((-math.pi / 2, 0), (math.pi, 1.5 * math.pi)):       # far side of the hole
            r = clip_range(a0, a1, lo, hi)
            if r:
                g.append(f'<path d="{wall(IRX, IRY, *r)}" fill="{shade(col, -0.55)}"/>')
        r = clip_range(a0, a1, 0, math.pi)                                  # front outer wall
        if r:
            g.append(f'<path d="{wall(RX, RY, *r)}" fill="url(#{wall_g})"/>')
        if lifted:
            for ang in (a0, a1):
                xo, yo = pt(RX, RY, ang)
                xi, yi = pt(IRX, IRY, ang)
                g.append(f'<path d="M{n(xo)} {n(yo)}L{n(xi)} {n(yi)}L{n(xi)} {n(yi + DEPTH)}L{n(xo)} {n(yo + DEPTH)}Z" fill="{shade(col, -0.45)}"/>')
        g.append(f'<path d="{top_face(a0, a1)}" fill="{col}" stroke="{PAL["bg"]}" stroke-width="1.4" stroke-linejoin="round"/>')
        return "".join(g)

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "sage", (0.15, 0.1))
        o = [fo]
        o.append(heading(doc, 32, 54, "05", "Most used languages", "Code by the byte", "sage", 26, max_w=330))
        o.append(status_chip(doc, W - 28, 50, status, ctx.m.today))
        if not slices:
            o.append(doc.text(CX, CY, "No language data", "bold", 18, PAL["muted"], anchor="middle"))
        sh = rad_grad(doc, "donut-shadow", [(0, "#000", 0.6), (1, "#000", 0)])
        o.append(f'<ellipse cx="{n(CX)}" cy="{n(CY + DEPTH + 14)}" rx="{n(RX * 1.08)}" ry="{n(RY * 0.7)}" fill="url(#{sh})"/>')
        for i, nm, p, col, a0, a1 in parts:
            if i == 0:
                continue
            body = slice_svg(i, nm, p, col, a0, a1)
            if anim:
                b = f"{n(0.3 + i * 0.14)}s"
                o.append(f'<g opacity="0"><animate attributeName="opacity" values="0;1" dur="0.5s" begin="{b}" fill="freeze"/>'
                         f'<g>{animate_t("translate", [(0, "0 -16"), (0.6, "0 0", "out")], 0.6, begin=b, repeat="", fill="freeze")}{body}</g></g>')
            else:
                o.append(body)
        if parts:
            i, nm, p, col, a0, a1 = parts[0]
            body = slice_svg(i, nm, p, col, a0, a1, lifted=True)
            if anim:
                lift = animate_t("translate", [(0, "0 0"), (1.2, "0 -11", "inout"), (2.6, "0 -11"), (3.8, "0 0", "inout"), (5, "0 0")], 5,
                                 begin="1.4s")
                o.append(f'<g opacity="0"><animate attributeName="opacity" values="0;1" dur="0.5s" begin="0.3s" fill="freeze"/>'
                         f'<g>{animate_t("translate", [(0, "0 -16"), (0.6, "0 0", "out")], 0.6, begin="0.3s", repeat="", fill="freeze")}'
                         f'<g>{lift}{body}</g></g></g>')
            else:
                o.append(f'<g transform="translate(0 -8)">{body}</g>')
            o.append(doc.text(CX, CY + 6, f"{p:.0f}%", "display", 20, PAL["text"], anchor="middle"))
        # legend
        lx, ly = 362.0, 132.0
        step = min(36.0, 250.0 / max(1, len(slices)))
        pmax = max([p for _, p, _ in slices] or [1])
        for k, (nm, p, col) in enumerate(slices):
            yy = ly + k * step
            o.append(f'<rect x="{n(lx)}" y="{n(yy - 11)}" width="12" height="12" rx="3.5" fill="{col}"/>')
            o.append(doc.text(lx + 22, yy, nm, "medium", 15.5, PAL["text"], fit=150))
            o.append(doc.text(W - 32, yy, f"{p:.1f}%", "mono", 13.5, PAL["text"], anchor="end"))
            o.append(f'<rect x="{n(lx + 22)}" y="{n(yy + 8)}" width="{n(W - 32 - lx - 22)}" height="3" rx="1.5" fill="{PAL["panel2"]}"/>')
            bwid = (W - 32 - lx - 22) * p / pmax
            if anim:
                o.append(f'<rect x="{n(lx + 22)}" y="{n(yy + 8)}" width="0" height="3" rx="1.5" fill="{col}">'
                         f'<animate attributeName="width" values="0;{n(bwid)}" keyTimes="0;1" calcMode="spline" keySplines="{EASE["out"]}" '
                         f'dur="1s" begin="{n(0.4 + k * 0.12)}s" fill="freeze"/></rect>')
            else:
                o.append(f'<rect x="{n(lx + 22)}" y="{n(yy + 8)}" width="{n(bwid)}" height="3" rx="1.5" fill="{col}"/>')
        if status != "live":
            o.append(sample_note(doc, 32, H - 18, ctx.reason, max_w=W - 64))
        else:
            excl = f" · excludes {', '.join(gh.excluded_languages)}" if gh.excluded_languages else ""
            o.append(doc.text(32, H - 18, f"Share of bytes across owned, non-fork repositories{excl}", "mono", 10, PAL["muted"], fit=W - 64))
        o.append(fc)
        return "".join(o)

    return [("05-languages.svg", doc.render(build), status)]


# ── 06 · contribution streak ───────────────────────────────────────────────

FLAME_OUTER = ("M0 0C-15 0-24-10-24-24C-24-38-13-45-10-60C-4-52 0-48 4-46C5-54 3-60 2-66C16-56 24-41 24-24"
               "C24-10 15 0 0 0Z")
FLAME_INNER = "M0 0C-9 0-14-6-14-15C-14-24-7-28-4-38C1-32 4-29 6-27C10-24 14-20 14-14C14-6 9 0 0 0Z"


def card_streak(ctx: Ctx):
    gh, m, status = ctx.gh, ctx.m, data_status(ctx)
    W, H = FULL_W, 360
    cur, lng = m.current, m.longest
    doc = Doc("streak", W, H, "Contribution streak" + (" (sample data)" if status != "live" else ""),
              f"Total contributions {gh.total_all} since {fmt_date(m.created)}; current streak {cur.length} days; "
              f"longest streak {lng.length} days.")
    doc.status = status
    flame_o = lin_grad(doc, "flame-o", [(0, PAL["butter"]), (0.55, PAL["tangerine"]), (1, "#E5582A")], 0, 1, 0, 0)
    flame_i = lin_grad(doc, "flame-i", [(0, "#FFF6D6"), (1, PAL["butter"])], 0, 1, 0, 0)
    ring_g = lin_grad(doc, "streak-ring", [(0, PAL["butter"]), (1, PAL["tangerine"])], 0, 0, 1, 1)
    glow = rad_grad(doc, "streak-glow", [(0, PAL["tangerine"], 0.4), (0.5, PAL["butter"], 0.12), (1, PAL["butter"], 0)])
    CX, CY, RR = 640.0, 170.0, 74.0

    def rng_text(s: Streak):
        if not s.length:
            return "No active streak"
        if s.start == s.end:
            return fmt_date(s.start)
        if s.start.year == s.end.year:
            return f"{fmt_short(s.start)} – {fmt_date(s.end)}"
        return f"{fmt_date(s.start)} – {fmt_date(s.end)}"

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "tangerine", (0.5, 0.45), dots=True)
        o = [fo]
        o.append(doc.runs(40, 44, [("06  /  ", "mono", PAL["muted"]), ("CONTRIBUTION STREAK", "mono", PAL["tangerine"])], 12, ls=1.6))
        o.append(status_chip(doc, W - 32, 40, status, m.today))
        for x in (W / 3, 2 * W / 3):
            o.append(f'<line x1="{n(x)}" y1="92" x2="{n(x)}" y2="292" stroke="{PAL["border"]}" stroke-width="1.2"/>')
        # side columns
        for cx_, value, title, sub, col, gl in (
                (W / 6, gh.total_all, "Total contributions", f"{fmt_date(m.created)} – Present", PAL["sage"], "calendar"),
                (5 * W / 6, lng.length, "Longest streak", rng_text(lng), PAL["butter"], "star")):
            o.append(glyph(gl, cx_, 104, 22, col, sw=1.8))
            o.append(doc.text(cx_, 190, group(value), "display", 56, PAL["text"], anchor="middle"))
            o.append(doc.text(cx_, 232, title, "bold", 20, PAL["text"], anchor="middle"))
            o.append(doc.text(cx_, 260, sub, "mono", 13, PAL["muted"], anchor="middle"))
        # centre: glow, ring, flame
        o.append(f'<circle cx="{n(CX)}" cy="{n(CY)}" r="128" fill="url(#{glow})">'
                 f'{animate("opacity", [(0, 0.75), (1.6, 1, "inout"), (3.2, 0.75, "inout")], 3.2) if anim else ""}</circle>')
        circ = 2 * math.pi * RR
        prog = (cur.length / lng.length) if lng.length else 0.0
        o.append(f'<circle cx="{n(CX)}" cy="{n(CY)}" r="{n(RR)}" fill="{PAL["bg"]}" stroke="{PAL["border"]}" stroke-width="10"/>')
        dash_full = f"{n(circ * prog)} {n(circ)}"
        arc_anim = ""
        if anim:
            arc_anim = (f'<animate attributeName="stroke-dasharray" values="0 {n(circ)};{dash_full}" keyTimes="0;1" calcMode="spline" '
                        f'keySplines="{EASE["out"]}" dur="1.6s" begin="0.3s" fill="freeze"/>')
        o.append(f'<circle cx="{n(CX)}" cy="{n(CY)}" r="{n(RR)}" fill="none" stroke="url(#{ring_g})" stroke-width="10" stroke-linecap="round" '
                 f'stroke-dasharray="{"0 " + n(circ) if anim else dash_full}" transform="rotate(-90 {n(CX)} {n(CY)})">{arc_anim}</circle>')
        o.append(f'<circle cx="{n(CX)}" cy="{n(CY - RR)}" r="30" fill="{PAL["bg"]}"/>')
        fx, fy = CX, CY - RR + 22
        if anim:
            outer = (f'<g transform="translate({n(fx)} {n(fy)})"><g>'
                     f'{animate_t("scale", [(0, "1 1"), (0.45, "1.04 1.09", "inout"), (0.9, "0.97 0.95", "inout"), (1.4, "1 1", "inout")], 1.4)}'
                     f'{animate_t("skewX", [(0, "0"), (0.7, "-3", "inout"), (1.4, "0", "inout")], 1.4)}'
                     f'<path d="{FLAME_OUTER}" fill="url(#{flame_o})"/></g></g>')
            inner = (f'<g transform="translate({n(fx)} {n(fy)})"><g>'
                     f'{animate_t("scale", [(0, "1 1"), (0.35, "0.95 1.12", "inout"), (0.8, "1.05 0.92", "inout"), (1.1, "1 1", "inout")], 1.1)}'
                     f'<path d="{FLAME_INNER}" fill="url(#{flame_i})"/></g></g>')
            core = (f'<ellipse cx="{n(fx)}" cy="{n(fy - 8)}" rx="4.5" ry="7" fill="#FFFDF4">'
                    f'{animate("ry", [(0, 7), (0.5, 9, "inout"), (1, 7, "inout")], 1)}</ellipse>')
        else:
            outer = f'<path d="{FLAME_OUTER}" transform="translate({n(fx)} {n(fy)})" fill="url(#{flame_o})"/>'
            inner = f'<path d="{FLAME_INNER}" transform="translate({n(fx)} {n(fy)})" fill="url(#{flame_i})"/>'
            core = f'<ellipse cx="{n(fx)}" cy="{n(fy - 8)}" rx="4.5" ry="7" fill="#FFFDF4"/>'
        o.append(outer + inner + core)
        o.append(doc.text(CX, CY + 22, group(cur.length), "display", 54, PAL["text"], anchor="middle"))
        o.append(doc.text(CX, CY + 44, "DAYS", "mono", 10.5, PAL["muted"], anchor="middle", ls=2))
        o.append(doc.text(CX, 288, "Current streak", "bold", 21, PAL["tangerine"], anchor="middle"))
        o.append(doc.text(CX, 314, rng_text(cur), "mono", 13, PAL["muted"], anchor="middle"))
        if status != "live":
            o.append(sample_note(doc, W / 2, H - 16, ctx.reason, anchor="middle", max_w=W - 80))
        else:
            o.append(doc.text(W / 2, H - 16, f"All-time, from GitHub's contribution calendar · a streak counts consecutive days with 1+ contribution; "
                              f"today counts once it has one · updated {fmt_date(m.today)}", "mono", 10.5, PAL["muted"], anchor="middle", fit=W - 80))
        o.append(fc)
        return "".join(o)

    return [("06-streak.svg", doc.render(build), status)]


# ── 07 · contribution tetris ───────────────────────────────────────────────


def card_tetris(ctx: Ctx):
    gh, m, status = ctx.gh, ctx.m, data_status(ctx)
    W, H = FULL_W, 414
    X0, Y0, CELL, PITCH = 120.0, 192.0, 16.0, 20.0
    DUR = 16.0
    cols = m.grid()
    bd, bc = m.busiest
    doc = Doc("tetris", W, H, "Contribution Tetris" + (" (sample data)" if status != "live" else ""),
              f"A gantry crane drops the last year's GitHub contribution calendar column by column: {group(gh.total_year)} "
              f"contributions between {fmt_date(m.year[0][0])} and {fmt_date(m.today)}; busiest day {fmt_date(bd)} with {bc}.")
    doc.status = status
    shade_id = lin_grad(doc, "cell-shade", [(0, "#FFFFFF", 0.28), (0.45, "#FFFFFF", 0), (1, "#000000", 0.12)], 0, 0, 0, 1)
    beam = lin_grad(doc, "beam", [(0, shade(PAL["butter"], 0.25)), (1, shade(PAL["butter"], -0.25))], 0, 0, 0, 1)
    sweep_g = lin_grad(doc, "sweep", [(0, "#FFFFFF", 0), (0.5, "#FFFFFF", 0.34), (1, "#FFFFFF", 0)])
    cell_id = doc.define("cell", lambda i: f'<rect id="{i}" width="{n(CELL)}" height="{n(CELL)}" rx="3.5"/>')
    grid_clip = doc.define("grid-clip", lambda i: f'<clipPath id="{i}"><rect x="{n(X0 - 4)}" y="{n(Y0 - 4)}" width="{n(53 * PITCH + 4)}" height="{n(7 * PITCH + 4)}"/></clipPath>')
    t_col = [0.8 + c * 0.16 for c in range(53)]
    clear_at = [13.0 + c * 0.025 for c in range(53)]

    def col_x(c):
        return X0 + c * PITCH

    def column_color(col):
        best = max((x for x in col if x), key=lambda x: x[1], default=None)
        return HEAT[heat_level(best[1], m.cuts)] if best and best[1] else HEAT[1]

    def cells_markup(c, col):
        out = []
        for r, cell in enumerate(col):
            if not cell:
                continue
            d, cnt = cell
            lvl = heat_level(cnt, m.cuts)
            x, y = col_x(c), Y0 + r * PITCH
            out.append(f'<use href="#{cell_id}" x="{n(x)}" y="{n(y)}" fill="{HEAT[lvl]}"/>')
            if lvl:
                out.append(f'<use href="#{cell_id}" x="{n(x)}" y="{n(y)}" fill="url(#{shade_id})"/>')
            if d == bd and bc > 0:
                out.append(f'<rect x="{n(x - 3)}" y="{n(y - 3)}" width="{n(CELL + 6)}" height="{n(CELL + 6)}" rx="5.5" fill="none" '
                           f'stroke="{PAL["butter"]}" stroke-width="1.6"/>')
            if d == m.today:
                pulse = ""
                if doc.anim:
                    pulse = (animate("opacity", [(0, 1), (0.7, 0.15, "inout"), (1.4, 1, "inout")], 1.4) +
                             animate("stroke-width", [(0, 1.6), (0.7, 3.2, "inout"), (1.4, 1.6, "inout")], 1.4))
                out.append(f'<rect x="{n(x - 3)}" y="{n(y - 3)}" width="{n(CELL + 6)}" height="{n(CELL + 6)}" rx="5.5" fill="none" '
                           f'stroke="{PAL["text"]}" stroke-width="1.6">{pulse}</rect>')
        return "".join(out)

    def crane(anim: bool) -> str:
        """Rail, legs and the trolley with cable, claw and the block it carries."""
        o = []
        o.append(f'<rect x="30" y="122" width="10" height="{n(Y0 + 7 * PITCH - 122 + 6)}" fill="url(#{beam})"/>')
        o.append(f'<rect x="{W - 40}" y="122" width="10" height="{n(Y0 + 7 * PITCH - 122 + 6)}" fill="url(#{beam})"/>')
        for lx in (30, W - 40):
            for k in range(5):
                yy = 128 + k * 42
                o.append(f'<path d="M{lx} {yy}l10 18M{lx + 10} {yy + 18}l-10 18" stroke="{shade(PAL["butter"], -0.45)}" stroke-width="1.4"/>')
        o.append(f'<rect x="24" y="{n(Y0 + 7 * PITCH + 4)}" width="22" height="6" rx="2" fill="{PAL["border"]}"/>')
        o.append(f'<rect x="{W - 46}" y="{n(Y0 + 7 * PITCH + 4)}" width="22" height="6" rx="2" fill="{PAL["border"]}"/>')
        o.append(f'<rect x="24" y="112" width="{W - 48}" height="10" rx="2" fill="url(#{beam})"/>')
        zig = "".join(f"L{n(36 + k * 14 + 7)} {120 if k % 2 == 0 else 114}" for k in range(int((W - 72) / 14)))
        o.append(f'<path d="M36 117{zig}" stroke="{shade(PAL["butter"], -0.5)}" stroke-width="1" fill="none" opacity="0.6"/>')
        # trolley
        cx0 = col_x(0) + CELL / 2
        last = col_x(52) + CELL / 2
        tro = [f'<rect x="-24" y="94" width="48" height="18" rx="4" fill="url(#{beam})" stroke="{shade(PAL["butter"], -0.4)}"/>',
               f'<rect x="-15" y="98" width="30" height="7" rx="2" fill="{PAL["ink"]}" opacity="0.75"/>',
               f'<circle cx="-13" cy="113" r="4" fill="{PAL["ink"]}" stroke="{PAL["butter"]}" stroke-width="1.5"/>',
               f'<circle cx="13" cy="113" r="4" fill="{PAL["ink"]}" stroke="{PAL["butter"]}" stroke-width="1.5"/>']
        if anim:
            dips = [(0, "0 0")]
            for c in range(53):
                dips += [(t_col[c] - 0.07, "0 0"), (t_col[c], "0 9", "in"), (t_col[c] + 0.07, "0 0", "out")]
            claw_dip = animate_t("translate", dips, DUR)
            fills = [column_color(cols[0])] + [column_color(cols[c]) for c in range(1, 53)]
            fill_pts = [(0, fills[0])] + [(t_col[c - 1] + 0.02, fills[c]) for c in range(1, 53)]
            block_fill = animate("fill", fill_pts, DUR, discrete=True)
            block_op = animate("opacity", [(0, 1), (t_col[-1] + 0.02, 1), (t_col[-1] + 0.05, 0), (15.6, 0), (15.7, 1)], DUR, discrete=False)
        else:
            claw_dip = block_fill = block_op = ""
        claw = [f'<line x1="0" y1="118" x2="0" y2="146" stroke="{PAL["muted"]}" stroke-width="1.6"/>',
                f'<rect x="-11" y="145" width="22" height="5" rx="2" fill="{shade(PAL["butter"], -0.2)}"/>',
                f'<path d="M-10 150l-3 9 4 3M10 150l3 9-4 3" stroke="{shade(PAL["butter"], -0.2)}" stroke-width="2.2" fill="none" stroke-linecap="round"/>']
        if anim:
            claw.append(f'<rect x="-8" y="152" width="16" height="16" rx="3.5" fill="{column_color(cols[0])}">{block_fill}{block_op}</rect>')
        body = "".join(tro) + f'<g>{claw_dip}{"".join(claw)}</g>'
        if anim:
            move = animate_t("translate", [(0, f"{n(cx0 - 70)} 0"), (t_col[0], f"{n(cx0)} 0", "out"), (t_col[-1], f"{n(last)} 0"),
                                           (13.0, f"{n(last)} 0"), (15.4, f"{n(cx0 - 70)} 0", "inout")], DUR)
            o.append(f'<g>{move}{body}</g>')
        else:
            o.append(f'<g transform="translate({n(last)} 0)">{body}</g>')
        return "".join(o)

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "butter", (0.5, 0.0), dots=True)
        o = [fo]
        o.append(doc.runs(48, 46, [("07  /  ", "mono", PAL["muted"]), ("CONTRIBUTION TETRIS", "mono", PAL["butter"])], 12, ls=1.6))
        o.append(doc.text(48, 80, "A year of contributions, stacked", "bold", 24, PAL["text"]))
        o.append(status_chip(doc, W - 48, 44, status, m.today))
        # month + weekday labels
        last_lbl = -10
        for c, col in enumerate(cols):
            first = next((x for x in col if x), None)
            if not first:
                continue
            if any(x and x[0].day == 1 for x in col) or c == 0:
                d0 = next(x[0] for x in col if x and (x[0].day == 1 or c == 0))
                if c - last_lbl >= 3 and c <= 50:
                    o.append(doc.text(col_x(c), Y0 - 9, f"{d0:%b}", "mono", 11, PAL["muted"]))
                    last_lbl = c
        for r, lbl in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
            o.append(doc.text(X0 - 12, Y0 + r * PITCH + 12, lbl, "mono", 11, PAL["muted"], anchor="end"))
        # empty slots
        slots = "".join(f'<use href="#{cell_id}" x="{n(col_x(c))}" y="{n(Y0 + r * PITCH)}"/>'
                        for c, col in enumerate(cols) for r, cell in enumerate(col) if cell)
        o.append(f'<g fill="none" stroke="{PAL["border"]}" stroke-width="0.8" opacity="0.55">{slots}</g>')
        # columns
        for c, col in enumerate(cols):
            cells = cells_markup(c, col)
            if not cells:
                continue
            if not anim:
                o.append(cells)
                continue
            tc, tq = t_col[c], clear_at[c]
            drop = animate_t("translate", [(0, "0 -46"), (tc, "0 -46"), (tc + 0.22, "0 3", "in"), (tc + 0.3, "0 -2", "out"),
                                           (tc + 0.38, "0 0", "inout")], DUR)
            op = animate("opacity", [(0, 0), (tc, 0), (tc + 0.06, 1), (tq + 0.2, 1), (tq + 0.4, 0, "in")], DUR)
            ccx, ccy = col_x(c) + CELL / 2, Y0 + 3.5 * PITCH
            swell = animate_t("scale", [(0, "1 1"), (tq, "1 1"), (tq + 0.2, "1.22 1.06", "out"), (tq + 0.4, "0.6 0.6", "in"),
                                        (15.9, "0.6 0.6"), (15.95, "1 1")], DUR)
            o.append(f'<g opacity="0">{op}<g transform="translate({n(ccx)} {n(ccy)})"><g>{swell}<g transform="translate({n(-ccx)} {n(-ccy)})">'
                     f'<g>{drop}{cells}</g></g></g></g></g>')
        if anim:
            mv = animate_t("translate", [(0, f"{n(X0 - 160)} 0"), (9.6, f"{n(X0 - 160)} 0"), (11.0, f"{n(X0 + 53 * PITCH + 40)} 0", "inout")], DUR)
            o.append(f'<g clip-path="url(#{grid_clip})"><g>{mv}<rect x="0" y="{n(Y0 - 10)}" width="120" height="{n(7 * PITCH + 20)}" '
                     f'fill="url(#{sweep_g})" transform="skewX(-12)"/></g></g>')
        o.append(crane(anim))
        # legend row
        ly = 368
        o.append(doc.runs(X0, ly, [(group(gh.total_year), "bold", PAL["text"]),
                                   (" contributions in the last year", "medium", PAL["muted"])], 15))
        tx = X0 + doc.runs_width([(group(gh.total_year), "bold", ""), (" contributions in the last year", "medium", "")], 15) + 26
        o.append(glyph("star", tx, ly - 5, 15, PAL["butter"], sw=1.9))
        o.append(doc.runs(tx + 14, ly, [("Busiest day ", "medium", PAL["butter"]),
                                        (f"{fmt_date(bd)} · {bc} contribution{'s' if bc != 1 else ''}", "medium", PAL["text"])], 15))
        lx = W - 120 - 6 * 18
        o.append(doc.text(lx - 10, ly, "Less", "mono", 11, PAL["muted"], anchor="end"))
        for k, col in enumerate(HEAT):
            o.append(f'<rect x="{n(lx + k * 18)}" y="{ly - 12}" width="14" height="14" rx="3" fill="{col}"/>')
        o.append(doc.text(lx + 6 * 18 + 4, ly, "More", "mono", 11, PAL["muted"]))
        if status != "live":
            o.append(sample_note(doc, X0, 396, ctx.reason, max_w=W - 2 * X0))
        else:
            o.append(doc.text(X0, 396, "Heat levels: zero, then five quantile bands of active days · white outline = today · butter outline = busiest day",
                              "mono", 10.5, PAL["muted"], fit=W - 2 * X0))
        o.append(fc)
        return "".join(o)

    return [("07-contribution-tetris.svg", doc.render(build), status)]


# ── 08 · recent contribution activity ──────────────────────────────────────


def card_activity(ctx: Ctx):
    m, status = ctx.m, data_status(ctx)
    W, H = FULL_W, 404
    days = m.recent
    counts = [c for _, c in days]
    cmax = max(1, max(counts))
    total, active = sum(counts), sum(1 for c in counts if c)
    p_idx = max(range(len(counts)), key=lambda i: (counts[i], i))
    doc = Doc("activity", W, H, "Recent contribution activity" + (" (sample data)" if status != "live" else ""),
              f"3D ribbon chart of daily contributions for the 60 days from {fmt_date(days[0][0])} to {fmt_date(days[-1][0])}: "
              f"{total} contributions on {active} active days; peak {counts[p_idx]} on {fmt_date(days[p_idx][0])}.")
    doc.status = status
    X0, X1, FLOOR, HMAX, DX, DY = 104.0, 1168.0, 316.0, 146.0, 24.0, -15.0
    step = (X1 - X0) / (len(days) - 1)
    xs = [X0 + i * step for i in range(len(days))]
    hs = [3 + (HMAX - 3) * c / cmax for c in counts]
    F = [(x, FLOOR - h) for x, h in zip(xs, hs)]
    B = [(x + DX, y + DY) for x, y in F]
    front_g = lin_grad(doc, "ribbon-front", [(0, shade(PAL["tangerine"], 0.05)), (0.5, "#C8571F"), (1, "#3B1B0D")],
                       0, FLOOR - HMAX, 0, FLOOR, units="userSpaceOnUse")
    floor_g = lin_grad(doc, "floor", [(0, PAL["panel2"], 0.9), (1, PAL["panel2"], 0.2)], 0, 0, 0, 1)

    def roof_color(i):
        act = (counts[i] + counts[i + 1]) / (2 * cmax)
        if counts[i] == 0 and counts[i + 1] == 0:
            return shade(PAL["butter"], -0.62)
        base = mix(PAL["butter"], PAL["tangerine"], min(1.0, act ** 0.75))
        slope = hs[i + 1] - hs[i]
        return shade(base, 0.08) if slope < -1 else (shade(base, -0.14) if slope > 1 else base)

    ridge_mid = [(x + DX / 2, y + DY / 2 - 1.5) for x, y in F]
    motion_path = "M" + " L".join(f"{n(x)} {n(y)}" for x, y in ridge_mid)

    def chart() -> str:
        o = []
        for i in range(len(F) - 1):
            (x1, y1), (x2, y2) = F[i], F[i + 1]
            (bx1, by1), (bx2, by2) = B[i], B[i + 1]
            o.append(f'<path d="M{n(x1)} {n(y1)}L{n(x2)} {n(y2)}L{n(bx2)} {n(by2)}L{n(bx1)} {n(by1)}Z" fill="{roof_color(i)}" '
                     f'stroke="{roof_color(i)}" stroke-width="0.6" stroke-linejoin="round"/>')
        front = f"M{n(X0)} {n(FLOOR)}" + "".join(f"L{n(x)} {n(y)}" for x, y in F) + f"L{n(X1)} {n(FLOOR)}Z"
        o.append(f'<path d="{front}" fill="url(#{front_g})"/>')
        o.append(f'<path d="M{n(F[-1][0])} {n(F[-1][1])}L{n(B[-1][0])} {n(B[-1][1])}L{n(X1 + DX)} {n(FLOOR + DY)}L{n(X1)} {n(FLOOR)}Z" '
                 f'fill="{shade(PAL["tangerine"], -0.5)}"/>')
        o.append('<path d="M' + " L".join(f"{n(x)} {n(y)}" for x, y in F) + f'" fill="none" stroke="{PAL["butter"]}" stroke-width="1.6" '
                 'stroke-linejoin="round" opacity="0.9"/>')
        return "".join(o)

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "tangerine", (0.75, 0.1), dots=True)
        o = [fo]
        o.append(heading(doc, 48, 54, "08", "Recent activity", "The last 60 days, in relief", "tangerine", 26))
        o.append(status_chip(doc, W - 48, 50, status, m.today))
        o.append(doc.runs(W - 48, 92, [(group(total), "bold", PAL["text"]), (" contributions  ·  ", "mono", PAL["muted"]),
                                       (str(active), "bold", PAL["text"]), (" active days  ·  ", "mono", PAL["muted"]),
                                       (f"{total / len(days):.1f}", "bold", PAL["text"]), (" per day", "mono", PAL["muted"])], 14, anchor="end"))
        # isometric floor grid
        depth = 2.6
        fx2, fy2 = DX * depth, DY * depth
        o.append(f'<path d="M{n(X0 - 14)} {n(FLOOR)}H{n(X1 + 14)}L{n(X1 + 14 + fx2)} {n(FLOOR + fy2)}H{n(X0 - 14 + fx2)}Z" fill="url(#{floor_g})"/>')
        for k in range(0, 5):
            t = k / 4 * depth
            o.append(f'<line x1="{n(X0 - 14 + DX * t)}" y1="{n(FLOOR + DY * t)}" x2="{n(X1 + 14 + DX * t)}" y2="{n(FLOOR + DY * t)}" '
                     f'stroke="{PAL["border"]}" stroke-width="0.9"/>')
        for i in range(0, len(days), 5):
            o.append(f'<line x1="{n(xs[i])}" y1="{n(FLOOR)}" x2="{n(xs[i] + fx2)}" y2="{n(FLOOR + fy2)}" stroke="{PAL["border"]}" stroke-width="0.9"/>')
        # value guides on the back plane
        for frac in (0.5, 1.0):
            gy = FLOOR + DY * depth - HMAX * frac
            o.append(f'<line x1="{n(X0 + fx2)}" y1="{n(gy)}" x2="{n(X1 + fx2)}" y2="{n(gy)}" stroke="{PAL["border"]}" stroke-dasharray="3 5"/>')
            o.append(doc.text(X0 + fx2 - 10, gy + 4, str(round(cmax * frac)), "mono", 10.5, PAL["muted"], anchor="end"))
        ch = chart()
        if anim:
            rise = animate_t("scale", [(0, "1 0.001"), (0.2, "1 0.001"), (1.6, "1 1", "out")], 1.6, repeat="", fill="freeze")
            o.append(f'<g transform="translate(0 {n(FLOOR)})"><g>{rise}<g transform="translate(0 {n(-FLOOR)})">{ch}</g></g></g>')
        else:
            o.append(ch)
        # counts above the ridge, peak tag, dot
        labels = []
        for i, (c, (bx, by)) in enumerate(zip(counts, B)):
            if c and i != p_idx:
                labels.append(doc.text(bx - DX / 2, by - 6, str(c), "mono", 9.5, PAL["text"], anchor="middle", opacity=0.72))
        px, py = B[p_idx]
        tag = f"PEAK · {counts[p_idx]} · {fmt_short(days[p_idx][0]).upper()}"
        tw = doc.measure(tag, "mono", 11, 0.8) + 24
        tx = min(max(px - tw / 2, 60), W - 60 - tw)
        labels.append(f'<line x1="{n(px - DX / 2)}" y1="{n(py - 2)}" x2="{n(px - DX / 2)}" y2="{n(py - 22)}" stroke="{PAL["tangerine"]}" stroke-width="1.4"/>')
        labels.append(chip(doc, tx, py - 34, tag, fg=PAL["ink"], bg=PAL["tangerine"], size=11, h=24)[0])
        lab = "".join(labels)
        if anim:
            o.append(f'<g opacity="0"><animate attributeName="opacity" values="0;1" dur="0.6s" begin="1.5s" fill="freeze"/>{lab}</g>')
            o.append(f'<g opacity="0"><animate attributeName="opacity" values="0;1" dur="0.4s" begin="1.6s" fill="freeze"/>'
                     f'<circle r="11" fill="{PAL["tangerine"]}" opacity="0.35"/><circle r="5" fill="{PAL["text"]}" stroke="{PAL["tangerine"]}" stroke-width="2"/>'
                     f'<animateMotion path="{motion_path}" dur="11s" begin="1.6s" repeatCount="indefinite"/></g>')
        else:
            o.append(lab)
            mx, my = ridge_mid[p_idx]
            o.append(f'<circle cx="{n(mx)}" cy="{n(my)}" r="11" fill="{PAL["tangerine"]}" opacity="0.35"/>'
                     f'<circle cx="{n(mx)}" cy="{n(my)}" r="5" fill="{PAL["text"]}" stroke="{PAL["tangerine"]}" stroke-width="2"/>')
        # dates
        for i in (0, 10, 20, 30, 40, 50, 59):
            o.append(f'<line x1="{n(xs[i])}" y1="{n(FLOOR + 4)}" x2="{n(xs[i])}" y2="{n(FLOOR + 9)}" stroke="{PAL["muted"]}"/>')
            o.append(doc.text(xs[i], FLOOR + 26, "Today" if i == 59 else fmt_short(days[i][0]), "mono", 11, PAL["muted"], anchor="middle"))
        if status != "live":
            o.append(sample_note(doc, 48, H - 20, ctx.reason, max_w=W - 96))
        else:
            o.append(doc.text(48, H - 20, f"Daily contributions from GitHub's calendar, {fmt_date(days[0][0])} – {fmt_date(days[-1][0])} · "
                              "roof colour runs butter to tangerine with activity", "mono", 10.5, PAL["muted"], fit=W - 96))
        o.append(fc)
        return "".join(o)

    return [("08-recent-activity.svg", doc.render(build), status)]


# ── 09 · trophy cabinet ─────────────────────────────────────────────────────

METALS = {
    "gold": ("#7E5010", "#E2A93A", "#FFF1B8"),
    "silver": ("#565C63", "#B8BDC3", "#FFFFFF"),
    "bronze": ("#5E3218", "#C27A47", "#F7CDA4"),
    None: ("#26282C", "#4A4D52", "#8D9095"),
}
TROPHY_GLYPH = {"commits": "commit", "stars": "star", "pull_requests": "pr", "repositories": "repo",
                "followers": "users", "issues": "issue", "years": "calendar"}
TROPHY_UNIT = {"commits": "commits", "stars": "stars", "pull_requests": "PRs", "repositories": "public repos",
               "followers": "followers", "issues": "issues", "years": "years"}


def card_trophies(ctx: Ctx):
    status = data_status(ctx)
    cats = CFG["trophies"]["categories"]
    vals = trophy_values(ctx)
    W, H = FULL_W, 446
    tiers = {c["key"]: trophy_tier(vals[c["key"]], c) for c in cats}
    doc = Doc("trophies", W, H, "GopiVerse trophy cabinet" + (" (sample data)" if status != "live" else ""),
              "Custom GopiVerse trophies, not official GitHub awards: " +
              "; ".join(f"{c['title']} {vals[c['key']]} ({(tiers[c['key']][0] or 'unranked')})" for c in cats) + ".")
    doc.status = status
    colw = (W - 96) / len(cats)
    BY = 286.0
    spot = lin_grad(doc, "spot", [(0, "#FFFFFF", 0.13), (1, "#FFFFFF", 0)], 0, 0, 0, 1)
    ped = lin_grad(doc, "pedestal", [(0, "#16181B"), (0.35, "#34373D"), (0.6, "#24262A"), (1, "#121315")])
    refl = lin_grad(doc, "refl", [(0, "#FFFFFF", 0), (0.5, "#FFFFFF", 0.75), (1, "#FFFFFF", 0)])

    def metal(tier):
        d, mid, hi = METALS[tier]
        return lin_grad(doc, f"metal-{tier}", [(0, d), (0.16, mid), (0.32, hi), (0.5, mid), (0.78, shade(d, 0.15)), (1, d)])

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "butter", (0.5, 0.0), dots=True)
        o = [fo]
        o.append(heading(doc, 48, 54, "09", "Trophy cabinet", "Custom GopiVerse trophies", "butter", 26))
        o.append(status_chip(doc, W - 48, 50, status, ctx.m.today))
        o.append(doc.text(W - 48, 88, "Not official GitHub awards · thresholds in profile/config.json", "mono", 11.5, PAL["muted"], anchor="end"))
        for k, c in enumerate(cats):
            cx = 48 + colw * (k + 0.5)
            tier, nxt, prog, nxt_val = tiers[c["key"]]
            dk, mid, hi = METALS[tier]
            mg = metal(tier)
            y0 = BY - 128
            # spotlight
            o.append(f'<path d="M{n(cx - 14)} 104H{n(cx + 14)}L{n(cx + 64)} {n(BY + 6)}H{n(cx - 64)}Z" fill="url(#{spot})"/>')
            o.append(f'<ellipse cx="{n(cx)}" cy="104" rx="16" ry="3" fill="#FFFFFF" opacity="0.25"/>')
            # pedestal
            o.append(f'<path d="M{n(cx - 56)} {n(BY)}V{n(BY + 34)}A56 9 0 0 0 {n(cx + 56)} {n(BY + 34)}V{n(BY)}Z" fill="url(#{ped})"/>')
            o.append(f'<ellipse cx="{n(cx)}" cy="{n(BY)}" rx="56" ry="9" fill="#2C2F34" stroke="#3A3D43"/>')
            o.append(f'<ellipse cx="{n(cx)}" cy="{n(BY)}" rx="40" ry="5.5" fill="#FFFFFF" opacity="0.06"/>')
            o.append(f'<rect x="{n(cx - 36)}" y="{n(BY + 13)}" width="72" height="17" rx="3" fill="url(#{mg})" opacity="0.9"/>')
            label = (tier or "unranked").upper()
            o.append(doc.text(cx, BY + 26, label, "mono", 10, "#FFFFFF", anchor="middle", ls=2.4, opacity=0.35))
            o.append(doc.text(cx, BY + 25.2, label, "mono", 10, shade(dk, -0.35), anchor="middle", ls=2.4))
            # trophy
            bowl = (f"M{n(cx - 36)} {n(y0)}H{n(cx + 36)}C{n(cx + 36)} {n(y0 + 40)} {n(cx + 20)} {n(y0 + 62)} {n(cx)} {n(y0 + 64)}"
                    f"C{n(cx - 20)} {n(y0 + 62)} {n(cx - 36)} {n(y0 + 40)} {n(cx - 36)} {n(y0)}Z")
            t = []
            for sgn in (-1, 1):
                t.append(f'<path d="M{n(cx + sgn * 34)} {n(y0 + 10)}C{n(cx + sgn * 58)} {n(y0 + 8)} {n(cx + sgn * 58)} {n(y0 + 42)} {n(cx + sgn * 22)} {n(y0 + 48)}" '
                         f'fill="none" stroke="{mid}" stroke-width="6" stroke-linecap="round"/>')
                t.append(f'<path d="M{n(cx + sgn * 34)} {n(y0 + 10)}C{n(cx + sgn * 58)} {n(y0 + 8)} {n(cx + sgn * 58)} {n(y0 + 42)} {n(cx + sgn * 22)} {n(y0 + 48)}" '
                         f'fill="none" stroke="{hi}" stroke-width="1.4" stroke-linecap="round" opacity="0.6"/>')
            t.append(f'<path d="M{n(cx - 6)} {n(y0 + 62)}C{n(cx - 6)} {n(y0 + 80)} {n(cx - 3)} {n(y0 + 90)} {n(cx - 10)} {n(BY - 26)}H{n(cx + 10)}'
                     f'C{n(cx + 3)} {n(y0 + 90)} {n(cx + 6)} {n(y0 + 80)} {n(cx + 6)} {n(y0 + 62)}Z" fill="url(#{mg})"/>')
            t.append(f'<rect x="{n(cx - 24)}" y="{n(BY - 27)}" width="48" height="8" rx="2" fill="url(#{mg})"/>')
            t.append(f'<rect x="{n(cx - 32)}" y="{n(BY - 19)}" width="64" height="15" rx="3" fill="url(#{mg})"/>')
            t.append(f'<path d="{bowl}" fill="url(#{mg})"/>')
            t.append(f'<ellipse cx="{n(cx)}" cy="{n(y0)}" rx="36" ry="6" fill="{hi}" opacity="0.9"/>')
            t.append(f'<ellipse cx="{n(cx)}" cy="{n(y0 + 0.5)}" rx="31" ry="4" fill="{dk}"/>')
            t.append(glyph(TROPHY_GLYPH[c["key"]], cx, y0 + 27 + 0.8, 24, hi, sw=2.2))
            t.append(glyph(TROPHY_GLYPH[c["key"]], cx, y0 + 27, 24, shade(dk, -0.25), sw=2.2))
            if anim:
                bc = doc.define(f"bowl-{k}", lambda i, b=bowl: f'<clipPath id="{i}"><path d="{b}"/></clipPath>')
                sweep = animate_t("translate", [(0, "-90 0"), (1.0 + k * 0.45, "-90 0"), (2.2 + k * 0.45, "90 0", "inout"), (6, "90 0")], 6)
                t.append(f'<g clip-path="url(#{bc})"><g>{sweep}<rect x="{n(cx - 9)}" y="{n(y0 - 6)}" width="18" height="80" '
                         f'transform="skewX(-18)" fill="url(#{refl})"/></g></g>')
                bob = animate_t("translate", [(0, "0 0"), (2, "0 -6", "inout"), (4, "0 0", "inout")], 4, begin=f"{n(k * 0.35)}s")
                o.append(f'<ellipse cx="{n(cx)}" cy="{n(BY - 2)}" rx="30" ry="4" fill="#000" opacity="0.45">'
                         f'<animate attributeName="rx" values="30;25;30" dur="4s" begin="{n(k * 0.35)}s" repeatCount="indefinite"/></ellipse>')
                o.append(f'<g>{bob}{"".join(t)}</g>')
            else:
                o.append(f'<ellipse cx="{n(cx)}" cy="{n(BY - 2)}" rx="30" ry="4" fill="#000" opacity="0.45"/>')
                o.append("".join(t))
            # caption + progress
            o.append(doc.text(cx, BY + 66, c["title"], "bold", 16, PAL["text"], anchor="middle", fit=colw - 10))
            o.append(doc.text(cx, BY + 86, f"{group(vals[c['key']])} {TROPHY_UNIT[c['key']]}", "mono", 11.5, PAL["muted"], anchor="middle", fit=colw - 10))
            bw = 112
            o.append(f'<rect x="{n(cx - bw / 2)}" y="{n(BY + 98)}" width="{bw}" height="5" rx="2.5" fill="{PAL["panel2"]}"/>')
            fill_col = METALS[nxt][1] if nxt else METALS["gold"][1]
            o.append(f'<rect x="{n(cx - bw / 2)}" y="{n(BY + 98)}" width="{n(max(3, bw * prog))}" height="5" rx="2.5" fill="{fill_col}"/>')
            nxt_txt = f"NEXT {nxt.upper()} · {group(nxt_val)}" if nxt else "TOP TIER"
            o.append(doc.text(cx, BY + 120, nxt_txt, "mono", 9.5, PAL["muted"], anchor="middle", ls=0.6, fit=colw - 10))
        if status != "live":
            o.append(sample_note(doc, 48, H - 14, ctx.reason, max_w=W - 96))
        o.append(fc)
        return "".join(o)

    return [("09-trophies.svg", doc.render(build), status)]


# ── 10 · GitHub achievements ───────────────────────────────────────────────

ACH_GLYPHS = {
    "shark": '<path d="M3 16c2 0 2.5-1.5 4.5-1.5S10 16 12 16s2.5-1.5 4.5-1.5S19 16 21 16"/><path d="M7.5 13C9.5 8.5 12.5 5.5 16.5 4.5c-1 3-.8 6 .6 8.5"/>',
    "bolt": '<path d="M13 3 5 13.5h6L10 21l8-10.5h-6Z"/>',
    "watch": '<circle cx="12" cy="13.5" r="7"/><path d="M12 13.5v-4M10 3h4M18.2 6.8l1.4-1.4"/>',
    "star": GLYPHS["star"],
    "pair": '<circle cx="9" cy="12" r="5.6"/><circle cx="15" cy="12" r="5.6"/>',
    "galaxy": '<path d="M12 12c0-1.6 1.9-2.3 3.1-1.2 1.6 1.4.6 4.3-1.6 4.7-3 .5-5.1-2.3-4.4-5.1.9-3.6 5.4-5 8.5-2.8"/>'
              '<path d="M12 12c0 1.6-1.9 2.3-3.1 1.2-1.6-1.4-.6-4.3 1.6-4.7 3-.5 5.1 2.3 4.4 5.1-.9 3.6-5.4 5-8.5 2.8"/>',
    "snow": '<path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9"/><path d="m9.6 4.6 2.4 1.9 2.4-1.9M9.6 19.4l2.4-1.9 2.4 1.9"/>',
    "heart": '<path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.4 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10Z"/>',
    "wand": '<path d="m4 20 10.5-10.5"/><path d="m15 4.5.9 2.6 2.6.9-2.6.9-.9 2.6-.9-2.6-2.6-.9 2.6-.9Z"/>',
    "planet": '<circle cx="12" cy="12" r="5"/><path d="M4.5 16.5c-2-2.2 2.8-6.6 8.5-8.6s9.4-1.2 7.4 1.6"/>',
    "spark": GLYPHS["spark"],
}
ACH_MATCH = [("shark", "shark"), ("yolo", "bolt"), ("quickdraw", "watch"), ("star", "star"), ("pair", "pair"),
             ("galaxy", "galaxy"), ("arctic", "snow"), ("sponsor", "heart"), ("heart", "heart"), ("sourcerer", "wand"),
             ("mars", "planet")]
ACH_TIER_METAL = {1: ("#8E877C", "#E8E2D6"), 2: ("#7A4422", "#E9A877"), 3: ("#6A7077", "#F2F4F6"), 4: ("#8A5A12", "#FFE38A")}


def card_achievements(ctx: Ctx):
    items = ctx.achievements
    W = FULL_W
    if not items:
        H = 236
        doc = Doc("achievements", W, H, "GitHub achievements unavailable",
                  "GitHub achievements could not be read when this card was rendered. No achievements are shown rather than guessed.")
        doc.status = "unavailable"

        def build_empty(anim: bool) -> str:
            fo, fc = card_frame(doc, "blush", (0.1, 0.1), dots=True)
            o = [fo, heading(doc, 48, 54, "10", "GitHub achievements", "Badges earned on GitHub", "blush", 26)]
            o.append(status_chip(doc, W - 48, 50, "unavailable"))
            for k in range(4):
                cx, cy, r = 92 + k * 92, 168, 34
                ptsx = " ".join(f"{n(cx + r * math.cos(math.radians(-90 + 60 * j)))},{n(cy + r * math.sin(math.radians(-90 + 60 * j)))}" for j in range(6))
                o.append(f'<polygon points="{ptsx}" fill="none" stroke="{PAL["dim"]}" stroke-opacity="0.6" stroke-width="1.6" stroke-dasharray="4 6" stroke-linecap="round"/>')
            o.append(doc.text(470, 160, "Achievements unavailable", "bold", 22, PAL["muted"]))
            o.append(doc.text(470, 186, "Public achievements could not be read when this card was rendered,", "mono", 12, PAL["muted"]))
            o.append(doc.text(470, 204, f"so none are shown. They appear automatically from github.com/{USERNAME}?tab=achievements.",
                              "mono", 12, PAL["muted"], fit=W - 470 - 48))
            o.append(fc)
            return "".join(o)

        return [("10-achievements.svg", doc.render(build_empty), "unavailable")]

    per_row = min(7, len(items))
    rows = math.ceil(len(items) / per_row)
    H = 150 + rows * 176
    doc = Doc("achievements", W, H, "GitHub achievements",
              "Achievements publicly shown on the GitHub profile: " +
              ", ".join(f"{it['name']}{' x' + str(it['tier']) if it['tier'] > 1 else ''}" for it in items) + ".")
    doc.status = "live"
    R = 50.0

    def hexpts(cx, cy, r):
        return " ".join(f"{n(cx + r * math.cos(math.radians(-90 + 60 * j)))},{n(cy + r * math.sin(math.radians(-90 + 60 * j)))}" for j in range(6))

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "blush", (0.1, 0.1), glow2="butter", glow2_at=(0.9, 1.0), dots=True)
        o = [fo, heading(doc, 48, 54, "10", "GitHub achievements", "Badges earned on GitHub", "blush", 26)]
        o.append(status_chip(doc, W - 48, 50, "live", ctx.today))
        o.append(doc.text(W - 48, 88, "Read from the public profile · glyphs are original GopiVerse drawings", "mono", 11.5, PAL["muted"], anchor="end"))
        inner_g = rad_grad(doc, "hex-in", [(0, "#24272C"), (1, "#121316")], cx=0.5, cy=0.35, r=0.7)
        for i, it in enumerate(items):
            row, col = divmod(i, per_row)
            count = min(per_row, len(items) - row * per_row)
            span = 168
            cx = W / 2 + (col - (count - 1) / 2) * span
            cy = 196 + row * 176
            tier = max(1, min(4, int(it["tier"])))
            dk, hi = ACH_TIER_METAL[tier]
            mg = lin_grad(doc, f"ach-metal-{tier}", [(0, hi), (0.45, mix(hi, dk, 0.4)), (0.55, dk), (1, hi)], 0, 0, 1, 1)
            key = next((g for kw, g in ACH_MATCH if kw in it["name"].lower()), "spark")
            badge = [f'<polygon points="{hexpts(0, 0, R)}" fill="url(#{mg})"/>',
                     f'<polygon points="{hexpts(0, 0, R - 5)}" fill="url(#{inner_g})"/>',
                     f'<polygon points="{hexpts(0, 0, R - 11)}" fill="none" stroke="{hi}" stroke-opacity="0.25"/>',
                     f'<g transform="translate(-19 -19) scale({n(38 / 24)})" fill="none" stroke="{hi}" stroke-width="1.7" '
                     f'stroke-linecap="round" stroke-linejoin="round">{ACH_GLYPHS[key]}</g>']
            if tier > 1:
                badge.append(chip(doc, 0, R - 2, f"x{tier}", f="display", size=12.5, fg=PAL["ink"], bg=hi, stroke=dk,
                                  anchor="middle", h=22, pad=9, ls=0)[0])
            b = "".join(badge)
            if anim:
                st = 0.3 + i * 0.16
                spin_in = animate_t("rotate", [(0, "-200"), (0.9, "0", "out")], 0.9, begin=f"{n(st)}s", repeat="", fill="freeze")
                grow = animate_t("scale", [(0, "0.2"), (0.9, "1", "out")], 0.9, begin=f"{n(st)}s", repeat="", fill="freeze")
                a0 = 3.0 + (i * 1.7) % 8
                flip = animate_t("scale", [(0, "1 1"), (a0, "1 1"), (a0 + 0.35, "0.03 1", "in"), (a0 + 0.7, "1 1", "out")], 12)
                o.append(f'<g transform="translate({n(cx)} {n(cy)})"><g opacity="0">'
                         f'<animate attributeName="opacity" values="0;1" dur="0.3s" begin="{n(st)}s" fill="freeze"/>'
                         f'<g>{spin_in}{grow}<g>{flip}{b}</g></g></g></g>')
            else:
                o.append(f'<g transform="translate({n(cx)} {n(cy)})">{b}</g>')
            o.append(doc.text(cx, cy + R + 40, clean_text(it["name"], "bold"), "bold", 15, PAL["text"], anchor="middle", fit=span - 12))
        o.append(fc)
        return "".join(o)

    return [("10-achievements.svg", doc.render(build), "live")]


# ── shared isometric helpers for illustrations ──────────────────────────────


def iso_pt(cx, cy, x, y, z, s=1.0):
    return cx + (x - y) * 0.866 * s, cy + (x + y) * 0.5 * s - z * s


def iso_box(cx, cy, w, d, h, top, left, right, stroke="none", sw=1.2, s=1.0) -> str:
    """Box standing on (cx, cy), the centre of its floor. Shows top, front-left and front-right faces."""
    P = lambda x, y, z: iso_pt(cx, cy, x, y, z, s)
    hw, hd = w / 2, d / 2

    def poly(points, fill):
        return ('<path d="M' + " L".join(f"{n(px)} {n(py)}" for px, py in points) + f'Z" fill="{fill}" stroke="{stroke}" '
                f'stroke-width="{n(sw)}" stroke-linejoin="round"/>')
    return (poly([P(-hw, hd, 0), P(hw, hd, 0), P(hw, hd, h), P(-hw, hd, h)], left) +
            poly([P(hw, -hd, 0), P(hw, hd, 0), P(hw, hd, h), P(hw, -hd, h)], right) +
            poly([P(-hw, -hd, h), P(hw, -hd, h), P(hw, hd, h), P(-hw, hd, h)], top))


def bob(dur: float, amp: float, begin: float = 0.0) -> str:
    return animate_t("translate", [(0, "0 0"), (dur / 2, f"0 {n(-amp)}", "inout"), (dur, "0 0", "inout")], dur,
                     begin=f"{n(begin)}s" if begin else None)


# ── 11 · GopiVerse creative engineering ────────────────────────────────────


def illus_creative(doc: Doc, kind: str, col: str, anim: bool) -> str:
    ink = PAL["ink"]
    cx, cy = 478.0, 168.0
    o = []
    if kind == "worlds":
        s = 1.0
        cube = []
        for a, b in (((-50, -50, 0), (50, -50, 0)), ((50, -50, 0), (50, 50, 0)), ((50, 50, 0), (-50, 50, 0)), ((-50, 50, 0), (-50, -50, 0)),
                     ((-50, -50, 100), (50, -50, 100)), ((50, -50, 100), (50, 50, 100)), ((50, 50, 100), (-50, 50, 100)), ((-50, 50, 100), (-50, -50, 100)),
                     ((-50, -50, 0), (-50, -50, 100)), ((50, -50, 0), (50, -50, 100)), ((50, 50, 0), (50, 50, 100)), ((-50, 50, 0), (-50, 50, 100))):
            x1, y1 = iso_pt(cx, cy + 50, *a, s)
            x2, y2 = iso_pt(cx, cy + 50, *b, s)
            back = a[0] == -50 and b[0] == -50 and (a[1] == -50 or b[1] == -50) or (a[1] == -50 and b[1] == -50 and a[2] == b[2] == 0)
            cube.append(f'<line x1="{n(x1)}" y1="{n(y1)}" x2="{n(x2)}" y2="{n(y2)}" stroke="{ink}" stroke-width="{1.2 if back else 2.2}" '
                        f'stroke-opacity="{0.35 if back else 0.85}" stroke-linecap="round"/>')
        top = [iso_pt(cx, cy + 50, x, y, 100) for x, y in ((-50, -50), (50, -50), (50, 50), (-50, 50))]
        cube.insert(0, '<path d="M' + " L".join(f"{n(px)} {n(py)}" for px, py in top) + 'Z" fill="#FFFFFF" fill-opacity="0.28"/>')
        orb = rad_grad(doc, f"orb-{col}", [(0, "#FFFFFF"), (0.4, shade(col, 0.35)), (1, shade(col, -0.45))], cx=0.4, cy=0.35, r=0.7, fx=0.32, fy=0.26)
        sph = f'<circle cx="{n(cx)}" cy="{n(cy)}" r="34" fill="url(#{orb})" stroke="{ink}" stroke-opacity="0.4"/>'
        ring = f'<ellipse cx="{n(cx)}" cy="{n(cy)}" rx="118" ry="34" transform="rotate(-16 {n(cx)} {n(cy)})" fill="none" stroke="{ink}" stroke-width="1.6" stroke-dasharray="2 6" stroke-linecap="round"/>'
        moon = f'<circle r="9" fill="{ink}"/><circle r="9" cx="0" cy="0" fill="#FFFFFF" opacity="0.18"/>'
        if anim:
            path = (f"M{n(cx + 118)} {n(cy)}A118 34 0 1 1 {n(cx - 118)} {n(cy)}A118 34 0 1 1 {n(cx + 118)} {n(cy)}")
            moon_m = f'<g transform="rotate(-16 {n(cx)} {n(cy)})"><g>{moon}<animateMotion path="{path}" dur="7s" repeatCount="indefinite"/></g></g>'
            o.append(f'<g>{bob(5, 7)}{"".join(cube)}{sph}</g>{ring}{moon_m}')
        else:
            o.append(f'{"".join(cube)}{sph}{ring}<g transform="translate({n(cx + 100)} {n(cy - 30)})">{moon}</g>')
        for k, (sx, sy, sz) in enumerate(((cx - 150, cy - 110, 14), (cx + 140, cy - 90, 10), (cx + 120, cy + 110, 12))):
            tw = animate("opacity", [(0, 0.3), (1.2, 1, "inout"), (2.4, 0.3, "inout")], 2.4, begin=f"{n(k * 0.7)}s") if anim else ""
            o.append(f'<g opacity="0.7">{tw}{glyph("spark", sx, sy, sz * 2, ink, sw=1.6, fill=ink)}</g>')
    elif kind == "panels":
        layers = []
        for k, (dz, fill_op) in enumerate(((0, 0.9), (52, 0.55), (104, 0.35))):
            px, py = cx, cy + 92
            slab = iso_box(px, py - dz, 170, 120, 10, "#FFFFFF", shade(col, -0.35), shade(col, -0.2), stroke=ink, sw=1.4)
            content = []
            for j, wdt in enumerate((90, 60, 110)):
                a = iso_pt(px, py - dz, -70 + j * 30, -40, 10)
                b = iso_pt(px, py - dz, -70 + j * 30, -40 + wdt * 0.6, 10)
                content.append(f'<line x1="{n(a[0])}" y1="{n(a[1])}" x2="{n(b[0])}" y2="{n(b[1])}" stroke="{col if k == 2 else ink}" '
                               f'stroke-width="5" stroke-linecap="round" stroke-opacity="{0.9 if k == 2 else 0.25}"/>')
            c = iso_pt(px, py - dz, 45, 25, 10)
            content.append(f'<ellipse cx="{n(c[0])}" cy="{n(c[1])}" rx="17" ry="10" fill="{col}" stroke="{ink}" stroke-width="1.2"/>')
            g = slab + "".join(content)
            if anim:
                spread = animate_t("translate", [(0, "0 0"), (2.2, f"0 {n(-k * 14)}", "inout"), (4.4, "0 0", "inout")], 4.4)
                layers.append(f"<g>{spread}{g}</g>")
            else:
                layers.append(g)
        o.append("".join(layers))
        cur = (f'<path d="M0 0L0 24L7 18L12 29L16 27L11 16L20 16Z" fill="{PAL["text"]}" stroke="{ink}" stroke-width="1.6" stroke-linejoin="round"/>')
        if anim:
            o.append(f'<g transform="translate({n(cx + 70)} {n(cy - 60)})"><g>{animate_t("translate", [(0, "0 0"), (1.5, "-26 12", "inout"), (3, "0 0", "inout")], 3)}{cur}</g></g>')
        else:
            o.append(f'<g transform="translate({n(cx + 70)} {n(cy - 60)})">{cur}</g>')
    elif kind == "servers":
        stack = []
        for k in range(3):
            z = k * 40
            stack.append(iso_box(cx - 40, cy + 100 - z, 110, 80, 34, "#FFFFFF", shade(col, -0.32), shade(col, -0.15), stroke=ink, sw=1.4))
            for j in range(3):
                lx, ly = iso_pt(cx - 40, cy + 100 - z, -40 + j * 14, 40, 17)
                blink = animate("opacity", [(0, 1), (0.4 + j * 0.3, 0.2), (0.8 + j * 0.3, 1)], 1.6, begin=f"{n(k * 0.4)}s") if anim else ""
                stack.append(f'<circle cx="{n(lx)}" cy="{n(ly)}" r="3.2" fill="{PAL["ink"] if j else "#FFFFFF"}">{blink}</circle>')
        o.append("".join(stack))
        dbx, dby = cx + 100, cy + 70
        cyl = (f'<path d="M{n(dbx - 40)} {n(dby - 70)}V{n(dby)}A40 14 0 0 0 {n(dbx + 40)} {n(dby)}V{n(dby - 70)}Z" fill="{shade(col, -0.2)}" stroke="{ink}" stroke-width="1.4"/>'
               f'<path d="M{n(dbx - 40)} {n(dby - 35)}A40 14 0 0 0 {n(dbx + 40)} {n(dby - 35)}" fill="none" stroke="{ink}" stroke-width="1.2" stroke-opacity="0.6"/>'
               f'<ellipse cx="{n(dbx)}" cy="{n(dby - 70)}" rx="40" ry="14" fill="#FFFFFF" stroke="{ink}" stroke-width="1.4"/>')
        o.append(f"<g>{bob(4.6, 5) if anim else ''}{cyl}</g>")
        wire = f"M{n(cx + 8)} {n(cy - 6)}C{n(cx + 40)} {n(cy - 40)} {n(dbx - 30)} {n(dby - 120)} {n(dbx)} {n(dby - 84)}"
        o.append(f'<path d="{wire}" fill="none" stroke="{ink}" stroke-width="1.6" stroke-dasharray="3 5"/>')
        if anim:
            o.append(f'<circle r="5" fill="#FFFFFF" stroke="{ink}" stroke-width="1.4"><animateMotion path="{wire}" dur="2.2s" repeatCount="indefinite"/></circle>')
    else:  # network
        layers = [[(-130, -60), (-130, 0), (-130, 60)], [(-40, -90), (-40, -30), (-40, 30), (-40, 90)], [(55, -45), (55, 45)], [(130, 0)]]
        nodes = [[(cx + x, cy - 10 + y) for x, y in L] for L in layers]
        lines, pulses = [], []
        for a_layer, b_layer in zip(nodes, nodes[1:]):
            for a in a_layer:
                for b in b_layer:
                    lines.append(f'<line x1="{n(a[0])}" y1="{n(a[1])}" x2="{n(b[0])}" y2="{n(b[1])}" stroke="{ink}" stroke-opacity="0.32" stroke-width="1.3"/>')
        o.append("".join(lines))
        if anim:
            route = [nodes[0][1], nodes[1][1], nodes[2][0], nodes[3][0]]
            route2 = [nodes[0][2], nodes[1][3], nodes[2][1], nodes[3][0]]
            for k, r in enumerate((route, route2)):
                p = "M" + " L".join(f"{n(x)} {n(y)}" for x, y in r)
                pulses.append(f'<circle r="5" fill="#FFFFFF" stroke="{ink}" stroke-width="1.4">'
                              f'<animateMotion path="{p}" dur="2.6s" begin="{n(k * 1.3)}s" repeatCount="indefinite"/></circle>')
        for li, L in enumerate(nodes):
            for (x, y) in L:
                fill = "#FFFFFF" if li in (0, 3) else shade(col, -0.25)
                o.append(f'<circle cx="{n(x)}" cy="{n(y)}" r="{13 if li == 3 else 10}" fill="{fill}" stroke="{ink}" stroke-width="1.8"/>')
        o.append("".join(pulses))
    return "".join(o)


def card_creative(ctx: Ctx):
    out = []
    for c in CFG["creative"]:
        col = accent(c["color"])
        W, H = HALF_W, 340
        doc = Doc(f"creative-{c['key']}", W, H, f"GopiVerse creative engineering: {c['title']}",
                  f"{c['title']}. {c['description']} Technologies: {', '.join(lbl for _, lbl in c['tech'])}.")
        title_lines = doc.wrap(c["title"], "display", 31, 300)
        desc_lines = doc.wrap(c["description"], "medium", 15.5, 300)

        def build(anim: bool, c=c, col=col, doc=doc, title_lines=title_lines, desc_lines=desc_lines) -> str:
            clip = doc.define("cardclip", lambda i: f'<clipPath id="{i}"><rect width="{W}" height="{H}" rx="{RADIUS}"/></clipPath>')
            hi = rad_grad(doc, "solid-hi", [(0, "#FFFFFF", 0.32), (1, "#FFFFFF", 0)])
            lo = lin_grad(doc, "solid-lo", [(0, "#000000", 0), (1, "#000000", 0.16)], 0, 0, 0, 1)
            pat = doc.define("inkdots", lambda i: (f'<pattern id="{i}" width="18" height="18" patternUnits="userSpaceOnUse">'
                                                   f'<circle cx="1.5" cy="1.5" r="1" fill="{PAL["ink"]}" fill-opacity="0.07"/></pattern>'))
            o = [f'<g clip-path="url(#{clip})">', f'<rect width="{W}" height="{H}" fill="{col}"/>',
                 f'<ellipse cx="80" cy="0" rx="420" ry="260" fill="url(#{hi})"/>', f'<rect width="{W}" height="{H}" fill="url(#{lo})"/>',
                 f'<rect width="{W}" height="{H}" fill="url(#{pat})"/>']
            o.append(f'<g opacity="0.08">{icon(doc, c["watermark"], 520, 250, 330, color=PAL["ink"])}</g>')
            illus = illus_creative(doc, c["illustration"], col, anim)
            o.append(f"<g>{bob(6, 6) if anim else ''}{illus}</g>")
            o.append(doc.runs(32, 46, [(f"11 · {c['letter']}  /  ", "mono", PAL["ink"]), ("CREATIVE ENGINEERING", "mono", PAL["ink"])],
                              11.5, ls=1.6, extra='opacity="0.72"'))
            y = 92
            for line in title_lines:
                o.append(doc.text(32, y, line, "display", 31, PAL["ink"], ls=-0.4))
                y += 34
            y += 10
            for line in desc_lines:
                o.append(doc.text(32, y, line, "medium", 15.5, PAL["ink"], opacity=0.8))
                y += 22
            x = 32
            for key, label in c["tech"]:
                m_, wdt = chip(doc, x, 298, label, fg=PAL["text"], bg=PAL["ink"], size=11, h=26, ls=0.4)
                o.append(m_)
                x += wdt + 8
            if anim:
                o.append(shine(doc, W, H, 7, 1.5, 1.4, 0.35))
            o.append("</g>")
            o.append(f'<rect x="0.75" y="0.75" width="{W - 1.5}" height="{H - 1.5}" rx="{RADIUS - 0.75}" fill="none" stroke="{shade(col, -0.3)}" stroke-width="1.5"/>')
            return "".join(o)

        idx = CFG["creative"].index(c) + 1
        out.append((f"11-creative-{idx}-{c['key']}.svg", doc.render(build), "static"))
    return out


# ── 12 · featured projects ─────────────────────────────────────────────────


def illus_project(doc: Doc, kind: str, col: str, anim: bool) -> str:
    cx, cy = 508.0, 176.0
    dark = shade(col, -0.55)
    o = []
    if kind == "stadium":
        tiers = [(214, 108, 0.9), (188, 92, 0.75), (162, 77, 0.6), (138, 63, 0.5)]
        for k, (rx, ry, op) in enumerate(tiers):
            o.append(f'<ellipse cx="{n(cx)}" cy="{n(cy + 10)}" rx="{rx}" ry="{ry}" fill="{shade(col, -0.62 + k * 0.08)}" '
                     f'stroke="{col}" stroke-opacity="{n(op)}" stroke-width="1.6"/>')
            o.append(f'<ellipse cx="{n(cx)}" cy="{n(cy + 10)}" rx="{rx - 12}" ry="{ry - 6}" fill="none" stroke="{col}" stroke-opacity="{n(op * 0.8)}" '
                     f'stroke-width="5" stroke-dasharray="2 4"/>')
        o.append(f'<ellipse cx="{n(cx)}" cy="{n(cy + 12)}" rx="112" ry="50" fill="#2E4429" stroke="{PAL["sage"]}" stroke-opacity="0.6"/>')
        o.append(f'<ellipse cx="{n(cx)}" cy="{n(cy + 12)}" rx="60" ry="26" fill="none" stroke="{PAL["text"]}" stroke-opacity="0.35" stroke-dasharray="3 4"/>')
        o.append(f'<rect x="{n(cx - 7)}" y="{n(cy - 6)}" width="14" height="36" rx="2" fill="{PAL["butter"]}" opacity="0.85" transform="rotate(60 {n(cx)} {n(cy + 12)})"/>')
        for k, (tx, ty) in enumerate(((cx - 150, cy - 104), (cx + 200, cy - 92), (cx + 236, cy + 40))):
            o.append(f'<line x1="{n(tx)}" y1="{n(ty)}" x2="{n(tx)}" y2="{n(ty + 70)}" stroke="{PAL["muted"]}" stroke-width="2.5"/>')
            o.append(f'<rect x="{n(tx - 12)}" y="{n(ty - 8)}" width="24" height="10" rx="2" fill="{PAL["text"]}"/>')
            beam = f'<path d="M{n(tx - 10)} {n(ty)}L{n(cx - 40 + (tx - cx) * 0.2)} {n(cy + 20)}L{n(cx + 40 + (tx - cx) * 0.2)} {n(cy + 20)}L{n(tx + 10)} {n(ty)}Z" fill="{PAL["butter"]}" opacity="0.07"/>'
            if anim:
                beam = beam.replace('opacity="0.07"/>', f'opacity="0.07">{animate("opacity", [(0, 0.03), (1.6, 0.12, "inout"), (3.2, 0.03, "inout")], 3.2, begin=f"{n(k * 0.4)}s")}</path>')
            o.append(beam)
        if anim:
            path = f"M{n(cx + 176)} {n(cy + 10)}A176 86 0 1 1 {n(cx - 176)} {n(cy + 10)}A176 86 0 1 1 {n(cx + 176)} {n(cy + 10)}"
            o.append(f'<g><circle r="5.5" fill="{PAL["text"]}" stroke="{col}" stroke-width="2"/><animateMotion path="{path}" dur="9s" repeatCount="indefinite"/></g>')
        else:
            o.append(f'<circle cx="{n(cx + 40)}" cy="{n(cy + 96)}" r="5.5" fill="{PAL["text"]}" stroke="{col}" stroke-width="2"/>')
    elif kind == "tennis":
        clay = mix(PAL["tangerine"], PAL["blush"], 0.45)
        for k in range(4):
            o.append(f'<path d="M{n(cx - 230 + k * 14)} {n(cy + 120 - k * 26)}L{n(cx - 150 + k * 10)} {n(cy - 40 - k * 6)}" stroke="{col}" stroke-opacity="{n(0.35 - k * 0.06)}" stroke-width="10" stroke-dasharray="3 4"/>')
            o.append(f'<path d="M{n(cx + 230 - k * 14)} {n(cy + 120 - k * 26)}L{n(cx + 150 - k * 10)} {n(cy - 40 - k * 6)}" stroke="{col}" stroke-opacity="{n(0.35 - k * 0.06)}" stroke-width="10" stroke-dasharray="3 4"/>')
        court = f"M{n(cx - 160)} {n(cy + 120)}L{n(cx - 92)} {n(cy - 30)}H{n(cx + 92)}L{n(cx + 160)} {n(cy + 120)}Z"
        o.append(f'<path d="{court}" fill="{shade(clay, -0.15)}" stroke="{PAL["text"]}" stroke-width="2"/>')
        o.append(f'<path d="M{n(cx - 128)} {n(cy + 120)}L{n(cx - 74)} {n(cy - 30)}M{n(cx + 128)} {n(cy + 120)}L{n(cx + 74)} {n(cy - 30)}'
                 f'M{n(cx - 110)} {n(cy + 60)}H{n(cx + 110)}M{n(cx - 82)} {n(cy - 2)}H{n(cx + 82)}M{n(cx)} {n(cy - 2)}V{n(cy + 60)}" stroke="{PAL["text"]}" stroke-width="1.6" fill="none" opacity="0.9"/>')
        o.append(f'<path d="M{n(cx - 132)} {n(cy + 24)}H{n(cx + 132)}" stroke="{PAL["text"]}" stroke-width="3"/>')
        o.append(f'<path d="M{n(cx - 132)} {n(cy + 24)}V{n(cy + 6)}M{n(cx + 132)} {n(cy + 24)}V{n(cy + 6)}M{n(cx - 132)} {n(cy + 8)}H{n(cx + 132)}" stroke="{PAL["text"]}" stroke-width="1.4" opacity="0.8"/>')
        ball = f'<circle r="6" fill="{PAL["butter"]}" stroke="{PAL["ink"]}" stroke-width="1"/>'
        arc = f"M{n(cx - 60)} {n(cy + 90)}Q{n(cx)} {n(cy - 110)} {n(cx + 50)} {n(cy - 10)}Q{n(cx + 20)} {n(cy - 90)} {n(cx - 60)} {n(cy + 90)}"
        roof = []
        for k in range(5):
            rx_ = cx - 170 + k * 85
            roof.append(f'<path d="M{n(rx_ - 40)} {n(cy - 70)}Q{n(rx_)} {n(cy - 124)} {n(rx_ + 40)} {n(cy - 70)}Z" fill="{col}" fill-opacity="0.14" stroke="{col}" stroke-width="2" stroke-opacity="0.75"/>'
                        f'<path d="M{n(rx_)} {n(cy - 97)}V{n(cy - 70)}" stroke="{col}" stroke-opacity="0.5" stroke-width="1.4"/>')
        roof.append(f'<path d="M{n(cx - 230)} {n(cy - 70)}H{n(cx + 210)}" stroke="{col}" stroke-opacity="0.6" stroke-width="2.4"/>')
        roof_g = "".join(roof)
        if anim:
            o.append(f'<g>{animate_t("translate", [(0, "0 0"), (3, "-60 0", "inout"), (5, "-60 0"), (8, "0 0", "inout"), (10, "0 0")], 10)}{roof_g}</g>')
            o.append(f'<g>{ball}<animateMotion path="{arc}" dur="2.6s" repeatCount="indefinite"/></g>')
        else:
            o.append(roof_g)
            o.append(f'<g transform="translate({n(cx + 10)} {n(cy - 50)})">{ball}</g>')
    elif kind == "product":
        o.append(f'<ellipse cx="{n(cx)}" cy="{n(cy + 112)}" rx="110" ry="30" fill="{dark}" stroke="{col}" stroke-opacity="0.6"/>')
        o.append(f'<path d="M{n(cx - 110)} {n(cy + 112)}V{n(cy + 92)}A110 30 0 0 1 {n(cx + 110)} {n(cy + 92)}V{n(cy + 112)}A110 30 0 0 1 {n(cx - 110)} {n(cy + 112)}Z" fill="{shade(col, -0.4)}"/>')
        o.append(f'<ellipse cx="{n(cx)}" cy="{n(cy + 92)}" rx="110" ry="30" fill="{shade(col, -0.15)}" stroke="{PAL["text"]}" stroke-opacity="0.25"/>')
        box = iso_box(cx, cy + 40, 96, 96, 80, shade(col, 0.45), shade(col, -0.25), col, stroke=PAL["ink"], sw=1.6)
        ribbon_a, ribbon_b = iso_pt(cx, cy + 40, 0, -48, 80), iso_pt(cx, cy + 40, 0, 48, 80)
        ribbon_c = iso_pt(cx, cy + 40, 0, 48, 0)
        box += (f'<path d="M{n(ribbon_a[0])} {n(ribbon_a[1])}L{n(ribbon_b[0])} {n(ribbon_b[1])}L{n(ribbon_c[0])} {n(ribbon_c[1])}" '
                f'fill="none" stroke="{PAL["blush"]}" stroke-width="5" stroke-linejoin="round"/>')
        tag = (f'<g transform="translate({n(cx + 92)} {n(cy - 64)}) rotate(12)"><path d="M0 0H52L64 14L52 28H0Z" fill="{PAL["text"]}" stroke="{PAL["ink"]}" stroke-width="1.4"/>'
               f'<circle cx="52" cy="14" r="3" fill="{PAL["ink"]}"/></g>')
        if anim:
            o.append(f'<g>{bob(3.6, 10)}{box}</g><g>{bob(4.4, 5, 0.6)}{tag}</g>')
        else:
            o.append(box + tag)
        for k, (sx, sy) in enumerate(((cx - 120, cy - 60), (cx + 140, cy + 40), (cx - 70, cy - 110))):
            tw = animate("opacity", [(0, 0.2), (1, 1, "inout"), (2, 0.2, "inout")], 2, begin=f"{n(k * 0.6)}s") if anim else ""
            o.append(f'<g opacity="0.8">{tw}{glyph("spark", sx, sy, 22, col, sw=1.6, fill=col)}</g>')
    else:  # car
        road_y = cy + 98
        o.append(f'<rect x="{n(cx - 260)}" y="{n(road_y)}" width="520" height="40" fill="{PAL["panel2"]}"/>')
        dash = f'<path d="M{n(cx - 300)} {n(road_y + 20)}H{n(cx + 300)}" stroke="{col}" stroke-width="4" stroke-dasharray="26 22" opacity="0.8"'
        if anim:
            o.append(dash + '><animate attributeName="stroke-dashoffset" values="0;48" dur="0.8s" repeatCount="indefinite"/></path>')
        else:
            o.append(dash + "/>")
        body = (f'<path d="M{n(cx - 150)} {n(road_y - 22)}C{n(cx - 150)} {n(road_y - 52)} {n(cx - 132)} {n(road_y - 58)} {n(cx - 100)} {n(road_y - 62)}'
                f'L{n(cx - 56)} {n(road_y - 100)}C{n(cx - 40)} {n(road_y - 112)} {n(cx + 40)} {n(road_y - 112)} {n(cx + 64)} {n(road_y - 98)}'
                f'L{n(cx + 104)} {n(road_y - 66)}C{n(cx + 140)} {n(road_y - 62)} {n(cx + 156)} {n(road_y - 50)} {n(cx + 156)} {n(road_y - 22)}Z" '
                f'fill="{col}" stroke="{PAL["ink"]}" stroke-width="2"/>')
        win = (f'<path d="M{n(cx - 86)} {n(road_y - 66)}L{n(cx - 50)} {n(road_y - 98)}H{n(cx - 2)}V{n(road_y - 66)}Z" fill="{PAL["ink"]}" opacity="0.82"/>'
               f'<path d="M{n(cx + 8)} {n(road_y - 66)}V{n(road_y - 98)}H{n(cx + 56)}L{n(cx + 90)} {n(road_y - 66)}Z" fill="{PAL["ink"]}" opacity="0.82"/>'
               f'<path d="M{n(cx - 140)} {n(road_y - 40)}H{n(cx + 146)}" stroke="#FFFFFF" stroke-opacity="0.4" stroke-width="2"/>')
        plate = (f'<rect x="{n(cx - 20)}" y="{n(road_y - 52)}" width="26" height="26" rx="3" fill="#FFFFFF" stroke="{PAL["ink"]}" stroke-width="1.5"/>'
                 f'<path d="M{n(cx - 12)} {n(road_y - 46)}V{n(road_y - 32)}H{n(cx - 1)}" stroke="#D9342B" stroke-width="3.2" fill="none"/>')
        wheels = []
        for wx in (cx - 92, cx + 100):
            spokes = f'<path d="M-11 0H11M0 -11V11M-8 -8L8 8M-8 8L8 -8" stroke="{PAL["muted"]}" stroke-width="2"/>'
            sp = spin(0, 0, 0.7) if anim else ""
            wheels.append(f'<g transform="translate({n(wx)} {n(road_y - 18)})"><circle r="21" fill="{PAL["ink"]}"/><circle r="12" fill="{PAL["panel2"]}"/>'
                          f'<g>{sp}{spokes}</g></g>')
        lines = "".join(f'<path d="M{n(cx - 200 - k * 12)} {n(road_y - 40 - k * 16)}H{n(cx - 168 - k * 12)}" stroke="{col}" stroke-width="3" stroke-linecap="round" opacity="0.6"/>' for k in range(3))
        car = body + win + plate + "".join(wheels)
        if anim:
            o.append(f'<g>{animate_t("translate", [(0, "0 0"), (0.35, "0 -2", "inout"), (0.7, "0 0", "inout")], 0.7)}{car}</g>{lines}')
        else:
            o.append(car + lines)
    return "".join(o)


def card_projects(ctx: Ctx):
    out = []
    for p in CFG["projects"]:
        col = accent(p["color"])
        W, H = HALF_W, 340
        meta = ctx.projects.get(p["repo"]) if p.get("repo") else None
        tech = p["tech"] if isinstance(p["tech"], list) else (meta["tech"] if meta else [])
        verified_public = bool(meta and meta.get("public"))
        language = meta.get("language") if meta else None
        doc = Doc(f"project-{p['key']}", W, H, f"Featured project: {p['name']}",
                  f"{p['name']} ({p['category']}). {p['description']}" +
                  (f" Built with {', '.join(icon_meta(t)['title'] for t in tech)}." if tech else "") + f" Live demo: {p['url']}")
        status = "static"
        if p.get("repo"):
            status = "live" if meta else ("unavailable" if ctx.source != "live" else "partial")
        doc.status = status
        name_size, name_lines = 34.0, [p["name"]]
        if doc.measure(p["name"], "display", 34) > 370:
            name_size = 30.0
            name_lines = doc.wrap(p["name"], "display", 30, 330)
        dsize = 14.5
        dlines = doc.wrap(p["description"], "medium", dsize, 380)
        while len(dlines) > 2 and dsize > 12.5:
            dsize -= 0.5
            dlines = doc.wrap(p["description"], "medium", dsize, 380)

        def build(anim: bool, p=p, col=col, doc=doc, tech=tech, name_lines=name_lines, name_size=name_size,
                  dlines=dlines, dsize=dsize, language=language, verified_public=verified_public) -> str:
            fo, fc = card_frame(doc, p["color"], (1.0, 0.3), dots=True)
            wash = lin_grad(doc, "text-wash", [(0, PAL["bg"], 1), (0.6, PAL["bg"], 0.9), (1, PAL["bg"], 0)])
            o = [fo]
            illus = illus_project(doc, p["illustration"], col, anim)
            o.append(f'<g opacity="0.95">{bob(6, 4) if anim else ""}{illus}</g>')
            o.append(f'<rect width="{n(W * 0.78)}" height="{H}" fill="url(#{wash})"/>')
            o.append(doc.runs(32, 48, [(p["number"], "display", col), ("   " + p["category"].upper(), "mono", PAL["muted"])], 12, ls=1.2))
            y = 94
            for line in name_lines:
                o.append(doc.text(32, y, line, "display", name_size, PAL["text"], ls=-0.5))
                y += name_size + 4
            y += 8
            for line in dlines:
                o.append(doc.text(32, y, line, "medium", dsize, "#D9D3C9"))
                y += dsize + 7
            # technology logos
            tx = 32 + 15
            if tech:
                for key in tech:
                    meta_i = icon_meta(key)
                    ic = icon(doc, key, 0, 0, 16, outline="#5A4A20" if meta_i["kind"] == "path" and needs_outline(key) else None)
                    o.append(f'<g transform="translate({n(tx)} 256)">{sphere(doc, 0, 0, 15, ic, shadow=False)}</g>')
                    tx += 38
            elif p.get("repo"):
                o.append(doc.text(32, 260, "Stack is detected from repository metadata at render time.", "mono", 11, PAL["muted"]))
            # bottom row: language, public, live demo
            bx = 32.0
            if language:
                m_, wdt = chip(doc, bx, 300, clean_text(language, "mono"), fg=PAL["text"], bg=PAL["panel2"], stroke=PAL["border"], dot=col, size=11)
                o.append(m_)
                bx += wdt + 8
            if verified_public:
                m_, wdt = chip(doc, bx, 300, "PUBLIC", fg=PAL["sage"], bg=PAL["panel2"], stroke=PAL["border"], glyph_name="check", size=10.5)
                o.append(m_)
                bx += wdt + 8
            label = "LIVE DEMO"
            lw = doc.measure(label, "mono", 11, 1) + 58
            lx = W - 28 - lw
            o.append(f'<rect x="{n(lx)}" y="286" width="{n(lw)}" height="28" rx="14" fill="{PAL["panel2"]}" stroke="{col}" stroke-opacity="0.7"/>')
            if anim:
                o.append(f'<circle cx="{n(lx + 16)}" cy="300" r="4" fill="{PAL["sage"]}" opacity="0.5">'
                         f'{animate("r", [(0, 4), (1.4, 10, "out"), (1.8, 10)], 1.8)}{animate("opacity", [(0, 0.6), (1.4, 0, "out"), (1.8, 0)], 1.8)}</circle>')
            o.append(f'<circle cx="{n(lx + 16)}" cy="300" r="4" fill="{PAL["sage"]}"/>')
            o.append(doc.text(lx + 28, 304, label, "mono", 11, PAL["text"], ls=1))
            o.append(glyph("arrow", lx + lw - 16, 300, 14, col, sw=2.2))
            if anim:
                o.append(shine(doc, W, H, 8, 2 + (CFG["projects"].index(p)) * 0.7, 1.4, 0.07))
            o.append(fc)
            return "".join(o)

        idx = CFG["projects"].index(p) + 1
        out.append((f"12-project-{idx}-{p['key']}.svg", doc.render(build), status))
    return out


# ── 13 · connect with me ───────────────────────────────────────────────────


def card_connect(ctx: Ctx):
    out = []
    W, H = 310, 96
    for i, c in enumerate(CFG["contacts"]):
        col = accent(c["accent"])
        doc = Doc(f"connect-{c['key']}", W, H, f"{c['label']}: {c['handle']}", f"Button linking to {c['label']} ({c['url']}).")

        def build(anim: bool, c=c, col=col, doc=doc, i=i) -> str:
            clip = doc.define("cardclip", lambda k: f'<clipPath id="{k}"><rect width="{W}" height="{H}" rx="{RADIUS}"/></clipPath>')
            glow = rad_grad(doc, "btn-glow", [(0, col, 0.18), (1, col, 0)])
            o = [f'<g clip-path="url(#{clip})">', f'<rect width="{W}" height="{H}" fill="#16181B"/>',
                 f'<ellipse cx="40" cy="48" rx="120" ry="80" fill="url(#{glow})"/>']
            o.append(f'<rect x="20" y="22" width="52" height="52" rx="15" fill="{col}" fill-opacity="0.13" stroke="{col}" stroke-opacity="0.45"/>')
            if c["icon"] in ICONS["icons"]:
                o.append(icon(doc, c["icon"], 46, 48, 26, color=PAL["text"]))
            elif c["icon"] == "linkedin":
                o.append(glyph("profile", 46, 48, 28, "#" + ICONS["monograms"]["linkedin"]["hex"], sw=2))
            else:
                o.append(glyph({"mail": "mail", "globe": "globe"}[c["icon"]], 46, 48, 28, col, sw=2))
            o.append(doc.text(88, 47, c["label"], "bold", 21, PAL["text"]))
            o.append(doc.text(88, 67, c["handle"], "mono", 11.5, PAL["muted"], fit=W - 88 - 20))
            o.append(glyph("arrow", W - 26, 26, 15, PAL["muted"], sw=2))
            ug = lin_grad(doc, "under", [(0, col, 0), (0.5, col, 1), (1, col, 0)])
            o.append(f'<rect x="20" y="84" width="{W - 40}" height="2" rx="1" fill="{PAL["border"]}"/>')
            if anim:
                mv = animate_t("translate", [(0, "-110 0"), (0.4 + i * 0.5, "-110 0"), (2.4 + i * 0.5, f"{W} 0", "inout"), (4.4, f"{W} 0")], 4.4)
                o.append(f'<g>{mv}<rect x="0" y="83" width="110" height="4" rx="2" fill="url(#{ug})"/>'
                         f'<ellipse cx="55" cy="85" rx="50" ry="8" fill="{col}" opacity="0.18"/></g>')
            else:
                o.append(f'<rect x="20" y="84" width="{n((W - 40) * 0.45)}" height="2" rx="1" fill="{col}"/>')
            o.append("</g>")
            o.append(f'<rect x="0.75" y="0.75" width="{W - 1.5}" height="{H - 1.5}" rx="{RADIUS - 0.75}" fill="none" stroke="{PAL["border"]}" stroke-width="1.5"/>')
            return "".join(o)

        out.append((f"13-connect-{i + 1}-{c['key']}.svg", doc.render(build), "static"))
    return out


# ── 14 · animated footer ───────────────────────────────────────────────────


def card_footer(ctx: Ctx):
    F = CFG["footer"]
    W, H = FULL_W, 260
    doc = Doc("footer", W, H, f"{F['wordmark']}: {F['tagline'].lower()}",
              f"Terminal-style closing card: {F['message']} {F['wordmark']}, {F['tagline']}.")
    DUR = 12.0
    word_g = lin_grad(doc, "wordmark", [(0, PAL["tangerine"]), (0.5, PAL["butter"]), (1, PAL["sage"])], 380, 0, 900, 0, units="userSpaceOnUse")
    line_g = lin_grad(doc, "accent-line", [(0, PAL["tangerine"], 0), (0.5, PAL["butter"]), (1, PAL["sage"], 0)])

    def build(anim: bool) -> str:
        fo, fc = card_frame(doc, "tangerine", (0.5, 1.1), dots=True)
        o = [fo]
        o.append(f'<rect width="{W}" height="44" fill="{PAL["panel"]}"/><line x1="0" y1="44" x2="{W}" y2="44" stroke="{PAL["border"]}"/>')
        for k, cname in enumerate(("tangerine", "butter", "sage")):
            o.append(f'<circle cx="{32 + k * 20}" cy="22" r="6" fill="{accent(cname)}"/>')
        o.append(doc.text(W / 2, 27, "gopiverse — zsh — 80×24", "mono", 12, PAL["muted"], anchor="middle"))
        size = 19
        cw = doc.measure("M", "mono", size)
        prompt = F["prompt"] + " "
        x0, y0 = 48.0, 96.0
        tx = x0 + doc.measure(prompt, "mono", size)
        o.append(doc.text(x0, y0, prompt, "mono", size, PAL["sage"], extra='xml:space="preserve"'))
        msg = F["message"]
        if anim:
            pts_ = typewriter_points(len(msg), cw, 0.6, 10.6, 0.055, 0.012)
            cid = doc.uid("type")
            o.append(f'<clipPath id="{cid}"><rect x="{n(tx)}" y="{n(y0 - size)}" height="{n(size * 1.5)}" width="0">'
                     f'{animate("width", pts_, DUR, discrete=True)}</rect></clipPath>')
            o.append(doc.text(tx, y0, msg, "mono", size, PAL["text"], extra=f'clip-path="url(#{cid})"'))
            doc.css("blink", ".gv-blink{animation:gvblink 1.05s linear infinite}@keyframes gvblink{0%,49%{opacity:1}50%,100%{opacity:0}}")
            o.append(f'<rect class="gv-blink" x="{n(tx)}" y="{n(y0 - size * 0.78)}" width="{n(cw * 0.6)}" height="{n(size)}" fill="{PAL["tangerine"]}">'
                     f'{animate("x", [(t, tx + w) for t, w in pts_], DUR, discrete=True)}</rect>')
        else:
            o.append(doc.text(tx, y0, msg, "mono", size, PAL["text"]))
            o.append(f'<rect x="{n(tx + doc.measure(msg, "mono", size) + 4)}" y="{n(y0 - size * 0.78)}" width="{n(cw * 0.6)}" height="{n(size)}" fill="{PAL["tangerine"]}"/>')
        o.append(doc.text(W / 2, 184, F["wordmark"], "display", 64, f"url(#{word_g})", anchor="middle", ls=16))
        o.append(doc.text(W / 2, 214, F["tagline"], "mono", 13, PAL["muted"], anchor="middle", ls=6))
        o.append(f'<rect x="{n(W / 2 - 140)}" y="232" width="280" height="2" rx="1" fill="{PAL["border"]}"/>')
        if anim:
            mv = animate_t("translate", [(0, "-60 0"), (3, "220 0", "inout"), (6, "-60 0", "inout")], 6)
            o.append(f'<g transform="translate({n(W / 2 - 140)} 0)"><g>{mv}<rect x="0" y="231" width="120" height="4" rx="2" fill="url(#{line_g})"/></g></g>')
        else:
            o.append(f'<rect x="{n(W / 2 - 60)}" y="231" width="120" height="4" rx="2" fill="url(#{line_g})"/>')
        deco = [("tri", 1110, 120, PAL["tangerine"], 40), ("circ", 1196, 178, PAL["sage"], 24), ("plus", 1214, 86, PAL["butter"], 0),
                ("sq", 150, 196, PAL["blush"], 28), ("plus", 82, 150, PAL["sage"], 0), ("circ", 226, 140, PAL["butter"], 12)]
        for k, (kind, x, y, colr, sz) in enumerate(deco):
            if kind == "tri":
                shape = f'<path d="M0 -22L19 11H-19Z" fill="none" stroke="{colr}" stroke-width="1.6"/>'
            elif kind == "circ":
                shape = f'<circle r="{sz / 2}" fill="none" stroke="{colr}" stroke-width="1.6"/>'
            elif kind == "sq":
                shape = f'<rect x="-11" y="-11" width="22" height="22" rx="3" fill="none" stroke="{colr}" stroke-width="1.6"/>'
            else:
                shape = f'<path d="M-8 0H8M0 -8V8" stroke="{colr}" stroke-width="1.8" stroke-linecap="round"/>'
            motion = (spin(0, 0, 18 + k * 3, 1 if k % 2 else -1) + bob(5 + k, 6)) if anim else ""
            o.append(f'<g transform="translate({x} {y})" opacity="0.45"><g>{motion}{shape}</g></g>')
        o.append(fc)
        return "".join(o)

    return [("14-footer.svg", doc.render(build), "static")]


CARD_RENDERERS = [card_header, card_about, card_stack, card_stats, card_languages, card_streak,
                  card_tetris, card_activity, card_trophies, card_achievements, card_creative,
                  card_projects, card_connect, card_footer]


# ════════════════════════════════════════════════════════════════════════════
# 9. Output
# ════════════════════════════════════════════════════════════════════════════

LIVE_MARK = "| data: live |"


def write_card(name: str, svg: str, status: str) -> str:
    """Write one card unless it would replace verified live output with fallback content."""
    path = CARDS_DIR / name
    if status in ("sample", "unavailable", "partial") and path.exists():
        head = path.read_text(encoding="utf-8", errors="replace")[:800]
        if LIVE_MARK in head:
            log(f"kept {name}: existing card holds live data, new render would be '{status}'")
            return "kept"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".svg.tmp")
    tmp.write_text(svg, encoding="utf-8")
    tmp.replace(path)
    return "written"


def main() -> int:
    t0 = time.time()
    ctx = build_context()
    log(f"data source: {ctx.source}" + (f" ({ctx.reason})" if ctx.reason else ""),
        "| avatar:", "live" if ctx.avatar.live else "placeholder",
        "| achievements:", "live" if ctx.achievements is not None else "unavailable",
        "| mode:", "STATIC" if STATIC else "animated")
    summary = []
    for renderer in CARD_RENDERERS:
        for name, svg, status in renderer(ctx):
            result = write_card(name, svg, status)
            summary.append((name, status, result, len(svg.encode("utf-8"))))
    for name, status, result, size in summary:
        log(f"  {name:34s} {status:12s} {result:8s} {size / 1024:7.1f} KB")
    if MISSING_GLYPHS:
        log("WARNING missing glyphs:", sorted(MISSING_GLYPHS))
    log(f"{len(summary)} cards in {time.time() - t0:.1f}s -> {CARDS_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
