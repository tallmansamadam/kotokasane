from kotokasane import align, dictionary, grammar, kanji, nlp
from test_nlp import FIXTURE


def names(line):
    return {(line[p.start:p.end], p.key) for p in grammar.analyze(line)}


def test_grammar_points():
    assert ("食べている", "te-いる") in names("ご飯を食べている")
    assert {k for _, k in names("忘れちゃったの？")} >= {"te-shimau", "fp-の"}
    assert ("行こう", "volitional") in names("行こうぜ")
    assert ("思え", "imperative") in names("やられると思え")
    assert ("言うな", "na-prohib") in names("そんなこと言うな！")
    assert "fp-な" not in {k for _, k in names("そんなこと言うな！")}  # the prohibitive isn't also "musing な"
    assert ("させられ", "caus-pass") in names("食べさせられた")
    assert ("読まなきゃ", "nakya") in names("読まなきゃ")
    assert {k for _, k in names("読まなきゃいけないよね")} & {"fp-よね"} and "fp-ね" not in {k for _, k in names("いいよね")}


def test_kansai_ben():
    keys = {k for _, k in names("相手はまともな人間やない")}
    assert "ks-やない" in keys
    assert "ks-〜へん" in {k for _, k in names("効かへん")}
    assert "ks-〜とる" in {k for _, k in names("しとったら")}


def test_breakdown():
    w = [x for x in nlp.words("食べさせられなかった") if x.lemma == "食べる"][0]
    parts = grammar.breakdown(w)
    assert [p for p, _ in parts] == ["食べ", "させ", "られ", "なかっ", "た"]
    assert parts[1][1].startswith("causative") and parts[3][1].startswith("negative")


def test_alignment(tmp_path):
    p = tmp_path / "jm.db"
    dictionary.build(FIXTURE.encode(), p, progress=lambda m: None)
    d = dictionary.Dictionary(p)
    ws = nlp.words("ヴァッシュは本を食べた", d)
    pairs = align.align(ws, "Vash ate the book.", d)
    got = {ws[x.jp_index].text: "Vash ate the book."[x.en_spans[0][0]:x.en_spans[0][1]] for x in pairs}
    assert got["本"] == "book" and got["ヴァッシュ"] == "Vash"
    assert len({x.color for x in pairs}) == len(pairs)
    reserved = align.align(ws, "Vash ate the book.", d, reserved={"本": "#123456"})
    assert [x.color for x in reserved if ws[x.jp_index].text == "本"] == ["#123456"]


KANJIDIC = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE kanjidic2 [<!ELEMENT kanjidic2 (character*)>]>
<kanjidic2><character><literal>本</literal><misc><grade>1</grade><stroke_count>5</stroke_count><freq>10</freq><jlpt>4</jlpt></misc>
<reading_meaning><rmgroup><reading r_type="ja_on">ホン</reading><reading r_type="ja_kun">もと</reading>
<meaning>book</meaning><meaning>origin</meaning><meaning m_lang="fr">livre</meaning></rmgroup></reading_meaning></character></kanjidic2>"""
KANJIVG = """<?xml version="1.0" encoding="UTF-8"?>
<kanjivg xmlns:kvg="http://kanjivg.tagaini.net"><kanji id="kvg:kanji_0672c"><g id="kvg:0672c">
<path id="kvg:0672c-s1" d="M18.5,40.5c4,0.7,8.5,0.6,12.5,0.3"/><path id="kvg:0672c-s2" d="M52,13.5c1,1,1.5,2.5,1.5,4v80"/>
</g></kanji><kanji id="kvg:kanji_0672c-Kaisho"><g><path d="M0,0L1,1"/></g></kanji></kanjivg>"""


def test_kanji_db_and_paths(tmp_path):
    p = tmp_path / "kanji.db"
    kanji.build(KANJIDIC.encode(), KANJIVG.encode(), p)
    k = kanji.KanjiDB(p).get("本")
    assert k.meanings == ["book", "origin"] and k.on == ["ホン"] and k.kun == ["もと"]
    assert k.strokes == 5 and k.grade == 1 and len(k.paths) == 2  # variant (Kaisho) ignored
    pts = kanji.path_points(k.paths[0])
    assert pts[0] == (18.5, 40.5) and abs(pts[-1][0] - 31.0) < 1e-6 and abs(pts[-1][1] - 40.8) < 1e-6
    pts2 = kanji.path_points(k.paths[1])
    assert abs(pts2[-1][1] - 97.5) < 1e-6  # relative v80 after the curve
