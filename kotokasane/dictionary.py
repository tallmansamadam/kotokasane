"""JMdict (EDRDG, CC BY-SA 4.0) Japanese-English dictionary in SQLite.

`download()` fetches JMdict_e.gz (~10 MB) once and builds jmdict.db (~1 min). Lookups use the
dictionary form that the tokenizer gives us, so conjugated verbs resolve to their entry.
"""

from __future__ import annotations

import gzip
import io
import json
import re
import sqlite3
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .config import data_dir

JMDICT_URL = "http://ftp.edrdg.org/pub/Nihongo/JMdict_e.gz"
ATTRIBUTION = "JMdict © Electronic Dictionary Research and Development Group, CC BY-SA 4.0"

_HIGH_PRI = {"news1", "ichi1", "spec1", "spec2", "gai1"}


@dataclass
class Entry:
    id: int
    kanji: list[str]
    readings: list[str]
    senses: list[dict]  # {"pos": [...], "gloss": [...], "misc": [...]}
    rank: int  # lower = more common

    @property
    def headword(self) -> str:
        return self.kanji[0] if self.kanji else self.readings[0]

    @property
    def reading(self) -> str:
        return self.readings[0] if self.readings else ""

    def glosses(self) -> list[str]:
        return ["; ".join(s["gloss"]) for s in self.senses if s.get("gloss")]

    def short(self, n: int = 3) -> str:
        return " / ".join(self.glosses()[:n])

    @property
    def common(self) -> bool:
        return self.rank <= 24


def db_path() -> Path:
    return data_dir() / "jmdict.db"


def installed() -> bool:
    return db_path().exists()


def download(progress=print, url: str = JMDICT_URL) -> Path:
    import requests

    progress(f"Downloading JMdict from {url} ...")
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    progress(f"  {len(r.content) / 1e6:.1f} MB, building database...")
    build(gzip.decompress(r.content), db_path(), progress)
    progress(f"Dictionary ready ({ATTRIBUTION})")
    return db_path()


def _rank(pris: list[str]) -> int:
    best = 100
    for p in pris:
        if p in _HIGH_PRI:
            best = min(best, 20)
        m = re.fullmatch(r"nf(\d\d)", p)
        if m:
            best = min(best, int(m.group(1)))
    return best


def build(xml_bytes: bytes, path: Path, progress=print):
    # Keep entity names ("v1", "n", "adj-i") instead of their long expansions.
    text = xml_bytes.decode("utf-8")
    text = re.sub(r"<!DOCTYPE.*?\]>", "", text, count=1, flags=re.S)
    text = re.sub(r"&([\w\-]+);", lambda m: m.group(0) if m.group(1) in ("amp", "lt", "gt", "quot", "apos")
                  else m.group(1), text)
    tmp = path.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(tmp)
    db.executescript("""
        CREATE TABLE entries (id INTEGER PRIMARY KEY, kanji TEXT, readings TEXT, senses TEXT, rank INTEGER);
        CREATE TABLE forms (form TEXT, entry INTEGER, kanji INTEGER, rank INTEGER);
    """)
    rows, forms = [], []
    count = 0
    for _, el in ET.iterparse(io.BytesIO(text.encode("utf-8")), events=("end",)):
        if el.tag != "entry":
            continue
        eid = int(el.findtext("ent_seq"))
        kanji, readings, pris = [], [], []
        for k in el.findall("k_ele"):
            kanji.append(k.findtext("keb"))
            pris += [p.text for p in k.findall("ke_pri")]
        for r in el.findall("r_ele"):
            readings.append(r.findtext("reb"))
            pris += [p.text for p in r.findall("re_pri")]
        senses = []
        last_pos: list[str] = []
        for s in el.findall("sense"):
            pos = [p.text for p in s.findall("pos")] or last_pos  # pos carries over to later senses
            last_pos = pos
            gloss = [g.text for g in s.findall("gloss") if g.text]
            misc = [m.text for m in s.findall("misc")]
            if gloss:
                senses.append({"pos": pos, "gloss": gloss, "misc": misc})
        rank = _rank(pris)
        rows.append((eid, json.dumps(kanji, ensure_ascii=False), json.dumps(readings, ensure_ascii=False),
                     json.dumps(senses, ensure_ascii=False), rank))
        forms += [(k, eid, 1, rank) for k in kanji] + [(r, eid, 0, rank) for r in readings]
        el.clear()
        count += 1
        if len(rows) >= 5000:
            db.executemany("INSERT INTO entries VALUES (?,?,?,?,?)", rows)
            db.executemany("INSERT INTO forms VALUES (?,?,?,?)", forms)
            rows, forms = [], []
            progress(f"  {count} entries")
    db.executemany("INSERT INTO entries VALUES (?,?,?,?,?)", rows)
    db.executemany("INSERT INTO forms VALUES (?,?,?,?)", forms)
    db.execute("CREATE INDEX forms_form ON forms(form)")
    db.commit()
    db.close()
    tmp.replace(path)


def kata_to_hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


class Dictionary:
    _local = threading.local()

    def __init__(self, path: Path | None = None):
        self.path = path or db_path()
        if not self.path.exists():
            raise FileNotFoundError("dictionary not installed (kotokasane dict download)")

    @property
    def db(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None or getattr(self._local, "path", None) != self.path:
            con = sqlite3.connect(self.path, check_same_thread=False)
            self._local.con, self._local.path = con, self.path
        return con

    def lookup(self, word: str, reading: str = "", limit: int = 5, pos: str = "") -> list[Entry]:
        """Entries for a dictionary form; a known reading and part of speech (from the tokenizer) disambiguate."""
        if not word:
            return []
        reading = kata_to_hira(reading)
        rows = self.db.execute(
            "SELECT e.id, e.kanji, e.readings, e.senses, e.rank, f.kanji FROM forms f JOIN entries e ON e.id=f.entry "
            "WHERE f.form=? ORDER BY e.rank LIMIT 30", (word,)).fetchall()
        if not rows and kata_to_hira(word) != word:
            return self.lookup(kata_to_hira(word), reading, limit, pos)
        entries = []
        seen = set()
        for eid, k, r, s, rank, is_kanji in rows:
            if eid in seen:
                continue
            seen.add(eid)
            e = Entry(eid, json.loads(k), json.loads(r), json.loads(s), rank)
            score = rank
            if reading and reading in e.readings:
                score -= 50
            if is_kanji:
                score -= 5  # kanji match is more specific than a kana homophone
            if not is_kanji and e.kanji and not any("uk" in sense["misc"] for sense in e.senses):
                score += 30  # kana typed for a word normally written in kanji
            if pos_fits(e, pos):
                score -= 40  # なる the verb, not a noun read なる
            if PREFER.get(word) in e.kanji:
                score -= 100  # the everyday word behind a kana spelling (なる -> 成る, not 生る)
            entries.append((score, e))
        entries.sort(key=lambda x: x[0])
        return [e for _, e in entries[:limit]]

    def random_common(self, n: int = 20) -> list[Entry]:
        rows = self.db.execute("SELECT id, kanji, readings, senses, rank FROM entries WHERE rank<=20 "
                               "ORDER BY RANDOM() LIMIT ?", (n,)).fetchall()
        return [Entry(r[0], json.loads(r[1]), json.loads(r[2]), json.loads(r[3]), r[4]) for r in rows]

    def has(self, word: str) -> bool:
        return self.db.execute("SELECT 1 FROM forms WHERE form=? LIMIT 1", (word,)).fetchone() is not None

    def best(self, word: str, reading: str = "", pos: str = "") -> Entry | None:
        got = self.lookup(word, reading, 1, pos)
        return got[0] if got else None

    def for_word(self, text: str, reading: str, lemma: str, lemma_reading: str, pos: str = "",
                 limit: int = 3, parts: int = 2) -> tuple[list[Entry], bool]:
        """Entries explaining a highlighted word as written. A set phrase with its own entry (いただきます,
        なきゃ) is explained whole; otherwise its dictionary form, matched by part of speech.
        `parts` is how many tokens the word spans. Returns (entries, whole_phrase)."""
        if parts > 1 and text != lemma:
            whole = [e for e in self.lookup(text, reading, limit)
                     if text in e.kanji or (e.senses and "exp" in e.senses[0]["pos"])]
            if whole:
                return whole, True
        entries = self.lookup(lemma, lemma_reading, limit, pos)
        if not entries and pos == "動詞" and len(lemma) > 2 and lemma[-2] in _POTENTIAL and lemma[-1] == "る":
            # potential forms the tokenizer treats as verbs of their own: 呼べる -> 呼ぶ, 付き合える -> 付き合う
            godan = lemma[:-2] + _POTENTIAL[lemma[-2]]
            r = lemma_reading[:-2] + _POTENTIAL[lemma_reading[-2]] if len(lemma_reading) > 2 and lemma_reading[-2] in _POTENTIAL else ""
            entries = self.lookup(godan, r, limit, pos)
        if pos in POS_HINT and len(lemma) <= 2 and not any(pos_fits(e, pos) for e in entries):
            return [], False  # a stray kana the tokenizer called a verb (っ -> く) isn't 九 "nine"
        return entries, False


_POTENTIAL = dict(zip("えけげせてねべめれ", "うくぐすつぬぶむる"))

# tokenizer part of speech -> JMdict pos codes it can be
POS_HINT = {"動詞": ("v",), "形容詞": ("adj-i", "adj-ix"), "副詞": ("adv",), "名詞": ("n", "adj-na", "vs", "pn", "num", "ctr"),
            "感動詞": ("int",), "連体詞": ("adj-pn",), "接続詞": ("conj",)}

# kana spellings whose everyday meaning isn't the dictionary's most "frequent" homograph
PREFER = {"なる": "成る", "いる": "居る", "ある": "有る", "いく": "行く", "くる": "来る", "いう": "言う", "みる": "見る",
          "おく": "置く", "たつ": "立つ", "とる": "取る", "でる": "出る", "かける": "掛ける", "つく": "付く",
          "いい": "良い", "よい": "良い", "ない": "無い", "こと": "事", "もの": "物", "とき": "時", "ところ": "所",
          "やつ": "奴", "わけ": "訳", "はず": "筈", "ため": "為", "まま": "儘", "ほう": "方", "うち": "内",
          "あげる": "上げる", "くれる": "呉れる", "もらう": "貰う", "しまう": "仕舞う", "いただく": "頂く",
          "わかる": "分かる", "できる": "出来る", "すごい": "凄い", "やめる": "止める", "まずい": "不味い"}


def pos_fits(e: Entry, pos: str) -> bool:
    hint = POS_HINT.get(pos)
    return bool(hint and e.senses and any(code.startswith(hint) for code in e.senses[0]["pos"]))


_shared = None


def shared() -> Dictionary | None:
    """The installed dictionary, or None when it hasn't been downloaded yet."""
    global _shared
    if _shared is None and installed():
        _shared = Dictionary()
    return _shared
