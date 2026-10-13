"""Scene Gate: split an episode into scenes and pick the vocabulary to drill before each one."""

from __future__ import annotations

import random
import re
import subprocess
from dataclasses import dataclass, field

from . import media, nlp
from .study import IGNORED, KNOWN
from .subs import Cue, is_filler, strip_sdh

# Distinct on dark video and on the light drill panel; each drilled word keeps its colour on screen.
PALETTE = ["#ff6b6b", "#ffc93c", "#4cd27a", "#4da3ff", "#c77dff", "#ff8f3c", "#2ec4b6", "#ff5bb0"]


@dataclass
class Scene:
    index: int
    start: int  # ms; the scene plays from here
    end: int  # ms; the gate for the next scene sits here
    cues: list[Cue] = field(default_factory=list)


@dataclass
class VocabItem:
    lemma: str
    reading: str  # dictionary-form reading
    meaning: str
    pos: str
    surface: str  # form as it appears in the scene
    example: Cue  # first line of the scene that uses it
    color: str = ""
    count: int = 1
    entry_id: int = 0


def split_scenes(cues: list[Cue], duration_ms: int = 0, cuts: list[int] | None = None,
                 min_ms: int = 40_000, target_ms: int = 90_000, max_ms: int = 150_000) -> list[Scene]:
    """Cut between lines where the dialogue pauses; snap the cut to a shot change if one falls in the pause."""
    d = sorted((c for c in cues if c.kind == "dialogue"), key=lambda c: c.start)
    if not d:
        return [Scene(0, 0, duration_ms or 0, [])]
    bounds = []
    scene_start = 0
    for i in range(len(d) - 1):
        cur, nxt = d[i], d[i + 1]
        gap = nxt.start - cur.end
        length = cur.end - scene_start
        cut = (length >= min_ms and gap >= 3000) or (length >= target_ms and gap >= 1200) or \
              (length >= max_ms and gap >= 0)
        if not cut:
            continue
        t = cur.end + max(0, gap) // 2
        inside = [c for c in (cuts or []) if cur.end <= c <= nxt.start]
        if inside:
            t = min(inside, key=lambda c: abs(c - t))
        bounds.append(t)
        scene_start = t
    end = max(duration_ms, d[-1].end + 1000)
    edges = [0] + bounds + [end]
    scenes = []
    for k in range(len(edges) - 1):
        a, b = edges[k], edges[k + 1]
        scenes.append(Scene(k, a, b, [c for c in cues if a <= c.start < b]))
    # A tiny tail scene is merged into the previous one.
    if len(scenes) > 1 and scenes[-1].end - scenes[-1].start < min_ms // 2:
        last = scenes.pop()
        scenes[-1].end = last.end
        scenes[-1].cues += last.cues
    return scenes


def detect_cuts(video: str, threshold: float = 0.35) -> list[int]:
    """Shot changes (ms) via ffmpeg's scene score, on a downscaled stream. Takes a minute or so."""
    exe = media.ffmpeg_path()
    if not exe:
        return []
    r = subprocess.run([exe, "-hide_banner", "-i", str(video), "-an", "-sn",
                        "-vf", f"scale=160:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"],
                       capture_output=True, creationflags=media.NO_WINDOW)
    out = r.stderr.decode("utf-8", errors="replace")
    return [round(float(m) * 1000) for m in re.findall(r"pts_time:([\d.]+)", out)]


def vocab_for_scene(scene: Scene, dictionary, statuses: dict[str, str], n: int = 6,
                    already: set[str] | None = None, include_mt: bool = False) -> list[VocabItem]:
    """Words worth learning before this scene: unknown, in the dictionary, common ones first."""
    already = already or set()
    found: dict[str, VocabItem] = {}
    for cue in scene.cues:
        if cue.kind != "dialogue" or (cue.mt and not include_mt):
            continue
        # Words from the spoken line only, not from speaker labels or sound captions.
        spoken = strip_sdh(cue.text).replace("\n", " ")
        if not spoken or is_filler(spoken):
            continue
        for w in nlp.words(spoken, dictionary):
            if not w.drillable or w.lemma in already or statuses.get(w.lemma) in (KNOWN, IGNORED):
                continue
            if w.lemma in found:
                found[w.lemma].count += 1
                continue
            entry = dictionary.best(w.lemma, w.lemma_reading, w.pos) if dictionary else None
            if entry is None:
                continue
            if not nlp.KANJI.search(w.lemma) and entry.kanji and \
                    not any("uk" in sense.get("misc", []) for sense in entry.senses):
                # kana for a word normally written in kanji: usually a mis-split (あかへん -> あか "copper")
                continue
            pos = entry.senses[0]["pos"][0] if entry.senses and entry.senses[0]["pos"] else ""
            found[w.lemma] = VocabItem(w.lemma, entry.reading if w.lemma in entry.kanji or not entry.kanji
                                       else w.lemma_reading, entry.short(2), pos, w.text, cue, entry_id=entry.id)
            found[w.lemma]._rank = entry.rank  # type: ignore[attr-defined]
    ranked = sorted(found.values(), key=lambda v: (v._rank - 6 * (v.count - 1), v.example.start))  # type: ignore
    chosen = sorted(ranked[:n], key=lambda v: v.example.start)  # drill in story order
    for i, v in enumerate(chosen):
        v.color = PALETTE[i % len(PALETTE)]
    return chosen


@dataclass
class Question:
    item: VocabItem
    kind: str  # "meaning" (pick one of four) | "reading" (type it)
    options: list[str] = field(default_factory=list)
    answer: str = ""


def make_quiz(items: list[VocabItem], dictionary=None, rng: random.Random | None = None) -> list[Question]:
    """One question per word: meaning multiple-choice for most, typed reading for words with kanji."""
    rng = rng or random.Random()
    pool = [v.meaning for v in items]
    if dictionary is not None:
        pool += [e.short(2) for e in dictionary.random_common(30)]
    qs = []
    for i, v in enumerate(items):
        has_kanji = bool(nlp.KANJI.search(v.lemma))
        if has_kanji and i % 2 == 1:
            qs.append(Question(v, "reading", answer=v.reading))
        else:
            wrong = [m for m in dict.fromkeys(pool) if m != v.meaning]
            rng.shuffle(wrong)
            opts = wrong[:3] + [v.meaning]
            rng.shuffle(opts)
            qs.append(Question(v, "meaning", opts, v.meaning))
    return qs
