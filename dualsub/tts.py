"""Speak Japanese words aloud (hover pronunciation) with the system's Japanese voice.

Windows: SAPI through pywin32 (Haruka/Ayumi/Ichiro/Sayaka ship with the Japanese language pack),
on a background thread so the UI never waits. Each new word interrupts the previous one.
macOS falls back to `say -v Kyoko`. Without a Japanese voice it stays silent.
"""

from __future__ import annotations

import queue
import shutil
import subprocess
import sys
import threading

_SVSF_ASYNC, _SVSF_PURGE = 1, 2


class Speaker:
    def __init__(self, voice_hint: str = ""):
        self.voice_hint = voice_hint.lower()
        self._q: queue.Queue = queue.Queue()
        self.available = None  # unknown until the worker has started
        self.voice_name = ""
        self._ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def say(self, text: str):
        if text and self.available is not False:
            self._q.put(text)

    def wait_ready(self, timeout: float = 5.0) -> bool:
        self._ready.wait(timeout)
        return bool(self.available)

    def _run(self):
        if sys.platform == "win32":
            self._run_sapi()
        elif sys.platform == "darwin" and shutil.which("say"):
            self.available = True
            self._ready.set()
            proc = None
            while True:
                text = self._q.get()
                if proc and proc.poll() is None:
                    proc.kill()
                proc = subprocess.Popen(["say", "-v", "Kyoko", text])
        else:
            self.available = False
            self._ready.set()

    def _run_sapi(self):
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            chosen = None
            for token in voice.GetVoices():
                desc = token.GetDescription()
                lang = ""
                try:
                    lang = token.GetAttribute("Language")  # hex LCID list, 411 = Japanese
                except Exception:
                    pass
                if "411" in lang.split(";") or "japan" in desc.lower():
                    if chosen is None or (self.voice_hint and self.voice_hint in desc.lower()):
                        chosen = token
            if chosen is None:
                self.available = False
                self._ready.set()
                return
            voice.Voice = chosen
            voice.Rate = -1  # a touch slower than default, for learners
            self.voice_name = chosen.GetDescription()
            self.available = True
            self._voice = voice
        except Exception:
            self.available = False
            self._ready.set()
            return
        self._ready.set()
        while True:
            text = self._q.get()
            while not self._q.empty():  # only the latest word matters
                text = self._q.get_nowait()
            try:
                voice.Speak(text, _SVSF_ASYNC | _SVSF_PURGE)
                # keep pumping COM messages while speaking so async speech actually plays
                while not voice.WaitUntilDone(50):
                    if not self._q.empty():
                        break
                    pythoncom.PumpWaitingMessages()
            except Exception:
                pass


_shared: Speaker | None = None


def speaker() -> Speaker:
    global _shared
    if _shared is None:
        _shared = Speaker()
    return _shared
