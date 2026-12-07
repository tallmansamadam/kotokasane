"""Local companion server on 127.0.0.1 for the VLC extension and the browser extension.

Security: only loopback; the Host header must be loopback (blocks DNS rebinding); requests that
carry an Origin must come from a browser extension; everything else (VLC) must present the token
stored in server.json. A web page can therefore never drive it.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import dictionary as dictmod
from . import nlp, pipeline
from .config import VERSION, Settings, server_info
from .providers import Query
from .study import Study
from .subs import Cue, Track

JOBS: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_building: dict[str, str] = {}  # video -> job making its subtitles
_building_lock = threading.Lock()


def _job(fn) -> str:
    jid = uuid.uuid4().hex[:12]
    job = {"state": "running", "log": [], "result": None, "error": "", "started": time.time()}
    with _jobs_lock:
        JOBS[jid] = job
        # forget jobs older than an hour
        for k in [k for k, v in JOBS.items() if time.time() - v["started"] > 3600]:
            JOBS.pop(k, None)

    def run():
        try:
            job["result"] = fn(job["log"].append)
            job["state"] = "done"
        except Exception as e:
            job["error"] = f"{e}"
            job["log"].append(traceback.format_exc())
            job["state"] = "error"

    threading.Thread(target=run, daemon=True).start()
    return jid


class Handler(BaseHTTPRequestHandler):
    server_version = f"kotokasane/{VERSION}"
    settings: Settings
    token: str
    port: int
    gui = None
    study: Study

    def log_message(self, fmt, *args):  # quiet
        pass

    # ------------------------------------------------------------------------- checks

    extra_origins: tuple = ()  # tests only (the browser-extension harness page)

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return bool(origin) and (origin.split("://")[0] in ("chrome-extension", "moz-extension", "safari-web-extension")
                                 or origin in self.extra_origins)

    def _allowed(self, params: dict) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "[::1]"):
            return False
        if self.headers.get("Origin"):
            return self._origin_ok()
        token = params.get("token") or self.headers.get("X-Kotokasane-Token")
        return token == self.token

    def _send(self, code: int, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if self._origin_ok():
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204 if self._origin_ok() else 403)
        if self._origin_ok():
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Kotokasane-Token")
            self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    def _params(self) -> tuple[str, dict]:
        url = urllib.parse.urlparse(self.path)
        params = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
        if self.command == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                try:
                    params.update(json.loads(self.rfile.read(n).decode("utf-8")))
                except ValueError:
                    pass
        return url.path, params

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def _dispatch(self):
        path, p = self._params()
        if not self._allowed(p):
            self._send(403, {"error": "forbidden"})
            return
        self.server.last_used = time.time()
        fn = getattr(self, "api_" + path.strip("/").replace("/", "_"), None)
        if fn is None:
            self._send(404, {"error": "unknown endpoint"})
            return
        try:
            self._send(200, fn(p))
        except Exception as e:
            self._send(500, {"error": str(e), "trace": traceback.format_exc()[-2000:]})

    # --------------------------------------------------------------------------- API

    def api_status(self, p):
        return {"ok": True, "version": VERSION, "dictionary": dictmod.installed()}

    def api_build(self, p):
        """VLC: build (or reuse) the dual subtitle for a local video. Returns a job id."""
        video, force = p["path"], str(p.get("force", "0")) in ("1", "true")
        settings = Settings()

        def work(log):
            r = pipeline.build(video, settings, force=force, log=log)
            return {"output": r.output, "sync": r.sync, "pending": r.pending}

        return {"job": _job(work)}

    def api_job(self, p):
        job = JOBS.get(p.get("id", ""))
        if not job:
            return {"state": "missing"}
        return {"state": job["state"], "log": job["log"][-30:], "result": job["result"], "error": job["error"]}

    def api_fetch(self, p):
        """Browser: find subtitles for a title/episode, synced to the page's own subtitle track if given."""
        settings = Settings()
        tl, nl = settings["target_lang"], settings["native_lang"]
        q = Query(title=p.get("title", ""), episode=_float(p.get("episode")), season=_int(p.get("season")),
                  langs=(tl, nl))
        given = [Track([Cue(int(c["start"]), int(c["end"]), c["text"]) for c in t.get("cues", [])],
                       t.get("lang", ""), t.get("source", "page"), "page") for t in p.get("tracks", [])]

        def work(log):
            b = pipeline.Builder(settings, log=log)
            r = b.build("", query=q, given_tracks=given, write=False)
            return {"tracks": {k: v.to_json() for k, v in r.tracks.items()}, "sync": r.sync, "pending": r.pending}

        return {"job": _job(work)}

    def api_translate(self, p):
        from .translate import translate_cues

        cues = [Cue(int(c["start"]), int(c["end"]), c["text"]) for c in p.get("cues", [])]
        out, used = translate_cues(cues, p["src"], p["dst"], Settings(), job_name=p.get("name", "browser"))
        return {"cues": [{"start": c.start, "end": c.end, "text": c.text, "mt": True} for c in out], "via": used}

    def api_analyze(self, p):
        d = dictmod.shared()
        statuses = self.study.statuses()
        out = []
        for line in p.get("lines", [p.get("text", "")]):
            words = []
            for w in nlp.words(line, d):
                words.append({"text": w.text, "lemma": w.lemma, "reading": w.reading, "lemma_reading": w.lemma_reading,
                              "pos": w.pos, "parts": len(w.tokens),
                              "content": w.is_content, "status": statuses.get(w.lemma, "new"),
                              "furigana": nlp.furigana(w.text, w.reading)})
            out.append(words)
        return {"lines": out}

    def api_annotate(self, p):
        """One Japanese line (+ its English line): words with furigana/status/breakdown, and
        colour pairs linking Japanese words to English character spans."""
        from . import align, grammar, neural

        d = dictmod.shared()
        statuses = self.study.statuses()
        jp, en = p.get("jp", ""), p.get("en", "")
        reserved = p.get("reserved") or {}
        lines = jp.split("\n")
        words_per_line = [nlp.words(line, d) for line in lines]
        flat = [w for ws in words_per_line for w in ws]
        pairs, pending = [], False
        if en and p.get("match", True):
            aligner = neural.shared()  # by meaning when the model has the line, by dictionary until then
            found = aligner.get(lines, en) if aligner and not reserved else None
            pending = bool(aligner) and found is None and not aligner.failed and not reserved and not aligner.gave_up(lines, en)
            pairs = found if found is not None else align.align(flat, en, d, reserved=reserved)
        color_of = {pr.jp_index: pr.color for pr in pairs}
        out, k = [], 0
        for ws in words_per_line:
            row = []
            for w in ws:
                row.append({"text": w.text, "lemma": w.lemma, "reading": w.reading, "lemma_reading": w.lemma_reading,
                            "pos": w.pos, "parts": len(w.tokens),
                            "content": w.is_content, "status": statuses.get(w.lemma, "new"),
                            "furigana": nlp.furigana(w.text, w.reading), "color": color_of.get(k),
                            "breakdown": grammar.breakdown(w, d) if w.is_content else []})
                k += 1
            out.append(row)
        spans = [[a, b, pr.color] for pr in pairs for a, b in pr.en_spans]
        return {"lines": out, "en_spans": spans, "pending": pending}

    def api_wordinfo(self, p):
        """Hover card data: dictionary entries and each kanji with readings and stroke paths."""
        from . import grammar
        from . import kanji as kanjimod

        d = dictmod.shared()
        entries, whole = self._entries(d, p, 3)
        kdb = kanjimod.shared()
        chars = []
        for ch in dict.fromkeys(c for c in p.get("text") or p["lemma"] if nlp.KANJI.match(c)):  # kanji as highlighted
            k = kdb.get(ch) if kdb else None
            chars.append({"literal": ch, "meanings": k.meanings[:5], "on": k.on[:4], "kun": k.kun[:4],
                          "strokes": k.strokes, "grade": k.grade, "jlpt": k.jlpt, "freq": k.freq,
                          "paths": k.paths} if k else {"literal": ch})
        w = self._word(p)
        here = kanjimod.readings_in(w.text, w.reading) if w else {}
        for c in chars:
            c["here"] = list(here.get(c["literal"], ("", "")))
        return {"entries": [{"headword": e.headword, "reading": e.reading, "senses": e.senses[:4]} for e in entries],
                "register": [list(b) for b in grammar.register(w, entries)] if w else [],
                "form": bool(w and grammar.form_details(w)),
                "whole": whole, "kanji": chars, "kanji_installed": kdb is not None, "dictionary_installed": d is not None,
                "status": self.study.status(p["lemma"])}

    def api_lookup(self, p):
        d = dictmod.shared()
        if d is None:
            return {"entries": [], "error": "dictionary not installed"}
        entries, whole = self._entries(d, p, 3)
        return {"entries": [{"headword": e.headword, "reading": e.reading, "senses": e.senses[:5]} for e in entries],
                "whole": whole, "status": self.study.status(p["lemma"])}

    @staticmethod
    def _entries(d, p, limit):
        """Entries for the highlighted text (`text`, `surface_reading`, `pos`, `parts`), falling back to the
        bare lemma for older clients."""
        if d is None:
            return [], False
        if p.get("text"):
            return d.for_word(p["text"], p.get("surface_reading", ""), p["lemma"], p.get("reading", ""),
                              p.get("pos", ""), limit, int(p.get("parts", 1)))
        return d.lookup(p["lemma"], p.get("reading", ""), limit), False

    def api_word(self, p):
        self.study.set_status(p["lemma"], p["status"])
        if p["status"] == "learning" and p.get("text"):
            self.study.add_kanji_cards(p["text"], p.get("surface_reading", ""), p["lemma"], p.get("reading", ""))
        return {"ok": True}

    def api_mine(self, p):
        cid = self.study.add_card(p["lemma"], p.get("reading", ""), p.get("meaning", ""), p.get("sentence", ""),
                                  p.get("sentence_native", ""), p.get("url", ""), int(p.get("time", 0)),
                                  int(p.get("time", 0)), tag="mt" if p.get("mt") else "")
        return {"ok": True, "card": cid}

    # ---- Jellyfin overlay (the plugin adds `path`: the file that client is playing)

    @staticmethod
    def _word(p):
        """The word the client points at: `index` counts the words of all lines of `jp`, as /annotate lists them."""
        if p.get("jp") is None or p.get("index") is None:
            return None
        d = dictmod.shared()
        flat = [w for line in p["jp"].split("\n") for w in nlp.words(line, d)]
        k = int(p["index"])
        return flat[k] if 0 <= k < len(flat) else None

    def api_session_load(self, p):
        """Finished subtitles for a video; with `build`, start making them when there are none."""
        from . import neural, subs

        video, settings = str(p["path"]), Settings()
        hit = pipeline.cached(video)
        if hit is None or not hit.tracks:
            if not p.get("build"):
                return {"state": "none"}
            with _building_lock:
                jid = _building.get(video)
                if jid is None or JOBS.get(jid, {}).get("state") != "running":
                    jid = _building[video] = _job(lambda log: len(pipeline.build(video, settings, log=log).tracks))
            return {"state": "building", "job": jid}
        out = {}
        for slot, lang in (("tl", settings["target_lang"]), ("nl", settings["native_lang"])):
            t = hit.tracks.get(lang)
            cues = t.cues if t else []
            out[slot] = subs.speech_only(cues) if settings.get("hide_sound_captions", True) else cues
        aligner = neural.shared()
        if aligner is not None:
            aligner.prepare(neural.episode_lines(out["tl"], out["nl"], int(p.get("at", 0))))
        return {"state": "ready", **{slot: [{"start": int(c.start), "end": int(c.end), "text": c.text, "kind": c.kind, "mt": c.mt}
                                            for c in sorted(cues, key=lambda c: c.start)] for slot, cues in out.items()}}

    def api_session_card(self, p):
        """`what`: learn (status + sentence card + kanji cards), card, kanji or form, for one word on screen."""
        from . import clips, grammar, media

        w, settings = self._word(p), Settings()
        if w is None:
            return {"error": "word not found"}
        what, video, start, end = p["what"], str(p["path"]), int(p["start"]), int(p["end"])
        mt, sentence, native = bool(p.get("mt")), p["sentence"].replace("\n", " "), p.get("en", "")
        d = dictmod.shared()
        entries, whole = d.for_word(w.text, w.reading, w.lemma, w.lemma_reading, w.pos, 3, len(w.tokens)) if d else ([], False)
        stem = self.study.media_dir() / f"ds_{pipeline.video_key(video)}_{start}"
        audio, image = stem.with_suffix(".mp3"), stem.with_suffix(".jpg")

        def cut(*files):
            clips.save(video, start, end, *files, stream=lambda: media.pick_audio(media.probe(video)[0], settings["target_lang"]),
                       voice_only=settings.get("voice_only_cards", True))

        said = []
        if what == "learn":
            self.study.set_status(w.lemma, "learning")
            said.append("Learning")
        if what in ("learn", "card"):
            if mt and not settings["mine_from_mt"]:
                said.append("no sentence card: this line is machine translated")
            else:
                cid = self.study.add_card(entries[0].headword if whole and entries else w.lemma,
                                          entries[0].reading if entries else w.lemma_reading,
                                          entries[0].short(3) if entries else "", sentence, native, video, start, end,
                                          str(audio), str(image), "mt" if mt else "")
                cut(audio, image)
                said.append(f"Added card #{cid}")
        if what == "kanji" or what == "learn" and nlp.KANJI.search(w.text):
            done = self.study.add_kanji_cards(w.text, w.reading, w.lemma, w.lemma_reading)
            said.append("Kanji data not installed" if done is None else f"Kanji added: {' '.join(done[0])}" if done[0]
                        else f"Kanji already in your cards: {' '.join(done[1])}" if done[1] else "No kanji data for these")
        if what == "form":
            details = grammar.form_details(w)
            if details:
                info = {"parts": [(a, g) for a, g, _ in details], "notes": [n for _, _, n in details if n],
                        "breakdown": grammar.breakdown(w, d), "register": [b[0] for b in grammar.register(w, entries)]}
                self.study.add_form_card(w.text, w.lemma, entries[0].short(2) if entries else "", info, sentence, native,
                                         video, start, end, str(audio), "mt" if mt else "")
                cut(audio)
                said.append(f"Form card: {w.text}")
            else:
                said.append("Nothing conjugated here")
        return {"ok": True, "message": " · ".join(said), "status": self.study.status(w.lemma)}

    def api_say(self, p):
        from . import tts

        ok = not os.environ.get("KOTOKASANE_NO_AUDIO") and tts.speaker().wait_ready(3)
        if ok:
            tts.speaker().say(str(p.get("text", ""))[:60])
        return {"ok": bool(ok)}

    def api_quit(self, p):
        """The app window takes over from the background service."""
        leave = self.gui is None and not _working()
        if leave:
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        return {"ok": leave}

    def api_open(self, p):
        """VLC: continue this video in the study player at the same time."""
        video, t = p["path"], int(float(p.get("time", 0)) * 1000)
        if self.gui is not None:
            self.gui.call(lambda: (self.gui.deiconify(), self.gui.lift(), self.gui.open_video(video, t)))
        else:
            import subprocess

            info = server_info()
            subprocess.Popen(info["launch"][:-1] + ["play", video, "--time", str(t / 1000)])
        return {"ok": True}


def _float(v):
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def _int(v):
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


def make_server(settings: Settings | None = None, port: int | None = None, gui=None,
                extra_origins: tuple = ()) -> ThreadingHTTPServer:
    info = server_info()
    port = info["port"] if port is None else port
    handler = type("H", (Handler,), {"settings": settings or Settings(), "token": info["token"], "port": port,
                                     "gui": gui, "study": Study(), "extra_origins": tuple(extra_origins)})
    return _Server(("127.0.0.1", port), handler)


class _Server(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"  # on Windows it would let two copies share the port
    daemon_threads = True
    last_used = 0.0


def _code_stamp() -> float:
    return max(f.stat().st_mtime for f in Path(__file__).parent.glob("*.py"))


def _working() -> bool:
    from . import clips

    return clips.busy() or any(j["state"] == "running" for j in list(JOBS.values()))


def _stop_when_stale(srv: _Server, idle_s: float = 1800, every_s: float = 20):
    """Background service: leave when unused, or when Kotokasane was updated (the next request starts the new code)."""
    started = _code_stamp()
    srv.last_used = time.time()
    while True:
        time.sleep(every_s)
        if not _working() and (time.time() - srv.last_used > idle_s or _code_stamp() != started):
            srv.shutdown()
            return


def serve(port: int | None = None):
    srv = make_server(port=port)
    if sys.stdout is not None:  # pythonw has none
        print(f"kotokasane server on http://127.0.0.1:{srv.server_address[1]} (Ctrl+C to stop)")
    threading.Thread(target=_stop_when_stale, args=(srv,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def _take_over():
    """Ask a background service already on our port to leave."""
    import urllib.request

    info = server_info()
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{info['port']}/quit", b"{}",
                                                      {"X-Kotokasane-Token": info["token"]}), timeout=2).read()
        time.sleep(0.7)
    except OSError:
        pass  # nothing running (or an app window, which stays)


def serve_in_thread(settings: Settings, gui=None) -> ThreadingHTTPServer:
    try:
        srv = make_server(settings, gui=gui)
    except OSError:
        _take_over()
        srv = make_server(settings, gui=gui)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
