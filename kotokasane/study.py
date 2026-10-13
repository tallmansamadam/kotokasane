"""Study state: word knowledge, flashcards (SM-2 style spaced repetition), scene unlocks, Anki export."""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .config import data_dir

NEW, LEARNING, KNOWN, IGNORED = "new", "learning", "known", "ignored"
DAY = 86400


@dataclass
class Card:
    id: int
    lemma: str
    reading: str
    meaning: str
    sentence: str
    sentence_native: str
    video: str
    start_ms: int
    end_ms: int
    audio: str
    image: str
    tag: str  # "", "mt", "asr"
    due: float
    interval: float  # days
    ease: float
    reps: int
    lapses: int


class Study:
    _lock = threading.Lock()

    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "study.db"
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS words (lemma TEXT PRIMARY KEY, status TEXT, updated REAL, seen INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT, lemma TEXT, reading TEXT, meaning TEXT, sentence TEXT,
                sentence_native TEXT, video TEXT, start_ms INTEGER, end_ms INTEGER, audio TEXT, image TEXT,
                tag TEXT, due REAL, interval REAL, ease REAL, reps INTEGER, lapses INTEGER, created REAL,
                exported INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS gates (video TEXT, scene INTEGER, unlocked REAL, PRIMARY KEY (video, scene));
            CREATE TABLE IF NOT EXISTS reviews (card INTEGER, grade INTEGER, at REAL);
        """)
        self.db.commit()

    def media_dir(self) -> Path:
        p = self.path.parent / "media"
        p.mkdir(exist_ok=True)
        return p

    # ----------------------------------------------------------------------------- words

    def status(self, lemma: str) -> str:
        row = self.db.execute("SELECT status FROM words WHERE lemma=?", (lemma,)).fetchone()
        return row[0] if row else NEW

    def statuses(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT lemma, status FROM words"))

    def set_status(self, lemma: str, status: str):
        with self._lock:
            self.db.execute("INSERT INTO words (lemma, status, updated) VALUES (?,?,?) "
                            "ON CONFLICT(lemma) DO UPDATE SET status=excluded.status, updated=excluded.updated",
                            (lemma, status, time.time()))
            self.db.commit()

    def known_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM words WHERE status=?", (KNOWN,)).fetchone()[0]

    # ----------------------------------------------------------------------------- cards

    def add_card(self, lemma, reading, meaning, sentence, sentence_native="", video="", start_ms=0, end_ms=0,
                 audio="", image="", tag="") -> int:
        with self._lock:
            existing = self.db.execute("SELECT id FROM cards WHERE lemma=? AND sentence=?", (lemma, sentence)).fetchone()
            if existing:
                return existing[0]
            cur = self.db.execute(
                "INSERT INTO cards (lemma, reading, meaning, sentence, sentence_native, video, start_ms, end_ms, audio, "
                "image, tag, due, interval, ease, reps, lapses, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (lemma, reading, meaning, sentence, sentence_native, video, start_ms, end_ms, audio, image, tag,
                 time.time(), 0.0, 2.5, 0, 0, time.time()))
            self.db.commit()
        if self.status(lemma) in (NEW,):
            self.set_status(lemma, LEARNING)
        return cur.lastrowid

    def _card(self, row) -> Card:
        return Card(*row)

    _COLS = ("id, lemma, reading, meaning, sentence, sentence_native, video, start_ms, end_ms, audio, image, tag, "
             "due, interval, ease, reps, lapses")

    def due_cards(self, limit: int = 50) -> list[Card]:
        rows = self.db.execute(f"SELECT {self._COLS} FROM cards WHERE due<=? ORDER BY due LIMIT ?",
                               (time.time(), limit)).fetchall()
        return [self._card(r) for r in rows]

    def all_cards(self) -> list[Card]:
        return [self._card(r) for r in self.db.execute(f"SELECT {self._COLS} FROM cards ORDER BY id")]

    def counts(self) -> dict:
        now = time.time()
        q = lambda sql, *a: self.db.execute(sql, a).fetchone()[0]  # noqa: E731
        return {"due": q("SELECT COUNT(*) FROM cards WHERE due<=?", now), "cards": q("SELECT COUNT(*) FROM cards"),
                "known": self.known_count(), "learning": q("SELECT COUNT(*) FROM words WHERE status=?", LEARNING)}

    def review(self, card: Card, grade: int):
        """grade: 0 again, 1 hard, 2 good, 3 easy."""
        ease, interval, reps, lapses = card.ease, card.interval, card.reps, card.lapses
        if grade == 0:
            lapses += 1
            reps = 0
            interval = 0
            ease = max(1.3, ease - 0.2)
            due = time.time() + 60  # see it again this session
        else:
            reps += 1
            if reps == 1:
                interval = 1 if grade < 3 else 3
            elif reps == 2:
                interval = 3 if grade == 1 else 6
            else:
                interval = interval * (1.2 if grade == 1 else ease * (1.3 if grade == 3 else 1.0))
            ease = max(1.3, ease + {1: -0.15, 2: 0.0, 3: 0.15}[grade])
            due = time.time() + interval * DAY
        with self._lock:
            self.db.execute("UPDATE cards SET due=?, interval=?, ease=?, reps=?, lapses=? WHERE id=?",
                            (due, interval, ease, reps, lapses, card.id))
            self.db.execute("INSERT INTO reviews VALUES (?,?,?)", (card.id, grade, time.time()))
            self.db.commit()
        if interval >= 21:
            self.set_status(card.lemma, KNOWN)

    def delete_card(self, card_id: int):
        with self._lock:
            self.db.execute("DELETE FROM cards WHERE id=?", (card_id,))
            self.db.commit()

    # ----------------------------------------------------------------------------- gates

    def unlocked(self, video_key: str) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT scene FROM gates WHERE video=?", (video_key,))}

    def unlock(self, video_key: str, scene: int):
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO gates VALUES (?,?,?)", (video_key, scene, time.time()))
            self.db.commit()

    def reset_gates(self, video_key: str):
        with self._lock:
            self.db.execute("DELETE FROM gates WHERE video=?", (video_key,))
            self.db.commit()

    # ----------------------------------------------------------------------------- export

    def _card_fields(self, c: Card) -> tuple[str, str]:
        hl = c.sentence.replace(c.lemma, f"<b>{c.lemma}</b>") if c.lemma in c.sentence else c.sentence
        front = hl + (f" [sound:{Path(c.audio).name}]" if c.audio else "")
        back = (f"<b>{c.lemma}</b> 【{c.reading}】<br>{c.meaning}<br><br>{c.sentence_native}"
                + (f'<br><img src="{Path(c.image).name}">' if c.image else "")
                + (f"<br><small>{'machine translated' if c.tag == 'mt' else 'speech recognition'}</small>"
                   if c.tag else ""))
        return front, back

    def export_csv(self, path: Path) -> int:
        """Anki-importable TSV; media files are copied next to it (move them to collection.media)."""
        cards = self.all_cards()
        media = Path(path).parent / "media"
        media.mkdir(exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            for c in cards:
                for m in (c.audio, c.image):
                    if m and Path(m).exists():
                        shutil.copy2(m, media / Path(m).name)
                w.writerow(self._card_fields(c))
        return len(cards)

    def export_ankiconnect(self, deck: str = "Kotokasane", url: str = "http://127.0.0.1:8765") -> int:
        """Push cards not yet exported into Anki (needs the AnkiConnect add-on and Anki running)."""
        import base64

        import requests

        def call(action, **params):
            r = requests.post(url, json={"action": action, "version": 6, "params": params}, timeout=15).json()
            if r.get("error"):
                raise RuntimeError(r["error"])
            return r["result"]

        call("createDeck", deck=deck)
        rows = self.db.execute(f"SELECT {self._COLS} FROM cards WHERE exported=0").fetchall()
        sent = 0
        for row in rows:
            c = self._card(row)
            for m in (c.audio, c.image):
                if m and Path(m).exists():
                    call("storeMediaFile", filename=Path(m).name, data=base64.b64encode(Path(m).read_bytes()).decode())
            front, back = self._card_fields(c)
            try:
                call("addNote", note={"deckName": deck, "modelName": "Basic", "fields": {"Front": front, "Back": back},
                                      "tags": ["kotokasane"] + ([c.tag] if c.tag else []),
                                      "options": {"allowDuplicate": False}})
            except RuntimeError as e:
                if "duplicate" not in str(e):
                    raise
            with self._lock:
                self.db.execute("UPDATE cards SET exported=1 WHERE id=?", (c.id,))
                self.db.commit()
            sent += 1
        return sent

    def to_json(self) -> str:
        return json.dumps([c.__dict__ for c in self.all_cards()], ensure_ascii=False)
