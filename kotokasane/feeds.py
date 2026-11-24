"""Japanese news and study media: RSS/Atom feeds (podcasts with audio, news with text).

Feeds are fetched on demand and cached for a while; podcast episodes are downloaded only when you choose
to study one (it is then transcribed, so it plays with timed Japanese subtitles like any video).
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path

from .config import cache_dir

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Kotokasane"}
REFRESH_S = 30 * 60


@dataclass
class Source:
    name: str
    url: str
    group: str = "Podcasts"  # News | Learning | Podcasts | Web
    note: str = ""
    web: bool = False  # a site to open in the browser, not a feed


@dataclass
class Item:
    title: str
    link: str = ""
    date: float = 0.0  # unix time, 0 if unknown
    summary: str = ""  # plain text
    audio: str = ""  # enclosure URL (podcasts)
    duration: str = ""
    source: str = ""

    @property
    def when(self) -> str:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(self.date)) if self.date else ""


# Checked November 2026. Slow/easy first, then natural speed.
DEFAULT_SOURCES = [
    Source("NHKラジオニュース", "https://www.nhk.or.jp/s-media/news/podcast/list/v1/all.xml", "News",
           "NHK radio news bulletins (natural speed) - transcribe them to read along"),
    Source("NHKニュース 主要", "https://www.nhk.or.jp/rss/news/cat0.xml", "News", "Headlines with a short summary"),
    Source("NHK NEWS WEB EASY", "https://news.web.nhk/news/easy/", "News",
           "NHK's easy-Japanese news with furigana and audio (opens in your browser)", web=True),
    Source("ヤング日経", "https://feeds.megaphone.fm/young", "News", "Short business-news explainers"),
    Source("Nihongo con Teppei (beginner)", "http://nihongoconteppei.com/feed/podcast", "Learning",
           "Short, slow, all-Japanese talks for beginners"),
    Source("Japanese with Teppei and Noriko", "https://teppeinorikojapanese.com/feed/podcast/", "Learning"),
    Source("Learn Japanese with Noriko", "https://anchor.fm/s/1380f800/podcast/rss", "Learning"),
    Source("Nihongo Storytime for Beginners", "https://anchor.fm/s/830fdf4c/podcast/rss", "Learning"),
    Source("YUYUの日本語Podcast", "https://anchor.fm/s/cda85d4/podcast/rss", "Learning"),
    Source("MIKI senseiの にほんごラジオ", "https://anchor.fm/s/136212a0/podcast/rss", "Learning"),
    Source("AmaoJapan やさしい日本語", "https://anchor.fm/s/412c0ec/podcast/rss", "Learning"),
    Source("Easy Japanese (NHK WORLD)", "https://www3.nhk.or.jp/nhkworld/lesson/en/rss/podcast.xml", "Learning",
           "Conversation lessons explained in English"),
]


# ------------------------------------------------------------------------------- your list


def sources_file() -> Path:
    return cache_dir().parent / "feeds.json"


def load_sources() -> list[Source]:
    f = sources_file()
    if f.exists():
        try:
            return [Source(**d) for d in json.loads(f.read_text("utf-8"))]
        except (OSError, ValueError, TypeError):
            pass
    return list(DEFAULT_SOURCES)


def save_sources(sources: list[Source]):
    sources_file().write_text(json.dumps([asdict(s) for s in sources], ensure_ascii=False, indent=1), "utf-8")


# ---------------------------------------------------------------------------------- fetching


def _get(url: str, timeout: int = 25) -> bytes:
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def _key(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def fetch(url: str, max_age: int = REFRESH_S) -> list[Item]:
    """Items of an RSS/Atom feed, newest first. Uses the cached copy when fresh (or when offline)."""
    d = cache_dir() / "feeds"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{_key(url)}.xml"
    data = None
    if not f.exists() or time.time() - f.stat().st_mtime > max_age:
        try:
            data = _get(url)
            f.write_bytes(data)
        except OSError:
            data = None
    if data is None:
        if not f.exists():
            raise OSError(f"could not fetch {url}")
        data = f.read_bytes()
    items = parse(data)
    items.sort(key=lambda i: -i.date)
    return items


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(el, *names):
    for c in el:
        if _local(c.tag) in names:
            return c
    return None


def _text(el, *names) -> str:
    c = _child(el, *names)
    return (c.text or "").strip() if c is not None else ""


def plain(text: str) -> str:
    """HTML/description -> readable plain text with paragraph breaks."""
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t　]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _date(s: str) -> float:
    if not s:
        return 0.0
    try:
        return parsedate_to_datetime(s).timestamp()
    except (TypeError, ValueError):
        pass
    try:  # Atom / RDF ISO 8601
        from datetime import datetime

        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def parse(data: bytes) -> list[Item]:
    root = ET.fromstring(data)
    out = []
    entries = [e for e in root.iter() if _local(e.tag) in ("item", "entry")]
    for e in entries:
        title = plain(_text(e, "title"))
        link = _text(e, "link")
        if not link:
            le = _child(e, "link")
            link = le.get("href", "") if le is not None else ""
        audio = ""
        for c in e:
            if _local(c.tag) == "enclosure" and (c.get("type", "").startswith("audio") or
                                                 re.search(r"\.(mp3|m4a|aac|ogg|wav)(\?|$)", c.get("url", ""), re.I)):
                audio = c.get("url", "")
                break
            if _local(c.tag) == "link" and c.get("rel") == "enclosure" and c.get("type", "").startswith("audio"):
                audio = c.get("href", "")
                break
        summary = _text(e, "encoded") or _text(e, "description") or _text(e, "summary") or _text(e, "content")
        date = _date(_text(e, "pubDate") or _text(e, "date") or _text(e, "published") or _text(e, "updated"))
        out.append(Item(title, link, date, plain(summary), audio, _text(e, "duration")))
    return out


# ----------------------------------------------------------------------------- finding more


def search_podcasts(term: str, limit: int = 15) -> list[Source]:
    """Podcasts matching `term` (Apple's public podcast directory; Japanese store)."""
    q = urllib.parse.urlencode({"term": term, "media": "podcast", "limit": limit, "country": "JP"})
    res = json.loads(_get(f"https://itunes.apple.com/search?{q}"))["results"]
    return [Source(r.get("collectionName", "?"), r["feedUrl"], "Podcasts", f"{r.get('trackCount', '?')} episodes")
            for r in res if r.get("feedUrl")]


# ----------------------------------------------------------------------------- episodes


def audio_dir() -> Path:
    d = cache_dir() / "feeds" / "audio"
    d.mkdir(parents=True, exist_ok=True)
    return d


def episode_path(item: Item) -> Path:
    name = re.sub(r'[\\/:*?"<>|\s]+', " ", f"{item.source} - {item.title}").strip()[:90]
    ext = Path(urllib.parse.urlparse(item.audio).path).suffix.lower()
    return audio_dir() / f"{name} [{_key(item.audio)[:8]}]{ext if ext in ('.mp3', '.m4a', '.aac', '.ogg', '.wav') else '.mp3'}"


def download(item: Item, progress=None) -> Path:
    """Save an episode's audio (once) so it can be transcribed and studied."""
    p = episode_path(item)
    if p.exists() and p.stat().st_size > 0:
        return p
    tmp = p.with_suffix(p.suffix + ".part")
    with urllib.request.urlopen(urllib.request.Request(item.audio, headers=UA), timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got, shown = 0, -1
        while chunk := r.read(1 << 16):
            f.write(chunk)
            got += len(chunk)
            if progress and total and int(got * 100 / total) != shown:
                shown = int(got * 100 / total)
                progress(got / total)
    tmp.replace(p)
    return p


def sentences(text: str) -> list[str]:
    """Split Japanese text into sentences for reading line by line."""
    out = []
    for para in text.split("\n"):
        out += [s.strip() for s in re.findall(r"[^。！？!?]+[。！？!?」』]*", para) if s.strip()]
    return out
