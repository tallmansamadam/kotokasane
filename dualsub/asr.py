"""Build a Japanese subtitle track straight from the Japanese audio (speech recognition).

Whisper (via faster-whisper) gives the words; its timestamps wobble by a few hundred ms, so cue
edges are then snapped to speech onsets from timing.speech_signal, the same detector the sync
engine uses. Recognition can mishear, so lines are tagged as ASR - but unlike machine translation
they are what was actually said.
"""

from __future__ import annotations

import os
import re
import site
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import media, timing
from .subs import Cue, Track

MODELS = {
    # Japanese-distilled large-v3: as accurate as large-v3 on Japanese at ~6x the speed.
    "kotoba": ("kotoba-tech/kotoba-whisper-v2.0-faster", "~1.5 GB"),
    "large-v3": ("large-v3", "~3 GB"),
    "medium": ("medium", "~1.5 GB"),
    "small": ("small", "~500 MB"),
}

# Things Whisper invents over music/silence in Japanese (trained on YouTube captions).
HALLUCINATIONS = re.compile(
    r"^(ご視聴(いただき)?ありがとうございました|チャンネル登録(よろしくお願いします|をお願いします)?|"
    r"(最後まで)?ご覧いただきありがとうございます|字幕(作成|制作)?.*|おやすみなさい|"
    r"(次回|また)お会いしましょう|はい|うん|[。、！？!?…・ー〜～\s]*)[。！!]*$"
)

SENTENCE_END = "。！？!?…"
SOFT_BREAK = "、,"
MAX_CHARS = 32
MAX_MS = 6000
GAP_MS = 500


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401

        return True
    except ImportError:
        return False


def _add_cuda_dll_dirs():
    """ctranslate2 needs cuBLAS/cuDNN; pip's nvidia-* packages ship them outside PATH."""
    if sys.platform != "win32":
        return
    for base in site.getsitepackages() + [site.getusersitepackages()]:
        nv = Path(base) / "nvidia"
        if nv.is_dir():
            for b in nv.glob("*/bin"):
                try:
                    os.add_dll_directory(str(b))
                    os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")
                except OSError:
                    pass


def load_model(name: str = "kotoba", device: str = "auto", log=print):
    from faster_whisper import WhisperModel

    model_id = MODELS.get(name, (name, ""))[0]
    attempts = []
    if device in ("auto", "cuda"):
        _add_cuda_dll_dirs()
        try:
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0:
                # int8 weights with fp32 compute: ~8x faster than float16 on GTX 16xx cards
                # (no fast fp16 path), identical text; RTX cards are fast either way.
                attempts += [("cuda", "int8_float32"), ("cuda", "float16")]
        except Exception:
            pass
    if device in ("auto", "cpu"):
        attempts.append(("cpu", "int8"))
    last = None
    for dev, ctype in attempts:
        try:
            try:
                m = WhisperModel(model_id, device=dev, compute_type=ctype)
            except Exception as e:
                if not any(k in str(e) for k in ("CAS", "decoding response", "Connection", "timed out", "IncompleteRead")):
                    raise
                log(f"  model download interrupted, retrying ({str(e)[:80]})")
                m = WhisperModel(model_id, device=dev, compute_type=ctype)
            # Force a tiny decode so missing CUDA DLLs fail here, not mid-episode.
            list(m.transcribe(np.zeros(16000, dtype=np.float32), language="ja", word_timestamps=False)[0])
            log(f"Speech model {name} on {dev} ({ctype})")
            return m
        except Exception as e:  # missing cuDNN, out of memory, ...
            last = e
            log(f"  {dev}/{ctype} unavailable: {str(e).splitlines()[0][:120]}")
    raise RuntimeError(f"could not load speech model {name}: {last}")


def _decode_16k(video: str, stream: media.Stream | None) -> np.ndarray:
    exe = media.ffmpeg_path()
    args = [exe, "-v", "error", "-i", str(video)]
    if stream is not None:
        args += ["-map", f"0:a:{stream.type_index}"]
    if stream is not None and stream.channels >= 6:
        args += ["-af", "pan=mono|c0=FC"]
    args += ["-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
    r = subprocess.run(args, capture_output=True, creationflags=media.NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg could not decode the audio")
    return np.frombuffer(r.stdout, dtype=np.float32)


@dataclass
class Word:
    start: int
    end: int
    text: str


def words_to_cues(words: list[Word]) -> list[Cue]:
    """Group recognised words into subtitle-sized lines."""
    cues: list[Cue] = []
    cur: list[Word] = []

    def flush():
        if cur:
            text = "".join(w.text for w in cur).strip()
            if text:
                cues.append(Cue(cur[0].start, cur[-1].end, text, style="ASR"))
            cur.clear()

    for w in words:
        if cur:
            text = "".join(x.text for x in cur)
            gap = w.start - cur[-1].end
            too_long = len(text) + len(w.text) > MAX_CHARS or w.end - cur[0].start > MAX_MS
            soft = text and text[-1] in SOFT_BREAK and len(text) > MAX_CHARS * 0.6
            if gap > GAP_MS or text[-1:] in tuple(SENTENCE_END) or too_long or soft:
                flush()
        cur.append(w)
    flush()
    return cues


def clean(cues: list[Cue]) -> list[Cue]:
    out = []
    for c in cues:
        t = c.text.strip(" 　")
        if HALLUCINATIONS.match(t):
            continue
        # Repetition loops: "ああああああ", or the same phrase 3+ times in a row.
        t = re.sub(r"(.{1,6}?)\1{3,}", r"\1\1", t)
        if len(out) >= 2 and out[-1].text == t and out[-2].text == t:
            continue
        out.append(Cue(c.start, c.end, t, style="ASR"))
    return out


def snap_to_speech(cues: list[Cue], speech: np.ndarray, lead_ms: int = 100, tail_ms: int = 250,
                   min_ms: int = 900) -> list[Cue]:
    """Move cue starts onto nearby speech onsets (lead_ms early) and give ends a little tail."""
    onsets = timing.speech_onsets(speech)
    out = []
    for i, c in enumerate(cues):
        start = c.start
        if len(onsets):
            j = int(np.searchsorted(onsets, c.start))
            near = [int(onsets[k]) for k in (j - 1, j) if 0 <= k < len(onsets)]
            near = [o for o in near if -400 <= o - c.start <= 250]
            if near:
                start = min(near, key=lambda o: abs(o - c.start)) - lead_ms
        prev_end = out[-1].end if out else 0
        start = max(start, prev_end)
        nxt = cues[i + 1].start - lead_ms if i + 1 < len(cues) else c.end + 10_000
        end = max(c.end + tail_ms, start + min_ms)
        end = min(end, max(nxt - 40, c.end))
        out.append(Cue(start, max(end, start + 300), c.text, style="ASR"))
    return out


def split_text(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """Break one recognised segment into subtitle-sized pieces at sentence ends, then commas/spaces."""
    text = text.strip()
    if not text:
        return []
    parts = [p for p in re.split(r"(?<=[。！？!?…])", text) if p.strip()]  # one sentence per line
    out = []
    for p in parts:
        while len(p) > max_chars:
            cut = max((p.rfind(ch, 0, max_chars) for ch in "、, 　"), default=-1)
            cut = cut + 1 if cut >= max_chars // 3 else max_chars
            out.append(p[:cut].strip())
            p = p[cut:]
        if p.strip():
            out.append(p.strip())
    # glue tiny fragments onto their neighbour
    merged: list[str] = []
    for p in out:
        if merged and (len(p) < 4 or len(merged[-1]) < 4) and len(merged[-1]) + len(p) <= max_chars:
            merged[-1] += p
        else:
            merged.append(p)
    return merged


def segments_to_cues(segments: list[tuple[int, int, str]], speech: np.ndarray, lead_ms: int = 100,
                     tail_ms: int = 250) -> list[Cue]:
    """Place recognised text on the speech actually detected in the audio.

    Whisper's segment times are loose (a segment can span seconds of silence). Within each segment
    the detected speech frames are shared out between its pieces in proportion to their length, so
    each line starts where its words start being spoken."""
    res = timing.RES
    cues: list[Cue] = []
    for a, b, text in segments:
        pieces = split_text(text)
        if not pieces:
            continue
        lo, hi = max(0, (a - 300) // res), min(len(speech), (b + 300) // res)
        window = speech[lo:hi]
        # quiet lines never reach 0.5 on the (relative) speech score, so threshold per utterance
        thr = min(0.5, 0.6 * float(window.max())) if len(window) else 0.5
        act = window >= max(thr, 0.08) if hi > lo else np.zeros(0, bool)
        sizes = np.array([len(p) for p in pieces], float)
        bounds = np.concatenate([[0], np.cumsum(sizes) / sizes.sum()])
        if act.sum() >= 5:
            cum = np.cumsum(act)
            total = cum[-1]
            for k, p in enumerate(pieces):
                f0 = int(np.searchsorted(cum, bounds[k] * total + 1e-9, side="left"))
                f1 = int(np.searchsorted(cum, bounds[k + 1] * total - 1e-9, side="left"))
                seg_act = np.nonzero(act[f0:f1 + 1])[0]
                s0 = (lo + f0 + (seg_act[0] if len(seg_act) else 0)) * res
                s1 = (lo + f0 + (seg_act[-1] if len(seg_act) else f1 - f0)) * res
                cues.append(Cue(s0 - lead_ms, s1 + tail_ms, p, style="ASR"))
        else:  # no detected speech (shouting over music, whispers): share the segment by length
            for k, p in enumerate(pieces):
                cues.append(Cue(int(a + bounds[k] * (b - a)), int(a + bounds[k + 1] * (b - a)), p, style="ASR"))
    cues.sort(key=lambda c: c.start)
    out: list[Cue] = []
    for i, c in enumerate(cues):
        start = max(c.start, out[-1].end if out else 0)
        nxt = cues[i + 1].start if i + 1 < len(cues) else c.end + 10_000
        end = min(max(c.end, start + 900), max(nxt - 40, start + 300))
        out.append(Cue(start, end, c.text, style="ASR"))
    return out


def speech_chunks(speech: np.ndarray, threshold: float = 0.5, join_gap_ms: int = 350, min_ms: int = 250,
                  max_ms: int = 12_000, pad_ms: int = 150) -> list[tuple[int, int]]:
    """Utterances from the speech detector: runs of speech, small gaps bridged, long runs split at
    their quietest point. Each becomes one recognition request, so its timing is ours, not Whisper's."""
    res = timing.RES
    on = speech >= threshold
    runs = []
    i, n = 0, len(on)
    while i < n:
        if on[i]:
            j = i
            while j < n and on[j]:
                j += 1
            runs.append([i, j])
            i = j
        else:
            i += 1
    merged: list[list[int]] = []
    for a, b in runs:
        if merged and (a - merged[-1][1]) * res <= join_gap_ms:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    out = []
    stack = [(a, b) for a, b in merged if (b - a) * res >= min_ms]
    while stack:
        a, b = stack.pop(0)
        if (b - a) * res > max_ms:
            mid_lo, mid_hi = a + (b - a) // 4, b - (b - a) // 4
            cut = mid_lo + int(np.argmin(np.convolve(speech[mid_lo:mid_hi], np.ones(15) / 15, mode="same")))
            stack[:0] = [(a, cut), (cut, b)]
            continue
        out.append((max(0, a * res - pad_ms), b * res + pad_ms))
    return out


def silero_chunks(audio: np.ndarray) -> list[tuple[int, int]] | None:
    """Utterances from Silero VAD (bundled with faster-whisper): a neural detector that also catches
    quiet, breathy lines our energy-based detector (tuned for sync, not detection) misses."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except ImportError:
        return None
    opts = VadOptions(threshold=0.35, min_speech_duration_ms=200, max_speech_duration_s=12,
                      min_silence_duration_ms=300, speech_pad_ms=150)
    return [(int(t["start"] / 16), int(t["end"] / 16)) for t in get_speech_timestamps(audio, opts)]


def transcribe(video: str, model_name: str = "kotoba", device: str = "auto", lang: str = "ja",
               log=print, progress=None) -> Track:
    streams, duration = media.probe(video)
    stream = media.pick_audio(streams, lang)
    log(f"Transcribing {lang} audio (track {stream.type_index if stream else 0}"
        f"{', ' + stream.title if stream and stream.title else ''})...")
    audio = _decode_16k(video, stream)
    speech = timing.speech_signal(audio.reshape(-1), 16000)
    chunks = silero_chunks(audio) or speech_chunks(speech)
    model = load_model(model_name, device, log)
    log(f"{len(chunks)} utterances detected")
    from faster_whisper import BatchedInferencePipeline

    # Whisper's own timestamps are unreliable (the distilled model barely predicts them), so each
    # utterance is recognised on its own (batched on the GPU) and keeps the times our detector found.
    batched = BatchedInferencePipeline(model=model)
    segs = []
    step = 64
    for k in range(0, len(chunks), step):
        part = chunks[k:k + step]
        result, _ = batched.transcribe(
            audio, language=lang, beam_size=5, batch_size=8 if model.model.device == "cuda" else 4,
            clip_timestamps=[{"start": a / 1000, "end": b / 1000} for a, b in part],
            without_timestamps=True, condition_on_previous_text=False, no_speech_threshold=0.6,
            log_prob_threshold=-1.0, compression_ratio_threshold=2.2)
        texts: dict[int, str] = {}
        starts = [a for a, _ in part]
        for seg in result:
            if seg.no_speech_prob > 0.6 and seg.avg_logprob < -0.7:
                continue
            i = int(np.argmin([abs(seg.start * 1000 - a) for a in starts]))
            texts[i] = texts.get(i, "") + seg.text.strip()
        segs += [(part[i][0], part[i][1], t) for i, t in sorted(texts.items()) if t]
        if progress:
            progress(min(1.0, (k + step) / len(chunks)))
    cues = clean(segments_to_cues(segs, speech))
    log(f"Transcribed {len(cues)} lines")
    return Track(cues, lang, f"speech recognition ({model_name})", "asr")
