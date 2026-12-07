# Kotokasane: Japanese + English subtitles for studying with anime

Finds, syncs and merges Japanese and English subtitles for a video. When one language is missing it
builds the Japanese track from the video's Japanese audio (speech recognition) or translates the
other track. Then you watch with them in a study player, in VLC, or in the browser.

```
python -m pip install -e .            # from this folder
python -m pip install faster-whisper  # optional: Japanese speech recognition (GPU recommended)
python -m pip install anthropic       # optional: Claude translation
python -m kotokasane                     # opens the app (Qt interface; KOTOKASANE_TK=1 for the classic Tk one)
```

## Pieces

| | |
|---|---|
| **App** (`python -m kotokasane`) | Player, subtitle builder, flashcard review and settings in one window |
| **Study player** | VLC-powered video with clickable Japanese subtitles: furigana, JMdict lookups, known/learning word colours, hide-until-hover English, line-by-line navigation, auto-pause, flashcards with audio + screenshot, and **Scene Gate** |
| **Jellyfin plugin** | The same subtitles, word cards and Learning button inside Jellyfin's player (Jellyfin Desktop and browsers), switched with the 言 button. `python -m kotokasane install-jellyfin`, then restart the server. Administrator accounts only; overlay code is served from `browser/`, so updating Kotokasane doesn't need a Jellyfin restart |
| **VLC extension** | `python -m kotokasane install-vlc`, restart VLC, then *View → Kotokasane*. Builds and loads the dual `.ass` for whatever's playing; "Open in Study Player" continues at the same time |
| **Browser extension** | `chrome://extensions` → Developer mode → *Load unpacked* → the `browser` folder. Overlays both languages on any HTML5 video, captures the site's own subtitle files, and (with the app running) adds furigana, lookups and flashcards |
| **Extract** | `python -m kotokasane extract <video or folder>` saves the subtitle tracks inside videos as `<video>.<lang>.srt/.ass` next to them (language detected from the text; picture-based Blu-ray/DVD tracks are reported) |
| **Export** | `python -m kotokasane export <video>` writes `<video>.dual-hardsub.mp4` (both languages burned in, GPU-encoded, plays anywhere) and `<video>.dual.mkv` (original video/audio untouched + Japanese SRT, English SRT and a combined track). Also on the app's Subtitles tab |
| **CLI** | `build`, `transcribe`, `sync`, `merge`, `translate`, `handoff`, `search`, `serve`: see `python -m kotokasane -h` |

## Where subtitles come from (best first)

1. Subtitles inside the video file, and files next to it (`Show 05.ja.srt`, `subs/` folders).
2. **Kitsunekko** (no account), **Jimaku** (free API key, best coverage), **OpenSubtitles** (free API key).
   Season packs (.zip/.rar/.7z) are unpacked and the right episode picked. When several releases
   exist, each is synced against your video and the best fit wins.
3. **Speech recognition** of the Japanese audio track (Whisper, `kotoba-whisper` by default) when
   no human Japanese subtitle exists, or always if you choose. Lines are tagged *ASR*. Whisper's own
   timestamps are unreliable with this model, so Kotokasane cuts the audio into utterances (Silero VAD)
   and only asks Whisper for each utterance's words; line starts are then placed on detected speech.
   On Trigun ep. 21 against Netflix's Japanese subtitles: 89% of the transcribed text matches, 74% of
   Netflix's dialogue is recovered, line starts median +83 ms (94% within 1 s). On a GTX 1660 Super
   a 25-minute episode takes about 3½ minutes, then it's cached.
4. **Translation** as a last resort, and to fill the few lines one language has and the other doesn't.
   Machine-translated lines are always marked (blue/amber, "MT") and can't become flashcards by default.
   Order: Claude (context-aware, keeps each character's voice) → DeepL → Google (free, no context, flat
   register). Or set the translator to `manual` and translate in a Claude chat with no API key:
   the job files land in `%APPDATA%\kotokasane\handoff\`, and `CLAUDE.md` has the rules Claude follows.

## Timing

Downloaded subtitles rarely match your exact release. Kotokasane re-times them against a reference that
is known to match the video:

- **Coarse**: correlation against the video's own subtitle track (robust to music) or detected speech,
  trying common frame-rate mismatches (23.976 ↔ 25 ↔ 24 fps).
- **Sections**: a dynamic-programming pass lets runs of lines take different offsets (ad breaks,
  eyecatches, cut scenes) without lines ever overtaking each other.
- **Fine**: line starts are pinned to speech onsets detected in the audio (mid/side analysis, so
  background music doesn't fool it), placing lines ~100 ms before the voice.
- Tracks that came with the video are checked against the audio too and nudged if consistently early.

Measured on Japanese speech mixed over music (`tests/test_audio_sync.py`): median error 4–5 ms.
On a real episode the embedded fansub track turned out to show lines ~0.4 s early and was corrected.

## Study player keys

`Space` play/pause · `A`/`D` previous/next line · `S` replay line · `E` reveal English · `B` next audio track ·
`F` furigana · `Q` auto-pause each line · `G` Scene Gate · `M` colour-match words · `N` grammar sidebar ·
`[` `]` shift Japanese ±100 ms · `{` `}` shift English · `-`/`+` speed · click a word for the dictionary.

- **Colour matching**: each Japanese word and the English word that translates it share a colour
  (found through the dictionary; katakana names by sound).
- **Hover a Japanese word**: meaning, how it's built (食べ + させ + られ + なかっ + た, compounds split into
  their parts), and each kanji with meanings, on/kun readings, grade/JLPT/frequency and an animated
  stroke-order diagram (*Settings → Download kanji data*, KANJIDIC2 + KanjiVG, ~5 MB).
- **Grammar sidebar**: the current line's grammar (verb endings, particles, sentence-final tone, casual
  contractions, Kansai-ben), highlighted in the line; "Explain with Claude" for a fuller breakdown
  when an API key is set.
- Exports, the dual MKV and the VLC subtitles carry **furigana** too: readings are laid out with the
  real font metrics and positioned over each kanji.

**Scene Gate**: the episode is split into scenes at pauses in the dialogue (snapped to shot changes).
Before each scene you learn its new words (common ones first, never from MT lines), each in its own
colour, shown in the actual line from that scene, then answer a quick quiz (meaning or reading; romaji
accepted). Misses come back until you get them. The scene then plays with those words highlighted in
the same colours. Drilled words go into your review deck. Locked scenes can't be skipped into.

The dictionary is JMdict (EDRDG, CC BY-SA 4.0): *Settings → Download JMdict* (~10 MB).

## Data

Everything lives in `%APPDATA%\kotokasane`: `settings.json`, `study.db` (words, cards, scene unlocks),
`jmdict.db`, `media/` (card audio and screenshots), `handoff/`, `cache/`. The companion server
listens on 127.0.0.1:47321 and only answers browser extensions and callers holding the token in
`server.json` (the VLC extension).
