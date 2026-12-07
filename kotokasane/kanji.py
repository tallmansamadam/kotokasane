"""Kanji details (KANJIDIC2) and stroke order (KanjiVG), in one SQLite file.

`download()` fetches kanjidic2.xml.gz (EDRDG, CC BY-SA 4.0, ~1.5 MB) and the KanjiVG stroke data
(kanjivg.xml.gz from the latest GitHub release, CC BY-SA 3.0, ~4 MB) and builds kanji.db.
Stroke paths are SVG path data on a 109x109 grid, in stroke order.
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

KANJIDIC_URL = "http://www.edrdg.org/kanjidic/kanjidic2.xml.gz"
KANJIVG_API = "https://api.github.com/repos/KanjiVG/kanjivg/releases/latest"
ATTRIBUTION = ("KANJIDIC2 © EDRDG (CC BY-SA 4.0); stroke order from KanjiVG © Ulrich Apel (CC BY-SA 3.0)")


@dataclass
class Kanji:
    literal: str
    meanings: list[str]
    on: list[str]
    kun: list[str]
    strokes: int
    grade: int | None
    jlpt: int | None  # old 4-level JLPT from KANJIDIC2 (4 = easiest)
    freq: int | None  # newspaper frequency rank (1 = most common)
    paths: list[str]  # SVG path data per stroke, in order


def db_path() -> Path:
    return data_dir() / "kanji.db"


def installed() -> bool:
    return db_path().exists()


def _kanjivg_url() -> str:
    import requests

    rel = requests.get(KANJIVG_API, timeout=30, headers={"Accept": "application/vnd.github+json"}).json()
    for a in rel.get("assets", []):
        if a["name"].endswith(".xml.gz"):
            return a["browser_download_url"]
    raise RuntimeError("KanjiVG release has no .xml.gz asset")


def download(progress=print) -> Path:
    import requests

    progress("Downloading KANJIDIC2...")
    kd = requests.get(KANJIDIC_URL, timeout=120)
    kd.raise_for_status()
    url = _kanjivg_url()
    progress(f"Downloading KanjiVG stroke data ({url.rsplit('/', 1)[-1]})...")
    kv = requests.get(url, timeout=180)
    kv.raise_for_status()
    progress("Building kanji database...")
    build(gzip.decompress(kd.content), gzip.decompress(kv.content), db_path())
    progress(f"Kanji data ready ({ATTRIBUTION})")
    return db_path()


def parse_kanjivg(xml_bytes: bytes) -> dict[str, list[str]]:
    """{kanji: [path d, ...]} in stroke order (document order of the stroke paths)."""
    out: dict[str, list[str]] = {}
    text = re.sub(rb"<!DOCTYPE.*?\]>", b"", xml_bytes, count=1, flags=re.S)
    for _, el in ET.iterparse(io.BytesIO(text), events=("end",)):
        if not el.tag.endswith("kanji"):
            continue
        kid = el.get("id", "")
        m = re.fullmatch(r"kvg:kanji_([0-9a-f]{4,5})", kid)
        if m:
            ch = chr(int(m.group(1), 16))
            paths = [p.get("d") for p in el.iter() if p.tag.endswith("path") and p.get("d")]
            if paths:
                out[ch] = paths
        el.clear()
    return out


def build(kanjidic_xml: bytes, kanjivg_xml: bytes | None, path: Path):
    strokes = parse_kanjivg(kanjivg_xml) if kanjivg_xml else {}
    tmp = path.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(tmp)
    db.execute("CREATE TABLE k (literal TEXT PRIMARY KEY, meanings TEXT, onr TEXT, kun TEXT, strokes INTEGER, "
               "grade INTEGER, jlpt INTEGER, freq INTEGER, paths TEXT)")
    rows = []
    text = re.sub(rb"<!DOCTYPE.*?\]>", b"", kanjidic_xml, count=1, flags=re.S)
    for _, el in ET.iterparse(io.BytesIO(text), events=("end",)):
        if el.tag != "character":
            continue
        lit = el.findtext("literal")
        misc = el.find("misc")

        def num(tag):
            v = misc.findtext(tag) if misc is not None else None
            return int(v) if v and v.isdigit() else None

        meanings, on, kun = [], [], []
        for rm in el.iter("rmgroup"):
            for r in rm.findall("reading"):
                if r.get("r_type") == "ja_on":
                    on.append(r.text)
                elif r.get("r_type") == "ja_kun":
                    kun.append(r.text)
            meanings += [m.text for m in rm.findall("meaning") if m.get("m_lang") in (None, "en") and m.text]
        sc = misc.find("stroke_count") if misc is not None else None
        rows.append((lit, json.dumps(meanings), json.dumps(on, ensure_ascii=False), json.dumps(kun, ensure_ascii=False),
                     int(sc.text) if sc is not None else 0, num("grade"), num("jlpt"), num("freq"),
                     json.dumps(strokes.get(lit, []))))
        el.clear()
    db.executemany("INSERT OR REPLACE INTO k VALUES (?,?,?,?,?,?,?,?,?)", rows)
    db.commit()
    db.close()
    tmp.replace(path)


class KanjiDB:
    _local = threading.local()

    def __init__(self, path: Path | None = None):
        self.path = path or db_path()

    @property
    def db(self):
        con = getattr(self._local, "con", None)
        if con is None or getattr(self._local, "p", None) != self.path:
            con = sqlite3.connect(self.path, check_same_thread=False)
            self._local.con, self._local.p = con, self.path
        return con

    def get(self, ch: str) -> Kanji | None:
        r = self.db.execute("SELECT * FROM k WHERE literal=?", (ch,)).fetchone()
        if not r:
            return None
        return Kanji(r[0], json.loads(r[1]), json.loads(r[2]), json.loads(r[3]), r[4], r[5], r[6], r[7], json.loads(r[8]))


_shared = None


def shared() -> KanjiDB | None:
    global _shared
    if _shared is None and installed():
        _shared = KanjiDB()
    return _shared


# ------------------------------------------------------------------------- SVG path -> lines


def path_points(d: str, steps: int = 12) -> list[tuple[float, float]]:
    """Sample an SVG path (M/L/C/S/Q/T/Z, absolute and relative: what KanjiVG uses) into points."""
    toks = re.findall(r"[MmLlCcSsQqTtZzHhVv]|-?\d*\.?\d+(?:e-?\d+)?", d)
    pts: list[tuple[float, float]] = []
    i = 0
    cmd = ""
    x = y = 0.0
    start = (0.0, 0.0)
    last_ctrl = None

    def nums(k):
        nonlocal i
        vals = [float(v) for v in toks[i:i + k]]
        i += k
        return vals

    def cubic(p0, p1, p2, p3):
        for s in range(1, steps + 1):
            t = s / steps
            mt = 1 - t
            pts.append((mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
                        mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1]))

    while i < len(toks):
        if re.fullmatch(r"[A-Za-z]", toks[i]):
            cmd = toks[i]
            i += 1
            if cmd in "Zz":
                pts.append(start)
                x, y = start
                continue
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            dx, dy = nums(2)
            x, y = (x + dx, y + dy) if rel else (dx, dy)
            start = (x, y)
            pts.append((x, y))
            cmd = "l" if rel else "L"
            last_ctrl = None
        elif c == "L":
            dx, dy = nums(2)
            x, y = (x + dx, y + dy) if rel else (dx, dy)
            pts.append((x, y))
            last_ctrl = None
        elif c == "H":
            (dx,) = nums(1)
            x = x + dx if rel else dx
            pts.append((x, y))
        elif c == "V":
            (dy,) = nums(1)
            y = y + dy if rel else dy
            pts.append((x, y))
        elif c == "C":
            a = nums(6)
            if rel:
                a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y, a[4] + x, a[5] + y]
            cubic((x, y), (a[0], a[1]), (a[2], a[3]), (a[4], a[5]))
            last_ctrl = (a[2], a[3])
            x, y = a[4], a[5]
        elif c == "S":
            a = nums(4)
            if rel:
                a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y]
            c1 = (2 * x - last_ctrl[0], 2 * y - last_ctrl[1]) if last_ctrl else (x, y)
            cubic((x, y), c1, (a[0], a[1]), (a[2], a[3]))
            last_ctrl = (a[0], a[1])
            x, y = a[2], a[3]
        elif c in "QT":
            a = nums(4 if c == "Q" else 2)
            if c == "T":
                q = (2 * x - last_ctrl[0], 2 * y - last_ctrl[1]) if last_ctrl else (x, y)
                end = (a[0] + x, a[1] + y) if rel else (a[0], a[1])
            else:
                q = (a[0] + x, a[1] + y) if rel else (a[0], a[1])
                end = (a[2] + x, a[3] + y) if rel else (a[2], a[3])
            cubic((x, y), (x + 2 / 3 * (q[0] - x), y + 2 / 3 * (q[1] - y)),
                  (end[0] + 2 / 3 * (q[0] - end[0]), end[1] + 2 / 3 * (q[1] - end[1])), end)
            last_ctrl = q
            x, y = end
        else:
            i += 1
    return pts


# ------------------------------------------------------------------ kanji readings inside a word

_DAKUTEN = dict(zip("かきくけこさしすせそたちつてとはひふへほ", "がぎぐげござじずぜぞだぢづでどばびぶべぼ"))
_HANDAKU = dict(zip("はひふへほ", "ぱぴぷぺぽ"))
_GEMINATE_ENDS = "つくちき"


def _hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def _candidates(k: Kanji) -> list[tuple[str, str]]:
    """(reading, 'on'|'kun') with the sound changes compounds cause: rendaku (ひと -> びと) and gemination
    (がく -> がっ)."""
    base = [(_hira(r), "on") for r in k.on] + [(r.split(".")[0], "kun") for r in k.kun]
    out = []
    for r, kind in base:
        r = r.strip("-").replace("-", "")
        if not r:
            continue
        forms = {r}
        if r[0] in _DAKUTEN:
            forms.add(_DAKUTEN[r[0]] + r[1:])
        if r[0] in _HANDAKU:
            forms.add(_HANDAKU[r[0]] + r[1:])
        if len(r) > 1 and r[-1] in _GEMINATE_ENDS:
            forms |= {f[:-1] + "っ" for f in list(forms)} | {f[:-1] for f in list(forms)}  # がっ; 日本: にち -> に
        out += [(f, kind) for f in forms]
    return out


def split_reading(text: str, reading: str, db: "KanjiDB | None" = None) -> list[tuple[str, str, str]] | None:
    """Each kanji of a kanji run with its share of the reading: 日本語/にほんご -> [(日, に, kun?), ...].
    Returns [(char, reading, 'on'|'kun'|'')] or None when the reading can't be split with confidence
    (jukujikun like 今日 (きょう) is read as a whole)."""
    db = db or shared()
    reading = _hira(reading)
    if db is None or not text or not reading:
        return None
    chars = list(text)
    cands = []
    for i, ch in enumerate(chars):
        if ch == "々" and i:  # repeat mark: same reading as the previous kanji (with rendaku)
            cands.append(None)
            continue
        k = db.get(ch)
        if k is None:
            return None
        cands.append(_candidates(k))

    def go(i: int, pos: int, prev: list[tuple[str, str]]):
        if i == len(chars):
            return [] if pos == len(reading) else None
        options = cands[i]
        if options is None:  # 々
            options = [(r, kind) for r, kind in _candidates(Kanji(chars[i - 1], [], [], [], 0, None, None, None, []))] or []
            prev_r, prev_kind = prev[-1] if prev else ("", "")
            variants = {prev_r} | ({_DAKUTEN[prev_r[0]] + prev_r[1:]} if prev_r and prev_r[0] in _DAKUTEN else set())
            options = [(v, prev_kind) for v in variants]
        for r, kind in sorted(options, key=lambda o: -len(o[0])):  # longest first
            if reading.startswith(r, pos):
                rest = go(i + 1, pos + len(r), prev + [(r, kind)])
                if rest is not None:
                    return [(chars[i], r, kind)] + rest
        return None

    return go(0, 0, [])


def readings_in(text: str, reading: str) -> dict[str, tuple[str, str]]:
    """Each kanji of a word -> (its reading in this word, 'on'/'kun'), where that can be told."""
    from . import nlp

    out: dict[str, tuple[str, str]] = {}
    for piece, ruby in nlp.furigana(text, reading):
        if not ruby or not nlp.KANJI.search(piece):
            continue
        split = split_reading(piece, ruby)
        if split:
            for ch, r, kind in split:
                out.setdefault(ch, (r, kind))
        elif len(piece) == 1:
            out.setdefault(piece, (ruby, ""))
    return out
