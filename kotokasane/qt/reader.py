"""Read & Listen: Japanese news and study podcasts.

Pick a source, pick an item. Its text is shown sentence by sentence like the player's subtitles (furigana,
Parts colours, hover a word for its card and pronunciation). Podcasts can be streamed, or downloaded and
transcribed so they play with timed Japanese subtitles in the player (and float in PiP).
"""

from __future__ import annotations

import threading
import webbrowser

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QScrollArea, QSplitter, QVBoxLayout, QWidget)

from .. import feeds
from . import theme as T
from .player import StudyLine, pos_legend


class ReadPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        self.sources = feeds.load_sources()
        self.items: list[feeds.Item] = []
        self.item: feeds.Item | None = None
        self.loaded_once = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 16)
        outer.setSpacing(10)
        h = QLabel("Read & Listen")
        h.setObjectName("h1")
        outer.addWidget(h)
        sub = QLabel("Japanese news and study podcasts. Hover any word for its card; “Study with subtitles” transcribes "
                     "an episode so it plays in the player with timed Japanese (and floats in PiP).")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        outer.addWidget(sub)

        split = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(split, 1)

        # sources
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.src_list = QListWidget()
        self.src_list.currentRowChanged.connect(self._source_chosen)
        ll.addWidget(self.src_list, 1)
        row = QHBoxLayout()
        for label, fn in (("+ Feed URL", self.add_url), ("Find podcasts…", self.find), ("Remove", self.remove)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        ll.addLayout(row)
        split.addWidget(left)

        # items
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        self.src_note = QLabel("")
        self.src_note.setObjectName("faint")
        self.src_note.setWordWrap(True)
        ml.addWidget(self.src_note)
        self.item_list = QListWidget()
        self.item_list.setWordWrap(True)
        self.item_list.currentRowChanged.connect(self._item_chosen)
        ml.addWidget(self.item_list, 1)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self._load_source(force=True))
        ml.addWidget(refresh)
        split.addWidget(mid)

        # reader
        right = QFrame()
        right.setObjectName("card")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 14, 16, 14)
        self.title = QLabel("")
        self.title.setWordWrap(True)
        self.title.setStyleSheet("font-size:18px; font-weight:700")
        rl.addWidget(self.title)
        self.meta = QLabel("")
        self.meta.setObjectName("faint")
        rl.addWidget(self.meta)
        acts = QHBoxLayout()
        self.listen_btn = QPushButton("▶  Listen")
        self.listen_btn.setToolTip("Stream the episode in the player (no subtitles)")
        self.listen_btn.clicked.connect(self.listen)
        self.study_btn = QPushButton("Study with subtitles")
        self.study_btn.setProperty("class", "primary")
        self.study_btn.setToolTip("Download the episode, transcribe the Japanese and open it in the player with "
                                  "timed subtitles, hover cards and card mining")
        self.study_btn.clicked.connect(self.study)
        self.open_btn = QPushButton("Open page")
        self.open_btn.clicked.connect(lambda: self.item and self.item.link and webbrowser.open(self.item.link))
        for b in (self.listen_btn, self.study_btn, self.open_btn):
            acts.addWidget(b)
        acts.addStretch()
        rl.addLayout(acts)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        rl.addWidget(self.scroll, 1)
        rl.addWidget(pos_legend())
        split.addWidget(right)
        split.setSizes([260, 360, 760])
        self._fill_sources()
        self._set_item(None)

    # ------------------------------------------------------------------------- sources

    def showEvent(self, e):
        super().showEvent(e)
        if not self.loaded_once and self.sources:
            self.loaded_once = True
            self.src_list.setCurrentRow(1)

    def _fill_sources(self):
        self.src_list.blockSignals(True)
        self.src_list.clear()
        self._rows = []  # list row -> source index (None for group headers)
        for group in ("News", "Learning", "Podcasts"):
            members = [i for i, s in enumerate(self.sources) if s.group == group]
            if not members:
                continue
            head = QListWidgetItem(group.upper())
            head.setFlags(Qt.ItemFlag.NoItemFlags)
            head.setForeground(Qt.GlobalColor.gray)
            self.src_list.addItem(head)
            self._rows.append(None)
            for i in members:
                s = self.sources[i]
                it = QListWidgetItem(("↗ " if s.web else "") + s.name)
                it.setToolTip(s.note or s.url)
                self.src_list.addItem(it)
                self._rows.append(i)
        self.src_list.blockSignals(False)

    def _current_source(self) -> feeds.Source | None:
        r = self.src_list.currentRow()
        i = self._rows[r] if 0 <= r < len(self._rows) else None
        return self.sources[i] if i is not None else None

    def _source_chosen(self, _row):
        s = self._current_source()
        if s is None:
            return
        if s.web:
            self.src_note.setText(f"{s.note}\n{s.url}")
            self.item_list.clear()
            webbrowser.open(s.url)
            return
        self._load_source()

    def _load_source(self, force=False):
        s = self._current_source()
        if s is None or s.web:
            return
        self.src_note.setText((s.note + "\n" if s.note else "") + "Loading…")
        self.item_list.clear()

        def work():
            try:
                items = feeds.fetch(s.url, max_age=0 if force else feeds.REFRESH_S)
                for it in items:
                    it.source = s.name
                self.win.call(lambda: self._show_items(s, items))
            except Exception as e:
                self.win.call(lambda: self.src_note.setText(f"{s.note}\nCouldn't load this feed: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def _show_items(self, s, items):
        if self._current_source() is not s:
            return
        self.items = items[:200]
        self.src_note.setText(s.note or s.url)
        for it in self.items:
            extra = " · ".join(x for x in (it.when, it.duration, "🔊" if it.audio else "") if x)
            li = QListWidgetItem(f"{it.title}\n{extra}")
            self.item_list.addItem(li)
        if self.items:
            self.item_list.setCurrentRow(0)

    def add_url(self):
        url, ok = QInputDialog.getText(self, "Add a feed", "RSS / Atom / podcast feed URL:")
        if not ok or not url.strip():
            return
        url = url.strip()
        try:
            items = feeds.fetch(url)
        except Exception as e:
            QMessageBox.warning(self, "Add a feed", f"Couldn't read that feed:\n{e}")
            return
        name, ok = QInputDialog.getText(self, "Add a feed", "Name:", text=items[0].source if items and items[0].source else url)
        self._add(feeds.Source(name.strip() or url, url, "Podcasts"))

    def find(self):
        term, ok = QInputDialog.getText(self, "Find podcasts", "Search Japanese podcasts (e.g. 日本語, ニュース, 初級):")
        if not ok or not term.strip():
            return
        try:
            found = feeds.search_podcasts(term.strip())
        except Exception as e:
            QMessageBox.warning(self, "Find podcasts", f"Search failed:\n{e}")
            return
        if not found:
            QMessageBox.information(self, "Find podcasts", "Nothing found.")
            return
        names = [f"{s.name}  ({s.note})" for s in found]
        pick, ok = QInputDialog.getItem(self, "Find podcasts", "Add which podcast?", names, 0, False)
        if ok:
            self._add(found[names.index(pick)])

    def _add(self, src: feeds.Source):
        if any(s.url == src.url for s in self.sources):
            return
        self.sources.append(src)
        feeds.save_sources(self.sources)
        self._fill_sources()
        self.src_list.setCurrentRow(self._rows.index(len(self.sources) - 1))

    def remove(self):
        s = self._current_source()
        if s is None:
            return
        self.sources.remove(s)
        feeds.save_sources(self.sources)
        self._fill_sources()

    # --------------------------------------------------------------------------- items

    def _item_chosen(self, row):
        self._set_item(self.items[row] if 0 <= row < len(self.items) else None)

    def _set_item(self, it: feeds.Item | None):
        self.item = it
        self.title.setText(it.title if it else "Pick something to read or listen to")
        self.meta.setText(" · ".join(x for x in ((it.source, it.when, it.duration) if it else ()) if x))
        for b in (self.listen_btn, self.study_btn):
            b.setVisible(bool(it and it.audio))
        self.open_btn.setVisible(bool(it and it.link))
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        if it:
            japanese = [s for s in feeds.sentences(it.title + "\n" + it.summary) if any("぀" <= ch <= "ヿ" or "一" <= ch <= "鿿" for ch in s)]
            for sent in japanese[:60]:
                line = StudyLine(self.win.settings, self.win.study)
                line.set_line(sent)
                bl.addWidget(line)
            if not japanese:
                note = QLabel("No Japanese text with this item" + (" - listen to it, or study it with subtitles." if it.audio else "."))
                note.setObjectName("faint")
                bl.addWidget(note)
            other = "\n".join(s for s in it.summary.split("\n") if s and not any("぀" <= ch <= "ヿ" or "一" <= ch <= "鿿" for ch in s))
            if other:
                lab = QLabel(other[:1500])
                lab.setWordWrap(True)
                lab.setObjectName("faint")
                lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                bl.addWidget(lab)
        bl.addStretch()
        self.scroll.setWidget(body)

    def listen(self):
        if not (self.item and self.item.audio):
            return
        self.win.go(0)
        self.win.player.load(self.item.audio, None, None)
        self.win.status(f"Streaming: {self.item.title}")

    def study(self):
        it = self.item
        if not (it and it.audio):
            return
        anim = self.win.processing
        self.win.go(self.win.processing_index)
        anim.start(f"Preparing {it.title}")
        anim.feed("Downloading the episode…")

        def work():
            try:
                path = feeds.download(it, progress=lambda f: self.win.call(lambda: (anim.set_progress(f),
                                                                                     anim.feed(f"Downloading… {int(f * 100)}%"))))
                self.win.call(lambda: self.win.open_video(str(path), transcribe=True))
            except Exception as e:
                self.win.call(lambda: anim.fail(f"Download failed: {e}"))

        threading.Thread(target=work, daemon=True).start()
