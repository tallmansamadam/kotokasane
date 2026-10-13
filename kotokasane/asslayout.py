"""Furigana for ASS subtitles (burned-in exports, VLC, mpv).

ASS has no ruby, so each Japanese line is laid out here: words are measured with the real font,
lines wrapped and centred by us, and every reading is placed with its own \\pos above its kanji.
Sizes follow libass: an ASS font size is the font's full line height (OS/2 winAscent+winDescent),
not its em size, so measurements are made at size * unitsPerEm / (winAscent + winDescent).
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import nlp
from .config import cache_dir

FONT_DIRS = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
             Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts",
             Path("/usr/share/fonts"), Path.home() / ".fonts", Path("/Library/Fonts"),
             Path.home() / "Library" / "Fonts"]


@lru_cache(maxsize=1)
def _font_index() -> dict:
    """{family lower: {"regular": (path, index), "bold": (path, index)}} scanned once and cached."""
    cache = cache_dir() / "fonts.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text("utf-8"))
        except ValueError:
            pass
    from fontTools.ttLib import TTCollection, TTFont

    index: dict = {}
    for d in FONT_DIRS:
        if not d.is_dir():
            continue
        for f in d.rglob("*"):
            if f.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                continue
            try:
                fonts = TTCollection(str(f), lazy=True).fonts if f.suffix.lower() == ".ttc" else [TTFont(str(f), lazy=True)]
            except Exception:
                continue
            for i, font in enumerate(fonts):
                try:
                    name = font["name"]
                    fam = (name.getDebugName(16) or name.getDebugName(1) or "").lower()
                    sub = (name.getDebugName(17) or name.getDebugName(2) or "").lower()
                except Exception:
                    continue
                slot = "bold" if "bold" in sub and "semi" not in sub else ("regular" if sub in ("regular", "medium", "normal", "") else None)
                if fam and slot:
                    index.setdefault(fam, {}).setdefault(slot, [str(f), i])
    try:
        cache.write_text(json.dumps(index), "utf-8")
    except OSError:
        pass
    return index


@dataclass
class Measurer:
    path: str
    index: int
    scale: float  # em size per unit of ASS font size

    _font = None

    def width(self, text: str, size: float) -> float:
        if self._font is None:
            from PIL import ImageFont

            self._font = ImageFont.truetype(self.path, 1000, index=self.index)
        return self._font.getlength(text) / 1000 * size * self.scale


@lru_cache(maxsize=16)
def measurer(family: str, bold: bool) -> Measurer | None:
    fam = _font_index().get(family.lower())
    if not fam:
        return None
    path, idx = fam.get("bold" if bold else "regular") or fam.get("regular") or next(iter(fam.values()))
    from fontTools.ttLib import TTCollection, TTFont

    font = TTCollection(path, lazy=True).fonts[idx] if path.lower().endswith(".ttc") else TTFont(path, lazy=True)
    os2, em = font["OS/2"], font["head"].unitsPerEm
    height = os2.usWinAscent + os2.usWinDescent or (font["hhea"].ascent - font["hhea"].descent)
    return Measurer(path, idx, em / height)


def _esc(text: str) -> str:
    return text.replace("{", "｛").replace("}", "｝")


def layout_ruby_events(cues, style: str, mt_style: str, ruby_style: str, ruby_mt_style: str, family: str, size: int, bold: bool,
                       play_w: int, play_h: int, margin_v: int, margin_h: int, ruby_ratio: float = 0.5,
                       dictionary=None, fmt_time=None) -> list[tuple[int, int, str]]:
    """Dialogue events for Japanese cues with furigana. Returns (start, layer, line) tuples, or []
    when the font can't be measured (the caller then writes plain lines instead)."""
    m = measurer(family, bold)
    if m is None:
        return []
    ruby_size = round(size * ruby_ratio)
    row_h = size + ruby_size * 0.9
    max_w = play_w - 2 * margin_h
    events = []
    active: list[tuple[int, float]] = []  # (end, height) of blocks still on screen, to stack overlaps
    for c in sorted(cues, key=lambda c: c.start):
        rows = []
        for line in c.text.split("\n"):
            row, row_w = [], 0.0
            for w in nlp.words(line, dictionary):
                pieces = nlp.furigana(w.text, w.reading)
                ww = sum(m.width(p, size) for p, _ in pieces)
                if row and row_w + ww > max_w:
                    rows.append(row)
                    row, row_w = [], 0.0
                row.append((pieces, ww))
                row_w += ww
            if row:
                rows.append(row)
        active = [(e, h) for e, h in active if e > c.start]
        lift = sum(h for _, h in active)
        height = len(rows) * row_h
        active.append((c.end, height))
        st = mt_style if c.mt else style
        t0, t1 = fmt_time(c.start), fmt_time(c.end)
        bottom = play_h - margin_v - lift
        for k, row in enumerate(rows):  # top row first, so re-reading the file keeps line order
            y = bottom - (len(rows) - 1 - k) * row_h
            total = sum(ww for _, ww in row)
            x = (play_w - total) / 2
            text = "".join(p for pieces, _ in row for p, _ in pieces)
            events.append((c.start, 1, f"Dialogue: 1,{t0},{t1},{st},ds-row,0,0,0,,{{\\an1\\pos({x:.1f},{y:.1f})}}{_esc(text)}"))
            cx = x
            for pieces, _ in row:
                for p, ruby in pieces:
                    pw = m.width(p, size)
                    if ruby:
                        events.append((c.start, 2, f"Dialogue: 2,{t0},{t1},{ruby_mt_style if c.mt else ruby_style},,0,0,0,,"
                                                     f"{{\\an2\\pos({cx + pw / 2:.1f},{y - size * 0.98:.1f})}}{_esc(ruby)}"))
                    cx += pw
    return events
