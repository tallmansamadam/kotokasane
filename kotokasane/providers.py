"""Where subtitles come from: next to the video, inside the video, and online.

Every provider turns a Query into Candidates; `fetch` turns a Candidate into Tracks. Archives
(season packs on Kitsunekko are often .zip/.rar/.7z) are unpacked and the right episode picked.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import tempfile
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import media, subs
from .config import VERSION, Settings, cache_dir
from .names import episode_from_filename, parse_name, title_similarity

SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".ttml", ".dfxp"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z"}
UA = f"kotokasane/{VERSION}"


@dataclass
class Query:
    title: str = ""
    episode: float | None = None
    season: int | None = None
    langs: tuple[str, ...] = ("ja", "en")
    video: str = ""  # path, when we have the file
    aliases: list[str] = field(default_factory=list)  # other titles (from AniList)
    anilist_id: int | None = None

    @classmethod
    def from_video(cls, path: str, langs=("ja", "en")) -> "Query":
        p = parse_name(Path(path).name)
        title = p.title
        if not title:  # "Show/Season 1/05.mkv"
            title = parse_name(Path(path).parent.name).title or Path(path).parent.name
        return cls(title=title, episode=p.episode, season=p.season, langs=tuple(langs), video=str(path))

    def all_titles(self) -> list[str]:
        seen, out = set(), []
        for t in [self.title, *self.aliases]:
            if t and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        return out


@dataclass
class Candidate:
    provider: str
    lang: str
    name: str
    url: str = ""
    episode: float | None = None
    score: float = 0.0
    size: int = 0
    data: bytes | None = None  # already in hand (local file / embedded stream)
    track: subs.Track | None = None
    timing_trusted: bool = False  # true for tracks that came with the video itself
    meta: dict = field(default_factory=dict)

    @property
    def is_archive(self) -> bool:
        return Path(self.name.lower()).suffix in ARCHIVE_EXTS

    def label(self) -> str:
        ep = f" ep{self.episode:g}" if self.episode is not None else ""
        return f"[{self.provider}] {self.name}{ep}"


def _session():
    import requests

    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s


# --------------------------------------------------------------------------- AniList aliases


def anilist_lookup(title: str) -> tuple[int | None, list[str]]:
    """Return (anilist id, alternative titles) for an anime title. Cached on disk."""
    if not title:
        return None, []
    cache = cache_dir() / "anilist.json"
    try:
        store = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    except ValueError:
        store = {}
    key = title.lower()
    if key in store and time.time() - store[key]["t"] < 30 * 86400:
        return store[key]["id"], store[key]["titles"]
    q = """query ($s: String) { Page(perPage: 5) { media(search: $s, type: ANIME) {
           id title { romaji english native } synonyms } } }"""
    try:
        r = _session().post("https://graphql.anilist.co", json={"query": q, "variables": {"s": title}}, timeout=15)
        media_list = r.json()["data"]["Page"]["media"]
    except Exception:
        return None, []
    best, best_score = None, 0.0
    for m in media_list:
        names = [m["title"].get("romaji"), m["title"].get("english"), m["title"].get("native"), *m.get("synonyms", [])]
        sc = max((title_similarity(title, n) for n in names if n), default=0)
        if sc > best_score:
            best, best_score = m, sc
    if not best or best_score < 0.5:
        return None, []
    titles = [t for t in (best["title"].get("romaji"), best["title"].get("english"), best["title"].get("native"),
                          *best.get("synonyms", [])) if t]
    store[key] = {"t": time.time(), "id": best["id"], "titles": titles}
    try:
        cache.write_text(json.dumps(store, ensure_ascii=False), "utf-8")
    except OSError:
        pass
    return best["id"], titles


# ----------------------------------------------------------------------------------- local


_LANG_TAG = re.compile(r"[._\-\s\[(](ja|jp|jpn|japanese|en|eng|english|zh|chi|chs|cht|ko|kor|es|spa|fr|fre|de|ger)[._\-\s\])]",
                       re.I)


def lang_from_filename(name: str) -> str:
    m = None
    for m in _LANG_TAG.finditer("." + Path(name).stem + "."):
        pass
    if not m:
        return ""
    tag = m.group(1).lower()
    return {"jp": "ja", "chs": "zh", "cht": "zh"}.get(tag, media.norm_lang(tag) or tag[:2])


class LocalProvider:
    name = "local"

    def search(self, q: Query) -> list[Candidate]:
        if not q.video:
            return []
        video = Path(q.video)
        out = []
        folders = [video.parent, video.parent / "subs", video.parent / "Subs", video.parent / "subtitles"]
        for folder in folders:
            if not folder.is_dir():
                continue
            for f in folder.iterdir():
                if f.suffix.lower() not in SUB_EXTS or ".dual." in f.name or f.name.endswith(".ja-en.ass"):
                    continue
                same_stem = f.name.startswith(video.stem)
                ep = episode_from_filename(f.name)
                if not same_stem and not (q.episode is not None and ep == q.episode
                                          and title_similarity(parse_name(f.name).title, q.title) > 0.6):
                    continue
                try:
                    data = f.read_bytes()
                    track = subs.load_bytes(data, f.name, lang=lang_from_filename(f.name), source=f"local: {f.name}")
                except (OSError, ValueError):
                    continue
                out.append(Candidate("local", track.lang, f.name, str(f), ep, 2.0 if same_stem else 1.5,
                                     len(data), data, track, timing_trusted=same_stem))
        return out

    def fetch(self, c: Candidate) -> list[subs.Track]:
        return [c.track] if c.track else []


class EmbeddedProvider:
    name = "embedded"

    def search(self, q: Query) -> list[Candidate]:
        if not q.video:
            return []
        streams, _ = media.probe(q.video)
        out = []
        for s in streams:
            if s.kind != "subtitle" or s.codec not in media.TEXT_SUB_CODECS:
                continue
            data = media.extract_subtitle(q.video, s)
            if not data:
                continue
            try:
                track = subs.load_bytes(data, f"stream.{'ass' if s.codec in ('ass', 'ssa') else 'srt'}",
                                        source=f"embedded #{s.index} {s.title}".strip())
            except ValueError:
                continue
            detected = track.lang
            # Trust the text over the tag: fansub muxes often mislabel tracks.
            track.lang = detected or s.lang
            out.append(Candidate("embedded", track.lang, f"stream {s.index}: {s.title or s.codec}", "",
                                 q.episode, 3.0, len(data), data, track, timing_trusted=True,
                                 meta={"stream": s.index, "tag_lang": s.lang}))
        return out

    def fetch(self, c: Candidate) -> list[subs.Track]:
        return [c.track] if c.track else []


# ------------------------------------------------------------------------------- kitsunekko


class KitsunekkoProvider:
    """kitsunekko.net: the long-running archive of Japanese anime subtitles. No account needed."""

    name = "kitsunekko"
    base = "https://kitsunekko.net"
    dirs = {"ja": "subtitles/japanese/", "en": "subtitles/", "zh": "subtitles/chinese/", "ko": "subtitles/korean/"}

    def __init__(self):
        self.http = _session()

    def _index(self, lang: str) -> list[str]:
        cache = cache_dir() / f"kitsunekko_{lang}.json"
        if cache.exists() and time.time() - cache.stat().st_mtime < 3 * 86400:
            try:
                return json.loads(cache.read_text("utf-8"))
            except ValueError:
                pass
        d = self.dirs[lang]
        r = self.http.get(f"{self.base}/dirlist.php", params={"dir": d}, timeout=30)
        r.raise_for_status()
        prefix = urllib.parse.quote_plus(d)
        folders = []
        for m in re.finditer(r'href="/dirlist\.php\?dir=([^"]+)"', r.text):
            raw = m.group(1)
            if not raw.startswith(prefix) or raw == prefix:
                continue
            name = urllib.parse.unquote_plus(raw[len(prefix):]).strip("/")
            if name and "/" not in name:
                folders.append(name)
        folders = sorted(set(folders))
        cache.write_text(json.dumps(folders, ensure_ascii=False), "utf-8")
        return folders

    def _list(self, lang: str, folder: str) -> list[tuple[str, str, int]]:
        d = self.dirs[lang] + folder + "/"
        r = self.http.get(f"{self.base}/dirlist.php", params={"dir": d}, timeout=30)
        r.raise_for_status()
        out = []
        for m in re.finditer(r'<a href="(subtitles/[^"]+)"[^>]*>.*?</a>\s*</td>\s*<td[^>]*title="(\d+)"', r.text, re.S):
            href, size = m.group(1), int(m.group(2))
            name = href.rsplit("/", 1)[-1]
            out.append((name, f"{self.base}/{urllib.parse.quote(href)}", size))
        return out

    def search(self, q: Query) -> list[Candidate]:
        out = []
        for lang in q.langs:
            if lang not in self.dirs:
                continue
            try:
                folders = self._index(lang)
            except Exception:
                continue
            scored = []
            for f in folders:
                sc = max((title_similarity(t, f) for t in q.all_titles()), default=0)
                if sc >= 0.6:
                    scored.append((sc, f))
            scored.sort(reverse=True)
            for sc, folder in scored[:3]:
                try:
                    files = self._list(lang, folder)
                except Exception:
                    continue
                for name, url, size in files:
                    ext = Path(name.lower()).suffix
                    if ext not in SUB_EXTS and ext not in ARCHIVE_EXTS:
                        continue
                    ep = episode_from_filename(name)
                    if ext in ARCHIVE_EXTS:
                        score = sc * 0.8  # season packs: right show, episode inside unknown
                    elif q.episode is None or ep == q.episode:
                        score = sc + (0.2 if ep == q.episode else 0)
                    else:
                        continue
                    out.append(Candidate(self.name, lang, name, url, ep, score, size, meta={"folder": folder}))
        return out

    def fetch(self, c: Candidate, episode: float | None = None) -> list[subs.Track]:
        r = self.http.get(c.url, timeout=60)
        r.raise_for_status()
        return tracks_from_download(r.content, c.name, c.lang, f"kitsunekko: {c.meta.get('folder', '')}/{c.name}",
                                    episode if episode is not None else c.episode)


# ----------------------------------------------------------------------------------- jimaku


class JimakuProvider:
    """jimaku.cc: the most complete Japanese anime subtitle site. Needs a free API key."""

    name = "jimaku"
    base = "https://jimaku.cc/api"

    def __init__(self, api_key: str):
        self.http = _session()
        self.http.headers["Authorization"] = api_key
        self.enabled = bool(api_key)

    def search(self, q: Query) -> list[Candidate]:
        if not self.enabled or "ja" not in q.langs:
            return []
        entries = []
        try:
            if q.anilist_id:
                entries = self.http.get(f"{self.base}/entries/search",
                                        params={"anilist_id": q.anilist_id, "anime": "true"}, timeout=20).json()
            if not entries:
                for t in q.all_titles()[:3]:
                    entries = self.http.get(f"{self.base}/entries/search",
                                            params={"query": t, "anime": "true"}, timeout=20).json()
                    if entries:
                        break
        except Exception:
            return []
        out = []
        for e in (entries or [])[:3]:
            names = [e.get("name"), e.get("english_name"), e.get("japanese_name")]
            sc = 1.0 if q.anilist_id and e.get("anilist_id") == q.anilist_id else \
                max((title_similarity(t, n) for t in q.all_titles() for n in names if n), default=0)
            if sc < 0.5:
                continue
            params = {"episode": int(q.episode)} if q.episode is not None else {}
            try:
                files = self.http.get(f"{self.base}/entries/{e['id']}/files", params=params, timeout=20).json()
            except Exception:
                continue
            for f in files:
                name = f.get("name", "")
                ext = Path(name.lower()).suffix
                if ext not in SUB_EXTS and ext not in ARCHIVE_EXTS:
                    continue
                ep = episode_from_filename(name)
                score = sc + (0.25 if ep == q.episode else 0) - (0.2 if ext in ARCHIVE_EXTS else 0)
                out.append(Candidate(self.name, "ja", name, f.get("url", ""), ep, score, f.get("size", 0),
                                     meta={"entry": e.get("name")}))
        return out

    def fetch(self, c: Candidate, episode: float | None = None) -> list[subs.Track]:
        r = self.http.get(c.url, timeout=60)
        r.raise_for_status()
        return tracks_from_download(r.content, c.name, "ja", f"jimaku: {c.meta.get('entry', '')}/{c.name}",
                                    episode if episode is not None else c.episode)


# ---------------------------------------------------------------------------- opensubtitles


class OpenSubtitlesProvider:
    """opensubtitles.com REST API. Needs a free consumer API key; login raises the download quota."""

    name = "opensubtitles"
    base = "https://api.opensubtitles.com/api/v1"

    def __init__(self, api_key: str, username: str = "", password: str = ""):
        self.http = _session()
        self.http.headers.update({"Api-Key": api_key, "User-Agent": f"kotokasane v{VERSION}",
                                  "Accept": "application/json"})
        self.enabled = bool(api_key)
        self.username, self.password = username, password
        self._token = None

    def _login(self):
        if self._token or not (self.username and self.password):
            return
        try:
            r = self.http.post(f"{self.base}/login", json={"username": self.username, "password": self.password},
                               timeout=20)
            self._token = r.json().get("token")
            if self._token:
                self.http.headers["Authorization"] = f"Bearer {self._token}"
        except Exception:
            pass

    def search(self, q: Query) -> list[Candidate]:
        if not self.enabled:
            return []
        params = {"languages": ",".join(sorted(q.langs))}
        if q.video:
            h = media.opensubtitles_hash(q.video)
            if h:
                params["moviehash"] = h
        params["query"] = q.title
        if q.episode is not None:
            params["episode_number"] = int(q.episode)
        if q.season is not None:
            params["season_number"] = q.season
        try:
            data = self.http.get(f"{self.base}/subtitles", params=params, timeout=20).json().get("data", [])
        except Exception:
            return []
        out = []
        for item in data:
            a = item.get("attributes", {})
            lang = media.norm_lang(a.get("language")) or a.get("language", "")[:2]
            details = a.get("feature_details") or {}
            sc = max((title_similarity(t, details.get("parent_title") or details.get("title") or "")
                      for t in q.all_titles()), default=0)
            if a.get("moviehash_match"):
                sc = 2.5  # exact file match: timing is right for this very video
            elif sc < 0.5:
                continue
            for f in a.get("files", [])[:1]:
                out.append(Candidate(self.name, lang, f.get("file_name") or a.get("release", "subtitle"),
                                     str(f.get("file_id")), details.get("episode_number"), sc,
                                     timing_trusted=bool(a.get("moviehash_match")),
                                     meta={"file_id": f.get("file_id"), "release": a.get("release", "")}))
        return out

    def fetch(self, c: Candidate, episode: float | None = None) -> list[subs.Track]:
        self._login()
        r = self.http.post(f"{self.base}/download", json={"file_id": c.meta["file_id"]}, timeout=20)
        r.raise_for_status()
        link = r.json()["link"]
        content = _session().get(link, timeout=60).content
        name = c.name if Path(c.name).suffix else c.name + ".srt"
        return tracks_from_download(content, name, c.lang, f"opensubtitles: {c.meta.get('release') or c.name}",
                                    episode)


# ------------------------------------------------------------------------------- archives


def _zip_names(zf: zipfile.ZipFile):
    for info in zf.infolist():
        name = info.filename
        if not info.flag_bits & 0x800:  # not flagged UTF-8: Japanese zips are usually cp932
            try:
                name = info.filename.encode("cp437").decode("cp932")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        yield info, name


def unpack(data: bytes, name: str) -> list[tuple[str, bytes]]:
    """All subtitle files inside an archive (nested archives included)."""
    ext = Path(name.lower()).suffix
    files: list[tuple[str, bytes]] = []
    if ext == ".zip" or data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for info, fname in _zip_names(zf):
                    if info.is_dir():
                        continue
                    sub_ext = Path(fname.lower()).suffix
                    if sub_ext in SUB_EXTS:
                        files.append((fname, zf.read(info)))
                    elif sub_ext in ARCHIVE_EXTS:
                        files.extend(unpack(zf.read(info), fname))
            return files
        except zipfile.BadZipFile:
            return []
    exe = media.seven_zip()
    if not exe:
        raise RuntimeError(f"{name}: install 7-Zip to open {ext} archives")
    with tempfile.TemporaryDirectory() as tmp:
        arc = Path(tmp) / ("archive" + ext)
        arc.write_bytes(data)
        out = Path(tmp) / "out"
        subprocess.run([exe, "x", "-y", f"-o{out}", str(arc)], capture_output=True, creationflags=media.NO_WINDOW)
        for f in out.rglob("*"):
            if f.is_file() and f.suffix.lower() in SUB_EXTS:
                files.append((str(f.relative_to(out)), f.read_bytes()))
            elif f.is_file() and f.suffix.lower() in ARCHIVE_EXTS:
                files.extend(unpack(f.read_bytes(), f.name))
    return files


def tracks_from_download(data: bytes, name: str, lang: str, source: str, episode: float | None) -> list[subs.Track]:
    ext = Path(name.lower()).suffix
    if ext in ARCHIVE_EXTS or data[:2] == b"PK":
        inner = unpack(data, name)
        if episode is not None:
            matching = [(n, d) for n, d in inner if episode_from_filename(Path(n).name) == episode]
            inner = matching
        tracks = []
        for n, d in inner:
            try:
                t = subs.load_bytes(d, n, source=f"{source} > {Path(n).name}")
            except ValueError:
                continue
            t.lang = t.lang or lang
            tracks.append(t)
        return tracks
    t = subs.load_bytes(data, name, source=source)
    t.lang = t.lang or lang
    return [t]


# --------------------------------------------------------------------------------- registry


def build_providers(settings: Settings, online: bool = True) -> list:
    out = []
    for name in settings["providers"]:
        if name == "local":
            out.append(LocalProvider())
        elif name == "embedded":
            out.append(EmbeddedProvider())
        elif not online:
            continue
        elif name == "kitsunekko":
            out.append(KitsunekkoProvider())
        elif name == "jimaku" and settings["jimaku_api_key"]:
            out.append(JimakuProvider(settings["jimaku_api_key"]))
        elif name == "opensubtitles" and settings["opensubtitles_api_key"]:
            out.append(OpenSubtitlesProvider(settings["opensubtitles_api_key"], settings["opensubtitles_username"],
                                             settings["opensubtitles_password"]))
    return out
