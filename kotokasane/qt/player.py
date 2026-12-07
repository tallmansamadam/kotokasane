"""Qt study player: VLC video, an interactive subtitle panel, word cards, Scene Gate and the sidebar."""

from __future__ import annotations

import bisect
import os
import random
import re
import threading
import time as _time
import webbrowser
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
                               QScrollArea, QSizePolicy, QSlider, QTabWidget, QTextBrowser, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import align, grammar, media, neural, nlp, scenes, subs
from .. import dictionary as dictmod
from .. import kanji as kanjimod
from ..config import Settings
from ..pipeline import video_key
from ..study import IGNORED, KNOWN, LEARNING, NEW, Study
from ..subs import Cue, Track
from . import theme as T
from .theme import Fonts, font, icon_button, shadow

STATUS_COLORS = {NEW: T.TEAL, LEARNING: T.AMBER}

# "Parts" mode: every piece of a word coloured by what it does in the sentence
POS_COLORS = {"noun": "#5ec8f2", "proper": "#8fd0ff", "pronoun": "#7fb3ff", "verb": "#ff8a65", "i-adj": "#ffc95c",
              "na-adj": "#f5e27a", "adverb": "#c39bff", "particle": "#9aa3b5", "ending": "#ff7eb6",
              "adnominal": "#7ee0b0", "conjunction": "#b0e57c", "interjection": "#ffd3a1", "prefix": "#a6e3e9",
              "other": "#e6e8ee"}
POS_LEGEND = [("noun", "noun"), ("verb", "verb"), ("i-adj", "い-adjective"), ("na-adj", "な-adjective"),
              ("adverb", "adverb"), ("particle", "particle"), ("ending", "conjugation / auxiliary"),
              ("pronoun", "pronoun"), ("proper", "name")]


def pos_kind(t, head: bool = True) -> str:
    """Which POS_COLORS slot a token belongs to (`head`: first token of its word)."""
    pos, pos2 = t.pos, t.pos2
    if not head and pos in ("助動詞", "動詞", "形容詞", "助詞"):
        return "ending"  # させ, られ, なかっ, た, て attached to a verb
    return {"動詞": "verb", "形容詞": "i-adj", "副詞": "adverb", "助詞": "particle", "助動詞": "ending",
            "連体詞": "adnominal", "接続詞": "conjunction", "感動詞": "interjection", "接頭詞": "prefix",
            "記号": "other"}.get(pos) or ("na-adj" if pos2 == "形容動詞語幹" else "pronoun" if pos2 == "代名詞"
                                         else "proper" if pos2 == "固有名詞" else "noun" if pos == "名詞" else "other")


def fmt_ms(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


class Clock:
    """libvlc reports time in coarse steps; interpolate between reports for smooth, accurate time."""

    def __init__(self):
        import time

        self._t = time.perf_counter
        self.base_ms, self.base_at, self.last_reported, self.rate, self.playing = 0, self._t(), -1, 1.0, False

    def update(self, reported_ms: int, playing: bool, rate: float):
        now = self._t()
        self.rate = rate or 1.0
        if not playing:
            self.base_ms, self.base_at, self.playing, self.last_reported = max(0, reported_ms), now, False, reported_ms
            return
        if reported_ms != self.last_reported:
            est = self.now()
            if not self.playing or abs(reported_ms - est) > 250 or reported_ms > est:
                self.base_ms, self.base_at = reported_ms, now
            self.last_reported = reported_ms
        self.playing = True

    def now(self) -> int:
        return self.base_ms if not self.playing else int(self.base_ms + (self._t() - self.base_at) * 1000 * self.rate)

    def jump(self, ms: int):
        self.base_ms, self.base_at, self.last_reported = ms, self._t(), -1


# ------------------------------------------------------------------------- subtitle panel


class _AlignSignal(QObject):
    ready = Signal()  # from the alignment thread: pairs for a line on screen have arrived


_align_signal = None


def shared_aligner(view: "SubtitleView"):
    """The word-alignment model (None if not installed), repainting `view` when it has worked out a line."""
    global _align_signal
    a = neural.shared()
    if a is not None:
        if _align_signal is None:
            _align_signal = _AlignSignal()
            a.ready = _align_signal.ready.emit
        _align_signal.ready.connect(view.update)
    return a


class SubtitleView(QWidget):
    """Fixed-height panel: Japanese rows (with furigana) sit on a baseline just above the English rows."""

    hovered = Signal(object, object, QRectF)  # word, cue, global rect
    unhovered = Signal()
    clicked = Signal(object, object, QPointF)
    entered = Signal()

    PAD, GAP, JP_ROWS, EN_ROWS = 10, 8, 2, 2

    def __init__(self, player: "PlayerPage"):
        super().__init__()
        self.player = player
        self.setObjectName("subpanel")
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.size = float(player.settings.get("sub_size", 1.0) or 1.0)
        self._apply_size()
        self.tl: list[Cue] = []
        self.nl: list[Cue] = []
        self.boxes: list[tuple[QRectF, nlp.Word, Cue]] = []
        self.en_rect = QRectF()
        self.hover_word = None
        self.reveal = False

    # base sizes in px at 100 %; the user scales them with A-/A+ (Ctrl -/=, Ctrl+wheel)
    BASE = {"jp": 34, "ruby": 15, "en": 21}
    SIZES = (0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5, 1.7)

    def _apply_size(self):
        self._scaled_cache = {}
        self.f = self._scaled(1.0)
        self.setFixedHeight(int(self._height()))
        self.update()

    def set_size(self, size: float):
        self.size = size
        self._apply_size()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.player.text_size(1 if e.angleDelta().y() > 0 else -1)
            e.accept()
        else:
            super().wheelEvent(e)

    def _row_h(self, fs) -> float:
        return QFontMetricsF(fs["ruby"]).height() + QFontMetricsF(fs["jp"]).height() + 2

    def _scaled(self, scale: float) -> dict:
        """Fonts at `scale` times the user's chosen size (scale < 1 only when a crowded line must shrink)."""
        if scale not in self._scaled_cache:
            k = scale * self.size
            self._scaled_cache[scale] = {
                "jp": font(Fonts.jp, max(12, round(self.BASE["jp"] * k)), QFont.Weight.Bold),
                "ruby": font(Fonts.jp, max(8, round(self.BASE["ruby"] * k)), QFont.Weight.Medium),
                "en": font(Fonts.ui, max(11, round(self.BASE["en"] * k)))}
        return self._scaled_cache[scale]

    def _height(self) -> float:
        return self.PAD * 2 + self.JP_ROWS * self._row_h(self.f) + self.GAP + \
            self.EN_ROWS * (QFontMetricsF(self.f["en"]).height() + 3)

    def show_lines(self, tl, nl):
        self.tl, self.nl = tl, nl
        self.hover_word = None
        self.update()

    # ---------------------------------------------------------------- layout helpers

    def _pieces(self, w) -> list[tuple[str, str | None, str | None]]:
        """(text, ruby, colour override) pieces of a word: per token in Parts mode (stem / endings coloured
        separately), else per kanji run."""
        furi = self.player.opt("furigana")
        joined = "".join(nlp.kata_to_hira(t.reading) for t in w.tokens)
        if self.player.opt("pos_colors") and w.tokens and joined != nlp.kata_to_hira(w.reading):
            # a compound with its own reading (一匹 いっぴき): ruby from the whole word, one colour
            color = POS_COLORS[pos_kind(w.tokens[0])]
            return [(piece, ruby, color) for piece, ruby in (nlp.furigana(w.text, w.reading) if furi else [(w.text, None)])]
        if self.player.opt("pos_colors") and w.tokens:
            out = []
            for k, t in enumerate(w.tokens):
                color = POS_COLORS[pos_kind(t, k == 0)]
                for piece, ruby in (nlp.furigana(t.surface, t.reading) if furi else [(t.surface, None)]):
                    out.append((piece, ruby, color))
            return out
        return [(piece, ruby, None) for piece, ruby in (nlp.furigana(w.text, w.reading) if furi else [(w.text, None)])]

    def _word_w(self, w, fs) -> float:
        mj, mr = QFontMetricsF(fs["jp"]), QFontMetricsF(fs["ruby"])
        return sum(max(mj.horizontalAdvance(p), mr.horizontalAdvance(r) if r else 0) for p, r, _ in self._pieces(w))

    def _rows(self, fs, width):
        rows = []
        for cue in self.tl:
            for line in cue.text.split("\n"):
                row, rw = [], 0.0
                for w in self.player.analyze(line):
                    ww = self._word_w(w, fs)
                    if row and rw + ww > width - 48:
                        rows.append((cue, row))
                        row, rw = [], 0.0
                    row.append((w, ww))
                    rw += ww
                if row:
                    rows.append((cue, row))
        return rows

    # ----------------------------------------------------------------------- painting

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        g = QLinearGradient(0, 0, 0, self.height())
        g.setColorAt(0, QColor("#0d0f14"))
        g.setColorAt(1, QColor("#14171e"))
        p.fillRect(self.rect(), g)
        self.boxes = []
        width = self.width()
        pl = self.player
        gate_colors = pl.vocab_colors()
        native = " ".join(c.text.replace("\n", " ") for c in self.nl)
        word_colors, en_spans = {}, []
        words = [w for cue in self.tl for line in cue.text.split("\n") for w in pl.analyze(line)]
        parts = pl.opt("pos_colors")
        self.en_hover = []  # English spans of the hovered Japanese word
        if (pl.opt("match") or parts) and native and words:
            for pr in self._pairs(words, native, gate_colors):
                w = words[pr.jp_index]
                # Parts mode: the English takes the colour its Japanese word is drawn in
                color = POS_COLORS[pos_kind(w.tokens[0])] if parts and w.tokens else pr.color
                word_colors[id(w)] = color
                en_spans += [(a, b, color) for a, b in pr.en_spans]
                if w is self.hover_word:
                    self.en_hover = list(pr.en_spans)
        self.en_spans = en_spans
        for w in words:
            if w.lemma in gate_colors:
                word_colors[id(w)] = gate_colors[w.lemma]

        mode = pl.opt("native_mode")
        show_en = bool(self.nl) and mode != "hide"
        en_text_shown = show_en and (mode == "show" or self.reveal)
        H = self.height()
        jp_top = self.PAD
        jp_bottom = jp_top + self.JP_ROWS * self._row_h(self.f)
        en_top = jp_bottom + self.GAP

        # Usual case: everything fits the standard slots, so lines always appear in the same place.
        fs = self.f
        rows = self._rows(fs, width)
        en_font = self.f["en"]
        en_rows = self._en_rows(native, width, en_font) if en_text_shown else []
        row_h = self._row_h(fs)
        en_lh = QFontMetricsF(en_font).height() + 3
        if len(rows) <= self.JP_ROWS and len(en_rows) <= self.EN_ROWS:
            jp_y = jp_bottom - len(rows) * row_h
            en_y = en_top
        else:
            # Too much for the slots (two speakers at once, a long line): shrink until it all fits.
            for scale in (0.92, 0.85, 0.78, 0.72, 0.66, 0.6, 0.55, 0.5):
                fs = self._scaled(scale)
                rows = self._rows(fs, width)
                en_font = fs["en"]
                en_rows = self._en_rows(native, width, en_font) if en_text_shown else []
                row_h = self._row_h(fs)
                en_lh = QFontMetricsF(en_font).height() + 3
                en_block = (len(en_rows) if en_text_shown else (1 if show_en else 0)) * en_lh
                total = len(rows) * row_h + (self.GAP if show_en else 0) + en_block
                if total <= H - 2 * self.PAD:
                    break
            jp_y = (H - total) / 2
            en_y = jp_y + len(rows) * row_h + self.GAP
        mj, mr = QFontMetricsF(fs["jp"]), QFontMetricsF(fs["ruby"])
        ruby_h = mr.height()
        y = jp_y
        for cue, row in rows:
            x = (width - sum(ww for _, ww in row)) / 2
            badge = "MT" if cue.mt else ("ASR" if cue.style == "ASR" else "")
            if badge:
                self._badge(p, x - 8, y + ruby_h + mj.height() / 2, badge)
            for w, ww in row:
                self._word(p, w, cue, x, y, ruby_h, mj, mr, fs, word_colors.get(id(w)), w.lemma in gate_colors)
                x += ww
            y += row_h

        self.en_rect = QRectF(0, en_y - 2, width, H - en_y)
        if show_en:
            if en_text_shown:
                fg = QColor(T.MT if any(c.mt for c in self.nl) else "#d9dce4")
                self._english(p, native, en_spans, en_y, width, en_font, fg)
            else:
                m = QFontMetricsF(self.f["en"])
                w = min(width - 80, m.horizontalAdvance(native) + 24)
                r = QRectF((width - w) / 2, en_y, w, m.height() + 6)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(T.RAISED))
                p.drawRoundedRect(r, 8, 8)
                p.setPen(QColor(T.FAINT))
                p.setFont(font(Fonts.ui, 12))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, "English: hover here or press E")
        p.end()

    def _pairs(self, words, native, gate_colors):
        """Japanese-English word pairs: by meaning when the alignment model has the line, else by dictionary."""
        aligner = getattr(self.player, "aligner", None)
        if aligner is not None:
            found = aligner.get([line for cue in self.tl for line in cue.text.split("\n")], native)
            if found is not None:
                return [replace(p, color=gate_colors.get(words[p.jp_index].lemma, p.color)) for p in found]
        return align.align(words, native, dictmod.shared(), reserved=gate_colors)

    def _badge(self, p, right, cy, text):
        f = font(Fonts.ui, 10, QFont.Weight.Bold)
        w = QFontMetricsF(f).horizontalAdvance(text) + 10
        r = QRectF(right - w, cy - 9, w, 18)
        c = QColor(T.MT if text == "MT" else T.ASR)
        p.setPen(QPen(c, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 9, 9)
        p.setFont(f)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def _word(self, p, w, cue, x, y, ruby_h, mj, mr, fs, color, strong):
        status = self.player.statuses.get(w.lemma, NEW)
        x0 = x
        hovered = self.hover_word is w
        line_h = mj.height()
        total = self._word_w(w, fs)
        if hovered and w.is_content:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 26))
            p.drawRoundedRect(QRectF(x0 - 3, y, total + 6, ruby_h + line_h + 2), 6, 6)
        for piece, ruby, part_color in self._pieces(w):
            pc = part_color or color
            fg = QColor(pc) if pc else QColor("#f4f5f8")
            pw = max(mj.horizontalAdvance(piece), mr.horizontalAdvance(ruby) if ruby else 0)
            if ruby:
                p.setFont(fs["ruby"])
                p.setPen(QColor(pc) if pc else QColor("#c7cbd6"))
                p.drawText(QRectF(x, y, pw, ruby_h), Qt.AlignmentFlag.AlignCenter, ruby)
            p.setFont(fs["jp"])
            # soft outline for legibility, then the glyphs
            path = QPainterPath()
            tx = x + (pw - mj.horizontalAdvance(piece)) / 2
            path.addText(QPointF(tx, y + ruby_h + mj.ascent()), fs["jp"], piece)
            p.setPen(QPen(QColor(0, 0, 0, 170), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            p.drawPath(path)
            x += pw
        if w.is_content:
            base = y + ruby_h + line_h - 1
            if self.player.opt("pos_colors") and not strong:
                pass  # the colours already say it; keep the line clean
            elif color:
                p.setPen(QPen(QColor(color), 3 if strong else 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(x0 + 1, base), QPointF(x - 1, base))
            elif status in STATUS_COLORS:
                pen = QPen(QColor(T.FAINT if self.player.opt("match") else STATUS_COLORS[status]), 1.4)
                if status == NEW:
                    pen.setStyle(Qt.PenStyle.DotLine)
                p.setPen(pen)
                p.drawLine(QPointF(x0 + 2, base), QPointF(x - 2, base))
            self.boxes.append((QRectF(x0, y, x - x0, ruby_h + line_h + 2), w, cue))

    def _en_rows(self, text, width, fnt):
        m = QFontMetricsF(fnt)
        space = m.horizontalAdvance(" ")
        rows, row, rw = [], [], 0.0
        import re

        for mt in re.finditer(r"\S+", text):
            ww = m.horizontalAdvance(mt.group(0))
            if row and rw + space + ww > width - 60:
                rows.append((row, rw))
                row, rw = [], 0.0
            rw += (space if row else 0) + ww
            row.append((mt, ww))
        if row:
            rows.append((row, rw))
        return rows

    def _english(self, p, text, spans, y, width, fnt, fg):
        m = QFontMetricsF(fnt)
        space = m.horizontalAdvance(" ")
        p.setFont(fnt)
        for row, rw in self._en_rows(text, width, fnt):
            x = (width - rw) / 2
            for mt, ww in row:
                color = next((c for a, b, c in spans if a < mt.end() and mt.start() < b), None)
                if any(a < mt.end() and mt.start() < b for a, b in self.en_hover):
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(255, 255, 255, 40))
                    p.drawRoundedRect(QRectF(x - 3, y - 1, ww + 6, m.height() + 3), 5, 5)
                p.setPen(QColor(color) if color else fg)
                p.drawText(QPointF(x, y + m.ascent()), mt.group(0))
                if color:
                    p.setPen(QPen(QColor(color), 1.2))
                    p.drawLine(QPointF(x, y + m.height()), QPointF(x + ww, y + m.height()))
                x += ww + space
            y += m.height() + 3

    # -------------------------------------------------------------------------- mouse

    def _hit(self, pos):
        for r, w, cue in self.boxes:
            if r.contains(pos):
                return r, w, cue
        return None

    def mouseMoveEvent(self, e):
        hit = self._hit(e.position())
        if self.player.opt("native_mode") == "hover":
            reveal = self.en_rect.contains(e.position())
            if reveal != self.reveal:
                self.reveal = reveal
                self.update()
        if hit is None:
            if self.hover_word is not None:
                self.hover_word = None
                self.update()
                self.unhovered.emit()
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        r, w, cue = hit
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if w is not self.hover_word:
            self.hover_word = w
            self.update()
            top_left = self.mapToGlobal(r.topLeft().toPoint())
            self.hovered.emit(w, cue, QRectF(top_left.x(), top_left.y(), r.width(), r.height()))

    def mousePressEvent(self, e):
        hit = self._hit(e.position())
        if hit:
            self.clicked.emit(hit[1], hit[2], e.globalPosition())

    def enterEvent(self, e):
        self.entered.emit()

    def leaveEvent(self, e):
        if self.hover_word is not None:
            self.hover_word = None
            self.update()
            self.unhovered.emit()
        if self.reveal:
            self.reveal = False
            self.update()


# ------------------------------------------------------------------------------ word card


class StrokeView(QWidget):
    """A kanji's strokes drawn one by one, numbered, on a paper square. Waits (faint outline only) until
    play(); emits finished when the last stroke is down. See chain_strokes for several in turn."""

    finished = Signal()

    def __init__(self, paths: list[str], literal: str, size: int = 92):
        super().__init__()
        self.setFixedSize(size, size)
        self.literal = literal
        s = (size - 8) / 109
        self.strokes = [[QPointF(4 + x * s, 4 + y * s) for x, y in kanjimod.path_points(d)] for d in paths]
        self.started = False
        self.stroke, self.point = 0, 1
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

    def play(self):
        self.started = True
        self.stroke, self.point = 0, 1
        self.timer.start(14)
        self.update()

    def reset(self):
        self.timer.stop()
        self.started = False
        self.update()

    def _tick(self):
        if self.stroke >= len(self.strokes):
            self.timer.stop()
            self.finished.emit()
            return
        pts = self.strokes[self.stroke]
        self.point += 1
        if self.point >= len(pts):
            self.stroke += 1
            self.point = 1
            self.timer.setInterval(150)
        else:
            self.timer.setInterval(14)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#fbfaf6"))
        p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        p.setPen(QPen(QColor("#ece9e0"), 1, Qt.PenStyle.DashLine))
        c = self.width() / 2
        p.drawLine(QPointF(c, 4), QPointF(c, self.height() - 4))
        p.drawLine(QPointF(4, c), QPointF(self.width() - 4, c))
        if not self.strokes:
            p.setPen(QColor("#222"))
            p.setFont(font(Fonts.jp, 58))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.literal)
            return
        ghost = QPen(QColor("#e4e1d8"), 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        ink = QPen(QColor("#1d1f24"), 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        for pts in self.strokes:
            p.setPen(ghost)
            p.drawPolyline(pts)
        if not self.started:
            return
        for k, pts in enumerate(self.strokes[: self.stroke + 1]):
            upto = pts if k < self.stroke else pts[: self.point]
            if len(upto) > 1:
                p.setPen(ink if k < self.stroke else QPen(QColor(T.DANGER), 4.2, Qt.PenStyle.SolidLine,
                                                         Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPolyline(upto)
        p.setFont(font(Fonts.ui, 9, QFont.Weight.Bold))
        p.setPen(QColor("#c0392b"))
        for k, pts in enumerate(self.strokes[: self.stroke + 1]):
            if pts:
                p.drawText(pts[0] + QPointF(-6, -2), str(k + 1))


def chain_strokes(views: list[StrokeView], pause_ms: int = 1400):
    """Draw the kanji one after another (never two at once), pause, then start over from the first."""
    views = [v for v in views if v.strokes]
    if not views:
        return
    for a, b in zip(views, views[1:]):
        a.finished.connect(b.play)

    def again():
        for v in views:
            v.reset()
        views[0].play()

    # the context object means the timer is dropped if the card has been closed meanwhile
    views[-1].finished.connect(lambda: QTimer.singleShot(pause_ms, views[-1], again))
    views[0].play()


def word_entries(w: nlp.Word, limit: int):
    """(dictionary, entries, whole_phrase) explaining a highlighted word as written."""
    d = dictmod.shared()
    if d is None:
        return None, [], False
    entries, whole = d.for_word(w.text, w.reading, w.lemma, w.lemma_reading, w.pos, limit, len(w.tokens))
    return d, entries, whole


def word_head(w: nlp.Word, e0, whole: bool, px: int) -> list[QLabel]:
    """The highlighted text exactly as on screen with its reading, then the dictionary form it comes from."""
    reading = w.reading if w.reading and w.reading != nlp.kata_to_hira(w.text) else ""
    pos = "set phrase" if whole else (", ".join(e0.senses[0]["pos"][:2]) if e0 and e0.senses and e0.senses[0]["pos"] else "")
    head = QLabel(f"<span style='font-family:\"{Fonts.jp}\"; font-size:{px}px; font-weight:700'>{_esc(w.text)}</span>"
                  + (f"&nbsp;&nbsp;<span style='color:{T.MUTED}; font-size:15px'>{reading}</span>" if reading else "")
                  + (f"&nbsp;&nbsp;<span style='color:{T.FAINT}; font-size:11px'>{pos}</span>" if pos else ""))
    head.setWordWrap(True)
    out = [head]
    if not whole and w.text != w.lemma:
        base, alt = w.lemma, (e0.headword if e0 and e0.headword != w.lemma else "")
        shown = f"{base}（{alt}）" if alt and nlp.kata_to_hira(e0.reading) == nlp.kata_to_hira(w.lemma_reading)             else (f"{base} → {alt}" if alt else base)
        rd = e0.reading if e0 else w.lemma_reading
        lab = QLabel(f"<span style='color:{T.FAINT}; font-size:12px'>dictionary form</span>&nbsp;&nbsp;"
                     f"<span style='font-family:\"{Fonts.jp}\"; font-size:16px; font-weight:600'>{_esc(shown)}</span>"
                     + (f"&nbsp;&nbsp;<span style='color:{T.MUTED}; font-size:13px'>{rd}</span>" if rd and rd != base else ""))
        out.append(lab)
    return out


class SpeakLabel(QLabel):
    """A label that says `speech` aloud when the pointer rests on it (the pronunciation of a part)."""

    def __init__(self, text: str, speech: str):
        super().__init__(text)
        self.speech = speech
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        if speech:
            self.setToolTip(f"🔊 {speech}")

    def enterEvent(self, e):
        if self.speech:
            from .. import tts

            tts.speaker().say(self.speech)
        super().enterEvent(e)


class StudyLine(QWidget):
    """One Japanese sentence (+ English) drawn like the player's subtitles - furigana, Parts colours, hover
    cards with readings and pronunciation - for use outside the player (Review, Read & Listen)."""

    def __init__(self, settings, study, highlight: dict[str, str] | None = None, **opts):
        super().__init__()
        self.settings, self.study = settings, study
        self.statuses = study.statuses() if study else {}
        self.opts = {"furigana": True, "match": False, "pos_colors": True, "native_mode": "hide", **opts}
        self.highlight = highlight or {}
        self.card = None
        self._words: dict[str, list] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.view = SubtitleView(self)
        self.aligner = shared_aligner(self.view)
        lay.addWidget(self.view)
        self.view.hovered.connect(self._hover)

    # the bits of PlayerPage that SubtitleView and WordCard use
    def opt(self, key):
        return self.opts.get(key, self.settings.get(key))

    def analyze(self, text):
        if text not in self._words:
            self._words[text] = nlp.words(text, dictmod.shared())
        return self._words[text]

    def vocab_colors(self):
        return self.highlight

    def text_size(self, step):
        pass

    def set_line(self, jp: str, en: str = ""):
        self.view.show_lines([Cue(0, 1, jp)], [Cue(0, 1, en)] if en else [])

    def show_native(self, on: bool):
        self.opts["native_mode"] = "show" if on else "hide"
        self.view.update()

    def _hover(self, w, cue, rect):
        if _alive(self.card):
            self.card.close_card()
        self.card = WordCard(self, w, cue, rect)
        self.card.show()
        if self.opt("speak_on_hover"):
            from .. import tts

            tts.speaker().say(w.reading or w.text)


def pos_legend() -> QWidget:
    """A row of coloured labels explaining the Parts colours."""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(12)
    row.addStretch()
    for key, label in POS_LEGEND:
        lab = QLabel(f"<span style='color:{POS_COLORS[key]}'>■</span> <span style='color:{T.MUTED}'>{label}</span>")
        lab.setStyleSheet("font-size:11px")
        row.addWidget(lab)
    row.addStretch()
    return box


REG_COLORS = {"common": T.ACCENT, "polite": T.TEAL, "honorific": "#c39bff", "humble": "#7fb3ff", "formal": "#aab3c5",
              "casual": T.AMBER, "slang": "#ff7eb6", "rough": T.DANGER, "dialect": "#7ee0b0", "neutral": T.MUTED}


def register_row(w: nlp.Word, entries) -> QWidget | None:
    """Small coloured badges: how common the word is and its tone (polite, casual, rough, Kansai...)."""
    badges = grammar.register(w, entries)
    if not badges:
        return None
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 2, 0, 2)
    row.setSpacing(6)
    for label, tip, kind in badges:
        c = REG_COLORS.get(kind, T.MUTED)
        lab = QLabel(label)
        lab.setToolTip(tip)
        lab.setStyleSheet(f"color:{c}; border:1px solid {c}; border-radius:8px; padding:1px 7px; font-size:11px")
        row.addWidget(lab)
    row.addStretch()
    return box


def kanji_in_word(w: nlp.Word) -> dict[str, tuple[str, str]]:
    return kanjimod.readings_in(w.text, w.reading)


def breakdown_grid(w: nlp.Word, d) -> QGridLayout | None:
    """The highlighted word split into its pieces (食べ + させ + られ + た), each explained; None if it's one piece."""
    parts = grammar.breakdown(w, d)
    if not (len(parts) > 1 or (parts and w.text != w.lemma)):
        return None
    grid = QGridLayout()
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(2)
    readings = [t.reading for t in w.tokens] if len(w.tokens) == len(parts) else [""] * len(parts)
    for r, ((piece, desc), rd) in enumerate(zip(parts, readings)):
        a = SpeakLabel(piece + (f"<br><span style='font-size:10px; color:{T.FAINT}'>{rd}</span>"
                                if rd and rd != nlp.kata_to_hira(piece) else ""), rd or piece)
        a.setFont(font(Fonts.jp, 15, QFont.Weight.Bold))
        detail = ""
        if 0 < r < len(w.tokens) and len(w.tokens) == len(parts):
            g = grammar.ending_gloss(w.tokens[r])
            detail = grammar.FORM_DETAILS.get(g[0], "") if g else ""
        b = QLabel(desc + (f"<br><span style='color:{T.FAINT}; font-size:11px'>{detail}</span>" if detail else ""))
        b.setWordWrap(True)
        b.setStyleSheet(f"color:{T.MUTED}; font-size:12px")
        grid.addWidget(a, r, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(b, r, 1)
    grid.setColumnStretch(1, 1)
    return grid


class WordCard(QWidget):
    def __init__(self, player: "PlayerPage", w: nlp.Word, cue: Cue, word_rect: QRectF):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.player, self.word, self.word_rect = player, w, word_rect
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        frame = QFrame()
        frame.setObjectName("wordcard")
        frame.setFixedWidth(440)
        shadow(frame, 30, 170, 8)
        outer.addWidget(frame)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(6)
        d, entries, whole = word_entries(w, 2)
        e0 = entries[0] if entries else None
        for widget in word_head(w, e0, whole, 28):
            lay.addWidget(widget)
        reg = register_row(w, entries)
        if reg:
            lay.addWidget(reg)
        if e0:
            for i, s in enumerate(e0.senses[:3], 1):
                lab = QLabel(f"<span style='color:{T.FAINT}'>{i}.</span> " + "; ".join(s["gloss"][:4]))
                lab.setWordWrap(True)
                lay.addWidget(lab)
        else:
            lay.addWidget(self._dim("(no dictionary entry)" if d else "Dictionary not installed (Settings)"))
        built = breakdown_grid(w, d)
        if built is not None:
            lay.addWidget(self._section("How it's built"))
            lay.addLayout(built)
        chars = list(dict.fromkeys(ch for ch in w.text if nlp.KANJI.match(ch)))[:4]  # the kanji you're looking at
        if chars:
            lay.addWidget(self._section("Kanji"))
            kdb = kanjimod.shared()
            stroke_views = []
            here = kanji_in_word(w)
            if len(here) > 1:  # compound: how the word's reading splits over its kanji
                parts = "  ·  ".join(f"<b style='font-size:18px'>{ch}</b> {here[ch][0]}" for ch in chars if ch in here)
                lay.addWidget(SpeakLabel(f"<span style='font-family:\"{Fonts.jp}\"'>{parts}</span>", w.reading))
            for ch in chars:
                k = kdb.get(ch) if kdb else None
                row = QHBoxLayout()
                row.setSpacing(12)
                sv = StrokeView(k.paths if k else [], ch)
                stroke_views.append(sv)
                row.addWidget(sv, 0, Qt.AlignmentFlag.AlignTop)
                info = QVBoxLayout()
                info.setSpacing(1)
                if k is None:
                    info.addWidget(self._dim("Kanji details and stroke order: Settings → Download kanji data"))
                else:
                    m = QLabel(", ".join(k.meanings[:5]))
                    m.setWordWrap(True)
                    m.setStyleSheet("font-weight:600")
                    info.addWidget(m)
                    if ch in here:  # its pronunciation in this word; hover to hear it
                        r, kind = here[ch]
                        info.addWidget(SpeakLabel(
                            f"<span style='color:{T.ACCENT}'>here</span>&nbsp;&nbsp;<span style='font-family:\"{Fonts.jp}\";"
                            f" font-size:15px; font-weight:700'>{r}</span>"
                            + (f"&nbsp;&nbsp;<span style='color:{T.FAINT}'>{'on (Chinese-derived)' if kind == 'on' else 'kun (native)'}</span>"
                               if kind else ""), r))
                    if k.on:
                        info.addWidget(self._reading("On", "、".join(k.on[:4])))
                    if k.kun:
                        info.addWidget(self._reading("Kun", "、".join(k.kun[:4])))
                    meta = [f"{k.strokes} strokes"]
                    if k.grade:
                        meta.append(f"grade {k.grade}" if k.grade <= 6 else "secondary school" if k.grade == 8 else "jinmeiyō")
                    if k.jlpt:
                        meta.append(f"old JLPT {k.jlpt}")
                    if k.freq:
                        meta.append(f"#{k.freq} most common")
                    info.addWidget(self._dim(" · ".join(meta)))
                info.addStretch()
                row.addLayout(info, 1)
                lay.addLayout(row)
            chain_strokes(stroke_views)  # one kanji at a time
        foot =self._dim("click the word for status and flashcards")
        foot.setAlignment(Qt.AlignmentFlag.AlignRight)
        lay.addWidget(foot)
        self.adjustSize()
        self._place()
        self._away = 0
        self.poll = QTimer(self)
        self.poll.timeout.connect(self._watch)
        self.poll.start(150)

    def _section(self, text):
        lab = QLabel(text.upper())
        lab.setStyleSheet(f"color:{T.ACCENT}; font-size:11px; font-weight:700; letter-spacing:1px; margin-top:6px")
        return lab

    def _dim(self, text):
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setStyleSheet(f"color:{T.FAINT}; font-size:11px")
        return lab

    def _reading(self, label, value):
        lab = QLabel(f"<span style='color:{T.FAINT}'>{label}</span>&nbsp;&nbsp;"
                     f"<span style='font-family:\"{Fonts.jp}\"'>{value}</span>")
        return lab

    def _place(self):
        r = self.word_rect
        screen = self.screen().availableGeometry() if self.screen() else None
        x = int(r.left() - 14)
        y = int(r.top() - self.height() + 6)
        if screen is not None:
            if y < screen.top():
                y = int(r.bottom() - 6)
            x = max(screen.left(), min(x, screen.right() - self.width()))
        self.move(x, y)

    def _watch(self):
        pos = QCursor.pos()
        on_card = self.geometry().adjusted(14, 14, -14, -14).contains(pos)
        r = self.word_rect.adjusted(-2, -6, 2, 6)
        on_word = r.contains(QPointF(pos))
        self._away = 0 if (on_card or on_word) else self._away + 1
        if self._away >= 2:
            self.close_card()

    def over(self) -> bool:
        return self.isVisible() and self.geometry().contains(QCursor.pos())

    def close_card(self):
        self.poll.stop()
        if self.player.card is self:
            self.player.card = None
        self.close()
        self.deleteLater()


class LookupPopup(QWidget):
    def __init__(self, player: "PlayerPage", w: nlp.Word, cue: Cue, gpos: QPointF):
        super().__init__(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.player = player
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        frame = QFrame()
        frame.setObjectName("popup")
        frame.setFixedWidth(400)
        shadow(frame)
        outer.addWidget(frame)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(16, 14, 16, 14)
        d, entries, whole = word_entries(w, 3)
        reading = entries[0].reading if entries else w.lemma_reading
        for widget in word_head(w, entries[0] if entries else None, whole, 26):
            lay.addWidget(widget)
        reg = register_row(w, entries)
        if reg:
            lay.addWidget(reg)
        for e in entries:
            if len(entries) > 1 and e is entries[1]:
                other = QLabel("OTHER POSSIBLE WORDS")
                other.setStyleSheet(f"color:{T.FAINT}; font-size:10px; font-weight:700; letter-spacing:1px; margin-top:8px")
                lay.addWidget(other)
            if e is not entries[0]:
                lay.addWidget(QLabel(f"<b>{e.headword}</b> <span style='color:{T.MUTED}'>{e.reading}</span>"))
            for i, s in enumerate(e.senses[:4], 1):
                lab = QLabel(f"<span style='color:{T.FAINT}'>{i}.</span> " + "; ".join(s["gloss"][:4]))
                lab.setWordWrap(True)
                lay.addWidget(lab)
        built = breakdown_grid(w, d)
        if built is not None:
            sec = QLabel("HOW IT'S BUILT")
            sec.setStyleSheet(f"color:{T.ACCENT}; font-size:11px; font-weight:700; letter-spacing:1px; margin-top:6px")
            lay.addWidget(sec)
            lay.addLayout(built)
        status = player.statuses.get(w.lemma, NEW)
        meaning = entries[0].short(3) if entries else ""
        headword = entries[0].headword if whole and entries else w.lemma  # a set phrase is carded whole
        row = QHBoxLayout()
        self.status_btns = {}
        for label, st in (("Known", KNOWN), ("Learning", LEARNING), ("Ignore", IGNORED)):
            b = QPushButton(("✓ " if status == st else "") + label)
            if st == LEARNING:
                b.setProperty("class", "primary")
                b.setToolTip("Marks the word and adds its sentence card and kanji cards in one go")
                b.clicked.connect(lambda: self._mark(w.lemma, LEARNING, player.learn(w, headword, reading, meaning, cue)))
            else:
                b.clicked.connect(lambda _=False, st=st: self._mark(w.lemma, st))  # stays open: keep exploring the word
            self.status_btns[st] = (b, label)
            row.addWidget(b)
        add = QPushButton("＋ Card")
        add.setEnabled(not (cue.mt and not player.settings["mine_from_mt"]))
        self.msg = QLabel("")
        self.msg.setStyleSheet(f"color:{T.TEAL}; font-size:12px")
        self.msg.setWordWrap(True)
        add.clicked.connect(lambda: self.msg.setText(player.add_card(headword, reading, meaning, cue)))
        add.setToolTip("Sentence card for this line (words from the same line share one card)")
        row.addWidget(add)
        lay.addLayout(row)
        more = QHBoxLayout()
        kanji = [ch for ch in dict.fromkeys(w.text) if nlp.KANJI.match(ch)]
        if kanji:
            kb = QPushButton(f"＋ Kanji card{'s' if len(kanji) > 1 else ''} ({' '.join(kanji)})")
            kb.setToolTip("A card for each kanji: meaning, readings, stroke order and your words that use it")
            kb.clicked.connect(lambda: self.msg.setText(player.add_kanji_cards(w)))
            more.addWidget(kb)
        if grammar.form_details(w):
            fb = QPushButton("＋ Form card")
            fb.setToolTip("A card for this conjugated form: what each ending does, with this sentence")
            fb.clicked.connect(lambda: self.msg.setText(player.add_form_card(w, cue)))
            more.addWidget(fb)
        more.addStretch()
        lay.addLayout(more)
        jisho = QPushButton("Open in jisho.org")
        jisho.setProperty("class", "ghost")
        jisho.clicked.connect(lambda: webbrowser.open(f"https://jisho.org/search/{w.text}"))
        lay.addWidget(jisho, 0, Qt.AlignmentFlag.AlignRight)
        lay.addWidget(self.msg)
        if cue.mt:
            lay.addWidget(QLabel(f"<span style='color:{T.DANGER}; font-size:11px'>This line is machine translated.</span>"))
        close = QToolButton(frame)
        close.setText("✕")
        close.setToolTip("Close (Esc, or click outside)")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(f"QToolButton {{ border:none; color:{T.FAINT}; font-size:14px; }} QToolButton:hover {{ color:{T.TEXT}; }}")
        close.clicked.connect(self.close)
        close.move(frame.width() - 30, 8)
        self._player = player
        self.adjustSize()
        self.move(int(gpos.x() - 30), int(gpos.y() - self.height() - 6))


# ------------------------------------------------------------------------------- the gate


def _popup_mark(self, lemma, status, done=""):
    if not done:
        self._player.set_status(lemma, status)
    for st, (b, label) in self.status_btns.items():
        b.setText(("✓ " if st == status else "") + label)
    self.msg.setText(done or {KNOWN: "Marked as known", IGNORED: "Ignored"}[status])
    self.adjustSize()  # the message may need a second line


LookupPopup._mark = _popup_mark


class GateDialog(QDialog):
    def __init__(self, player: "PlayerPage", scene: scenes.Scene, items: list[scenes.VocabItem]):
        super().__init__(player.window())
        self.player, self.scene, self.items = player, scene, items
        self.known: list[str] = []
        self.setWindowTitle(f"Scene {scene.index + 1}")
        self.setModal(True)
        self.resize(780, 600)
        self.setStyleSheet(f"QDialog {{ background: {T.BG}; }}")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(22, 18, 22, 18)
        self.body = QWidget()
        self.lay.addWidget(self.body, 1)
        self.show_intro()

    def _clear(self):
        self.body.deleteLater()
        self.body = QWidget()
        self.lay.insertWidget(0, self.body, 1)
        return QVBoxLayout(self.body)

    def _example(self, v, size=17):
        text = v.example.text.replace("\n", " ")
        target = v.surface if v.surface in text else v.lemma
        html = text.replace(target, f"<span style='color:{v.color}; text-decoration: underline'>{target}</span>", 1)
        lab = QLabel(html)
        lab.setWordWrap(True)
        lab.setStyleSheet(f"background:{T.SUB_BG}; border-radius:8px; padding:10px 12px; "
                          f"font-family:'{Fonts.jp}'; font-size:{size}px")
        return lab

    def show_intro(self):
        lay = self._clear()
        title = QLabel(f"Scene {self.scene.index + 1} — {len(self.items)} new words")
        title.setObjectName("h1")
        lay.addWidget(title)
        sub = QLabel("Learn them, then a quick quiz unlocks the scene. Each keeps its colour in the subtitles.")
        sub.setObjectName("muted")
        lay.addWidget(sub)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setSpacing(10)
        for v in self.items:
            card = QFrame()
            card.setObjectName("card")
            card.setStyleSheet(f"#card {{ border-left: 4px solid {v.color}; }}")
            cl = QVBoxLayout(card)
            top = QHBoxLayout()
            top.addWidget(QLabel(f"<span style='font-family:\"{Fonts.jp}\"; font-size:26px; font-weight:700; color:{v.color}'>"
                                 f"{v.lemma}</span>&nbsp;&nbsp;<span style='color:{T.MUTED}; font-size:15px'>{v.reading}</span>"))
            m = QLabel(v.meaning)
            m.setWordWrap(True)
            top.addWidget(m, 1)
            known = QPushButton("I know this")
            known.setProperty("class", "ghost")
            known.clicked.connect(lambda _=False, v=v, c=card: (self.known.append(v.lemma),
                                                                 self.items.remove(v), c.deleteLater()))
            top.addWidget(known)
            cl.addLayout(top)
            cl.addWidget(self._example(v, 15))
            en = self.player.native_for(v.example).replace("\n", " ")
            if en:
                e = QLabel(en)
                e.setObjectName("faint")
                e.setWordWrap(True)
                cl.addWidget(e)
            il.addWidget(card)
        il.addStretch()
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)
        row = QHBoxLayout()
        skip = QPushButton("Watch without the gate")
        skip.setProperty("class", "ghost")
        skip.clicked.connect(self.skip)
        row.addWidget(skip)
        row.addStretch()
        go = QPushButton("Start quiz")
        go.setProperty("class", "primary")
        go.setDefault(True)
        go.clicked.connect(self.start_quiz)
        row.addWidget(go)
        lay.addLayout(row)

    def skip(self):
        self.player.set_opt("scene_gate", False)
        self.finish(False)

    def start_quiz(self):
        if not self.items:
            self.finish(True)
            return
        self.queue = scenes.make_quiz(self.items, dictmod.shared())
        random.shuffle(self.queue)
        self.correct = set()
        self.ask()

    def ask(self):
        lay = self._clear()
        if not self.queue:
            done = QLabel("Scene unlocked")
            done.setObjectName("h1")
            lay.addStretch()
            lay.addWidget(done, 0, Qt.AlignmentFlag.AlignCenter)
            lay.addStretch()
            QTimer.singleShot(800, lambda: self.finish(True))
            return
        q = self.queue[0]
        v = q.item
        dots = QLabel("".join(f"<span style='color:{it.color}; font-size:18px'>{'●' if it.lemma in self.correct else '○'}</span> "
                              for it in self.items))
        lay.addWidget(dots)
        word = QLabel(v.lemma)
        word.setAlignment(Qt.AlignmentFlag.AlignCenter)
        word.setStyleSheet(f"font-family:'{Fonts.jp}'; font-size:52px; font-weight:700; color:{v.color}")
        lay.addWidget(word)
        lay.addWidget(self._example(v))
        self.feedback = QLabel("")
        self.feedback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if q.kind == "meaning":
            lab = QLabel("What does it mean?")
            lab.setObjectName("muted")
            lay.addWidget(lab, 0, Qt.AlignmentFlag.AlignCenter)
            for i, opt in enumerate(q.options, 1):
                b = QPushButton(f"{i}.  {opt}")
                b.setStyleSheet("text-align:left; padding:10px 14px")
                b.clicked.connect(lambda _=False, o=opt: self.answer(q, o))
                QShortcut(QKeySequence(str(i)), b, activated=b.click)
                lay.addWidget(b)
        else:
            lab = QLabel("How is it read? (kana or romaji)")
            lab.setObjectName("muted")
            lay.addWidget(lab, 0, Qt.AlignmentFlag.AlignCenter)
            entry = QLineEdit()
            entry.setAlignment(Qt.AlignmentFlag.AlignCenter)
            entry.setStyleSheet(f"font-family:'{Fonts.jp}'; font-size:22px; padding:10px")
            entry.returnPressed.connect(lambda: self.answer(q, entry.text()))
            lay.addWidget(entry)
            QTimer.singleShot(0, entry.setFocus)
        lay.addWidget(self.feedback)
        lay.addStretch()

    def answer(self, q, given):
        if not self.queue or self.queue[0] is not q:
            return
        ok = (given == q.answer) if q.kind == "meaning" else nlp.same_reading(given, q.answer)
        self.queue.pop(0)
        if ok:
            self.correct.add(q.item.lemma)
            self.feedback.setText(f"<span style='color:{T.TEAL}; font-size:16px'>✓ correct</span>")
            QTimer.singleShot(450, self.ask)
        else:
            self.queue.append(scenes.make_quiz([q.item], dictmod.shared())[0])
            extra = q.item.reading if q.kind == "meaning" else q.item.meaning
            self.feedback.setText(f"<span style='color:{T.DANGER}; font-size:16px'>✗ {q.answer}</span>"
                                  f"<br><span style='color:{T.MUTED}'>{extra}</span>")
            QTimer.singleShot(1700, self.ask)

    def finish(self, passed):
        self.player.gate_finished(self.scene, passed, self.known)
        self.accept()

    def reject(self):
        self.finish(False)


# ---------------------------------------------------------------------------- the page


class PlayerPage(QWidget):
    def __init__(self, app, settings: Settings, study: Study):
        super().__init__()
        self.setObjectName("page")
        self.app, self.settings, self.study = app, settings, study
        self.video = ""
        self.tl_lang, self.nl_lang = settings["target_lang"], settings["native_lang"]
        self.target: Track | None = None
        self.native: Track | None = None
        self.tl_cues: list[Cue] = []
        self.nl_cues: list[Cue] = []
        self.tl_starts: list[int] = []
        self.nl_starts: list[int] = []
        self.offsets = {"tl": 0, "nl": 0}
        self.scene_list: list[scenes.Scene] = []
        self.unlocked: set[int] = set()
        self.scene_vocab: dict[int, list[scenes.VocabItem]] = {}
        self.gate_open = False
        self.statuses = study.statuses()
        self.clock = Clock()
        self.duration = 0
        self.vlc = self.mp = None
        self.audio_stream = None
        self._audio_manual = False
        self.paused_for_cue = None
        self.current_tl = None
        self.card: WordCard | None = None
        self.popup: LookupPopup | None = None
        self._cutting: set = set()  # card media being written right now
        self.paused_by_hover = False
        self._last_key = None
        self._grammar_line = None
        self._build()
        self._init_vlc()
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._tick)
        self.tick.start(25)
        self._slow_seek = None  # (target ms, started) while a seek runs at 1x (see seek_to)
        self._slow_seek_timer = QTimer(self)
        self._slow_seek_timer.timeout.connect(self._finish_slow_seek)
        self.watchdog = QTimer(self)
        self.watchdog.timeout.connect(self._video_watchdog)
        self.watchdog.start(1000)
        _start_stall_monitor()

    # ------------------------------------------------------------------------ options

    DEFAULTS = {"furigana": True, "match": True, "pos_colors": False, "speak_on_hover": True, "pause_on_hover": True,
                "grammar_panel": False, "scene_gate": True, "auto_pause": False, "native_mode": "show"}

    def opt(self, key):
        return self.settings.get(key, self.DEFAULTS.get(key))

    def set_opt(self, key, value):
        self.settings[key] = value
        self.settings.save()
        chip = self.chips.get(key)
        if chip is not None and chip.isChecked() != bool(value):
            chip.setChecked(bool(value))
        if key == "grammar_panel":
            self.side_tabs.setCurrentIndex(1 if value else 0)
            self._grammar_line = None
        if key == "scene_gate":
            self._fill_transcript()
        self._render(force=True)

    # -------------------------------------------------------------------------- layout

    def _build(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        left = QVBoxLayout()
        left.setSpacing(0)
        root.addLayout(left, 1)

        self.video_frame = QFrame()
        self.video_frame.setStyleSheet("background: #000;")
        self.video_frame.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.video_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.video_frame.mousePressEvent = lambda e: self.toggle_play()
        self.placeholder = QLabel("Drop a video here, with its subtitle files if you have them\nor press Ctrl+O",
                                  self.video_frame)
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder.setStyleSheet(f"color:{T.FAINT}; font-size:15px; background: transparent")
        vl = QVBoxLayout(self.video_frame)
        vl.addWidget(self.placeholder)
        left.addWidget(self.video_frame, 1)

        self.subs = SubtitleView(self)
        self.aligner = shared_aligner(self.subs)
        self.subs.hovered.connect(self._hover_word)
        self.subs.unhovered.connect(self._unhover_word)
        self.subs.clicked.connect(self._click_word)
        left.addWidget(self.subs)

        self.legend = QWidget()
        self.legend.setFixedHeight(30)
        self.legend.setStyleSheet(f"background:{T.SUB_BG};")
        self.legend_lay = QHBoxLayout(self.legend)
        self.legend_lay.setContentsMargins(14, 0, 14, 4)
        self.legend_lay.setSpacing(14)
        left.addWidget(self.legend)

        controls = QFrame()
        controls.setObjectName("controls")
        cl = QVBoxLayout(controls)
        cl.setContentsMargins(14, 8, 14, 10)
        cl.setSpacing(6)
        seekrow = QHBoxLayout()
        self.time_lbl = QLabel("0:00")
        self.time_lbl.setObjectName("muted")
        self.dur_lbl = QLabel("0:00")
        self.dur_lbl.setObjectName("muted")
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setObjectName("seek")
        self.seek.setRange(0, 1000)
        self.seek.sliderReleased.connect(lambda: self.seek_to(self.seek.value() / 1000 * self.duration))
        seekrow.addWidget(self.time_lbl)
        seekrow.addWidget(self.seek, 1)
        seekrow.addWidget(self.dur_lbl)
        cl.addLayout(seekrow)

        row = QHBoxLayout()
        row.setSpacing(4)
        for name, tip, fn in (("prev", "Previous line (A / ←)", self.prev_line),):
            b = icon_button(name, tip, 17)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.play_btn = icon_button("play", "Play / pause (Space)", 18, cls="play")
        self.play_btn.clicked.connect(self.toggle_play)
        row.addWidget(self.play_btn)
        for name, tip, fn in (("next", "Next line (D / →)", self.next_line), ("replay", "Replay line (S / ↓)", self.replay_line)):
            b = icon_button(name, tip, 17)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.scene_lbl = QLabel("")
        self.scene_lbl.setObjectName("faint")
        row.addSpacing(10)
        row.addWidget(self.scene_lbl)
        row.addStretch()
        self.offset_lbl = QLabel("")
        self.offset_lbl.setObjectName("faint")
        row.addWidget(self.offset_lbl)
        self.vol_btn = icon_button("volume", "Mute (V)", 16)
        self.vol_btn.clicked.connect(self.toggle_mute)
        row.addWidget(self.vol_btn)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 125)
        self.volume.setFixedWidth(100)
        self.volume.setValue(int(self.settings.get("volume", 100)))
        self.volume.valueChanged.connect(self._volume_changed)
        row.addWidget(self.volume)
        self.audio_btn = QToolButton()
        self.audio_btn.setText("Audio")
        self.audio_btn.setToolTip("Audio track: click to cycle (B), arrow to choose")
        self.audio_btn.setProperty("class", "chip")
        self.audio_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.audio_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.audio_menu = QMenu(self.audio_btn)
        self.audio_menu.aboutToShow.connect(self._fill_audio_menu)
        self.audio_btn.setMenu(self.audio_menu)
        self.audio_btn.clicked.connect(self.cycle_audio)
        row.addWidget(self.audio_btn)
        self.speed = QComboBox()
        self.speed.addItems(["0.5×", "0.75×", "0.9×", "1×", "1.1×", "1.25×", "1.5×"])
        self.speed.setCurrentText("1×")
        self.speed.setToolTip("Playback speed (- / +)")
        self.speed.currentTextChanged.connect(lambda t: self.mp and self.mp.set_rate(float(t[:-1])))
        row.addWidget(self.speed)
        for label, d, tip in (("A−", -1, "Smaller subtitles (Ctrl −)"), ("A+", 1, "Larger subtitles (Ctrl =)")):
            b = QToolButton()
            b.setText(label)
            b.setToolTip(tip)
            b.setProperty("class", "chip")
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, d=d: self.text_size(d))
            row.addWidget(b)
        self.size_lbl = QLabel(f"{round(self.subs.size * 100)}%")
        self.size_lbl.setObjectName("faint")
        self.size_lbl.setFixedWidth(40)
        row.addWidget(self.size_lbl)
        fs = icon_button("fullscreen", "Full screen (F11)", 15)
        fs.clicked.connect(self.app.toggle_fullscreen)
        row.addWidget(fs)
        pip = QToolButton()
        pip.setText("PiP")
        pip.setToolTip("Picture-in-picture: a small player that stays on top of other windows (Ctrl+P)")
        pip.setProperty("class", "chip")
        pip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        pip.setCursor(Qt.CursorShape.PointingHandCursor)
        pip.clicked.connect(lambda: self.app.toggle_pip())
        row.addWidget(pip)
        cl.addLayout(row)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.chips = {}
        for key, label, tip in (("furigana", "Furigana", "Readings over kanji (F)"),
                                ("match", "Colour match", "Same colour for a Japanese word and its English (M)"),
                                ("pos_colors", "Parts", "Colour every word and ending by part of speech (P): "
                                 + ", ".join(f"{label}" for _, label in POS_LEGEND)),
                                ("speak_on_hover", "Speak", "Pronounce a word when you hover it (K)"),
                                ("pause_on_hover", "Hover pause", "Pause while the mouse is on a Japanese word (or its card)"),
                                ("auto_pause", "Auto-pause", "Pause after every line (Q)"),
                                ("scene_gate", "Scene Gate", "Learn each scene's words before it plays (G)"),
                                ("grammar_panel", "Grammar", "Grammar notes for the current line (N)")):
            c = QToolButton()
            c.setText(label)
            c.setToolTip(tip)
            c.setCheckable(True)
            c.setChecked(bool(self.opt(key)))
            c.setProperty("class", "chip")
            c.setCursor(Qt.CursorShape.PointingHandCursor)
            c.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            c.toggled.connect(lambda on, key=key: self.set_opt(key, on))
            chips.addWidget(c)
            self.chips[key] = c
        chips.addStretch()
        en = QLabel("English")
        en.setObjectName("faint")
        chips.addWidget(en)
        self.native_mode = QComboBox()
        self.native_mode.addItems(["show", "hover", "hide"])
        self.native_mode.setCurrentText(self.opt("native_mode"))
        self.native_mode.setToolTip("English line: always shown, revealed on hover (E), or hidden")
        self.native_mode.currentTextChanged.connect(lambda t: self.set_opt("native_mode", t))
        chips.addWidget(self.native_mode)
        cl.addLayout(chips)
        left.addWidget(controls)
        self.controls = controls
        # picture-in-picture: a slim bar instead of the full controls (see MainWindow.toggle_pip)
        self.pip_bar = QFrame()
        self.pip_bar.setObjectName("pipbar")
        pb = QHBoxLayout(self.pip_bar)
        pb.setContentsMargins(8, 4, 8, 4)
        pb.setSpacing(4)
        for name, tip, fn in (("prev", "Previous line (A)", self.prev_line), ("play", "Play / pause (Space)", self.toggle_play),
                              ("replay", "Replay line (S)", self.replay_line), ("next", "Next line (D)", self.next_line)):
            b = icon_button(name, tip, 15)
            b.clicked.connect(fn)
            pb.addWidget(b)
        self.pip_time = QLabel("")
        self.pip_time.setObjectName("faint")
        pb.addWidget(self.pip_time)
        pb.addStretch()
        back = QToolButton()
        back.setText("⤢  Exit PiP")
        back.setToolTip("Back to the full window (Ctrl+P)")
        back.setProperty("class", "chip")
        back.setCursor(Qt.CursorShape.PointingHandCursor)
        back.clicked.connect(lambda: self.app.toggle_pip())
        pb.addWidget(back)
        self.pip_bar.hide()
        left.addWidget(self.pip_bar)

        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(370)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 12, 12, 12)
        self.info_lbl = QLabel("")
        self.info_lbl.setObjectName("faint")
        self.info_lbl.setWordWrap(True)
        sl.addWidget(self.info_lbl)
        self.side_tabs = QTabWidget()
        self.side_tabs.tabBar().setExpanding(False)
        self.side_tabs.setDocumentMode(True)
        self.transcript = QTreeWidget()
        self.transcript.setHeaderHidden(True)
        self.transcript.setColumnCount(2)
        self.transcript.setRootIsDecorated(False)
        self.transcript.setColumnWidth(0, 52)
        self.transcript.setWordWrap(True)
        self.transcript.itemDoubleClicked.connect(self._transcript_click)
        self.side_tabs.addTab(self.transcript, "Transcript")
        gw = QWidget()
        gl = QVBoxLayout(gw)
        gl.setContentsMargins(0, 8, 0, 0)
        self.grammar_view = QTextBrowser()
        self.grammar_view.setOpenExternalLinks(False)
        self.grammar_view.setStyleSheet("QTextBrowser { border: none; background: transparent; }")
        gl.addWidget(self.grammar_view, 1)
        self.explain_btn = QPushButton("Explain this line with Claude")
        self.explain_btn.clicked.connect(self._explain_line)
        gl.addWidget(self.explain_btn)
        self.side_tabs.addTab(gw, "Grammar")
        self.side_tabs.setCurrentIndex(1 if self.opt("grammar_panel") else 0)
        self.side_tabs.currentChanged.connect(lambda i: self.set_opt("grammar_panel", i == 1)
                                              if (i == 1) != bool(self.opt("grammar_panel")) else None)
        sl.addWidget(self.side_tabs, 1)
        root.addWidget(side)
        self.side = side

        for keys, fn in (("Space", self.toggle_play), ("A", self.prev_line), ("Left", self.prev_line),
                         ("D", self.next_line), ("Right", self.next_line), ("S", self.replay_line),
                         ("Down", self.replay_line), ("E", self._toggle_reveal), ("V", self.toggle_mute), ("B", self.cycle_audio),
                         ("F", lambda: self._flip("furigana")), ("M", lambda: self._flip("match")), ("P", lambda: self._flip("pos_colors")),
                         ("K", lambda: self._flip("speak_on_hover")), ("Q", lambda: self._flip("auto_pause")),
                         ("G", lambda: self._flip("scene_gate")), ("N", lambda: self._flip("grammar_panel")),
                         ("[", lambda: self.nudge("tl", -100)), ("]", lambda: self.nudge("tl", 100)),
                         ("{", lambda: self.nudge("nl", -100)), ("}", lambda: self.nudge("nl", 100)),
                         ("-", lambda: self.step_rate(-1)), ("=", lambda: self.step_rate(1)), ("+", lambda: self.step_rate(1)),
                         ("Ctrl+-", lambda: self.text_size(-1)), ("Ctrl+=", lambda: self.text_size(1)),
                         ("Ctrl++", lambda: self.text_size(1)), ("Ctrl+0", lambda: self.text_size(0))):
            QShortcut(QKeySequence(keys), self, activated=fn, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)

    def set_pip(self, on: bool):
        """Only the video, the subtitles and a slim bar while floating; everything back afterwards."""
        self.pip = on
        for w in (self.controls, self.side, self.legend):
            w.setVisible(not on)
        self.pip_bar.setVisible(on)
        if on:
            self._pre_pip_size = self.subs.size
            self.subs.set_size(0.62)
        else:
            self.subs.set_size(getattr(self, "_pre_pip_size", self.subs.size))

    def text_size(self, step: int):
        """Step the subtitle size up/down (0 resets to 100 %)."""
        self.note(f"text size {step:+d}")
        sizes = SubtitleView.SIZES
        cur = min(range(len(sizes)), key=lambda i: abs(sizes[i] - self.subs.size))
        new = 1.0 if step == 0 else sizes[max(0, min(len(sizes) - 1, cur + step))]
        self.subs.set_size(new)
        self.settings["sub_size"] = new
        self.settings.save()
        self.size_lbl.setText(f"{round(new * 100)}%")

    def _flip(self, key):
        self.set_opt(key, not self.opt(key))

    # ---------------------------------------------------------------------------- VLC

    def _init_vlc(self):
        try:
            import vlc

            args = ["--no-sub-autodetect-file", "--no-video-title-show", "--quiet", "--no-spu", "--no-osd",
                    # 5.1 audio at slowed speeds: VLC's time-stretch loses the audio clock every few seconds
                    # (88 "playing silence"/"flushing" glitches in 26 s on the Reze Arc film vs 4 in stereo).
                    # Downmixing to stereo first (dialogue lives in the centre channel) keeps it clean.
                    "--stereo-mode=1"]
            if os.environ.get("KOTOKASANE_NO_AUDIO"):
                args.append("--aout=adummy")
            if not self.settings.get("hw_decoding", False):  # D3D11VA can starve its frame pool and freeze the picture
                args.append("--avcodec-hw=none")
            log = logs_dir() / "vlc.log"
            if log.exists() and log.stat().st_size > 5_000_000:
                log.unlink()
            args += ["--file-logging", f"--logfile={log}", "--log-verbose=1"]
            self.vlc = vlc.Instance(*args)
            self.mp = self.vlc.media_player_new()
            self.mp.video_set_mouse_input(False)
            self.mp.video_set_key_input(False)
        except Exception as e:
            self.vlc = self.mp = None
            self.placeholder.setText(f"VLC not available: {e}\nInstall VLC (64-bit) and pip install python-vlc")

    def load(self, video: str, target: Track | None, native: Track | None, start_ms: int = 0):
        if self.settings.get("hide_sound_captions", True):  # text only when someone speaks
            target = replace(target, cues=subs.speech_only(target.cues)) if target else None
            native = replace(native, cues=subs.speech_only(native.cues)) if native else None
        self.video, self.target, self.native = video, target, native
        self.offsets = {"tl": 0, "nl": 0}
        self.paused_for_cue = None
        self.statuses = self.study.statuses()
        self.tl_cues = sorted(target.cues, key=lambda c: c.start) if target else []
        self.nl_cues = sorted(native.cues, key=lambda c: c.start) if native else []
        self.tl_starts = [c.start for c in self.tl_cues]
        self.nl_starts = [c.start for c in self.nl_cues]
        streams, duration = media.probe(video)
        # audio only (a podcast): no picture to show or to watch for freezes - the subtitles get the room
        self.has_video = any(st.kind == "video" for st in streams) or not streams
        self.video_frame.setVisible(self.has_video)
        self.duration = int(duration * 1000)
        self.dur_lbl.setText(fmt_ms(self.duration))
        self.audio_stream = media.pick_audio(streams, self.tl_lang)
        self.scene_list = scenes.split_scenes(target.cues if target else [], self.duration)
        self.unlocked = self.study.unlocked(video_key(video))
        self.scene_vocab = {}
        self._fill_transcript()
        self._update_info()
        self._prepare_alignment(start_ms)
        self.placeholder.hide()
        if self.mp is not None:
            m = self.vlc.media_new(video)
            m.add_option(":sub-track=-1")
            m.add_option(f":audio-language={AUDIO_LANGS.get(self.tl_lang, self.tl_lang)}")  # never start on the dub
            if not self.settings.get("hw_decoding", False):
                m.add_option(":avcodec-hw=none")  # per-input too: the instance flag alone isn't always honoured
            self.mp.set_media(m)
            self.mp.set_hwnd(int(self.video_frame.winId()))
            self.mp.play()
            QTimer.singleShot(400, lambda: self._after_start(start_ms))
        threading.Thread(target=self._find_cuts, args=(video,), daemon=True).start()

    def _prepare_alignment(self, start_ms):
        """Queue every Japanese/English combination the episode will show, from the start position on."""
        if self.aligner is None:
            return
        lines, seen = [], set()
        cues = self.tl_cues + self.nl_cues
        for t in sorted({c.start for c in cues} | {c.end for c in cues}):
            tl = [c for c in self._cue_at(self.tl_cues, self.tl_starts, t, 0) if c.kind != "sign"]
            nl = [c for c in self._cue_at(self.nl_cues, self.nl_starts, t, 0) if c.kind != "sign"]
            jp = [line for c in tl for line in c.text.split("\n")]
            en = " ".join(c.text.replace("\n", " ") for c in nl)
            if jp and en and (tuple(jp), en) not in seen:
                seen.add((tuple(jp), en))
                lines.append((t, (jp, en)))
        self.aligner.prepare([x for t, x in lines if t >= start_ms - 5000] + [x for t, x in lines if t < start_ms - 5000])

    def _after_start(self, start_ms):
        if self.mp is None:
            return
        self.mp.video_set_spu(-1)
        self._select_audio()
        self.mp.audio_set_mute(False)
        self.mp.audio_set_volume(self.volume.value())
        if start_ms:
            self.seek_to(start_ms)
        self.mp.set_rate(float(self.speed.currentText()[:-1]))

    # ------------------------------------------------------------------------- audio tracks

    def _audio_tracks(self) -> list[tuple[int, str]]:
        try:
            tracks = self.mp.audio_get_track_description() or []
        except Exception:
            return []
        return [(i, n.decode("utf-8", "replace") if isinstance(n, bytes) else n) for i, n in tracks if i >= 0]

    def _select_audio(self, tries: int = 0):
        """Pick the track you chose last time for this video, else the study language's. VLC lists the
        tracks only once the stream is open, so keep trying for a few seconds."""
        if self.mp is None:
            return
        tracks = self._audio_tracks()
        if not tracks:
            if tries < 24:
                QTimer.singleShot(250, lambda: self._select_audio(tries + 1))
            return
        remembered = self.settings.get("audio_tracks", {}).get(video_key(self.video))
        want = next((i for i, n in tracks if n == remembered), None) if remembered else None
        if want is None:
            words = AUDIO_WORDS.get(self.tl_lang, (self.tl_lang,))
            want = next((i for i, n in tracks if any(k in n.lower() for k in words)), None)
        if want is None and self.audio_stream is not None and self.audio_stream.type_index < len(tracks):
            want = tracks[self.audio_stream.type_index][0]
        if want is not None and self.mp.audio_get_track() != want:
            self.mp.audio_set_track(want)
        self._update_audio_btn()
        self._audio_manual = False
        QTimer.singleShot(1500, lambda: self._ensure_audio(want))  # VLC can re-pick its default as the stream starts

    def _ensure_audio(self, want):
        if self.mp is not None and want is not None and not self._audio_manual and self.mp.audio_get_track() not in (want, -1):
            self.mp.audio_set_track(want)
        self._update_audio_btn()

    def cycle_audio(self):
        if self.mp is None:
            return
        tracks = self._audio_tracks()
        if not tracks:
            self.app.status("No audio tracks")
            return
        ids = [i for i, _ in tracks]
        cur = self.mp.audio_get_track()
        nxt = ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else ids[0]
        self.set_audio(nxt)

    def set_audio(self, track_id: int):
        names = dict(self._audio_tracks())
        self._audio_manual = True
        self.mp.audio_set_track(track_id)
        if track_id in names:
            chosen = dict(self.settings.get("audio_tracks") or {})
            chosen[video_key(self.video)] = names[track_id]
            self.settings["audio_tracks"] = chosen
            self.settings.save()
            self.app.status(f"Audio: {_track_label(names[track_id])}")
        self.note(f"audio track {track_id}")
        QTimer.singleShot(200, self._update_audio_btn)

    def _update_audio_btn(self):
        if self.mp is None:
            return
        tracks = self._audio_tracks()
        names = dict(tracks)
        cur = self.mp.audio_get_track()
        self.audio_btn.setText(_track_label(names[cur]) if cur in names else "Audio")
        self.audio_btn.setToolTip("Audio track: click to cycle (B), arrow to choose\n" +
                                  "\n".join(("● " if i == cur else "○ ") + _track_label(n) for i, n in tracks))

    def _fill_audio_menu(self):
        self.audio_menu.clear()
        cur = self.mp.audio_get_track() if self.mp is not None else None
        for i, name in self._audio_tracks():
            act = self.audio_menu.addAction(_track_label(name))
            act.setCheckable(True)
            act.setChecked(i == cur)
            act.triggered.connect(lambda _=False, i=i: self.set_audio(i))

    def _find_cuts(self, video):
        cache = Path(self.app.cache_path("cuts", video_key(video) + ".txt"))
        if cache.exists():
            cuts = [int(x) for x in cache.read_text().split()]
        else:
            cuts = scenes.detect_cuts(video)
            cache.parent.mkdir(exist_ok=True)
            cache.write_text(" ".join(map(str, cuts)))
        if video == self.video and cuts:
            self.app.call(lambda: self._apply_cuts(cuts))

    def _apply_cuts(self, cuts):
        if not self.target:
            return
        before = [(s.start, s.end) for s in self.scene_list]
        self.scene_list = scenes.split_scenes(self.target.cues, self.duration, cuts)
        if [(s.start, s.end) for s in self.scene_list] != before:
            self.scene_vocab = {}
            self._fill_transcript()

    # ----------------------------------------------------------------------- controls

    def now(self) -> int:
        return self.clock.now()

    def toggle_play(self):
        if self.mp is None or not self.video:
            return
        if self.mp.is_playing():
            self.mp.pause()
            self.paused_by_hover = False
        else:
            if self._gate_needed(self.now()):
                return
            self.paused_for_cue = None
            self.mp.play()

    def seek_to(self, ms):
        if self.mp is None:
            return
        self.note(f"seek {fmt_ms(ms)}")
        ms = max(0, int(ms))
        locked = self._first_locked_scene()
        if locked is not None and ms >= self.scene_list[locked].start:
            ms = self.scene_list[locked].start
        rate = float(self.speed.currentText()[:-1])
        if rate < 0.99:
            # VLC lands on the keyframe before `ms` and then holds the picture until its clock catches up,
            # at playback speed: at 0.5x a line jump took 5-9 s. Seek at 1x and slow down again once the
            # clock is running from the target (~0.3 s).
            self.mp.set_rate(1.0)
            self._slow_seek = (ms, _time.perf_counter())
            self._slow_seek_timer.start(20)
        self.mp.set_time(ms)
        self.clock.jump(ms)
        self.paused_for_cue = None
        self._render(force=True)

    def _finish_slow_seek(self):
        if self.mp is None or self._slow_seek is None:
            self._slow_seek_timer.stop()
            return
        target, started = self._slow_seek
        if self.mp.get_time() > target + 20 or _time.perf_counter() - started > 1.5 or not self.mp.is_playing():
            self._slow_seek_timer.stop()
            self._slow_seek = None
            self.mp.set_rate(float(self.speed.currentText()[:-1]))

    def _cue_at(self, cues, starts, t, offset):
        i = bisect.bisect_right(starts, t - offset) - 1
        out = []
        j = i
        while j >= 0 and j > i - 6:
            c = cues[j]
            if c.start + offset <= t < c.end + offset:
                out.append(c)
            j -= 1
        return list(reversed(out))

    def _recent(self, cues, starts, t, offset, within_ms=5000):
        i = bisect.bisect_right(starts, t - offset) - 1
        while i >= 0 and cues[i].kind == "sign":
            i -= 1
        if i >= 0 and t - (cues[i].end + offset) <= within_ms:
            return [cues[i]]
        return []

    def _line_starts(self):
        cues = self.tl_cues or self.nl_cues
        off = self.offsets["tl"] if self.tl_cues else self.offsets["nl"]
        return [c.start + off for c in cues if c.kind == "dialogue"]

    def prev_line(self):
        starts = self._line_starts()
        i = bisect.bisect_left(starts, self.now() - 1500) - 1
        if i >= 0:
            self.seek_to(starts[i] - 150)

    def next_line(self):
        starts = self._line_starts()
        i = bisect.bisect_right(starts, self.now() + 200)
        if i < len(starts):
            self.seek_to(starts[i] - 150)

    def replay_line(self):
        t = self.now()
        cur = self._cue_at(self.tl_cues, self.tl_starts, t, self.offsets["tl"])
        if cur:
            self.seek_to(cur[0].start + self.offsets["tl"] - 150)
        else:
            self.prev_line()
        if self.mp and not self.mp.is_playing():
            self.mp.play()

    def _toggle_reveal(self):
        self.subs.reveal = not self.subs.reveal
        self.subs.update()

    def nudge(self, which, ms):
        self.offsets[which] += ms
        self.offset_lbl.setText(f"JP {self.offsets['tl']:+d} ms · EN {self.offsets['nl']:+d} ms")
        self._render(force=True)

    def step_rate(self, d):
        i = max(0, min(self.speed.count() - 1, self.speed.currentIndex() + d))
        self.speed.setCurrentIndex(i)

    def _volume_changed(self, v):
        if self.mp is not None:
            self.mp.audio_set_mute(False)
            self.mp.audio_set_volume(int(v))
        self.vol_btn.setIcon(T.glyph("mute" if v == 0 else "volume", 16))
        self.settings["volume"] = int(v)

    def toggle_mute(self):
        if self.mp is None:
            return
        muted = not self.mp.audio_get_mute()
        self.mp.audio_set_mute(muted)
        self.vol_btn.setIcon(T.glyph("mute" if muted else "volume", 16))

    def _transcript_click(self, item, col):
        ms = item.data(0, Qt.ItemDataRole.UserRole)
        if ms is not None:
            self.seek_to(ms + self.offsets["tl"] - 150)

    # ------------------------------------------------------------------------- the loop

    def note(self, what: str):
        """Recent user actions, written to the stall log if the video ever freezes."""
        import time as _t

        self._recent_actions = (getattr(self, "_recent_actions", []) + [f"{_t.strftime('%H:%M:%S')} {what}"])[-12:]

    def _video_watchdog(self):
        """Every second while playing: if VLC stopped showing new frames for 2 s although the clock
        runs (audio keeps going), log it and nudge VLC with a seek to the current time."""
        import time as _t

        import vlc

        if self.mp is None or not self.mp.is_playing() or not getattr(self, "has_video", True):
            self._wd = None
            return
        m = self.mp.get_media()
        if m is None:
            return
        st = vlc.MediaStats()
        m.get_stats(st)
        now_ms = self.mp.get_time()
        prev = getattr(self, "_wd", None)
        self._wd = (st.displayed_pictures, now_ms, prev[2] if prev and prev[0] == st.displayed_pictures else _t.time())
        if prev is None or st.displayed_pictures != prev[0]:
            return
        frozen_for = _t.time() - self._wd[2]
        if frozen_for >= 2 and now_ms > prev[1]:
            self._wd = (st.displayed_pictures, now_ms, _t.time())
            with open(logs_dir() / "stalls.log", "a", encoding="utf-8") as f:
                f.write(f"{_t.strftime('%Y-%m-%d %H:%M:%S')} video froze at {fmt_ms(now_ms)} in {Path(self.video).name} "
                        f"(displayed={st.displayed_pictures} lost={st.lost_pictures} decoded={st.decoded_video}); "
                        f"recent: {' | '.join(getattr(self, '_recent_actions', []))}\n")
            self.mp.set_time(now_ms)  # re-sync the video output
            self.clock.jump(now_ms)
            self.app.status("The video froze; resynced it (details in the logs folder)")

    def _tick(self):
        if self.mp is None or not self.video:
            return
        playing = bool(self.mp.is_playing())
        self.clock.update(self.mp.get_time(), playing, self.mp.get_rate())
        t = self.now()
        if playing != getattr(self, "_shown_playing", None):
            self._shown_playing = playing
            self.play_btn.setIcon(T.glyph("pause" if playing else "play", 18, "#0b0d12"))
        if self.duration and not self.seek.isSliderDown():
            self.seek.blockSignals(True)
            self.seek.setValue(int(t / self.duration * 1000))
            self.seek.blockSignals(False)
        self.time_lbl.setText(fmt_ms(t))
        if self.pip_bar.isVisible():
            self.pip_time.setText(f"{fmt_ms(t)} / {fmt_ms(self.duration)}")
        if playing and self._gate_needed(t):
            return
        if playing and self.opt("auto_pause"):
            cur = self.current_tl
            if cur is not None and cur is not self.paused_for_cue and t >= cur.end + self.offsets["tl"] - 40:
                self.mp.set_pause(1)
                self.paused_for_cue = cur
        self._render()

    def _render(self, force=False):
        t = self.now()
        tl = [c for c in self._cue_at(self.tl_cues, self.tl_starts, t, self.offsets["tl"]) if c.kind != "sign"]
        nl = [c for c in self._cue_at(self.nl_cues, self.nl_starts, t, self.offsets["nl"]) if c.kind != "sign"]
        if self.mp is not None and not self.mp.is_playing():
            tl = tl or self._recent(self.tl_cues, self.tl_starts, t, self.offsets["tl"])
            nl = nl or self._recent(self.nl_cues, self.nl_starts, t, self.offsets["nl"])
        if tl:
            self.current_tl = tl[-1]
        scene = self._scene_index(t)
        key = (tuple(id(c) for c in tl), tuple(id(c) for c in nl), scene)
        if key == self._last_key and not force:
            return
        self._last_key = key
        self._scene_now = scene
        self.subs.show_lines(tl, nl)
        if self.card is not None:
            self.card.close_card()
        self._draw_legend(scene)
        self._highlight_transcript(tl)
        self.scene_lbl.setText(f"Scene {scene + 1} / {len(self.scene_list)}" if scene is not None and self.scene_list else "")
        self._update_grammar(tl, " ".join(c.text.replace("\n", " ") for c in nl))

    @lru_cache(maxsize=4096)
    def analyze(self, text: str):
        return nlp.words(text, dictmod.shared())

    def vocab_colors(self) -> dict[str, str]:
        scene = getattr(self, "_scene_now", None)
        if scene is None or not self.opt("scene_gate"):
            return {}
        return {v.lemma: v.color for v in self.scene_vocab.get(scene, [])}

    def _draw_legend(self, scene):
        while self.legend_lay.count():
            item = self.legend_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if scene is None or not self.opt("scene_gate"):
            return
        for v in self.scene_vocab.get(scene, []):
            lab = QLabel(f"<span style='color:{v.color}; font-family:\"{Fonts.jp}\"; font-weight:700'>{v.lemma}</span>"
                         f" <span style='color:{T.FAINT}'>{v.meaning.split(';')[0][:26]}</span>")
            self.legend_lay.addWidget(lab)
        self.legend_lay.addStretch()

    # ------------------------------------------------------------------------- hovering

    def _hover_word(self, w, cue, rect):
        self._hover_pause()
        if self.card is not None:
            self.card.close_card()
        self._pending = (w, cue, rect)
        QTimer.singleShot(320, lambda w=w: self._show_card(w))

    def _show_card(self, w):
        pend = getattr(self, "_pending", None)
        if not pend or pend[0] is not w or self.subs.hover_word is not w:
            return
        _, cue, rect = pend
        self.card = WordCard(self, w, cue, rect)
        self.card.show()
        if self.opt("speak_on_hover"):
            from .. import tts

            tts.speaker().say(w.reading or w.text)

    def _unhover_word(self):
        self._pending = None

    def _click_word(self, w, cue, gpos):
        if self.card is not None:
            self.card.close_card()
        if self.mp and self.mp.is_playing():
            self.mp.set_pause(1)
        self.note(f"popup {w.lemma}")
        self.popup = LookupPopup(self, w, cue, gpos)
        self.popup.show()

    def _hover_pause(self):
        self.note("hover pause")
        if not self.opt("pause_on_hover") or self.mp is None or self.paused_by_hover or not self.mp.is_playing():
            return
        self.mp.set_pause(1)
        self.paused_by_hover = True
        self._away_checks = 0
        QTimer.singleShot(120, self._hover_resume_check)

    def _hover_resume_check(self):
        """Resume once the mouse has been off every Japanese word, the card and the popup for ~360 ms
        (the grace period lets you move from a word up onto its card)."""
        if not self.paused_by_hover:
            return
        over_word = self.subs.hover_word is not None
        over_card = self.card is not None and self.card.over()
        popup_open = _alive(self.popup) and self.popup.isVisible()
        if over_word or over_card or popup_open or self.gate_open:
            self._away_checks = 0
        else:
            self._away_checks = getattr(self, "_away_checks", 0) + 1
        if self._away_checks < 3:
            QTimer.singleShot(120, self._hover_resume_check)
            return
        self._away_checks = 0
        self.paused_by_hover = False
        self.note("hover resume")
        if self.mp is not None and not self.mp.is_playing():
            self.mp.play()

    def set_status(self, lemma, status):
        self.study.set_status(lemma, status)
        self.statuses[lemma] = status
        self.subs.update()

    def add_card(self, lemma, reading, meaning, cue: Cue, quiet=False) -> str:
        tag = "mt" if cue.mt else ("asr" if cue.style == "ASR" else "")
        if cue.mt and not self.settings["mine_from_mt"]:
            return "Not added: this line is machine translated"
        video, start, end = self.video, cue.start + self.offsets["tl"], cue.end + self.offsets["tl"]
        stem = f"ds_{video_key(video)}_{start}"
        media_dir = self.study.media_dir()
        audio, image = media_dir / f"{stem}.mp3", media_dir / f"{stem}.jpg"
        card_id = self.study.add_card(lemma, reading, meaning, cue.text.replace("\n", " "), self.native_for(cue),
                                      video, start, end, str(audio), str(image), tag)
        self._save_media(start, end, audio, image)
        if not quiet:
            self.app.status(f"Card added: {lemma}")
        return f"Added card #{card_id}"

    def add_kanji_cards(self, w: nlp.Word) -> str:
        done = self.study.add_kanji_cards(w.text, w.reading, w.lemma, w.lemma_reading)
        if done is None:
            return "Kanji data not installed (Settings)"
        new, old = done
        if new:
            self.app.status(f"Kanji added: {' '.join(new)}")
            return f"Kanji added: {' '.join(new)}"
        return f"Kanji already in your cards: {' '.join(old)}" if old else "No kanji data for these"

    def learn(self, w: nlp.Word, lemma, reading, meaning, cue: Cue) -> str:
        """The Learning button: mark the word, card this line, card its kanji - one press for new material."""
        self.set_status(w.lemma, LEARNING)
        out = ["Learning", self.add_card(lemma, reading, meaning, cue)]
        if nlp.KANJI.search(w.text):
            out.append(self.add_kanji_cards(w))
        return " · ".join(out)

    def _save_media(self, start, end, audio, image=None):
        """Cut a card's clip/screenshot in the background, once: several words of a line share the files."""
        video, stream = self.video, self.audio_stream
        want = [p for p in (audio, image) if p is not None and not p.exists() and p not in self._cutting]
        if not want:
            return
        self._cutting.update(want)

        def work():
            try:
                if audio in want:
                    media.extract_clip(video, start, end, audio, stream)
                if image in want:
                    media.extract_frame(video, (start + end) // 2, image)
                if audio in want:
                    self._voice_only(audio)
            finally:
                self._cutting.difference_update(want)

        threading.Thread(target=work, daemon=True).start()

    def add_form_card(self, w: nlp.Word, cue: Cue) -> str:
        details = grammar.form_details(w)
        if not details:
            return "Nothing conjugated here"
        d = dictmod.shared()
        _, entries, _ = word_entries(w, 1)
        meaning = entries[0].short(2) if entries else ""
        start, end = cue.start + self.offsets["tl"], cue.end + self.offsets["tl"]
        audio = self.study.media_dir() / f"ds_{video_key(self.video)}_{start}.mp3"
        self._save_media(start, end, audio)
        info = {"parts": [(p, g) for p, g, _ in details], "notes": [n for _, _, n in details if n],
                "breakdown": grammar.breakdown(w, d), "register": [b[0] for b in grammar.register(w, entries)]}
        cid = self.study.add_form_card(w.text, w.lemma, meaning, info, cue.text.replace("\n", " "), self.native_for(cue),
                                       self.video, start, end, str(audio), "mt" if cue.mt else "")
        self.app.status(f"Form card: {w.text}")
        return f"Form card #{cid}: {w.text}"

    def _voice_only(self, audio):
        """Strip music and sound effects from a card's clip (worker thread)."""
        if not self.settings.get("voice_only_cards", True):
            return
        from .. import voice

        try:
            if voice.available():
                voice.isolate(audio)
        except Exception as e:  # keep the original mix
            self.app.status(f"Voice-only audio failed: {e}")

    def native_for(self, cue: Cue) -> str:
        best, best_ov = "", 0
        for c in self.nl_cues:
            ov = min(c.end, cue.end) - max(c.start, cue.start)
            if ov > best_ov:
                best, best_ov = c.text, ov
        return best

    # ------------------------------------------------------------------------- sidebar

    def _fill_transcript(self):
        tv = self.transcript
        tv.clear()
        self._items = {}
        if not self.target:
            return
        gate = self.opt("scene_gate") and dictmod.shared() is not None
        for s in self.scene_list:
            locked = gate and s.index not in self.unlocked
            head = QTreeWidgetItem(["", f"Scene {s.index + 1}" + ("   🔒" if locked else "")])
            head.setForeground(1, QColor(T.ACCENT if not locked else T.FAINT))
            head.setFont(1, font(Fonts.ui, 12, QFont.Weight.DemiBold))
            head.setData(0, Qt.ItemDataRole.UserRole, s.start)
            tv.addTopLevelItem(head)
            if locked:
                continue
            for c in s.cues:
                if c.kind == "sign":
                    continue
                it = QTreeWidgetItem([fmt_ms(c.start), c.text.replace("\n", " ")])
                it.setData(0, Qt.ItemDataRole.UserRole, c.start)
                it.setForeground(0, QColor(T.FAINT))
                it.setFont(1, font(Fonts.jp, 14))
                if c.mt:
                    it.setForeground(1, QColor(T.MT))
                tv.addTopLevelItem(it)
                self._items[id(c)] = it

    def _highlight_transcript(self, tl):
        if tl and id(tl[-1]) in getattr(self, "_items", {}):
            it = self._items[id(tl[-1])]
            self.transcript.setCurrentItem(it)
            self.transcript.scrollToItem(it)

    def _update_info(self):
        parts = []
        if self.target:
            parts.append(f"JP · {self.target.source}")
        if self.native:
            parts.append(f"EN · {self.native.source}")
        if not dictmod.installed():
            parts.append("Dictionary not installed: Settings → Download")
        self.info_lbl.setText("\n".join(parts))

    def _update_grammar(self, tl, native):
        if not self.opt("grammar_panel") or not tl:
            return
        line = " ".join(c.text.replace("\n", " ") for c in tl)
        if line == self._grammar_line:
            return
        self._grammar_line, self._grammar_native = line, native
        pts = grammar.analyze(line)
        palette = ["#3b3415", "#163a25", "#16304d", "#4a1d24", "#33204d", "#4a3016"]
        marked = ""
        last = 0
        spans = sorted({(p.start, p.end, k) for k, p in enumerate(pts)})
        for a, b, k in spans:
            if a < last:
                continue
            marked += _esc(line[last:a]) + f"<span style='background:{palette[k % 6]}'>{_esc(line[a:b])}</span>"
            last = b
        marked += _esc(line[last:])
        html = [f"<div style='font-family:\"{Fonts.jp}\"; font-size:20px; font-weight:700; margin-bottom:4px'>{marked}</div>"]
        if native:
            html.append(f"<div style='color:{T.MUTED}; margin-bottom:10px'>{_esc(native)}</div>")
        for k, p in enumerate(pts):
            seg = line[p.start:p.end]
            name = p.name if p.name.startswith(seg) else f"{seg} · {p.name}"
            html.append(f"<div style='margin-top:10px'><span style='background:{palette[k % 6]}; padding:2px 6px; "
                        f"font-family:\"{Fonts.jp}\"; font-weight:700'>{_esc(name)}</span>"
                        f" <span style='color:{T.FAINT}; font-size:11px'>{p.level}</span></div>"
                        f"<div style='font-style:italic'>{_esc(p.meaning)}</div>"
                        f"<div style='color:{T.MUTED}; font-size:12px'>{_esc(p.note)}</div>")
        if not pts:
            html.append(f"<p style='color:{T.FAINT}'>No grammar patterns recognised in this line.</p>")
        html.append(f"<p style='color:{T.FAINT}; font-size:11px; margin-top:14px'>Hover a word for its breakdown; "
                    f"click it for the dictionary and cards.</p>")
        self.grammar_view.setHtml("".join(html))

    def _explain_line(self):
        line, native = self._grammar_line, getattr(self, "_grammar_native", "")
        if not line:
            return
        self.grammar_view.append(f"<p style='color:{T.FAINT}'>Asking Claude…</p>")

        def work():
            try:
                text = grammar.explain_with_claude(line, native, self.settings)
            except Exception as e:
                text = f"Couldn't get an explanation: {e}"
            self.app.call(lambda: self._grammar_line == line and self.grammar_view.append(
                f"<h4 style='color:{T.ACCENT}'>Claude</h4><div style='white-space:pre-wrap'>{_esc(text)}</div>"))

        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------------------- gate

    def _scene_index(self, t):
        for s in self.scene_list:
            if s.start <= t < s.end:
                return s.index
        return None

    def _first_locked_scene(self):
        if not self.opt("scene_gate") or dictmod.shared() is None:
            return None
        return next((s.index for s in self.scene_list if s.index not in self.unlocked), None)

    def _gate_needed(self, t) -> bool:
        if not self.opt("scene_gate") or self.gate_open or not self.scene_list or dictmod.shared() is None:
            return False
        idx = self._scene_index(t + 80)
        if idx is None or idx in self.unlocked:
            if idx is not None:
                self._ensure_vocab(idx)
            return False
        items = self._ensure_vocab(idx)
        if not items:
            self._unlock(idx)
            return False
        self.mp.set_pause(1)
        scene = self.scene_list[idx]
        if abs(t - scene.start) > 1500:
            self.mp.set_time(scene.start)
            self.clock.jump(scene.start)
        self.gate_open = True
        dlg = GateDialog(self, scene, items)
        QTimer.singleShot(0, dlg.exec)
        return True

    def _ensure_vocab(self, idx):
        if idx in self.scene_vocab:
            return self.scene_vocab[idx]
        d = dictmod.shared()
        if d is None:
            return []
        already = {v.lemma for i, vs in self.scene_vocab.items() if i < idx for v in vs}
        items = scenes.vocab_for_scene(self.scene_list[idx], d, self.statuses, int(self.settings["gate_words"]),
                                       already, include_mt=bool(self.settings["mine_from_mt"]))
        self.scene_vocab[idx] = items
        return items

    def _unlock(self, idx):
        self.unlocked.add(idx)
        self.study.unlock(video_key(self.video), idx)
        self._fill_transcript()

    def gate_finished(self, scene, passed, known):
        self.gate_open = False
        for lemma in known:
            self.study.set_status(lemma, KNOWN)
            self.statuses[lemma] = KNOWN
        if passed:
            self._unlock(scene.index)
            for v in self.scene_vocab.get(scene.index, []):
                if v.lemma in known:
                    continue
                if self.statuses.get(v.lemma, NEW) == NEW:
                    self.study.set_status(v.lemma, LEARNING)
                    self.statuses[v.lemma] = LEARNING
                self.add_card(v.lemma, v.reading, v.meaning, v.example, quiet=True)
            self._render(force=True)
            if self.mp:
                self.mp.play()


def logs_dir() -> Path:
    from ..config import data_dir

    p = data_dir() / "logs"
    p.mkdir(exist_ok=True)
    return p


def _alive(obj) -> bool:
    if obj is None:
        return False
    try:
        import shiboken6

        return shiboken6.isValid(obj)
    except ImportError:
        return True


_monitor_started = False


def _start_stall_monitor():
    """If the interface thread stops responding for >3 s, dump every thread's Python stack to logs/stalls.log.

    Uses faulthandler's C-level watchdog, re-armed by a heartbeat on the interface thread. (Reading another
    thread's frames from Python with sys._current_frames() while it runs can crash the interpreter.)
    """
    global _monitor_started
    if _monitor_started:
        return
    _monitor_started = True
    import faulthandler
    import time

    log = open(logs_dir() / "stalls.log", "a", encoding="utf-8")
    log.write(f"--- session {time.strftime('%Y-%m-%d %H:%M:%S')}: stacks below mean the interface froze >3 s\n")
    log.flush()

    def beat():
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(3.0, repeat=False, file=log)

    timer = QTimer()
    timer.timeout.connect(beat)
    timer.start(500)
    beat()
    _start_stall_monitor.state = (timer, log)  # keep alive


AUDIO_LANGS = {"ja": "jpn,ja,jp,japanese", "en": "eng,en,english"}  # for VLC's :audio-language
AUDIO_WORDS = {"ja": ("japanese", "jpn", "日本語"), "en": ("english", "eng")}


def _track_label(name: str) -> str:
    """VLC's 'English Dub - [English]' -> 'English Dub'; 'Track 2 - [Japanese]' -> 'Japanese'."""
    m = re.match(r"^(.*?)\s*-\s*\[(.*?)\]$", name)
    if not m:
        return name
    title, lang = m.group(1).strip(), m.group(2).strip()
    return lang if not title or re.fullmatch(r"Track \d+", title) else title


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
