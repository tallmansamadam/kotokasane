"""End-to-end sync check on real audio: Japanese TTS placed at known times over stereo music,
then subtitles shifted/stretched/split and re-aligned through the real speech detector.

Windows-only (uses the system speech engine); skipped elsewhere."""

import random
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from kotokasane import subs, timing
from kotokasane.subs import Cue

LINES = [
    "お前は誰だ", "ちょっと待ってくれよ", "そんなこと、知るわけないだろう", "今日はいい天気ですね",
    "もう一度言ってみろ", "僕は、ここで待っている", "あの町には、もう戻れない", "早く逃げて",
    "大丈夫、心配しないで", "これが最後のチャンスだ", "なんでいつもそうなんだ", "ありがとう、本当に助かった",
    "約束だよ", "そろそろ行こうか", "彼女はどこに行ったの", "信じてるからね",
]
RATE = 8000


@pytest.fixture(scope="module")
def tts(tmp_path_factory):
    if sys.platform != "win32":
        pytest.skip("needs Windows speech")
    d = tmp_path_factory.mktemp("tts")
    (d / "lines.txt").write_text("\n".join(LINES), "utf-8-sig")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(Path(__file__).with_name("make_tts.ps1")), "-Out", str(d)], capture_output=True)
    clips = []
    for i in range(len(LINES)):
        f = d / f"{i:03d}.wav"
        if not f.exists():
            pytest.skip(f"TTS failed: {r.stderr[:200]}")
        with wave.open(str(f)) as w:
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
            src_rate = w.getframerate()
        # resample to 8 kHz and trim the synthesizer's silence padding
        n = int(len(data) * RATE / src_rate)
        data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
        loud = np.nonzero(np.abs(data) > 0.02)[0]
        clips.append(data[loud[0]: loud[-1] + 1])
    return clips


def _scene(clips, seed=0, minutes=6):
    """Mix speech (centred) over wide-stereo music and noise; return audio and true cue times."""
    rng = random.Random(seed)
    total = minutes * 60 * RATE
    left = np.zeros(total, np.float32)
    right = np.zeros(total, np.float32)
    t = np.arange(total) / RATE
    # music: slow chord changes, panned wide, plus a beat, loud-ish relative to speech
    for k, f in enumerate([110, 165, 220, 277, 330]):
        env = 0.5 + 0.5 * np.sin(2 * np.pi * (0.05 + 0.01 * k) * t)
        tone = 0.05 * env * np.sin(2 * np.pi * f * t * (1 + 0.002 * np.sin(0.3 * t)))
        (left if k % 2 else right)[:] += tone
        (right if k % 2 else left)[:] += 0.3 * tone
    beat = (np.sin(2 * np.pi * 2 * t) > 0.95).astype(np.float32) * np.random.default_rng(seed).normal(0, 0.05, total)
    left += beat
    right += beat * 0.8
    noise = np.random.default_rng(seed + 1).normal(0, 0.01, (2, total)).astype(np.float32)
    left += noise[0]
    right += noise[1]
    cues = []
    pos = 3 * RATE
    while pos < total - 5 * RATE:
        i = rng.randrange(len(clips))
        c = clips[i]
        left[pos:pos + len(c)] += 0.8 * c
        right[pos:pos + len(c)] += 0.8 * c
        cues.append(Cue(pos * 1000 // RATE, (pos + len(c)) * 1000 // RATE, LINES[i]))
        pos += len(c) + rng.choice([rng.randint(RATE // 5, RATE), rng.randint(2 * RATE, 6 * RATE)])
    return np.stack([left, right], axis=1), cues


LEAD = 100


def _errors(out, truth):
    """How far each line appears from the target (LEAD ms before its speech starts)."""
    by_text_order = sorted(out, key=lambda c: c.start)
    return sorted(abs((a.start - b.start) + LEAD) for a, b in zip(by_text_order, truth))


def _align(sub, audio):
    ref = timing.speech_signal(audio, RATE)
    return timing.align(sub, ref, onsets=timing.speech_onsets(ref), lead_ms=LEAD)


def test_vad_offset(tts):
    audio, truth = _scene(tts, seed=1)
    # typical subtitle timing: lead-in ~150 ms before speech, out ~300 ms after
    subtitle = [Cue(c.start - 150, c.end + 300, c.text) for c in truth]
    out, res = _align(subs.shift(subtitle, 4_870), audio)
    errs = _errors(out, truth)
    print(res.describe(), "median", errs[len(errs) // 2], "p90", errs[int(len(errs) * 0.9)])
    assert errs[len(errs) // 2] <= 30 and errs[int(len(errs) * 0.9)] <= 60


def test_vad_stretch_and_split(tts):
    audio, truth = _scene(tts, seed=2, minutes=8)
    # a PAL-speed release with a 20 s extra scene removed after minute 4
    sub = []
    for c in truth:
        cut = 20_000 if c.start > 240_000 else 0
        sub.append(Cue(round((c.start - cut) * 23.976 / 25) - 2000, round((c.end - cut) * 23.976 / 25) - 2000, c.text))
    out, res = _align(sub, audio)
    errs = _errors(out, truth)
    print(res.describe(), "median", errs[len(errs) // 2], "p90", errs[int(len(errs) * 0.9)])
    assert errs[len(errs) // 2] <= 30 and errs[int(len(errs) * 0.9)] <= 60


def _upsample16k(audio):
    mono = audio.mean(axis=1) if audio.ndim == 2 else audio
    n = len(mono) * 2
    return np.interp(np.arange(n) / 2, np.arange(len(mono)), mono).astype(np.float32)


def test_neural_vad_onset_bias(tts):
    sig_fn = timing.neural_speech_signal
    if sig_fn(np.zeros(16000, np.float32)) is None:
        pytest.skip("faster-whisper not installed")
    diffs = []
    for seed in (1, 2, 3):
        audio, truth = _scene(tts, seed=seed)
        sig = sig_fn(_upsample16k(audio))
        on = timing.speech_onsets(sig, lag_ms=timing.NEURAL_ONSET_LAG_MS)
        diffs += [on[np.argmin(abs(on - c.start))] - c.start for c in truth]
    med = float(np.median(diffs))
    print("silero onset - true start: median", med, "p10", np.percentile(diffs, 10), "p90", np.percentile(diffs, 90))
    assert abs(med) <= 30


def test_neural_vad_alignment(tts):
    if timing.neural_speech_signal(np.zeros(16000, np.float32)) is None:
        pytest.skip("faster-whisper not installed")
    audio, truth = _scene(tts, seed=4, minutes=8)
    sig = timing.neural_speech_signal(_upsample16k(audio))
    sub = []
    for c in truth:  # opening cut 20 s shorter after minute 4, plus a constant offset
        cut = 20_000 if c.start > 240_000 else 0
        sub.append(Cue(c.start - cut - 3000, c.end - cut - 3000, c.text))
    out, res = timing.align(sub, sig, onsets=timing.speech_onsets(sig, lag_ms=timing.NEURAL_ONSET_LAG_MS), lead_ms=LEAD)
    errs = _errors(out, truth)
    print(res.describe(), "median", errs[len(errs) // 2], "p90", errs[int(len(errs) * 0.9)])
    assert errs[len(errs) // 2] <= 40 and errs[int(len(errs) * 0.9)] <= 80
