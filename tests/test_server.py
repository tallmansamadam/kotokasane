import threading

import pytest
import requests

from kotokasane import server
from kotokasane.config import server_info


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("KOTOKASANE_HOME", str(tmp_path))
    s = server.make_server(port=0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}", server_info()["token"]
    s.shutdown()


def test_only_extensions_and_token_holders(srv):
    base, token = srv
    assert requests.get(base + "/status").status_code == 403
    assert requests.get(base + "/status", headers={"Origin": "https://example.com"}).status_code == 403
    assert requests.get(base + "/status", params={"token": token}, headers={"Origin": "https://example.com"}).status_code == 403
    assert requests.get(base + "/status", params={"token": "wrong"}).status_code == 403
    port = base.rsplit(":", 1)[1]
    assert requests.get(base + "/status", params={"token": token}, headers={"Host": f"evil.test:{port}"}).status_code == 403
    r = requests.get(base + "/status", headers={"Origin": "chrome-extension://abcdef"})
    assert r.status_code == 200 and r.headers["Access-Control-Allow-Origin"] == "chrome-extension://abcdef"
    assert requests.get(base + "/status", params={"token": token}).json()["ok"]


def test_analyze_and_word_status(srv):
    base, token = srv
    h = {"Origin": "moz-extension://x"}
    words = requests.post(base + "/analyze", json={"lines": ["本を読んだ"]}, headers=h).json()["lines"][0]
    read = [w for w in words if w["lemma"] == "読む"][0]
    assert read["text"] == "読んだ" and read["status"] == "new"
    assert ["読", "よ"] in read["furigana"]
    requests.post(base + "/word", json={"lemma": "読む", "status": "known"}, headers=h)
    words = requests.post(base + "/analyze", json={"lines": ["本を読んだ"]}, headers=h).json()["lines"][0]
    assert [w for w in words if w["lemma"] == "読む"][0]["status"] == "known"


def test_annotate_and_wordinfo(srv):
    base, token = srv
    h = {"Origin": "chrome-extension://x"}
    r = requests.post(base + "/annotate", json={"jp": "本を読んだ\n元気？", "en": "I read the book."}, headers=h).json()
    assert len(r["lines"]) == 2 and isinstance(r["en_spans"], list)
    read = [w for w in r["lines"][0] if w["lemma"] == "読む"][0]
    assert [p for p, _ in read["breakdown"]] == ["読ん", "だ"]
    info = requests.post(base + "/wordinfo", json={"lemma": "本", "reading": "ほん"}, headers=h).json()
    assert info["kanji"][0]["literal"] == "本" and "entries" in info


def test_session_endpoints_for_the_jellyfin_overlay(srv, tmp_path, monkeypatch):
    from kotokasane import clips, pipeline
    from kotokasane.study import Study
    from kotokasane.subs import Cue, Track

    base, token = srv
    video = tmp_path / "ep.mkv"
    video.write_bytes(b"x")
    h = {"X-Kotokasane-Token": token}
    call = lambda name, **p: requests.post(f"{base}/{name}", json=p, headers=h).json()  # noqa: E731
    assert call("session_load", path=str(video)) == {"state": "none"}
    r = pipeline.BuildResult()
    r.video = str(video)
    r.tracks = {"ja": Track([Cue(1000, 2000, "（足音）"), Cue(3000, 4000, "本を\n読んだ")], "ja"), "en": Track([Cue(3000, 4000, "I read it.")], "en")}
    pipeline.save_cache(r)
    got = call("session_load", path=str(video))
    assert got["state"] == "ready" and [c["text"] for c in got["tl"]] == ["本を\n読んだ"]  # sound captions hidden
    cut = []
    monkeypatch.setattr(clips, "save", lambda *a, **k: cut.append(a[3].name))
    words = [w for line in call("annotate", jp="本を\n読んだ", en="")["lines"] for w in line]
    i = [w["lemma"] for w in words].index("読む")
    assert call("wordinfo", lemma="読む", text="読んだ", jp="本を\n読んだ", index=i)["form"]
    done = call("session_card", path=str(video), what="learn", jp="本を\n読んだ", index=i, start=3000, end=4000, sentence="本を\n読んだ", en="I read it.")
    assert done["status"] == "learning" and len(cut) == 1
    cards = [c for c in Study(tmp_path / "study.db").all_cards() if c.kind == "sentence"]
    assert [(c.lemma, c.sentence, c.sentence_native, c.video) for c in cards] == [("読む", "本を 読んだ", "I read it.", str(video))]
