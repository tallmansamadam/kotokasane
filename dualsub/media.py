"""ffmpeg/ffprobe helpers: embedded tracks, audio for sync, clips and screenshots for flashcards."""

from __future__ import annotations

import json
import re
import os
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW

TEXT_SUB_CODECS = {"ass", "ssa", "subrip", "srt", "webvtt", "mov_text", "text", "ttml"}

LANG_ALIASES = {
    "jpn": "ja", "jp": "ja", "ja": "ja", "japanese": "ja",
    "eng": "en", "en": "en", "english": "en",
    "chi": "zh", "zho": "zh", "zh": "zh", "chinese": "zh",
    "kor": "ko", "ko": "ko", "spa": "es", "es": "es", "fre": "fr", "fra": "fr", "fr": "fr",
    "ger": "de", "deu": "de", "de": "de", "por": "pt", "pt": "pt", "ita": "it", "it": "it",
    "rus": "ru", "ru": "ru",
}


def native_path(p: str) -> str:
    """Accept MSYS/Git-Bash style paths (/c/Users/...) on Windows."""
    import re

    if sys.platform == "win32" and p:
        m = re.match(r"^/([a-zA-Z])/(.*)$", p)
        if m:
            return f"{m.group(1).upper()}:\\" + m.group(2).replace("/", "\\")
    return p


def norm_lang(code: str | None) -> str:
    return LANG_ALIASES.get((code or "").strip().lower(), "")


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe_path() -> str | None:
    return shutil.which("ffprobe")


def _run(args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, creationflags=NO_WINDOW, **kw)


@dataclass
class Stream:
    index: int  # absolute stream index
    type_index: int  # index among streams of the same type (for -map 0:s:N)
    kind: str  # video | audio | subtitle
    codec: str
    lang: str  # normalised ("ja", "en", ...) or ""
    title: str
    channels: int = 0
    default: bool = False
    forced: bool = False
    sdh: bool = False  # hearing impaired
    width: int = 0
    height: int = 0
    aspect: float = 0.0  # display aspect ratio (video)


def probe(path) -> tuple[list[Stream], float]:
    """List streams and duration (seconds)."""
    exe = ffprobe_path()
    if not exe:
        return [], 0.0
    r = _run([exe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)])
    if r.returncode != 0:
        return [], 0.0
    data = json.loads(r.stdout.decode("utf-8", errors="replace") or "{}")
    counters: dict[str, int] = {}
    streams = []
    for s in data.get("streams", []):
        kind = s.get("codec_type", "")
        if kind not in ("video", "audio", "subtitle"):
            continue
        ti = counters.get(kind, 0)
        counters[kind] = ti + 1
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        title = tags.get("title", "")
        lang = norm_lang(tags.get("language")) or _lang_from_title(title)
        disp = s.get("disposition") or {}
        w, h = int(s.get("width") or 0), int(s.get("height") or 0)
        aspect = w / h if w and h else 0.0
        dar = s.get("display_aspect_ratio") or ""
        if re.fullmatch(r"\d+:\d+", dar) and not dar.startswith("0"):
            a, b = map(int, dar.split(":"))
            aspect = a / b if b else aspect
        streams.append(Stream(s.get("index", 0), ti, kind, s.get("codec_name", ""), lang, title,
                              int(s.get("channels") or 0), bool(disp.get("default")), bool(disp.get("forced")),
                              bool(disp.get("hearing_impaired")), w, h, aspect))
    duration = float((data.get("format") or {}).get("duration") or 0)
    return streams, duration


def _lang_from_title(title: str) -> str:
    t = title.lower()
    for word, code in (("japanese", "ja"), ("日本語", "ja"), ("english", "en"), ("chinese", "zh"),
                       ("spanish", "es"), ("french", "fr"), ("german", "de"), ("portuguese", "pt")):
        if word in t:
            return code
    return ""


IMAGE_SUB_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub", "dvb_teletext"}


def native_sub_format(stream: Stream) -> str:
    return "ass" if stream.codec in ("ass", "ssa") else ("vtt" if stream.codec == "webvtt" else "srt")


def extract_subtitle(path, stream: Stream, fmt: str = "") -> bytes | None:
    """Extract an embedded text subtitle stream. `fmt` ("srt", "ass", "vtt") converts; by default
    ASS stays ASS (keeps styling and sign positions) and everything else becomes SRT."""
    exe = ffmpeg_path()
    if not exe or stream.codec not in TEXT_SUB_CODECS:
        return None
    fmt = {"vtt": "webvtt"}.get(fmt, fmt) or ("ass" if stream.codec in ("ass", "ssa") else "srt")
    r = _run([exe, "-v", "error", "-i", str(path), "-map", f"0:s:{stream.type_index}", "-f", fmt, "-"])
    return r.stdout if r.returncode == 0 and r.stdout else None


def pick_audio(streams: list[Stream], prefer: str = "ja") -> Stream | None:
    audio = [s for s in streams if s.kind == "audio"]
    for s in audio:
        if s.lang == prefer:
            return s
    for s in audio:
        if s.default:
            return s
    return audio[0] if audio else None


def load_audio(path, stream: Stream | None = None, rate: int = 8000) -> tuple[np.ndarray, int] | None:
    """Decode audio to float32 stereo (or mono) at `rate` Hz. 5.1 tracks use the centre channel,
    which is where dialogue lives."""
    exe = ffmpeg_path()
    if not exe:
        return None
    args = [exe, "-v", "error", "-i", str(path)]
    if stream is not None:
        args += ["-map", f"0:a:{stream.type_index}"]
    if stream is not None and stream.channels >= 6:
        args += ["-af", "pan=mono|c0=FC", "-ac", "1"]
        channels = 1
    else:
        args += ["-ac", "2"]
        channels = 2
    args += ["-ar", str(rate), "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    r = _run(args)
    if r.returncode != 0 or not r.stdout:
        return None
    data = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if channels == 2:
        data = data[: len(data) // 2 * 2].reshape(-1, 2)
    return data, rate


def extract_clip(path, start_ms: int, end_ms: int, out_path, audio: Stream | None = None,
                 pad_ms: int = 250) -> bool:
    """Cut the audio of one line (mp3 or wav, decided by the extension) for a flashcard."""
    exe = ffmpeg_path()
    if not exe:
        return False
    s = max(0, start_ms - pad_ms) / 1000
    dur = (end_ms - start_ms + 2 * pad_ms) / 1000
    args = [exe, "-v", "error", "-y", "-ss", f"{s:.3f}", "-i", str(path), "-t", f"{dur:.3f}"]
    if audio is not None:
        args += ["-map", f"0:a:{audio.type_index}"]
    args += ["-vn", "-ac", "1"]
    if str(out_path).lower().endswith(".mp3"):
        args += ["-q:a", "4"]
    args.append(str(out_path))
    return _run(args).returncode == 0


def extract_frame(path, time_ms: int, out_path, width: int = 640) -> bool:
    exe = ffmpeg_path()
    if not exe:
        return False
    args = [exe, "-v", "error", "-y", "-ss", f"{time_ms / 1000:.3f}", "-i", str(path),
            "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(out_path)]
    return _run(args).returncode == 0


def opensubtitles_hash(path) -> str | None:
    """The 64-bit hash OpenSubtitles uses to identify an exact video file."""
    try:
        size = os.path.getsize(path)
        if size < 131072:
            return None
        h = size
        with open(path, "rb") as f:
            for pos in (0, size - 65536):
                f.seek(pos)
                for (v,) in struct.iter_unpack("<Q", f.read(65536)):
                    h = (h + v) & 0xFFFFFFFFFFFFFFFF
        return f"{h:016x}"
    except OSError:
        return None


def seven_zip() -> str | None:
    for cand in ("7z", "7za", r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        p = shutil.which(cand) or (cand if Path(cand).exists() else None)
        if p:
            return p
    return None
