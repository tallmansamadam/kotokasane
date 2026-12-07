"""Gather -> choose -> synchronise -> fill gaps -> write. Used by the CLI, GUI, server and player."""

from __future__ import annotations

import re

import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import dual, handoff, media, subs, timing
from .config import Settings, cache_dir
from .providers import Candidate, Query, anilist_lookup, build_providers
from .subs import Cue, Track
from .translate import NeedsHandoff, translate_cues


@dataclass
class BuildResult:
    video: str = ""
    tracks: dict[str, Track] = field(default_factory=dict)  # lang -> track
    log: list[str] = field(default_factory=list)
    sync: dict[str, str] = field(default_factory=dict)  # lang -> description
    output: str = ""  # dual .ass path
    pending: list[str] = field(default_factory=list)  # handoff jobs waiting for a Claude chat
    candidates: list[Candidate] = field(default_factory=list)
    query: Query | None = None

    def to_json(self) -> dict:
        return {"video": self.video, "output": self.output, "log": self.log, "sync": self.sync,
                "pending": self.pending, "tracks": {k: v.to_json() for k, v in self.tracks.items()}}

    @classmethod
    def from_json(cls, d: dict) -> "BuildResult":
        r = cls(d.get("video", ""), {k: Track.from_json(v) for k, v in d.get("tracks", {}).items()},
                d.get("log", []), d.get("sync", {}), d.get("output", ""), d.get("pending", []))
        return r


def video_key(path: str) -> str:
    """Identifies a video by name, size and date, so it is still recognised after moving folders."""
    p = Path(path)
    try:
        st = p.stat()
        sig = f"{p.name}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        sig = str(p)
    return hashlib.sha1(sig.encode("utf-8", "surrogatepass")).hexdigest()[:16]


# Bump when the rules for choosing/syncing subtitles change, so older builds are redone, not replayed.
# Named so a cached build says which rules made it. Order matters: older names are rebuilt.
BUILD_RULES = ["v1-original", "v2-speech-checked"]  # v2: reject tracks that don't follow the target-language speech
BUILD_VERSION = BUILD_RULES[-1]


def _adopt_old_cache(video: str):
    """Up to 0.3.5 the key included the folder. An old entry belongs to this file if its recorded path plus
    this file's size and date give that entry's key; copy it (and its speech/scene data) to the new key."""
    p, new = Path(video), video_key(video)
    try:
        st = p.stat()
        entries = list((cache_dir() / "tracks").glob("*.json"))
    except OSError:
        return
    for f in entries:
        try:
            data = json.loads(f.read_text("utf-8"))
            was = Path(data["video"])
        except (OSError, ValueError, KeyError):
            continue
        sig = f"{was.resolve()}|{st.st_size}|{int(st.st_mtime)}"
        if was.name != p.name or hashlib.sha1(sig.encode("utf-8", "surrogatepass")).hexdigest()[:16] != f.stem:
            continue
        data["video"] = str(p)
        if data.get("output") and (p.parent / Path(data["output"]).name).exists():
            data["output"] = str(p.parent / Path(data["output"]).name)
        for other in ("speech", "cuts", "asr"):
            for g in (cache_dir() / other).glob(f"{f.stem}.*"):
                shutil.copy2(g, g.with_name(new + g.name[len(f.stem):]))
        (f.parent / f"{new}.json").write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        return


def cached(video: str) -> BuildResult | None:
    f = cache_dir() / "tracks" / f"{video_key(video)}.json"
    if not f.exists():
        _adopt_old_cache(video)
    if f.exists():
        try:
            data = json.loads(f.read_text("utf-8"))
            if data.get("build_version", BUILD_RULES[0]) != BUILD_VERSION:
                return None  # made under older rules: rebuild
            return BuildResult.from_json(data)
        except (OSError, ValueError, TypeError):
            return None
    return None


def save_cache(result: BuildResult):
    d = cache_dir() / "tracks"
    d.mkdir(exist_ok=True)
    data = result.to_json()
    data["build_version"] = BUILD_VERSION
    (d / f"{video_key(result.video)}.json").write_text(json.dumps(data, ensure_ascii=False), "utf-8")


class Builder:
    def __init__(self, settings: Settings | None = None, log=None, online: bool = True, out_dir: str | None = None):
        self.settings = settings or Settings()
        self.online = online
        self.out_dir = out_dir
        self.progress = None  # callable(fraction) for long steps (transcription)
        self._log_cb = log
        self.result = BuildResult()
        self._speech: np.ndarray | None = None
        self._speech_done = False

    def log(self, msg: str):
        self.result.log.append(msg)
        if self._log_cb:
            self._log_cb(msg)

    # ----------------------------------------------------------------------------- gather

    def gather(self, q: Query, extra_files: dict[str, str] | None = None) -> list[Candidate]:
        cands: list[Candidate] = []
        for lang, path in (extra_files or {}).items():
            try:
                t = subs.load(path, source=f"file: {Path(path).name}")
            except (OSError, ValueError) as e:
                self.log(f"Could not read {path}: {e}")
                continue
            t.lang = lang or t.lang
            cands.append(Candidate("file", t.lang, Path(path).name, path, q.episode, 5.0, track=t))
        if self.online and q.title:
            q.anilist_id, q.aliases = anilist_lookup(q.title)
            if q.aliases:
                self.log(f"Title: {q.title} (also: {', '.join(q.aliases[:3])})")
        for p in build_providers(self.settings, online=self.online):
            if p.name not in ("local", "embedded") and all(
                    any(c.lang == lang for c in cands) for lang in q.langs):
                break  # everything found locally, don't hit the network
            try:
                found = p.search(q)
            except Exception as e:
                self.log(f"{p.name}: search failed ({e})")
                continue
            if found:
                self.log(f"{p.name}: {len(found)} candidate(s) " +
                         ", ".join(sorted({c.lang or '?' for c in found})))
            cands.extend(found)
        self.result.candidates = cands
        return cands

    # --------------------------------------------------------------------------- reference

    def speech(self) -> np.ndarray | None:
        """Speech probability per 10 ms of the target-language audio track: Silero (neural, robust to
        rain/music/effects) when faster-whisper is installed, else the energy-based detector."""
        if self._speech_done:
            return self._speech
        self._speech_done = True
        video = self.result.video
        if not video or not media.ffmpeg_path():
            return None
        key = video_key(video)
        for kind in ("neural", "energy"):
            f = cache_dir() / "speech" / f"{key}.{kind}.npy"
            if f.exists():
                self._speech, self._speech_kind = np.load(f), kind
                return self._speech
        streams, _ = media.probe(video)
        audio = media.pick_audio(streams, self.settings["target_lang"])
        self.log(f"Analysing speech in audio track {audio.type_index if audio else 0}"
                 f"{' (' + audio.lang + ')' if audio and audio.lang else ''}...")
        sig, kind = None, "energy"
        try:
            from .asr import _decode_16k

            sig = timing.neural_speech_signal(_decode_16k(video, audio))
            kind = "neural"
        except Exception:
            sig = None
        if sig is None:
            loaded = media.load_audio(video, audio)
            if loaded is None:
                self.log("  could not decode audio")
                return None
            sig, kind = timing.speech_signal(*loaded), "energy"
        self._speech, self._speech_kind = sig, kind
        f = cache_dir() / "speech" / f"{key}.{kind}.npy"
        f.parent.mkdir(exist_ok=True)
        np.save(f, sig)
        return sig

    def speech_onsets(self, sp: np.ndarray) -> np.ndarray:
        lag = timing.NEURAL_ONSET_LAG_MS if getattr(self, "_speech_kind", "energy") == "neural" else timing.ONSET_LAG_MS
        return timing.speech_onsets(sp, lag_ms=lag)

    def reference_for(self, track: Track, trusted: list[Track]) -> tuple[np.ndarray | None, str, np.ndarray | None, int]:
        """(signal, description, onset times, lead ms) to align `track` against.

        A subtitle track that came with the video gives the most robust coarse alignment (music
        doesn't confuse it), but its own timing is often sloppy (fansubs commonly show lines ~0.4 s
        early), so exact placement uses speech onsets from the audio whenever we have them."""
        mode = self.settings["sync"]
        if mode == "none":
            return None, "", None, 0
        sp = self.speech() if mode in ("auto", "audio") else None
        audio_onsets = self.speech_onsets(sp) if sp is not None and len(sp) else None
        if mode in ("auto", "reference"):
            for t in trusted:
                if t is not track and t.dialogue():
                    d = t.dialogue()
                    length = max(c.end for c in t.cues) // timing.RES + 1
                    if audio_onsets is not None:
                        return timing.activity(d, length), f"{t.source} + audio", audio_onsets, 100
                    starts = np.array(sorted(c.start for c in d), dtype=np.int64)
                    return timing.activity(d, length), t.source, starts, 0
            if mode == "reference":
                return None, "", None, 0
        if audio_onsets is None:
            return None, "", None, 0
        return sp, "audio", audio_onsets, 100

    MIN_FIT = 0.35  # downloaded files after syncing: good ones measure 0.42-0.78, wrong files ~0.1
    MIN_FIT_OWN = 0.2  # tracks inside the video, as timed (signs/songs dilute it): good ones 0.38+, wrong ~0
    MIN_LINES_PER_MIN = 2.0  # a whole episode/film of dialogue, not a song or a signs-only track

    def unusable(self, track: Track, score: float | None = None) -> str:
        """Why `track` can't be the subtitles for this video's target-language audio ("" if it can)."""
        if re.search(r"(?i)\bforced\b|signs?\s*(&|/|and)?\s*songs?\b|\bsigns only\b", track.source):
            return "forced/signs-only track"
        d = track.dialogue()
        sp = self.speech()
        if sp is not None and len(sp):
            minutes = len(sp) * timing.RES / 60000
            if minutes > 3 and len(d) < self.MIN_LINES_PER_MIN * minutes:
                return f"only {len(d)} dialogue lines for {minutes:.0f} min of video"
            if self.settings["sync"] in ("auto", "audio"):
                fit, need = (score, self.MIN_FIT) if score is not None else (timing.fit(d, sp), self.MIN_FIT_OWN)
                if fit < need:
                    return f"doesn't follow the {self.settings['target_lang']} speech (fit {fit:.2f} < {need})"
        return ""

    def tidy_trusted(self, track: Track) -> Track:
        """Nudge a track that shipped with the video onto the speech if it is consistently early/late."""
        if self.settings["sync"] not in ("auto", "audio"):
            return track
        sp = self.speech()
        if sp is None or not len(sp):
            return track
        delta = timing.refine_starts(track.dialogue(), self.speech_onsets(sp), 100)
        if delta is None or abs(delta) < 60 or abs(delta) > 1000:
            return track
        self.log(f"[{track.lang}] {track.source} is consistently {abs(delta)} ms "
                 f"{'early' if delta > 0 else 'late'}: corrected against the audio")
        self.result.sync[track.lang] = f"from video, {delta:+d} ms to match speech"
        return Track(subs.shift(track.cues, delta), track.lang, track.source, track.fmt)

    # ------------------------------------------------------------------------------- build

    def build(self, video: str = "", query: Query | None = None, extra_files: dict[str, str] | None = None,
              write: bool = True, given_tracks: list[Track] | None = None) -> BuildResult:
        """`given_tracks`: tracks known to match the playback timing (e.g. a streaming site's own
        subtitles captured by the browser extension); they are used as-is and as the sync reference."""
        s = self.settings
        tl, nl = s["target_lang"], s["native_lang"]
        r = self.result
        r.video = video
        if video and not os.path.exists(video):
            raise FileNotFoundError(f"video not found: {video!r}")
        q = query or (Query.from_video(video, (tl, nl)) if video else Query(langs=(tl, nl)))
        r.query = q
        self.log(f"Looking for {tl}+{nl} subtitles for: {q.title or '?'}"
                 f"{f' episode {q.episode:g}' if q.episode is not None else ''}")
        for t in given_tracks or []:
            t.lang = t.lang or subs.detect_lang(c.text for c in t.cues)
        cands = [Candidate("page", t.lang, t.source or "page", "", q.episode, 6.0, track=t, timing_trusted=True)
                 for t in (given_tracks or []) if t.cues]
        cands += self.gather(q, extra_files)
        trusted = [c.track for c in cands if c.track is not None and c.timing_trusted]
        trusted = [t for t in trusted if not self.unusable(t)]  # a forced/dub-timed track is no reference

        for lang in (tl, nl):
            if lang == tl and s["asr"] == "always" and video:
                t = self.transcribe(video, tl)
                if t:
                    r.tracks[lang] = t
                    continue
            chosen = self.choose(lang, cands, trusted)
            if chosen:
                r.tracks[lang] = chosen
        if tl not in r.tracks and s["asr"] == "fallback" and video:
            t = self.transcribe(video, tl)
            if t:
                r.tracks[tl] = t

        synced = self.cross_sync(tl, nl)
        self.fill_missing(tl, nl, cands, video)
        if s["fill_gaps"] and synced:
            self.fill_gaps(tl, nl, video)
        elif s["fill_gaps"] and tl in r.tracks and nl in r.tracks:
            self.log("Skipping gap filling: the two tracks could not be synced to each other")

        if write and (tl in r.tracks or nl in r.tracks):
            self.write_outputs(video)
        if video:
            save_cache(r)
        return r

    def choose(self, lang: str, cands: list[Candidate], trusted: list[Track]) -> Track | None:
        mine = [c for c in cands if c.lang == lang or (c.lang == "" and c.provider not in ("embedded",))]
        mine.sort(key=lambda c: -c.score)
        # 1) Tracks that came with this exact video: the fullest one that actually follows the speech.
        own = [c for c in mine if c.timing_trusted and c.track and c.track.lang == lang and c.track.dialogue()]
        own.sort(key=lambda c: -len(c.track.dialogue()))
        for c in own:
            why = self.unusable(c.track)
            if why:
                self.log(f"[{lang}] skipping {c.track.source}: {why}")
                continue
            self.log(f"[{lang}] using {c.track.source} (timing from the video itself)")
            self.result.sync[lang] = "from video"
            return self.tidy_trusted(c.track)
        # 2) Everything else: fetch a few, sync each, keep the best fitting one.
        best: tuple[float, Track, timing.SyncResult] | None = None
        tried = 0
        for c in mine:
            if tried >= 4 or (best and best[0] > 0.6 and tried >= 2):
                break
            tracks = [c.track] if c.track else []
            if not tracks:
                prov = next((p for p in build_providers(self.settings) if p.name == c.provider), None)
                if prov is None:
                    continue
                try:
                    tracks = prov.fetch(c, self.result.query.episode if self.result.query else None)
                except Exception as e:
                    self.log(f"[{lang}] {c.label()}: download failed ({e})")
                    continue
            tried += 1
            for t in tracks:
                if t.lang and t.lang != lang or not t.dialogue():
                    continue
                ref, ref_name, onsets, lead = self.reference_for(t, trusted)
                if ref is None:
                    if self.result.video and self.settings["sync"] != "none":
                        # there is a video but nothing to check against: never show unverified subtitles
                        self.log(f"[{lang}]   rejected {t.source}: can't check it against the video's audio")
                        continue
                    if best is None:
                        best = (0.0, t, timing.SyncResult(method="none"))
                    continue
                cues, res = timing.align(t.cues, ref, piecewise=self.settings["piecewise_sync"],
                                         onsets=onsets, lead_ms=lead)
                res.method += f" vs {ref_name}"
                self.log(f"[{lang}] {t.source}: {res.describe()}")
                why = self.unusable(Track(cues, lang, t.source, t.fmt), res.score)
                if why:
                    self.log(f"[{lang}]   rejected: {why}")
                    continue
                if best is None or res.score > best[0]:
                    best = (res.score, Track(cues, lang, t.source, t.fmt), res)
        if best is None:
            return None
        score, track, res = best
        self.result.sync[lang] = res.describe() if res.method != "none" else "not synced (no reference)"

        self.log(f"[{lang}] chose {track.source}")
        return track

    def transcribe(self, video: str, lang: str) -> Track | None:
        from . import asr

        if not asr.available():
            self.log("Speech recognition not installed (pip install faster-whisper)")
            return None
        f = cache_dir() / "asr" / f"{video_key(video)}.{lang}.{self.settings['asr_model']}.json"
        if f.exists():
            try:
                t = Track.from_json(json.loads(f.read_text("utf-8")))
                self.log(f"[{lang}] using cached transcription ({len(t.cues)} lines)")
                self.result.sync[lang] = "transcribed from audio"
                return t
            except (OSError, ValueError, TypeError):
                pass
        try:
            t = asr.transcribe(video, self.settings["asr_model"], self.settings["asr_device"], lang, log=self.log,
                               progress=self.progress)
        except Exception as e:
            self.log(f"[{lang}] transcription failed: {e}")
            return None
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps(t.to_json(), ensure_ascii=False), "utf-8")
        self.result.sync[lang] = "transcribed from audio"
        return t

    def cross_sync(self, tl: str, nl: str) -> bool:
        """With no video reference, line the two languages up against each other. Returns whether
        both tracks now share a timeline (needed before comparing them line by line)."""
        r = self.result
        a, b = r.tracks.get(tl), r.tracks.get(nl)
        if not a or not b:
            return True
        unsynced = [lang for lang in (tl, nl) if r.sync.get(lang, "").startswith("not synced")]
        if not unsynced:
            return True
        if len(unsynced) == 1:
            ref_t, mov_lang = (b, tl) if unsynced[0] == tl else (a, nl)
        else:
            ref_t, mov_lang = a, nl  # keep the Japanese timing, move the English onto it
        mov = r.tracks[mov_lang]
        d = ref_t.dialogue()
        if not d or not mov.dialogue():
            return False
        ref = timing.activity(d, max(c.end for c in d) // timing.RES + 1)
        cues, res = timing.align(mov.cues, ref, onsets=np.array(sorted(c.start for c in d)), lead_ms=0,
                                 piecewise=self.settings["piecewise_sync"])
        self.log(f"[{mov_lang}] synced to the {ref_t.lang} track: {res.describe()}")
        if res.score < 0.3:
            return False
        mov.cues = cues
        r.sync[mov_lang] = f"matched to {ref_t.lang} track: {res.describe()}"
        return True

    # ----------------------------------------------------------------------------- filling

    def _translate(self, cues, src, dst, job, context=None) -> list[Cue] | None:
        done = handoff.completed(job, src, dst)
        if done:
            out, problems = handoff.import_job(done)
            for p in problems:
                self.log(f"  handoff import: {p}")
            self.log(f"Imported {len(out)} manually translated lines from {done.name}")
            return out
        try:
            out, used = translate_cues(cues, src, dst, self.settings, job_name=job, context_cues=context,
                                       log=self.log)
            return out
        except NeedsHandoff as h:
            self.result.pending.append(str(h.job_path))
            self.log(f"Waiting for a manual translation: give {h.job_path} to Claude and save the answer as "
                     f"{handoff.job_paths(job, src, dst)[1].name}")
            return None

    def fill_missing(self, tl: str, nl: str, cands: list[Candidate], video: str):
        r = self.result
        stem = Path(video).stem if video else "subtitles"
        for missing, other in ((tl, nl), (nl, tl)):
            if missing in r.tracks:
                continue
            src_track = r.tracks.get(other)
            if src_track is None:  # neither language: translate whatever else exists (zh, es, ...)
                others = [c for c in cands if c.track and c.track.lang not in (tl, nl) and c.track.dialogue()]
                others.sort(key=lambda c: (not c.timing_trusted, -c.score))
                if not others:
                    continue
                src_track = others[0].track
            src = src_track.lang or other
            self.log(f"[{missing}] no subtitles found: translating from {src} ({src_track.source})")
            cues = [c for c in src_track.cues if c.kind != "sign"]
            out = self._translate(cues, src, missing, f"{stem}")
            if out:
                r.tracks[missing] = Track(out, missing, f"machine translation from {src}", "mt")
                r.sync[missing] = f"copied from {src} track"

    def fill_gaps(self, tl: str, nl: str, video: str):
        """Lines one language has and the other lacks (often signs, songs, or skipped lines)."""
        r = self.result
        a, b = r.tracks.get(tl), r.tracks.get(nl)
        if not a or not b:
            return
        stem = Path(video).stem if video else "subtitles"
        for have, lack in ((a, b), (b, a)):
            if lack.source.startswith("machine translation"):
                continue
            gaps = []
            for c in have.dialogue():
                if c.mt or subs.is_filler(c.text):
                    continue
                covered = sum(subs.overlap(c, d) for d in lack.cues if d.end > c.start and d.start < c.end)
                if covered < 0.3 * c.duration and c.duration > 300:
                    gaps.append(c)
            if not gaps:
                continue
            self.log(f"[{lack.lang}] {len(gaps)} line(s) only exist in {have.lang}: filling them in")
            out = self._translate(gaps, have.lang, lack.lang, f"{stem}_gaps")
            if out:
                lack.cues = sorted(lack.cues + out, key=lambda c: (c.start, c.end))

    # ------------------------------------------------------------------------------ output

    def write_outputs(self, video: str, out_dir: str | None = None):
        s, r = self.settings, self.result
        out_dir = out_dir or self.out_dir
        tl, nl = s["target_lang"], s["native_lang"]
        text = dual.write_ass(r.tracks.get(tl), r.tracks.get(nl), s)
        if video:
            folder = Path(out_dir) if out_dir else Path(video).parent
            out = folder / f"{Path(video).stem}.{tl}-{nl}.ass"
        else:
            out = cache_dir() / f"subtitles.{tl}-{nl}.ass"
        try:
            out.write_text(text, "utf-8-sig")
        except OSError:
            out = cache_dir() / f"{video_key(video)}.{tl}-{nl}.ass"
            out.write_text(text, "utf-8-sig")
        r.output = str(out)
        self.log(f"Wrote {out}")
        if s["write_singles"] and video:
            for lang, t in r.tracks.items():
                p = Path(video).with_name(f"{Path(video).stem}.{lang}.srt")
                p.write_text(subs.write_srt(dual.filter_cues(t, s)), "utf-8")


def build(video: str, settings: Settings | None = None, force: bool = False, log=None, **kw) -> BuildResult:
    if not force:
        hit = cached(video)
        if hit and hit.output and os.path.exists(hit.output) and not hit.pending:
            if log:
                log(f"Using cached result: {hit.output}")
            return hit
    return Builder(settings, log=log, online=kw.pop("online", True), out_dir=kw.pop("out_dir", None)).build(video, **kw)
