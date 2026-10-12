"""Write the finished subtitles back into video files.

- hardsub: `<video>.dual-hardsub.mp4`, Japanese and English burned into the picture (plays the
  same everywhere: phone, TV, any player). Re-encodes the video, on the GPU when NVENC is there.
- softsub: `<video>.dual.mkv`, the original video and audio copied untouched plus three
  subtitle tracks: Japanese SRT, English SRT, and both languages in one styled track (default).
  Players with a "secondary subtitle" option (mpv, PotPlayer, VLC 4) can show the two SRTs
  independently; everything else shows the combined track.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from . import dual, media, subs
from .config import Settings
from .subs import Track

LANG3 = {"ja": "jpn", "en": "eng", "zh": "chi", "ko": "kor", "es": "spa", "fr": "fre", "de": "ger",
         "pt": "por", "it": "ita", "ru": "rus"}
LANG_LABEL = {"ja": "日本語", "en": "English", "zh": "中文", "ko": "한국어", "es": "Español", "fr": "Français",
              "de": "Deutsch", "pt": "Português", "it": "Italiano", "ru": "Русский"}
MP4_AUDIO_OK = {"aac", "mp3", "ac3", "eac3", "alac", "opus", "flac"}


def _write_subs(tmp: Path, target: Track | None, native: Track | None, settings: Settings, aspect: float):
    files = {}
    for key, t in (("tl", target), ("nl", native)):
        if t is not None and t.cues:
            p = tmp / f"{key}.srt"
            p.write_text(subs.write_srt(dual.filter_cues(t, settings)), "utf-8")
            files[key] = p
    p = tmp / "dual.ass"
    p.write_text(dual.write_ass(target, native, settings, aspect=aspect), "utf-8")
    files["dual"] = p
    return files


def _ordered_audio(streams: list[media.Stream], lang: str) -> list[media.Stream]:
    audio = [s for s in streams if s.kind == "audio"]
    return sorted(audio, key=lambda s: (s.lang != lang, s.type_index))


def _run_ffmpeg(args: list[str], duration_s: float, progress, cwd=None) -> tuple[bool, str]:
    """Run ffmpeg with -progress, reporting 0..1. Returns (ok, last stderr lines)."""
    proc = subprocess.Popen(args + ["-progress", "pipe:1", "-nostats"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, cwd=cwd, creationflags=media.NO_WINDOW, text=True,
                            encoding="utf-8", errors="replace")
    err_lines: list[str] = []

    def read_err():
        for line in proc.stderr:
            err_lines.append(line.rstrip())
            del err_lines[:-30]

    import threading

    t = threading.Thread(target=read_err, daemon=True)
    t.start()
    for line in proc.stdout:
        if line.startswith("out_time_us=") and duration_s and progress:
            try:
                progress(min(1.0, int(line.split("=")[1]) / 1e6 / duration_s))
            except ValueError:
                pass
    proc.wait()
    t.join(timeout=2)
    return proc.returncode == 0, "\n".join(err_lines[-12:])


def softsub(video, target: Track | None, native: Track | None, settings: Settings, out: Path,
            log=print, progress=None) -> Path:
    streams, duration = media.probe(video)
    vstream = next((s for s in streams if s.kind == "video"), None)
    aspect = (vstream.aspect if vstream and vstream.aspect else 16 / 9)
    tl, nl = settings["target_lang"], settings["native_lang"]
    with tempfile.TemporaryDirectory() as tmp:
        files = _write_subs(Path(tmp), target, native, settings, aspect)
        args = [media.ffmpeg_path(), "-v", "error", "-y", "-i", str(video)]
        order = [k for k in ("tl", "nl", "dual") if k in files]
        for k in order:
            args += ["-i", str(files[k])]
        args += ["-map", "0:v:0"]
        audio = _ordered_audio(streams, tl)
        for a in audio:
            args += ["-map", f"0:a:{a.type_index}"]
        args += ["-map", "0:t?"]  # fonts attached to the original mkv
        for i in range(len(order)):
            args += ["-map", f"{i + 1}:0"]
        args += ["-c", "copy"]
        for i, k in enumerate(order):
            lang = tl if k == "tl" else nl if k == "nl" else tl
            title = (LANG_LABEL.get(tl, tl) + " + " + LANG_LABEL.get(nl, nl)) if k == "dual" else LANG_LABEL.get(lang, lang)
            args += [f"-c:s:{i}", "ass" if k == "dual" else "srt",
                     f"-metadata:s:s:{i}", f"language={LANG3.get(lang, lang)}",
                     f"-metadata:s:s:{i}", f"title={title}",
                     f"-disposition:s:{i}", "default" if k == "dual" else "0"]
        for i, a in enumerate(audio):
            args += [f"-disposition:a:{i}", "default" if i == 0 else "0"]
        args.append(str(out))
        log(f"Writing {out.name} (video and audio copied, {len(order)} subtitle tracks)...")
        ok, err = _run_ffmpeg(args, duration, progress)
        if not ok:
            raise RuntimeError(f"ffmpeg failed:\n{err}")
    return out


def _encoder_args(prefer_gpu: bool) -> list[list[str]]:
    gpu = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "23", "-b:v", "0", "-pix_fmt", "yuv420p"]
    cpu = ["-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p"]
    return [gpu, cpu] if prefer_gpu else [cpu]


def hardsub(video, target: Track | None, native: Track | None, settings: Settings, out: Path,
            log=print, progress=None, prefer_gpu: bool = True) -> Path:
    streams, duration = media.probe(video)
    vstream = next((s for s in streams if s.kind == "video"), None)
    aspect = (vstream.aspect if vstream and vstream.aspect else 16 / 9)
    tl = settings["target_lang"]
    audio = _ordered_audio(streams, tl)
    with tempfile.TemporaryDirectory() as tmp:
        files = _write_subs(Path(tmp), target, native, settings, aspect)
        # Run inside the temp folder so the filter argument is a bare file name: Windows paths
        # (drive colons, backslashes) need fragile escaping inside ffmpeg filter strings.
        vf = "subtitles=dual.ass"
        base = [media.ffmpeg_path(), "-v", "error", "-y", "-i", str(video), "-map", "0:v:0"]
        for a in audio:
            base += ["-map", f"0:a:{a.type_index}"]
        acodec = ["-c:a", "copy"] if all(a.codec in MP4_AUDIO_OK for a in audio) else ["-c:a", "aac", "-b:a", "192k"]
        for i, a in enumerate(audio):
            acodec += [f"-metadata:s:a:{i}", f"language={LANG3.get(a.lang, a.lang or 'und')}",
                       f"-disposition:a:{i}", "default" if i == 0 else "0"]
        last_err = ""
        for enc in _encoder_args(prefer_gpu):
            name = "GPU (NVENC)" if "h264_nvenc" in enc else "CPU (x264)"
            log(f"Burning subtitles into {out.name} with {name}...")
            args = base + ["-vf", vf] + enc + acodec + ["-movflags", "+faststart", str(out)]
            ok, err = _run_ffmpeg(args, duration, progress, cwd=tmp)
            if ok:
                return out
            last_err = err
            log(f"  {name} encoder failed, trying the next one")
        raise RuntimeError(f"ffmpeg failed:\n{last_err}")


def export(video, target: Track | None, native: Track | None, settings: Settings, out_dir=None,
           do_hardsub: bool = True, do_softsub: bool = True, log=print, progress=None,
           prefer_gpu: bool = True) -> dict[str, Path]:
    video = Path(video)
    folder = Path(out_dir) if out_dir else video.parent
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"\s+$", "", video.stem)
    results = {}
    steps = [s for s, on in (("softsub", do_softsub), ("hardsub", do_hardsub)) if on]
    for n, step in enumerate(steps):
        # softsub is a quick copy; give it 5% of the bar when both run
        lo, hi = (0.0, 0.05) if step == "softsub" and len(steps) == 2 else ((0.05, 1.0) if len(steps) == 2 else (0, 1))
        prog = (lambda f, lo=lo, hi=hi: progress(lo + (hi - lo) * f)) if progress else None
        if step == "softsub":
            results["softsub"] = softsub(video, target, native, settings, folder / f"{stem}.dual.mkv", log, prog)
        else:
            results["hardsub"] = hardsub(video, target, native, settings, folder / f"{stem}.dual-hardsub.mp4", log,
                                         prog, prefer_gpu)
    return results
