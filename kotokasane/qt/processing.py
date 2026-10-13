"""The 'working on it' screen: a chainsaw pup sawing through lines of text while a video is prepared.

The rows it cuts are the real progress log (plus a few Japanese phrases while it waits), so the
animation doubles as the status display. Characters split in two where the blade passes and tumble
away; sparks fly off the bar. Everything is drawn with QPainter at ~60 fps.
"""

from __future__ import annotations

import math
import random

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

from . import theme as T
from .theme import Fonts, font

FILLERS = ["字幕を斬る！", "チェンソー、起動", "タイミングを合わせています", "日本語と英語、重ねます", "言重ね",
           "もうすぐです…", "セリフを探しています", "ふりがなを準備中"]

S = 1.3  # pup scale; the bar's tip sits at x + BLADE
BLADE = 148 * S
ORANGE, ORANGE_DARK, ORANGE_LIGHT = QColor("#ff8a2a"), QColor("#c95f14"), QColor("#ffb066")
STEEL, STEEL_DARK = QColor("#d5dae3"), QColor("#7b8494")


class _Piece:
    __slots__ = ("path", "x", "y", "vx", "vy", "angle", "spin", "half", "life", "color", "w", "h")


class _Spark:
    __slots__ = ("x", "y", "vx", "vy", "life", "size")


class _Puff:
    __slots__ = ("x", "y", "vx", "vy", "life", "r")


class ProcessingView(QWidget):
    show_log = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(300)
        self.title = ""
        self.status = ""
        self.progress: float | None = None  # 0..1 or None = indeterminate
        self.error = ""
        self.queue: list[str] = []
        self.rows: list[dict] = []  # {"text", "chars": [(ch, x, w, alive)], "y"}
        self.pieces: list[_Piece] = []
        self.sparks: list[_Spark] = []
        self.puffs: list[_Puff] = []
        self.dashing = False
        self.pup_x = 0.0
        self.t = 0.0
        self.shake = 0.0
        self.cutting = False
        self.f_row = font(Fonts.jp, 30, QFont.Weight.Bold)
        self.f_title = font(Fonts.display, 22, QFont.Weight.DemiBold)
        self.f_status = font(Fonts.ui, 13)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._step)
        self.setMouseTracking(True)
        self._link_rect = QRectF()

    # ------------------------------------------------------------------------- control

    def start(self, title: str):
        self.title, self.status, self.error, self.progress = title, "Starting…", "", None
        self.queue, self.rows, self.pieces, self.sparks = [], [], [], []
        self.pup_x = -BLADE - 40
        for text in ("字幕を探しています", "動画を解析中…"):
            self.queue.append(text)
        self._next_row()
        self.timer.start(16)

    def feed(self, message: str):
        """A log line from the pipeline: becomes the status and a row to saw through."""
        lines = [ln for ln in message.splitlines() if ln.strip()]
        msg = " ".join(lines[0].split()) if lines else ""
        if not msg:
            return
        self.status = msg
        if len(self.queue) < 6:
            self.queue.append(msg if len(msg) <= 46 else msg[:44] + "…")

    def set_progress(self, f: float | None):
        self.progress = f

    def fail(self, error: str):
        self.error = error or "Something went wrong"
        self.status = ""

    def stop(self):
        self.timer.stop()

    # ---------------------------------------------------------------------- simulation

    def _lane_y(self) -> float:
        return self.height() * 0.46

    def _next_row(self):
        text = self.queue.pop(0) if self.queue else random.choice(FILLERS)
        m = QFontMetricsF(self.f_row)
        total = m.horizontalAdvance(text)
        x = (self.width() - total) / 2 if self.width() > total + 80 else 40
        chars = []
        for ch in text:
            w = m.horizontalAdvance(ch)
            chars.append([ch, x, w, True])
            x += w
        # older rows drift up out of the way
        for r in self.rows:
            r["target"] -= m.height() * 1.25
        self.rows.append({"text": text, "chars": chars, "y": self._lane_y() + 60, "target": self._lane_y()})
        self.rows = [r for r in self.rows if r["target"] > -60][-4:]

    def _cut(self, row, c):
        ch, x, w, _ = c
        c[3] = False
        m = QFontMetricsF(self.f_row)
        base = row["y"]
        path = QPainterPath()
        path.addText(QPointF(0, 0), self.f_row, ch)
        for half in (0, 1):  # top and bottom halves fly apart
            p = _Piece()
            p.path, p.x, p.y, p.half = path, x, base, half
            p.w, p.h = w, m.ascent()
            p.vx = random.uniform(40, 160) + (60 if half else 0)
            p.vy = -random.uniform(160, 300) if half == 0 else random.uniform(-60, 40)
            p.angle, p.spin = 0.0, random.uniform(-360, 360)
            p.life = 1.6
            p.color = QColor(T.TEXT) if random.random() > 0.25 else QColor(T.ACCENT)
            self.pieces.append(p)
        for _ in range(7):
            self._spark(x, base - m.ascent() * 0.4)
        self.shake = 2.5

    def _spark(self, x, y):
        s = _Spark()
        s.x, s.y = x, y
        a = random.uniform(-2.6, -0.4)
        sp = random.uniform(120, 420)
        s.vx, s.vy = math.cos(a) * sp, math.sin(a) * sp
        s.life, s.size = random.uniform(0.3, 0.7), random.uniform(1.6, 3.0)
        self.sparks.append(s)

    def _step(self):
        if not self.isVisible():
            return
        dt = 0.016
        self.t += dt
        for r in self.rows:
            r["y"] += (r["target"] - r["y"]) * min(1.0, dt * 8)
        row = self.rows[-1] if self.rows else None
        if not self.error:
            blade_tip = self.pup_x + BLADE
            first = next((c for c in row["chars"] if c[3]), None) if row else None
            # dash over open ground, slow down to saw
            self.dashing = not (first is not None and blade_tip > first[1] - 30)
            self.pup_x += (520 if self.dashing else 230) * dt
            if row and random.random() < (0.5 if self.cutting else 0.18):  # exhaust from the engine block
                mid = row["y"] - QFontMetricsF(self.f_row).ascent() * 0.42
                u = _Puff()
                u.x, u.y = self.pup_x + 54 * S, mid - 8 * S
                u.vx, u.vy = random.uniform(-90, -40), random.uniform(-50, -20)
                u.life, u.r = 0.9, random.uniform(3, 6)
                self.puffs.append(u)
            self.cutting = False
            if row:
                for c in row["chars"]:
                    if c[3] and blade_tip >= c[1] + c[2] * 0.5:
                        self._cut(row, c)
                    if c[3] and blade_tip > c[1] - 14:
                        self.cutting = True
                if self.cutting and random.random() < 0.6:
                    self._spark(blade_tip, row["y"] - QFontMetricsF(self.f_row).ascent() * 0.42)
                last = row["chars"][-1] if row["chars"] else None
                if last is None or (not last[3] and self.pup_x > last[1] + 40):
                    self._next_row()
                    self.pup_x = -BLADE - 40
        g = 900
        for p in self.pieces:
            p.vy += g * dt
            p.x += p.vx * dt
            p.y += p.vy * dt
            p.angle += p.spin * dt
            p.life -= dt
        self.pieces = [p for p in self.pieces if p.life > 0 and p.y < self.height() + 80]
        for s in self.sparks:
            s.vy += 600 * dt
            s.x += s.vx * dt
            s.y += s.vy * dt
            s.life -= dt
        self.sparks = [s for s in self.sparks if s.life > 0]
        for u in self.puffs:
            u.x += u.vx * dt
            u.y += u.vy * dt
            u.r += 14 * dt
            u.life -= dt
        self.puffs = [u for u in self.puffs if u.life > 0]
        self.shake *= 0.85
        self.update()

    # ----------------------------------------------------------------------- painting

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        bg = QLinearGradient(0, 0, 0, h)
        bg.setColorAt(0, QColor("#0d0f15"))
        bg.setColorAt(1, QColor("#141824"))
        p.fillRect(self.rect(), bg)
        glow = QRadialGradient(QPointF(w / 2, h * 0.46), max(w, h) * 0.45)
        glow.setColorAt(0, QColor(124, 140, 255, 38))
        glow.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), glow)
        if self.shake > 0.2:
            p.translate(random.uniform(-self.shake, self.shake), random.uniform(-self.shake, self.shake))

        # rows of text (older ones fade as they rise)
        lane = self._lane_y()
        p.setFont(self.f_row)
        for r in self.rows:
            fade = max(0.0, min(1.0, 1 - (lane - r["y"]) / 260))
            for ch, x, cw, alive in r["chars"]:
                if alive:
                    col = QColor(T.TEXT)
                    col.setAlphaF(0.25 + 0.75 * fade if r is self.rows[-1] else 0.18 * fade + 0.07)
                    p.setPen(col)
                    p.drawText(QPointF(x, r["y"]), ch)
        # flying halves
        for pc in self.pieces:
            p.save()
            p.translate(pc.x + pc.w / 2, pc.y - pc.h / 2)
            p.rotate(pc.angle)
            clip = QRectF(-pc.w * 2, -pc.h * 2, pc.w * 4, pc.h * 2) if pc.half == 0 else QRectF(-pc.w * 2, 0, pc.w * 4, pc.h * 2)
            p.setClipRect(clip)
            col = QColor(pc.color)
            col.setAlphaF(max(0.0, min(1.0, pc.life / 0.8)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.translate(-pc.w / 2, pc.h / 2)
            p.drawPath(pc.path)
            p.restore()
        # exhaust
        p.setPen(Qt.PenStyle.NoPen)
        for u in self.puffs:
            p.setBrush(QColor(150, 158, 175, int(90 * max(0.0, u.life / 0.9))))
            p.drawEllipse(QPointF(u.x, u.y), u.r, u.r)
        # the pup
        if not self.error and self.rows:
            mid = self.rows[-1]["y"] - QFontMetricsF(self.f_row).ascent() * 0.42  # blade through mid-glyph
            self._draw_pup(p, self.pup_x, mid - 4.5 * S)
        # sparks
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)  # sparks glow where they overlap
        for s in self.sparks:
            a = max(0.0, min(1.0, s.life / 0.5))
            col = QColor(255, 170 + int(80 * a), 60 + int(120 * a), int(255 * a))
            p.setPen(QPen(col, s.size, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(s.x, s.y), QPointF(s.x - s.vx * 0.03, s.y - s.vy * 0.03))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.resetTransform()

        # title, status, progress
        p.setPen(QColor(T.TEXT))
        p.setFont(self.f_title)
        p.drawText(QRectF(0, h * 0.10, w, 40), Qt.AlignmentFlag.AlignCenter, self.title)
        y = h * 0.74
        if self.error:
            p.setPen(QColor(T.DANGER))
            p.setFont(font(Fonts.ui, 15, QFont.Weight.DemiBold))
            p.drawText(QRectF(40, y, w - 80, 26), Qt.AlignmentFlag.AlignCenter, "Couldn't prepare this video")
            p.setPen(QColor(T.MUTED))
            p.setFont(self.f_status)
            p.drawText(QRectF(40, y + 30, w - 80, 40), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.error)
            self._link_rect = QRectF(w / 2 - 80, y + 78, 160, 28)
            p.setPen(QColor(T.ACCENT))
            p.drawText(self._link_rect, Qt.AlignmentFlag.AlignCenter, "Show the full log →")
            return
        p.setPen(QColor(T.MUTED))
        p.setFont(self.f_status)
        p.drawText(QRectF(40, y, w - 80, 24), Qt.AlignmentFlag.AlignCenter, self.status)
        bar = QRectF(w / 2 - 170, y + 34, 340, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T.LINE))
        p.drawRoundedRect(bar, 3, 3)
        p.setBrush(QColor(T.ACCENT))
        if self.progress is None:
            span = bar.width() * 0.28
            pos = (math.sin(self.t * 2.2) * 0.5 + 0.5) * (bar.width() - span)
            p.drawRoundedRect(QRectF(bar.left() + pos, bar.top(), span, bar.height()), 3, 3)
        else:
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * max(0.02, self.progress), bar.height()), 3, 3)

    def _draw_pup(self, p: QPainter, x: float, top: float):
        """An orange devil-pup with a chainsaw growing out of its head (original drawing, homage)."""
        t = self.t
        bob = math.sin(t * 22) * 2.2
        p.save()
        p.translate(x, top + bob)
        p.scale(S, S)
        if self.dashing:  # speed lines
            p.setPen(QPen(QColor(255, 255, 255, 60), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for i, ly in enumerate((14, 26, 38)):
                ln = 26 + 14 * math.sin(t * 30 + i * 2)
                p.drawLine(QPointF(-12 - ln, ly), QPointF(-12, ly))
        outline = QPen(ORANGE_DARK, 2.2)
        # tail (wagging)
        wag = math.sin(t * 18) * 10
        tail = QPainterPath(QPointF(6, 26))
        tail.cubicTo(-10, 18 + wag, -18, 4 + wag, -14, -2 + wag)
        p.setPen(QPen(ORANGE_DARK, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(tail)
        p.setPen(QPen(ORANGE, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(tail)
        # the pull-cord handle on the end of the tail
        p.setPen(QPen(QColor("#1e2129"), 1.4))
        p.setBrush(QColor("#3a3f4b"))
        p.save()
        p.translate(-14, -2 + wag)
        p.rotate(-20 + wag * 2)
        p.drawRoundedRect(QRectF(-8, -9, 16, 7), 3, 3)
        p.restore()
        # legs (run cycle)
        p.setPen(outline)
        p.setBrush(ORANGE_DARK)
        for i, lx in enumerate((14, 26, 52, 64)):
            phase = math.sin(t * 22 + (0 if i % 2 else math.pi))
            p.drawRoundedRect(QRectF(lx, 40 + phase * 3, 9, 14 - phase * 3), 4, 4)
        # body
        body = QLinearGradient(0, 0, 0, 50)
        body.setColorAt(0, ORANGE_LIGHT)
        body.setColorAt(1, ORANGE)
        p.setBrush(body)
        p.drawRoundedRect(QRectF(4, 6, 82, 44), 22, 22)
        # little ears / horns
        for ex in (60, 76):
            ear = QPainterPath(QPointF(ex - 6, 10))
            ear.lineTo(ex, -3)
            ear.lineTo(ex + 6, 10)
            p.drawPath(ear)
        # chainsaw: engine block on the head, bar sticking out forward
        p.setBrush(QColor("#3a3f4b"))
        p.setPen(QPen(QColor("#1e2129"), 1.6))
        p.drawRoundedRect(QRectF(52, -6, 26, 18), 5, 5)
        bar = QRectF(70, -2, 78, 13)
        grad = QLinearGradient(0, bar.top(), 0, bar.bottom())
        grad.setColorAt(0, STEEL)
        grad.setColorAt(1, STEEL_DARK)
        p.setBrush(grad)
        p.drawRoundedRect(bar, 6.5, 6.5)
        # moving chain teeth along the bar edge
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2a2e37"))
        speed = 120 if self.cutting else 60
        off = (t * speed) % 8
        tx = bar.left() + 4 - off
        while tx < bar.right() - 6:
            if tx > bar.left() + 2:
                for ty, d in ((bar.top(), -1), (bar.bottom(), 1)):
                    tooth = QPainterPath(QPointF(tx, ty))
                    tooth.lineTo(tx + 3, ty + 3.5 * d)
                    tooth.lineTo(tx + 6, ty)
                    p.drawPath(tooth)
            tx += 8
        # face: eyes and a toothy grin at the front
        p.setBrush(QColor("#ffffff"))
        p.setPen(QPen(ORANGE_DARK, 1.2))
        p.drawEllipse(QPointF(70, 22), 4.2, 4.2)
        p.setBrush(QColor("#121212"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(71.2, 22.4), 2.1, 2.1)
        mouth = QPainterPath(QPointF(66, 33))
        mouth.quadTo(76, 42, 86, 32)
        p.setPen(QPen(QColor("#5a2a08"), 1.8))
        p.setBrush(QColor("#5a2a08"))
        p.drawPath(mouth)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff"))
        for i in range(4):
            mx = 69 + i * 4.2
            tooth = QPainterPath(QPointF(mx, 33.5))
            tooth.lineTo(mx + 2, 37.5)
            tooth.lineTo(mx + 4, 33.5)
            p.drawPath(tooth)
        p.restore()

    # ------------------------------------------------------------------------- mouse

    def mousePressEvent(self, e):
        if self.error and self._link_rect.contains(e.position()):
            self.show_log.emit()

    def mouseMoveEvent(self, e):
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.error and self._link_rect.contains(e.position())
                       else Qt.CursorShape.ArrowCursor)
