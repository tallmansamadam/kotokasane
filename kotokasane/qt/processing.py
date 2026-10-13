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

S = 1.7  # pup scale; the bar's tip sits at x + BLADE
BAR_Y, BAR_LEN = 9.0, 76.0  # chainsaw bar centre line and length (pup units)
BLADE = (80 + BAR_LEN) * S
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
                u.x, u.y = self.pup_x + 2 * S, mid + 14 * S  # exhaust out the back, by the cord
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
            self._draw_pup(p, self.pup_x, mid - BAR_Y * S)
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
        """Pochita-style chainsaw devil dog (fan homage, drawn in code): an orange loaf with a big round head,
        a chainsaw bar out of the forehead, shiny black eyes, an open grin with its tongue out, stubby legs,
        and a tail that ends in the starter cord's T-grip. Local units; the bar runs along y = BAR_Y."""
        t = self.t
        run = math.sin(t * 22)
        bob = abs(run) * -3.0
        p.save()
        p.translate(x, top + bob)
        p.scale(S, S)
        if self.dashing:  # speed lines
            p.setPen(QPen(QColor(255, 255, 255, 60), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for i, ly in enumerate((18, 30, 42)):
                ln = 26 + 14 * math.sin(t * 30 + i * 2)
                p.drawLine(QPointF(-34 - ln, ly), QPointF(-34, ly))
        outline = QPen(ORANGE_DARK, 2.2)
        outline.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

        # tail -> starter cord -> T-grip, swinging as it runs
        wag = math.sin(t * 16) * 7
        p.setPen(QPen(ORANGE_DARK, 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(6, 30), QPointF(-4, 26))
        p.setPen(QPen(ORANGE, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(6, 30), QPointF(-4, 26))
        cord = QPainterPath(QPointF(-4, 26))
        cord.cubicTo(-12, 22 + wag, -18, 30 - wag, -24, 24 + wag)
        p.setPen(QPen(QColor("#2b2f38"), 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(cord)
        p.save()
        p.translate(-24, 24 + wag)
        p.rotate(70 + wag * 3)
        p.setPen(QPen(QColor("#111318"), 1.2))
        p.setBrush(QColor("#2b2f38"))
        p.drawRoundedRect(QRectF(-9, -2.5, 18, 5), 2.5, 2.5)  # the grip
        p.drawRect(QRectF(-1.2, 0, 2.4, 5))  # its stem
        p.restore()

        # stubby legs (two pairs, out of phase)
        p.setPen(outline)
        p.setBrush(ORANGE_DARK)
        for i, lx in enumerate((8, 22, 50, 64)):
            ph = run if i % 2 else -run
            p.drawRoundedRect(QRectF(lx + ph * 2.5, 44, 10, 12 - max(0.0, ph) * 3), 4.5, 4.5)

        # one loaf: body and big round head with no neck
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0, 14, 70, 36), 18, 18)
        head = QPainterPath()
        head.addEllipse(QRectF(40, -2, 54, 50))
        shape = shape.united(head)
        fill = QRadialGradient(QPointF(62, 10), 70)
        fill.setColorAt(0, ORANGE_LIGHT)
        fill.setColorAt(1, ORANGE)
        p.setPen(outline)
        p.setBrush(fill)
        p.drawPath(shape)

        # the chainsaw out of the forehead: a guard plate sunk into the head, then the bar
        p.setPen(QPen(QColor("#5c6370"), 1.4))
        p.setBrush(QColor("#9aa2b1"))
        p.drawRoundedRect(QRectF(70, BAR_Y - 9, 14, 18), 4, 4)
        bar = QRectF(80, BAR_Y - 7, BAR_LEN, 14)
        grad = QLinearGradient(0, bar.top(), 0, bar.bottom())
        grad.setColorAt(0, STEEL)
        grad.setColorAt(1, STEEL_DARK)
        p.setPen(QPen(QColor("#4d5462"), 1.2))
        p.setBrush(grad)
        p.drawRoundedRect(bar, 7, 7)
        p.setPen(QPen(QColor(255, 255, 255, 90), 1.2))  # sheen
        p.drawLine(QPointF(bar.left() + 6, bar.top() + 3.5), QPointF(bar.right() - 9, bar.top() + 3.5))
        p.setPen(Qt.PenStyle.NoPen)  # chain teeth running around the edge
        p.setBrush(QColor("#2a2e37"))
        off = (t * (130 if self.cutting else 70)) % 8
        tx = bar.left() + 4 + off
        while tx < bar.right() - 8:
            for ty, d in ((bar.top(), -1), (bar.bottom(), 1)):
                tooth = QPainterPath(QPointF(tx, ty))
                tooth.lineTo(tx + 2, ty + 3.8 * d)
                tooth.lineTo(tx + 6, ty)
                p.drawPath(tooth)
            tx += 8
        nose = QPainterPath(QPointF(bar.right() - 3, bar.top() - 1))  # teeth around the rounded tip
        nose.arcTo(QRectF(bar.right() - 11, bar.top() - 3, 14, bar.height() + 6), 90, -180)
        p.setPen(QPen(QColor("#2a2e37"), 2, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(nose)

        # face: big shiny black eyes
        for ex, ey, r in ((70, 24, 5.6), (85, 23, 5.0)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#141414"))
            p.drawEllipse(QPointF(ex, ey), r, r * 1.08)
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(ex + r * 0.3, ey - r * 0.35), r * 0.36, r * 0.36)
        # wide open grin with jagged teeth and the tongue hanging out
        mouth = QPainterPath(QPointF(64, 33))
        mouth.quadTo(78, 31, 93, 30)
        mouth.quadTo(88, 46, 76, 46)
        mouth.quadTo(66, 44, 64, 33)
        p.setPen(QPen(QColor("#6b2a06"), 1.6))
        p.setBrush(QColor("#3a0f0a"))
        p.drawPath(mouth)
        p.save()
        p.setClipPath(mouth)
        lick = math.sin(t * 9) * 1.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ff7a9a"))
        p.drawEllipse(QRectF(72, 39 + lick, 16, 12))
        p.setBrush(QColor("#ffffff"))
        for i in range(6):  # top teeth
            mx = 65.5 + i * 4.4
            tooth = QPainterPath(QPointF(mx, 31))
            tooth.lineTo(mx + 2.2, 36.5)
            tooth.lineTo(mx + 4.4, 31)
            p.drawPath(tooth)
        p.restore()
        # the tongue flops out past the lip
        p.setPen(QPen(QColor("#d94f72"), 1.1))
        p.setBrush(QColor("#ff7a9a"))
        tongue = QPainterPath(QPointF(78, 45))
        tongue.quadTo(80, 53 + lick * 2, 85, 52 + lick * 2)
        tongue.quadTo(89, 50 + lick, 87, 44)
        p.drawPath(tongue)
        # blush
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 90, 60, 70))
        p.drawEllipse(QPointF(62, 32), 4.5, 2.6)
        p.restore()

    # ------------------------------------------------------------------------- mouse

    def mousePressEvent(self, e):
        if self.error and self._link_rect.contains(e.position()):
            self.show_log.emit()

    def mouseMoveEvent(self, e):
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.error and self._link_rect.contains(e.position())
                       else Qt.CursorShape.ArrowCursor)
