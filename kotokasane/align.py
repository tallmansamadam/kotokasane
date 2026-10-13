"""Match Japanese words to the English words that translate them, for colour coding.

Uses the dictionary: a Japanese word matches an English word in the paired line when one of its
glosses contains that word (after light stemming). Katakana names are matched by sound
(ヴァッシュ ~ Vash). Each matched pair gets a colour; unmatched words stay plain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from . import nlp

PAIR_COLORS = ["#ff8a80", "#ffd180", "#b9f6ca", "#80d8ff", "#ea80fc", "#ffab40", "#a7ffeb", "#ff80ab",
               "#ccff90", "#8c9eff"]

STOP = {"a", "an", "the", "to", "of", "be", "is", "are", "was", "were", "it", "in", "on", "at", "for", "and", "or",
        "one", "one's", "oneself", "someone", "something", "etc", "with", "as", "by", "from", "that", "this", "s",
        "do", "does", "did", "have", "has", "not", "no", "so", "up", "out", "into", "e", "g", "eg", "i", "you", "me",
        "my", "your", "he", "she", "we", "they", "them", "his", "her", "its", "our", "their", "what", "who"}


# Japanese words too generic to colour-match (their glosses hit unrelated English: ない ~ "beings")
JP_SKIP = {"ない", "ある", "いる", "する", "なる", "こと", "もの", "よう", "それ", "これ", "あれ", "そう", "ここ",
           "そこ", "どう", "いう", "やる", "くる", "いく", "みる", "おる"}

# English words so generic they only count when they are the word's main meaning
WEAK = {"make", "get", "take", "like", "go", "come", "give", "put", "thing", "way", "time", "say", "see", "look",
        "let", "keep", "set", "turn", "run", "bring", "hold", "work", "well", "just", "even", "all", "only"}


def stem(w: str) -> str:
    w = w.lower().strip("'")
    for suf, rep in (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", ""), ("'s", ""), ("n't", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: len(w) - len(suf)] + rep
    return w


@dataclass
class Pair:
    jp_index: int  # index into the Japanese word list
    en_spans: list[tuple[int, int]]  # character spans in the English line
    color: str


_KANA_ROMAJI = None


def kana_to_romaji(s: str) -> str:
    global _KANA_ROMAJI
    if _KANA_ROMAJI is None:
        table = {}
        for r, k in nlp._ROMAJI.items():
            if k not in table or len(r) < len(table[k]):
                table[k] = r
        _KANA_ROMAJI = table
    s = nlp.kata_to_hira(s)
    out, i = [], 0
    while i < len(s):
        if s[i] == "っ" and i + 1 < len(s):
            nxt = kana_to_romaji(s[i + 1])
            out.append(nxt[:1])
            i += 1
            continue
        for size in (2, 1):
            chunk = s[i:i + size]
            if chunk in _KANA_ROMAJI:
                out.append(_KANA_ROMAJI[chunk])
                i += size
                break
        else:
            if s[i] == "ー" and out:
                out.append(out[-1][-1:])
            else:
                out.append(s[i])
            i += 1
    return "".join(out)


def _sounds_like(katakana: str, english: str) -> bool:
    r = kana_to_romaji(katakana).replace("u", "").replace("o", "")
    e = english.lower().replace("u", "").replace("o", "")
    return len(e) >= 3 and SequenceMatcher(None, r, e).ratio() >= 0.7


def align(words: list[nlp.Word], english: str, dictionary, reserved: dict[str, str] | None = None) -> list[Pair]:
    """Pairs of (Japanese word, English spans). `reserved` maps lemmas to fixed colours (Scene Gate)."""
    reserved = reserved or {}
    tokens = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"[A-Za-z][A-Za-z'\-]*", english)]
    used: set[int] = set()
    pairs = []
    color_i = 0
    for wi, w in enumerate(words):
        if not w.is_content or w.pos in ("感動詞",) or w.lemma in JP_SKIP:
            continue
        spans: list[tuple[int, int]] = []
        if dictionary is not None:
            entries, _ = dictionary.for_word(w.text, w.reading, w.lemma, w.lemma_reading, w.pos, 2, len(w.tokens))
            gloss_words = set()
            phrases = []
            main = set()
            if entries and entries[0].senses:
                first = re.sub(r"\(.*?\)", "", entries[0].senses[0]["gloss"][0]).lower()
                main = {stem(x) for x in re.findall(r"[a-z][a-z'\-]*", first) if x not in STOP}
            for e in entries:
                for s in e.senses[:4]:
                    for g in s["gloss"][:6]:
                        g2 = re.sub(r"\(.*?\)", "", g).lower()
                        ws = [stem(x) for x in re.findall(r"[a-z][a-z'\-]*", g2) if x not in STOP]
                        gloss_words.update(x for x in ws if len(x) >= 3)
                        if len(ws) >= 2:
                            phrases.append(ws)
            for k, (a, b, tok) in enumerate(tokens):
                if k in used or tok.lower() in STOP:
                    continue
                st = stem(tok)
                if st in gloss_words and (st not in WEAK or st in main):
                    spans.append((a, b))
                    used.add(k)
                    break
        if not spans and re.fullmatch(r"[ァ-ヶー・]+", w.text):
            for k, (a, b, tok) in enumerate(tokens):
                if k not in used and tok[:1].isupper() and _sounds_like(w.text, tok):
                    spans.append((a, b))
                    used.add(k)
                    break
        if spans:
            color = reserved.get(w.lemma) or PAIR_COLORS[color_i % len(PAIR_COLORS)]
            if w.lemma not in reserved:
                color_i += 1
            pairs.append(Pair(wi, spans, color))
    return pairs
