"""Look and feel for the Qt interface: one dark palette, fonts, icons and the application stylesheet."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QToolButton, QWidget

BG = "#0e1014"  # window
SURFACE = "#15181f"  # panels
RAISED = "#1c2029"  # cards, inputs
LINE = "#272c37"  # borders
TEXT = "#e9ebf1"
MUTED = "#8a92a6"
FAINT = "#5b6273"
ACCENT = "#7c8cff"
ACCENT_DIM = "#3a4380"
TEAL = "#4fd1c5"
AMBER = "#ffb454"
DANGER = "#ff6b6b"
MT = "#a6d9ff"
ASR = "#ffe9a6"
SUB_BG = "#101218"

# Segoe Fluent Icons (Windows 11), falling back to Segoe MDL2 Assets (Windows 10)
ICONS = {
    "play": "", "pause": "", "prev": "", "next": "", "replay": "",
    "volume": "", "mute": "", "fullscreen": "", "player": "", "subtitles": "",
    "review": "", "settings": "", "open": "", "folder": "", "export": "",
    "search": "", "speak": "", "check": "", "close": "", "lock": "",
    "unlock": "", "book": "", "add": "", "info": "", "sync": "",
}


def _first_family(candidates: list[str]) -> str:
    fams = set(QFontDatabase.families())
    return next((f for f in candidates if f in fams), candidates[-1])


class Fonts:
    ui = jp = icon = ""

    @classmethod
    def load(cls):
        cls.ui = _first_family(["Segoe UI Variable Text", "Segoe UI", "Inter", "Arial"])
        cls.display = _first_family(["Segoe UI Variable Display", "Segoe UI Semibold", "Segoe UI", "Arial"])
        cls.jp = _first_family(["Yu Gothic UI", "Meiryo", "Noto Sans JP", "Hiragino Sans"])
        cls.icon = _first_family(["Segoe Fluent Icons", "Segoe MDL2 Assets", "Segoe UI Symbol"])


def font(family: str, px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(family)
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


_glyph_cache: dict = {}


def glyph(name: str, px: int = 18, color: str = TEXT) -> QIcon:
    """An icon drawn from the icon font (stylesheets can't override it, unlike a font set on a button)."""
    key = (name, px, color)
    if key not in _glyph_cache:
        scale = 3
        pm = QPixmap(px * scale, px * scale)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        f = QFont(Fonts.icon)
        f.setPixelSize(px * scale)
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(QRectF(0, 0, px * scale, px * scale), Qt.AlignmentFlag.AlignCenter, ICONS.get(name, name))
        p.end()
        pm.setDevicePixelRatio(scale)
        _glyph_cache[key] = QIcon(pm)
    return _glyph_cache[key]


def icon_button(name: str, tip: str = "", size: int = 16, checkable: bool = False, cls: str = "icon") -> QToolButton:
    b = QToolButton()
    b.setIcon(glyph(name, size, "#0b0d12" if cls == "play" else TEXT))
    b.setIconSize(QSize(size, size))
    b.setToolTip(tip)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCheckable(checkable)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setProperty("class", cls)
    return b


def shadow(w: QWidget, blur: int = 28, alpha: int = 150, dy: int = 6):
    eff = QGraphicsDropShadowEffect(w)
    eff.setBlurRadius(blur)
    eff.setColor(QColor(0, 0, 0, alpha))
    eff.setOffset(0, dy)
    w.setGraphicsEffect(eff)


def apply(app: QApplication):
    Fonts.load()
    app.setStyle("Fusion")
    pal = QPalette()
    for role, c in ((QPalette.ColorRole.Window, BG), (QPalette.ColorRole.Base, RAISED),
                    (QPalette.ColorRole.AlternateBase, SURFACE), (QPalette.ColorRole.Text, TEXT),
                    (QPalette.ColorRole.WindowText, TEXT), (QPalette.ColorRole.Button, RAISED),
                    (QPalette.ColorRole.ButtonText, TEXT), (QPalette.ColorRole.Highlight, ACCENT),
                    (QPalette.ColorRole.HighlightedText, "#ffffff"), (QPalette.ColorRole.ToolTipBase, RAISED),
                    (QPalette.ColorRole.ToolTipText, TEXT), (QPalette.ColorRole.PlaceholderText, FAINT)):
        pal.setColor(role, QColor(c))
    app.setPalette(pal)
    app.setFont(font(Fonts.ui, 13))
    app.setStyleSheet(STYLESHEET.format(**globals(), ui=Fonts.ui, jp=Fonts.jp, icon=Fonts.icon, display=Fonts.display))


STYLESHEET = """
QWidget {{ color: {TEXT}; font-family: "{ui}"; }}
QMainWindow, #page {{ background: {BG}; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE}; padding: 5px 8px; border-radius: 6px; }}

/* navigation rail */
#rail {{ background: {SURFACE}; border-right: 1px solid {LINE}; }}
#rail QToolButton {{ background: transparent; border: none; border-radius: 12px; color: {MUTED};
                     padding: 6px 2px; font-size: 11px; }}
#rail QToolButton:hover {{ background: {RAISED}; color: {TEXT}; }}
#rail QToolButton:checked {{ background: {ACCENT_DIM}; color: #ffffff; }}
#brand {{ color: {ACCENT}; font-family: "{display}"; font-size: 15px; font-weight: 700; }}

/* generic surfaces */
#card {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 12px; }}
#subpanel {{ background: {SUB_BG}; border-top: 1px solid {LINE}; }}
#controls {{ background: {SURFACE}; border-top: 1px solid {LINE}; }}
#sidebar {{ background: {SURFACE}; border-left: 1px solid {LINE}; }}
QLabel#h1 {{ font-family: "{display}"; font-size: 22px; font-weight: 600; }}
QLabel#h2 {{ font-family: "{display}"; font-size: 15px; font-weight: 600; color: {TEXT}; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#faint {{ color: {FAINT}; font-size: 12px; }}

/* buttons */
QPushButton {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 8px; padding: 7px 14px; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:pressed {{ background: {LINE}; }}
QPushButton:disabled {{ color: {FAINT}; border-color: {LINE}; }}
QPushButton[class="primary"] {{ background: {ACCENT}; color: #0b0d12; border: none; font-weight: 600; }}
QPushButton[class="primary"]:hover {{ background: #95a2ff; }}
QPushButton[class="ghost"] {{ background: transparent; border: none; color: {MUTED}; }}
QPushButton[class="ghost"]:hover {{ color: {TEXT}; }}
QToolButton[class="icon"] {{ background: transparent; border: none; border-radius: 8px; color: {TEXT}; padding: 6px; }}
QToolButton[class="icon"]:hover {{ background: {RAISED}; }}
QToolButton[class="play"] {{ background: {ACCENT}; color: #0b0d12; border: none; border-radius: 22px;
                             min-width: 44px; max-width: 44px; min-height: 44px; max-height: 44px; }}
QToolButton[class="play"]:hover {{ background: #95a2ff; }}
QToolButton[class="chip"] {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 13px; color: {MUTED};
                             padding: 3px 11px; font-family: "{ui}"; font-size: 12px; }}
QToolButton[class="chip"]:hover {{ color: {TEXT}; border-color: {FAINT}; }}
QToolButton[class="chip"]:checked {{ background: {ACCENT_DIM}; border-color: {ACCENT}; color: #ffffff; }}

/* inputs */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextBrowser, QTextEdit {{
    background: {RAISED}; border: 1px solid {LINE}; border-radius: 8px; padding: 6px 8px;
    selection-background-color: {ACCENT}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}
QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid {LINE}; selection-background-color: {ACCENT_DIM}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {FAINT}; background: {RAISED}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QGroupBox {{ border: 1px solid {LINE}; border-radius: 10px; margin-top: 14px; padding: 12px 10px 10px 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {MUTED}; }}

/* sliders */
QSlider::groove:horizontal {{ height: 4px; background: {LINE}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: #ffffff; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}
QSlider#seek::groove:horizontal {{ height: 5px; }}
QSlider#seek::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}

/* lists, tabs, scrollbars */
QTreeWidget, QListWidget {{ background: transparent; border: none; outline: none; }}
QTreeWidget::item, QListWidget::item {{ padding: 5px 4px; border-radius: 6px; }}
QTreeWidget::item:selected, QListWidget::item:selected {{ background: {ACCENT_DIM}; color: #ffffff; }}
QTreeWidget::item:hover {{ background: {RAISED}; }}
QHeaderView::section {{ background: transparent; color: {FAINT}; border: none; padding: 4px; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: {RAISED}; color: {MUTED}; padding: 7px 16px; border: 1px solid {LINE}; }}
QTabBar::tab:first {{ border-top-left-radius: 8px; border-bottom-left-radius: 8px; }}
QTabBar::tab:last {{ border-top-right-radius: 8px; border-bottom-right-radius: 8px; }}
QTabBar::tab:selected {{ background: {ACCENT_DIM}; color: #ffffff; border-color: {ACCENT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar:horizontal {{ height: 0; }}
QProgressBar {{ background: {RAISED}; border: none; border-radius: 4px; height: 8px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QSplitter::handle {{ background: {LINE}; }}

/* floating cards */
#wordcard, #popup {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 12px; }}
#statusbar {{ color: {MUTED}; font-size: 12px; background: {SURFACE}; border-top: 1px solid {LINE}; }}
"""
