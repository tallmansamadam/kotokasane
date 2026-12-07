"""Word-alignment model: which links are kept, and the worker/cache around it (no model needed)."""

import re
import sys
import time

from kotokasane import neural, nlp


def pick(jp, en, links):
    words = nlp.words(jp)
    tokens = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"\w[\w'\-]*", en)]
    wi = {w.text: i for i, w in enumerate(words)}
    ti = {t[2]: j for j, t in enumerate(tokens)}
    pairs = neural.select(words, tokens, {(wi[a], ti[b]): p for a, b, p in links})
    return {words[p.jp_index].text: ("+".join(en[a:b] for a, b in p.en_spans), p.color) for p in pairs}


def test_filler_links_are_dropped():
    got = pick("俺の血", "the blood I have", [("俺", "I", 0.9), ("の", "the", 0.9), ("血", "blood", 0.9), ("血", "have", 0.8)])
    assert {k: v[0] for k, v in got.items()} == {"俺": "I", "血": "blood"}


def test_neighbours_sharing_an_english_word_share_its_colour():
    got = pick("腹が立つ", "really pissed", [("腹", "pissed", 0.9), ("立つ", "pissed", 0.6)])
    assert got["腹"][0] == "pissed" and got["腹"] == got["立つ"]


FAKE = """
import sys
for line in sys.stdin:
    open(sys.argv[1], "a").write("x")
    print('[[0, [[0, 5]], "#fff"]]', flush=True)
"""


def test_aligner_asks_once_then_remembers(tmp_path, monkeypatch):
    monkeypatch.setenv("KOTOKASANE_HOME", str(tmp_path))
    asked, done = tmp_path / "asked", []
    a = neural.Aligner(lambda: done.append(1), [sys.executable, "-c", FAKE, str(asked)])
    try:
        assert a.get(["血"], "blood") is None  # not known yet
        end = time.time() + 20
        while not done and time.time() < end:
            time.sleep(0.02)
        assert a.get(["血"], "blood")[0].en_spans == [(0, 5)]
    finally:
        a.close()
    b = neural.Aligner(command=["does-not-exist"])
    assert b.get(["血"], "blood")[0].jp_index == 0  # from disk, no worker
    assert asked.read_text() == "x"
    b.get(["犬"], "dog")
    b.thread.join(10)
    assert b.failed and b.get(["犬"], "dog") is None  # a broken worker leaves the dictionary in charge
