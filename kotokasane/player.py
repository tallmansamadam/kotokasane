"""Study player: VLC video with our own interactive subtitles underneath.

Japanese lines are drawn on a canvas word by word, with furigana, so any word can be clicked for
the dictionary; the English line can stay hidden until hovered for active recall. Scene Gate mode
pauses at each scene boundary until that scene's new words have been drilled, and those words keep
their drill colour in the subtitles while the scene plays.
"""

from __future__ import annotations

import bisect
import os
import random
import re
import threading
import time
import tkinter as tk
import webbrowser
from functools import lru_cache
from pathlib import Path
from tkinter import ttk

from . import dictionary as dictmod
from . import align, grammar, media, nlp, scenes
from . import kanji as kanjimod
from .config import Settings
from .pipeline import video_key
from .study import IGNORED, KNOWN, LEARNING, NEW, Study
from .subs import Cue, Track

BG = "#111318"
PANEL = "#1b1e26"
FG = "#f2f2f2"
DIM = "#8a8f9c"
MT_FG = "#a6d9ff"
ASR_FG = "#ffe9a6"
STATUS_COLORS = {NEW: "#5fd3c6", LEARNING: "#ffb454"}


def _font(family_pref, size, weight="normal"):
    import tkinter.font as tkfont

    fams = set(tkfont.families())
    for f in family_pref:
        if f in fams:
            return tkfont.Font(family=f, size=size, weight=weight)
    return tkfont.Font(size=size, weight=weight)


# ----------------------------------------------------------------------------------- clock


class Clock:
    """libvlc reports time in coarse steps; interpolate between reports for smooth, accurate time."""

    def __init__(self):
        self.base_ms = 0
        self.base_at = time.perf_counter()
        self.last_reported = -1
        self.rate = 1.0
        self.playing = False

    def update(self, reported_ms: int, playing: bool, rate: float):
        now = time.perf_counter()
        self.rate = rate or 1.0
        if not playing:
            self.base_ms, self.base_at, self.playing = max(0, reported_ms), now, False
            self.last_reported = reported_ms
            return
        if reported_ms != self.last_reported:
            est = self.now()
            # accept the new report unless it would jump us backwards by a hair (jitter)
            if not self.playing or abs(reported_ms - est) > 250 or reported_ms > est:
                self.base_ms, self.base_at = reported_ms, now
            self.last_reported = reported_ms
        self.playing = True

    def now(self) -> int:
        if not self.playing:
            return self.base_ms
        return int(self.base_ms + (time.perf_counter() - self.base_at) * 1000 * self.rate)

    def jump(self, ms: int):
        self.base_ms, self.base_at, self.last_reported = ms, time.perf_counter(), -1


# --------------------------------------------------------------------------------- the tab


class PlayerTab(ttk.Frame):
    def __init__(self, master, app, settings: Settings, study: Study):
        super().__init__(master)
        self.app = app
        self.settings = settings
        self.study = study
        self.video = ""
        self.tl, self.nl = settings["target_lang"], settings["native_lang"]
        self.target: Track | None = None
        self.native: Track | None = None
        self.offsets = {"tl": 0, "nl": 0}
        self.scene_list: list[scenes.Scene] = []
        self.unlocked: set[int] = set()
        self.scene_vocab: dict[int, list[scenes.VocabItem]] = {}
        self.drilled: set[str] = set()
        self.gate_open = False
        self.clock = Clock()
        self.vlc = None
        self.mp = None
        self.audio_stream: media.Stream | None = None
        self.paused_for_cue = None
        self.reveal_native = False
        self.statuses = study.statuses()
        self.cuts: list[int] = []
        self._build_ui()
        self._init_vlc()
        self.after(30, self._tick)

    # --------------------------------------------------------------------------- layout

    def _build_ui(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        left = tk.Frame(self, bg=BG)
        left.grid(row=0, column=0, sticky="nsew")
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.video_frame = tk.Frame(left, bg="black", width=960, height=540)
        self.video_frame.grid(row=0, column=0, sticky="nsew")
        self.video_frame.bind("<Button-1>", lambda e: self.toggle_play())
        self.placeholder = tk.Label(self.video_frame, text="Drop a video here (and subtitle files, if you have them)\nor press Ctrl+O",
                                    bg="black", fg=DIM, font=("Segoe UI", 13))
        self.placeholder.place(relx=0.5, rely=0.5, anchor="center")

        jp_fams, en_fams = ["Yu Gothic UI", "Meiryo", "Noto Sans JP"], ["Segoe UI", "Arial"]
        self.jp_font = _font(jp_fams, 24, "bold")
        self.ruby_font = _font(jp_fams, 11)
        self.en_font = _font(en_fams, 15)
        # a smaller set for the rare line that needs more rows than the fixed area holds
        self.jp_font_s, self.ruby_font_s, self.en_font_s = _font(jp_fams, 19, "bold"), _font(jp_fams, 9), _font(en_fams, 13)
        self.canvas = tk.Canvas(left, bg=BG, height=self._sub_area_height(), highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky="ew")
        self.canvas.bind("<Configure>", lambda e: self._render(force=True))
        self.canvas.bind("<Enter>", lambda e: self._hover_pause())
        self.legend = tk.Frame(left, bg=BG, height=26)  # fixed height, so the video never shifts
        self.legend.pack_propagate(False)
        self.legend.grid(row=2, column=0, sticky="ew")

        bar = tk.Frame(left, bg=PANEL)
        bar.grid(row=3, column=0, sticky="ew")
        self.seek_var = tk.DoubleVar()
        self.seek = ttk.Scale(bar, from_=0, to=1000, variable=self.seek_var, command=self._on_seek_drag)
        self.seek.pack(fill="x", padx=8, pady=(6, 0))
        self.seek.bind("<ButtonRelease-1>", self._on_seek_release)
        self._dragging = False
        row = tk.Frame(bar, bg=PANEL)
        row.pack(fill="x", padx=6, pady=(4, 0))
        row2 = tk.Frame(bar, bg=PANEL)  # toggles get their own row so transport and volume never get squeezed
        row2.pack(fill="x", padx=6, pady=(0, 4))

        def btn(text, cmd, tip=""):
            b = tk.Button(row, text=text, command=cmd, bg=PANEL, fg=FG, activebackground="#2a2f3a",
                          activeforeground=FG, relief="flat", font=("Segoe UI", 11), padx=8)
            b.pack(side="left", padx=1)
            if tip:
                _Tip(b, tip)
            return b

        btn("⏮", self.prev_line, "Previous line (A / ←)")
        self.play_btn = btn("▶", self.toggle_play, "Play / pause (Space)")
        btn("⏭", self.next_line, "Next line (D / →)")
        btn("↻", self.replay_line, "Replay line (S / ↓)")
        self.time_lbl = tk.Label(row, text="0:00 / 0:00", bg=PANEL, fg=DIM, font=("Segoe UI", 10))
        self.time_lbl.pack(side="left", padx=10)
        self.scene_lbl = tk.Label(row, text="", bg=PANEL, fg=DIM, font=("Segoe UI", 10))
        self.scene_lbl.pack(side="left", padx=6)

        self.var_gate = tk.BooleanVar(value=bool(self.settings["scene_gate"]))
        self.var_autopause = tk.BooleanVar(value=bool(self.settings["auto_pause"]))
        self.var_furi = tk.BooleanVar(value=bool(self.settings["furigana"]))
        self.var_native = tk.StringVar(value=self.settings["native_mode"])
        self.var_rate = tk.StringVar(value="1.0")
        self.var_match = tk.BooleanVar(value=bool(self.settings.get("match_colors", True)))
        self.var_grammar = tk.BooleanVar(value=bool(self.settings.get("grammar_panel", False)))
        self.var_speak = tk.BooleanVar(value=bool(self.settings.get("speak_on_hover", True)))
        self.var_hoverpause = tk.BooleanVar(value=bool(self.settings.get("pause_on_hover", True)))
        for text, var, tip in (("Speak", self.var_speak, "Pronounce a word when you hover it (K)"),
                               ("Hover pause", self.var_hoverpause, "Pause while the mouse is over the subtitles"),
                               ("Grammar", self.var_grammar, "Grammar notes for the current line in the sidebar (N)"),
                               ("Match", self.var_match, "Colour each Japanese word and its English counterpart alike (M)"),
                               ("Gate", self.var_gate, "Scene Gate: drill new words before each scene (G)"),
                               ("Auto-pause", self.var_autopause, "Pause at the end of every line (Q)"),
                               ("Furigana", self.var_furi, "Readings over kanji (F)")):
            c = tk.Checkbutton(row2, text=text, variable=var, command=self._options_changed, bg=PANEL, fg=FG,
                               selectcolor="#2a2f3a", activebackground=PANEL, activeforeground=FG)
            c.pack(side="right", padx=2)
            _Tip(c, tip)
        om = ttk.OptionMenu(row2, self.var_native, self.var_native.get(), "show", "hover", "hide",
                            command=lambda v: self._options_changed())
        om.pack(side="right", padx=2)
        _Tip(om, "English line: always shown, revealed on hover (E), or hidden")
        sp = ttk.OptionMenu(row, self.var_rate, "1.0", "0.5", "0.75", "0.9", "1.0", "1.1", "1.25", "1.5",
                            command=lambda v: self.mp and self.mp.set_rate(float(v)))
        sp.pack(side="right", padx=2)
        _Tip(sp, "Playback speed ( - / + )")
        self.offset_lbl = tk.Label(row, text="", bg=PANEL, fg=DIM, font=("Segoe UI", 9))
        self.offset_lbl.pack(side="right", padx=6)
        self.var_volume = tk.IntVar(value=int(self.settings.get("volume", 100)))
        self.vol_btn = tk.Button(row, text="🔊", command=self.toggle_mute, bg=PANEL, fg=FG, relief="flat",
                                 activebackground="#2a2f3a", activeforeground=FG, font=("Segoe UI Emoji", 10))
        self.vol_btn.pack(side="left", padx=(12, 0))
        _Tip(self.vol_btn, "Mute (V)")
        vol = ttk.Scale(row, from_=0, to=125, variable=self.var_volume, length=90, command=self._volume_changed)
        vol.pack(side="left")
        _Tip(vol, "Volume")

        side = tk.Frame(self, bg=PANEL, width=350)
        side.grid(row=0, column=1, sticky="ns")
        side.grid_propagate(False)
        side.rowconfigure(0, weight=1)
        side.columnconfigure(0, weight=1)
        self.side_tabs = ttk.Notebook(side)
        self.side_tabs.grid(row=0, column=0, sticky="nsew")
        tr = tk.Frame(self.side_tabs, bg=PANEL)
        tr.rowconfigure(1, weight=1)
        tr.columnconfigure(0, weight=1)
        self.side_tabs.add(tr, text=" Transcript ")
        self.info_lbl = tk.Label(tr, text="", bg=PANEL, fg=DIM, justify="left", anchor="w",
                                 font=("Segoe UI", 9), wraplength=320)
        self.info_lbl.grid(row=0, column=0, sticky="ew", padx=8, pady=6)
        self.transcript = ttk.Treeview(tr, columns=("t", "text"), show="headings", selectmode="browse")
        self.transcript.heading("t", text="time")
        self.transcript.heading("text", text="line")
        self.transcript.column("t", width=56, stretch=False)
        self.transcript.column("text", width=260)
        self.transcript.tag_configure("mt", foreground="#3d7fb8")
        self.transcript.tag_configure("locked", foreground="#999999")
        self.transcript.grid(row=1, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tr, command=self.transcript.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self.transcript.configure(yscrollcommand=sb.set)
        self.transcript.bind("<Double-1>", self._on_transcript_click)

        gr = tk.Frame(self.side_tabs, bg="#fbfbfd")
        gr.rowconfigure(0, weight=1)
        gr.columnconfigure(0, weight=1)
        self.side_tabs.add(gr, text=" Grammar ")
        self.grammar_txt = tk.Text(gr, wrap="word", bg="#fbfbfd", relief="flat", font=("Segoe UI", 10), padx=10,
                                   pady=8, cursor="arrow")
        self.grammar_txt.grid(row=0, column=0, sticky="nsew")
        gsb = ttk.Scrollbar(gr, command=self.grammar_txt.yview)
        gsb.grid(row=0, column=1, sticky="ns")
        self.grammar_txt.configure(yscrollcommand=gsb.set)
        g = self.grammar_txt
        g.tag_configure("line", font=("Yu Gothic UI", 15, "bold"), spacing3=4)
        g.tag_configure("en", foreground="#666", font=("Segoe UI", 9), spacing3=8)
        g.tag_configure("name", font=("Yu Gothic UI", 11, "bold"), foreground="#283593", spacing1=8)
        g.tag_configure("level", font=("Segoe UI", 8), foreground="#999")
        g.tag_configure("meaning", font=("Segoe UI", 10, "italic"))
        g.tag_configure("note", foreground="#444", font=("Segoe UI", 9), lmargin1=10, lmargin2=10)
        g.tag_configure("dim", foreground="#999", font=("Segoe UI", 9))
        self.explain_btn = ttk.Button(gr, text="Explain this line with Claude", command=self._explain_line)
        self.explain_btn.grid(row=1, column=0, columnspan=2, sticky="ew", padx=6, pady=6)
        self._grammar_line = None
        # select before binding: the notebook reports its first selection when it is first shown,
        # and that must agree with the saved toggle
        self.side_tabs.select(1 if self.var_grammar.get() else 0)
        self.side_tabs.bind("<<NotebookTabChanged>>", self._side_tab_changed)

    def bind_keys(self, root: tk.Tk):
        def k(seq, fn):
            root.bind(seq, lambda e: (None if isinstance(e.widget, (tk.Entry, ttk.Entry)) or not self.winfo_ismapped()
                                      else fn()))

        k("<space>", self.toggle_play)
        for s in ("<a>", "<Left>"):
            k(s, self.prev_line)
        for s in ("<d>", "<Right>"):
            k(s, self.next_line)
        for s in ("<s>", "<Down>"):
            k(s, self.replay_line)
        k("<e>", self.toggle_reveal)
        k("<v>", self.toggle_mute)
        k("<f>", lambda: (self.var_furi.set(not self.var_furi.get()), self._options_changed()))
        k("<q>", lambda: (self.var_autopause.set(not self.var_autopause.get()), self._options_changed()))
        k("<g>", lambda: (self.var_gate.set(not self.var_gate.get()), self._options_changed()))
        k("<n>", lambda: (self.var_grammar.set(not self.var_grammar.get()), self._options_changed()))
        k("<m>", lambda: (self.var_match.set(not self.var_match.get()), self._options_changed()))
        k("<k>", lambda: (self.var_speak.set(not self.var_speak.get()), self._options_changed()))
        k("<bracketleft>", lambda: self.nudge("tl", -100))
        k("<bracketright>", lambda: self.nudge("tl", 100))
        k("<braceleft>", lambda: self.nudge("nl", -100))
        k("<braceright>", lambda: self.nudge("nl", 100))
        k("<minus>", lambda: self.step_rate(-1))
        k("<equal>", lambda: self.step_rate(1))
        k("<plus>", lambda: self.step_rate(1))
        k("<F11>", self.app.toggle_fullscreen)

    # ----------------------------------------------------------------------------- VLC

    def _init_vlc(self):
        try:
            import vlc

            args = ["--no-sub-autodetect-file", "--no-video-title-show", "--quiet", "--no-spu", "--no-osd"]
            if os.environ.get("KOTOKASANE_NO_AUDIO"):  # automated screenshots: don't touch the user's audio
                args.append("--aout=adummy")
            self.vlc = vlc.Instance(*args)
            self.mp = self.vlc.media_player_new()
            self.mp.video_set_mouse_input(False)
            self.mp.video_set_key_input(False)
        except Exception as e:  # VLC missing or bitness mismatch
            self.vlc = None
            self.placeholder.configure(text=f"VLC not available: {e}\nInstall VLC (64-bit) and pip install python-vlc")

    def load(self, video: str, target: Track | None, native: Track | None, start_ms: int = 0):
        self.video = video
        self.target, self.native = target, native
        self.offsets = {"tl": 0, "nl": 0}
        self.paused_for_cue = None
        self.drilled = set()
        self.statuses = self.study.statuses()
        self._tl_cues = sorted(target.cues, key=lambda c: c.start) if target else []
        self._nl_cues = sorted(native.cues, key=lambda c: c.start) if native else []
        self._tl_starts = [c.start for c in self._tl_cues]
        self._nl_starts = [c.start for c in self._nl_cues]
        streams, duration = media.probe(video)
        self.duration = int(duration * 1000)
        self.audio_stream = media.pick_audio(streams, self.tl)
        self.scene_list = scenes.split_scenes(target.cues if target else [], self.duration)
        self.unlocked = self.study.unlocked(video_key(video))
        self.scene_vocab = {}
        self._fill_transcript()
        self._update_info()
        self.placeholder.place_forget()
        if self.mp is not None:
            m = self.vlc.media_new(video)
            m.add_option(":sub-track=-1")
            self.mp.set_media(m)
            self.mp.set_hwnd(self.video_frame.winfo_id())
            self.mp.play()
            self.after(400, lambda: self._after_start(start_ms))
        # shot changes make nicer scene breaks; find them in the background and re-split
        threading.Thread(target=self._find_cuts, args=(video,), daemon=True).start()

    def _after_start(self, start_ms):
        if self.mp is None:
            return
        self.mp.video_set_spu(-1)
        self._select_audio()
        self.mp.audio_set_mute(False)
        self.mp.audio_set_volume(int(self.var_volume.get()))
        if start_ms:
            self.seek_to(start_ms)
        self.mp.set_rate(float(self.var_rate.get()))

    def _select_audio(self):
        try:
            tracks = self.mp.audio_get_track_description() or []
        except Exception:
            return
        tracks = [(i, (n.decode("utf-8", "replace") if isinstance(n, bytes) else n)) for i, n in tracks if i >= 0]
        for i, name in tracks:
            if any(k in name.lower() for k in ("japanese", "jpn", "日本語")):
                self.mp.audio_set_track(i)
                return
        if self.audio_stream is not None and self.audio_stream.type_index < len(tracks):
            self.mp.audio_set_track(tracks[self.audio_stream.type_index][0])

    def _find_cuts(self, video):
        cache = Path(self.app.cache_path("cuts", video_key(video) + ".txt"))
        if cache.exists():
            cuts = [int(x) for x in cache.read_text().split()]
        else:
            cuts = scenes.detect_cuts(video)
            cache.parent.mkdir(exist_ok=True)
            cache.write_text(" ".join(map(str, cuts)))
        if video == self.video and cuts:
            self.app.call(lambda: self._apply_cuts(cuts))

    def _apply_cuts(self, cuts):
        self.cuts = cuts
        if not self.target:
            return
        before = [(s.start, s.end) for s in self.scene_list]
        self.scene_list = scenes.split_scenes(self.target.cues, self.duration, cuts)
        if [(s.start, s.end) for s in self.scene_list] != before:
            self.scene_vocab = {}
            self._fill_transcript()

    # ------------------------------------------------------------------------- controls

    def now(self) -> int:
        return self.clock.now()

    def toggle_play(self):
        if self.mp is None:
            return
        if self.mp.is_playing():
            self.mp.pause()
        else:
            if self._gate_needed(self.now()):
                return
            self.paused_for_cue = None
            self.mp.play()

    def seek_to(self, ms: int):
        if self.mp is None:
            return
        ms = max(0, int(ms))
        locked = self._first_locked_scene()
        if self.var_gate.get() and locked is not None and ms >= self.scene_list[locked].start:
            ms = self.scene_list[locked].start  # can't skip past a locked scene
        self.mp.set_time(ms)
        self.clock.jump(ms)
        self.paused_for_cue = None
        self._render(force=True)

    def _cue_at(self, cues, starts, t, offset):
        i = bisect.bisect_right(starts, t - offset) - 1
        out = []
        j = i
        while j >= 0 and j > i - 6:
            c = cues[j]
            if c.start + offset <= t < c.end + offset:
                out.append(c)
            j -= 1
        return list(reversed(out))

    def _recent(self, cues, starts, t, offset, within_ms: int = 5000) -> list[Cue]:
        i = bisect.bisect_right(starts, t - offset) - 1
        while i >= 0 and cues[i].kind == "sign":
            i -= 1
        if i >= 0 and t - (cues[i].end + offset) <= within_ms:
            return [cues[i]]
        return []

    def _line_starts(self):
        cues = self._tl_cues or self._nl_cues
        off = self.offsets["tl"] if self._tl_cues else self.offsets["nl"]
        return [c.start + off for c in cues if c.kind == "dialogue"]

    def prev_line(self):
        t = self.now()
        starts = self._line_starts()
        i = bisect.bisect_left(starts, t - 1500) - 1
        if i >= 0:
            self.seek_to(starts[i] - 150)

    def next_line(self):
        t = self.now()
        starts = self._line_starts()
        i = bisect.bisect_right(starts, t + 200)
        if i < len(starts):
            self.seek_to(starts[i] - 150)

    def replay_line(self):
        t = self.now()
        cur = self._cue_at(self._tl_cues, self._tl_starts, t, self.offsets["tl"]) or \
            self._cue_at(self._nl_cues, self._nl_starts, t, self.offsets["nl"])
        if cur:
            self.seek_to(cur[0].start + self.offsets["tl"] - 150)
        else:
            self.prev_line()
        if self.mp and not self.mp.is_playing():
            self.mp.play()

    def _volume_changed(self, _=None):
        v = int(float(self.var_volume.get()))
        if self.mp is not None:
            self.mp.audio_set_mute(False)
            self.mp.audio_set_volume(v)
        self.vol_btn.configure(text="🔇" if v == 0 else "🔊")
        self.settings["volume"] = v

    def toggle_mute(self):
        if self.mp is None:
            return
        muted = not self.mp.audio_get_mute()
        self.mp.audio_set_mute(muted)
        self.vol_btn.configure(text="🔇" if muted else "🔊")

    def toggle_reveal(self):
        self.reveal_native = not self.reveal_native
        self._render(force=True)

    def nudge(self, which: str, ms: int):
        self.offsets[which] += ms
        self.offset_lbl.configure(text=f"JP {self.offsets['tl']:+d} ms  EN {self.offsets['nl']:+d} ms")
        self._render(force=True)

    def step_rate(self, d):
        rates = ["0.5", "0.75", "0.9", "1.0", "1.1", "1.25", "1.5"]
        i = max(0, min(len(rates) - 1, rates.index(self.var_rate.get()) + d))
        self.var_rate.set(rates[i])
        if self.mp:
            self.mp.set_rate(float(rates[i]))

    def _options_changed(self):
        self.settings["auto_pause"] = self.var_autopause.get()
        self.settings["furigana"] = self.var_furi.get()
        self.settings["native_mode"] = self.var_native.get()
        self.settings["scene_gate"] = self.var_gate.get()
        self.settings["match_colors"] = self.var_match.get()
        self.settings["grammar_panel"] = self.var_grammar.get()
        self.settings["speak_on_hover"] = self.var_speak.get()
        self.settings["pause_on_hover"] = self.var_hoverpause.get()
        self.settings.save()
        self.side_tabs.select(1 if self.var_grammar.get() else 0)
        self._fill_transcript()
        self._render(force=True)

    def _on_seek_drag(self, v):
        self._dragging = True

    def _on_seek_release(self, e):
        self._dragging = False
        if self.duration:
            self.seek_to(self.seek_var.get() / 1000 * self.duration)

    def _on_transcript_click(self, e):
        sel = self.transcript.selection()
        if sel and sel[0].startswith("c"):
            self.seek_to(int(sel[0][1:].split("_")[0]) + self.offsets["tl"] - 150)

    # -------------------------------------------------------------------------- the loop

    def _tick(self):
        try:
            self._tick_inner()
        finally:
            self.after(25, self._tick)

    def _tick_inner(self):
        if self.mp is None or not self.video:
            return
        playing = bool(self.mp.is_playing())
        self.clock.update(self.mp.get_time(), playing, self.mp.get_rate())
        t = self.now()
        self.play_btn.configure(text="⏸" if playing else "▶")
        if self.duration and not self._dragging:
            self.seek_var.set(t / self.duration * 1000)
        self.time_lbl.configure(text=f"{_fmt(t)} / {_fmt(self.duration)}")
        if playing and self._gate_needed(t):
            return
        # auto-pause at the end of each line
        if playing and self.var_autopause.get():
            cur = self._current_tl
            if cur is not None and cur is not self.paused_for_cue and t >= cur.end + self.offsets["tl"] - 40:
                self.mp.set_pause(1)
                self.paused_for_cue = cur
        self._render()

    _current_tl = None
    _last_key = None

    def _render(self, force: bool = False):
        t = self.now()
        tl = [c for c in self._cue_at(getattr(self, "_tl_cues", []), getattr(self, "_tl_starts", []), t,
                                      self.offsets["tl"]) if c.kind != "sign"]
        nl = [c for c in self._cue_at(getattr(self, "_nl_cues", []), getattr(self, "_nl_starts", []), t,
                                      self.offsets["nl"]) if c.kind != "sign"]
        if self.mp is not None and not self.mp.is_playing():
            # Paused: keep the line you just heard on screen so it can be read and clicked.
            if not tl:
                tl = self._recent(getattr(self, "_tl_cues", []), getattr(self, "_tl_starts", []), t, self.offsets["tl"])
            if not nl:
                nl = self._recent(getattr(self, "_nl_cues", []), getattr(self, "_nl_starts", []), t, self.offsets["nl"])
        if tl:
            self._current_tl = tl[-1]
        scene = self._scene_index(t)
        key = (tuple(id(c) for c in tl), tuple(id(c) for c in nl), scene, self.reveal_native)
        if key == self._last_key and not force:
            return
        self._last_key = key
        self._highlight_transcript(tl)
        self._draw(tl, nl, scene)

    # ------------------------------------------------------------------------- drawing

    def _vocab_colors(self, scene: int | None) -> dict[str, str]:
        if scene is None or not self.var_gate.get():
            return {}
        return {v.lemma: v.color for v in self.scene_vocab.get(scene, [])}

    # The subtitle area has a fixed size (two Japanese rows with furigana + two English rows) so the
    # video above it never resizes. Japanese sits on a fixed baseline just above the English, which
    # always starts at the same height; a line needing more rows is drawn smaller instead.
    PAD, GAP, JP_ROWS, EN_ROWS = 8, 6, 2, 2

    def _row_h(self, jp, ruby) -> int:
        return ruby.metrics("linespace") + jp.metrics("linespace") + 2

    def _sub_area_height(self) -> int:
        en_h = self.en_font.metrics("linespace") + 2
        return self.PAD * 2 + self.JP_ROWS * self._row_h(self.jp_font, self.ruby_font) + self.GAP + self.EN_ROWS * en_h

    def _draw(self, tl: list[Cue], nl: list[Cue], scene: int | None):
        cv = self.canvas
        cv.delete("all")
        self._hide_card()
        width = max(200, cv.winfo_width())
        gate_colors = self._vocab_colors(scene)
        native_text = " ".join(c.text.replace("\n", " ") for c in nl)
        # colour pairs: Japanese word (by object) <-> English character spans
        word_colors: dict[int, str] = {}
        en_spans: list[tuple[int, int, str]] = []
        all_words = [w for cue in tl for line in cue.text.split("\n") for w in self._analyze(line)]
        if self.var_match.get() and native_text and all_words:
            for p in align.align(all_words, native_text, dictmod.shared(), reserved=gate_colors):
                word_colors[id(all_words[p.jp_index])] = p.color
                en_spans += [(a, b, p.color) for a, b in p.en_spans]
        for w in all_words:
            if w.lemma in gate_colors:
                word_colors[id(w)] = gate_colors[w.lemma]

        jp_top = self.PAD
        jp_bottom = jp_top + self.JP_ROWS * self._row_h(self.jp_font, self.ruby_font)
        en_top = jp_bottom + self.GAP

        # Japanese: pick the font size that fits, then stack rows upward from the baseline
        for jp, ruby in ((self.jp_font, self.ruby_font), (self.jp_font_s, self.ruby_font_s)):
            rows = [(cue, row) for cue in tl for text_line in cue.text.split("\n")
                    for row in self._layout_line(text_line, width - 40, jp, ruby)]
            row_h = self._row_h(jp, ruby)
            if len(rows) * row_h <= jp_bottom - jp_top:
                break
        ruby_h, line_h = ruby.metrics("linespace"), jp.metrics("linespace")
        y = max(jp_top - row_h, jp_bottom - len(rows) * row_h)  # overflow (very rare) goes off the top
        for cue, row in rows:
            badge = "MT" if cue.mt else ("ASR" if cue.style == "ASR" else "")
            total = sum(w for _, w in row)
            x = (width - total) / 2
            if badge:
                cv.create_text(x - 8, y + ruby_h + line_h / 2, text=badge, anchor="e",
                               fill=MT_FG if badge == "MT" else ASR_FG, font=("Segoe UI", 8, "bold"))
            for word, w in row:
                self._draw_word(word, x, y, ruby_h, line_h, word_colors.get(id(word)), word.lemma in gate_colors,
                                cue, jp, ruby)
                x += w
            y += row_h

        mode = self.var_native.get()
        if nl and mode != "hide":
            show = mode == "show" or self.reveal_native
            fg = MT_FG if any(c.mt for c in nl) else "#d6d6d6"
            if show:
                font = self.en_font
                if len(self._native_rows(native_text, width, font)) > self.EN_ROWS:
                    font = self.en_font_s
                self._draw_native(native_text, en_spans, en_top, width, fg, font)
            else:
                w = min(width - 80, self.en_font.measure(native_text) + 20)
                cv.create_rectangle(width / 2 - w / 2, en_top, width / 2 + w / 2, en_top + 24, fill="#2a2f3a",
                                    outline="", tags=("native",))
                cv.create_text(width / 2, en_top + 12, text="English: hover or press E", fill=DIM,
                               font=("Segoe UI", 9), tags=("native",))
            cv.tag_bind("native", "<Enter>", lambda e: self._hover_native(True))
            cv.tag_bind("native", "<Leave>", lambda e: self._hover_native(False))
        self._draw_legend(scene)
        self._update_grammar(tl, native_text)

    def _native_rows(self, text: str, width: int, font):
        space = font.measure(" ")
        rows, row, row_w = [], [], 0
        for m in re.finditer(r"\S+", text):
            ww = font.measure(m.group(0))
            if row and row_w + space + ww > width - 60:
                rows.append((row, row_w))
                row, row_w = [], 0
            row_w += (space if row else 0) + ww
            row.append((m, ww))
        if row:
            rows.append((row, row_w))
        return rows

    def _draw_native(self, text: str, spans, y: float, width: int, fg: str, font) -> float:
        """English line word by word so matched words can carry their pair colour."""
        cv = self.canvas
        space = font.measure(" ")
        lh = font.metrics("linespace")
        for row, row_w in self._native_rows(text, width, font):
            x = (width - row_w) / 2
            for m, ww in row:
                color = next((c for a, b, c in spans if a < m.end() and m.start() < b), None)
                cv.create_text(x, y, text=m.group(0), anchor="nw", fill=color or fg, font=font, tags=("native",))
                if color:
                    cv.create_line(x, y + lh, x + ww, y + lh, fill=color, width=1, tags=("native",))
                x += ww + space
            y += lh + 2
        return y

    def _hover_native(self, on):
        if self.var_native.get() == "hover" and self.reveal_native != on:
            self.reveal_native = on
            self._render(force=True)

    @lru_cache(maxsize=2048)
    def _analyze(self, text: str):
        return nlp.words(text, dictmod.shared())

    def _layout_line(self, text: str, max_w: int, jp=None, ruby=None):
        """Words of one line, wrapped into rows: [[(word, width), ...], ...]."""
        jp, ruby = jp or self.jp_font, ruby or self.ruby_font
        rows, row, row_w = [], [], 0
        for w in self._analyze(text):
            ww = self._word_width(w, jp, ruby)
            if row and row_w + ww > max_w:
                rows.append(row)
                row, row_w = [], 0
            row.append((w, ww))
            row_w += ww
        if row:
            rows.append(row)
        return rows

    def _word_width(self, w: nlp.Word, jp=None, ruby_font=None) -> int:
        jp, ruby_font = jp or self.jp_font, ruby_font or self.ruby_font
        if not self.var_furi.get():
            return jp.measure(w.text)
        total = 0
        for piece, ruby in nlp.furigana(w.text, w.reading):
            total += max(jp.measure(piece), ruby_font.measure(ruby) if ruby else 0)
        return total

    def _draw_word(self, w: nlp.Word, x, y, ruby_h, line_h, color, strong, cue, font=None, ruby_font=None):
        """`color`: pair/drill colour for this word; `strong`: it's a Scene Gate word (thick underline)."""
        cv = self.canvas
        tag = f"w{id(w)}_{x:.0f}_{y}"
        status = self.statuses.get(w.lemma, NEW)
        fg = color or FG
        font, ruby_font = font or self.jp_font, ruby_font or self.ruby_font
        x0 = x
        for piece, ruby in (nlp.furigana(w.text, w.reading) if self.var_furi.get() else [(w.text, None)]):
            pw = max(font.measure(piece), ruby_font.measure(ruby) if ruby else 0)
            if ruby:
                cv.create_text(x + pw / 2, y + ruby_h / 2, text=ruby, fill=color or "#c9c9c9",
                               font=ruby_font, tags=(tag,))
            cv.create_text(x + pw / 2, y + ruby_h + line_h / 2, text=piece, fill=fg, font=font, tags=(tag,))
            x += pw
        if w.is_content:
            if color:
                cv.create_line(x0, y + ruby_h + line_h, x, y + ruby_h + line_h, fill=color, width=3 if strong else 1,
                               tags=(tag,))
            elif status in STATUS_COLORS:
                cv.create_line(x0 + 2, y + ruby_h + line_h, x - 2, y + ruby_h + line_h, fill=STATUS_COLORS[status],
                               width=1, dash=(2, 2) if status == NEW else None, tags=(tag,))
            hit = cv.create_rectangle(x0, y, x, y + ruby_h + line_h, outline="", fill="", tags=(tag,))
            cv.tag_lower(hit)
            cv.tag_bind(tag, "<Button-1>", lambda e, w=w, c=cue: self.show_lookup(w, c, e))
            cv.tag_bind(tag, "<Enter>", lambda e, w=w, c=cue, box=(x0, y, x, y + ruby_h + line_h):
                        self._hover_word(w, c, box))
            cv.tag_bind(tag, "<Leave>", lambda e: self._leave_word())

    # ---------------------------------------------------------------------- hover card

    _card = None
    _card_job = None
    _paused_by_hover = False

    def _pointer_over(self, widget) -> bool:
        try:
            x, y = widget.winfo_pointerxy()
            return (widget.winfo_rootx() <= x < widget.winfo_rootx() + widget.winfo_width()
                    and widget.winfo_rooty() <= y < widget.winfo_rooty() + widget.winfo_height())
        except tk.TclError:
            return False

    def _hover_pause(self):
        if not self.var_hoverpause.get() or self.mp is None or self._paused_by_hover:
            return
        if self.mp.is_playing():
            self.mp.set_pause(1)
            self._paused_by_hover = True
            self.after(120, self._hover_resume_check)

    def _hover_resume_check(self):
        """Poll the pointer: resume once it's off the subtitles and off any card."""
        if not self._paused_by_hover:
            return
        on_card = self._card is not None and self._card.winfo_exists() and self._pointer_over(self._card)
        popup = getattr(self, "_popup", None)
        popup_open = popup is not None and popup.winfo_exists()
        if self._pointer_over(self.canvas) or on_card or popup_open or self.gate_open:
            self.after(120, self._hover_resume_check)
            return
        self._paused_by_hover = False
        if self.mp is not None and not self.mp.is_playing():
            self.mp.play()

    def _hover_word(self, w, cue, box):
        self.canvas.configure(cursor="hand2")
        if self._card_job:
            self.after_cancel(self._card_job)
            self._card_job = None
        if self._card is not None and self._card.word is w:
            self._card.keep()
            return

        def show():
            self._card_job = None
            self._hide_card()
            x = self.canvas.winfo_rootx() + box[0]
            y = self.canvas.winfo_rooty() + box[1]
            word_box = (x, y, self.canvas.winfo_rootx() + box[2], self.canvas.winfo_rooty() + box[3])
            self._card = WordCard(self, w, cue, x, y, box[3] - box[1], word_box)
            if self.var_speak.get():
                from . import tts

                tts.speaker().say(w.reading or w.text)

        self._card_job = self.after(350, show)

    def _leave_word(self):
        self.canvas.configure(cursor="")
        if self._card_job:
            self.after_cancel(self._card_job)
            self._card_job = None
        if self._card is not None:
            self._card.leave_soon()

    def _hide_card(self):
        if self._card is not None:
            try:
                self._card.destroy()
            except tk.TclError:
                pass
            self._card = None

    # -------------------------------------------------------------------- grammar panel

    def _side_tab_changed(self, e=None):
        on = self.side_tabs.index("current") == 1
        if on != self.var_grammar.get():
            self.var_grammar.set(on)
            self.settings["grammar_panel"] = on
            self.settings.save()
        if on:
            self._grammar_line = None
            self._render(force=True)

    def _update_grammar(self, tl: list[Cue], native: str):
        if not self.var_grammar.get() or not tl:
            return
        line = " ".join(c.text.replace("\n", " ") for c in tl)
        if line == self._grammar_line:
            return
        self._grammar_line = line
        self._grammar_native = native
        g = self.grammar_txt
        g.configure(state="normal")
        g.delete("1.0", "end")
        g.insert("end", line + "\n", ("line",))
        if native:
            g.insert("end", native + "\n", ("en",))
        points = grammar.analyze(line)
        palette = ["#fff3c4", "#d7f5dd", "#dbeafe", "#fde2e4", "#ede0ff", "#ffe6cc"]
        for k, p in enumerate(points):
            tag = f"hl{k}"
            g.tag_configure(tag, background=palette[k % len(palette)])
            g.tag_add(tag, f"1.{p.start}", f"1.{p.end}")
            matched = line[p.start:p.end]
            if not p.name.startswith(matched):  # "の (particle)" already shows the text
                g.insert("end", f"{matched}  ", (tag, "name"))
            g.insert("end", p.name + "  ", (tag, "name") if p.name.startswith(matched) else ("name",))
            if p.level:
                g.insert("end", p.level, ("level",))
            g.insert("end", "\n" + p.meaning + "\n", ("meaning",))
            g.insert("end", p.note + "\n", ("note",))
        if not points:
            g.insert("end", "\nNo grammar patterns recognised in this line.\n", ("dim",))
        g.insert("end", "\nHover a word in the subtitles for its breakdown; click it for the dictionary and cards.\n",
                 ("dim",))
        g.configure(state="disabled")

    def _explain_line(self):
        line, native = self._grammar_line, getattr(self, "_grammar_native", "")
        if not line:
            return
        g = self.grammar_txt
        g.configure(state="normal")
        g.insert("end", "\nAsking Claude…\n", ("dim",))
        g.configure(state="disabled")

        def work():
            try:
                text = grammar.explain_with_claude(line, native, self.settings)
            except Exception as e:
                text = f"Couldn't get an explanation: {e}"

            def show():
                if self._grammar_line != line:
                    return
                g.configure(state="normal")
                g.insert("end", "\n── Claude ──\n", ("name",))
                g.insert("end", text + "\n", ("note",))
                g.configure(state="disabled")
                g.see("end")

            self.app.call(show)

        threading.Thread(target=work, daemon=True).start()

    def _draw_legend(self, scene):
        for ch in self.legend.winfo_children():
            ch.destroy()
        if scene is None or not self.var_gate.get():
            return
        for v in self.scene_vocab.get(scene, []):
            lbl = tk.Label(self.legend, text=f"{v.lemma}  {v.meaning.split(';')[0][:28]}", bg=BG, fg=v.color,
                           font=("Yu Gothic UI", 10, "bold"))
            lbl.pack(side="left", padx=8, pady=2)

    # ----------------------------------------------------------------------- transcript

    def _fill_transcript(self):
        tv = self.transcript
        tv.delete(*tv.get_children())
        if not self.target:
            return
        gate = self.var_gate.get()
        for s in self.scene_list:
            locked = gate and s.index not in self.unlocked
            tv.insert("", "end", iid=f"s{s.index}", values=(_fmt(s.start), f"── Scene {s.index + 1}"
                                                             + (" 🔒" if locked else "") + " ──"), tags=("locked",))
            if locked:
                continue
            for c in s.cues:
                if c.kind == "sign":
                    continue
                tv.insert("", "end", iid=f"c{c.start}_{id(c)}", values=(_fmt(c.start), c.text.replace("\n", " ")),
                          tags=("mt",) if c.mt else ())

    def _highlight_transcript(self, tl: list[Cue]):
        if not tl:
            return
        iid = f"c{tl[-1].start}_{id(tl[-1])}"
        if self.transcript.exists(iid):
            self.transcript.selection_set(iid)
            self.transcript.see(iid)

    def _update_info(self):
        parts = []
        if self.target:
            parts.append(f"JP: {self.target.source}")
        if self.native:
            parts.append(f"EN: {self.native.source}")
        if not dictmod.installed():
            parts.append("Dictionary not installed: Settings → Download dictionary")
        self.info_lbl.configure(text="\n".join(parts))

    # ---------------------------------------------------------------------------- scenes

    def _scene_index(self, t: int) -> int | None:
        for s in self.scene_list:
            if s.start <= t < s.end:
                return s.index
        return None

    def _first_locked_scene(self) -> int | None:
        if not self.var_gate.get() or dictmod.shared() is None:  # no dictionary, no drills
            return None
        for s in self.scene_list:
            if s.index not in self.unlocked:
                return s.index
        return None

    def _gate_needed(self, t: int) -> bool:
        """Pause and open the drill if playback is inside (or about to enter) a locked scene."""
        if not self.var_gate.get() or self.gate_open or not self.scene_list:
            return False
        idx = self._scene_index(t + 80)
        if idx is None or idx in self.unlocked:
            if idx is not None:
                self._ensure_vocab(idx)
            return False
        d = dictmod.shared()
        items = self._ensure_vocab(idx) if d else []
        if not items:  # nothing new to learn (or no dictionary): unlock silently
            self._unlock(idx)
            return False
        if self.mp:
            self.mp.set_pause(1)
        scene = self.scene_list[idx]
        if abs(t - scene.start) > 1500:
            self.mp.set_time(scene.start)
            self.clock.jump(scene.start)
        self.gate_open = True
        GateDialog(self, scene, items, self._native_for)
        return True

    def _ensure_vocab(self, idx: int) -> list[scenes.VocabItem]:
        if idx in self.scene_vocab:
            return self.scene_vocab[idx]
        d = dictmod.shared()
        if d is None:
            return []
        already = {v.lemma for i, vs in self.scene_vocab.items() if i < idx for v in vs}
        items = scenes.vocab_for_scene(self.scene_list[idx], d, self.statuses, int(self.settings["gate_words"]),
                                       already, include_mt=bool(self.settings["mine_from_mt"]))
        self.scene_vocab[idx] = items
        return items

    def _unlock(self, idx: int):
        self.unlocked.add(idx)
        self.study.unlock(video_key(self.video), idx)
        self._fill_transcript()

    def gate_finished(self, scene: scenes.Scene, passed: bool, known: list[str]):
        self.gate_open = False
        for lemma in known:
            self.study.set_status(lemma, KNOWN)
            self.statuses[lemma] = KNOWN
        if passed:
            self._unlock(scene.index)
            for v in self.scene_vocab.get(scene.index, []):
                if v.lemma in known:
                    continue
                if self.statuses.get(v.lemma, NEW) == NEW:
                    self.study.set_status(v.lemma, LEARNING)
                    self.statuses[v.lemma] = LEARNING
                self.add_card(v.lemma, v.reading, v.meaning, v.example, quiet=True)
            self._render(force=True)
            if self.mp:
                self.mp.play()

    def _native_for(self, cue: Cue) -> str:
        best, best_ov = "", 0
        for c in self._nl_cues:
            ov = min(c.end, cue.end) - max(c.start, cue.start)
            if ov > best_ov:
                best, best_ov = c.text, ov
        return best

    # --------------------------------------------------------------------------- lookup

    def show_lookup(self, w: nlp.Word, cue: Cue, event):
        if self.mp and self.mp.is_playing():
            self.mp.set_pause(1)
        self._hide_card()
        self._popup = LookupPopup(self, w, cue, event.x_root, event.y_root)

    def set_status(self, lemma: str, status: str):
        self.study.set_status(lemma, status)
        self.statuses[lemma] = status
        self._render(force=True)

    def add_card(self, lemma, reading, meaning, cue: Cue, quiet=False) -> str:
        tag = "mt" if cue.mt else ("asr" if cue.style == "ASR" else "")
        if cue.mt and not self.settings["mine_from_mt"]:
            return "Not added: this line is machine translated (Settings → allow mining MT lines)"
        native = self._native_for(cue)
        video, start, end = self.video, cue.start + self.offsets["tl"], cue.end + self.offsets["tl"]
        media_dir = self.study.media_dir()
        stem = f"ds_{video_key(video)}_{start}"
        audio, image = media_dir / f"{stem}.mp3", media_dir / f"{stem}.jpg"
        card_id = self.study.add_card(lemma, reading, meaning, cue.text.replace("\n", " "), native, video,
                                      start, end, str(audio), str(image), tag)

        def work():
            media.extract_clip(video, start, end, audio, self.audio_stream)
            media.extract_frame(video, (start + end) // 2, image)

        threading.Thread(target=work, daemon=True).start()
        if not quiet:
            self.app.status(f"Card added: {lemma}")
        return f"Added card #{card_id}"


# ----------------------------------------------------------------------------- popups


class WordCard(tk.Toplevel):
    """Hover card for a Japanese word: meaning, how the word is built, and each kanji with its
    readings, meanings and animated stroke order."""

    BG = "#fdfdfd"

    def __init__(self, player: "PlayerTab", w: nlp.Word, cue: Cue, x: int, y: int, word_h: int,
                 word_box: tuple[int, int, int, int] = (0, 0, 0, 0)):
        super().__init__(player)
        self.player, self.word, self.word_box = player, w, word_box
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=self.BG, highlightthickness=1, highlightbackground="#c8c8c8")
        self._leave_job = None
        self._anims = []
        bg = self.BG
        d = dictmod.shared()
        entries = d.lookup(w.lemma, w.lemma_reading, 2) if d else []
        e0 = entries[0] if entries else None
        head = tk.Frame(self, bg=bg)
        head.pack(fill="x", padx=12, pady=(10, 0))
        tk.Label(head, text=w.lemma, font=("Yu Gothic UI", 20, "bold"), bg=bg).pack(side="left")
        tk.Label(head, text=f"  {e0.reading if e0 else w.lemma_reading}", font=("Yu Gothic UI", 12), fg="#555",
                 bg=bg).pack(side="left", anchor="s", pady=(0, 3))
        if e0 and e0.senses and e0.senses[0]["pos"]:
            tk.Label(head, text="  " + ", ".join(e0.senses[0]["pos"][:2]), font=("Segoe UI", 8), fg="#999",
                     bg=bg).pack(side="left", anchor="s", pady=(0, 5))
        body = tk.Frame(self, bg=bg)
        body.pack(fill="x", padx=12)
        if e0:
            for i, sense in enumerate(e0.senses[:3], 1):
                tk.Label(body, text=f"{i}. " + "; ".join(sense["gloss"][:4]), bg=bg, font=("Segoe UI", 10),
                         wraplength=420, justify="left").pack(anchor="w")
        elif d is None:
            tk.Label(body, text="Dictionary not installed (Settings tab)", bg=bg, fg="#a33").pack(anchor="w")
        else:
            tk.Label(body, text="(no dictionary entry)", bg=bg, fg="#888").pack(anchor="w")

        parts = grammar.breakdown(w, d)
        if len(parts) > 1 or (parts and w.text != w.lemma):
            tk.Label(self, text="How it's built", bg=bg, fg="#283593", font=("Segoe UI", 9, "bold")).pack(
                anchor="w", padx=12, pady=(8, 0))
            bd = tk.Frame(self, bg=bg)
            bd.pack(fill="x", padx=16)
            for piece, desc in parts:
                row = tk.Frame(bd, bg=bg)
                row.pack(fill="x")
                tk.Label(row, text=piece, width=6, anchor="w", bg=bg, font=("Yu Gothic UI", 11, "bold")).pack(side="left")
                tk.Label(row, text=desc, bg=bg, font=("Segoe UI", 9), wraplength=360, justify="left").pack(side="left")

        chars = list(dict.fromkeys(ch for ch in w.lemma if nlp.KANJI.match(ch)))[:4]
        if chars:
            tk.Label(self, text="Kanji", bg=bg, fg="#283593", font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=12,
                                                                                          pady=(8, 0))
            kdb = kanjimod.shared()
            for ch in chars:
                k = kdb.get(ch) if kdb else None
                row = tk.Frame(self, bg=bg)
                row.pack(fill="x", padx=12, pady=3)
                cv = tk.Canvas(row, width=84, height=84, bg="white", highlightthickness=1, highlightbackground="#ddd")
                cv.pack(side="left")
                info = tk.Frame(row, bg=bg)
                info.pack(side="left", fill="x", padx=8)
                if k is None:
                    cv.create_text(42, 42, text=ch, font=("Yu Gothic UI", 40))
                    tk.Label(info, text="Kanji details and stroke order: Settings → Download kanji data",
                             bg=bg, fg="#888", font=("Segoe UI", 9), wraplength=300, justify="left").pack(anchor="w")
                    continue
                tk.Label(info, text=", ".join(k.meanings[:5]), bg=bg, font=("Segoe UI", 10, "bold"), wraplength=320,
                         justify="left").pack(anchor="w")
                if k.on:
                    tk.Label(info, text="On: " + "、".join(k.on[:4]), bg=bg, font=("Yu Gothic UI", 10)).pack(anchor="w")
                if k.kun:
                    tk.Label(info, text="Kun: " + "、".join(k.kun[:4]), bg=bg, font=("Yu Gothic UI", 10)).pack(anchor="w")
                meta = [f"{k.strokes} strokes"]
                if k.grade:
                    meta.append(f"grade {k.grade}" if k.grade <= 6 else "secondary school" if k.grade == 8 else "jinmeiyō")
                if k.jlpt:
                    meta.append(f"old JLPT {k.jlpt}")
                if k.freq:
                    meta.append(f"#{k.freq} most common")
                tk.Label(info, text=" · ".join(meta), bg=bg, fg="#888", font=("Segoe UI", 8)).pack(anchor="w")
                if k.paths:
                    self._animate(cv, k.paths)
                else:
                    cv.create_text(42, 42, text=ch, font=("Yu Gothic UI", 40))
        tk.Label(self, text="click the word for word status and flashcards", bg=bg, fg="#aaa",
                 font=("Segoe UI", 8)).pack(anchor="e", padx=10, pady=(6, 6))
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        cw, ch_ = self.winfo_width(), self.winfo_height()
        top = y - ch_ - 8 if y - ch_ - 8 > 0 else y + word_h + 8
        self.geometry(f"+{int(max(0, min(x, sw - cw - 8)))}+{int(max(0, min(top, sh - ch_ - 8)))}")

    def _animate(self, cv: tk.Canvas, paths: list[str]):
        """Draw strokes one after another (numbered), pause, then start again."""
        scale = 84 / 109
        strokes = [[(px * scale, py * scale) for px, py in kanjimod.path_points(d_)] for d_ in paths]
        for pts in strokes:  # faint full character underneath
            if len(pts) > 1:
                cv.create_line(*[c for p in pts for c in p], fill="#e6e6e6", width=4, capstyle="round", smooth=True)
        state = {"stroke": 0, "point": 1}

        def step():
            if not self.winfo_exists():
                return
            k, n = state["stroke"], state["point"]
            if k >= len(strokes):
                state.update(stroke=0, point=1)
                cv.after(1400, lambda: (cv.delete("anim"), step()))
                return
            pts = strokes[k]
            if n == 1 and pts:
                cv.create_text(pts[0][0] - 4, pts[0][1] - 4, text=str(k + 1), fill="#c0392b", font=("Segoe UI", 7),
                               tags=("anim",))
            if n < len(pts):
                cv.create_line(pts[n - 1][0], pts[n - 1][1], pts[n][0], pts[n][1], fill="#222", width=4,
                               capstyle="round", tags=("anim",))
                state["point"] = n + 1
                cv.after(12, step)
            else:
                state.update(stroke=k + 1, point=1)
                cv.after(140, step)

        cv.after(200, step)

        self._away = 0
        self.after(150, self._watch)

    def _watch(self):
        """Close once the pointer has been off both the word and this card for ~300 ms."""
        if not self.winfo_exists():
            return
        try:
            x, y = self.winfo_pointerxy()
            on_card = (self.winfo_rootx() <= x < self.winfo_rootx() + self.winfo_width()
                       and self.winfo_rooty() <= y < self.winfo_rooty() + self.winfo_height())
            a, b, c, d = self.word_box
            on_word = a <= x < c and b - 6 <= y < d + 6
        except tk.TclError:
            return
        self._away = 0 if (on_card or on_word) else self._away + 1
        if self._away >= 2:
            self._close()
            return
        self.after(150, self._watch)

    def keep(self):
        self._away = 0

    def leave_soon(self):
        pass  # _watch decides

    def _close(self):
        if self.player._card is self:
            self.player._card = None
        try:
            self.destroy()
        except tk.TclError:
            pass


class LookupPopup(tk.Toplevel):
    def __init__(self, player: PlayerTab, w: nlp.Word, cue: Cue, x, y):
        super().__init__(player)
        self.player = player
        self.overrideredirect(True)
        self.configure(bg="#fdfdfd", highlightthickness=1, highlightbackground="#bbbbbb")
        self.attributes("-topmost", True)
        d = dictmod.shared()
        entries = d.lookup(w.lemma, w.lemma_reading, 3) if d else []
        pad = {"padx": 12, "anchor": "w"}
        head = tk.Frame(self, bg="#fdfdfd")
        head.pack(fill="x", pady=(10, 2), padx=12)
        tk.Label(head, text=w.lemma, font=("Yu Gothic UI", 22, "bold"), bg="#fdfdfd").pack(side="left")
        tk.Label(head, text=f"  【{entries[0].reading if entries else w.lemma_reading}】",
                 font=("Yu Gothic UI", 13), bg="#fdfdfd", fg="#555").pack(side="left")
        if w.text != w.lemma:
            tk.Label(self, text=f"as written: {w.text}", bg="#fdfdfd", fg="#777", font=("Segoe UI", 9)).pack(**pad)
        if not entries:
            tk.Label(self, text="No dictionary entry" if d else "Dictionary not installed (Settings tab)",
                     bg="#fdfdfd", fg="#a33").pack(**pad, pady=6)
        for e in entries:
            if e is not entries[0]:
                tk.Label(self, text=f"{e.headword}【{e.reading}】", bg="#fdfdfd", fg="#333",
                         font=("Yu Gothic UI", 11, "bold")).pack(**pad, pady=(6, 0))
            for i, s in enumerate(e.senses[:4], 1):
                pos = ", ".join(s["pos"][:2])
                tk.Label(self, text=f"{i}. {'; '.join(s['gloss'][:4])}" + (f"   ({pos})" if pos else ""),
                         bg="#fdfdfd", wraplength=380, justify="left", font=("Segoe UI", 10)).pack(**pad)
        status = player.statuses.get(w.lemma, NEW)
        row = tk.Frame(self, bg="#fdfdfd")
        row.pack(fill="x", padx=10, pady=10)
        for label, st in (("Known", KNOWN), ("Learning", LEARNING), ("Ignore", IGNORED)):
            b = tk.Button(row, text=("✓ " if status == st else "") + label, relief="groove",
                          command=lambda st=st: (player.set_status(w.lemma, st), self.destroy()))
            b.pack(side="left", padx=2)
        meaning = entries[0].short(3) if entries else ""
        reading = entries[0].reading if entries else w.lemma_reading
        card_btn = tk.Button(row, text="＋ Card", relief="groove",
                             command=lambda: (self.msg.configure(text=player.add_card(w.lemma, reading, meaning, cue))))
        card_btn.pack(side="left", padx=6)
        if cue.mt and not player.settings["mine_from_mt"]:
            card_btn.configure(state="disabled")
        tk.Button(row, text="jisho", relief="flat", fg="#36c",
                  command=lambda: webbrowser.open(f"https://jisho.org/search/{w.lemma}")).pack(side="right")
        self.msg = tk.Label(self, text="", bg="#fdfdfd", fg="#2a7", font=("Segoe UI", 9))
        self.msg.pack(**pad, pady=(0, 6))
        if cue.mt:
            tk.Label(self, text="This line is machine translated, not native Japanese.", bg="#fdfdfd", fg="#b55",
                     font=("Segoe UI", 8)).pack(**pad, pady=(0, 6))
        self.update_idletasks()
        sw = self.winfo_screenwidth()
        self.geometry(f"+{min(x, sw - self.winfo_width() - 10)}+{max(0, y - self.winfo_height() - 20)}")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<FocusOut>", lambda e: self.after(150, self._maybe_close))
        self.focus_force()

    def _maybe_close(self):
        try:
            if self.focus_get() is None or not str(self.focus_get()).startswith(str(self)):
                self.destroy()
        except (tk.TclError, KeyError):
            self.destroy()


class GateDialog(tk.Toplevel):
    """Learn the scene's words, then answer one question per word; misses come back until right."""

    def __init__(self, player: PlayerTab, scene: scenes.Scene, items: list[scenes.VocabItem], native_for):
        super().__init__(player)
        self.player, self.scene, self.items, self.native_for = player, scene, items, native_for
        self.known: list[str] = []
        self.title(f"Scene {scene.index + 1}: unlock")
        self.configure(bg="#fafafa")
        self.geometry("760x560")
        self.transient(player.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda e: self.cancel())
        self.body = tk.Frame(self, bg="#fafafa")
        self.body.pack(fill="both", expand=True, padx=18, pady=12)
        self.show_intro()
        self.grab_set()
        self.focus_force()

    def clear(self):
        for ch in self.body.winfo_children():
            ch.destroy()

    def _example(self, parent, v: scenes.VocabItem, size=14):
        """The example sentence with the word in its colour."""
        t = tk.Text(parent, height=2, bg="#20232b", fg="#eeeeee", relief="flat", wrap="word",
                    font=("Yu Gothic UI", size), padx=10, pady=6)
        text = v.example.text.replace("\n", " ")
        t.insert("1.0", text)
        t.tag_configure("hl", foreground=v.color, font=("Yu Gothic UI", size, "bold"), underline=True)
        i = text.find(v.surface)
        if i < 0:
            i = text.find(v.lemma)
        if i >= 0:
            t.tag_add("hl", f"1.{i}", f"1.{i + len(v.surface if text.find(v.surface) >= 0 else v.lemma)}")
        t.configure(state="disabled")
        return t

    def show_intro(self):
        self.clear()
        tk.Label(self.body, text=f"Scene {self.scene.index + 1}: {len(self.items)} new words before you watch",
                 font=("Segoe UI", 14, "bold"), bg="#fafafa").pack(anchor="w")
        tk.Label(self.body, text="Each word keeps its colour in the subtitles while this scene plays.",
                 font=("Segoe UI", 9), fg="#666", bg="#fafafa").pack(anchor="w", pady=(0, 8))
        canvas = tk.Canvas(self.body, bg="#fafafa", highlightthickness=0)
        frame = tk.Frame(canvas, bg="#fafafa")
        sb = ttk.Scrollbar(self.body, command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        canvas.create_window((0, 0), window=frame, anchor="nw", width=700)
        frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        for v in self.items:
            card = tk.Frame(frame, bg="white", highlightthickness=2, highlightbackground=v.color)
            card.pack(fill="x", pady=5, padx=2)
            top = tk.Frame(card, bg="white")
            top.pack(fill="x", padx=10, pady=(6, 2))
            tk.Label(top, text=v.lemma, fg=v.color, bg="white", font=("Yu Gothic UI", 20, "bold")).pack(side="left")
            tk.Label(top, text=f"  {v.reading}", bg="white", font=("Yu Gothic UI", 12), fg="#444").pack(side="left")
            tk.Label(top, text=f"   {v.meaning}", bg="white", font=("Segoe UI", 11), wraplength=380,
                     justify="left").pack(side="left")
            tk.Button(top, text="I know this", relief="groove", font=("Segoe UI", 8),
                      command=lambda v=v, c=card: self.mark_known(v, c)).pack(side="right")
            self._example(card, v, 12).pack(fill="x", padx=10, pady=(2, 4))
            en = self.native_for(v.example).replace("\n", " ")
            if en:
                tk.Label(card, text=en, bg="white", fg="#777", font=("Segoe UI", 9), wraplength=650,
                         justify="left").pack(anchor="w", padx=10, pady=(0, 6))
        bar = tk.Frame(self, bg="#fafafa")
        bar.pack(fill="x", padx=18, pady=(0, 12))
        self.start_btn = tk.Button(bar, text="Start quiz  ▶", font=("Segoe UI", 11, "bold"), bg="#3949ab", fg="white",
                                   relief="flat", padx=14, command=lambda: (bar.destroy(), self.start_quiz()))
        self.start_btn.pack(side="right")
        tk.Button(bar, text="Watch without the gate", relief="flat", fg="#777",
                  command=self.skip).pack(side="left")
        self.bind("<Return>", lambda e: self.start_btn.invoke())

    def mark_known(self, v, card):
        self.known.append(v.lemma)
        self.items = [i for i in self.items if i is not v]
        card.destroy()

    def skip(self):
        self.player.var_gate.set(False)
        self.player._options_changed()
        self.finish(False)

    def start_quiz(self):
        self.unbind("<Return>")
        if not self.items:
            self.finish(True)
            return
        self.queue = scenes.make_quiz(self.items, dictmod.shared())
        random.shuffle(self.queue)
        self.total = len(self.queue)
        self.correct = set()
        self.ask()

    def ask(self):
        self.clear()
        if not self.queue:
            self.done()
            return
        q = self.queue[0]
        v = q.item
        progress = tk.Frame(self.body, bg="#fafafa")
        progress.pack(anchor="w", pady=(0, 10))
        for it in self.items:
            tk.Label(progress, text="●" if it.lemma in self.correct else "○", fg=it.color, bg="#fafafa",
                     font=("Segoe UI", 14)).pack(side="left")
        tk.Label(self.body, text=v.lemma, fg=v.color, bg="#fafafa", font=("Yu Gothic UI", 40, "bold")).pack()
        self._example(self.body, v).pack(fill="x", pady=8)
        self.feedback = tk.Label(self.body, text="", bg="#fafafa", font=("Segoe UI", 11))
        if q.kind == "meaning":
            tk.Label(self.body, text="What does it mean?", bg="#fafafa", fg="#555").pack()
            for i, opt in enumerate(q.options, 1):
                b = tk.Button(self.body, text=f"{i}.  {opt}", anchor="w", relief="groove", font=("Segoe UI", 11),
                              wraplength=640, justify="left", command=lambda o=opt: self.answer(q, o))
                b.pack(fill="x", pady=2)
                self.bind(str(i), lambda e, o=opt: self.answer(q, o))
        else:
            tk.Label(self.body, text="How is it read? (kana or romaji)", bg="#fafafa", fg="#555").pack()
            e = ttk.Entry(self.body, font=("Yu Gothic UI", 16), justify="center")
            e.pack(pady=6)
            e.focus_set()
            e.bind("<Return>", lambda ev: self.answer(q, e.get()))
        self.feedback.pack(pady=8)

    def answer(self, q: scenes.Question, given: str):
        for i in range(1, 5):
            self.unbind(str(i))
        ok = (given == q.answer) if q.kind == "meaning" else nlp.same_reading(given, q.answer)
        self.queue.pop(0)
        if ok:
            self.correct.add(q.item.lemma)
            self.feedback.configure(text="✓ correct", fg="#2a8a3a")
            self.after(500, self.ask)
        else:
            self.queue.append(scenes.make_quiz([q.item], dictmod.shared())[0])  # comes back later
            extra = f" ({q.item.reading})" if q.kind == "meaning" else f" ({q.item.meaning})"
            self.feedback.configure(text=f"✗  {q.answer}{extra}", fg="#c0392b")
            self.after(1800, self.ask)

    def done(self):
        self.clear()
        tk.Label(self.body, text="🔓 Scene unlocked", font=("Segoe UI", 20, "bold"), bg="#fafafa").pack(pady=40)
        tk.Label(self.body, text="Watch for the coloured words.", bg="#fafafa", fg="#555").pack()
        self.after(900, lambda: self.finish(True))

    def cancel(self):
        self.finish(False)

    def finish(self, passed: bool):
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
        self.player.gate_finished(self.scene, passed, self.known)


class _Tip:
    def __init__(self, widget, text):
        self.widget, self.text, self.win = widget, text, None
        widget.bind("<Enter>", self.show)
        widget.bind("<Leave>", self.hide)

    def show(self, e):
        self.win = tk.Toplevel(self.widget)
        self.win.overrideredirect(True)
        self.win.geometry(f"+{e.x_root + 12}+{e.y_root + 14}")
        tk.Label(self.win, text=self.text, bg="#ffffe0", relief="solid", borderwidth=1, font=("Segoe UI", 9)).pack()

    def hide(self, e):
        if self.win:
            self.win.destroy()
            self.win = None


def _fmt(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
