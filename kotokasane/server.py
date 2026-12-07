"""Local companion server on 127.0.0.1 for the VLC extension and the browser extension.

Security: only loopback; the Host header must be loopback (blocks DNS rebinding); requests that
carry an Origin must come from a browser extension; everything else (VLC) must present the token
stored in server.json. A web page can therefore never drive it.
"""

from __future__ import annotations

import json
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import dictionary as dictmod
from . import nlp, pipeline
from .config import VERSION, Settings, server_info
from .providers import Query
from .study import Study
from .subs import Cue, Track

JOBS: dict[str, dict] = {}
_jobs_lock = threading.Lock()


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
        from . import align, grammar

        d = dictmod.shared()
        statuses = self.study.statuses()
        jp, en = p.get("jp", ""), p.get("en", "")
        reserved = p.get("reserved") or {}
        lines = jp.split("\n")
        words_per_line = [nlp.words(line, d) for line in lines]
        flat = [w for ws in words_per_line for w in ws]
        pairs = align.align(flat, en, d, reserved=reserved) if en and p.get("match", True) else []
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
        return {"lines": out, "en_spans": spans}

    def api_wordinfo(self, p):
        """Hover card data: dictionary entries and each kanji with readings and stroke paths."""
        from . import kanji as kanjimod

        d = dictmod.shared()
        entries, whole = self._entries(d, p, 2)
        kdb = kanjimod.shared()
        chars = []
        for ch in dict.fromkeys(c for c in p.get("text") or p["lemma"] if nlp.KANJI.match(c)):  # kanji as highlighted
            k = kdb.get(ch) if kdb else None
            chars.append({"literal": ch, "meanings": k.meanings[:5], "on": k.on[:4], "kun": k.kun[:4],
                          "strokes": k.strokes, "grade": k.grade, "jlpt": k.jlpt, "freq": k.freq,
                          "paths": k.paths} if k else {"literal": ch})
        return {"entries": [{"headword": e.headword, "reading": e.reading, "senses": e.senses[:4]} for e in entries],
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
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def serve(port: int | None = None):
    srv = make_server(port=port)
    print(f"kotokasane server on http://127.0.0.1:{srv.server_address[1]} (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def serve_in_thread(settings: Settings, gui=None) -> ThreadingHTTPServer:
    srv = make_server(settings, gui=gui)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
