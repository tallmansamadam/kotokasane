"""Settings and per-user data locations (%APPDATA%\\kotokasane on Windows)."""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
from pathlib import Path

APP = "kotokasane"
VERSION = "0.6.0"  # bump on every change the user runs; shown in the window title
PORT = 47321  # local companion server (AnkiConnect owns 8765)


OLD_APP = "dualsub"  # the project's working name; its data folder is moved over on first run


def data_dir() -> Path:
    base = os.environ.get("KOTOKASANE_HOME")
    if base:
        p = Path(base)
    else:
        root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) if sys.platform == "win32" \
            else Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        p = root / APP
        old = root / OLD_APP
        if not p.exists() and old.is_dir():
            try:
                old.rename(p)  # dictionary, kanji data, flashcards, settings, caches
            except OSError:
                pass
    p.mkdir(parents=True, exist_ok=True)
    return p


def cache_dir() -> Path:
    p = data_dir() / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def handoff_dir() -> Path:
    p = data_dir() / "handoff"
    p.mkdir(parents=True, exist_ok=True)
    return p


DEFAULTS = {
    # languages
    "target_lang": "ja",  # language being studied
    "native_lang": "en",
    # fetching
    "providers": ["local", "embedded", "jimaku", "kitsunekko", "opensubtitles"],
    "jimaku_api_key": "",
    "opensubtitles_api_key": "",
    "opensubtitles_username": "",
    "opensubtitles_password": "",
    # translation; tried in order, unavailable ones are skipped. "manual" = hand off to a Claude chat.
    "translators": ["claude", "deepl", "google"],
    "anthropic_api_key": "",  # empty -> ANTHROPIC_API_KEY / ant profile
    "claude_model": "claude-opus-5-5",
    "claude_effort": "medium",
    "deepl_api_key": "",
    "fill_gaps": True,  # translate lines one language has and the other lacks
    # speech recognition of the Japanese audio: "fallback" (when no human subs), "always", "off"
    "asr": "fallback",
    "asr_model": "kotoba",
    "asr_device": "auto",
    # sync
    "sync": "auto",  # auto | reference | audio | none
    "piecewise_sync": True,
    # output
    "ass_furigana": True,  # readings over kanji in .ass / VLC / burned-in output
    "layout": "stacked",  # stacked (both at bottom) | split (native on top)
    "include_signs": False,
    "include_songs": True,
    "strip_sdh": False,
    "hide_sound_captions": True,
    "voice_only_cards": True,  # strip music/sound effects from card audio (Demucs)  # （足音）, ♪～, ハァ ハァ…, speaker labels: show text only when someone speaks
    "ja_font": "Yu Gothic UI",
    "en_font": "Segoe UI",
    "ja_size": 64,
    "en_size": 44,
    "write_singles": False,  # also write <video>.ja.srt / .en.srt next to the video
    # study player
    "furigana": True,
    "native_mode": "show",  # show | hover | hide
    "auto_pause": False,
    "scene_gate": True,
    "gate_words": 6,
    "mine_from_mt": False,
    "anki_deck": "Kotokasane",
}


class Settings:
    _lock = threading.Lock()

    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "settings.json"
        self.values = dict(DEFAULTS)
        if self.path.exists():
            try:
                self.values.update(json.loads(self.path.read_text("utf-8")))
            except (OSError, ValueError):
                pass
        if self.values.get("anki_deck") == "DualSub":  # old default name
            self.values["anki_deck"] = "Kotokasane"

    def __getitem__(self, key):
        return self.values.get(key, DEFAULTS.get(key))

    def get(self, key, default=None):
        return self.values.get(key, DEFAULTS.get(key, default))

    def __setitem__(self, key, value):
        self.values[key] = value

    def save(self):
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.values, indent=2, ensure_ascii=False), "utf-8")
            tmp.replace(self.path)


def server_info() -> dict:
    """Port + secret token shared with the VLC extension (which reads this file)."""
    path = data_dir() / "server.json"
    info = {}
    if path.exists():
        try:
            info = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            info = {}
    changed = False
    if not info.get("token"):
        info["token"] = secrets.token_urlsafe(24)
        changed = True
    if not info.get("port"):
        info["port"] = PORT
        changed = True
    launch = [_pythonw(), "-m", "kotokasane", "serve"]
    if info.get("launch") != launch:
        info["launch"] = launch
        changed = True
    overlay = str(Path(__file__).resolve().parent.parent / "browser")  # the Jellyfin plugin serves these files
    if info.get("overlay") != overlay:
        info["overlay"] = overlay
        changed = True
    if changed:
        path.write_text(json.dumps(info, indent=2), "utf-8")
    return info


def _pythonw() -> str:
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)
