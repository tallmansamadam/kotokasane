# Kotokasane: notes for Claude

Python 3.10+ package (`kotokasane/`), Tkinter GUI, VLC Lua extension (`kotokasane/vlc_ext/kotokasane.lua`),
MV3 browser extension (`browser/`). Tests: `python -m pytest` (the TTS audio test needs Windows).
All subtitle times are integer milliseconds; never introduce float seconds into `Cue`.

## Manual subtitle translation (the user asks you to translate a file instead of using an API)

The user may hand you a job file from `%APPDATA%\kotokasane\handoff\` (e.g. `Show_05.en-to-ja.srt`)
or any `.srt` and ask for a translation. Do this:

1. Read the whole file first so you know the story, the speakers and how sentences continue across cues.
2. Write the answer as an `.srt` with **exactly the same cue numbers and timestamps**, changing
   only the text. One translation per cue: never merge, split, drop or add cues, even when a sentence
   spans two cues (split your translation across them the way a subtitler would).
3. Save it next to the job with the target language before `.srt`:
   `Show_05.en-to-ja.srt` -> `Show_05.en-to-ja.ja.srt`. For a plain file the user gave you,
   `name.srt` -> `name.ja.srt` unless they say otherwise.
4. If it is a handoff job, run `python -m kotokasane handoff import <answer>` to check it: the importer
   takes timing from the job by cue number and reports missing or extra cues. Fix anything it reports.

Translation style (the user is studying Japanese and reads both lines side by side):
- **into Japanese**: natural *spoken* Japanese as a professional Japanese subtitle would read, matching
  each character's register (casual/polite, rough, gendered speech, verbal tics). Use contractions and
  sentence-final particles where a speaker would. Conventional katakana for names. No romaji, no notes.
  Prefer what a native speaker would actually say over a literal rendering of the English.
- **into English**: stay close enough to the Japanese that words can be mapped across, but natural.
  Keep honorifics (-san, -sama, -senpai) when the original uses them.
- Use the surrounding lines to resolve omitted subjects and pronouns.
- Sound captions like （銃声） translate plainly: (gunshot).
