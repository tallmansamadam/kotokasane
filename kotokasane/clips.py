"""Audio clip and screenshot for a card, cut in the background (player window and Jellyfin overlay)."""

from __future__ import annotations

import threading
from pathlib import Path

from . import media

_cutting: set[Path] = set()  # being written right now: several words of a line share the files
_lock = threading.Lock()


def busy() -> bool:
    return bool(_cutting)


def save(video: str, start: int, end: int, audio: Path, image: Path | None = None, stream=None,
         voice_only: bool = True, log=lambda msg: None):
    """Cut whatever doesn't exist yet. `stream` may be a function finding the audio stream (it probes the file)."""
    with _lock:
        want = [p for p in (audio, image) if p is not None and not p.exists() and p not in _cutting]
        _cutting.update(want)
    if not want:
        return

    def work():
        try:
            if audio in want:
                media.extract_clip(video, start, end, audio, stream() if callable(stream) else stream)
            if image in want:
                media.extract_frame(video, (start + end) // 2, image)
            if audio in want and voice_only:
                from . import voice

                try:
                    if voice.available():
                        voice.isolate(audio)  # strip music and sound effects
                except Exception as e:  # keep the original mix
                    log(f"Voice-only audio failed: {e}")
        finally:
            with _lock:
                _cutting.difference_update(want)

    threading.Thread(target=work, daemon=True).start()
