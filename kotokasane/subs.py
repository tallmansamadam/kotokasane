"""Subtitle model, parsers and writers.

All times are integer milliseconds so that repeated parsing, shifting and writing never accumulates
floating-point drift. Parsers are deliberately tolerant: subtitle files in the wild (and Japanese
ones in particular) come in Shift-JIS, with missing hours, comma/dot confusion, BOMs and so on.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, replace

# --------------------------------------------------------------------------------------- model


@dataclass
class Cue:
    start: int  # ms
    end: int  # ms
    text: str  # plain text, lines separated by "\n"
    style: str = ""  # source style (ASS) - used to tell signs and songs from dialogue
    kind: str = "dialogue"  # dialogue | sign | song
    mt: bool = False  # machine translated

    @property
    def duration(self) -> int:
        return self.end - self.start


@dataclass
class Track:
    cues: list[Cue] = field(default_factory=list)
    lang: str = ""  # ISO 639-1 ("ja", "en", ...) or "" when unknown
    source: str = ""  # human readable origin ("embedded #3", "kitsunekko: Trigun/ep21.srt")
    fmt: str = ""  # format it was parsed from

    def copy(self) -> "Track":
        return Track([replace(c) for c in self.cues], self.lang, self.source, self.fmt)

    def dialogue(self) -> list[Cue]:
        return [c for c in self.cues if c.kind == "dialogue"]

    def to_json(self) -> dict:
        return {"lang": self.lang, "source": self.source, "fmt": self.fmt,
                "cues": [{**asdict(c), "start": int(c.start), "end": int(c.end)} for c in self.cues]}  # numpy ints from sync

    @classmethod
    def from_json(cls, d: dict) -> "Track":
        return cls([Cue(**c) for c in d.get("cues", [])], d.get("lang", ""),
                   d.get("source", ""), d.get("fmt", ""))


# ------------------------------------------------------------------------------------ decoding

_JA_FALLBACKS = ("cp932", "euc_jp", "iso2022_jp")


def decode_bytes(data: bytes) -> str:
    """Decode subtitle bytes, coping with the Shift-JIS / EUC-JP files common for Japanese subs."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    # UTF-16 without BOM: lots of NULs in alternate bytes.
    head = data[:2000]
    if head and head.count(0) > len(head) // 4:
        odd_nuls = head[1::2].count(0)
        return data.decode("utf-16-le" if odd_nuls > head[0::2].count(0) else "utf-16-be", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Japanese encodings first: a cp932 file is also "valid" cp1252 but decodes to mojibake.
    for enc in _JA_FALLBACKS:
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        if _looks_japanese(text):
            return text
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
        if best is not None:
            return str(best)
    except Exception:
        pass
    for enc in ("cp932", "gb18030", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _looks_japanese(text: str) -> bool:
    kana = sum(1 for ch in text if "\u3040" <= ch <= "\u30ff")
    return kana >= 5 or kana > len(text) * 0.02


# ------------------------------------------------------------------------- language detection


def detect_lang(texts) -> str:
    """Guess a track's language from its text. Good enough to tell ja/zh/ko/en/other apart."""
    if isinstance(texts, str):
        sample = texts
    else:
        sample = "\n".join(list(texts)[:400])
    counts = {"kana": 0, "han": 0, "hangul": 0, "latin": 0, "cyr": 0, "other": 0}
    for ch in sample:
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0xFF66 <= o <= 0xFF9D:
            counts["kana"] += 1
        elif 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            counts["han"] += 1
        elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
            counts["hangul"] += 1
        elif ch.isalpha() and o < 0x250:
            counts["latin"] += 1
        elif 0x400 <= o <= 0x4FF:
            counts["cyr"] += 1
        elif ch.isalpha():
            counts["other"] += 1
    total = sum(counts.values())
    if not total:
        return ""
    if counts["kana"] > 0.05 * total:
        return "ja"
    if counts["hangul"] > 0.3 * total:
        return "ko"
    if counts["han"] > 0.3 * total:
        return "zh"
    if counts["cyr"] > 0.3 * total:
        return "ru"
    if counts["latin"] > 0.5 * total:
        low = sample.lower()
        words = re.findall(r"[a-zà-ÿ]+", low)
        if not words:
            return "en"
        marks = {
            "en": {"the", "you", "and", "is", "to", "what", "it", "that", "i", "this"},
            "es": {"que", "de", "no", "la", "el", "es", "y", "en", "lo", "por"},
            "fr": {"je", "de", "pas", "le", "la", "est", "vous", "et", "que", "tu"},
            "de": {"ich", "die", "der", "und", "nicht", "das", "du", "ist", "sie", "es"},
            "pt": {"que", "não", "de", "você", "o", "a", "é", "eu", "um", "isso"},
            "it": {"che", "non", "di", "è", "il", "la", "e", "un", "per", "sono"},
        }
        scores = {lang: sum(1 for w in words if w in m) for lang, m in marks.items()}
        return max(scores, key=scores.get)
    return ""


# ------------------------------------------------------------------------------------ helpers

_TIME_RE = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:[,.:](\d{1,3}))?")


def parse_time(s: str) -> int:
    """'01:02:03,456', '02:03.456', '1:02:03.45' (ASS centiseconds), '0:00:01' -> ms."""
    m = _TIME_RE.fullmatch(s.strip())
    if not m:
        raise ValueError(f"bad timestamp {s!r}")
    h, mi, se, frac = m.groups()
    ms = int((frac or "0").ljust(3, "0")[:3])
    return ((int(h or 0) * 60 + int(mi)) * 60 + int(se)) * 1000 + ms


def fmt_srt_time(ms: int) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_vtt_time(ms: int) -> str:
    return fmt_srt_time(ms).replace(",", ".")


def fmt_ass_time(ms: int) -> str:
    cs = (max(0, int(ms)) + 5) // 10  # round to nearest centisecond
    h, rem = divmod(cs, 360_000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


_HTML_TAG = re.compile(r"</?(?:i|b|u|s|font|span|c|v|ruby|rt|rp|lang)(?:[ .][^>]*)?>", re.I)
_ASS_TAG = re.compile(r"\{[^}]*\}")
_VTT_TS_TAG = re.compile(r"<\d{1,2}:\d{2}(?::\d{2})?\.\d{3}>")


def _clean_markup(text: str) -> str:
    text = _ASS_TAG.sub("", text)
    text = _VTT_TS_TAG.sub("", text)
    text = _HTML_TAG.sub("", text)
    text = html.unescape(text)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    lines = [ln.strip() for ln in text.replace("\r", "").split("\n")]
    return "\n".join(ln for ln in lines if ln)


# -------------------------------------------------------------------------------------- SRT

_SRT_TIMING = re.compile(
    r"^\s*((?:\d+:)?\d{1,2}:\d{1,2}(?:[,.:]\d{1,3})?)\s*-->\s*((?:\d+:)?\d{1,2}:\d{1,2}(?:[,.:]\d{1,3})?)"
)


def parse_srt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    cur: Cue | None = None
    buf: list[str] = []

    def flush():
        if cur is not None:
            # A bare number right before the next timing line is the next cue's index.
            while buf and (not buf[-1].strip() or buf[-1].strip().isdigit()):
                buf.pop()
            cur.text = _clean_markup("\n".join(buf))
            if cur.text:
                cues.append(cur)

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        m = _SRT_TIMING.match(line)
        if m:
            flush()
            buf = []
            try:
                cur = Cue(parse_time(m.group(1)), parse_time(m.group(2)), "")
            except ValueError:
                cur = None
            continue
        if cur is not None:
            buf.append(line)
    flush()
    return cues


def write_srt(cues: list[Cue]) -> str:
    out = []
    for i, c in enumerate(cues, 1):
        out.append(f"{i}\n{fmt_srt_time(c.start)} --> {fmt_srt_time(c.end)}\n{c.text}\n")
    return "\n".join(out)


# -------------------------------------------------------------------------------------- VTT

_VTT_TIMING = re.compile(r"^\s*((?:\d+:)?\d{1,2}:\d{2}\.\d{1,3})\s*-->\s*((?:\d+:)?\d{1,2}:\d{2}\.\d{1,3})")


def parse_vtt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    for block in blocks:
        lines = block.split("\n")
        for i, line in enumerate(lines):
            m = _VTT_TIMING.match(line)
            if m:
                body = _clean_markup("\n".join(lines[i + 1:]))
                if body:
                    cues.append(Cue(parse_time(m.group(1)), parse_time(m.group(2)), body))
                break
    return cues


def write_vtt(cues: list[Cue]) -> str:
    out = ["WEBVTT\n"]
    for c in cues:
        out.append(f"{fmt_vtt_time(c.start)} --> {fmt_vtt_time(c.end)}\n{c.text}\n")
    return "\n".join(out)


# -------------------------------------------------------------------------------------- ASS

_SIGN_STYLE = re.compile(r"sign|^ts|typeset|title|screen|note|logo|card|insert|caption|eyecatch|preview|next", re.I)
_SONG_STYLE = re.compile(r"kara|song|lyric|^op|^ed|op[ _-]|ed[ _-]|opening|ending|romaji|insert ?song|^fx", re.I)
_DIALOGUE_STYLE = re.compile(r"default|main|dial|italic|flash|thought|narrat|top|alt|overlap|internal", re.I)


_OWN_STYLE = re.compile(r"^(TL|NL)(-MT)?$")  # kotokasane's own dual-subtitle styles
_RUBY_STYLE = re.compile(r"ruby|furigana|reading", re.I)
_HALF_HEIGHT = re.compile(r"^\{[^}]*\\fscy(?:[1-5]\d|60)(?![\d.])[^}]*\}")
_KANA_ONLY = re.compile(r"[\u3040-\u30ff\s\u3000]+")
_HAS_KANJI = re.compile(r"[\u3400-\u9fff々]")


def classify_style(style: str, raw_text: str = "") -> str:
    s = style.strip()
    if _OWN_STYLE.match(s):
        return "dialogue"
    if _DIALOGUE_STYLE.search(s) and not _SONG_STYLE.match(s):
        return "dialogue"
    if _SONG_STYLE.search(s):
        return "song"
    if _SIGN_STYLE.search(s):
        return "sign"
    if re.search(r"\\(pos|move)\(", raw_text) or "\\k" in raw_text.lower():
        return "sign" if "\\k" not in raw_text.lower() else "song"
    return "dialogue"


def _drop_small_readings(cues: list[Cue], small: list[Cue]) -> list[Cue]:
    """TV-caption rips draw furigana as separate half-size events in the dialogue style. Size alone is the
    marker (まずは, でも are real rows); one is only dropped if full-size text with kanji is shown with it."""
    ids = {id(c) for c in small}
    words = [c for c in cues if id(c) not in ids and _HAS_KANJI.search(c.text)]
    gone = {id(s) for s in small if any(overlap(s, w) > 0 for w in words)}
    return [c for c in cues if id(c) not in gone]


_POS = re.compile(r"\\pos\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)")
_COLOUR = re.compile(r"\\1?c(&H[0-9A-Fa-f]+)")
_OPENERS = (("≪", "≫"), ("＜", "＞"), ("((", "))"), ("「", "」"), ("『", "』"))
_SPEAKER = re.compile(r"[⚞\s]*（[^）]+）")


def _continues(a: Cue, b: Cue, raw_a: str, raw_b: str) -> bool:
    """TV captions: is `b` the second row of `a`'s sentence, not another speaker shown at the same time? Same
    colour, and the same left edge - or one character in, under the text of a row that opened a ≪ or ((."""
    pa, pb = _POS.search(raw_a), _POS.search(raw_b)
    if (a.start, a.end, a.style, a.kind) != (b.start, b.end, b.style, b.kind) or not pa or not pb:
        return False
    if [m.group(1) for m in _COLOUR.finditer(raw_a)][:1] != [m.group(1) for m in _COLOUR.finditer(raw_b)][:1]:
        return False
    if float(pb[2]) <= float(pa[2]) or _SPEAKER.match(b.text):
        return False
    indent = float(pb[1]) - float(pa[1])
    still_open = any(a.text.count(o) > a.text.count(c) for o, c in _OPENERS)
    return abs(indent) < 1 or (still_open and 0 < indent <= 50)


def _join_rows(cues: list[Cue], raws: dict[int, str]) -> list[Cue]:
    out: list[Cue] = []
    last = ""  # raw text of the latest row of out[-1]
    for c in cues:
        raw = raws.get(id(c), "")
        if out and _continues(out[-1], c, last, raw):
            out[-1].text += "\n" + c.text
        else:
            out.append(c)
        last = raw
    return out


def parse_ass(text: str) -> list[Cue]:
    cues: list[Cue] = []
    raws: dict[int, str] = {}
    small: list[Cue] = []  # half-size kana: probably furigana
    fields = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    in_events = False
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith("["):
            in_events = stripped.lower() == "[events]"
            continue
        if not in_events:
            continue
        if stripped.lower().startswith("format:"):
            fields = [f.strip().lower() for f in stripped[7:].split(",")]
            continue
        if not stripped.lower().startswith("dialogue:"):
            continue
        parts = stripped[9:].split(",", len(fields) - 1)
        if len(parts) < len(fields):
            continue
        rec = dict(zip(fields, parts))
        raw = rec.get("text", "")
        if re.search(r"\\p[1-9]", raw):  # vector drawing, not text
            continue
        body = _clean_markup(raw)
        if not body:
            continue
        try:
            start, end = parse_time(rec["start"]), parse_time(rec["end"])
        except (KeyError, ValueError):
            continue
        style = rec.get("style", "").strip()
        if _RUBY_STYLE.search(style):
            continue  # furigana annotations; readings are regenerated where needed
        prev = cues[-1] if cues else None
        if rec.get("name", "").strip() == "ds-row" and prev and (prev.start, prev.end, prev.style) == (start, end, style):
            prev.text += "\n" + body  # one cue laid out as several positioned rows (furigana layout)
            continue
        cues.append(Cue(start, end, body, style=style, kind=classify_style(style, raw)))
        raws[id(cues[-1])] = raw
        if _HALF_HEIGHT.match(raw) and _KANA_ONLY.fullmatch(body):
            small.append(cues[-1])
    kept = _drop_small_readings(cues, small) if small else cues
    return _join_rows(kept, raws) if len(kept) < len(cues) else cues  # (readings dropped: a TV-caption rip)


# ------------------------------------------------------------------------------------- TTML


def _ttml_time(value: str, tick_rate: int, frame_rate: float) -> int:
    v = value.strip()
    if v.endswith("t"):
        return round(int(v[:-1]) * 1000 / tick_rate)
    if v.endswith("ms"):
        return round(float(v[:-2]))
    if v.endswith("s"):
        return round(float(v[:-1]) * 1000)
    if v.endswith("m"):
        return round(float(v[:-1]) * 60_000)
    if v.endswith("h"):
        return round(float(v[:-1]) * 3_600_000)
    parts = v.split(":")
    if len(parts) == 4:  # HH:MM:SS:FF
        h, m, s, f = parts
        return round(((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(f) * 1000 / frame_rate)
    return parse_time(v)


def parse_ttml(text: str) -> list[Cue]:
    text = re.sub(r"<!DOCTYPE[^>]*>", "", text)
    root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)

    def attr(el, name):
        for k, v in el.attrib.items():
            if k == name or k.endswith("}" + name):
                return v
        return None

    tick_rate = int(attr(root, "tickRate") or 10_000_000)
    frame_rate = float(attr(root, "frameRate") or 30)
    cues = []
    for p in root.iter():
        if not p.tag.endswith("p") or p.tag.endswith("ap"):
            continue
        b, e = attr(p, "begin"), attr(p, "end")
        if b is None:
            continue
        start = _ttml_time(b, tick_rate, frame_rate)
        if e is not None:
            end = _ttml_time(e, tick_rate, frame_rate)
        elif attr(p, "dur"):
            end = start + _ttml_time(attr(p, "dur"), tick_rate, frame_rate)
        else:
            continue

        def collect(el) -> str:
            out = el.text or ""
            for child in el:
                tag = child.tag.split("}")[-1]
                role = attr(child, "role") or ""
                if tag == "br":
                    out += "\n"
                elif role in ("x-ruby-text", "ruby-text") or tag == "rt":
                    pass  # drop furigana annotations, we generate our own
                else:
                    out += collect(child)
                out += child.tail or ""
            return out

        body = _clean_markup(collect(p))
        if body:
            cues.append(Cue(start, end, body))
    return cues


# ------------------------------------------------------------------------- YouTube json3


def parse_json3(text: str) -> list[Cue]:
    data = json.loads(text)
    cues = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        body = _clean_markup("".join(s.get("utf8", "") for s in segs))
        if not body:
            continue
        start = int(ev.get("tStartMs", 0))
        cues.append(Cue(start, start + int(ev.get("dDurationMs", 0)), body))
    return cues


# -------------------------------------------------------------------------------- dispatch


def sniff_format(text: str) -> str:
    head = text.lstrip("\ufeff \t\r\n")[:4000]
    if head.startswith("WEBVTT"):
        return "vtt"
    if "[Script Info]" in head or re.search(r"^\s*Dialogue:", head, re.M) or "[Events]" in text[:200000]:
        return "ass"
    if head.startswith("<") and re.search(r"<tt[\s>]", head):
        return "ttml"
    if head.startswith("{") and '"events"' in head:
        return "json3"
    if "-->" in head:
        return "srt"
    return ""


def parse(text: str, fmt: str = "") -> list[Cue]:
    fmt = fmt or sniff_format(text)
    parser = {"srt": parse_srt, "vtt": parse_vtt, "ass": parse_ass, "ssa": parse_ass,
              "ttml": parse_ttml, "dfxp": parse_ttml, "xml": parse_ttml, "json3": parse_json3}.get(fmt)
    if parser is None:
        raise ValueError("unrecognised subtitle format")
    return normalize(parser(text))


def load(path, lang: str = "", source: str = "") -> Track:
    with open(path, "rb") as f:
        data = f.read()
    return load_bytes(data, str(path), lang=lang, source=source or str(path))


def load_bytes(data: bytes, name: str = "", lang: str = "", source: str = "") -> Track:
    text = decode_bytes(data)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    fmt = sniff_format(text) or ext
    cues = parse(text, fmt)
    return Track(cues, lang or detect_lang(c.text for c in cues), source or name, fmt)


# ------------------------------------------------------------------------------ normalizing


def normalize(cues: list[Cue], max_duration: int = 15_000) -> list[Cue]:
    """Sort, drop empties and exact duplicates (karaoke layers), and repair broken end times."""
    cues = sorted((c for c in cues if c.text.strip()), key=lambda c: (c.start, c.end))
    out: list[Cue] = []
    seen = set()
    for c in cues:
        key = (c.start, c.end, c.text)
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    for i, c in enumerate(out):
        if c.end <= c.start:
            nxt = out[i + 1].start if i + 1 < len(out) else c.start + 2000
            c.end = c.start + max(500, min(2000, nxt - c.start))
        if c.end - c.start > max_duration and c.kind == "dialogue":
            c.end = c.start + max_duration
    return mark_sounds(out)


_SDH = re.compile(r"^[（(][^）)]{1,12}[）)]\s*|（[^）]{1,24}）|[［\[][^］\]]*[］\]]|〈[^〉]*〉")


def strip_sdh(text: str) -> str:
    """Remove speaker labels like （ヴァッシュ） and sound descriptions like ［銃声］."""
    lines = [_SDH.sub("", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln and ln not in ("♪", "～", "～♪", "♬", "♬～", "～♬"))


_FILLER_STRIP = re.compile(r"[\s、。！？!?…‥・ー〜～~♪♬♫っッぁぃぅぇぉゃゅょァィゥェォャュョ.,\-]+")


def is_filler(text: str) -> bool:
    """Sound-effect captions and bare interjections (（銃声）, ああっ, チッ, ♪〜): nothing to translate."""
    body = _FILLER_STRIP.sub("", strip_sdh(text))
    if not body:
        return True
    return len(body) <= 3 and all("぀" <= ch <= "ヿ" for ch in body) or         bool(re.fullmatch(r"(?i)(a+h*|o+h*|u+h*|e+h*|h+m+|m+|ugh|tsk|ha(ha)*|heh|huh|wow|whoa|eh)", body))


_NOISE_KANA = set("んうふはひへほぐンウフハヒヘホグ")  # breath, grunts, laughter: ハァ, ふぅ, うう, んっ, ハハハ, ぐぐ
_NOISE_WORDS = {"うん", "ううん", "ふん", "ほう", "ウン", "ウウン", "フン", "ホウ"}  # made of those sounds but words
_SOUND_NOTE = re.compile(r"（[^）]{0,20}(音|声|ハウリング|警笛|いびき|あくび|寝息)）")


def is_wordless(text: str) -> bool:
    """A caption with nothing spoken in words: sound notes (（足音）, (door creaks)), music marks (♪～),
    breathing/grunting/laughing (（デンジ）ハァ ハァ…, うう…, んっ, ハハハ) and onomatopoeia that comes with a
    sound note (ジジッ…（街灯の点滅音）). Spoken reactions (ああ？, えっ, ええっ!?) and real words are kept.
    Every line has to be wordless (two speakers can share a caption)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return bool(lines) and all(_line_wordless(ln) for ln in lines)


def _line_wordless(line: str) -> bool:
    core = strip_sdh(line)
    body = _FILLER_STRIP.sub("", core)
    if not body:
        return True
    kana = all("぀" <= ch <= "ヿ" for ch in body)
    broken_up = bool(re.search(r"[…\s]", core.strip(" 　…。、！？!?")))  # う… ん？ is a groan, うん is a word
    if kana and all(ch in _NOISE_KANA for ch in body) and (body not in _NOISE_WORDS or broken_up):
        return True
    katakana = all("゠" <= ch <= "ヿ" for ch in body)
    return katakana and len(body) <= 12 and bool(_SOUND_NOTE.search(line))  # ジジッ…（街灯の点滅音）


def mark_sounds(cues: list[Cue]) -> list[Cue]:
    """Re-label wordless dialogue captions as kind "sound": sync ignores them (they don't follow speech)
    and the player/exports can hide them so text appears when someone actually speaks."""
    for c in cues:
        if c.kind == "dialogue" and is_wordless(c.text):
            c.kind = "sound"
    return cues


def speech_only(cues: list[Cue]) -> list[Cue]:
    """Cues as shown when sound captions are hidden: no "sound" cues, speaker labels stripped."""
    out = []
    for c in mark_sounds([replace(c) for c in cues]):
        if c.kind == "sound":
            continue
        text = strip_sdh(c.text) if c.kind == "dialogue" else c.text
        if text:
            out.append(replace(c, text=text))
    return out


def shift(cues: list[Cue], offset_ms: int, scale: float = 1.0) -> list[Cue]:
    return [replace(c, start=round(c.start * scale) + offset_ms, end=round(c.end * scale) + offset_ms)
            for c in cues]


def overlap(a: Cue, b: Cue) -> int:
    return max(0, min(a.end, b.end) - max(a.start, b.start))
