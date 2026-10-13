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
