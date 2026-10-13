"""Pull the subtitle tracks that ship inside video files out into ordinary subtitle files.

`Show 05.mkv` with an English and a Japanese track gives `Show 05.en.ass` and `Show 05.ja.srt`
next to the video, named so VLC and other players pick them up automatically. The language comes
from the text itself when the container's tag is missing or wrong (fansub muxes often mislabel).
Picture-based tracks (Blu-ray PGS, DVD VobSub) contain images, not text, and are reported instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import media, subs

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".webm", ".mov", ".ts", ".m2ts", ".wmv", ".flv"}


@dataclass
class Extracted:
    stream: media.Stream
    path: Path | None  # None when skipped
    lang: str
    lines: int = 0
    note: str = ""  # why skipped, or a remark (e.g. tag corrected)


def _slug(text: str) -> str:
    return re.sub(r"[^\w\-]+", "-", text.lower()).strip("-")[:24]


def extract(video, out_dir=None, fmt: str = "", langs: set[str] | None = None,
            overwrite: bool = False, log=print) -> list[Extracted]:
    """Extract every text subtitle track of `video`. `fmt`: "" keeps ASS as ASS (else SRT),
    or force "srt" / "ass" / "vtt". `langs` limits to those languages (e.g. {"ja", "en"})."""
    video = Path(video)
    streams, _ = media.probe(video)
    if not media.ffprobe_path():
        raise RuntimeError("ffmpeg/ffprobe not found")
    out_dir = Path(out_dir) if out_dir else video.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[Extracted] = []
    used: set[str] = set()
    sub_streams = [s for s in streams if s.kind == "subtitle"]
    if not sub_streams:
        log(f"{video.name}: no subtitle tracks inside")
        return results
    for s in sub_streams:
        label = f"track {s.type_index + 1}" + (f' "{s.title}"' if s.title else "") + (f" [{s.lang}]" if s.lang else "")
        if s.codec in media.IMAGE_SUB_CODECS:
            results.append(Extracted(s, None, s.lang, note="picture-based (needs OCR), skipped"))
            log(f"  {label}: {s.codec} is picture-based, can't be turned into text; skipped")
            continue
        if s.codec not in media.TEXT_SUB_CODECS:
            results.append(Extracted(s, None, s.lang, note=f"unsupported codec {s.codec}"))
            log(f"  {label}: unsupported subtitle codec {s.codec}; skipped")
            continue
        target = fmt or media.native_sub_format(s)
        data = media.extract_subtitle(video, s, target)
        if not data:
            results.append(Extracted(s, None, s.lang, note="ffmpeg could not read it"))
            log(f"  {label}: could not be extracted")
            continue
        text = subs.decode_bytes(data)
        try:
            cues = subs.parse(text, target if target != "vtt" else "vtt")
        except ValueError:
            cues = []
        detected = subs.detect_lang(c.text for c in cues if c.kind == "dialogue") if cues else ""
        lang = detected or s.lang
        note = ""
        if detected and s.lang and detected != s.lang:
            note = f"tagged {s.lang} but the text is {detected}"
        if langs and lang not in langs:
            results.append(Extracted(s, None, lang, len(cues), "language not requested"))
            continue
        # Show 05.ja.srt, Show 05.en.forced.ass, Show 05.en.signs.ass ...
        parts = [video.stem, lang or "und"]
        if s.forced:
            parts.append("forced")
        if s.sdh:
            parts.append("sdh")
        base = ".".join(parts)
        if base in used:
            extra = _slug(s.title) or str(s.type_index + 1)
            base = f"{base}.{extra}"
            if base in used:
                base = f"{base}.{s.type_index + 1}"
        used.add(base)
        dest = out_dir / f"{base}.{target}"
        if dest.exists() and not overwrite:
            results.append(Extracted(s, dest, lang, len(cues), "already exists, kept (use --overwrite)"))
            log(f"  {label} -> {dest.name} already exists, left alone")
            continue
        dest.write_bytes(data)
        results.append(Extracted(s, dest, lang, len(cues), note))
        log(f"  {label} -> {dest.name} ({len(cues)} lines" + (f"; {note}" if note else "") + ")")
    return results


def videos_in(paths) -> list[Path]:
    """Expand folders (recursively) into the video files inside them."""
    out = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.suffix.lower() in VIDEO_EXTS)
        elif p.exists():
            out.append(p)
    return out
