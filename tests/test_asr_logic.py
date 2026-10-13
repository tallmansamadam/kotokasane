"""Cue building around speech recognition (no model needed)."""

import numpy as np

from kotokasane import asr, timing
from kotokasane.subs import Cue


def W(s, e, t):
    return asr.Word(s, e, t)


def test_words_split_on_sentence_end_and_pause():
    words = [W(0, 300, "お前"), W(300, 500, "は"), W(500, 900, "誰"), W(900, 1000, "だ"), W(1000, 1100, "？"),
             W(1200, 1500, "俺"), W(1500, 1700, "は"), W(3000, 3400, "知らない")]
    cues = asr.words_to_cues(words)
    assert [(c.start, c.end, c.text) for c in cues] == [(0, 1100, "お前は誰だ？"), (1200, 1700, "俺は"), (3000, 3400, "知らない")]


def test_long_lines_are_split():
    words = [W(i * 200, i * 200 + 180, "あいう") for i in range(20)]
    cues = asr.words_to_cues(words)
    assert all(len(c.text) <= asr.MAX_CHARS for c in cues) and len(cues) >= 2


def test_hallucinations_and_loops_removed():
    cues = [Cue(0, 1000, "ご視聴ありがとうございました"), Cue(2000, 3000, "待って待って待って待って待って"),
            Cue(4000, 5000, "行くぞ"), Cue(5000, 6000, "行くぞ"), Cue(6000, 7000, "行くぞ"), Cue(8000, 9000, "…")]
    out = asr.clean(cues)
    assert [c.text for c in out] == ["待って待って", "行くぞ", "行くぞ"]


def test_snap_moves_start_to_onset_with_lead():
    speech = np.zeros(1000, np.float32)
    speech[200:300] = 1  # speech from 2000 ms
    speech[500:600] = 1  # and from 5000 ms
    cues = [Cue(2180, 2900, "a"), Cue(4800, 5800, "b")]  # whisper's starts are a bit off
    out = asr.snap_to_speech(cues, speech)
    on = timing.speech_onsets(speech)
    assert out[0].start == on[0] - 100 and out[1].start == on[1] - 100
    assert out[0].end <= out[1].start


def test_split_text():
    assert asr.split_text("短い") == ["短い"]
    long = "あの町にはもう戻れない。でも、僕はここで待っている。約束だから、ずっと、ずっと待っているんだよ"
    parts = asr.split_text(long)
    assert "".join(parts) == long.replace(" ", "")
    assert all(len(p) <= asr.MAX_CHARS for p in parts) and parts[0].endswith("。")


def test_segments_placed_on_detected_speech():
    speech = np.zeros(3000, np.float32)
    speech[210:400] = 1   # speech 2.1-4.0 s
    speech[900:1000] = 1  # 9.0-10.0 s
    # whisper says the segment runs 2.0-12.0 s and holds two sentences
    cues = asr.segments_to_cues([(2000, 12000, "あいうえおかきくけこ。さしすせそたちつてと")], speech)
    assert [c.text for c in cues] == ["あいうえおかきくけこ。", "さしすせそたちつてと"]
    assert abs(cues[0].start - 2000) <= 20  # 2.1 s minus 100 ms lead
    assert 1500 <= cues[1].start - 2000 <= 7000 and cues[1].end <= 10_400  # not stretched to 12 s


def test_speech_chunks_join_and_split():
    sp = np.zeros(4000, np.float32)
    sp[100:200] = 1; sp[225:300] = 1     # 1.0-2.0 and 2.25-3.0 s: joined (gap 250 ms)
    sp[500:510] = 1                      # 100 ms blip: dropped
    sp[1000:2800] = 1                    # 18 s monologue: split
    sp[1900:1910] = 0.2
    ch = asr.speech_chunks(sp)
    assert ch[0] == (850, 3150)
    assert len(ch) == 3 and all(b - a <= 12_300 for a, b in ch)
    assert abs(ch[1][1] - 150 - 19_000) < 600  # split near the dip at 19 s
