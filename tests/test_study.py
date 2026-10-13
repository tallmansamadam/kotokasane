import random

from kotokasane import dictionary, scenes
from kotokasane.study import KNOWN, LEARNING, Study
from kotokasane.subs import Cue
from test_nlp import FIXTURE


def test_split_scenes_on_pauses_and_snaps_to_cuts():
    cues = []
    t = 0
    for block in range(4):  # four conversations of ~60 s separated by 8 s of silence
        for i in range(20):
            cues.append(Cue(t, t + 2500, f"{block}-{i}"))
            t += 3000
        t += 8000
    sc = scenes.split_scenes(cues, duration_ms=t, cuts=[62_500, 300_000])
    assert len(sc) == 4
    assert sc[1].start == 62_500  # gap 59.5..67.0 s contained the shot change at 62.5 s
    assert all(c.text.startswith(f"{s.index}-") for s in sc for c in s.cues)
    assert sc[-1].end >= cues[-1].end


def test_long_monologue_still_splits():
    cues = [Cue(i * 2000, i * 2000 + 1900, str(i)) for i in range(150)]  # 300 s, no pauses
    sc = scenes.split_scenes(cues, duration_ms=300_000)
    assert 2 <= len(sc) <= 4 and all(s.end - s.start <= 160_000 for s in sc)


def test_vocab_and_quiz(tmp_path):
    p = tmp_path / "jm.db"
    dictionary.build(FIXTURE.encode(), p, progress=lambda m: None)
    d = dictionary.Dictionary(p)
    scene = scenes.Scene(0, 0, 10_000, [Cue(0, 2000, "日本語の本を読む"), Cue(3000, 5000, "本を食べた"),
                                       Cue(6000, 8000, "これを食べる", mt=True)])
    items = scenes.vocab_for_scene(scene, d, {"日本語": KNOWN}, n=5)
    assert [v.lemma for v in items] == ["本", "食べる"]  # 日本語 known, 読む not in this tiny dictionary
    assert items[0].count == 2 and items[0].color == scenes.PALETTE[0]
    assert items[1].example.text == "本を食べた"  # example never comes from the MT line
    qs = scenes.make_quiz(items, d, random.Random(1))
    assert qs[0].kind == "meaning" and items[0].meaning in qs[0].options
    assert qs[1].kind == "reading" and qs[1].answer == "たべる"


def test_srs_and_gates(tmp_path):
    s = Study(tmp_path / "study.db")
    cid = s.add_card("食べる", "たべる", "to eat", "本を食べた")
    assert s.status("食べる") == LEARNING
    assert s.add_card("食べる", "たべる", "to eat", "本を食べた") == cid  # no duplicates
    card = s.due_cards()[0]
    s.review(card, 2)
    card = s.all_cards()[0]
    assert card.interval == 1 and card.due > 0 and not s.due_cards()
    s.unlock("vid", 0)
    s.unlock("vid", 1)
    assert s.unlocked("vid") == {0, 1}
