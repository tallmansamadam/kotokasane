"""Machine translation used only to fill gaps where no human subtitle exists.

Backends, best first: Claude (sees surrounding lines, keeps each character's voice), DeepL, Google's
free endpoint (last resort: line-by-line, no context, flat register). "manual" hands the lines to a
Claude chat via handoff.py instead of calling any API. Timing is never touched: each translated cue
keeps the start/end of the cue it was translated from.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

from .config import Settings, cache_dir
from .subs import Cue

LANG_NAMES = {"ja": "Japanese", "en": "English", "zh": "Chinese", "ko": "Korean", "es": "Spanish",
              "fr": "French", "de": "German", "pt": "Portuguese", "it": "Italian", "ru": "Russian"}


class TranslationError(Exception):
    pass


class NeedsHandoff(Exception):
    """Raised by the manual backend: a job file was written for a Claude chat to translate."""

    def __init__(self, job_path: Path):
        super().__init__(f"waiting for manual translation: {job_path}")
        self.job_path = job_path


# ------------------------------------------------------------------------------------ cache


class _Cache:
    def __init__(self, path: Path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS t (k TEXT PRIMARY KEY, v TEXT)")

    @staticmethod
    def key(backend, src, dst, text):
        return hashlib.sha1(f"{backend}\0{src}\0{dst}\0{text}".encode()).hexdigest()

    def get(self, backend, src, dst, text):
        with self.lock:
            row = self.db.execute("SELECT v FROM t WHERE k=?", (self.key(backend, src, dst, text),)).fetchone()
        return row[0] if row else None

    def put(self, backend, src, dst, pairs):
        with self.lock:
            self.db.executemany("INSERT OR REPLACE INTO t VALUES (?,?)",
                                [(self.key(backend, src, dst, s), d) for s, d in pairs])
            self.db.commit()


_cache = None


def cache() -> _Cache:
    global _cache
    if _cache is None:
        _cache = _Cache(cache_dir() / "translations.db")
    return _cache


def flatten(text: str, lang: str) -> str:
    """Cue text as one line: Japanese lines join without a space."""
    return ("" if lang in ("ja", "zh") else " ").join(text.split("\n"))


# --------------------------------------------------------------------------------- backends


class ClaudeTranslator:
    name = "claude"
    batch = 40
    context_lines = 8

    def __init__(self, settings: Settings):
        self.api_key = settings["anthropic_api_key"] or ""
        self.model = settings["claude_model"] or "claude-opus-5-5"
        self.effort = settings["claude_effort"] or "medium"

    def available(self) -> bool:
        if self.api_key or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return True
        return (Path.home() / ".config" / "anthropic").exists()  # `ant auth login` profile

    def _client(self):
        import anthropic

        return anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()

    def system_prompt(self, src: str, dst: str) -> str:
        s, d = LANG_NAMES.get(src, src), LANG_NAMES.get(dst, dst)
        text = (
            f"You translate anime subtitles from {s} to {d} for someone studying Japanese, who will read "
            f"both languages side by side. Each line is one subtitle cue; translate every cue on its own, "
            f"never merge or split cues, and return exactly one translation per id.\n"
            f"Use the earlier lines given as context to resolve who is speaking, omitted subjects, "
            f"pronouns and sentences that continue across cues. Keep each character's register: "
            f"polite vs casual speech, rough or gendered speech, verbal tics.\n"
        )
        if dst == "ja":
            text += ("Write natural spoken Japanese the way a professional Japanese subtitle would read: "
                     "contractions and sentence-final particles where a speaker would use them, conventional "
                     "katakana for names, no romaji, no translator's notes. Prefer what a native would say "
                     "over a literal rendering of the English.\n")
        elif src == "ja":
            text += ("Stay close to the Japanese so the learner can map words across, but write English a "
                     "native speaker would accept. Keep honorifics like -san/-sama/-senpai when the original "
                     "uses them.\n")
        text += "Song lyrics and signs are translated plainly. Output only the JSON."
        return text

    def translate(self, texts: list[str], src: str, dst: str, context: list[str] | None = None) -> list[str | None]:
        import anthropic

        client = self._client()
        out: list[str | None] = [None] * len(texts)
        ctx = list(context or [])
        schema = {
            "type": "object",
            "properties": {"lines": {"type": "array", "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["id", "text"], "additionalProperties": False}}},
            "required": ["lines"], "additionalProperties": False,
        }
        for start in range(0, len(texts), self.batch):
            chunk = texts[start:start + self.batch]
            payload = {
                "context_before": ctx[-self.context_lines:],
                "lines": [{"id": i, "text": t} for i, t in enumerate(chunk)],
            }
            kwargs = dict(
                model=self.model, max_tokens=16000,
                system=self.system_prompt(src, dst),
                messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
            )
            try:
                try:
                    # Server-side fallback: if a safety classifier declines (violent anime dialogue can
                    # trip one), the API reruns the request on another model instead of failing.
                    resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                                       extra_body={"fallbacks": "default"}, **kwargs)
                except anthropic.BadRequestError:
                    resp = client.messages.create(**kwargs)
            except anthropic.APIError as e:
                raise TranslationError(f"Claude: {e}") from e
            if resp.stop_reason == "refusal":
                ctx.extend(chunk)
                continue
            text = next((b.text for b in resp.content if b.type == "text"), "")
            try:
                lines = json.loads(text)["lines"]
            except (ValueError, KeyError):
                lines = []
            for item in lines:
                i = item.get("id")
                if isinstance(i, int) and 0 <= i < len(chunk) and item.get("text", "").strip():
                    out[start + i] = item["text"].strip()
            ctx.extend(chunk)
        return out


class DeepLTranslator:
    name = "deepl"

    def __init__(self, settings: Settings):
        self.key = settings["deepl_api_key"] or ""

    def available(self) -> bool:
        return bool(self.key)

    def translate(self, texts, src, dst, context=None):
        import requests

        url = "https://api-free.deepl.com/v2/translate" if self.key.endswith(":fx") else \
            "https://api.deepl.com/v2/translate"
        out = []
        ctx = " ".join((context or [])[-8:])
        for start in range(0, len(texts), 50):
            chunk = texts[start:start + 50]
            body = {"text": chunk, "source_lang": src.upper(), "target_lang": dst.upper() if dst != "en" else "EN-US"}
            if ctx:
                body["context"] = ctx
            r = requests.post(url, json=body, headers={"Authorization": f"DeepL-Auth-Key {self.key}"}, timeout=60)
            if r.status_code != 200:
                raise TranslationError(f"DeepL HTTP {r.status_code}: {r.text[:200]}")
            out.extend(t["text"] for t in r.json()["translations"])
            ctx = " ".join(chunk[-8:])
        return out


class GoogleFreeTranslator:
    """translate.googleapis.com 'gtx' endpoint: free, no key, no context. Last resort."""

    name = "google"

    def __init__(self, settings: Settings | None = None):
        pass

    def available(self) -> bool:
        return True

    def _batch(self, texts: list[str], src: str, dst: str) -> list[str]:
        """One request, one result per text (the extension endpoint takes repeated q=)."""
        import time

        import requests

        headers = {"User-Agent": "Mozilla/5.0"}
        for attempt in range(3):
            r = requests.post("https://clients5.google.com/translate_a/t",
                              params={"client": "dict-chrome-ex", "sl": src, "tl": dst},
                              data=[("q", t) for t in texts], timeout=30, headers=headers)
            if r.status_code == 200:
                data = r.json()
                # a single q returns ["text"], several return a list of strings (or [text, lang] pairs)
                out = [d[0] if isinstance(d, list) else d for d in data]
                if len(out) == len(texts):
                    return out
                break
            if r.status_code == 429:
                time.sleep(2 + 4 * attempt)
                continue
            break
        # older endpoint, one text at a time
        out = []
        for t in texts:
            r = requests.get("https://translate.googleapis.com/translate_a/single",
                             params={"client": "gtx", "sl": src, "tl": dst, "dt": "t", "q": t},
                             timeout=30, headers=headers)
            if r.status_code != 200:
                raise TranslationError(f"Google HTTP {r.status_code}")
            out.append("".join(seg[0] for seg in r.json()[0] if seg and seg[0]))
        return out

    def translate(self, texts, src, dst, context=None):
        out: list[str | None] = []
        start = 0
        while start < len(texts):
            end, size = start, 0
            while end < len(texts) and end - start < 50 and size + len(texts[end]) < 4000:
                size += len(texts[end])
                end += 1
            end = max(end, start + 1)
            out.extend(g.strip() for g in self._batch([t.replace("\n", " ") for t in texts[start:end]], src, dst))
            start = end
        return out


BACKENDS = {"claude": ClaudeTranslator, "deepl": DeepLTranslator, "google": GoogleFreeTranslator}


def available_backends(settings: Settings) -> list:
    out = []
    for name in settings["translators"]:
        if name == "manual":
            out.append("manual")
            continue
        cls = BACKENDS.get(name)
        if cls:
            b = cls(settings)
            if b.available():
                out.append(b)
    return out


def translate_cues(cues: list[Cue], src: str, dst: str, settings: Settings, job_name: str = "",
                   context_cues: list[Cue] | None = None, log=print) -> tuple[list[Cue], str]:
    """Translate `cues` (keeping their timing). Returns (new cues, backend used).

    Raises NeedsHandoff when the chain reaches the manual backend with lines left to translate.
    """
    if not cues:
        return [], ""
    texts = [flatten(c.text, src) for c in cues]
    result: list[str | None] = [None] * len(texts)
    used = []
    for backend in available_backends(settings):
        todo = [i for i, r in enumerate(result) if r is None]
        if not todo:
            break
        if backend == "manual":
            from . import handoff

            raise NeedsHandoff(handoff.export_job([cues[i] for i in todo], src, dst, job_name or "subtitles"))
        name = backend.name
        c = cache()
        missing = []
        for i in todo:
            hit = c.get(name, src, dst, texts[i])
            if hit is not None:
                result[i] = hit
            else:
                missing.append(i)
        if not missing:
            used.append(name)
            continue
        try:
            ctx = [flatten(x.text, src) for x in (context_cues or [])]
            log(f"Translating {len(missing)} lines {src}->{dst} with {name}...")
            got = backend.translate([texts[i] for i in missing], src, dst, context=ctx)
        except Exception as e:  # network, quota, auth: try the next backend
            log(f"  {name} failed: {e}")
            continue
        pairs = []
        for i, g in zip(missing, got):
            if g:
                result[i] = g
                pairs.append((texts[i], g))
        c.put(name, src, dst, pairs)
        used.append(name)
    out = [replace(cue, text=r, mt=True) for cue, r in zip(cues, result) if r]
    if len(out) < len(cues):
        log(f"  {len(cues) - len(out)} lines could not be translated")
    return out, "+".join(used)
