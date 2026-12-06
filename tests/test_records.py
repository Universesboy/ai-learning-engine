"""我的知识库 and 阅读档案: records found by words and by meaning, with where they came from; one archive per source."""
from tests.fake_llm import FakeLLM
from tests.test_annotations import ANCHOR, _book
from tests.test_pipeline import _app


def _rec(c, **kw):
    body = {"kind": "highlight", "anchor": ANCHOR, "quote": "", **kw}
    r = c.post("/api/annotations", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_search_by_words_then_meaning_with_sources(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    words = _rec(c, book_id=bid, quote="护城河要宽", page=2, tags=["投资"])
    close = _rec(c, book_id=bid, quote="护城河要很宽", page=3)
    _rec(c, book_id=bid, quote="今天的天气很好", page=4)
    doc = _rec(c, kind="thought", doc_path="resources/营销.md", text="护城河要宽的生意才值得长期做", quote="")
    r = c.get("/api/knowledge/search", params={"q": "护城河要宽"}).json()
    assert r["semantic"] is True
    got = [(a["id"], a["match"]) for a in r["items"]]
    matches = [m for _, m in got]
    assert matches == sorted(matches, key=lambda m: m != "words")   # word matches come first
    assert {(words["id"], "words"), (doc["id"], "words")} <= set(got)
    assert (close["id"], "meaning") in got                 # no shared phrase, close in meaning
    assert all(a["quote"] != "今天的天气很好" for a in r["items"])
    by_id = {a["id"]: a for a in r["items"]}
    assert by_id[words["id"]]["source_title"] == "n" and by_id[words["id"]]["page"] == 2
    assert by_id[doc["id"]]["doc_path"] == "resources/营销.md"
    # filters apply to meaning hits too
    only_doc = c.get("/api/knowledge/search", params={"q": "护城河要宽", "doc_path": "resources/营销.md"}).json()
    assert [a["id"] for a in only_doc["items"]] == [doc["id"]]
    only_kind = c.get("/api/knowledge/search", params={"q": "护城河要宽", "kind": "thought"}).json()
    assert [a["id"] for a in only_kind["items"]] == [doc["id"]]
    # an edit re-embeds: a thought reworded away from the subject is no longer found by meaning
    t = _rec(c, kind="thought", book_id=bid, page=5, quote="", text="护城河要很宽")
    assert (t["id"], "meaning") in [(a["id"], a["match"]) for a in c.get("/api/knowledge/search", params={"q": "护城河要宽"}).json()["items"]]
    c.patch(f"/api/annotations/{t['id']}", json={"text": "今天的天气很好"})
    assert t["id"] not in [a["id"] for a in c.get("/api/knowledge/search", params={"q": "护城河要宽"}).json()["items"]]
    c.post(f"/api/annotations/{t['id']}/delete")
    # a deleted record is not found by meaning either, and its vector goes
    c.post(f"/api/annotations/{close['id']}/delete")
    r2 = c.get("/api/knowledge/search", params={"q": "护城河要宽"}).json()
    assert close["id"] not in [a["id"] for a in r2["items"]]
    assert not api.con.execute("SELECT 1 FROM vectors WHERE kind='annotation' AND owner_id=?", (close["id"],)).fetchone()
    # filter options
    s = c.get("/api/knowledge/sources").json()
    assert s["total"] == 3 and s["kinds"] == {"highlight": 2, "thought": 1}
    assert {(x["book_id"], x["doc_path"]) for x in s["sources"]} == {(bid, None), (None, "resources/营销.md")}
    assert s["tags"] == [{"tag": "投资", "n": 1}]


def test_search_without_the_model_still_finds_words(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    _rec(c, book_id=bid, quote="能力圈", page=2)
    from lengine import embed

    class Broken:
        def passages(self, texts):
            raise RuntimeError("no model")

        def query(self, text):
            raise RuntimeError("no model")
    embed.set_embedder(Broken())
    r = c.get("/api/knowledge/search", params={"q": "能力圈"}).json()
    assert r["semantic"] is False and [a["quote"] for a in r["items"]] == ["能力圈"]


def test_archive_groups_by_chapter_and_links_other_sources(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    ch = api.con.execute("SELECT id, title FROM chapters WHERE book_id=? ORDER BY ord", (bid,)).fetchone()
    a1 = _rec(c, book_id=bid, quote="护城河要宽", page=1, tags=["投资"])
    q = _rec(c, kind="question", book_id=bid, quote="能力圈", page=1, text="能力圈怎么划？", tags=["投资", "边界"])
    # many close records in the book itself must not crowd out the one in another source
    for i in range(10):
        _rec(c, book_id=bid, quote=f"护城河要宽{'啊' * (i + 1)}", page=1)
    other = _rec(c, kind="thought", doc_path="resources/营销.md", text="护城河要宽", quote="")
    _rec(c, kind="thought", doc_path="resources/营销.md", text="今天的天气很好", quote="")
    from lengine import records
    records.index(api.con)   # the app does the rest in a background thread (off in tests); a request embeds only a few
    ar = c.get("/api/archive", params={"book_id": bid}).json()
    assert ar["source"]["title"] == "n" and ar["stats"]["total"] == 12 and ar["stats"]["open_questions"] == 1
    assert ar["stats"]["kinds"] == {"highlight": 11, "question": 1}
    assert ar["tags"][0] == ["投资", 2]
    assert ar["chapters"][0]["title"] == ch["title"] and {a1["id"], q["id"]} <= set(ar["chapters"][0]["ids"])
    assert ar["semantic"] is True
    assert [r["id"] for r in ar["related"]] == [other["id"]] and ar["related"][0]["near"] in {r["id"] for r in ar["records"]}
    doc = c.get("/api/archive", params={"doc_path": "resources/营销.md"}).json()
    assert doc["source"]["title"] == "营销" and doc["stats"]["total"] == 2 and doc["reading"] is None
    assert c.get("/api/archive").status_code == 422
    assert c.get("/api/archive", params={"book_id": 999}).status_code == 404
    # the shelf card shows the counts
    lib = c.get("/api/library").json()
    book = next(b for b in (lib["books"] if isinstance(lib, dict) else lib) if b["id"] == bid)
    assert book["records"] == {"highlights": 11, "notes": 0, "questions": 1}
