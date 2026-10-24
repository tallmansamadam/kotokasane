"""Subtitle synchronisation.

Subtitles fetched from the internet are usually cut for a different release than the video you
have: a constant offset (different intro/logo), a frame-rate stretch (23.976 vs 25 fps PAL masters),
or several offsets (TV broadcast with ad breaks vs Blu-ray). We fix all three against a *reference*
signal that is known to match the video: an embedded subtitle track, or speech detected in the
audio.

1. Both sides become activity signals sampled every 10 ms.
2. For each candidate frame-rate ratio, an FFT cross-correlation finds the best global offset.
3. A dynamic-programming pass (in the spirit of alass) lets runs of cues take different offsets,
   paying a fixed penalty for every split, so real cuts are followed but noise is not.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .subs import Cue

RES = 10  # ms per sample
ONSET_LAG_MS = 35

# Ratios that turn up when subtitles were timed against a different frame rate.
FPS_RATIOS = [1.0, 25 / 23.976, 23.976 / 25, 24 / 23.976, 23.976 / 24, 25 / 24, 24 / 25]


@dataclass
class SyncResult:
    offset_ms: int = 0
    scale: float = 1.0
    score: float = 0.0  # normalised correlation at the chosen global transform (0..1)
    baseline: float = 0.0  # correlation before any change
    splits: list[tuple[int, int]] = field(default_factory=list)  # (cue start ms, offset ms) for each run
    method: str = ""

    def describe(self) -> str:
        parts = [f"offset {self.offset_ms / 1000:+.2f}s"]
        if abs(self.scale - 1) > 1e-6:
            parts.append(f"stretch x{self.scale:.5f}")
        if len(self.splits) > 1:
            parts.append(f"{len(self.splits)} sections")
        parts.append(f"fit {self.baseline:.2f}->{self.score:.2f}")
        return ", ".join(parts)


def activity(cues: list[Cue], length: int) -> np.ndarray:
    """1.0 wherever at least one cue is on screen."""
    sig = np.zeros(length, dtype=np.float32)
    for c in cues:
        a, b = max(0, c.start // RES), min(length, c.end // RES)
        if b > a:
            sig[a:b] = 1.0
    return sig


def _zscore(x: np.ndarray) -> np.ndarray:
    x = x.astype(np.float64) - x.mean()
    n = np.linalg.norm(x)
    return x / n if n else x


def _xcorr(ref: np.ndarray, sig: np.ndarray, max_shift: int) -> tuple[int, float]:
    """Best shift (samples, applied to `sig`) maximising the normalised correlation with `ref`."""
    n = 1
    while n < len(ref) + len(sig):
        n *= 2
    r, s = _zscore(ref), _zscore(sig)
    corr = np.fft.irfft(np.fft.rfft(r, n) * np.conj(np.fft.rfft(s, n)), n)
    # corr[k] = sum ref[t] * sig[t-k]; negative shifts wrap to the end of the array.
    shifts = np.concatenate([np.arange(0, max_shift + 1), np.arange(-max_shift, 0)])
    order = np.argsort(shifts)
    shifts = shifts[order]
    vals = np.concatenate([corr[: max_shift + 1], corr[n - max_shift:]])[order]
    i = int(np.argmax(vals))
    # Reference subtitles pad their cues (lead-in/out), which makes the peak a plateau: every shift
    # that keeps our cues inside the padded ones scores the same. Take the plateau's middle.
    tol = abs(vals[i]) * 0.003
    lo = hi = i
    while lo > 0 and vals[lo - 1] >= vals[i] - tol:
        lo -= 1
    while hi < len(vals) - 1 and vals[hi + 1] >= vals[i] - tol:
        hi += 1
    return int(shifts[(lo + hi) // 2]), float(vals[i])


def _corr_at(ref: np.ndarray, cues: list[Cue], length: int) -> float:
    return float(np.dot(_zscore(ref), _zscore(activity(cues, length))))


def fit(cues: list[Cue], reference: np.ndarray) -> float:
    """How well `cues` (as timed) follow `reference` speech: the same 0..1 score align() reports."""
    if not cues or reference is None or not len(reference):
        return 0.0
    return _corr_at(reference, cues, len(reference))


def _transform(cues: list[Cue], offset: int, scale: float) -> list[Cue]:
    return [replace(c, start=round(c.start * scale) + offset, end=round(c.end * scale) + offset) for c in cues]


def speech_onsets(signal: np.ndarray, threshold: float = 0.5, min_gap_ms: int = 200,
                  lag_ms: int | None = None) -> np.ndarray:
    """Times (ms) where speech starts after at least `min_gap_ms` of non-speech. `lag_ms`: how late the
    detector's signal crosses the threshold after speech really starts (calibrated per detector)."""
    lag = ONSET_LAG_MS if lag_ms is None else lag_ms
    on = signal >= threshold
    gap = min_gap_ms // RES
    out = []
    quiet = gap
    for i, v in enumerate(on):
        if v:
            if quiet >= gap:
                # The smoothed signal crosses the threshold ~35 ms after speech really starts
                # (measured on speech mixed over music, see tests/test_audio_sync.py).
                out.append(max(0, i * RES - lag))
            quiet = 0
        else:
            quiet += 1
    return np.array(out, dtype=np.int64)


def refine_starts(cues: list[Cue], onsets: np.ndarray, lead_ms: int, window_ms: int = 600) -> int | None:
    """Shift that puts the median cue start `lead_ms` before the nearest onset.

    Correlation of activity can only say "the speech is somewhere inside the cue"; the exact
    placement depends on the cue's lead-in. Onsets pin it down."""
    if len(onsets) == 0:
        return None
    diffs = []
    for c in cues:
        j = int(np.searchsorted(onsets, c.start))
        best = None
        for k in (j - 1, j):
            if 0 <= k < len(onsets):
                d = c.start - int(onsets[k])
                if abs(d + lead_ms) <= window_ms and (best is None or abs(d + lead_ms) < abs(best + lead_ms)):
                    best = d
        if best is not None:
            diffs.append(best)
    if len(diffs) < max(5, 0.3 * len(cues)):
        return None
    return int(-lead_ms - np.median(diffs))


def align(cues: list[Cue], reference: np.ndarray, max_offset_ms: int = 120_000,
          piecewise: bool = True, split_penalty: float = 7.0,
          onsets: np.ndarray | None = None, lead_ms: int = 0) -> tuple[list[Cue], SyncResult]:
    """Align `cues` to `reference` (activity or speech probability sampled every RES ms).

    `onsets` are reference start times (ms): speech onsets for audio (use lead_ms ~100 so lines
    appear just before they're spoken), or the reference track's own cue starts (lead_ms 0).
    Returns the retimed cues and a description of what was done. Signs and songs are moved together
    with dialogue but only dialogue is used to measure the fit (signs don't follow speech).
    """
    # A reference with crisp 0/1 values is another subtitle track rather than detected speech.
    sparse = bool(len(reference)) and bool(np.all((reference == 0) | (reference == 1)))
    out, res = _align_coarse(cues, reference, max_offset_ms, piecewise, split_penalty, sparse)
    if onsets is None or res.method == "none":
        return out, res
    # Fine placement per section (sections can have different offsets).
    bounds = [t for t, _ in res.splits[1:]]
    sections: list[list[int]] = [[] for _ in range(len(bounds) + 1)]
    dialogue_idx = [i for i, c in enumerate(out) if c.kind == "dialogue"]
    for i in dialogue_idx:
        sections[int(np.searchsorted(bounds, out[i].start, side="right"))].append(i)
    deltas = [refine_starts([out[i] for i in sec], onsets, lead_ms) if sec else None for sec in sections]
    overall = refine_starts([out[i] for i in dialogue_idx], onsets, lead_ms)
    if overall is None and all(d is None for d in deltas):
        return out, res
    refined = []
    for c in out:
        sec = int(np.searchsorted(bounds, c.start, side="right"))
        d = deltas[sec] if deltas[sec] is not None else (overall or 0)
        refined.append(replace(c, start=c.start + d, end=c.end + d))
    refined.sort(key=lambda c: (c.start, c.end))
    res.offset_ms += overall or 0
    res.splits = [(t, o + (deltas[k] if deltas[k] is not None else (overall or 0)))
                  for k, (t, o) in enumerate(res.splits)]
    res.method += "+onsets"
    return refined, res


def _align_coarse(cues, reference, max_offset_ms, piecewise, split_penalty, sparse=False) -> tuple[list[Cue], SyncResult]:
    if not cues or reference is None or len(reference) == 0:
        return cues, SyncResult(method="none")
    measured = [c for c in cues if c.kind == "dialogue"] or cues
    end = max(c.end for c in cues)
    length = max(len(reference), end // RES + 1) + max_offset_ms // RES
    ref = np.zeros(length, dtype=np.float32)
    ref[: len(reference)] = reference
    max_shift = max_offset_ms // RES
    baseline = _corr_at(ref, measured, length)

    best = (baseline, 0, 1.0)
    for ratio in FPS_RATIOS:
        scaled = _transform(measured, 0, ratio)
        shift, score = _xcorr(ref, activity(scaled, length), max_shift)
        # A stretch must clearly beat no-stretch to be believed.
        if ratio != 1.0:
            score *= 0.97
        if score > best[0] + 1e-9:
            best = (score, shift * RES, ratio)
    score, offset, scale = best
    if score <= baseline + 0.01:  # already in sync, don't touch it
        offset, scale, score = 0, 1.0, baseline
    result = SyncResult(offset, scale, score, baseline, [(0, offset)], "global")
    out = _transform(cues, offset, scale)

    if piecewise and len(measured) >= 8:
        out, splits = _piecewise(out, ref, split_penalty, search_ms=max_offset_ms, sparse_ref=sparse)
        if len(splits) > 1:
            new_score = _corr_at(ref, [c for c in out if c.kind == "dialogue"] or out, length)
            if new_score > score + 0.01:
                result.splits = [(t, offset + o) for t, o in splits]
                result.score = new_score
                result.method = "piecewise"
            else:
                out = _transform(cues, offset, scale)
    out.sort(key=lambda c: (c.start, c.end))
    return out, result


def _piecewise(cues: list[Cue], ref: np.ndarray, penalty: float, search_ms: int = 30_000, step_ms: int = 20,
               sparse_ref: bool = False) -> tuple[list[Cue], list[tuple[int, int]]]:
    """Per-cue offsets via DP: maximise speech overlap, pay `penalty` (seconds of perfect overlap)
    each time the offset changes between consecutive cues. Lines never overtake the line before
    them, so a section can't be dragged across its neighbours to fill a hole in the reference.

    `sparse_ref`: the reference is another subtitle track, whose gaps may be untranslated lines
    or songs rather than silence, so sitting in a gap is only mildly penalised."""
    step = step_ms // RES
    offsets = np.arange(-search_ms // RES, search_ms // RES + 1, step)  # in samples, ascending
    # Reward = overlap with (ref - baseline): sitting on silence costs, sitting on speech pays.
    r = ref.astype(np.float64)
    lo, hi = np.percentile(r, 5), np.percentile(r, 95)
    r = np.clip((r - lo) / (hi - lo or 1), 0, 1)
    r = r - r.mean() * (0.25 if sparse_ref else 1.0)
    pad = len(offsets) * step + 10
    cum = np.concatenate([[0.0], np.cumsum(np.concatenate([np.zeros(pad), r, np.zeros(pad)]))])
    pen = penalty * 1000 / RES

    order = sorted(range(len(cues)), key=lambda i: cues[i].start)
    measured = [i for i in order if cues[i].kind == "dialogue"]
    if len(measured) < 8:
        return cues, [(0, 0)]
    n, k = len(measured), len(offsets)
    back = np.zeros((n, k), dtype=np.int32)
    idx_k = np.arange(k)
    prev = None
    prev_start = 0
    for j, idx in enumerate(measured):
        c = cues[idx]
        a = c.start // RES + offsets + pad
        b = c.end // RES + offsets + pad
        a = np.clip(a, 0, len(cum) - 1)
        b = np.clip(b, 0, len(cum) - 1)
        gain = cum[b] - cum[a]
        # tiny prior toward the global alignment so ties don't wander
        gain = gain - 0.002 * np.abs(offsets)
        if prev is None:
            cur = gain
            back[j] = idx_k
        else:
            # Switching from offset p to offset o keeps order only if start_j + o >= start_{j-1} + p,
            # i.e. p <= o + gap. Best allowed predecessor = prefix maximum up to that bound.
            pm = np.maximum.accumulate(prev)
            pidx = np.maximum.accumulate(np.where(prev >= pm, idx_k, 0))
            gap_steps = (c.start - prev_start) // RES // step
            bound = np.clip(idx_k + gap_steps, 0, k - 1)
            switch = pm[bound] - pen
            stay = prev >= switch
            back[j] = np.where(stay, idx_k, pidx[bound])
            cur = gain + np.where(stay, prev, switch)
        prev = cur
        prev_start = c.start
    # backtrack
    choice = np.zeros(n, dtype=np.int32)
    choice[-1] = int(np.argmax(prev))
    for j in range(n - 1, 0, -1):
        choice[j - 1] = back[j][choice[j]]
    per_cue = offsets[choice] * RES

    # Signs/songs take the offset of the nearest preceding dialogue cue.
    starts = np.array([cues[i].start for i in measured])
    out = []
    for c in cues:
        j = max(0, int(np.searchsorted(starts, c.start, side="right")) - 1)
        o = int(per_cue[j])
        out.append(replace(c, start=c.start + o, end=c.end + o))
    splits = []
    for j in range(n):
        if j == 0 or per_cue[j] != per_cue[j - 1]:
            splits.append((int(cues[measured[j]].start + per_cue[j]), int(per_cue[j])))
    return out, splits


# ------------------------------------------------------------------------------- audio VAD


def speech_signal(samples: np.ndarray, rate: int) -> np.ndarray:
    """Speech likelihood (0..1) per RES ms from audio.

    `samples` is float32 of shape (n,) for mono or (n, 2) for stereo. For stereo we exploit that
    dialogue is mixed to the centre while music and effects are usually wide: energy of the mid
    channel relative to the side channel in the speech band is a strong dialogue cue even under
    background music, which plain energy VAD (and anime soundtracks) handle badly.
    """
    if samples.ndim == 2 and samples.shape[1] >= 2:
        mid = (samples[:, 0] + samples[:, 1]) * 0.5
        side = (samples[:, 0] - samples[:, 1]) * 0.5
    else:
        mid = samples.reshape(-1)
        side = None
    hop = rate * RES // 1000
    win = hop * 4
    n_frames = max(0, (len(mid) - win) // hop + 1)
    if n_frames == 0:
        return np.zeros(0, dtype=np.float32)

    freqs = np.fft.rfftfreq(win, 1 / rate)
    band = (freqs >= 250) & (freqs <= 3500)
    window = np.hanning(win).astype(np.float32)

    def band_energy(x):
        out = np.empty(n_frames, dtype=np.float64)
        chunk = 4096
        for s in range(0, n_frames, chunk):
            e = min(n_frames, s + chunk)
            idx = (np.arange(s, e)[:, None] * hop) + np.arange(win)[None, :]
            spec = np.abs(np.fft.rfft(x[idx] * window, axis=1)) ** 2
            out[s:e] = spec[:, band].sum(axis=1)
        return out

    e_mid = band_energy(mid) + 1e-10
    feat = np.log10(e_mid)
    if side is not None:
        e_side = band_energy(side) + 1e-10
        if np.median(e_side) > 1e-4 * np.median(e_mid):  # genuinely stereo
            feat = 0.5 * feat + 0.5 * (np.log10(e_mid) - np.log10(e_side))
    # Remove the slowly varying background level (music beds, room tone).
    feat = feat - _running_percentile(feat, 300, 20)
    feat = np.convolve(feat, np.ones(5) / 5, mode="same")
    lo, hi = np.percentile(feat, 10), np.percentile(feat, 97)
    prob = np.clip((feat - lo) / (hi - lo or 1), 0, 1)
    # Align frame centres to RES-ms bins.
    pad = (win // 2) // hop
    return np.concatenate([np.zeros(pad, dtype=np.float32), prob.astype(np.float32)])


def _running_percentile(x: np.ndarray, width: int, q: float) -> np.ndarray:
    """Cheap running percentile: computed on a coarse grid then interpolated."""
    step = max(1, width // 6)
    centers = np.arange(0, len(x), step)
    vals = np.array([np.percentile(x[max(0, c - width // 2): c + width // 2 + 1], q) for c in centers])
    return np.interp(np.arange(len(x)), centers, vals)


# ------------------------------------------------------------------------- neural VAD

NEURAL_ONSET_LAG_MS = 55  # measured on speech over music: tests/test_audio_sync.py


def neural_speech_signal(audio_16k: np.ndarray) -> np.ndarray | None:
    """Speech probability per RES ms from Silero VAD (bundled with faster-whisper).

    A trained voice detector: rain, music and sound effects barely register, which the energy-based
    detector above can't promise (an episode opening in heavy rain fooled it into a 12.7 s error).
    Returns None when faster-whisper / onnxruntime aren't installed."""
    try:
        from faster_whisper.vad import get_vad_model
    except ImportError:
        return None
    try:
        model = get_vad_model()
    except Exception:
        return None
    a = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
    pad = (-len(a)) % 512
    probs = np.asarray(model(np.concatenate([a, np.zeros(pad, np.float32)]))).reshape(-1)  # one per 32 ms
    centers = np.arange(len(probs)) * 32 + 16
    return np.interp(np.arange(0, len(probs) * 32, RES), centers, probs).astype(np.float32)
