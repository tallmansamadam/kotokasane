"""Kotokasane desktop app: study player, subtitle builder, flashcard review and settings."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import dictionary as dictmod
from . import handoff, pipeline
from .config import Settings, VERSION, cache_dir, data_dir, handoff_dir
from .study import Study

ACCENT = "#3949ab"
VIDEO_TYPES = [("Video", "*.mkv *.mp4 *.avi *.m4v *.webm *.mov *.ts"), ("All files", "*.*")]
SUB_TYPES = [("Subtitles", "*.srt *.ass *.ssa *.vtt"), ("All files", "*.*")]


try:  # drag and drop needs the tkdnd extension (pip install tkinterdnd2)
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _Base = TkinterDnD.Tk
except Exception:  # noqa: BLE001 - any failure just means no drag and drop
    DND_FILES, _Base = None, tk.Tk

VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".m4v", ".webm", ".mov", ".ts", ".m2ts", ".wmv", ".flv"}
SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt"}


class App(_Base):
    def __init__(self, video: str | None = None, start_ms: int = 0, tab: str = ""):
        super().__init__()
        self.title(f"Kotokasane {VERSION}: Japanese study player")
        self.geometry("1360x860")
        self.minsize(1000, 640)
        self.settings = Settings()
        self.study = Study()
        icon = Path(__file__).resolve().parent / "assets" / "icon.ico"
        if icon.exists():
            try:
                self.iconbitmap(default=str(icon))
            except tk.TclError:
                pass
        self._q: queue.Queue = queue.Queue()
        self._fullscreen = False

        style = ttk.Style(self)
        try:
            style.theme_use("vista" if sys.platform == "win32" else "clam")
        except tk.TclError:
            pass

        from .player import PlayerTab

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True)
        self.player = PlayerTab(self.nb, self, self.settings, self.study)
        self.builder = BuilderTab(self.nb, self)
        self.review = ReviewTab(self.nb, self)
        self.settings_tab = SettingsTab(self.nb, self)
        self.nb.add(self.player, text="  Player  ")
        self.nb.add(self.builder, text="  Subtitles  ")
        self.nb.add(self.review, text="  Review  ")
        self.nb.add(self.settings_tab, text="  Settings  ")
        self.nb.bind("<<NotebookTabChanged>>", lambda e: self.review.refresh() if self.nb.select() == str(self.review) else None)
        self.statusbar = tk.Label(self, text="", anchor="w", font=("Segoe UI", 9), fg="#555")
        self.statusbar.pack(fill="x", side="bottom")

        menu = tk.Menu(self)
        filem = tk.Menu(menu, tearoff=0)
        filem.add_command(label="Open video…", accelerator="Ctrl+O", command=self.open_video)
        filem.add_command(label="Open video with subtitle files…", command=self.open_with_files)
        filem.add_separator()
        filem.add_command(label="Install VLC extension", command=self.install_vlc)
        filem.add_command(label="Open data folder", command=lambda: os.startfile(data_dir()))
        filem.add_separator()
        filem.add_command(label="Quit", command=self.destroy)
        menu.add_cascade(label="File", menu=filem)
        helpm = tk.Menu(menu, tearoff=0)
        helpm.add_command(label="Keyboard shortcuts", command=self.show_keys)
        menu.add_cascade(label="Help", menu=helpm)
        self.config(menu=menu)
        self.bind("<Control-o>", lambda e: self.open_video())
        self.player.bind_keys(self)
        if DND_FILES:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self._on_drop)

        self._start_server()
        self.after(50, self._pump)
        if video:
            self.after(300, lambda: self.open_video(video, start_ms))
        if tab == "player":
            self.nb.select(self.player)

    # ----------------------------------------------------------------- thread plumbing

    def call(self, fn):
        """Run fn on the Tk thread (safe to call from workers)."""
        self._q.put(fn)

    def _pump(self):
        try:
            while True:
                self._q.get_nowait()()
        except queue.Empty:
            pass
        self.after(50, self._pump)

    def status(self, text: str):
        self.call(lambda: self.statusbar.configure(text=text))

    def cache_path(self, *parts) -> Path:
        return cache_dir().joinpath(*parts)

    def _start_server(self):
        try:
            from .server import serve_in_thread

            self.server = serve_in_thread(self.settings, gui=self)
        except OSError:
            self.server = None  # port busy: another instance (or `kotokasane serve`) already serves

    # ------------------------------------------------------------------------ actions

    def open_video(self, path: str | None = None, start_ms: int = 0, extra: dict | None = None):
        path = path or filedialog.askopenfilename(title="Open video", filetypes=VIDEO_TYPES)
        if not path:
            return
        self.builder.video_var.set(path)
        cached = pipeline.cached(path)
        if cached and cached.tracks and not extra:
            self._play(path, cached, start_ms)
            return
        self.nb.select(self.builder)
        self.builder.run(path, extra=extra, then_play=True, start_ms=start_ms)

    def _on_drop(self, event):
        """Drop a video (optionally with subtitle files) to open it; drop subtitle files alone to use
        them for the video that's open."""
        from . import subs

        files = [Path(f) for f in self.tk.splitlist(event.data)]
        videos = [f for f in files if f.suffix.lower() in VIDEO_EXTS]
        sub_files = [f for f in files if f.suffix.lower() in SUB_EXTS]
        extra = {}
        for f in sub_files:
            try:
                lang = subs.load(f).lang
            except (OSError, ValueError):
                continue
            key = self.settings["target_lang"] if lang == self.settings["target_lang"] else self.settings["native_lang"]
            extra[key] = str(f)
        if videos:
            self.open_video(str(videos[0]), extra=extra or None)
        elif extra and self.builder.video_var.get():
            self.open_video(self.builder.video_var.get(), extra=extra)
        elif extra:
            for k, v in extra.items():
                (self.builder.ja_var if k == self.settings["target_lang"] else self.builder.en_var).set(v)
            self.nb.select(self.builder)
            self.status("Subtitle files set; now drop or choose the video")
        return event.action

    def open_with_files(self):
        path = filedialog.askopenfilename(title="Open video", filetypes=VIDEO_TYPES)
        if not path:
            return
        ja = filedialog.askopenfilename(title="Japanese subtitle (cancel to search)", filetypes=SUB_TYPES)
        en = filedialog.askopenfilename(title="English subtitle (cancel to search)", filetypes=SUB_TYPES)
        extra = {}
        if ja:
            extra[self.settings["target_lang"]] = ja
        if en:
            extra[self.settings["native_lang"]] = en
        self.open_video(path, extra=extra or None)

    def _play(self, path, result: pipeline.BuildResult, start_ms=0):
        tl, nl = self.settings["target_lang"], self.settings["native_lang"]
        self.nb.select(self.player)
        self.player.load(path, result.tracks.get(tl), result.tracks.get(nl), start_ms)
        self.status(f"{Path(path).name}: " + "; ".join(f"{k}: {v}" for k, v in result.sync.items()))

    def install_vlc(self):
        from .install import install_vlc

        messagebox.showinfo("VLC extension", install_vlc())

    def toggle_fullscreen(self):
        self._fullscreen = not self._fullscreen
        self.attributes("-fullscreen", self._fullscreen)

    def show_keys(self):
        messagebox.showinfo("Keyboard shortcuts", KEYS)


KEYS = """Space   play / pause
A or ←   previous line          D or →   next line
S or ↓   replay current line    E        reveal English
F        furigana on/off        Q        auto-pause after each line
G        Scene Gate on/off      - / +    playback speed
[ ]      Japanese timing −/+ 100 ms
{ }      English timing −/+ 100 ms
F11      full screen            Ctrl+O   open video
Click a Japanese word for the dictionary, word status and flashcards."""


# ------------------------------------------------------------------------------- builder


class BuilderTab(ttk.Frame):
    def __init__(self, master, app: App):
        super().__init__(master, padding=12)
        self.app = app
        self.result: pipeline.BuildResult | None = None
        self.busy = False
        self.columnconfigure(1, weight=1)

        self.video_var = tk.StringVar()
        self.title_var = tk.StringVar()
        self.episode_var = tk.StringVar()
        self.ja_var = tk.StringVar()
        self.en_var = tk.StringVar()
        r = 0

        def row(label, var, browse=None, width=None):
            nonlocal r
            ttk.Label(self, text=label).grid(row=r, column=0, sticky="w", pady=2)
            e = ttk.Entry(self, textvariable=var, width=width or 80)
            e.grid(row=r, column=1, sticky="ew" if not width else "w", pady=2)
            if browse:
                ttk.Button(self, text="…", width=3, command=browse).grid(row=r, column=2, padx=4)
            r += 1

        row("Video", self.video_var, lambda: self._browse(self.video_var, VIDEO_TYPES))
        row("Title (optional)", self.title_var, width=40)
        row("Episode (optional)", self.episode_var, width=8)
        row("Japanese file (optional)", self.ja_var, lambda: self._browse(self.ja_var, SUB_TYPES))
        row("English file (optional)", self.en_var, lambda: self._browse(self.en_var, SUB_TYPES))

        opts = ttk.Frame(self)
        opts.grid(row=r, column=0, columnspan=3, sticky="w", pady=6)
        r += 1
        s = app.settings
        self.sync_var = tk.StringVar(value=s["sync"])
        self.asr_var = tk.StringVar(value=s["asr"])
        self.online_var = tk.BooleanVar(value=True)
        ttk.Label(opts, text="Sync to").pack(side="left")
        ttk.Combobox(opts, textvariable=self.sync_var, values=["auto", "audio", "reference", "none"], width=10,
                     state="readonly").pack(side="left", padx=(4, 14))
        ttk.Label(opts, text="Transcribe Japanese audio").pack(side="left")
        ttk.Combobox(opts, textvariable=self.asr_var, values=["fallback", "always", "off"], width=9,
                     state="readonly").pack(side="left", padx=(4, 14))
        ttk.Checkbutton(opts, text="Search online", variable=self.online_var).pack(side="left")

        btns = ttk.Frame(self)
        btns.grid(row=r, column=0, columnspan=3, sticky="w", pady=(4, 8))
        r += 1
        self.build_btn = ttk.Button(btns, text="Find, sync & build", command=lambda: self.run(force=True))
        self.build_btn.pack(side="left")
        ttk.Button(btns, text="Play in study player", command=self.play).pack(side="left", padx=6)
        ttk.Button(btns, text="Open in VLC", command=self.open_vlc).pack(side="left")
        ttk.Button(btns, text="Show file", command=self.show_file).pack(side="left", padx=6)
        self.progress = ttk.Progressbar(btns, mode="indeterminate", length=180)
        self.progress.pack(side="left", padx=12)

        more = ttk.Frame(self)
        more.grid(row=r, column=0, columnspan=3, sticky="w", pady=(0, 8))
        r += 1
        ttk.Button(more, text="Extract subtitles inside video", command=self.extract_embedded).pack(side="left")
        ttk.Button(more, text="Export: burned-in .mp4 + dual-track .mkv",
                   command=lambda: self.export_video(True, True)).pack(side="left", padx=6)
        ttk.Button(more, text="Dual-track .mkv only", command=lambda: self.export_video(False, True)).pack(side="left")

        self.summary = ttk.Label(self, text="", justify="left", font=("Segoe UI", 10))
        self.summary.grid(row=r, column=0, columnspan=3, sticky="w")
        r += 1
        self.log = tk.Text(self, height=18, font=("Consolas", 9), wrap="word", bg="#fbfbfb")
        self.log.grid(row=r, column=0, columnspan=3, sticky="nsew", pady=6)
        self.rowconfigure(r, weight=1)
        r += 1

        hf = ttk.LabelFrame(self, text="Manual translation through a Claude chat (no API key)", padding=8)
        hf.grid(row=r, column=0, columnspan=3, sticky="ew")
        self.handoff_lbl = ttk.Label(hf, text="", justify="left")
        self.handoff_lbl.pack(anchor="w")
        hb = ttk.Frame(hf)
        hb.pack(anchor="w", pady=(4, 0))
        ttk.Button(hb, text="Open handoff folder", command=lambda: os.startfile(handoff_dir())).pack(side="left")
        ttk.Button(hb, text="Copy instructions", command=self.copy_instructions).pack(side="left", padx=6)
        ttk.Button(hb, text="Rebuild with answers", command=lambda: self.run(force=True)).pack(side="left")
        self._refresh_handoffs()

    def _browse(self, var, types):
        p = filedialog.askopenfilename(filetypes=types)
        if p:
            var.set(p)

    def write(self, msg: str):
        def do():
            self.log.insert("end", msg + "\n")
            self.log.see("end")

        self.app.call(do)

    def run(self, video: str | None = None, extra: dict | None = None, force: bool = True,
            then_play: bool = False, start_ms: int = 0):
        if self.busy:
            return
        video = video or self.video_var.get().strip()
        if not video or not Path(video).exists():
            messagebox.showwarning("Kotokasane", "Choose a video file first.")
            return
        s = self.app.settings
        s["sync"], s["asr"] = self.sync_var.get(), self.asr_var.get()
        s.save()
        extra = dict(extra or {})
        if self.ja_var.get():
            extra[s["target_lang"]] = self.ja_var.get()
        if self.en_var.get():
            extra[s["native_lang"]] = self.en_var.get()
        from .providers import Query

        query = Query.from_video(video, (s["target_lang"], s["native_lang"]))
        if self.title_var.get().strip():
            query.title = self.title_var.get().strip()
        if self.episode_var.get().strip():
            try:
                query.episode = float(self.episode_var.get())
            except ValueError:
                pass
        self.busy = True
        self.build_btn.state(["disabled"])
        self.progress.start(12)
        self.log.delete("1.0", "end")

        def work():
            try:
                b = pipeline.Builder(s, log=self.write, online=self.online_var.get())
                b.progress = lambda f: self.app.status(f"Transcribing… {int(f * 100)}%")
                res = b.build(video, query=query, extra_files=extra)
                self.app.call(lambda: self._done(res, then_play, start_ms))
            except Exception as e:  # show, don't crash the app
                import traceback

                self.write(traceback.format_exc())
                self.app.call(lambda: self._done(None, False, 0, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, res, then_play, start_ms, error=""):
        self.busy = False
        self.build_btn.state(["!disabled"])
        self.progress.stop()
        self._refresh_handoffs()
        if res is None:
            self.summary.configure(text=f"Failed: {error}")
            return
        self.result = res
        lines = []
        for lang, t in res.tracks.items():
            mt = sum(1 for c in t.cues if c.mt)
            lines.append(f"{lang}: {len(t.cues)} lines from {t.source}"
                         + (f" ({mt} machine translated)" if mt else "") + f"   sync: {res.sync.get(lang, '')}")
        if res.pending:
            lines.append(f"{len(res.pending)} translation job(s) waiting for a Claude chat (see below)")
        self.summary.configure(text="\n".join(lines) or "No subtitles found.")
        if then_play and res.tracks:
            self.app._play(res.video, res, start_ms)

    def play(self):
        if self.result and self.result.tracks:
            self.app._play(self.result.video, self.result)
        elif self.video_var.get():
            self.app.open_video(self.video_var.get())

    def open_vlc(self):
        if not self.result or not self.result.output:
            return
        vlc = Path(r"C:\Program Files\VideoLAN\VLC\vlc.exe")
        exe = str(vlc) if vlc.exists() else "vlc"
        subprocess.Popen([exe, self.result.video, f"--sub-file={self.result.output}"])

    def show_file(self):
        if self.result and self.result.output:
            subprocess.Popen(["explorer", "/select,", self.result.output])

    def _background(self, label, work, determinate=False):
        """Run work(log, progress) on a thread with the progress bar and log wired up."""
        if self.busy:
            return
        self.busy = True
        self.build_btn.state(["disabled"])
        self.log.delete("1.0", "end")
        if determinate:
            self.progress.configure(mode="determinate", maximum=100, value=0)
        else:
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)

        def progress(f):
            self.app.call(lambda: self.progress.configure(value=f * 100))
            self.app.status(f"{label}… {int(f * 100)}%")

        def run():
            try:
                work(self.write, progress)
            except Exception as e:  # show, don't crash
                self.write(f"Failed: {e}")
            finally:
                def done():
                    self.busy = False
                    self.build_btn.state(["!disabled"])
                    self.progress.stop()
                    self.progress.configure(mode="indeterminate", value=0)
                    self.app.status(f"{label}: finished")

                self.app.call(done)

        threading.Thread(target=run, daemon=True).start()

    def extract_embedded(self):
        video = self.video_var.get().strip()
        if not video or not Path(video).exists():
            messagebox.showwarning("Kotokasane", "Choose a video file first.")
            return
        from .extract import extract

        def work(log, progress):
            log(Path(video).name)
            done = extract(video, log=log)
            saved = [d for d in done if d.path]
            log(f"{len(saved)} file(s) next to the video." if saved else "Nothing to extract.")

        self._background("Extracting subtitles", work)

    def export_video(self, do_hardsub: bool, do_softsub: bool):
        video = self.video_var.get().strip()
        if not video or not Path(video).exists():
            messagebox.showwarning("Kotokasane", "Choose a video file first.")
            return
        from .export import export

        s = self.app.settings

        def work(log, progress):
            res = self.result if self.result and self.result.video == video else pipeline.build(video, s, log=log)
            tl, nl = s["target_lang"], s["native_lang"]
            if not res.tracks:
                log("No subtitles to export. Build them first.")
                return
            out = export(video, res.tracks.get(tl), res.tracks.get(nl), s, do_hardsub=do_hardsub,
                         do_softsub=do_softsub, log=log, progress=progress)
            for kind, path in out.items():
                log(f"{'Burned-in video' if kind == 'hardsub' else 'Dual-track mkv'}: {path}")

        self._background("Exporting", work, determinate=True)

    def _refresh_handoffs(self):
        import json

        waiting = []
        for meta in sorted(handoff_dir().glob("*.job.json")):
            info = json.loads(meta.read_text("utf-8"))
            if not meta.with_name(info["answer"]).exists():
                waiting.append(meta.name.replace(".job.json", ".srt"))
        self.handoff_lbl.configure(
            text=("Waiting: " + ", ".join(waiting) + "\nGive each file to Claude, save the answer in the same folder, "
                  "then Rebuild.") if waiting else
            "Set the translator to 'manual' in Settings to translate missing lines in a Claude chat instead of an API.")

    def copy_instructions(self):
        jobs = [p for p in handoff_dir().glob("*.srt") if p.name.count(".") == 2 and "-to-" in p.name]
        if not jobs:
            return
        text = "\n\n".join(handoff.instructions(j) for j in jobs)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.app.status("Instructions copied")


# -------------------------------------------------------------------------------- review


class ReviewTab(ttk.Frame):
    def __init__(self, master, app: App):
        super().__init__(master, padding=16)
        self.app = app
        self.cards = []
        self.card = None
        self._img = None
        self.audio_player = None
        top = ttk.Frame(self)
        top.pack(fill="x")
        self.counts = ttk.Label(top, text="", font=("Segoe UI", 11))
        self.counts.pack(side="left")
        ttk.Button(top, text="Export to Anki (AnkiConnect)", command=self.export_anki).pack(side="right")
        ttk.Button(top, text="Export TSV…", command=self.export_tsv).pack(side="right", padx=6)
        ttk.Button(top, text="Start review", command=self.start).pack(side="right", padx=6)
        self.area = tk.Frame(self, bg="white", highlightthickness=1, highlightbackground="#ddd")
        self.area.pack(fill="both", expand=True, pady=12)
        self.bind_all("<Key>", self._key, add="+")

    def refresh(self):
        c = self.app.study.counts()
        self.counts.configure(text=f"{c['due']} due · {c['cards']} cards · {c['learning']} learning · "
                                   f"{c['known']} known words")

    def clear(self):
        for ch in self.area.winfo_children():
            ch.destroy()

    def start(self):
        self.cards = self.app.study.due_cards()
        self.next()

    def next(self):
        self.clear()
        self.refresh()
        if not self.cards:
            self.cards = self.app.study.due_cards()
        if not self.cards:
            tk.Label(self.area, text="Nothing due. 🎉", bg="white", font=("Segoe UI", 16)).pack(pady=60)
            self.card = None
            return
        self.card = self.cards.pop(0)
        self.revealed = False
        c = self.card
        txt = tk.Text(self.area, height=3, font=("Yu Gothic UI", 22), relief="flat", wrap="word", bg="white")
        txt.insert("1.0", c.sentence)
        i = c.sentence.find(c.lemma)
        if i >= 0:
            txt.tag_add("w", f"1.{i}", f"1.{i + len(c.lemma)}")
        txt.tag_configure("w", foreground="#c0392b", underline=True)
        txt.configure(state="disabled")
        txt.pack(fill="x", padx=20, pady=(30, 6))
        if c.tag:
            tk.Label(self.area, text="machine translated" if c.tag == "mt" else "from speech recognition",
                     bg="white", fg="#999", font=("Segoe UI", 8)).pack()
        row = tk.Frame(self.area, bg="white")
        row.pack(pady=4)
        if c.audio and Path(c.audio).exists():
            tk.Button(row, text="🔊 Play (R)", command=self.play_audio, relief="groove").pack(side="left", padx=4)
            self.after(200, self.play_audio)
        tk.Button(row, text="Show answer (Space)", command=self.reveal, relief="groove").pack(side="left", padx=4)
        self.answer_frame = tk.Frame(self.area, bg="white")
        self.answer_frame.pack(fill="both", expand=True)

    def reveal(self):
        if not self.card or self.revealed:
            return
        self.revealed = True
        c = self.card
        f = self.answer_frame
        tk.Label(f, text=f"{c.lemma}  【{c.reading}】", bg="white", font=("Yu Gothic UI", 18, "bold")).pack(pady=(10, 0))
        tk.Label(f, text=c.meaning, bg="white", font=("Segoe UI", 12), wraplength=800).pack()
        if c.sentence_native:
            tk.Label(f, text=c.sentence_native, bg="white", fg="#666", font=("Segoe UI", 11), wraplength=800).pack(pady=6)
        if c.image and Path(c.image).exists():
            try:
                from PIL import Image, ImageTk

                im = Image.open(c.image)
                im.thumbnail((480, 270))
                self._img = ImageTk.PhotoImage(im)
                tk.Label(f, image=self._img, bg="white").pack(pady=4)
            except Exception:
                pass
        grades = tk.Frame(f, bg="white")
        grades.pack(pady=10)
        for g, (label, col) in enumerate((("1 Again", "#e74c3c"), ("2 Hard", "#e67e22"), ("3 Good", "#27ae60"),
                                          ("4 Easy", "#2980b9"))):
            tk.Button(grades, text=label, bg=col, fg="white", relief="flat", width=10, font=("Segoe UI", 10, "bold"),
                      command=lambda g=g: self.grade(g)).pack(side="left", padx=4)

    def grade(self, g):
        if self.card and self.revealed:
            self.app.study.review(self.card, g)
            if g == 0:
                self.cards.append(self.card)
            self.next()

    def play_audio(self):
        if not self.card or not self.card.audio:
            return
        try:
            import vlc

            if self.audio_player is None:
                self.audio_player = vlc.MediaPlayer()
            self.audio_player.set_media(vlc.Media(self.card.audio))
            self.audio_player.play()
        except Exception:
            pass

    def _key(self, e):
        if self.app.nb.select() != str(self) or not self.card:
            return
        if e.keysym == "space":
            self.reveal()
        elif e.char in "1234" and e.char:
            self.grade(int(e.char) - 1)
        elif e.char.lower() == "r":
            self.play_audio()

    def export_anki(self):
        try:
            n = self.app.study.export_ankiconnect(self.app.settings["anki_deck"])
            messagebox.showinfo("Anki", f"Sent {n} new card(s) to deck '{self.app.settings['anki_deck']}'.")
        except Exception as e:
            messagebox.showerror("Anki", f"Could not reach AnkiConnect (is Anki open with the AnkiConnect add-on?)\n\n{e}")

    def export_tsv(self):
        p = filedialog.asksaveasfilename(defaultextension=".tsv", filetypes=[("TSV", "*.tsv")])
        if p:
            n = self.app.study.export_csv(Path(p))
            messagebox.showinfo("Export", f"Wrote {n} cards. Copy the 'media' folder's files into Anki's collection.media.")


# ------------------------------------------------------------------------------ settings


class SettingsTab(ttk.Frame):
    FIELDS = [
        ("Subtitle sources", None),
        ("Jimaku API key (jimaku.cc → account, free)", "jimaku_api_key"),
        ("OpenSubtitles API key (opensubtitles.com/consumers)", "opensubtitles_api_key"),
        ("OpenSubtitles username (optional)", "opensubtitles_username"),
        ("OpenSubtitles password (optional)", "opensubtitles_password"),
        ("Translation (only fills gaps where no human subtitle exists)", None),
        ("Translator order (claude, deepl, manual, google)", "translators"),
        ("Anthropic API key (blank = ANTHROPIC_API_KEY)", "anthropic_api_key"),
        ("Claude model", "claude_model"),
        ("Claude effort (low/medium/high)", "claude_effort"),
        ("DeepL API key", "deepl_api_key"),
        ("Speech recognition", None),
        ("Whisper model (kotoba, large-v3, medium, small)", "asr_model"),
        ("Device (auto, cuda, cpu)", "asr_device"),
        ("Output", None),
        ("Layout (stacked / split)", "layout"),
        ("Japanese font", "ja_font"),
        ("Japanese size", "ja_size"),
        ("English font", "en_font"),
        ("English size", "en_size"),
        ("Study", None),
        ("Words per scene gate", "gate_words"),
        ("Anki deck", "anki_deck"),
    ]
    BOOLS = [("Fill lines one language is missing", "fill_gaps"), ("Allow cards from machine-translated lines", "mine_from_mt"),
             ("Include signs", "include_signs"), ("Include songs", "include_songs"),
             ("Strip speaker labels / sound notes", "strip_sdh"), ("Also write .ja.srt/.en.srt next to video", "write_singles")]
    SECRET = {"jimaku_api_key", "opensubtitles_api_key", "opensubtitles_password", "anthropic_api_key", "deepl_api_key"}

    def __init__(self, master, app: App):
        super().__init__(master, padding=14)
        self.app = app
        self.vars = {}
        canvas = tk.Canvas(self, highlightthickness=0)
        inner = ttk.Frame(canvas)
        sb = ttk.Scrollbar(self, command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        s = app.settings
        r = 0
        for label, key in self.FIELDS:
            if key is None:
                ttk.Label(inner, text=label, font=("Segoe UI", 11, "bold")).grid(row=r, column=0, sticky="w", pady=(12, 2))
            else:
                ttk.Label(inner, text=label).grid(row=r, column=0, sticky="w", padx=(10, 8))
                val = s[key]
                v = tk.StringVar(value=", ".join(val) if isinstance(val, list) else str(val))
                ttk.Entry(inner, textvariable=v, width=50, show="•" if key in self.SECRET else "").grid(
                    row=r, column=1, sticky="w", pady=1)
                self.vars[key] = v
            r += 1
        ttk.Label(inner, text="Options", font=("Segoe UI", 11, "bold")).grid(row=r, column=0, sticky="w", pady=(12, 2))
        r += 1
        for label, key in self.BOOLS:
            v = tk.BooleanVar(value=bool(s[key]))
            ttk.Checkbutton(inner, text=label, variable=v).grid(row=r, column=0, columnspan=2, sticky="w", padx=10)
            self.vars[key] = v
            r += 1
        ttk.Button(inner, text="Save settings", command=self.save).grid(row=r, column=0, sticky="w", pady=12)
        r += 1
        ttk.Label(inner, text="Dictionary", font=("Segoe UI", 11, "bold")).grid(row=r, column=0, sticky="w", pady=(12, 2))
        r += 1
        self.dict_lbl = ttk.Label(inner, text="")
        self.dict_lbl.grid(row=r, column=0, columnspan=2, sticky="w", padx=10)
        r += 1
        ttk.Button(inner, text="Download JMdict (~10 MB)", command=self.download_dict).grid(row=r, column=0, sticky="w", padx=10)
        r += 1
        self.kanji_lbl = ttk.Label(inner, text="")
        self.kanji_lbl.grid(row=r, column=0, columnspan=2, sticky="w", padx=10, pady=(8, 0))
        r += 1
        ttk.Button(inner, text="Download kanji data + stroke order (~5 MB)", command=self.download_kanji).grid(
            row=r, column=0, sticky="w", padx=10)
        r += 1
        ttk.Label(inner, text="Integrations", font=("Segoe UI", 11, "bold")).grid(row=r, column=0, sticky="w", pady=(12, 2))
        r += 1
        ttk.Button(inner, text="Install VLC extension", command=app.install_vlc).grid(row=r, column=0, sticky="w", padx=10)
        r += 1
        ttk.Label(inner, text="Browser extension: load the 'browser' folder as an unpacked extension "
                              "(chrome://extensions → Developer mode → Load unpacked).", wraplength=700).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=10, pady=4)
        self._dict_status()

    def _dict_status(self):
        from . import kanji as kanjimod

        self.dict_lbl.configure(text=("Installed. " + dictmod.ATTRIBUTION) if dictmod.installed()
                                else "Not installed: needed for word lookups and the Scene Gate.")
        self.kanji_lbl.configure(text=("Kanji data installed. " + kanjimod.ATTRIBUTION) if kanjimod.installed()
                                 else "Kanji data not installed: needed for kanji details and stroke order.")

    def download_kanji(self):
        from . import kanji as kanjimod

        def work():
            try:
                kanjimod.download(progress=self.app.status)
                kanjimod._shared = None
            except Exception as e:
                self.app.status(f"Kanji data download failed: {e}")
            self.app.call(self._dict_status)

        threading.Thread(target=work, daemon=True).start()

    def save(self):
        s = self.app.settings
        for key, v in self.vars.items():
            val = v.get()
            if isinstance(s[key], list):
                val = [x.strip() for x in str(val).split(",") if x.strip()]
            elif isinstance(s[key], bool):
                val = bool(val)
            elif isinstance(s[key], int):
                try:
                    val = int(val)
                except ValueError:
                    continue
            s[key] = val
        s.save()
        self.app.status("Settings saved")

    def download_dict(self):
        def work():
            try:
                dictmod.download(progress=self.app.status)
                dictmod._shared = None
            except Exception as e:
                self.app.status(f"Dictionary download failed: {e}")
            self.app.call(self._dict_status)

        threading.Thread(target=work, daemon=True).start()


def main(video: str | None = None, start_ms: int = 0, tab: str = ""):
    """The Qt interface when PySide6 is installed (set KOTOKASANE_TK=1 for the classic Tk one)."""
    if not os.environ.get("KOTOKASANE_TK"):
        try:
            from .qt.app import main as qt_main
        except ImportError:
            qt_main = None
        if qt_main is not None:
            return qt_main(video, start_ms, tab)
    tk_main(video, start_ms, tab)


def tk_main(video: str | None = None, start_ms: int = 0, tab: str = ""):
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    App(video, start_ms, tab).mainloop()
