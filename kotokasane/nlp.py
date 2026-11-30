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
        counted = _counter_unit(toks, i)
        if counted:  # number + counter: 一匹 is いっぴき, not いち+ひき
            unit, reading = counted
            surface = "".join(x.surface for x in unit)
            start = text.find(surface, pos)
            start = pos if start < 0 else start
            out.append(Word(surface, surface, reading, reading, "名詞", start, unit))
            pos = start + len(surface)
            i += len(unit)
            continue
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
        reading = "".join(x.reading for x in unit)
        if dictionary is not None and len(unit) > 1 and all(x.pos == "名詞" for x in unit):
            # a compound has its own reading, not its parts' readings strung together (一人 ひとり, 二十歳 はたち)
            whole = _compound_reading(surface, reading, dictionary)
            if whole:
                reading = lemma_reading = whole
        out.append(Word(surface, lemma, reading, lemma_reading, unit[0].pos, start, unit))
        pos = start + len(surface)
        i = j
    return out


def _compound_reading(surface: str, joined: str, dictionary) -> str:
    """The dictionary's reading for a compound written exactly like this, if it has one."""
    for e in dictionary.lookup(surface, joined, 3):
        if surface in e.kanji:
            return joined if joined in e.readings else e.readings[0]
    return ""


# ------------------------------------------------------------------------ numbers + counters

_DIGIT_KANA = {"0": "ぜろ", "1": "いち", "2": "に", "3": "さん", "4": "よん", "5": "ご", "6": "ろく", "7": "なな",
               "8": "はち", "9": "きゅう"}
_GEMINATE = {"いち": "いっ", "ろく": "ろっ", "はち": "はっ", "じゅう": "じゅっ", "ひゃく": "ひゃっ"}
_P = dict(zip("はひふへほ", "ぱぴぷぺぽ"))
_B = dict(zip("はひふへほ", "ばびぶべぼ"))
_G = dict(zip("かきくけこ", "がぎぐげご"))
_DAYS = {"に": "ふつか", "さん": "みっか", "よん": "よっか", "ご": "いつか", "ろく": "むいか", "なな": "なのか",
         "はち": "ようか", "きゅう": "ここのか", "じゅう": "とおか", "はつ": "はつか"}


def _num_reading(t: Token) -> str:
    if t.surface == "何":
        return "なん"
    if re.fullmatch(r"[0-9０-９]+", t.surface):
        digits = t.surface.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
        return _arabic_kana(int(digits))
    return kata_to_hira(t.reading)


def _arabic_kana(n: int) -> str:
    if n == 0:
        return "ぜろ"
    out = ""
    for value, name, special in ((10000, "まん", {}), (1000, "せん", {3: "さんぜん", 8: "はっせん"}),
                                 (100, "ひゃく", {3: "さんびゃく", 6: "ろっぴゃく", 8: "はっぴゃく"}), (10, "じゅう", {})):
        q, n = divmod(n, value)
        if q:
            out += special.get(q) or ((_arabic_kana(q) if q > 1 or value == 10000 else "") + name)
    return out + (_DIGIT_KANA[str(n)] if n else "")


def counter_reading(number: str, counter: str, counter_reading_: str) -> str:
    """Reading of a number + counter with the sound changes that join them: 一匹 いっぴき, 三匹 さんびき,
    六本 ろっぽん, 一個 いっこ, 三階 さんがい, 十分 じゅっぷん, 二人 ふたり, 四時 よじ, 二十歳 はたち, 三日 みっか.
    `number` is the number's kana reading (いち, にじゅう, なん...)."""
    cr = kata_to_hira(counter_reading_)
    last = next((k for k in sorted(_GEMINATE.keys() | {"に", "さん", "よん", "ご", "なな", "きゅう", "なん", "せん", "まん"},
                                   key=len, reverse=True) if number.endswith(k)), "")
    head = number[: len(number) - len(last)] if last else number
    if counter == "人" and number in ("いち", "に"):
        return {"いち": "ひとり", "に": "ふたり"}[number]
    if counter == "人" and number == "よん":
        return "よにん"
    if counter in ("歳", "才") and number == "にじゅう":
        return "はたち"
    if counter == "日" and cr in ("にち", "か") and (number in _DAYS or number in ("じゅうよん", "にじゅう", "にじゅうよん")):
        return {"じゅうよん": "じゅうよっか", "にじゅう": "はつか", "にじゅうよん": "にじゅうよっか"}.get(number) or _DAYS[number]
    if counter in ("時", "年", "円") and last == "よん":
        return head + "よ" + cr
    if counter == "時" and last in ("なな", "きゅう"):
        return head + {"なな": "しち", "きゅう": "く"}[last] + cr
    if counter == "月" and cr == "がつ" and last in ("よん", "なな", "きゅう"):
        return head + {"よん": "し", "なな": "しち", "きゅう": "く"}[last] + cr
    if not cr:
        return number
    c0 = cr[0]
    if c0 in _P:  # 匹 本 杯 分 泊 発 ...
        if last in _GEMINATE:
            return head + _GEMINATE[last] + _P[c0] + cr[1:]
        if last in ("さん", "なん", "せん", "まん"):
            return number + (_P if cr in ("ふん", "はく", "はつ", "ぱつ") else _B)[c0] + cr[1:]
        if last == "よん" and cr == "ふん":
            return number + "ぷん"
        return number + cr
    if c0 in "かきくけこ":  # 個 回 階 ヶ月 巻 曲 件 軒
        if last in _GEMINATE:
            return head + _GEMINATE[last] + cr
        if last in ("さん", "なん") and counter in ("階", "軒"):
            return number + _G[c0] + cr[1:]
        return number + cr
    if c0 in "さしすせそたちつてと":  # 冊 歳 足 着 点 頭 通 週
        if last in ("いち", "はち", "じゅう"):
            return head + _GEMINATE[last] + cr
        if last in ("さん", "なん") and counter == "足":
            return number + "ぞく"
        return number + cr
    return number + cr


def _counter_unit(toks: list[Token], i: int) -> tuple[list[Token], str] | None:
    """Number tokens followed by a counter suffix, with the reading of the whole."""
    j = i
    while j < len(toks) and (toks[j].pos2 == "数" or (j == i and toks[j].surface == "何")):
        j += 1
    if j == i or j >= len(toks) or toks[j].pos2 != "接尾" or toks[j].pos != "名詞":
        return None
    number = "".join(_num_reading(t) for t in toks[i:j])
    number = _fix_number(number, "".join(t.surface for t in toks[i:j]))
    counter = toks[j]
    return toks[i:j + 1], counter_reading(number, counter.surface, counter.reading)


def _fix_number(kana: str, surface: str) -> str:
    """Joined digit readings -> the spoken number where the joins change sound (三百 さんびゃく, 八千 はっせん)."""
    for a, b in (("さんひゃく", "さんびゃく"), ("ろくひゃく", "ろっぴゃく"), ("はちひゃく", "はっぴゃく"),
                 ("さんせん", "さんぜん"), ("はちせん", "はっせん"), ("なんひゃく", "なんびゃく"), ("なんせん", "なんぜん")):
        kana = kana.replace(a, b)
    return kana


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
    out = []
    for p, g in zip(parts, m.groups()):
        if KANJI.match(p) and len(p) > 1:
            out += _per_kanji(p, g)
        else:
            out.append((p, g if KANJI.match(p) else None))
    return out


def _per_kanji(run: str, reading: str) -> list[tuple[str, str | None]]:
    """Ruby per kanji when the run's reading splits cleanly (一匹 いっぴき -> 一 いっ, 匹 ぴき), keeping the
    compound's sound changes; read-as-a-whole runs (二十歳 はたち, 今日 きょう) keep one ruby."""
    try:
        from . import kanji
    except ImportError:
        return [(run, reading)]
    split = kanji.split_reading(run, reading) if kanji.installed() else None
    return [(ch, r) for ch, r, _ in split] if split else [(run, reading)]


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
