"""Match Japanese words to their English by meaning, with a word-alignment model (awesome-align: multilingual
BERT fine-tuned on parallel text, Japanese-English included). It catches what a dictionary can't: 公安 =
Bureau, 兄貴 = boss, 腹が立つ = pissed.

The dictionary matcher (align.py) steers the model, and links to filler words are dropped. The model runs in
its own low-priority process: loading it would otherwise stall the interface and the video. Results are kept
in cache/aligned.db, so a line is only ever worked out once.

Install: python -m kotokasane align-model   (1.1 GB download, 300 MB kept)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

from . import align, media, nlp
from .config import cache_dir, data_dir

REPO, REVISION = "aneuraz/awesome-align-with-co", "777756717e"
VERSION = "v1"  # part of the cache key: bump when the rules below change
LAYERS = 8  # alignments are read from this layer, the rest of the model isn't needed
THRESHOLD = 0.3
DICT_BONUS = 25.0  # added to the model's similarity where the dictionary also sees a match


def model_dir() -> Path:
    return data_dir() / "align-model"


def installed() -> bool:
    return (model_dir() / "model.safetensors").exists()


def download(progress=print) -> Path:
    """Fetch the model, keep the layers that are used (half precision) and drop the original file."""
    import torch
    from huggingface_hub import HfApi, hf_hub_download
    from safetensors.torch import save_file

    sha = HfApi().model_info(REPO).sha
    if not sha.startswith(REVISION):
        sha = next(c.commit_id for c in HfApi().list_repo_commits(REPO) if c.commit_id.startswith(REVISION))
    d = model_dir()
    tmp = d / "download"
    d.mkdir(exist_ok=True)
    progress("Downloading the word-alignment model (1.1 GB)...")
    files = {n: hf_hub_download(REPO, n, revision=sha, local_dir=tmp) for n in ("pytorch_model.bin", "config.json", "vocab.txt")}
    weights = torch.load(files["pytorch_model.bin"], map_location="cpu", weights_only=True)  # data only, no code
    keep = {}
    for k, v in weights.items():
        m = re.match(r"bert\.(embeddings\..+|encoder\.layer\.(\d+)\..+)", k)
        if m and (m.group(2) is None or int(m.group(2)) < LAYERS) and v.is_floating_point():
            keep[m.group(1)] = v.half().contiguous()
    shutil.copy(files["config.json"], d / "config.json")
    shutil.copy(files["vocab.txt"], d / "vocab.txt")
    save_file(keep, d / "model.part")
    (d / "model.part").replace(d / "model.safetensors")
    del weights
    shutil.rmtree(tmp, ignore_errors=True)
    progress(f"Installed in {d}")
    return d


# --------------------------------------------------------------------------- choosing links

_AUX = {"will", "would", "shall", "can", "could", "may", "might", "am", "been", "being", "had", "there", "if", "than",
        "then", "too", "let", "us", "him", "here", "hey", "oh", "ah", "uh", "um", "just", "any", "some", "well"}
_FILLER_JP = {"ん", "の", "っ", "よう", "こと", "わけ", "はず"}
_NEGATIVE = {"ない", "ねえ", "ぬ", "ん", "まい", "ず", "へん"}


_VOWEL_WORDS = set(align.LEXICON) | {"いえ", "うえ", "あお", "いう"}  # real words made only of vowels


def _skip(w: nlp.Word) -> bool:
    """Bare grammar, titles after names, stray kana and groans (ううっ): nothing to colour."""
    if w.text in _FILLER_JP or align.is_name_suffix(w) or not re.search(r"\w", w.text) or re.fullmatch(r"[ぁ-ヿ]", w.text):
        return True
    return w.text not in _VOWEL_WORDS and bool(re.fullmatch(r"[あいうえおぁぃぅぇぉっアイウエオァィゥェォッーん]+", w.text))


def _base(token: str) -> str:
    return re.split(r"['’]", token.lower())[0]


def _expected(w: nlp.Word) -> set[str]:
    """English function words this Japanese word may legitimately match (俺 = I, から = because)."""
    keys = [w.text, w.lemma] + [x for t in w.tokens for x in (t.base, t.surface)]
    return {e for k in keys for e in (align.LEXICON.get(k, "") + " " + align.FUNCTION.get(k, "")).split()}


def select(words: list[nlp.Word], tokens: list[tuple[int, int, str]], scores: dict[tuple[int, int], float]) -> list[align.Pair]:
    """Keep meaningful links out of {(japanese word, english token): probability}."""
    links: dict[int, list[int]] = {}
    for (i, j), _ in sorted(scores.items()):
        w, tok = words[i], tokens[j][2]
        if _skip(w):
            continue
        base = _base(tok)
        negated = re.search(r"n['’]t$", tok.lower())
        expected = _expected(w)
        fits = base in expected or align.stem(tok) in expected
        if negated:
            ok = any(t.base in _NEGATIVE or t.surface in _NEGATIVE for t in w.tokens)
        elif base in align.STOP or base in _AUX or len(base) < 2:
            ok = fits
        else:
            ok = w.is_content or fits
        if ok:
            links.setdefault(i, []).append(j)
    # each English word belongs to its best Japanese word; a neighbour that only had the same one shares
    # its colour (腹が立って = pissed)
    owner = {}
    for i, js in links.items():
        for j in js:
            if j not in owner or scores[i, j] > scores[owner[j], j]:
                owner[j] = i
    group, pairs, color = {}, [], 0
    for i in sorted(links):
        if any(owner[j] == i for j in links[i]):
            group[i] = align.PAIR_COLORS[color % len(align.PAIR_COLORS)]
            color += 1
    for i in sorted(links):
        mine = [j for j in links[i] if owner[j] == i]
        if not mine:
            j = max(links[i], key=lambda j: scores[i, j])
            if abs(owner[j] - i) > 2 or not words[i].is_content:
                continue
            group[i], mine = group[owner[j]], [j]
        spans = []
        for j in mine:
            a, b, _ = tokens[j]
            if spans and a - spans[-1][1] <= 1:
                spans[-1] = (spans[-1][0], b)
            else:
                spans.append((a, b))
        pairs.append(align.Pair(i, spans, group[i]))
    return pairs


class Model:
    """The network itself; lives in the worker process."""

    def __init__(self):
        import torch
        from safetensors.torch import load_file
        from tokenizers import BertWordPieceTokenizer
        from transformers import BertConfig, BertModel

        torch.set_num_threads(2)  # leave the CPU to the video
        d = model_dir()
        cfg = BertConfig(**{k: v for k, v in json.loads((d / "config.json").read_text("utf-8")).items()
                            if k in ("vocab_size", "hidden_size", "num_attention_heads", "intermediate_size", "hidden_act",
                                     "max_position_embeddings", "type_vocab_size", "layer_norm_eps")},
                         num_hidden_layers=LAYERS)
        self.net = BertModel(cfg, add_pooling_layer=False).eval()
        missing, _ = self.net.load_state_dict({k: v.float() for k, v in load_file(d / "model.safetensors").items()}, strict=False)
        self.tok = BertWordPieceTokenizer(str(d / "vocab.txt"), lowercase=False, strip_accents=False)
        if missing or self.tok.get_vocab_size() != cfg.vocab_size:  # either one gives confident nonsense
            raise RuntimeError(f"alignment model is damaged (missing {missing[:3]}, vocabulary {self.tok.get_vocab_size()})")
        self.torch = torch

    def _encode(self, pieces: list[str]):
        ids, owner = [], []
        for i, piece in enumerate(pieces):
            x = self.tok.encode(piece, add_special_tokens=False).ids or [self.tok.token_to_id("[UNK]")]
            ids += x
            owner += [i] * len(x)
        x = self.torch.tensor([[self.tok.token_to_id("[CLS]")] + ids[:300] + [self.tok.token_to_id("[SEP]")]])
        with self.torch.no_grad():
            return self.net(x).last_hidden_state[0, 1:-1], owner[:300]

    def align(self, words: list[nlp.Word], english: str, dictionary) -> list[align.Pair]:
        tokens = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"\w[\w'’\-]*|[^\w\s]", english)]
        if not words or not any(re.match(r"\w", t[2]) for t in tokens):
            return []
        hj, oj = self._encode([w.text for w in words])
        he, oe = self._encode([t[2] for t in tokens])
        sim = hj @ he.T
        known = align.align(words, english, dictionary)
        for p in known:
            for a, b in p.en_spans:
                rows = [r for r, i in enumerate(oj) if i == p.jp_index]
                cols = [c for c, j in enumerate(oe) if tokens[j][0] < b and a < tokens[j][1]]
                if rows and cols:
                    sim[self.torch.tensor(rows)[:, None], self.torch.tensor(cols)] += DICT_BONUS
        both = self.torch.minimum(sim.softmax(1), sim.softmax(0))
        scores: dict[tuple[int, int], float] = {}
        for r, c in (both > THRESHOLD).nonzero().tolist():
            key = oj[r], oe[c]
            if re.match(r"\w", tokens[oe[c]][2]):
                scores[key] = max(scores.get(key, 0.0), float(both[r, c]))
        for p in known:  # extra English only counts next to the dictionary's match (ストレス = stress, not wilt)
            x, y = p.en_spans[0]
            js = [j for i, j in scores if i == p.jp_index]
            if any(tokens[j][0] < y and x < tokens[j][1] for j in js):
                for j in js:
                    if tokens[j][1] < x - 1 or tokens[j][0] > y + 1:
                        del scores[p.jp_index, j]
        pairs = select(words, tokens, scores)
        # words the model left out but the dictionary knows, if their English is still free
        linked, taken = {p.jp_index for p in pairs}, [s for p in pairs for s in p.en_spans]
        for p in known:
            if p.jp_index not in linked and not any(a < y and x < b for a, b in p.en_spans for x, y in taken):
                pairs.append(align.Pair(p.jp_index, p.en_spans, align.PAIR_COLORS[len(pairs) % len(align.PAIR_COLORS)]))
                taken += p.en_spans
        return pairs


def worker():
    """Read {"jp": [lines], "en": text} per line on stdin, answer with the pairs on stdout."""
    from . import dictionary as dictmod

    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(ctypes.windll.kernel32.GetCurrentProcess()), 0x4000)  # below normal
    out = sys.stdout
    sys.stdout = sys.stderr  # nothing but answers may reach the pipe
    model, d = Model(), dictmod.shared()
    for line in sys.stdin:
        q = json.loads(line)
        try:
            words = [w for ln in q["jp"] for w in nlp.words(ln, d)]
            pairs = [[p.jp_index, p.en_spans, p.color] for p in model.align(words, q["en"], d)]
        except Exception as e:
            print(f"{type(e).__name__}: {e}", file=sys.stderr)
            pairs = None
        out.write(json.dumps(pairs) + "\n")
        out.flush()


# ---------------------------------------------------------------------------- used by the app


class Aligner:
    """Answers from the cache at once; anything new is queued for the worker and `ready` is called when done."""

    def __init__(self, ready=lambda: None, command: list[str] | None = None):
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
            exe = exe.with_name("python.exe")
        self.command = command or [str(exe), "-m", "kotokasane", "align-worker"]
        self.ready = ready
        self.db = sqlite3.connect(cache_dir() / "aligned.db", check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS a (k TEXT PRIMARY KEY, pairs TEXT)")
        self.memory: dict[str, list[align.Pair] | None] = {}
        self.urgent: list[str] = []  # on screen now
        self.later: list[str] = []  # the rest of the episode
        self.cond = threading.Condition()
        self.failed = False
        self.proc = None
        self.thread = None

    @staticmethod
    def key(jp: list[str], en: str) -> str:
        return json.dumps({"jp": jp, "en": en, "v": VERSION}, ensure_ascii=False)

    def get(self, jp: list[str], en: str) -> list[align.Pair] | None:
        """Pairs for a line, or None while they aren't known (use the dictionary meanwhile)."""
        k = self.key(jp, en)
        with self.cond:
            if k in self.memory:
                return self.memory[k]
            found = self._stored(k)
            if found is None and not self.failed and k not in self.urgent:
                self.urgent.append(k)
                self._wake()
            return found

    def gave_up(self, jp: list[str], en: str) -> bool:
        k = self.key(jp, en)
        return k in self.memory and self.memory[k] is None

    def prepare(self, lines: list[tuple[list[str], str]]):
        """Work through an episode in the background, replacing whatever was queued before."""
        with self.cond:
            self.later = [self.key(jp, en) for jp, en in lines]
            if self.later and not self.failed:
                self._wake()

    def close(self):
        with self.cond:
            self.failed = True
            self.cond.notify()
        if self.proc is not None:
            self.proc.kill()

    def _stored(self, k: str):
        row = self.db.execute("SELECT pairs FROM a WHERE k=?", (k,)).fetchone()
        if row is None:
            return None
        self.memory[k] = [align.Pair(i, [tuple(s) for s in spans], c) for i, spans, c in json.loads(row[0])]
        return self.memory[k]

    def _wake(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        self.cond.notify()

    def _run(self):
        try:
            while True:
                with self.cond:
                    if not self.failed and not self.urgent and not self.later:
                        self.cond.wait(timeout=120)
                    if self.failed:
                        return
                    idle = not self.urgent and not self.later
                if idle:  # free the model's memory; it starts again when needed
                    if self.proc is not None:
                        self.proc.kill()
                        self.proc = None
                    continue
                with self.cond:
                    if not self.urgent and not self.later:
                        continue
                    seen = bool(self.urgent)
                    k = self.urgent[0] if seen else self.later.pop(0)
                    if k in self.memory or self._stored(k) is not None:
                        if seen:
                            self.urgent.remove(k)
                        continue
                if self.proc is None:
                    self.proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                 stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                                 creationflags=media.NO_WINDOW, env={**os.environ, "PYTHONUTF8": "1"})
                self.proc.stdin.write(k + "\n")
                self.proc.stdin.flush()
                answer = self.proc.stdout.readline()
                if not answer:
                    raise OSError("alignment worker stopped")
                with self.cond:
                    if json.loads(answer) is None:
                        self.memory[k] = None  # couldn't be aligned: stay with the dictionary
                    else:
                        self.db.execute("INSERT OR REPLACE INTO a VALUES (?,?)", (k, answer))
                        self.db.commit()
                        self._stored(k)
                    if k in self.urgent:
                        self.urgent.remove(k)
                        seen = True
                if seen:
                    self.ready()
        except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error):
            self.failed = True  # dictionary matching carries on


def episode_lines(tl: list, nl: list, start_ms: int = 0) -> list[tuple[list[str], str]]:
    """Every Japanese/English combination an episode will show on screen, from `start_ms` on, then the rest."""
    def showing(cues, t):
        return [c for c in cues if c.start <= t < c.end and c.kind != "sign"]

    tl, nl = sorted(tl, key=lambda c: c.start), sorted(nl, key=lambda c: c.start)
    out, seen = [], set()
    lo = [0, 0]
    for t in sorted({c.start for c in tl + nl} | {c.end for c in tl + nl}):
        near = []
        for n, cues in enumerate((tl, nl)):  # cues last at most 15 s: look only at the ones around t
            while lo[n] < len(cues) and cues[lo[n]].start < t - 20_000:
                lo[n] += 1
            k = lo[n]
            while k < len(cues) and cues[k].start <= t:
                k += 1
            near.append(showing(cues[lo[n]:k], t))
        jp = [line for c in near[0] for line in c.text.split("\n")]
        en = " ".join(c.text.replace("\n", " ") for c in near[1])
        if jp and en and (tuple(jp), en) not in seen:
            seen.add((tuple(jp), en))
            out.append((t, (jp, en)))
    return [x for t, x in out if t >= start_ms - 5000] + [x for t, x in out if t < start_ms - 5000]


_shared: Aligner | None = None


def shared() -> Aligner | None:
    """The app-wide aligner, or None when the model isn't installed."""
    global _shared
    if _shared is None and installed():
        _shared = Aligner()
    return _shared
