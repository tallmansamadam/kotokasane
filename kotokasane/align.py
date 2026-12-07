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


# irregular English forms -> the base form dictionary glosses use
IRREGULAR = {
    "ate": "eat", "eaten": "eat", "went": "go", "gone": "go", "got": "get", "gotten": "get", "saw": "see", "seen": "see",
    "came": "come", "took": "take", "taken": "take", "gave": "give", "given": "give", "made": "make", "said": "say",
    "told": "tell", "thought": "think", "knew": "know", "known": "know", "found": "find", "felt": "feel", "left": "leave",
    "kept": "keep", "brought": "bring", "bought": "buy", "sold": "sell", "paid": "pay", "met": "meet", "ran": "run",
    "sat": "sit", "stood": "stand", "understood": "understand", "lost": "lose", "won": "win", "fought": "fight",
    "caught": "catch", "taught": "teach", "slept": "sleep", "spoke": "speak", "spoken": "speak", "wrote": "write",
    "written": "write", "drank": "drink", "drunk": "drink", "began": "begin", "begun": "begin", "broke": "break",
    "broken": "break", "chose": "choose", "chosen": "choose", "fell": "fall", "fallen": "fall", "flew": "fly",
    "forgot": "forget", "forgotten": "forget", "froze": "freeze", "grew": "grow", "grown": "grow", "hid": "hide",
    "hidden": "hide", "hit": "hit", "held": "hold", "hurt": "hurt", "laid": "lay", "led": "lead", "lent": "lend",
    "lit": "light", "meant": "mean", "rode": "ride", "rang": "ring", "rose": "rise", "sent": "send", "shot": "shoot",
    "shut": "shut", "sang": "sing", "sung": "sing", "sank": "sink", "slid": "slide", "spent": "spend", "stole": "steal",
    "stolen": "steal", "struck": "strike", "swam": "swim", "swore": "swear", "threw": "throw", "thrown": "throw",
    "woke": "wake", "wore": "wear", "worn": "wear", "died": "die", "dying": "die", "lying": "lie", "killed": "kill",
    "children": "child", "men": "man", "women": "woman", "people": "person", "feet": "foot", "teeth": "tooth",
    "mice": "mouse", "better": "good", "best": "good", "worse": "bad", "worst": "bad", "was": "be", "were": "be",
    "am": "be", "is": "be", "are": "be", "been": "be", "had": "have", "has": "have", "did": "do", "done": "do",
    "does": "do", "wanna": "want", "gonna": "go", "gotta": "have", "ya": "you", "y'all": "you", "'em": "them",
}


def stem(w: str) -> str:
    w = w.lower().strip("'")
    if w in IRREGULAR:
        return IRREGULAR[w]
    for suf, rep in (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", ""), ("'s", ""), ("n't", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            base = w[: len(w) - len(suf)] + rep
            if suf in ("ing", "ed") and len(base) >= 4 and base[-1] == base[-2] and base[-1] not in "lsz":
                base = base[:-1]  # stopped -> stop, running -> run
            return base
    return w


# Words the dictionary can't pair reliably but whose English is predictable. Matched before anything else,
# and allowed to hit English "stop words" (I, you, not, but...).
LEXICON = {
    # people
    "俺": "i me my mine myself", "僕": "i me my mine myself", "私": "i me my mine myself", "あたし": "i me my mine",
    "わし": "i me my", "うち": "i me my home", "自分": "myself yourself himself herself self own",
    "お前": "you your yours yourself", "あなた": "you your yours", "君": "you your", "てめえ": "you your bastard",
    "貴様": "you your bastard", "あんた": "you your", "おまえ": "you your",
    "俺たち": "we us our", "俺ら": "we us our", "僕ら": "we us our", "僕たち": "we us our", "私たち": "we us our",
    "我々": "we us our", "お前ら": "you guys", "お前たち": "you guys", "みんな": "everyone everybody all guys you",
    "皆": "everyone everybody all", "こいつ": "this he him guy one thing", "そいつ": "that he him guy one",
    "あいつ": "that he him she her guy them", "彼": "he him his boyfriend", "彼女": "she her girlfriend",
    "誰": "who someone anyone nobody somebody anybody", "誰か": "someone somebody anyone", "奴": "guy he him",
    "やつ": "guy he him one thing", "人": "person people man guy someone",
    # things, places, times
    "これ": "this it", "それ": "that it", "あれ": "that", "ここ": "here", "そこ": "there", "あそこ": "there",
    "どこ": "where anywhere", "何": "what anything something why", "なに": "what", "なん": "what",
    "何で": "why how", "なんで": "why how", "どう": "how", "どうして": "why how", "いつ": "when",
    "今": "now", "今日": "today", "明日": "tomorrow", "昨日": "yesterday", "毎日": "every daily day",
    "全部": "all everything whole", "全然": "at all never", "本当": "really true truth", "ちょっと": "bit little moment",
    "もう": "already anymore more now", "まだ": "still yet", "また": "again", "すぐ": "soon right immediately",
    "いつも": "always", "絶対": "definitely absolutely never", "一緒": "together", "ずっと": "always forever whole",
    "たくさん": "lot many much", "少し": "little bit few", "とても": "very", "すごく": "really very so",
    "やっぱり": "after all", "やっぱ": "after all", "多分": "probably maybe", "きっと": "surely must",
    "こう": "like this", "そう": "so that", "ああ": "like that", "いい": "good fine okay nice", "よく": "well often",
    "もっと": "more", "一番": "most best", "全員": "everyone all",
}

# endings and particles with a predictable English counterpart (token base or surface -> words)
FUNCTION = {
    "たい": "want wanna", "てえ": "want wanna", "ない": "not n't no never don't ain't", "ねえ": "not n't no ain't",
    "ぬ": "not n't", "ん": "", "ず": "without not", "なきゃ": "must have gotta need", "なけれ": "must have need",
    "べき": "should must", "ましょ": "let's let", "よう": "let's let", "う": "", "だろ": "probably right guess must",
    "でしょ": "probably right guess", "かな": "wonder maybe perhaps", "けど": "but though although",
    "けれど": "but though", "でも": "but even", "から": "because since so from", "ので": "because since so",
    "だけ": "only just", "しか": "only but", "も": "also too even either", "まで": "until till even", "より": "than",
    "ながら": "while", "たら": "if when", "ば": "if", "なら": "if", "ても": "even though", "のに": "even though although",
    "ため": "for sake so", "みたい": "like seems", "らしい": "seems apparently", "そう": "seems looks",
    "られる": "can could able", "れる": "can could able", "える": "can could able",
}
# JMdict glosses that are too generic to stand alone: covered by LEXICON instead
_LEXICAL_ONLY = set(LEXICON)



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


def is_name_suffix(w: nlp.Word) -> bool:
    """君 in デンジ君 is a title, not "you"."""
    return w.text in ("君", "くん", "ちゃん", "さん", "様", "さま") and bool(w.tokens) and w.tokens[0].pos2 == "接尾"


def _skeleton(romaji: str) -> str:
    """Consonant skeleton for comparing katakana loanwords with English (デビルハンター ~ devil hunter)."""
    r = romaji.lower()
    for a, b in (("ph", "f"), ("th", "s"), ("ck", "k"), ("qu", "kw"), ("x", "ks"), ("v", "b"), ("l", "r"), ("c", "k"),
                 ("f", "h"), ("ts", "t"), ("sh", "s"), ("ch", "t"), ("j", "z"), ("dz", "z")):
        r = r.replace(a, b)
    r = re.sub(r"[aeiouyw'\- ]", "", r)
    return re.sub(r"(.)\1+", r"\1", r)


def _loanword_span(word: str, tokens, used) -> list[tuple[int, int]]:
    """English run of 1-3 words that sounds like the katakana word."""
    sk = _skeleton(kana_to_romaji(word))
    if len(sk) < 2:
        return []
    best, best_r = None, 0.0
    for k in range(len(tokens)):
        for n in (1, 2, 3):
            run = tokens[k:k + n]
            if len(run) < n or any(j in used for j in range(k, k + n)) or                     run[0][2].lower() in STOP or run[-1][2].lower() in STOP:  # not "a devil hunter"
                continue
            r = SequenceMatcher(None, sk, _skeleton("".join(t[2] for t in run))).ratio()
            if r > best_r:
                best, best_r = (k, n), r
    if best is None or best_r < 0.78:
        return []
    k, n = best
    for j in range(k, k + n):
        used.add(j)
    return [(tokens[k][0], tokens[k + n - 1][1])]


def _lexicon_span(keys: list[str], table: dict[str, str], tokens, used) -> list[tuple[int, int]]:
    for key in keys:
        words = table.get(key)
        if not words:
            continue
        wanted = words.split()
        for k, (a, b, tok) in enumerate(tokens):
            low = tok.lower()
            if k not in used and (low in wanted or stem(low) in wanted or
                                  (low.endswith("n't") and "n't" in wanted)):
                used.add(k)
                return [(a, b)]
    return []


def _phrase_span(phrases: list[list[str]], tokens, used) -> list[tuple[int, int]]:
    """A multi-word gloss appearing in the English line (闇市 -> black market)."""
    stems = [stem(t[2]) for t in tokens]
    for ph in sorted(phrases, key=len, reverse=True):
        n = len(ph)
        for k in range(len(tokens) - n + 1):
            if stems[k:k + n] == ph and not any(j in used for j in range(k, k + n)):
                used.update(range(k, k + n))
                return [(tokens[k][0], tokens[k + n - 1][1])]
    return []


def align(words: list[nlp.Word], english: str, dictionary, reserved: dict[str, str] | None = None) -> list[Pair]:
    """Pairs of (Japanese word, English spans). `reserved` maps lemmas to fixed colours (Scene Gate).

    In order: the lexicon of pronouns/common words, multi-word dictionary glosses, single gloss words,
    katakana loanwords by sound, then grammar with a predictable English counterpart (たい = want)."""
    reserved = reserved or {}
    tokens = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"[A-Za-z][A-Za-z'\-]*", english)]
    used: set[int] = set()
    pairs = []
    color_i = 0
    for wi, w in enumerate(words):
        tok_keys = [t.base for t in w.tokens] + [t.surface for t in w.tokens] if w.tokens else [w.text]
        functional = [k for k in tok_keys if FUNCTION.get(k)]
        if not w.is_content and not functional:
            continue
        if w.pos in ("感動詞",) or is_name_suffix(w):
            continue
        spans: list[tuple[int, int]] = []
        if w.text in LEXICON or w.lemma in LEXICON:
            spans = _lexicon_span([w.text, w.lemma], LEXICON, tokens, used)
        suffix = bool(w.tokens) and w.tokens[0].pos2 == "接尾"  # 方 in 死に方 is "way of", not "person"
        if not spans and w.is_content and not suffix and w.lemma not in JP_SKIP and w.lemma not in _LEXICAL_ONLY                 and dictionary is not None:
            entries, _ = dictionary.for_word(w.text, w.reading, w.lemma, w.lemma_reading, w.pos, 2, len(w.tokens))
            gloss_words = set()
            phrases = []
            main = set()
            if entries and entries[0].senses:
                first = re.sub(r"\(.*?\)", "", entries[0].senses[0]["gloss"][0]).lower()
                main = {stem(x) for x in re.findall(r"[a-z][a-z'\-]*", first) if x not in STOP}
            for e in entries:
                for s in e.senses[:10]:
                    for g in s["gloss"][:10]:
                        g2 = re.sub(r"\(.*?\)", "", g).lower()
                        ws = [stem(x) for x in re.findall(r"[a-z][a-z'\-]*", g2) if x not in STOP]
                        gloss_words.update(x for x in ws if len(x) >= 3)
                        if len(ws) >= 2:
                            phrases.append(ws)
            spans = _phrase_span(phrases, tokens, used)
            for k, (a, b, tok) in enumerate(tokens):
                if spans:
                    break
                if k in used or tok.lower() in STOP:
                    continue
                st = stem(tok)
                if st in gloss_words and (st not in WEAK or st in main):
                    spans.append((a, b))
                    used.add(k)
        if not spans and re.fullmatch(r"[ァ-ヶー・]+", w.text):
            for k, (a, b, tok) in enumerate(tokens):
                if k not in used and tok[:1].isupper() and _sounds_like(w.text, tok):
                    spans.append((a, b))
                    used.add(k)
                    break
            if not spans:
                spans = _loanword_span(w.text, tokens, used)
        if not spans and functional:  # the ending/particle carries the meaning (あげてえ -> want)
            spans = _lexicon_span(functional, FUNCTION, tokens, used)
        if spans:
            color = reserved.get(w.lemma) or PAIR_COLORS[color_i % len(PAIR_COLORS)]
            if w.lemma not in reserved:
                color_i += 1
            pairs.append(Pair(wi, spans, color))
    return pairs
