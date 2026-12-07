"""The Qt subtitle panel keeps a fixed size and never draws outside it."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
qt = pytest.importorskip("PySide6.QtWidgets")

from kotokasane import nlp  # noqa: E402
from kotokasane.subs import Cue  # noqa: E402


class FakePlayer:
    statuses = {}
    settings = {}

    def __init__(self, **opts):
        self.opts = {"furigana": True, "match": False, "native_mode": "show", **opts}

    def opt(self, k):
        return self.opts.get(k)

    def analyze(self, text):
        return nlp.words(text)

    def vocab_colors(self):
        return {}


@pytest.fixture(scope="module")
def app():
    from kotokasane.qt import theme

    a = qt.QApplication.instance() or qt.QApplication([])
    theme.apply(a)
    return a


def render(view, width=1000):
    view.resize(width, view.height())
    view.grab()  # runs paintEvent
    return view


def test_fits_and_standard_positions(app):
    from kotokasane.qt.player import SubtitleView

    v = SubtitleView(FakePlayer())
    h = v.height()
    v.show_lines([Cue(0, 1000, "お前のせいなのか？")], [Cue(0, 1000, "Do we have you to blame?!")])
    render(v)
    one_row_bottom = max(r.bottom() for r, _, _ in v.boxes)
    v.show_lines([Cue(0, 1000, "先生の所に逃げるんだ")], [Cue(0, 1000, "Run to the doctor!")])
    render(v)
    assert max(r.bottom() for r, _, _ in v.boxes) == one_row_bottom  # same baseline for every short line
    assert v.height() == h


def test_crowded_lines_shrink_instead_of_clipping(app):
    from kotokasane.qt.player import SubtitleView

    v = SubtitleView(FakePlayer())
    long = "様子を見に行った者たちからな連絡が途絶えてしまった"
    tl = [Cue(0, 1000, long + "\n" + long), Cue(0, 1000, "（ヴァッシュ）待ってくれ\nそんなことをしたら確実にやられるぞ")]
    nl = [Cue(0, 1000, "The ones who went to check it out stopped reporting in and nobody knows what happened to them "
                       "after that, and we have no idea who is coming next or when.")]
    v.show_lines(tl, nl)
    render(v, 900)
    assert v.boxes and min(r.top() for r, _, _ in v.boxes) >= 0
    assert max(r.bottom() for r, _, _ in v.boxes) <= v.en_rect.top() + 4
    assert v.en_rect.top() < v.height()


def test_processing_view_saws_through_log_lines(app):
    from kotokasane.qt.processing import ProcessingView

    v = ProcessingView()
    v.resize(1200, 700)
    v.show()
    v.start("Preparing test.mkv")
    v.feed("Searching kitsunekko…\nsecond line ignored")
    assert v.status.startswith("Searching kitsunekko")
    seen = set()
    for _ in range(1500):
        v._step()
        seen.add(v.rows[-1]["text"])
    assert "Searching kitsunekko…" in seen  # log lines become rows to cut
    assert len(seen) >= 3  # it keeps going with filler lines once the log runs dry
    v.grab()  # paints without error
    v.fail("boom")
    v.grab()
    v.stop()
    assert not v.timer.isActive()


@pytest.mark.parametrize("opts", [{"match": True}, {"match": False, "pos_colors": True}])
def test_english_is_coloured_like_its_japanese_word(app, opts):
    """Colour match and Parts mode both colour the English partner, in the Japanese word's colour."""
    from kotokasane import dictionary as dm
    from kotokasane.qt.player import POS_COLORS, SubtitleView

    if not dm.installed():
        pytest.skip("dictionary not installed")
    en = "My blood ain't free, though."
    v = SubtitleView(FakePlayer(**opts))
    v.resize(1000, v.height())
    v.show_lines([Cue(0, 1, "俺の血はタダじゃねえ")], [Cue(0, 1, en)])
    v.grab()
    got = {en[a:b]: c for a, b, c in v.en_spans}
    assert {"My", "blood"} <= got.keys()
    if opts.get("pos_colors"):
        assert got["blood"] == POS_COLORS["noun"] and got["My"] == POS_COLORS["pronoun"]
