"""Japanese text analysis for the study tools: words, dictionary forms, furigana, romaji input."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

from .dictionary import kata_to_hira

_tok = None
_tok_lock = threading.Lock()


def tokenizer():
    global _tok
    with _tok_lock:
        if _tok is None:
            from janome.tokenizer import Tokenizer

            _tok = Tokenizer()
    return _tok


KANJI = re.compile(r"[㐀-䶿一-鿿豈-﫿々〆ヵヶ]")
CONTENT_POS = {"名詞", "動詞", "形容詞", "副詞", "形容動詞", "連体詞", "感動詞"}
DRILL_POS = CONTENT_POS - {"感動詞"}  # interjections (あっ, ええ) aren't worth a drill
SKIP_POS2 = {"数", "非自立", "代名詞", "接尾", "固有名詞"}  # not worth drilling


@dataclass
class Token:
    surface: str
    base: str
    reading: str  # hiragana
    pos: str
    pos2: str
    ctype: str = ""  # conjugation type (五段・カ行, 一段, ...)
    form: str = ""  # conjugation form (連用形, 命令ｒｏ, 仮定形, ...)
    start: int = 0  # char offset in the analysed text


@dataclass
class Word:
    """A clickable unit: a content word plus the endings attached to it (食べ+させ+られ+なかった)."""

    text: str
    lemma: str  # dictionary form used for lookups and known-word tracking
    reading: str  # reading of the whole surface, hiragana
    lemma_reading: str
    pos: str
    start: int  # char offset in the line
    tokens: list[Token] = field(default_factory=list)

    @property
    def is_content(self) -> bool:
        return self.pos in CONTENT_POS and bool(re.search(r"[぀-ヿ㐀-鿿]", self.lemma))

    @property
    def drillable(self) -> bool:
        head = self.tokens[0] if self.tokens else None
        return (self.is_content and self.pos in DRILL_POS and (head is None or head.pos2 not in SKIP_POS2)
                and len(self.lemma) > 0)


_ATTACH_POS = {"助動詞"}
_ATTACH_POS2 = {"接尾", "非自立"}


def tokenize(text: str) -> list[Token]:
    out = []
    pos = 0
    for t in tokenizer().tokenize(text):
        parts = t.part_of_speech.split(",")
        reading = t.reading if t.reading and t.reading != "*" else t.surface
        base = t.base_form if t.base_form and t.base_form != "*" else t.surface
        at = text.find(t.surface, pos)
        at = pos if at < 0 else at
        pos = at + len(t.surface)
        out.append(Token(t.surface, base, kata_to_hira(reading), parts[0], parts[1] if len(parts) > 1 else "",
                         t.infl_type if t.infl_type != "*" else "", t.infl_form if t.infl_form != "*" else "", at))
    return out


def words(text: str, dictionary=None) -> list[Word]:
    """Group tokens into study units. With a dictionary, noun compounds the dictionary knows
    (日本 + 語 -> 日本語) are kept together."""
    toks = tokenize(text)
    out: list[Word] = []
    pos = 0
    i = 0
    while i < len(toks):
        t = toks[i]
        unit = [t]
        j = i + 1
        if dictionary is not None and t.pos == "名詞":
            # longest dictionary compound of up to 4 nouns
            for k in range(min(len(toks), i + 4), i + 1, -1):
                if all(x.pos == "名詞" for x in toks[i:k]) and dictionary.has("".join(x.surface for x in toks[i:k])):
                    unit = toks[i:k]
                    j = k
                    break
        if t.pos in ("動詞", "形容詞") or (t.pos == "名詞" and t.pos2 == "サ変接続"):
            while j < len(toks):
                n = toks[j]
                if n.pos in _ATTACH_POS or (n.pos in ("動詞", "形容詞") and n.pos2 in _ATTACH_POS2) or \
                        (n.pos == "助詞" and n.pos2 == "接続助詞" and n.surface in ("て", "で", "ちゃ", "じゃ")):
                    unit.append(n)
                    j += 1
                else:
                    break
        surface = "".join(x.surface for x in unit)
        start = text.find(surface, pos)
        start = pos if start < 0 else start
        lemma = "".join(x.surface for x in unit[:-1]) + unit[-1].base if len(unit) > 1 and unit is not None \
            and all(x.pos == "名詞" for x in unit) else unit[0].base
        lemma_reading = kata_to_hira(_lemma_reading(unit))
        out.append(Word(surface, lemma, "".join(x.reading for x in unit), lemma_reading, unit[0].pos, start, unit))
        pos = start + len(surface)
        i = j
    return out


def _lemma_reading(unit: list[Token]) -> str:
    head = unit[0]
    if all(x.pos == "名詞" for x in unit):
        return "".join(x.reading for x in unit)
    if head.base == head.surface:
        return head.reading
    # conjugated: replace the surface's trailing kana with the base form's
    common = 0
    while common < min(len(head.surface), len(head.base)) and head.surface[common] == head.base[common]:
        common += 1
    stem_reading = head.reading[: max(0, len(head.reading) - (len(head.surface) - common))]
    return stem_reading + kata_to_hira(head.base[common:])


def furigana(surface: str, reading: str) -> list[tuple[str, str | None]]:
    """Split a word into (text, ruby) pieces so ruby only sits over kanji: 食べる/たべる -> 食(た)べる."""
    reading = kata_to_hira(reading)
    if not KANJI.search(surface) or not reading or kata_to_hira(surface) == reading:
        return [(surface, None)]
    parts = re.findall(r"[㐀-䶿一-鿿豈-﫿々〆ヵヶ]+|[^㐀-䶿一-鿿豈-﫿々〆ヵヶ]+",
                       surface)
    pattern = "".join("(.+?)" if KANJI.match(p) else f"({re.escape(kata_to_hira(p))})" for p in parts)
    m = re.fullmatch(pattern, reading)
    if not m:
        return [(surface, reading)]
    return [(p, g if KANJI.match(p) else None) for p, g in zip(parts, m.groups())]


# --------------------------------------------------------------------------- romaji input

_ROMAJI = {
    "kya": "きゃ", "kyu": "きゅ", "kyo": "きょ", "sha": "しゃ", "shu": "しゅ", "sho": "しょ", "chi": "ち",
    "cha": "ちゃ", "chu": "ちゅ", "cho": "ちょ", "tsu": "つ", "shi": "し", "nya": "にゃ", "nyu": "にゅ",
    "nyo": "にょ", "hya": "ひゃ", "hyu": "ひゅ", "hyo": "ひょ", "mya": "みゃ", "myu": "みゅ", "myo": "みょ",
    "rya": "りゃ", "ryu": "りゅ", "ryo": "りょ", "gya": "ぎゃ", "gyu": "ぎゅ", "gyo": "ぎょ", "bya": "びゃ",
    "byu": "びゅ", "byo": "びょ", "pya": "ぴゃ", "pyu": "ぴゅ", "pyo": "ぴょ", "jya": "じゃ", "jyu": "じゅ",
    "jyo": "じょ", "sya": "しゃ", "syu": "しゅ", "syo": "しょ", "tya": "ちゃ", "tyu": "ちゅ", "tyo": "ちょ",
    "dya": "ぢゃ", "dyu": "ぢゅ", "dyo": "ぢょ", "xtu": "っ", "ltu": "っ", "dzu": "づ",
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ", "sa": "さ", "si": "し", "su": "す", "se": "せ",
    "so": "そ", "ta": "た", "ti": "ち", "tu": "つ", "te": "て", "to": "と", "na": "な", "ni": "に", "nu": "ぬ",
    "ne": "ね", "no": "の", "ha": "は", "hi": "ひ", "fu": "ふ", "hu": "ふ", "he": "へ", "ho": "ほ", "ma": "ま",
    "mi": "み", "mu": "む", "me": "め", "mo": "も", "ya": "や", "yu": "ゆ", "yo": "よ", "ra": "ら", "ri": "り",
    "ru": "る", "re": "れ", "ro": "ろ", "wa": "わ", "wo": "を", "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ",
    "go": "ご", "za": "ざ", "ji": "じ", "zi": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ", "da": "だ", "di": "ぢ",
    "du": "づ", "de": "で", "do": "ど", "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ", "pa": "ぱ",
    "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ", "ja": "じゃ", "ju": "じゅ", "jo": "じょ", "je": "じぇ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ", "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ",
    "vo": "ゔぉ", "ti-": "てぃ", "xa": "ぁ", "xi": "ぃ", "xu": "ぅ", "xe": "ぇ", "xo": "ぉ", "xya": "ゃ",
    "xyu": "ゅ", "xyo": "ょ", "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お", "nn": "ん", "n'": "ん",
    "-": "ー",
}


def romaji_to_hiragana(s: str) -> str:
    s = s.lower().strip()
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        # double consonant -> small tsu
        if i + 1 < len(s) and c == s[i + 1] and c.isalpha() and c not in "aeioun":
            out.append("っ")
            i += 1
            continue
        for size in (3, 2, 1):
            chunk = s[i:i + size]
            if chunk in _ROMAJI:
                out.append(_ROMAJI[chunk])
                i += size
                break
        else:
            if c == "n":  # n before a consonant or at the end
                out.append("ん")
            else:
                out.append(c)
            i += 1
    return "".join(out)


def same_reading(answer: str, reading: str) -> bool:
    a = kata_to_hira(answer.strip())
    if re.search(r"[a-zA-Z]", a):
        a = romaji_to_hiragana(a)
    a = a.replace(" ", "").replace("　", "")
    return a == kata_to_hira(reading)
