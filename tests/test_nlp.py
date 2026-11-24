from kotokasane import dictionary, nlp

FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE JMdict [
<!ENTITY v1 "Ichidan verb">
<!ENTITY vt "transitive verb">
<!ENTITY n "noun (common) (futsuumeishi)">
<!ENTITY uk "word usually written using kana alone">
]>
<JMdict>
<entry><ent_seq>1358280</ent_seq><k_ele><keb>食べる</keb><ke_pri>ichi1</ke_pri></k_ele>
<r_ele><reb>たべる</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&v1;</pos><pos>&vt;</pos><gloss>to eat</gloss></sense><sense><gloss>to live on (e.g. a salary)</gloss></sense></entry>
<entry><ent_seq>1464530</ent_seq><k_ele><keb>日本語</keb><ke_pri>news1</ke_pri></k_ele>
<r_ele><reb>にほんご</reb></r_ele><sense><pos>&n;</pos><gloss>Japanese (language)</gloss></sense></entry>
<entry><ent_seq>1582310</ent_seq><k_ele><keb>本</keb><ke_pri>nf01</ke_pri></k_ele><r_ele><reb>ほん</reb></r_ele>
<sense><pos>&n;</pos><gloss>book</gloss></sense></entry>
<entry><ent_seq>2000000</ent_seq><k_ele><keb>此れ</keb></k_ele><r_ele><reb>これ</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><misc>&uk;</misc><gloss>this</gloss></sense></entry>
</JMdict>"""


def test_dictionary_build_and_lookup(tmp_path):
    p = tmp_path / "jm.db"
    dictionary.build(FIXTURE.encode(), p, progress=lambda m: None)
    d = dictionary.Dictionary(p)
    e = d.lookup("食べる")[0]
    assert e.headword == "食べる" and e.reading == "たべる"
    assert e.senses[0]["pos"] == ["v1", "vt"] and e.senses[1]["pos"] == ["v1", "vt"]  # pos carries over
    assert e.glosses()[0] == "to eat" and e.common
    assert d.lookup("これ")[0].headword == "此れ"  # usually-kana word found by its kana
    assert d.has("日本語") and not d.has("日本")


def test_words_group_conjugations_and_compounds(tmp_path):
    p = tmp_path / "jm.db"
    dictionary.build(FIXTURE.encode(), p, progress=lambda m: None)
    d = dictionary.Dictionary(p)
    ws = nlp.words("日本語の本を食べさせられなかった", d)
    texts = [(w.text, w.lemma) for w in ws]
    assert ("日本語", "日本語") in texts
    assert ("食べさせられなかった", "食べる") in texts
    eat = [w for w in ws if w.lemma == "食べる"][0]
    assert eat.lemma_reading == "たべる" and eat.drillable
    assert [w.text for w in ws if not w.is_content] == ["の", "を"]


def test_furigana_only_over_kanji():
    assert nlp.furigana("食べる", "たべる") == [("食", "た"), ("べる", None)]
    assert nlp.furigana("取り扱い", "とりあつかい") == [("取", "と"), ("り", None), ("扱", "あつか"), ("い", None)]
    assert nlp.furigana("ひらがな", "ひらがな") == [("ひらがな", None)]
    assert nlp.furigana("日本語", "ニホンゴ") == [("日本語", "にほんご")]


def test_romaji_answers():
    assert nlp.romaji_to_hiragana("taberu") == "たべる"
    assert nlp.romaji_to_hiragana("kitte") == "きって"
    assert nlp.romaji_to_hiragana("shinbun") == "しんぶん"
    assert nlp.romaji_to_hiragana("kon'nichiha") == "こんにちは"
    assert nlp.same_reading("nihongo", "ニホンゴ")
    assert nlp.same_reading("にほんご", "にほんご")
    assert not nlp.same_reading("nihon", "にほんご")


def test_highlighted_word_gets_its_own_entry():
    """The card explains what's highlighted: the right homograph, set phrases whole, potentials via their verb."""
    import pytest

    from kotokasane import dictionary as dm

    if not dm.installed():
        pytest.skip("dictionary not installed")
    d = dm.shared()

    def entry(line, text):
        w = next(x for x in nlp.words(line, d) if x.text == text)
        es, whole = d.for_word(w.text, w.reading, w.lemma, w.lemma_reading, w.pos, 1, len(w.tokens))
        return (es[0].headword if es else None), whole

    assert entry("全部なっちゃった", "なっちゃった") == ("成る", False)  # not 生る "to bear fruit"
    assert entry("いただきます", "いただきます") == ("頂きます", True)
    assert entry("お前とは付き合えねえ", "付き合えねえ") == ("付き合う", False)


def test_colour_matching_covers_pronouns_loanwords_and_grammar():
    import pytest

    from kotokasane import align
    from kotokasane import dictionary as dm

    if not dm.installed():
        pytest.skip("dictionary not installed")
    d = dm.shared()

    def pairs(jp, en):
        words = nlp.words(jp, d)
        return {words[p.jp_index].text: en[p.en_spans[0][0]:p.en_spans[0][1]] for p in align.align(words, en, d)}

    got = pairs("俺の血はタダじゃねえ", "My blood ain't free, though.")
    assert got.get("俺") == "My" and got.get("血") == "blood"
    got = pairs("やっぱ デビルハンターが 一番 もうかるな", "Being a devil hunter pays the best after all.")
    assert got.get("デビルハンター") == "devil hunter"  # by sound, without the article
    got = pairs("闇市で こいつの死体を売りゃ", "This one's corpse will fetch a hefty sum on the black market.")
    assert got.get("闇市") == "black market" and got.get("死体") == "corpse"
