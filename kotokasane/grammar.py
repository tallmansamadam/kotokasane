"""Grammar notes for a Japanese line, and part-by-part breakdowns of conjugated words.

Rule based on the tokenizer's output (parts of speech, dictionary forms, conjugation forms), so it
works offline and instantly while you watch. It covers the grammar that fills everyday anime
dialogue: verb endings (te-forms, potential/passive/causative, volitional, imperative, conditionals),
sentence-final particles and their tone, explanatory の/んだ, casual contractions, and Kansai-ben.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import nlp
from .nlp import Token


@dataclass
class Point:
    key: str
    name: str  # "〜ている"
    meaning: str  # one-line gloss
    note: str  # explanation
    start: int  # char span in the line
    end: int
    level: str = ""  # N5..N1 / "casual" / "Kansai"

    @property
    def span_text(self) -> str:
        return ""


V = "動詞"
AUX = "助動詞"
PART = "助詞"


def _is(t: Token, pos=None, base=None, surface=None, pos2=None) -> bool:
    if pos and t.pos != pos:
        return False
    if pos2 and t.pos2 != pos2:
        return False
    if base and t.base not in (base if isinstance(base, (set, tuple, list)) else {base}):
        return False
    if surface and t.surface not in (surface if isinstance(surface, (set, tuple, list)) else {surface}):
        return False
    return True


def _span(toks: list[Token], i: int, j: int) -> tuple[int, int]:
    return toks[i].start, toks[j].start + len(toks[j].surface)


# --------------------------------------------------------------------------- endings table

# meaning of each attached ending, used for word breakdowns and as grammar points
ENDINGS = {
    ("せる", "させる"): ("causative", "make / let someone do it"),
    ("れる", "られる"): ("passive or potential", "be done to / can do (context decides)"),
    ("ない",): ("negative", "not"),
    ("ぬ", "ん"): ("negative (old/rough)", "not"),
    ("へん",): ("negative (Kansai)", "Kansai-ben for ない"),
    ("た", "だ"): ("past / completed", "did, has done"),
    ("ます",): ("polite", "polite verb ending"),
    ("たい",): ("want to", "I want to do"),
    ("たがる",): ("seems to want", "(someone else) wants to"),
    ("う", "よう"): ("volitional", "let's / I'll / I think I'll"),
    ("まい",): ("negative volition", "won't / probably not"),
    ("て", "で"): ("te-form", "and / then; links to the next verb"),
    ("いる", "てる"): ("ongoing / resulting state", "is doing / has done"),
    ("おく", "とく"): ("do in advance", "do now for later / leave as is"),
    ("しまう", "ちゃう", "じゃう"): ("completion / regret", "end up doing, do completely"),
    ("いく",): ("going on", "keep on / going forward"),
    ("くる",): ("coming", "start to / come to"),
    ("みる",): ("try", "try doing"),
    ("ある",): ("resulting state", "has been done (by someone)"),
    ("くれる",): ("favour received", "do for me"),
    ("もらう",): ("favour received", "get someone to do"),
    ("あげる", "やる"): ("favour given", "do for someone"),
    ("ば",): ("conditional", "if"),
    ("ちゃ", "じゃ"): ("contraction of ては/では", "if you... (often: mustn't)"),
    ("そう",): ("looks like", "seems / looks like it will"),
    ("らしい",): ("apparently", "seems / I hear"),
    ("だ", "です"): ("copula", "is"),
    ("や",): ("copula (Kansai)", "Kansai-ben for だ"),
}


def ending_gloss(t: Token) -> tuple[str, str] | None:
    for keys, val in ENDINGS.items():
        if t.base in keys or t.surface in keys:
            if t.pos in (AUX, V, PART) or t.pos2 in ("接尾", "非自立", "接続助詞"):
                return val
    return None


FORM_NOTES = {
    "連用形": "stem (continuative)", "連用タ接続": "stem (before た/て)", "未然形": "negative stem",
    "未然ウ接続": "volitional stem", "仮定形": "conditional form", "命令ｒｏ": "imperative", "命令ｅ": "imperative",
    "命令ｉ": "imperative", "命令ｙｏ": "imperative", "基本形": "dictionary form", "仮定縮約１": "contracted conditional",
    "仮定縮約２": "contracted conditional",
}


def breakdown(word: nlp.Word, dictionary=None) -> list[tuple[str, str]]:
    """[(piece, explanation)] for a clickable word: 食べさせられなかった -> 食べ + させ + られ + なかっ + た.
    With a dictionary, the parts of a compound get their own meanings (侵入 + 者)."""
    out = []
    for k, t in enumerate(word.tokens):
        if k == 0 or t.pos == "名詞":
            desc = f"{t.base} ({_pos_name(t)})"
            if dictionary is not None and len(word.tokens) > 1:
                e = dictionary.best(t.base, t.reading, t.pos)
                if e is not None:
                    desc += ": " + e.short(1).split(";")[0]
                elif t.pos == "動詞":  # potential verb (付き合える): explain through the verb it comes from
                    es, _ = dictionary.for_word(t.base, t.reading, t.base, "", t.pos, 1, 1)
                    if es:
                        meaning = es[0].short(1).split(";")[0]
                        desc += f": potential of {es[0].headword}, can {meaning[3:] if meaning.startswith('to ') else meaning}"
            if t.surface != t.base and t.form:
                desc += f", {FORM_NOTES.get(t.form, t.form)}"
            out.append((t.surface, desc))
            continue
        g = ending_gloss(t)
        if t.base == "た" and t.form == "仮定形":
            g = ("conditional たら", "if / when")
        if t.base == "ない" and t.form.startswith("仮定縮約"):
            g = ("contracted なければ", "if not → must (なきゃ)")
        out.append((t.surface, f"{g[0]}: {g[1]}" if g else f"{t.base} ({_pos_name(t)})"))
    return out


def _pos_name(t: Token) -> str:
    names = {"名詞": "noun", "動詞": "verb", "形容詞": "i-adjective", "副詞": "adverb", "助詞": "particle",
             "助動詞": "auxiliary", "連体詞": "pre-noun adjectival", "感動詞": "interjection", "接続詞": "conjunction",
             "形容動詞": "na-adjective", "接頭詞": "prefix", "記号": "symbol"}
    n = names.get(t.pos, t.pos)
    if t.pos == "名詞" and t.pos2 == "形容動詞語幹":
        n = "na-adjective"
    if t.pos == "名詞" and t.pos2 == "代名詞":
        n = "pronoun"
    if t.pos == "名詞" and t.pos2 == "固有名詞":
        n = "proper noun"
    return n


# --------------------------------------------------------------------------------- rules

FINAL_PARTICLES = {
    "よ": ("assertion", "tells the listener something new: 'I'm telling you'"),
    "ね": ("seeking agreement", "'right?', 'isn't it?' - shared feeling"),
    "よね": ("confirming", "'right?' - checking the listener agrees"),
    "か": ("question", "turns the sentence into a question (blunt in casual speech)"),
    "の": ("soft question / explanation", "gentle question when rising; soft explanation otherwise"),
    "ぞ": ("emphatic (rough, masculine)", "strong 'I'm telling you!' - warnings, resolve"),
    "ぜ": ("emphatic (rough, masculine)", "friendly-rough 'let's!', 'you bet'"),
    "さ": ("casual emphasis", "'you know', light and offhand"),
    "わ": ("emphasis (feminine in Tokyo; neutral in Kansai)", "soft assertion; in Kansai men use it too"),
    "な": ("musing / rough emphasis", "'huh', 'man...' - or rough emphasis between friends"),
    "かな": ("wondering", "'I wonder...'"),
    "っけ": ("trying to recall", "'was it...?'"),
    "で": ("emphatic (Kansai)", "Kansai-ben sentence ending, like よ"),
    "や": ("emphatic (Kansai)", "Kansai-ben sentence ending / copula"),
}

PARTICLES = {
    ("は", "係助詞"): ("topic", "'as for X': marks what the sentence is about (pronounced wa)"),
    ("が", "格助詞"): ("subject", "marks the subject, often new or emphasised; also the object of 好き/分かる/できる"),
    ("を", "格助詞"): ("object", "marks what the action is done to"),
    ("に", "格助詞"): ("target / time / place of being", "to, at, in; the person something is done to"),
    ("で", "格助詞"): ("place of action / means", "at (where it happens); by / with (how)"),
    ("へ", "格助詞"): ("direction", "toward (pronounced e)"),
    ("と", "格助詞"): ("with / quotation", "together with; or marks what is said or thought (と思う)"),
    ("から", "格助詞"): ("from", "starting point in space or time"),
    ("まで", "副助詞"): ("until / as far as", "end point in space or time"),
    ("より", "格助詞"): ("than / from", "comparison: X より Y = Y more than X"),
    ("も", "係助詞"): ("also / even", "replaces は/が/を: 'too', 'even'"),
    ("の", "連体化"): ("possessive / linking", "'s, of: links two nouns"),
    ("や", "並立助詞"): ("and (among others)", "lists examples, not everything"),
    ("しか", "係助詞"): ("only (with a negative)", "しか〜ない: nothing but"),
    ("だけ", "副助詞"): ("only / just", "limits to this"),
    ("さえ", "副助詞"): ("even", "even X"),
    ("ばかり", "副助詞"): ("nothing but / just", "only that, or 'just did'"),
}

KANSAI = [
    (r"(や|やで|やな|やろ|やん)(?=[ 、。！？…]|$)", "や (Kansai copula)", "Kansai-ben for だ: 'is'"),
    (r"やない", "やない", "Kansai-ben for じゃない: 'isn't'"),
    (r"[ぁ-ん]へん", "〜へん", "Kansai-ben negative, like 〜ない (効かへん = 効かない)"),
    (r"あかん", "あかん", "Kansai-ben: 'no good', 'mustn't' (= だめ)"),
    (r"ほんま", "ほんま", "Kansai-ben for 本当: 'really'"),
    (r"しとる|とる(?=[ 、。！？…]|$)|しとっ|とった", "〜とる", "Kansai/western contraction of 〜ている"),
    (r"(?<![ぁ-ん])おる|おった|おらん", "おる", "居る: 'to be (animate)'; Kansai-ben for いる, can sound rough"),
    (r"ねん", "ねん", "Kansai-ben sentence ending, like のだ/んだ"),
    (r"せや", "せや", "Kansai-ben for そうだ: 'that's right'"),
    (r"わい(?=[はがもの])", "わい", "Kansai-ben rough 'I' (masculine)"),
    (r"しといたる|といたる|てやる|たる(?=[ 、。！？…]|$)", "〜たる", "Kansai-ben for 〜てやる: 'I'll do (for you)'"),
    (r"ちゃう(?=[ 、。！？…]|$|か)", "ちゃう", "Kansai-ben for 違う: 'no, wrong' (also a contraction of てしまう)"),
]


def analyze(line: str) -> list[Point]:
    """Grammar points in one line, in reading order."""
    text = line.replace("\n", " ")
    toks = nlp.tokenize(text)
    pts: list[Point] = []

    def add(key, name, meaning, note, i, j, level=""):
        a, b = _span(toks, i, j)
        if not any(p.key == key and p.start == a for p in pts):
            pts.append(Point(key, name, meaning, note, a, b, level))

    n = len(toks)
    for i, t in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < n else None
        nxt2 = toks[i + 2] if i + 2 < n else None
        # te-form constructions
        if _is(t, PART, surface={"て", "で"}, pos2="接続助詞") and nxt is not None:
            pairs = {
                "いる": ("〜ている", "is doing / has done (state)", "ongoing action, habit, or a state that resulted", "N5"),
                "しまう": ("〜てしまう", "end up doing / do completely", "completion, often with regret or surprise", "N4"),
                "おく": ("〜ておく", "do in advance", "do something now so it's ready / leave it so", "N4"),
                "みる": ("〜てみる", "try doing", "do it to see what happens", "N4"),
                "くれる": ("〜てくれる", "do (for me)", "someone does a favour for the speaker's side", "N4"),
                "もらう": ("〜てもらう", "get someone to do", "receive a favour; with causative (〜させてもらう): 'be allowed to'", "N4"),
                "あげる": ("〜てあげる", "do for someone", "give a favour", "N4"),
                "やる": ("〜てやる", "do (for/to) someone", "give a favour downward, or 'I'll show you!' (threat)", "N3"),
                "いく": ("〜ていく", "go on doing", "action continues away from now/here", "N4"),
                "くる": ("〜てくる", "come to / start to", "action comes toward now/here", "N4"),
                "ある": ("〜てある", "has been done", "result of someone's deliberate action", "N4"),
                "ほしい": ("〜てほしい", "want someone to", "wanting another person to do it", "N4"),
            }
            if nxt.base in pairs:
                k = pairs[nxt.base]
                add("te-" + nxt.base, *k[:3], i - 1 if i else i, i + 1, k[3])
            elif _is(nxt, PART, surface="も"):
                if nxt2 is not None and nxt2.base in ("いい", "よい", "かまう"):
                    add("temo-ii", "〜てもいい", "it's OK to / may", "permission", i, i + 2, "N4")
                else:
                    add("temo", "〜ても", "even if / even though", "concession", i, i + 1, "N4")
            elif _is(nxt, PART, surface="は") and nxt2 is not None and nxt2.base in ("いける", "だめ", "ならない"):
                add("tewa-ikenai", "〜てはいけない", "must not", "prohibition", i, i + 2, "N4")
        if t.base in ("てる",) and t.pos == V:
            add("te-iru", "〜てる (〜ている)", "is doing / has done", "casual contraction of 〜ている", i, i, "casual")
        if t.base in ("ちゃう", "じゃう") and t.pos == V and t.pos2 == "非自立":
            add("te-shimau", "〜ちゃう (〜てしまう)", "end up doing / do completely", "casual contraction of 〜てしまう", i, i, "casual")
        if t.base == "とく" and t.pos == V:
            add("te-oku", "〜とく (〜ておく)", "do in advance", "casual contraction of 〜ておく", i, i, "casual")
        # auxiliaries
        if _is(t, V, base={"せる", "させる"}, pos2="接尾"):
            if nxt is not None and nxt.base in ("られる", "れる"):
                add("caus-pass", "〜させられる", "be made to do", "causative-passive: forced to do it", i, i + 1, "N3")
            else:
                add("causative", "〜せる/〜させる", "make / let someone do", "causative", i, i, "N4")
        if _is(t, V, base={"れる", "られる"}, pos2="接尾") and not (i and toks[i - 1].base in ("せる", "させる")):
            add("passive", "〜れる/〜られる", "passive or potential", "'is done to' or 'can do'; context decides", i, i, "N4")
        if t.pos == V and t.ctype.startswith("一段") and t.surface.endswith("れる") and t.base.endswith("える") is False \
                and t.base.endswith("れる") and len(t.base) >= 3 and t.base not in ("くれる", "入れる", "忘れる", "疲れる"):
            pass  # godan potential (読める) is lexicalised by the tokenizer; nothing reliable to add
        if _is(t, AUX, base="たい"):
            add("tai", "〜たい", "want to", "speaker's own wish (for others: 〜たがる)", i, i, "N5")
        if _is(t, AUX, base={"う", "よう"}) and i and toks[i - 1].form.startswith("未然ウ"):
            add("volitional", "〜う/〜よう", "let's / I'll", "volitional: invitation or decision", i - 1, i, "N4")
        if _is(t, AUX, base="ましょ") or (t.base == "ます" and t.form.startswith("未然ウ")):
            add("mashou", "〜ましょう", "let's (polite)", "polite volitional", i, min(n - 1, i + 1), "N5")
        if t.pos == V and t.form.startswith("命令"):
            add("imperative", "imperative (命令形)", "do it! (command)", "blunt command; common in rough male speech and urgent moments", i, i, "N3")
        if _is(t, PART, surface="な", pos2="終助詞") and i and toks[i - 1].pos == V and toks[i - 1].form == "基本形":
            add("na-prohib", "〜な (prohibitive)", "don't!", "dictionary form + な: blunt prohibition", i - 1, i, "N3")
        if _is(t, AUX, base="ない") and t.form.startswith("仮定縮約"):
            add("nakya", "〜なきゃ", "have to / must", "contraction of 〜なければ(ならない)", max(0, i - 1), i, "casual")
        elif _is(t, AUX, base="ない") and nxt is not None and nxt.surface == "と" and i + 2 >= n:
            add("naito", "〜ないと", "have to (lit. 'if not...')", "short for 〜ないといけない", i, i + 1, "casual")
        if _is(t, PART, surface="ば", pos2="接続助詞"):
            add("ba", "〜ば", "if", "conditional: if (this) then (that)", max(0, i - 1), i, "N4")
        if _is(t, AUX, base="た") and t.form == "仮定形":
            add("tara", "〜たら", "if / when", "conditional: once X happens / if X", max(0, i - 1), i, "N4")
        if t.base == "なら" or (t.surface == "なら" and t.pos == AUX):
            add("nara", "〜なら", "if (it's the case that)", "conditional based on a premise", i, i, "N4")
        if _is(t, PART, surface={"から", "ので"}, pos2="接続助詞"):
            add("because", f"〜{t.surface}", "because / so", "reason (ので is softer and more objective)", i, i, "N5")
        if _is(t, PART, surface={"けど", "けれど", "けれども", "が"}, pos2="接続助詞"):
            add("but", f"〜{t.surface}", "but / although", "contrast; at the end of a sentence it softens or trails off", i, i, "N5")
        if _is(t, PART, surface="のに", pos2="接続助詞"):
            add("noni", "〜のに", "even though", "contrary to expectation, often with frustration", i, i, "N4")
        if _is(t, PART, surface="し", pos2="接続助詞"):
            add("shi", "〜し", "and also (giving reasons)", "lists reasons", i, i, "N4")
        if t.surface == "かも" or (t.base == "しれる" and i and toks[i - 1].surface == "かも"):
            add("kamo", "〜かもしれない", "might / maybe", "possibility (casual: かも)", i, min(n - 1, i + 2), "N4")
        if t.base in ("だろう", "でしょう") or (t.surface in ("だろ", "でしょ") and t.pos == AUX):
            add("darou", "〜だろう/でしょう", "probably / right?", "conjecture, or seeking agreement", i, i, "N4")
        if t.surface == "はず" and t.pos == "名詞":
            add("hazu", "〜はず", "should be / expected to", "strong expectation based on reasoning", i, i, "N4")
        if t.surface == "つもり" and t.pos == "名詞":
            add("tsumori", "〜つもり", "intend to", "plan or intention", i, i, "N4")
        if t.surface in ("みたい",) or t.base == "ようだ" or (t.surface == "よう" and t.pos2 == "非自立"):
            add("mitai", "〜みたい/〜ようだ", "seems like / like", "appearance or comparison", i, i, "N4")
        if t.base == "らしい" and t.pos == AUX:
            add("rashii", "〜らしい", "apparently / I hear", "hearsay or typical of", i, i, "N4")
        if t.surface == "そう" and t.pos2 in ("特殊", "接尾", "形容動詞語幹") and i and toks[i - 1].form in ("連用形", "未然形", "基本形", "ガル接続"):
            add("sou", "〜そう", "looks like / I hear", "after a stem: looks like; after a plain form: I hear", i, i, "N4")
        if t.surface == "こと" and nxt is not None and nxt.surface == "が" and nxt2 is not None and nxt2.base == "できる":
            add("dekiru", "〜ことができる", "can / be able to", "ability or possibility", i, i + 2, "N4")
        if t.surface in ("って", "て") and t.pos == PART and t.pos2 in ("格助詞", "副助詞") and not (i and toks[i - 1].pos == V):
            add("tte", "〜って", "quoting / topic ('they say', 'about')", "casual と/という/は", i, i, "casual")
        if t.surface in ("ん", "の") and nxt is not None and nxt.base in ("だ", "です") and t.pos in ("名詞", PART):
            add("noda", "〜んだ/〜のだ", "explanation / emphasis", "explains, asks for or insists on a reason", i, i + 1, "N4")
        if t.surface == "じゃ" and nxt is not None and nxt.base == "ない":
            add("janai", "〜じゃない", "isn't / isn't it?", "negative of だ; with rising tone: 'isn't it?'", i, i + 1, "N5")

        # verbs the dictionary stores already fused with a te-form helper: やってくる, 持っていく
        if t.pos == V:
            for helper, label, meaning in (("くる", "〜てくる", "come to / start to; action toward here"),
                                           ("いく", "〜ていく", "go on doing; action away from here"),
                                           ("しまう", "〜てしまう", "end up doing / do completely")):
                if len(t.base) > 3 and t.base[-3:] in ("て" + helper, "で" + helper):
                    add("te-" + helper, label, meaning, f"{t.base} contains the te-form + {helper} pattern",
                        i, i, "N4")

    # Kansai-ben first, so its particles (やない's や) aren't explained as standard ones
    for pat, name, note in KANSAI:
        for m in re.finditer(pat, text):
            if not any(p.key == "ks-" + name and p.start == m.start() for p in pts):
                pts.append(Point("ks-" + name, name, "Kansai-ben", note, m.start(), m.end(), "Kansai"))

    # case particles: the first of each kind in the line
    seen_particles = set()
    for i, t in enumerate(toks):
        if t.pos != PART:
            continue
        key = (t.surface, t.pos2)
        note = PARTICLES.get(key)
        if note and t.surface not in seen_particles and not any(p.start <= t.start < p.end for p in pts):
            seen_particles.add(t.surface)
            add("pt-" + t.surface, f"{t.surface} (particle)", *note, i, i, "particle")

    # sentence-final particles: look at the end of each sentence
    for i, t in enumerate(toks):
        if t.pos != PART or t.pos2 not in ("終助詞", "副助詞／並立助詞／終助詞", "接続助詞"):
            continue
        after = toks[i + 1] if i + 1 < n else None
        at_end = after is None or after.pos == "記号" or after.surface in (" ", "　")
        combo = t.surface + (after.surface if after is not None and after.pos == PART else "")
        covered = any(p.start <= t.start < p.end and p.key in ("na-prohib",) or
                      (p.key.startswith("fp-") and len(p.key) > 4 and p.start <= t.start < p.end) for p in pts)
        if combo in FINAL_PARTICLES and after is not None and after.pos == PART:
            g = FINAL_PARTICLES[combo]
            add("fp-" + combo, f"〜{combo} (sentence-final)", *g, i, i + 1, "N5")
        elif at_end and not covered and t.surface in FINAL_PARTICLES and t.pos2 != "接続助詞":
            g = FINAL_PARTICLES[t.surface]
            add("fp-" + t.surface, f"〜{t.surface} (sentence-final)", *g, i, i, "N5")


    pts.sort(key=lambda p: (p.start, -p.end))
    return pts


def explain_with_claude(line: str, native: str, settings) -> str:
    """Optional deeper explanation of one line from Claude (needs an API key). Cached."""
    import hashlib
    import sqlite3

    from .config import cache_dir
    from .translate import ClaudeTranslator

    db = sqlite3.connect(cache_dir() / "explain.db")
    db.execute("CREATE TABLE IF NOT EXISTS e (k TEXT PRIMARY KEY, v TEXT)")
    key = hashlib.sha1(f"{line}\0{native}".encode()).hexdigest()
    row = db.execute("SELECT v FROM e WHERE k=?", (key,)).fetchone()
    if row:
        return row[0]
    ct = ClaudeTranslator(settings)
    if not ct.available():
        raise RuntimeError("Claude isn't set up (add an Anthropic API key in Settings)")
    client = ct._client()
    resp = client.messages.create(
        model=ct.model, max_tokens=2000, output_config={"effort": "low"},
        system=("You are a Japanese teacher. The student is watching anime and reading this subtitle line. "
                "Break the line down for them: each word or chunk with its reading and role, the grammar points "
                "(name them, say what they do here), the tone/register (casual, rough, polite, dialect), and how the "
                "English subtitle maps onto it. Be concise; plain text, short bullet points."),
        messages=[{"role": "user", "content": f"Japanese: {line}\nEnglish subtitle: {native or '(none)'}"}])
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    db.execute("INSERT OR REPLACE INTO e VALUES (?,?)", (key, text))
    db.commit()
    return text


# ------------------------------------------------------------------- forms in more detail

# How each ending is built, what it adds, and the tone it carries (keyed like ENDINGS' first field).
FORM_DETAILS = {
    "causative": "Built on the negative stem: 食べ→食べさせる, 書か→書かせる, する→させる. 'Make' or 'let' someone do it; "
                 "with ください/もらう/くれる it asks for permission: 行かせてください = please let me go.",
    "passive or potential": "Negative stem + れる/られる. Passive (被害 'suffering' passive: 雨に降られた = I got rained on), "
                            "potential (食べられる = can eat; casual speech often drops ら: 食べれる), or polite-honorific "
                            "(先生が来られた). Context decides.",
    "negative": "Negative stem + ない: 行か+ない, 食べ+ない. Casual. Polite equivalent: 〜ません. Past: 〜なかった.",
    "negative (old/rough)": "ん/ぬ instead of ない: 知らん, 分からん. Older, rural, gruff or dialect-sounding; also in set "
                            "phrases (すまん, 構わん).",
    "negative (Kansai)": "Kansai-ben negative: 行かへん, 知らへん = 行かない, 知らない. Friendly, regional.",
    "past / completed": "た/だ after the た-stem: 書い+た, 読ん+だ. Finished action, or a realisation (あった！ = there it is!).",
    "polite": "Stem + ます (〜ません, 〜ました, 〜ましょう). Standard polite speech to strangers, superiors, customers.",
    "want to": "Stem + たい: 行きたい = I want to go. Conjugates like an い-adjective (行きたくない). About yourself or questions "
               "to the listener; for others use 〜たがる.",
    "seems to want": "Stem + たがる: 行きたがる = (they) want to go, judging by their behaviour.",
    "volitional": "Let's / I'll: 行こう, 食べよう. Polite: 〜ましょう. 〜ようと思う = I'm thinking of doing. Casual among friends.",
    "negative volition": "Stem + まい: 行くまい = I will not go / probably won't. Literary, formal or old-fashioned.",
    "te-form": "Links actions (起きて、食べて), makes requests (見て = look), and joins helper verbs (〜ている, 〜てしまう, 〜てくれる).",
    "ongoing / resulting state": "て + いる: doing now (食べている) or a lasting result (結婚している = is married). Casual: "
                                 "〜てる (食べてる).",
    "do in advance": "て + おく: do it now for later (買っておく). Casual: 〜とく (買っとく).",
    "completion / regret": "て + しまう: finish completely, or 'oops, ended up doing'. Casual: 〜ちゃう/〜じゃう (食べちゃった).",
    "going on": "て + いく: a change continuing from now on (増えていく), or 'go and do'.",
    "coming": "て + くる: a change up to now (寒くなってきた), or 'go, do, and come back'.",
    "try": "て + みる: try doing and see (食べてみる).",
    "resulting state": "て + ある: has been done (by someone, on purpose): 書いてある = it's written (there).",
    "favour received": "て + くれる/もらう: someone does it for me / I get someone to do it. Shows gratitude or a request.",
    "favour given": "て + あげる/やる: do something for someone. やる is blunt (to inferiors, pets, plants).",
    "conditional": "Conditional ば form: 行けば = if (I) go; 〜なければ = if not → must (〜なきゃ casual).",
    "contraction of ては/では": "ちゃ/じゃ = ては/では: 見ちゃだめ = you mustn't look. Casual speech.",
    "looks like": "Stem + そう: looks like / about to (雨が降りそう). After a plain sentence (降るそう) it means 'I hear'.",
    "apparently": "らしい: apparently / seems (from evidence or hearsay); after a noun: typical of (男らしい).",
    "copula": "だ (casual) / です (polite) = is. Dropping it is common in casual speech, especially for women and in questions.",
    "copula (Kansai)": "Kansai-ben や = だ: そうや = そうだ. Friendly, regional.",
}

# JMdict usage tags -> what they tell you about who says it and when
MISC_REGISTER = {
    "hon": ("honorific", "sonkeigo: raises the person you talk about", "honorific"),
    "hum": ("humble", "kenjōgo: lowers yourself / your side", "humble"),
    "pol": ("polite", "teineigo", "polite"),
    "form": ("formal", "formal or literary", "formal"),
    "col": ("colloquial", "everyday spoken Japanese", "casual"),
    "fam": ("familiar", "between friends and family", "casual"),
    "sl": ("slang", "slang", "slang"),
    "net-sl": ("internet slang", "internet slang", "slang"),
    "vulg": ("vulgar", "crude or offensive", "rough"),
    "derog": ("derogatory", "insulting", "rough"),
    "male": ("masculine", "mostly used by men", "neutral"),
    "fem": ("feminine", "mostly used by women", "neutral"),
    "chn": ("children's language", "baby talk / to children", "casual"),
    "joc": ("jocular", "joking, humorous", "casual"),
    "arch": ("archaic", "old-fashioned; in period dramas", "formal"),
    "obs": ("obsolete", "no longer used", "formal"),
    "dated": ("dated", "sounds old-fashioned", "formal"),
    "rare": ("rare", "rarely used", "neutral"),
    "poet": ("poetic", "poetic", "formal"),
    "ksb": ("Kansai", "Kansai-ben", "dialect"),
    "on-mim": ("onomatopoeia", "sound or manner word (擬音語・擬態語)", "neutral"),
    "id": ("idiom", "idiomatic expression", "neutral"),
    "yoji": ("4-kanji idiom", "yojijukugo", "neutral"),
    "uk": ("usually kana", "usually written in kana", "neutral"),
}

# endings that colour the tone of a word (surface, or base when surface is None)
_TONE = [
    (lambda t: t.surface in ("ねえ", "ねぇ", "ねー") and t.base in ("ない",), ("rough casual", "ない→ねえ: blunt, masculine, gruff", "rough")),
    (lambda t: t.surface in ("ちゃう", "じゃう", "ちゃっ", "じゃっ", "ちゃ", "じゃ", "とく", "てる", "とい"), ("casual", "contracted form used in relaxed speech", "casual")),
    (lambda t: t.base in ("ます",) or t.surface in ("です", "でし"), ("polite", "です/ます: polite speech", "polite")),
    (lambda t: t.surface in ("っす", "す") and t.pos == "助動詞", ("casual-polite", "っす: polite-ish, used by juniors/athletes", "casual")),
    (lambda t: t.surface in ("へん", "ひん", "や", "はる", "おる"), ("Kansai", "Kansai-ben ending", "dialect")),
    (lambda t: t.surface in ("ん",) and t.base in ("ぬ", "ん"), ("rough/old", "ん for ない: gruff or old-fashioned", "rough")),
    (lambda t: t.base in ("なさる", "いらっしゃる", "おっしゃる", "くださる", "召し上がる"), ("honorific", "sonkeigo verb", "honorific")),
    (lambda t: t.base in ("いたす", "申す", "参る", "伺う", "存じる", "おる") and t.pos == "動詞", ("humble", "kenjōgo verb", "humble")),
]


def register(word: nlp.Word, entries) -> list[tuple[str, str, str]]:
    """How common the word is and its tone: [(label, explanation, kind)] with kind in common/polite/honorific/
    humble/formal/casual/slang/rough/dialect/neutral."""
    out: list[tuple[str, str, str]] = []
    e0 = entries[0] if entries else None
    if e0 is not None:
        r = e0.rank
        out.append(("very common", "among the most frequent words", "common") if r <= 12 else
                   ("common", "a common word", "common") if r <= 24 else
                   ("less common", "seen less often", "neutral") if r <= 48 else
                   ("uncommon", "not in the common-word lists", "neutral"))
        seen = set()
        for s in e0.senses[:2]:
            for m in s.get("misc", []):
                if m in MISC_REGISTER and m not in seen and m != "uk":
                    seen.add(m)
                    out.append(MISC_REGISTER[m])
    for t in word.tokens[1:] if word.tokens else []:
        for test, badge in _TONE:
            if test(t) and badge not in out:
                out.append(badge)
    head = word.tokens[0] if word.tokens else None
    if head is not None:
        for test, badge in _TONE[-2:]:  # honorific / humble verbs themselves
            if test(head) and badge not in out:
                out.append(badge)
    labels, unique = set(), []
    for b in out:
        if b[0] not in labels:
            labels.add(b[0])
            unique.append(b)
    return unique


def form_details(word: nlp.Word) -> list[tuple[str, str, str]]:
    """For each ending in a conjugated word: (piece, short meaning, full explanation)."""
    out = []
    for k, t in enumerate(word.tokens):
        if k == 0:
            continue
        g = ending_gloss(t)
        if g:
            out.append((t.surface, f"{g[0]}: {g[1]}", FORM_DETAILS.get(g[0], "")))
    return out
