"""Guess show title / season / episode from anime release file names and subtitle file names."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Parsed:
    title: str = ""
    season: int | None = None
    episode: float | None = None  # 12.5 recap episodes exist

    @property
    def episode_int(self) -> int | None:
        return int(self.episode) if self.episode is not None else None


_EXT = re.compile(r"\.(mkv|mp4|avi|m4v|webm|mov|ts|m2ts|wmv|flv|srt|ass|ssa|vtt|sub|zip|rar|7z)$", re.I)
_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|\{[^}]*\}")
_NOISE = re.compile(
    r"\b(?:\d{3,4}p|[xh]\.?26[45]|hevc|avc|aac\d?(?:\.\d)?|flac|opus|ac3|e-?ac-?3|dts|10-?bit|8-?bit|"
    r"web(?:-?dl|-?rip)?|bd(?:rip)?|blu-?ray|dvd(?:rip)?|hdtv|tvrip|remux|multi|dual[ .-]?audio|"
    r"subbed|dubbed|uncensored|batch|complete|v\d|nf|amzn|cr|dsnp|hidive|adn|jpn|eng|ja|en)\b",
    re.I,
)


def _clean_title(t: str) -> str:
    t = re.sub(r"[._]+", " ", t)
    t = re.sub(r"\s+-\s*$", "", t.strip())
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" -~:")


def parse_name(name: str) -> Parsed:
    stem = _EXT.sub("", Path(name).name)
    stem = unicodedata.normalize("NFKC", stem)
    # Japanese style "第12話"
    m = re.search(r"第\s*(\d+(?:\.\d)?)\s*[話回]", stem)
    if m:
        title = _clean_title(_BRACKETS.sub(" ", stem[: m.start()]))
        return Parsed(title, None, float(m.group(1)))

    body = _BRACKETS.sub(" ", stem)
    if "." in body and " " not in body.strip():
        body = body.replace(".", " ")
    body = body.replace("_", " ")

    season = None
    m = re.search(r"(?<![0-9])S(\d{1,2})\s*E(\d{1,4}(?:\.\d)?)(?![0-9])", body, re.I)
    if m:
        return Parsed(_title_and_season(body[: m.start()])[0], int(m.group(1)), float(m.group(2)))
    m = re.search(r"\b(\d{1,2})x(\d{2,3})\b", body)
    if m:
        return Parsed(_title_and_season(body[: m.start()])[0], int(m.group(1)), float(m.group(2)))
    m = re.search(r"\b(?:ep(?:isode)?|e)\s*\.?\s*(\d{1,4}(?:\.\d)?)\b", body, re.I)
    if m:
        title, season = _title_and_season(body[: m.start()])
        return Parsed(title, season, float(m.group(1)))
    # "Title - 05", "Title - 05v2", "Title - 05 - Episode name"
    m = re.search(r"\s[-–]\s*(\d{1,4}(?:\.\d)?)(?:v\d)?(?=\s|$)", body)
    if m:
        title, season = _title_and_season(body[: m.start()])
        return Parsed(title, season, float(m.group(1)))
    # Trailing number that is not a resolution or year: "Title 05", "Title 05 END"
    cleaned = _NOISE.sub(" ", body)
    nums = list(re.finditer(r"(?<![\w.])(\d{1,4}(?:\.\d)?)(?:v\d)?(?![\w.])", cleaned))
    for m in reversed(nums):
        val = float(m.group(1))
        if 1900 <= val <= 2100 or val in (480, 540, 576, 720, 1080, 2160):
            continue
        title, season = _title_and_season(cleaned[: m.start()])
        if title:
            return Parsed(title, season, val)
    return Parsed(_title_and_season(cleaned)[0], None, None)


def _title_and_season(t: str) -> tuple[str, int | None]:
    t = _NOISE.sub(" ", t)
    season = None
    for pat in (r"\bS(\d{1,2})\b", r"\bseason\s*(\d{1,2})\b", r"\b(\d{1,2})(?:st|nd|rd|th)\s+season\b",
                r"\bpart\s*(\d)\b"):
        m = re.search(pat, t, re.I)
        if m:
            season = int(m.group(1))
            t = t[: m.start()] + t[m.end():]
            break
    return _clean_title(t), season


def episode_from_filename(name: str) -> float | None:
    """Episode number from a subtitle file name inside an archive or folder listing."""
    p = parse_name(name)
    if p.episode is not None:
        return p.episode
    m = re.findall(r"(?<!\d)(\d{1,3})(?!\d)", _BRACKETS.sub(" ", Path(name).stem))
    return float(m[-1]) if m else None


def norm_title(t: str) -> str:
    t = unicodedata.normalize("NFKC", t).lower()
    t = t.replace("ou", "o").replace("uu", "u").replace("oo", "o")  # romaji long vowels vary
    return re.sub(r"[^\w]+", " ", t).strip()


def title_similarity(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    jacc = len(ta & tb) / len(ta | tb)
    contain = 0.9 if (f" {na} " in f" {nb} " or f" {nb} " in f" {na} ") else 0.0
    return max(ratio, jacc, contain * min(1.0, len(min(na, nb, key=len)) / 6))
