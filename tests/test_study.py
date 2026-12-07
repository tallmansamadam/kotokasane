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


def test_one_card_per_line_and_card_kinds(tmp_path):
    from kotokasane.study import Study

    s = Study(tmp_path / "s.db")
    a = s.add_card("本当", "ほんとう", "really", "本当にいい場所なの", video="v.mkv", start_ms=1000)
    b = s.add_card("場所", "ばしょ", "place", "本当にいい場所なの", video="v.mkv", start_ms=1000)
    assert a == b  # same line: one card, two targets
    (card,) = s.all_cards()
    assert [t["lemma"] for t in card.targets] == ["本当", "場所"]
    k = s.add_kanji_card("場", "ジョウ、ば", "place", {"on": ["ジョウ"], "kun": ["ば"]})
    assert s.add_kanji_card("場", "", "", {}) == k  # one card per kanji
    s.add_form_card("付き合えねえ", "付き合える", "to associate", {"parts": [["ねえ", "negative"]]}, "お前とは付き合えねえ")
    kinds = sorted(c.kind for c in s.all_cards())
    assert kinds == ["form", "kanji", "sentence"]
    assert s.words_with("場")[0][0] == "場所"


def test_kanji_readings_inside_words():
    import pytest

    from kotokasane import kanji

    if not kanji.installed():
        pytest.skip("kanji data not installed")
    assert [r for _, r, _ in kanji.split_reading("日本語", "にほんご")] == ["に", "ほん", "ご"]
    assert [r for _, r, _ in kanji.split_reading("学校", "がっこう")] == ["がっ", "こう"]
    assert [r for _, r, _ in kanji.split_reading("人々", "ひとびと")] == ["ひと", "びと"]
    assert kanji.split_reading("今日", "きょう") is None  # read as a whole


def test_kanji_cards_for_a_word_are_added_once(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kotokasane import kanji
    from kotokasane.study import Study

    info = SimpleNamespace(on=["リョク"], kun=["ちから"], meanings=["power"], strokes=2, grade=1, jlpt=4, freq=62)
    monkeypatch.setattr(kanji, "shared", lambda: {"呪": info, "力": info, "学": info})
    st = Study(tmp_path / "s.db")
    assert st.add_kanji_cards("呪力", "じゅりょく", "呪力", "じゅりょく") == (["呪", "力"], [])
    assert st.add_kanji_cards("学力", "がくりょく", "学力") == (["学"], ["力"])
    assert [c.lemma for c in st.all_cards()] == ["呪", "力", "学"]
