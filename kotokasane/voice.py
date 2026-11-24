"""Voice-only audio for cards: strip background music and sound effects with Demucs (htdemucs).

Card clips are a few seconds long, so separation takes a second or two on the CPU. The model (~80 MB) is
downloaded by Demucs on first use. The original mix is kept next to the clip as <name>.mix.<ext>, so the
change can be undone.
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import numpy as np

from . import media

RATE = 44100
_model = None
_lock = threading.Lock()


def available() -> bool:
    try:
        import demucs  # noqa: F401
        import torch  # noqa: F401
    except ImportError:
        return False
    return bool(media.ffmpeg_path())


def _load_model():
    global _model
    with _lock:
        if _model is None:
            from demucs.pretrained import get_model

            _model = get_model("htdemucs")
            _model.eval()
    return _model


def _decode(path: Path) -> np.ndarray:
    r = subprocess.run([media.ffmpeg_path(), "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "2", "-ar", str(RATE), "-"],
                       capture_output=True, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return np.frombuffer(r.stdout, np.float32).reshape(-1, 2).T.copy()  # (2, samples)


def _encode(samples: np.ndarray, path: Path):
    data = np.ascontiguousarray(samples.T, dtype=np.float32).tobytes()
    subprocess.run([media.ffmpeg_path(), "-v", "error", "-y", "-f", "f32le", "-ac", "2", "-ar", str(RATE), "-i", "-",
                    "-b:a", "128k", str(path)], input=data, check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def separate(wav: np.ndarray) -> np.ndarray:
    """(2, samples) mix at 44.1 kHz -> (2, samples) voice only."""
    import torch
    from demucs.apply import apply_model

    model = _load_model()
    x = torch.from_numpy(wav)
    ref = x.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    with torch.no_grad():
        out = apply_model(model, ((x - mean) / std)[None], device="cpu", shifts=0, split=True, overlap=0.25,
                          progress=False)[0]
    vocals = out[model.sources.index("vocals")] * std + mean
    return vocals.numpy()


def isolate(path: str | Path) -> bool:
    """Replace the clip at `path` with its voice-only version (original kept as .mix). True if done."""
    path = Path(path)
    if not path.exists() or not available():
        return False
    mix = path.with_name(f"{path.stem}.mix{path.suffix}")
    if mix.exists():
        return True  # already voice-only
    wav = _decode(path)
    if wav.shape[1] < RATE // 10:
        return False
    voice = separate(wav)
    peak = float(np.abs(voice).max()) or 1.0
    voice *= min(1.0, 0.89 / peak) if peak > 0.89 else 1.0  # no clipping
    tmp = path.with_name(f"{path.stem}.voice{path.suffix}")
    _encode(voice, tmp)
    path.replace(mix)
    tmp.replace(path)
    return True


def restore(path: str | Path) -> bool:
    """Put the original mix back."""
    path = Path(path)
    mix = path.with_name(f"{path.stem}.mix{path.suffix}")
    if mix.exists():
        mix.replace(path)
        return True
    return False
