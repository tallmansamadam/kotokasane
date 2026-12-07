import random

import numpy as np
import pytest

from kotokasane import dual, handoff, names, subs, timing
from kotokasane.config import Settings
from kotokasane.subs import Cue, Track


# ------------------------------------------------------------------------------------ parsing

def test_srt_tolerant():
    text = ("﻿1\r\n00:00:01,000 --> 00:00:02,500\r\n<i>Hello</i>\r\n\r\n"
            "2\n00:00:03.2 --> 00:00:04,000\nSecond\nline\n\n3\n1:05,000 --> 1:06,000\nno hours\n")
    cues = subs.parse(text)
    assert [(c.start, c.end) for c in cues] == [(1000, 2500), (3200, 4000), (65000, 66000)]
    assert cues[0].text == "Hello"
    assert cues[1].text == "Second\nline"


def test_srt_index_not_swallowed_into_text():
    cues = subs.parse("1\n00:00:01,000 --> 00:00:02,000\nA\n2\n00:00:03,000 --> 00:00:04,000\nB\n")
    assert [c.text for c in cues] == ["A", "B"]


def test_ass_styles_and_drawings():
    text = """[Script Info]
[V4+ Styles]
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\i1}こんにちは{\\i0}\\Nせかい
Dialogue: 0,0:00:03.00,0:00:04.00,Sign,,0,0,0,,{\\pos(10,10)}Station
Dialogue: 0,0:00:03.00,0:00:04.00,Sign,,0,0,0,,{\\p1}m 0 0 l 10 10{\\p0}
Dialogue: 0,0:00:05.00,0:00:06.00,OP Romaji,,0,0,0,,{\\k20}ka{\\k20}ze
Comment: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,ignored
"""
    cues = subs.parse(text)
    assert [(c.start, c.end, c.text, c.kind) for c in cues] == [
        (1000, 2500, "こんにちは\nせかい", "dialogue"),
        (3000, 4000, "Station", "sign"),
        (5000, 6000, "kaze", "song"),
    ]


def test_vtt_and_ttml_and_json3():
    vtt = "WEBVTT\n\nNOTE x\n\n00:01.000 --> 00:02.000 align:start\n<c.yellow>Hi</c> <00:01.500>there\n"
    assert [(c.start, c.end, c.text) for c in subs.parse(vtt)] == [(1000, 2000, "Hi there")]
    ttml = ('<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttp="http://www.w3.org/ns/ttml#parameter" '
            'ttp:tickRate="10000000"><body><div><p begin="10000000t" end="25000000t">一行目<br/>二行目</p>'
            '<p begin="00:00:03.000" end="00:00:04.000">x</p></div></body></tt>')
    assert [(c.start, c.end, c.text) for c in subs.parse(ttml)] == [(1000, 2500, "一行目\n二行目"), (3000, 4000, "x")]
    j = '{"events":[{"tStartMs":1000,"dDurationMs":500,"segs":[{"utf8":"a"},{"utf8":"b"}]},{"tStartMs":2000}]}'
    assert [(c.start, c.end, c.text) for c in subs.parse(j)] == [(1000, 1500, "ab")]


def test_shift_jis_decoding_and_lang():
    data = "1\n00:00:01,000 --> 00:00:02,000\nお前は誰だ？\n".encode("cp932")
    t = subs.load_bytes(data, "x.srt")
    assert t.cues[0].text == "お前は誰だ？" and t.lang == "ja"
    assert subs.detect_lang(["Where are you going? I don't know what this is."]) == "en"


def test_writers_roundtrip_exact_ms():
    cues = [Cue(1, 999, "a"), Cue(3_600_001, 3_601_234, "b\nc")]
    assert [(c.start, c.end, c.text) for c in subs.parse(subs.write_srt(cues))] == [(1, 999, "a"), (3_600_001, 3_601_234, "b\nc")]
    assert [(c.start, c.end) for c in subs.parse(subs.write_vtt(cues))] == [(1, 999), (3_600_001, 3_601_234)]
    assert subs.fmt_ass_time(1234) == "0:00:01.23" and subs.fmt_ass_time(1235) == "0:00:01.24"


# -------------------------------------------------------------------------------------- names

@pytest.mark.parametrize("name,title,season,ep", [
    ("[pseudo] Trigun - 21 - Out of time [540p] [h.265].mkv", "Trigun", None, 21),
    ("[SubsPlease] Sousou no Frieren - 05 (1080p) [ABCD1234].mkv", "Sousou no Frieren", None, 5),
    ("Frieren.Beyond.Journeys.End.S01E05.1080p.WEB.H264-XYZ.mkv", "Frieren Beyond Journeys End", 1, 5),
    ("[Erai-raws] Kusuriya no Hitorigoto 2nd Season - 03v2 [1080p].mkv", "Kusuriya no Hitorigoto", 2, 3),
    ("Spy x Family - S02E10.mkv", "Spy x Family", 2, 10),
    ("Shingeki no Kyojin Ep 12.mp4", "Shingeki no Kyojin", None, 12),
    ("Mushishi 03 [BD 1080p].mkv", "Mushishi", None, 3),
    ("葬送のフリーレン 第5話.srt", "葬送のフリーレン", None, 5),
    (".timedS1E01.srt", "timed", 1, 1),
])
def test_parse_name(name, title, season, ep):
    p = names.parse_name(name)
    assert (p.title, p.season, p.episode) == (title, season, ep)


def test_title_similarity():
    assert names.title_similarity("Trigun", "TRIGUN") == 1.0
    assert names.title_similarity("Sousou no Frieren", "Sōsō no Frieren") > 0.8
    assert names.title_similarity("Trigun", "Naruto") < 0.5


# ------------------------------------------------------------------------------------- timing

def _random_dialogue(seed=1, n=180, total_ms=1_400_000):
    rng = random.Random(seed)
    cues, t = [], 5000
    while len(cues) < n and t < total_ms:
        d = rng.randint(900, 4000)
        cues.append(Cue(t, t + d, f"line {len(cues)}"))
        t += d + rng.choice([rng.randint(100, 600), rng.randint(1000, 5000)])
    return cues


def _speech_from(cues, length_ms, noise=0.25, seed=2):
    """Fake VAD output: speech where the true cues are, plus noise and missed bits."""
    rng = np.random.default_rng(seed)
    sig = timing.activity(cues, length_ms // timing.RES).astype(np.float64)
    sig = 0.75 * sig + noise * rng.random(len(sig))
    return np.clip(sig, 0, 1).astype(np.float32)


def test_align_constant_offset_against_noisy_speech():
    truth = _random_dialogue()
    ref = _speech_from(truth, 1_500_000)
    shifted = subs.shift(truth, -3730)
    out, res = timing.align(shifted, ref)
    errs = [abs(a.start - b.start) for a, b in zip(out, truth)]
    assert max(errs) <= 30, res.describe()
    assert len(res.splits) == 1


def test_align_framerate_stretch():
    truth = _random_dialogue(seed=3)
    ref = _speech_from(truth, 1_500_000, seed=4)
    # subtitles timed for a 25 fps PAL master: times compressed by 23.976/25, plus an offset
    pal = [Cue(round(c.start * 23.976 / 25) + 1200, round(c.end * 23.976 / 25) + 1200, c.text) for c in truth]
    out, res = timing.align(pal, ref)
    errs = sorted(abs(a.start - b.start) for a, b in zip(out, truth))
    assert errs[len(errs) // 2] <= 30 and errs[-1] <= 80, res.describe()
    assert abs(res.scale - 25 / 23.976) < 1e-6


def test_align_piecewise_ad_break():
    """TV version has a 90 s ad break after 10 minutes that the subtitle's release doesn't."""
    sub_release = _random_dialogue(seed=5)
    truth = [Cue(c.start + (90_000 if c.start > 600_000 else 0) + 2000,
                 c.end + (90_000 if c.start > 600_000 else 0) + 2000, c.text) for c in sub_release]
    ref = _speech_from(truth, 1_700_000, seed=6)
    out, res = timing.align(sub_release, ref)
    errs = sorted(abs(a.start - b.start) for a, b in zip(sorted(out, key=lambda c: c.text), sorted(truth, key=lambda c: c.text)))
    within = sum(e <= 60 for e in errs) / len(errs)
    assert within > 0.97, (res.describe(), errs[-10:])
    assert 2 <= len(res.splits) <= 4


def test_align_leaves_synced_subs_alone():
    truth = _random_dialogue(seed=7)
    ref = _speech_from(truth, 1_500_000, seed=8)
    out, res = timing.align(truth, ref)
    assert res.offset_ms == 0 and res.scale == 1.0
    assert max(abs(a.start - b.start) for a, b in zip(out, truth)) <= 40


def test_align_to_other_language_track():
    """English track (different segmentation) as the reference for Japanese subs."""
    ja = _random_dialogue(seed=9)
    en = []
    for c in ja:  # english splits long lines in two and pads timing slightly
        if c.duration > 2500:
            mid = c.start + c.duration // 2
            en += [Cue(c.start - 80, mid, "a"), Cue(mid, c.end + 120, "b")]
        else:
            en.append(Cue(c.start - 50, c.end + 100, "x"))
    ref = timing.activity(en, 1_500_000 // timing.RES)
    out, res = timing.align(subs.shift(ja, 12_340), ref)
    assert max(abs(a.start - b.start) for a, b in zip(out, ja)) <= 60, res.describe()


# ------------------------------------------------------------------------------- dual output

def test_merge_segments_never_early_or_late():
    ja = [Cue(1000, 3000, "あ"), Cue(3000, 5000, "い")]
    en = [Cue(1050, 4000, "A")]
    segs = dual.merge_segments(ja, en)
    assert [(a, b, [c.text for c in t], [c.text for c in n]) for a, b, t, n in segs] == [
        (1000, 1050, ["あ"], []), (1050, 3000, ["あ"], ["A"]), (3000, 4000, ["い"], ["A"]), (4000, 5000, ["い"], [])]


def test_ass_output_keeps_independent_timing(tmp_path):
    s = Settings(tmp_path / "s.json")
    s["ass_furigana"] = False
    ja = Track([Cue(1000, 2500, "こんにちは"), Cue(3000, 4000, "看板", kind="sign")], "ja")
    en = Track([Cue(1100, 2600, "Hello {there}", mt=True)], "en")
    text = dual.write_ass(ja, en, s)
    assert "Dialogue: 1,0:00:01.00,0:00:02.50,TL,,0,0,0,,こんにちは" in text
    assert "Dialogue: 0,0:00:01.10,0:00:02.60,NL-MT,,0,0,0,,Hello ｛there｝" in text
    assert "看板" not in text  # signs off by default
    reparsed = subs.parse(text)
    assert [(c.start, c.end) for c in reparsed] == [(1000, 2500), (1100, 2600)]


# ------------------------------------------------------------------------------------ handoff

def test_handoff_keeps_source_timing(tmp_path):
    src = [Cue(1000, 2000, "Hello"), Cue(2500, 3000, "Bye", style="Default")]
    job = handoff.export_job(src, "en", "ja", "Show 05", folder=tmp_path)
    assert job.name == "Show_05.en-to-ja.srt"
    # The "translator" mangles a timestamp and drops nothing.
    answer = tmp_path / "Show_05.en-to-ja.ja.srt"
    answer.write_text("1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n2\n00:00:09,999 --> 00:00:10,000\nじゃあね\n",
                      "utf-8")
    cues, problems = handoff.import_job(answer)
    assert [(c.start, c.end, c.text, c.mt) for c in cues] == [(1000, 2000, "こんにちは", True), (2500, 3000, "じゃあね", True)]
    assert problems == []
    assert handoff.completed("Show 05", "en", "ja", folder=tmp_path) == answer


def test_handoff_reports_missing(tmp_path):
    src = [Cue(1000, 2000, "a"), Cue(3000, 4000, "b"), Cue(5000, 6000, "c")]
    handoff.export_job(src, "en", "ja", "x", folder=tmp_path)
    answer = tmp_path / "x.en-to-ja.ja.srt"
    answer.write_text("1\n00:00:01,000 --> 00:00:02,000\nあ\n\n3\n00:00:05,000 --> 00:00:06,000\nう\n", "utf-8")
    cues, problems = handoff.import_job(answer)
    assert [c.start for c in cues] == [1000, 5000]
    assert any("cue 2 missing" in p for p in problems)


def test_filler_detection():
    for t in ["（銃声）", "ああっ", "チッ", "♪〜", "（市民たち）うわあ！", "ヒエエーッ", "Ahhh", "Tsk"]:
        assert subs.is_filler(t), t
    for t in ["え？ 本当？", "待って", "（ヴァッシュ）行くぞ", "What is that?!", "お前は誰だ"]:
        assert not subs.is_filler(t), t


def test_ass_furigana_layout_and_reread(tmp_path):
    s = Settings(tmp_path / "s.json")
    long = "様子を見に行った者たちからな連絡が途絶えてしまったんだよ本当にどうしようもないなあ" * 2
    ja = Track([Cue(1000, 2500, "日本語を勉強する"), Cue(3000, 5000, long)], "ja")
    en = Track([Cue(1000, 2500, "I study Japanese")], "en")
    text = dual.write_ass(ja, en, s)
    ruby = [l for l in text.splitlines() if ",TL-Ruby," in l]
    # ruby per kanji when the reading splits cleanly (日 に · 本 ほん · 語 ご; 勉 べん · 強 きょう)
    ends = {l.rsplit("}", 1)[-1].rsplit(",", 1)[-1] for l in ruby}
    assert {"に", "ほん", "ご", "べん", "きょう"} <= ends or any(l.endswith("にほんご") for l in ruby)
    rows = [l for l in text.splitlines() if ",TL,ds-row," in l]
    assert len(rows) >= 3 and all("\\pos(" in l for l in rows)  # the long line wrapped onto 2+ rows
    back = [c for c in subs.parse(text) if subs.detect_lang(c.text) == "ja"]
    assert [c.text.replace("\n", "") for c in back] == ["日本語を勉強する", long]
    assert all(c.kind == "dialogue" for c in back)


def test_sound_captions_are_not_speech():
    """Closed-caption sound notes, music marks and breathing aren't shown as dialogue (they appear long
    before anyone speaks); spoken reactions and short words stay."""
    from kotokasane import subs

    for t in ("（コードを引く音）", "♪～", "（デンジ）ハァ ハァ ハァ…", "うう…", "ん…", "う… ん？",
              "ジジッ　ジジッ…（街灯の点滅音）", "タッタッ…（足音）\n（虎杖悠仁）はぁ　はぁ…。", "(door creaks)"):
        assert subs.is_wordless(t), t
    for t in ("仕事行くか", "うん", "はい", "ああ？", "ええっ!?", "ほう～。", "（コベニ）それなら よかった （姫野）はっ…",
              "Huh?", "♪ 歌詞 ♪"):
        assert not subs.is_wordless(t), t
    shown = subs.speech_only([subs.Cue(0, 1000, "（足音）"), subs.Cue(2000, 3000, "（デンジ）仕事行くか")])
    assert [c.text for c in shown] == ["仕事行くか"]


def test_builds_survive_moving_the_video(tmp_path, monkeypatch):
    import hashlib
    import json

    from kotokasane import pipeline

    monkeypatch.setenv("KOTOKASANE_HOME", str(tmp_path / "home"))
    a, b = tmp_path / "old" / "ep.mkv", tmp_path / "new" / "ep.mkv"
    a.parent.mkdir(), b.parent.mkdir()
    a.write_bytes(b"x" * 50)
    r = pipeline.BuildResult()
    r.video, r.tracks = str(a), {"ja": Track([Cue(0, 1, "犬")], "ja")}
    pipeline.save_cache(r)
    # what 0.3.5 and earlier saved: the same build under a key that included the folder
    new = tmp_path / "home" / "cache" / "tracks" / f"{pipeline.video_key(a)}.json"
    st = a.stat()
    old = new.with_name(hashlib.sha1(f"{a.resolve()}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16] + ".json")
    new.rename(old)
    a.rename(b)
    hit = pipeline.cached(str(b))
    assert hit and hit.video == str(b) and hit.tracks["ja"].cues[0].text == "犬"
    c = tmp_path / "other" / "ep.mkv"  # same name, different file: not adopted
    c.parent.mkdir()
    c.write_bytes(b"y" * 51)
    assert pipeline.cached(str(c)) is None
    assert json.loads(old.read_text("utf-8"))["video"] == str(a)  # the old entry is left alone


def test_half_size_furigana_events_are_not_lines():
    head = "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    rows = [("0:00:01.00,0:00:03.00", r"{\pos(252,353)\c&H0000FFFF\fscx50\fscy50}じゅりょく"),
            ("0:00:01.00,0:00:03.00", r"{\pos(252,407)\c&H0000FFFF}呪力の強弱{\fscx50}。"),
            ("0:00:04.00,0:00:06.00", r"{\pos(172,437)}まずは"),  # a real row, full size
            ("0:00:04.00,0:00:06.00", r"{\pos(172,497)\fscx50}「{\fscx100}質量{\fscx50}」"),  # narrow, not small
            ("0:00:07.00,0:00:08.00", r"{\fscx50\fscy50}ひそひそ"),  # small, but no kanji it could be a reading of
            ("0:00:09.00,0:00:10.00", r"{\fscx50\fscy50}小声")]
    cues = subs.parse_ass(head + "\n".join(f"Dialogue: 0,{t},Default,,0,0,0,,{x}" for t, x in rows))
    assert [c.text for c in cues] == ["呪力の強弱。", "まずは\n「質量」", "ひそひそ", "小声"]


def test_two_row_tv_captions_become_one_line():
    head = "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ruby = [(1, r"{\pos(252,353)\fscx50\fscy50}じゅりょく")]  # marks the file as a TV-caption rip
    rows = [(1, r"{\pos(252,407)\c&H0000FFFF}呪力の強弱だけじゃなく"), (1, r"{\pos(252,497)\c&H0000FFFF}形状からも➡"),
            (3, r"{\pos(172,437)}≪あの日から"), (3, r"{\pos(212,497)}言い聞かせている≫"),  # indented under an open ≪
            (5, r"{\pos(412,437)\c&H0000FFFF}私も…。"), (5, r"{\pos(412,497)\c&H0000FF00}ダメです。"),  # another colour
            (7, r"{\pos(352,437)}知らない。"), (7, r"{\pos(392,497)}ドカッ！"),  # indented, nothing open
            (9, r"{\pos(172,437)}（回想）"), (9, r"{\pos(172,497)}行こう。"),
            (11, r"{\pos(172,437)}（恵）先生。"), (11, r"{\pos(172,497)}（虎杖）寝るんだな。")]  # two speakers

    def parse(rs):
        return [c.text for c in subs.parse_ass(head + "\n".join(
            f"Dialogue: 0,0:00:{t:02}.00,0:00:{t + 1:02}.50,Default,,0,0,0,,{x}" for t, x in rs))]

    assert parse(ruby + rows) == ["呪力の強弱だけじゃなく\n形状からも➡", "≪あの日から\n言い聞かせている≫", "私も…。", "ダメです。",
                                  "知らない。", "ドカッ！", "（回想）\n行こう。", "（恵）先生。", "（虎杖）寝るんだな。"]
    assert len(parse(rows)) == len(rows)  # any other .ass file: rows left alone
