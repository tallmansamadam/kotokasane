import subprocess

import pytest

from kotokasane import export, extract, media
from kotokasane.config import Settings
from kotokasane.subs import Cue, Track

pytestmark = pytest.mark.skipif(not media.ffmpeg_path(), reason="needs ffmpeg")


@pytest.fixture()
def video(tmp_path):
    v = tmp_path / "Show - 01.mkv"
    subprocess.run([media.ffmpeg_path(), "-v", "error", "-f", "lavfi", "-i", "testsrc=d=4:s=320x240",
                    "-f", "lavfi", "-i", "sine=d=4", "-c:v", "libx264", "-c:a", "aac",
                    "-metadata:s:a:0", "language=jpn", str(v)], check=True)
    return v


def tracks():
    ja = Track([Cue(500, 1800, "こんにちは"), Cue(2000, 3500, "元気？", mt=True)], "ja")
    en = Track([Cue(600, 1900, "Hello"), Cue(2100, 3400, "How are you?")], "en")
    return ja, en


def test_softsub_mkv_has_three_tagged_tracks(video, tmp_path):
    s = Settings(tmp_path / "s.json")
    out = export.softsub(video, *tracks(), s, tmp_path / "out.mkv", log=lambda m: None)
    streams, _ = media.probe(out)
    sub = [x for x in streams if x.kind == "subtitle"]
    assert [(x.codec, x.lang) for x in sub] == [("subrip", "ja"), ("subrip", "en"), ("ass", "ja")]
    assert [x.default for x in sub] == [False, False, True]
    assert sum(1 for x in streams if x.kind == "video") == 1 and sum(1 for x in streams if x.kind == "audio") == 1
    # and extracting it again gives the cues back with their timing
    got = extract.extract(out, tmp_path / "x", log=lambda m: None)
    names = sorted(d.path.name for d in got if d.path)
    assert names[:2] == ["out.en.srt", "out.ja.srt"]
    assert names[2].startswith("out.ja.") and names[2].endswith(".ass")  # the combined track, named by its title
    text = (tmp_path / "x" / "out.ja.srt").read_text("utf-8")
    assert "00:00:00,500 --> 00:00:01,800" in text and "こんにちは" in text


def test_hardsub_cpu(video, tmp_path):
    s = Settings(tmp_path / "s.json")
    out = export.hardsub(video, *tracks(), s, tmp_path / "out.mp4", log=lambda m: None, prefer_gpu=False)
    streams, duration = media.probe(out)
    assert [x.kind for x in streams] == ["video", "audio"] and abs(duration - 4) < 0.5
    assert not [x for x in streams if x.kind == "subtitle"]  # burned in, not a track
