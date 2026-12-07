"""Command line: `python -m kotokasane <command>` (or `kotokasane <command>` once installed)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import dual, handoff, subs, timing
from .config import Settings, VERSION


def _settings(args) -> Settings:
    s = Settings()
    if getattr(args, "sync", None):
        s["sync"] = args.sync
    if getattr(args, "translator", None):
        s["translators"] = [args.translator]
    if getattr(args, "asr", None):
        s["asr"] = args.asr
    return s


def cmd_build(args):
    from .pipeline import build
    from .providers import Query

    s = _settings(args)
    extra = {}
    if args.ja:
        extra[s["target_lang"]] = args.ja
    if args.en:
        extra[s["native_lang"]] = args.en
    query = None
    if args.title or args.episode is not None:
        query = Query.from_video(args.video, (s["target_lang"], s["native_lang"]))
        query.title = args.title or query.title
        query.episode = args.episode if args.episode is not None else query.episode
    log = (lambda m: None) if args.json else (lambda m: print(m, flush=True))
    r = build(args.video, s, force=args.force or bool(extra) or query is not None, log=log,
              online=not args.offline, extra_files=extra, query=query, out_dir=args.out_dir)
    if args.json:
        print(json.dumps({"output": r.output, "sync": r.sync, "pending": r.pending, "log": r.log}, ensure_ascii=False))
    elif r.pending:
        print("\nPending manual translations:")
        for p in r.pending:
            print(" ", p)
            print("   ", handoff.instructions(Path(p)).replace("\n", "\n    "))


def cmd_merge(args):
    s = _settings(args)
    ja = subs.load(args.target) if args.target else None
    en = subs.load(args.native) if args.native else None
    out = Path(args.output)
    if out.suffix.lower() == ".srt":
        out.write_text(dual.write_merged_srt(ja, en, s), "utf-8")
    elif out.suffix.lower() == ".vtt":
        out.write_text(dual.write_merged_srt(ja, en, s, vtt=True), "utf-8")
    else:
        out.write_text(dual.write_ass(ja, en, s), "utf-8-sig")
    print(f"Wrote {out}")


def cmd_sync(args):
    from . import media
    import numpy as np

    track = subs.load(args.subtitle)
    ref_path = Path(args.to)
    if ref_path.suffix.lower() in (".srt", ".ass", ".ssa", ".vtt"):
        ref_track = subs.load(ref_path)
        d = ref_track.dialogue()
        ref = timing.activity(d, max(c.end for c in d) // timing.RES + 1)
        onsets, lead = np.array(sorted(c.start for c in d)), 0
    else:
        streams, _ = media.probe(ref_path)
        stream = media.pick_audio(streams, args.audio_lang)
        ref = None
        try:
            from .asr import _decode_16k

            ref = timing.neural_speech_signal(_decode_16k(ref_path, stream))
            lag = timing.NEURAL_ONSET_LAG_MS
        except Exception:
            ref = None
        if ref is None:
            audio = media.load_audio(ref_path, stream)
            if audio is None:
                sys.exit("could not read audio from " + str(ref_path))
            ref, lag = timing.speech_signal(*audio), timing.ONSET_LAG_MS
        onsets, lead = timing.speech_onsets(ref, lag_ms=lag), 100
    cues, res = timing.align(track.cues, ref, onsets=onsets, lead_ms=lead, piecewise=not args.no_split)
    print(res.describe())
    out = Path(args.output or Path(args.subtitle).with_suffix(".synced" + Path(args.subtitle).suffix))
    if out.suffix.lower() == ".ass":
        tmp = Settings()
        out.write_text(dual.write_ass(subs.Track(cues, track.lang), None, tmp), "utf-8-sig")
    else:
        out.write_text(subs.write_vtt(cues) if out.suffix.lower() == ".vtt" else subs.write_srt(cues), "utf-8")
    print(f"Wrote {out}")


def cmd_translate(args):
    from .translate import NeedsHandoff, translate_cues

    s = _settings(args)
    track = subs.load(args.subtitle)
    src = args.source or track.lang or "en"
    cues = [c for c in track.cues if c.kind != "sign"]
    try:
        out, used = translate_cues(cues, src, args.to, s, job_name=Path(args.subtitle).stem)
    except NeedsHandoff as h:
        print(handoff.instructions(h.job_path))
        print(f"Job file: {h.job_path}")
        return
    dest = Path(args.output or Path(args.subtitle).with_name(f"{Path(args.subtitle).stem}.{args.to}.srt"))
    dest.write_text(subs.write_srt(out), "utf-8")
    print(f"Wrote {dest} ({len(out)} lines via {used})")


def cmd_handoff(args):
    if args.action == "export":
        track = subs.load(args.file)
        src = args.source or track.lang or "en"
        cues = [c for c in track.cues if c.kind != "sign"]
        job = handoff.export_job(cues, src, args.to, args.name or Path(args.file).stem)
        print(handoff.instructions(job))
        print(f"Job file: {job}")
    elif args.action == "import":
        cues, problems = handoff.import_job(Path(args.file))
        for p in problems:
            print("warning:", p)
        dest = Path(args.output or Path(args.file).with_suffix(".timed.srt"))
        dest.write_text(subs.write_srt(cues), "utf-8")
        print(f"Wrote {dest} ({len(cues)} cues, timing taken from the job)")
    else:
        from .config import handoff_dir

        for meta in sorted(handoff_dir().glob("*.job.json")):
            info = json.loads(meta.read_text("utf-8"))
            answer = meta.with_name(info["answer"])
            state = "done" if answer.exists() else "waiting"
            print(f"[{state}] {meta.name.replace('.job.json', '.srt')} -> {info['answer']} ({len(info['cues'])} lines)")


def cmd_search(args):
    from .providers import Query, anilist_lookup, build_providers

    s = Settings()
    q = Query.from_video(args.video, (s["target_lang"], s["native_lang"])) if args.video else Query()
    if args.title:
        q.title = args.title
    if args.episode is not None:
        q.episode = args.episode
    q.anilist_id, q.aliases = anilist_lookup(q.title)
    print(f"{q.title} ep {q.episode} aliases={q.aliases[:4]}")
    for p in build_providers(s):
        for c in p.search(q):
            print(f"  {c.score:4.2f} {c.lang:3} {c.label()}")


def cmd_serve(args):
    from .server import serve

    serve(port=args.port)


def cmd_gui(args):
    from .gui import main as gui_main

    gui_main(args.video)


def cmd_play(args):
    from .gui import main as gui_main

    gui_main(args.video, start_ms=int(args.time * 1000) if args.time else 0, tab="player")


def cmd_align_model(args):
    from . import neural

    neural.download()


def cmd_align_worker(args):
    from . import neural

    neural.worker()


def cmd_install_jellyfin(args):
    from .install import install_jellyfin

    print(install_jellyfin())


def cmd_install_shortcuts(args):
    from .install import install_shortcuts

    print(install_shortcuts())


def cmd_install_vlc(args):
    from .install import install_vlc

    print(install_vlc())


def cmd_transcribe(args):
    from . import asr

    if not asr.available():
        sys.exit("speech recognition needs: pip install faster-whisper")
    last = [-1]

    def progress(f):
        pct = int(f * 100)
        if pct >= last[0] + 5:
            last[0] = pct
            print(f"  {pct}%", flush=True)

    t = asr.transcribe(args.video, args.model, args.device, log=lambda m: print(m, flush=True), progress=progress)
    out = Path(args.output or Path(args.video).with_suffix(".ja.srt"))
    out.write_text(subs.write_srt(t.cues), "utf-8")
    print(f"Wrote {out}")


def cmd_extract(args):
    from .extract import extract, videos_in

    vids = videos_in(args.videos)
    if not vids:
        sys.exit("no video files found")
    langs = set(args.lang) if args.lang else None
    total = 0
    for v in vids:
        print(v.name)
        done = extract(v, args.out_dir, args.format or "", langs, args.overwrite, log=print)
        total += sum(1 for d in done if d.path and not d.note.startswith("already"))
    print(f"Extracted {total} subtitle file(s) from {len(vids)} video(s)")


def cmd_export(args):
    from .export import export
    from .pipeline import build

    s = _settings(args)
    r = build(args.video, s, log=lambda m: print(m, flush=True))
    tl, nl = s["target_lang"], s["native_lang"]
    if not r.tracks:
        sys.exit("no subtitles to export")
    last = [-1]

    def progress(f):
        pct = int(f * 100)
        if pct >= last[0] + 5:
            last[0] = pct
            print(f"  {pct}%", flush=True)

    out = export(args.video, r.tracks.get(tl), r.tracks.get(nl), s, args.out_dir, not args.no_hardsub,
                 not args.no_softsub, log=lambda m: print(m, flush=True), progress=progress, prefer_gpu=not args.cpu)
    for kind, path in out.items():
        print(f"{kind}: {path}")


def cmd_dict(args):
    from . import dictionary

    if args.action == "download":
        dictionary.download(progress=lambda m: print(m, flush=True))
    elif args.action == "kanji":
        from . import kanji

        kanji.download(progress=lambda m: print(m, flush=True))
    elif args.action == "lookup":
        d = dictionary.Dictionary()
        for e in d.lookup(args.word):
            print(e.headword, e.reading, "|", "; ".join(e.glosses()[:4]))


def main(argv=None):
    p = argparse.ArgumentParser(prog="kotokasane", description="Dual Japanese/English subtitles for study")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd")

    b = sub.add_parser("build", help="find, sync and merge subtitles for a video")
    b.add_argument("video")
    b.add_argument("--ja", help="use this target-language subtitle file")
    b.add_argument("--en", help="use this native-language subtitle file")
    b.add_argument("--title")
    b.add_argument("--episode", type=float)
    b.add_argument("--sync", choices=["auto", "audio", "reference", "none"])
    b.add_argument("--translator", choices=["claude", "deepl", "google", "manual"])
    b.add_argument("--asr", choices=["fallback", "always", "off"],
                   help="transcribe the Japanese audio: when no subs are found (default), always, or never")
    b.add_argument("--offline", action="store_true", help="only local and embedded subtitles")
    b.add_argument("--force", action="store_true", help="ignore the cache")
    b.add_argument("--out-dir", help="write the .ass here instead of next to the video")
    b.add_argument("--json", action="store_true")
    b.set_defaults(fn=cmd_build)

    m = sub.add_parser("merge", help="merge two subtitle files into one dual subtitle")
    m.add_argument("target", help="Japanese subtitle")
    m.add_argument("native", nargs="?", help="English subtitle")
    m.add_argument("-o", "--output", required=True, help=".ass (recommended), .srt or .vtt")
    m.set_defaults(fn=cmd_merge)

    sy = sub.add_parser("sync", help="re-time a subtitle file to a video (audio) or reference subtitle")
    sy.add_argument("subtitle")
    sy.add_argument("--to", required=True, help="video file, or subtitle known to be in sync")
    sy.add_argument("--audio-lang", default="ja")
    sy.add_argument("--no-split", action="store_true", help="single offset only")
    sy.add_argument("-o", "--output")
    sy.set_defaults(fn=cmd_sync)

    t = sub.add_parser("translate", help="translate a subtitle file, keeping its timing")
    t.add_argument("subtitle")
    t.add_argument("--to", required=True)
    t.add_argument("--source")
    t.add_argument("--translator", choices=["claude", "deepl", "google", "manual"])
    t.add_argument("-o", "--output")
    t.set_defaults(fn=cmd_translate)

    h = sub.add_parser("handoff", help="translate through a Claude chat instead of an API")
    h.add_argument("action", choices=["export", "import", "list"])
    h.add_argument("file", nargs="?")
    h.add_argument("--to", default="ja")
    h.add_argument("--source")
    h.add_argument("--name")
    h.add_argument("-o", "--output")
    h.set_defaults(fn=cmd_handoff)

    se = sub.add_parser("search", help="list subtitle candidates")
    se.add_argument("video", nargs="?")
    se.add_argument("--title")
    se.add_argument("--episode", type=float)
    se.set_defaults(fn=cmd_search)

    sv = sub.add_parser("serve", help="local companion server for VLC and the browser extension")
    sv.add_argument("--port", type=int)
    sv.set_defaults(fn=cmd_serve)

    g = sub.add_parser("gui", help="open the app")
    g.add_argument("video", nargs="?")
    g.set_defaults(fn=cmd_gui)

    pl = sub.add_parser("play", help="open a video in the study player")
    pl.add_argument("video")
    pl.add_argument("--time", type=float, help="start position in seconds")
    pl.set_defaults(fn=cmd_play)

    am = sub.add_parser("align-model", help="install the word-alignment model (better colour matching, 1.1 GB download)")
    am.set_defaults(fn=cmd_align_model)
    aw = sub.add_parser("align-worker")  # started by the app
    aw.set_defaults(fn=cmd_align_worker)

    isc = sub.add_parser("install-shortcuts", help="desktop and Start menu shortcuts (Windows)")
    isc.set_defaults(fn=cmd_install_shortcuts)
    ij = sub.add_parser("install-jellyfin", help="add the study overlay to Jellyfin's player (browser and Desktop)")
    ij.set_defaults(fn=cmd_install_jellyfin)

    iv = sub.add_parser("install-vlc", help="install the VLC extension")
    iv.set_defaults(fn=cmd_install_vlc)

    tr = sub.add_parser("transcribe", help="make a Japanese .srt from the video's Japanese audio")
    tr.add_argument("video")
    tr.add_argument("--model", default="kotoba", help="kotoba (default), large-v3, medium, small")
    tr.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    tr.add_argument("-o", "--output")
    tr.set_defaults(fn=cmd_transcribe)

    ex = sub.add_parser("extract", help="save the subtitle tracks inside video files as .srt/.ass files")
    ex.add_argument("videos", nargs="+", help="video files or folders")
    ex.add_argument("--format", choices=["srt", "ass", "vtt"], help="convert (default: ASS stays ASS, rest SRT)")
    ex.add_argument("--lang", action="append", help="only these languages, e.g. --lang ja --lang en")
    ex.add_argument("--out-dir", help="write here instead of next to each video")
    ex.add_argument("--overwrite", action="store_true")
    ex.set_defaults(fn=cmd_extract)

    xp = sub.add_parser("export", help="burn both languages into a copy of the video, and/or make an mkv "
                                       "carrying both subtitle tracks")
    xp.add_argument("video")
    xp.add_argument("--no-hardsub", action="store_true", help="skip the burned-in .mp4")
    xp.add_argument("--no-softsub", action="store_true", help="skip the dual-track .mkv")
    xp.add_argument("--cpu", action="store_true", help="encode with x264 instead of the GPU")
    xp.add_argument("--out-dir", help="write here instead of next to the video")
    xp.set_defaults(fn=cmd_export)

    d = sub.add_parser("dict", help="Japanese dictionary (JMdict)")
    d.add_argument("action", choices=["download", "kanji", "lookup"],
                   help="download: JMdict; kanji: KANJIDIC2 + KanjiVG stroke order; lookup WORD")
    d.add_argument("word", nargs="?")
    d.set_defaults(fn=cmd_dict)

    args = p.parse_args(argv)
    from .media import native_path

    for attr in ("video", "subtitle", "to", "target", "native", "file", "ja", "en", "output", "out_dir"):
        if isinstance(getattr(args, attr, None), str):
            setattr(args, attr, native_path(getattr(args, attr)))
    if isinstance(getattr(args, "videos", None), list):
        args.videos = [native_path(v) for v in args.videos]
    if sys.stdout is not None and sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":  # pythonw: no stdout
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    if not getattr(args, "fn", None):
        cmd_gui(argparse.Namespace(video=None))
        return
    args.fn(args)


if __name__ == "__main__":
    main()
