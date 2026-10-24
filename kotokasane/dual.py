"""Write two tracks as one dual-language subtitle.

ASS is the primary output: each language keeps its own events and therefore its own original
timing (no re-segmenting, so nothing gets rounded or split). libass (VLC, mpv, MPC) stacks
overlapping events automatically. The SRT/VTT fallbacks for players without ASS support have to
merge both languages into shared time segments; those are cut at every cue boundary so neither
language is ever shown early or late.
"""

from __future__ import annotations

from dataclasses import replace

from . import subs
from .config import Settings
from .subs import Cue, Track, fmt_ass_time, fmt_srt_time, fmt_vtt_time, strip_sdh

# ASS colours are &HAABBGGRR
WHITE, GREY = "&H00FFFFFF", "&H00DCDCDC"
MT_JA, MT_EN = "&H00FFD9A6", "&H009FE4FF"  # light blue / light amber: "machine translated"


def filter_cues(track: Track | None, settings: Settings) -> list[Cue]:
    if track is None:
        return []
    out = []
    for c in subs.mark_sounds([replace(c) for c in track.cues]):  # also for tracks cached before "sound" existed
        if c.kind == "sign" and not settings["include_signs"]:
            continue
        if c.kind == "song" and not settings["include_songs"]:
            continue
        hide = settings["hide_sound_captions"]
        if c.kind == "sound" and hide:
            continue
        text = strip_sdh(c.text) if settings["strip_sdh"] or (hide and c.kind == "dialogue") else c.text
        if text:
            out.append(Cue(c.start, c.end, text, c.style, c.kind, c.mt))
    return out


def _ass_text(text: str) -> str:
    return text.replace("{", "｛").replace("}", "｝").replace("\n", "\\N")


def write_ass(target: Track | None, native: Track | None, settings: Settings, aspect: float = 16 / 9) -> str:
    """`aspect`: the video's width/height. PlayRes must match it or libass stretches glyphs
    sideways on 4:3 video when the subtitles are burned in."""
    split = settings["layout"] == "split"
    ja_font, en_font = settings["ja_font"], settings["en_font"]
    ja_size, en_size = int(settings["ja_size"]), int(settings["en_size"])
    ja_margin = 40 if split else 40 + int(en_size * 2.4)
    en_align = 8 if split else 2
    fmt = ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
           "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
           "Alignment, MarginL, MarginR, MarginV, Encoding")

    def style(name, font, size, colour, align, margin, bold=0, italic=0, outline=3.5):
        return (f"Style: {name},{font},{size},{colour},&H000000FF,&H00101010,&H90000000,{bold},{italic},0,0,"
                f"100,100,0,0,1,{outline},1.2,{align},80,80,{margin},1")

    lines = [
        "[Script Info]", "; written by kotokasane - target language uses the TL styles, native the NL styles",
        "ScriptType: v4.00+", f"PlayResX: {round(1080 * aspect)}", "PlayResY: 1080", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "YCbCr Matrix: None", "",
        "[V4+ Styles]", fmt,
        style("TL", ja_font, ja_size, WHITE, 2, ja_margin, bold=-1),
        style("TL-MT", ja_font, ja_size, MT_JA, 2, ja_margin, bold=-1),
        style("TL-Sign", ja_font, int(ja_size * 0.75), WHITE, 8, 40),
        style("TL-Ruby", ja_font, round(ja_size * 0.5), WHITE, 2, 0, bold=-1, outline=2.2),
        style("TL-Ruby-MT", ja_font, round(ja_size * 0.5), MT_JA, 2, 0, bold=-1, outline=2.2),
        style("NL", en_font, en_size, GREY, en_align, 40, outline=2.5),
        style("NL-MT", en_font, en_size, MT_EN, en_align, 40, italic=-1, outline=2.5),
        style("NL-Sign", en_font, int(en_size * 0.8), GREY, 8, 40 + ja_size, outline=2.5),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    play_w = round(1080 * aspect)
    ruby_done = False
    tl_cues = filter_cues(target, settings)
    if settings.get("ass_furigana", True) and target is not None and target.lang in ("ja", "") and tl_cues:
        from . import asslayout
        from . import dictionary as dictmod

        try:
            ruby = asslayout.layout_ruby_events(
                [c for c in tl_cues if c.kind != "sign"], "TL", "TL-MT", "TL-Ruby", "TL-Ruby-MT", ja_font, ja_size,
                True, play_w, 1080, ja_margin, 80, dictionary=dictmod.shared(), fmt_time=fmt_ass_time)
        except Exception:  # font tools missing, unreadable font: plain lines are still fine
            ruby = []
        if ruby:
            events += ruby
            ruby_done = True
    for track, prefix, layer in ((target, "TL", 1), (native, "NL", 0)):
        for c in filter_cues(track, settings):
            if prefix == "TL" and ruby_done and c.kind != "sign":
                continue
            st = f"{prefix}-Sign" if c.kind == "sign" else (f"{prefix}-MT" if c.mt else prefix)
            events.append((c.start, layer, f"Dialogue: {layer},{fmt_ass_time(c.start)},{fmt_ass_time(c.end)},"
                                           f"{st},,0,0,0,,{_ass_text(c.text)}"))
    events.sort(key=lambda e: (e[0], -e[1]))
    lines.extend(e[2] for e in events)
    return "\n".join(lines) + "\n"


def merge_segments(target: list[Cue], native: list[Cue], min_ms: int = 80) -> list[tuple[int, int, list[Cue], list[Cue]]]:
    """Cut the timeline at every cue boundary; each segment lists which cues are visible."""
    bounds = sorted({t for c in target + native for t in (c.start, c.end)})
    segs = []
    for a, b in zip(bounds, bounds[1:]):
        ta = [c for c in target if c.start <= a and c.end >= b]
        na = [c for c in native if c.start <= a and c.end >= b]
        if not ta and not na:
            continue
        if segs and segs[-1][1] == a and [id(x) for x in segs[-1][2]] == [id(x) for x in ta] \
                and [id(x) for x in segs[-1][3]] == [id(x) for x in na]:
            segs[-1] = (segs[-1][0], b, ta, na)
        else:
            segs.append((a, b, ta, na))
    # Absorb slivers (two cues ending a few ms apart) into the previous segment.
    out = []
    for s in segs:
        if out and s[1] - s[0] < min_ms and out[-1][1] == s[0]:
            out[-1] = (out[-1][0], s[1], out[-1][2], out[-1][3])
        else:
            out.append(s)
    return out


def write_merged_srt(target: Track | None, native: Track | None, settings: Settings, vtt: bool = False) -> str:
    t, n = filter_cues(target, settings), filter_cues(native, settings)
    out = ["WEBVTT\n"] if vtt else []
    fmt = fmt_vtt_time if vtt else fmt_srt_time
    for i, (a, b, ta, na) in enumerate(merge_segments(t, n), 1):
        body = [c.text for c in ta]
        for c in na:
            body.append(f'<font color="#{"FFE49F" if c.mt else "DCDCDC"}">{c.text}</font>' if not vtt else c.text)
        head = "" if vtt else f"{i}\n"
        out.append(f"{head}{fmt(a)} --> {fmt(b)}\n" + "\n".join(body) + "\n")
    return "\n".join(out)
