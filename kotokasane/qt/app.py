"""Kotokasane main window (Qt): navigation rail + Player, Subtitles, Review and Settings pages."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
                               QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QStackedWidget,
                               QToolButton, QVBoxLayout, QWidget)

from .. import dictionary as dictmod
from .. import handoff, pipeline, subs
from ..config import VERSION, Settings, cache_dir, data_dir, handoff_dir
from ..study import Study
from . import theme as T
from .player import PlayerPage, StudyLine, pos_legend
from .reader import ReadPage
from .processing import ProcessingView
from .theme import Fonts, font

VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".m4v", ".webm", ".mov", ".ts", ".m2ts", ".wmv", ".flv"}
SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt"}
VIDEO_FILTER = "Video (*.mkv *.mp4 *.avi *.m4v *.webm *.mov *.ts);;All files (*.*)"
SUB_FILTER = "Subtitles (*.srt *.ass *.ssa *.vtt);;All files (*.*)"


class _Invoker(QObject):
    run = Signal(object)

    def __init__(self):
        super().__init__()
        self.run.connect(lambda fn: fn())


def _page(title: str, subtitle: str = "") -> tuple[QWidget, QVBoxLayout]:
    w = QWidget()
    w.setObjectName("page")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(32, 26, 32, 26)
    lay.setSpacing(12)
    h = QLabel(title)
    h.setObjectName("h1")
    lay.addWidget(h)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("muted")
        s.setWordWrap(True)
        lay.addWidget(s)
    return w, lay


class MainWindow(QMainWindow):
    def __init__(self, video: str | None = None, start_ms: int = 0):
        super().__init__()
        self.setWindowTitle(f"Kotokasane {VERSION}")
        self.resize(1480, 920)
        self.setMinimumSize(1100, 700)
        self.setAcceptDrops(True)
        self.settings = Settings()
        self.study = Study()
        self._invoker = _Invoker()

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setCentralWidget(central)

        rail = QFrame()
        self.rail = rail
        rail.setObjectName("rail")
        rail.setFixedWidth(84)
        rl = QVBoxLayout(rail)
        rl.setContentsMargins(10, 14, 10, 14)
        rl.setSpacing(6)
        brand = QLabel("字幕")
        brand.setObjectName("brand")
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.setFont(font(Fonts.jp, 20, QFont.Weight.Bold))
        rl.addWidget(brand)
        rl.addSpacing(10)
        self.stack = QStackedWidget()
        self.player = PlayerPage(self, self.settings, self.study)
        self.builder = BuilderPage(self)
        self.review = ReviewPage(self)
        self.read = ReadPage(self)
        self.settings_page = SettingsPage(self)
        self.rail_group = QButtonGroup(self)
        for i, (icon, label, page) in enumerate((("player", "Player", self.player), ("subtitles", "Subtitles", self.builder),
                                                  ("review", "Review", self.review), ("book", "Read", self.read),
                                                  ("settings", "Settings", self.settings_page))):
            self.stack.addWidget(page)
            b = self._rail_button(icon, label)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, i=i: self.go(i))
            self.rail_group.addButton(b, i)
            rl.addWidget(b)
        self.processing = ProcessingView()  # page 4, no rail button: shown while a video is prepared
        self.processing.show_log.connect(lambda: self.go(1))
        self.stack.addWidget(self.processing)
        rl.addStretch()
        open_btn = self._rail_button("open", "Open")
        open_btn.setToolTip("Open a video (Ctrl+O)")
        open_btn.clicked.connect(lambda: self.open_video())
        rl.addWidget(open_btn)
        root.addWidget(rail)
        right = QVBoxLayout()
        right.setSpacing(0)
        right.addWidget(self.stack, 1)
        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("statusbar")
        self.status_lbl.setContentsMargins(12, 4, 12, 4)
        right.addWidget(self.status_lbl)
        root.addLayout(right, 1)
        self.go(0)

        QShortcut(QKeySequence("Ctrl+O"), self, activated=lambda: self.open_video())
        QShortcut(QKeySequence("F11"), self, activated=self.toggle_fullscreen)
        QShortcut(QKeySequence("Ctrl+P"), self, activated=self.toggle_pip)
        self.pip = False
        self._start_server()
        if video:
            QTimer.singleShot(300, lambda: self.open_video(video, start_ms))

    def _rail_button(self, icon: str, label: str) -> QToolButton:
        from PySide6.QtCore import QSize

        b = QToolButton()
        b.setIcon(T.glyph(icon, 20, T.TEXT))
        b.setIconSize(QSize(20, 20))
        b.setText(label)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        b.setFixedSize(64, 60)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return b

    # --------------------------------------------------------------------- plumbing

    def call(self, fn):
        """Run fn on the GUI thread (safe from worker threads)."""
        self._invoker.run.emit(fn)

    def status(self, text: str):
        self.call(lambda: self.status_lbl.setText(text))

    def cache_path(self, *parts) -> Path:
        return cache_dir().joinpath(*parts)

    @property
    def processing_index(self) -> int:
        return self.stack.indexOf(self.processing)

    def go(self, i: int):
        self.stack.setCurrentIndex(i)
        if self.rail_group.button(i):
            self.rail_group.button(i).setChecked(True)
        else:  # the processing page: no rail button lit
            self.rail_group.setExclusive(False)
            for b in self.rail_group.buttons():
                b.setChecked(False)
            self.rail_group.setExclusive(True)
        if i == 2:
            self.review.refresh()
        if i == 0:
            self.player.setFocus()

    def _start_server(self):
        try:
            from ..server import serve_in_thread

            self.server = serve_in_thread(self.settings, gui=self)
        except OSError:
            self.server = None

    # tk-compatible names used by the companion server
    def deiconify(self):
        self.showNormal()

    def lift(self):
        self.raise_()
        self.activateWindow()

    def toggle_pip(self):
        """Picture-in-picture: shrink to a corner, keep only video + subtitles, and stay above other windows.
        The window itself is reused (VLC draws into its video area; a new window would mean a new surface)."""
        self.pip = not self.pip
        if self.pip:
            if self.isFullScreen():
                self.showNormal()
            self._pre_pip = (self.saveGeometry(), self.isMaximized())
            self.go(0)
            self.rail.hide()
            self.status_lbl.hide()
            self.player.set_pip(True)
            self.setMinimumSize(320, 220)
            if self.isMaximized():
                self.showNormal()
            screen = self.screen().availableGeometry()
            w, h = int(self.settings.get("pip_w", 600)), int(self.settings.get("pip_h", 470))
            if not getattr(self.player, "has_video", True):  # a podcast: just a floating subtitle strip
                h = self.player.subs.height() + self.player.pip_bar.sizeHint().height() + 8
            self.resize(w, h)
            self.move(screen.right() - w - 24, screen.bottom() - h - 48)
            _topmost(self, True)
            self.status("Picture-in-picture: Ctrl+P to go back")
        else:
            if getattr(self.player, "has_video", True):
                self.settings["pip_w"], self.settings["pip_h"] = self.width(), self.height()
            _topmost(self, False)
            self.player.set_pip(False)
            self.rail.show()
            self.status_lbl.show()
            self.setMinimumSize(1100, 700)
            geo, maxed = getattr(self, "_pre_pip", (None, False))
            if geo is not None:
                self.restoreGeometry(geo)
            if maxed:
                self.showMaximized()

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    # ------------------------------------------------------------------------ files

    def open_video(self, path: str | None = None, start_ms: int = 0, extra: dict | None = None, transcribe: bool = False):
        """`transcribe`: audio with no subtitles anywhere (a podcast episode) - skip the subtitle search and
        transcribe the Japanese straight away."""
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Open video", "", VIDEO_FILTER)
        if not path:
            return
        self.builder.video.setText(path)
        hit = pipeline.cached(path)
        if hit and hit.tracks and not extra:
            self.play(path, hit, start_ms)
            return
        if transcribe:
            self.builder.run(path, extra=extra, then_play=True, start_ms=start_ms, online=False, asr="always")
        else:
            self.builder.run(path, extra=extra, then_play=True, start_ms=start_ms)

    def play(self, path, result: pipeline.BuildResult, start_ms=0):
        tl, nl = self.settings["target_lang"], self.settings["native_lang"]
        self.go(0)
        self.player.load(path, result.tracks.get(tl), result.tracks.get(nl), start_ms)
        self.status(f"{Path(path).name} — " + " · ".join(f"{k}: {v}" for k, v in result.sync.items()))

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        videos = [f for f in files if f.suffix.lower() in VIDEO_EXTS]
        extra = {}
        for f in (f for f in files if f.suffix.lower() in SUB_EXTS):
            try:
                lang = subs.load(f).lang
            except (OSError, ValueError):
                continue
            extra[self.settings["target_lang"] if lang == self.settings["target_lang"] else self.settings["native_lang"]] = str(f)
        if videos:
            self.open_video(str(videos[0]), extra=extra or None)
        elif extra and self.builder.video.text():
            self.open_video(self.builder.video.text(), extra=extra)
        elif extra:
            for k, v in extra.items():
                (self.builder.ja if k == self.settings["target_lang"] else self.builder.en).setText(v)
            self.go(1)
            self.status("Subtitle files set; now drop or choose the video")

    def closeEvent(self, e):
        try:
            if self.player.mp is not None:
                self.player.mp.stop()
        except Exception:
            pass
        if self.player.aligner is not None:
            self.player.aligner.close()
        self.settings.save()
        super().closeEvent(e)


# ------------------------------------------------------------------------------- builder


class BuilderPage(QWidget):
    def __init__(self, win: MainWindow):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        self.result: pipeline.BuildResult | None = None
        self.busy = False
        page, lay = _page("Subtitles", "Find, sync and merge Japanese + English subtitles, transcribe the Japanese audio, "
                                       "or export a video with both languages.")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(page)

        card = QFrame()
        card.setObjectName("card")
        form = QGridLayout(card)
        form.setContentsMargins(18, 16, 18, 16)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        self.video, self.title, self.episode, self.ja, self.en = (QLineEdit() for _ in range(5))
        self.video.setPlaceholderText("Drop a video anywhere in the window, or browse")
        self.title.setPlaceholderText("from the file name")
        self.episode.setPlaceholderText("auto")
        self.episode.setFixedWidth(90)
        self.ja.setPlaceholderText("optional: use this Japanese file")
        self.en.setPlaceholderText("optional: use this English file")
        rows = (("Video", self.video, VIDEO_FILTER), ("Japanese file", self.ja, SUB_FILTER), ("English file", self.en, SUB_FILTER))
        for r, (label, edit, filt) in enumerate(rows):
            form.addWidget(self._label(label), r, 0)
            form.addWidget(edit, r, 1, 1, 3)
            b = QPushButton("Browse")
            b.clicked.connect(lambda _=False, e=edit, f=filt: self._browse(e, f))
            form.addWidget(b, r, 4)
        form.addWidget(self._label("Title"), 3, 0)
        form.addWidget(self.title, 3, 1)
        form.addWidget(self._label("Episode"), 3, 2, Qt.AlignmentFlag.AlignRight)
        form.addWidget(self.episode, 3, 3)
        s = win.settings
        self.sync = QComboBox()
        self.sync.addItems(["auto", "audio", "reference", "none"])
        self.sync.setCurrentText(s["sync"])
        self.asr = QComboBox()
        self.asr.addItems(["fallback", "always", "off"])
        self.asr.setCurrentText(s["asr"])
        self.online = QCheckBox("Search online")
        self.online.setChecked(True)
        opts = QHBoxLayout()
        opts.addWidget(self._label("Sync to"))
        opts.addWidget(self.sync)
        opts.addSpacing(16)
        opts.addWidget(self._label("Transcribe Japanese audio"))
        opts.addWidget(self.asr)
        opts.addSpacing(16)
        opts.addWidget(self.online)
        opts.addStretch()
        form.addLayout(opts, 4, 0, 1, 5)
        form.setColumnStretch(1, 1)
        lay.addWidget(card)

        actions = QHBoxLayout()
        self.build_btn = QPushButton("Find, sync && build")
        self.build_btn.setProperty("class", "primary")
        self.build_btn.clicked.connect(lambda: self.run())
        actions.addWidget(self.build_btn)
        for label, fn in (("Play", self.play), ("Open in VLC", self.open_vlc), ("Show file", self.show_file)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            actions.addWidget(b)
        actions.addSpacing(16)
        for label, fn in (("Extract subtitles inside video", self.extract),
                          ("Export burned-in .mp4 + dual .mkv", lambda: self.export(True, True)),
                          ("Dual .mkv only", lambda: self.export(False, True))):
            b = QPushButton(label)
            b.clicked.connect(fn)
            actions.addWidget(b)
        actions.addStretch()
        lay.addLayout(actions)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(6)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        lay.addWidget(self.progress)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(font("Cascadia Mono" if "Cascadia Mono" in Fonts.ui or True else "Consolas", 12))
        lay.addWidget(self.log, 1)

        hand = QGroupBox("Manual translation through a Claude chat (no API key)")
        hl = QVBoxLayout(hand)
        self.handoff_lbl = QLabel("")
        self.handoff_lbl.setWordWrap(True)
        self.handoff_lbl.setObjectName("muted")
        hl.addWidget(self.handoff_lbl)
        hb = QHBoxLayout()
        for label, fn in (("Open handoff folder", lambda: os.startfile(handoff_dir())),
                          ("Copy instructions", self.copy_instructions), ("Rebuild with answers", lambda: self.run())):
            b = QPushButton(label)
            b.clicked.connect(fn)
            hb.addWidget(b)
        hb.addStretch()
        hl.addLayout(hb)
        lay.addWidget(hand)
        self._refresh_handoffs()

    def _label(self, text):
        lab = QLabel(text)
        lab.setObjectName("muted")
        return lab

    def _browse(self, edit, filt):
        p, _ = QFileDialog.getOpenFileName(self, "Choose file", "", filt)
        if p:
            edit.setText(p)

    def write(self, msg: str):
        def show():
            self.log.appendPlainText(msg)
            if self.win.processing.timer.isActive():
                self.win.processing.feed(msg)
        self.win.call(show)

    def _start(self, determinate=False):
        self.busy = True
        self.build_btn.setEnabled(False)
        self.log.clear()
        self.progress.setRange(0, 100 if determinate else 0)

    def _stop(self):
        self.busy = False
        self.build_btn.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._refresh_handoffs()

    def run(self, video: str | None = None, extra: dict | None = None, then_play=False, start_ms=0,
            online: bool | None = None, asr: str | None = None):
        if self.busy:
            return
        video = video or self.video.text().strip()
        if not video or not Path(video).exists():
            QMessageBox.warning(self, "Kotokasane", "Choose a video file first.")
            return
        s = self.win.settings
        s["sync"], s["asr"] = self.sync.currentText(), self.asr.currentText()
        s.save()
        extra = dict(extra or {})
        if self.ja.text():
            extra[s["target_lang"]] = self.ja.text()
        if self.en.text():
            extra[s["native_lang"]] = self.en.text()
        from ..providers import Query

        query = Query.from_video(video, (s["target_lang"], s["native_lang"]))
        if self.title.text().strip():
            query.title = self.title.text().strip()
        try:
            if self.episode.text().strip():
                query.episode = float(self.episode.text())
        except ValueError:
            pass
        self._start()
        anim = self.win.processing
        if then_play:  # opened/dropped a video: show the chainsaw pup instead of the form
            self.win.go(self.win.processing_index)
            anim.start(f"Preparing {Path(video).name}")
        else:
            self.win.go(1)

        def transcribing(f):
            self.win.status(f"Transcribing… {int(f * 100)}%")
            self.win.call(lambda: (anim.set_progress(f), setattr(anim, "status", f"Transcribing the Japanese audio… {int(f * 100)}%")))

        def work():
            try:
                settings = _Overlay(s, asr=asr) if asr else s  # one-off choice, not saved
                b = pipeline.Builder(settings, log=self.write, online=self.online.isChecked() if online is None else online)
                b.progress = transcribing
                res = b.build(video, query=query, extra_files=extra)
                self.win.call(lambda: self._done(res, then_play, start_ms))
            except Exception as e:
                import traceback

                self.write(traceback.format_exc())
                self.win.call(lambda: (self._stop(), self.summary.setText(f"Failed: {e}"),
                                       anim.fail(str(e)) if anim.timer.isActive() else None))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, res, then_play, start_ms):
        self._stop()
        self.win.processing.stop()
        self.result = res
        lines = []
        for lang, t in res.tracks.items():
            mt = sum(1 for c in t.cues if c.mt)
            lines.append(f"<b>{lang}</b> · {len(t.cues)} lines from {t.source}"
                         + (f" ({mt} machine translated)" if mt else "")
                         + f" <span style='color:{T.FAINT}'>· sync: {res.sync.get(lang, '')}</span>")
        if res.pending:
            lines.append(f"{len(res.pending)} translation job(s) waiting for a Claude chat (see below)")
        self.summary.setText("<br>".join(lines) or "No subtitles found.")
        if then_play and res.tracks:
            self.win.play(res.video, res, start_ms)
        elif then_play:
            self.win.go(1)  # nothing to play: show the log and summary

    def play(self):
        if self.result and self.result.tracks:
            self.win.play(self.result.video, self.result)
        elif self.video.text():
            self.win.open_video(self.video.text())

    def open_vlc(self):
        if self.result and self.result.output:
            exe = r"C:\Program Files\VideoLAN\VLC\vlc.exe"
            subprocess.Popen([exe if Path(exe).exists() else "vlc", self.result.video, f"--sub-file={self.result.output}"])

    def show_file(self):
        if self.result and self.result.output:
            subprocess.Popen(["explorer", "/select,", self.result.output])

    def _background(self, label, work, determinate=False):
        if self.busy:
            return
        self._start(determinate)

        def progress(f):
            self.win.call(lambda: self.progress.setValue(int(f * 100)))
            self.win.status(f"{label}… {int(f * 100)}%")

        def go():
            try:
                work(self.write, progress)
            except Exception as e:
                self.write(f"Failed: {e}")
            finally:
                self.win.call(self._stop)
                self.win.status(f"{label}: finished")

        threading.Thread(target=go, daemon=True).start()

    def extract(self):
        video = self.video.text().strip()
        if not video or not Path(video).exists():
            QMessageBox.warning(self, "Kotokasane", "Choose a video file first.")
            return
        from ..extract import extract

        def work(log, progress):
            log(Path(video).name)
            saved = [d for d in extract(video, log=log) if d.path]
            log(f"{len(saved)} file(s) next to the video." if saved else "Nothing to extract.")

        self._background("Extracting subtitles", work)

    def export(self, hard, soft):
        video = self.video.text().strip()
        if not video or not Path(video).exists():
            QMessageBox.warning(self, "Kotokasane", "Choose a video file first.")
            return
        from ..export import export

        s = self.win.settings

        def work(log, progress):
            res = self.result if self.result and self.result.video == video else pipeline.build(video, s, log=log)
            if not res.tracks:
                log("No subtitles to export. Build them first.")
                return
            out = export(video, res.tracks.get(s["target_lang"]), res.tracks.get(s["native_lang"]), s,
                         do_hardsub=hard, do_softsub=soft, log=log, progress=progress)
            for kind, path in out.items():
                log(f"{'Burned-in video' if kind == 'hardsub' else 'Dual-track mkv'}: {path}")

        self._background("Exporting", work, determinate=True)

    def _refresh_handoffs(self):
        waiting = []
        for meta in sorted(handoff_dir().glob("*.job.json")):
            info = json.loads(meta.read_text("utf-8"))
            if not meta.with_name(info["answer"]).exists():
                waiting.append(meta.name.replace(".job.json", ".srt"))
        self.handoff_lbl.setText(("Waiting: " + ", ".join(waiting) + ". Give each file to Claude, save the answer in "
                                  "the same folder, then Rebuild.") if waiting else
                                 "Set the translator to 'manual' in Settings to translate missing lines in a Claude chat.")

    def copy_instructions(self):
        jobs = [p for p in handoff_dir().glob("*.srt") if p.name.count(".") == 2 and "-to-" in p.name]
        if jobs:
            QApplication.clipboard().setText("\n\n".join(handoff.instructions(j) for j in jobs))
            self.win.status("Instructions copied")


# -------------------------------------------------------------------------------- review


class ReviewPage(QWidget):
    def __init__(self, win: MainWindow):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        self.cards, self.card, self.revealed, self.audio = [], None, False, None
        page, lay = _page("Review", "Spaced-repetition flashcards from the lines you mined.")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(page)
        top = QHBoxLayout()
        self.counts = QLabel("")
        self.counts.setObjectName("muted")
        top.addWidget(self.counts)
        top.addStretch()
        start = QPushButton("Start review")
        start.setProperty("class", "primary")
        start.clicked.connect(self.start)
        top.addWidget(start)
        for label, fn in (("Voice-only audio", self.clean_audio), ("Export TSV…", self.export_tsv),
                          ("Send to Anki", self.export_anki)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            top.addWidget(b)
        lay.addLayout(top)
        self.area = QFrame()
        self.area.setObjectName("card")
        self.area_lay = QVBoxLayout(self.area)
        self.area_lay.setContentsMargins(30, 26, 30, 26)
        lay.addWidget(self.area, 1)
        for i in range(1, 5):
            QShortcut(QKeySequence(str(i)), self, activated=lambda g=i - 1: self.grade(g))
        QShortcut(QKeySequence("Space"), self, activated=self.reveal)
        QShortcut(QKeySequence("R"), self, activated=self.play_audio)

    def refresh(self):
        c = self.win.study.counts()
        self.counts.setText(f"{c['due']} due · {c['cards']} cards · {c['learning']} learning · {c['known']} known words")

    def _clear(self):
        while self.area_lay.count():
            it = self.area_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
            elif it.layout():
                while it.layout().count():
                    w = it.layout().takeAt(0).widget()
                    if w:
                        w.deleteLater()

    def start(self):
        self.cards = self.win.study.due_cards()
        self.next()

    def next(self):
        self._clear()
        self.refresh()
        if not self.cards:
            self.cards = self.win.study.due_cards()
        if not self.cards:
            lab = QLabel("Nothing due. 🎉")
            lab.setObjectName("h1")
            self.area_lay.addStretch()
            self.area_lay.addWidget(lab, 0, Qt.AlignmentFlag.AlignCenter)
            self.area_lay.addStretch()
            self.card = None
            return
        self.card = self.cards.pop(0)
        self.revealed = False
        c = self.card
        self.line = None
        self.area_lay.addStretch()
        kind_lbl = QLabel({"kanji": "KANJI CARD", "form": "FORM CARD"}.get(c.kind, "SENTENCE CARD"))
        kind_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        kind_lbl.setStyleSheet(f"color:{T.ACCENT}; font-size:11px; font-weight:700; letter-spacing:2px")
        self.area_lay.addWidget(kind_lbl)
        if c.kind == "kanji":
            big = QLabel(c.lemma)
            big.setAlignment(Qt.AlignmentFlag.AlignCenter)
            big.setStyleSheet(f"font-family:'{Fonts.jp}'; font-size:120px; font-weight:600")
            self.area_lay.addWidget(big)
            ask = QLabel("Meaning and readings?" + (f"  (seen in {c.data.get('seen_in')})" if c.data.get("seen_in") else ""))
            ask.setObjectName("muted")
            ask.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.area_lay.addWidget(ask)
        else:
            # the sentence as in the player: furigana, parts of speech coloured, hover a word for its card
            targets = {c.reading: T.ACCENT} if c.kind == "form" else {t["lemma"]: T.ACCENT for t in c.targets}
            self.line = StudyLine(self.win.settings, self.win.study, highlight=targets)
            self.line.set_line(c.sentence or c.lemma, c.sentence_native)
            self.area_lay.addWidget(self.line)
            self.area_lay.addWidget(pos_legend())
            if c.kind == "form":
                ask = QLabel(f"What does the form 「{c.lemma}」 express here?")
                ask.setObjectName("muted")
                ask.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.area_lay.addWidget(ask)
        if c.tag:
            t = QLabel("machine translated" if c.tag == "mt" else "from speech recognition")
            t.setObjectName("faint")
            t.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.area_lay.addWidget(t)
        row = QHBoxLayout()
        row.addStretch()
        if c.audio and Path(c.audio).exists():
            b = QPushButton("🔊  Play (R)")
            b.clicked.connect(self.play_audio)
            row.addWidget(b)
            QTimer.singleShot(250, self.play_audio)
        show = QPushButton("Show answer (Space)")
        show.setProperty("class", "primary")
        show.clicked.connect(self.reveal)
        row.addWidget(show)
        row.addStretch()
        self.area_lay.addLayout(row)
        self.answer = QVBoxLayout()
        self.area_lay.addLayout(self.answer)
        self.area_lay.addStretch()

    def reveal(self):
        if not self.card or self.revealed:
            return
        self.revealed = True
        c = self.card
        if self.line is not None:
            self.line.show_native(True)
        if c.kind == "kanji":
            self._reveal_kanji(c)
        elif c.kind == "form":
            self._reveal_form(c)
        else:
            for t in c.targets:  # every word/expression mined from this line
                w = QLabel(f"<span style='font-family:\"{Fonts.jp}\"; font-size:24px; font-weight:700'>{t['lemma']}</span>"
                           f"&nbsp;&nbsp;<span style='color:{T.MUTED}; font-size:16px'>{t['reading']}</span>"
                           f"&nbsp;&nbsp;<span style='font-size:14px'>{t['meaning']}</span>")
                w.setAlignment(Qt.AlignmentFlag.AlignCenter)
                w.setWordWrap(True)
                self.answer.addWidget(w)
        if c.image and Path(c.image).exists():
            pm = QPixmap(c.image)
            if not pm.isNull():
                img = QLabel()
                img.setPixmap(pm.scaledToWidth(480, Qt.TransformationMode.SmoothTransformation))
                img.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.answer.addWidget(img)
        grades = QHBoxLayout()
        grades.addStretch()
        for g, (label, color) in enumerate((("1  Again", T.DANGER), ("2  Hard", T.AMBER), ("3  Good", T.TEAL),
                                            ("4  Easy", T.ACCENT))):
            b = QPushButton(label)
            b.setStyleSheet(f"QPushButton {{ border-color: {color}; color: {color}; min-width: 90px; }}")
            b.clicked.connect(lambda _=False, g=g: self.grade(g))
            grades.addWidget(b)
        grades.addStretch()
        self.answer.addLayout(grades)

    def _centered(self, html, name=""):
        lab = QLabel(html)
        lab.setWordWrap(True)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if name:
            lab.setObjectName(name)
        self.answer.addWidget(lab)
        return lab

    def _reveal_kanji(self, c):
        from ..kanji import shared as kanji_db
        from .player import StrokeView, chain_strokes

        d = c.data
        self._centered(f"<span style='font-size:20px; font-weight:700'>{c.meaning}</span>")
        self._centered(f"<span style='color:{T.FAINT}'>On</span>&nbsp; <span style='font-family:\"{Fonts.jp}\"; font-size:16px'>"
                       f"{'、'.join(d.get('on', []))}</span>&nbsp;&nbsp;&nbsp;<span style='color:{T.FAINT}'>Kun</span>&nbsp; "
                       f"<span style='font-family:\"{Fonts.jp}\"; font-size:16px'>{'、'.join(d.get('kun', []))}</span>")
        if d.get("reading_here"):
            self._centered(f"in <b>{d.get('seen_in')}</b> it reads <b style='color:{T.ACCENT}'>{d['reading_here']}</b>", "muted")
        meta = [f"{d.get('strokes')} strokes"] + ([f"grade {d['grade']}"] if d.get("grade") else []) + \
               ([f"#{d['freq']} most common"] if d.get("freq") else [])
        self._centered(" · ".join(meta), "faint")
        k = kanji_db().get(c.lemma) if kanji_db() else None
        if k and k.paths:
            sv = StrokeView(k.paths, c.lemma, 150)
            self.answer.addWidget(sv, 0, Qt.AlignmentFlag.AlignCenter)
            chain_strokes([sv])
        words = d.get("words", [])
        if words:
            self._centered("<br>".join(f"<span style='font-family:\"{Fonts.jp}\"; font-size:16px; font-weight:600'>{w}</span>"
                                       f" <span style='color:{T.MUTED}'>{r}</span> {m}" for w, r, m in words[:6]))

    def _reveal_form(self, c):
        d = c.data
        self._centered(f"<span style='font-family:\"{Fonts.jp}\"; font-size:24px; font-weight:700'>{c.lemma}</span>"
                       f"&nbsp;&nbsp;<span style='color:{T.MUTED}'>from</span>&nbsp; <span style='font-family:\"{Fonts.jp}\";"
                       f" font-size:18px'>{c.reading}</span>&nbsp; {c.meaning}")
        if d.get("register"):
            self._centered(" · ".join(d["register"]), "faint")
        rows = "".join(f"<tr><td style='padding:3px 12px 3px 0; font-family:\"{Fonts.jp}\"; font-size:16px; font-weight:700'>{p}"
                       f"</td><td style='padding:3px 0'>{g}</td></tr>" for p, g in (d.get("breakdown") or d.get("parts", [])))
        self._centered(f"<table>{rows}</table>")
        for note in d.get("notes", []):
            lab = self._centered(note, "muted")
            lab.setMaximumWidth(760)

    def grade(self, g):
        if self.card and self.revealed:
            self.win.study.review(self.card, g)
            if g == 0:
                self.cards.append(self.card)
            self.next()

    def play_audio(self):
        if not self.card or not self.card.audio:
            return
        try:
            import vlc

            if self.audio is None:
                self.audio = vlc.MediaPlayer()
            self.audio.set_media(vlc.Media(self.card.audio))
            self.audio.play()
        except Exception:
            pass

    def clean_audio(self):
        """Strip music/effects from the audio of cards made before voice-only audio existed."""
        from .. import voice

        if not voice.available():
            QMessageBox.information(self, "Voice-only audio", "Demucs isn't installed (pip install demucs).")
            return
        clips = sorted({c.audio for c in self.win.study.all_cards() if c.audio and Path(c.audio).exists()})

        def work():
            done = 0
            for i, a in enumerate(clips, 1):
                self.win.status(f"Voice-only card audio… {i}/{len(clips)}")
                try:
                    done += bool(voice.isolate(a))
                except Exception:
                    pass
            self.win.status(f"Voice-only card audio: {done} clip(s) done (originals kept as .mix files)")

        threading.Thread(target=work, daemon=True).start()

    def export_anki(self):
        try:
            n = self.win.study.export_ankiconnect(self.win.settings["anki_deck"])
            QMessageBox.information(self, "Anki", f"Sent {n} new card(s) to deck '{self.win.settings['anki_deck']}'.")
        except Exception as e:
            QMessageBox.warning(self, "Anki", f"Could not reach AnkiConnect (is Anki open with the add-on?)\n\n{e}")

    def export_tsv(self):
        p, _ = QFileDialog.getSaveFileName(self, "Export", "kotokasane.tsv", "TSV (*.tsv)")
        if p:
            n = self.win.study.export_csv(Path(p))
            QMessageBox.information(self, "Export", f"Wrote {n} cards. Copy the 'media' folder into Anki's collection.media.")


# ------------------------------------------------------------------------------ settings


class SettingsPage(QWidget):
    GROUPS = [
        ("Subtitle sources", [("Jimaku API key", "jimaku_api_key", "secret"),
                              ("OpenSubtitles API key", "opensubtitles_api_key", "secret"),
                              ("OpenSubtitles username", "opensubtitles_username", ""),
                              ("OpenSubtitles password", "opensubtitles_password", "secret")]),
        ("Translation (fills gaps only)", [("Translator order", "translators", "list"),
                                           ("Anthropic API key", "anthropic_api_key", "secret"),
                                           ("Claude model", "claude_model", ""), ("Claude effort", "claude_effort", ""),
                                           ("DeepL API key", "deepl_api_key", "secret")]),
        ("Speech recognition", [("Whisper model", "asr_model", ""), ("Device", "asr_device", "")]),
        ("Subtitle output", [("Layout (stacked / split)", "layout", ""), ("Japanese font", "ja_font", ""),
                             ("Japanese size", "ja_size", "int"), ("English font", "en_font", ""),
                             ("English size", "en_size", "int")]),
        ("Study", [("Words per scene gate", "gate_words", "int"), ("Anki deck", "anki_deck", "")]),
    ]
    BOOLS = [("Furigana in .ass / exports / VLC", "ass_furigana"), ("Fill lines one language is missing", "fill_gaps"),
             ("Allow cards from machine-translated lines", "mine_from_mt"), ("Include signs", "include_signs"),
             ("Include songs", "include_songs"),
             ("Hide sound captions (（足音）, ♪～, panting, speaker labels) so text appears only with speech",
              "hide_sound_captions"),
             ("Strip speaker labels / sound notes in exported files", "strip_sdh"),
             ("Voice-only card audio (removes music and sound effects; needs Demucs)", "voice_only_cards"),
             ("Also write .ja.srt / .en.srt next to the video", "write_singles"),
             ("GPU video decoding (can freeze the picture on some files; restart the app after changing)", "hw_decoding")]

    def __init__(self, win: MainWindow):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        self.fields = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        page, lay = _page("Settings")
        scroll.setWidget(page)
        outer.addWidget(scroll)
        s = win.settings
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(16)
        for i, (title, fields) in enumerate(self.GROUPS):
            box = QGroupBox(title)
            fl = QFormLayout(box)
            fl.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
            for label, key, kind in fields:
                val = s[key]
                if kind == "int":
                    w = QSpinBox()
                    w.setRange(1, 200)
                    w.setValue(int(val))
                else:
                    w = QLineEdit(", ".join(val) if isinstance(val, list) else str(val))
                    if kind == "secret":
                        w.setEchoMode(QLineEdit.EchoMode.Password)
                fl.addRow(label, w)
                self.fields[key] = (w, kind)
            grid.addWidget(box, i // 2, i % 2)
        opts = QGroupBox("Options")
        ol = QVBoxLayout(opts)
        for label, key in self.BOOLS:
            c = QCheckBox(label)
            c.setChecked(bool(s.get(key, key != "hw_decoding")))
            ol.addWidget(c)
            self.fields[key] = (c, "bool")
        grid.addWidget(opts, len(self.GROUPS) // 2, len(self.GROUPS) % 2)
        lay.addLayout(grid)
        save = QPushButton("Save settings")
        save.setProperty("class", "primary")
        save.clicked.connect(self.save)
        lay.addWidget(save, 0, Qt.AlignmentFlag.AlignLeft)

        data = QGroupBox("Dictionaries and integrations")
        dl = QGridLayout(data)
        self.dict_lbl, self.kanji_lbl = QLabel(""), QLabel("")
        for lab in (self.dict_lbl, self.kanji_lbl):
            lab.setObjectName("muted")
            lab.setWordWrap(True)
        b1 = QPushButton("Download JMdict (~10 MB)")
        b1.clicked.connect(self.download_dict)
        b2 = QPushButton("Download kanji data + stroke order (~5 MB)")
        b2.clicked.connect(self.download_kanji)
        b3 = QPushButton("Install VLC extension")
        b3.clicked.connect(self.install_vlc)
        b4 = QPushButton("Open data folder")
        b4.clicked.connect(lambda: os.startfile(data_dir()))
        dl.addWidget(self.dict_lbl, 0, 0)
        dl.addWidget(b1, 0, 1)
        dl.addWidget(self.kanji_lbl, 1, 0)
        dl.addWidget(b2, 1, 1)
        browser = QLabel("Browser extension: chrome://extensions → Developer mode → Load unpacked → the 'browser' folder.")
        browser.setObjectName("faint")
        dl.addWidget(browser, 2, 0)
        dl.addWidget(b3, 2, 1)
        dl.addWidget(b4, 3, 1)
        dl.setColumnStretch(0, 1)
        lay.addWidget(data)
        lay.addStretch()
        self._status()

    def _status(self):
        from .. import kanji as kanjimod

        self.dict_lbl.setText(("Dictionary installed · " + dictmod.ATTRIBUTION) if dictmod.installed()
                              else "Dictionary not installed: needed for word lookups and the Scene Gate.")
        self.kanji_lbl.setText(("Kanji data installed · " + kanjimod.ATTRIBUTION) if kanjimod.installed()
                               else "Kanji data not installed: needed for kanji details and stroke order.")

    def save(self):
        s = self.win.settings
        for key, (w, kind) in self.fields.items():
            if kind == "bool":
                s[key] = w.isChecked()
            elif kind == "int":
                s[key] = w.value()
            elif kind == "list":
                s[key] = [x.strip() for x in w.text().split(",") if x.strip()]
            else:
                s[key] = w.text()
        s.save()
        self.win.status("Settings saved")

    def _download(self, fn):
        def work():
            try:
                fn(progress=self.win.status)
            except Exception as e:
                self.win.status(f"Download failed: {e}")
            self.win.call(self._status)

        threading.Thread(target=work, daemon=True).start()

    def download_dict(self):
        def fn(progress):
            dictmod.download(progress=progress)
            dictmod._shared = None

        self._download(fn)

    def download_kanji(self):
        from .. import kanji as kanjimod

        def fn(progress):
            kanjimod.download(progress=progress)
            kanjimod._shared = None

        self._download(fn)

    def install_vlc(self):
        from ..install import install_vlc

        QMessageBox.information(self, "VLC extension", install_vlc())


class _Overlay:
    """Settings with a few values changed for one build, leaving the saved settings alone."""

    def __init__(self, base, **changes):
        self.base, self.changes = base, changes

    def __getitem__(self, key):
        return self.changes[key] if key in self.changes else self.base[key]

    def get(self, key, default=None):
        return self.changes[key] if key in self.changes else self.base.get(key, default)

    def __setitem__(self, key, value):
        self.base[key] = value

    def save(self):
        self.base.save()


def _topmost(win, on: bool):
    """Keep `win` above all other programs' windows (Windows), without re-creating it the way changing Qt's
    WindowStaysOnTopHint would (that would take VLC's video surface with it)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [ctypes.c_uint]
    user32.SetWindowPos.restype = wintypes.BOOL
    HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
    user32.SetWindowPos(wintypes.HWND(int(win.winId())), wintypes.HWND(HWND_TOPMOST if on else HWND_NOTOPMOST),
                        0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)


def _crash_log():
    """Native crashes (VLC, COM, Qt) leave no traceback under pythonw: write the Python stacks to logs/crash.log."""
    import faulthandler
    import time

    from .player import logs_dir

    f = open(logs_dir() / "crash.log", "a", encoding="utf-8")
    f.write(f"--- started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    f.flush()
    faulthandler.enable(file=f, all_threads=True)
    _crash_log.file = f  # must stay open


def _gc_on_gui_thread():
    """Collect garbage only on the interface thread, between events.

    Automatic collection runs on whichever thread happens to allocate. When that was a worker (parsing
    subtitles) while the interface thread was inside a Qt drawing call, Python 3.14 + PySide crashed with an
    access violation in the collector. With automatic collection off and a timer collecting here, it can
    only run when no Qt call is in progress on this thread."""
    import gc

    gc.disable()
    ticks = {"n": 0}

    def collect():
        ticks["n"] += 1
        gc.collect(2 if ticks["n"] % 40 == 0 else 0)  # young objects often, a full sweep every ~10 s

    timer = QTimer()
    timer.timeout.connect(collect)
    timer.start(250)
    _gc_on_gui_thread.timer = timer  # keep alive

    def freeze():  # the ~50k long-lived startup objects (Qt, dictionary, tokenizer) never need scanning again:
        gc.collect()  # a full sweep drops from ~120 ms to well under 1 ms, so no hitch in the video
        gc.freeze()

    QTimer.singleShot(3000, freeze)


def main(video: str | None = None, start_ms: int = 0, tab: str = ""):
    _crash_log()
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Kotokasane.App")  # own taskbar icon
        except Exception:
            pass
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Kotokasane")
    icon = Path(__file__).resolve().parent.parent / "assets" / "icon.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    T.apply(app)
    _gc_on_gui_thread()
    win = MainWindow(video, start_ms)
    win.show()
    app.exec()
