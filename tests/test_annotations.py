"""划线与阅读记录: saved once per client_id, the learner's words versioned, never hard-deleted, exportable."""
import json

import pytest

from lengine import annotations, db
from tests.fake_llm import FakeLLM
from tests.test_flow import wait_job
from tests.test_pipeline import _app

ANCHOR = {"view": "text", "page": 2, "quote": {"exact": "能力圈", "prefix": "知道", "suffix": "的边界"},
          "position": {"start": 10, "end": 13}}


def _book(c):
    up = c.post("/api/books", files={"file": ("n.md", "# 一\n\n知道能力圈的边界比大小更重要。".encode(), "text/markdown")}).json()
    wait_job(c, up["job_id"])
    return up["book_id"]


def test_highlight_comment_and_retry_is_saved_once(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    body = {"kind": "highlight", "anchor": ANCHOR, "quote": "能力圈", "book_id": bid, "color": "green",
            "page": 2, "client_id": "dev1-0001"}
    a = c.post("/api/annotations", json=body).json()
    again = c.post("/api/annotations", json=body).json()   # the same save retried after a dropped connection
    # a device that queued it can ask what became of it
    assert [x["id"] for x in c.get("/api/annotations", params={"client_id": "dev1-0001"}).json()] == [a["id"]]
    assert c.get("/api/annotations", params={"client_id": "nope"}).json() == []
    assert again["id"] == a["id"] and a["color"] == "green" and a["anchor"] == ANCHOR and a["source_title"] == "n"
    assert len(c.get(f"/api/books/{bid}/annotations").json()) == 1
    # a comment on it: the learner's words go to a versioned note
    e = c.patch(f"/api/annotations/{a['id']}", json={"text": "这是巴菲特的核心", "tags": ["投资", "投资", " 边界 "]}).json()
    assert e["note"]["body"] == "这是巴菲特的核心" and e["tags"] == ["投资", "边界"]
    e2 = c.patch(f"/api/annotations/{a['id']}", json={"text": "这是巴菲特和芒格的核心", "base_version": e["version"]}).json()
    assert e2["note"]["version"] == 2 and e2["quote"] == "能力圈"   # the selected text itself never changes
    # another device edited in between: no silent overwrite
    stale = c.patch(f"/api/annotations/{a['id']}", json={"color": "pink", "base_version": e["version"]})
    assert stale.status_code == 409
    hist = api.con.execute("SELECT body FROM note_versions WHERE note_id=? ORDER BY version", (e2["note_id"],)).fetchall()
    assert [h["body"] for h in hist] == ["这是巴菲特的核心", "这是巴菲特和芒格的核心"]


def test_validation_delete_restore_search_and_export(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    bad = [{"kind": "x", "anchor": {}, "quote": "a", "book_id": bid},
           {"kind": "highlight", "anchor": {}, "quote": "  ", "book_id": bid},
           {"kind": "thought", "anchor": {}, "quote": "", "book_id": bid, "text": ""},
           {"kind": "highlight", "anchor": {}, "quote": "a", "book_id": bid, "color": "red"},
           {"kind": "highlight", "anchor": {}, "quote": "a"},
           {"kind": "highlight", "anchor": {}, "quote": "a", "doc_path": "../etc/x.md"},
           {"kind": "highlight", "anchor": {"x": "y" * 7000}, "quote": "a", "book_id": bid}]
    for b in bad:
        assert c.post("/api/annotations", json=b).status_code == 422, b
    q = c.post("/api/annotations", json={"kind": "question", "anchor": ANCHOR, "quote": "能力圈", "book_id": bid,
                                         "text": "能力圈怎么划定？"}).json()
    t = c.post("/api/annotations", json={"kind": "thought", "anchor": {}, "quote": "", "doc_path": "resources/营销.md",
                                         "text": "早期客户要亲手拉", "tags": ["创业"]}).json()
    assert t["source_title"] == "营销"
    assert [a["id"] for a in c.get("/api/annotations", params={"open_questions": True}).json()] == [q["id"]]
    c.patch(f"/api/annotations/{q['id']}", json={"resolved": True})
    assert c.get("/api/annotations", params={"open_questions": True}).json() == []
    assert [a["id"] for a in c.get("/api/annotations", params={"q": "亲手"}).json()] == [t["id"]]
    assert [a["id"] for a in c.get("/api/annotations", params={"tag": "创业"}).json()] == [t["id"]]
    assert [a["id"] for a in c.get("/api/annotations", params={"doc_path": "resources/营销.md"}).json()] == [t["id"]]
    c.post(f"/api/annotations/{t['id']}/delete")
    assert c.get("/api/annotations", params={"q": "亲手"}).json() == []
    with pytest.raises(Exception):
        api.con.execute("DELETE FROM annotations WHERE id=?", (t["id"],))
    api.con.rollback()
    c.post(f"/api/annotations/{t['id']}/restore")
    one = c.get("/api/annotations/export.md", params={"doc_path": "resources/营销.md"}).text
    assert "早期客户要亲手拉" in one and "能力圈" not in one
    md = c.get("/api/annotations/export.md").text
    assert "## n" in md and "> 能力圈" in md and "能力圈怎么划定？" in md and "#创业" in md and "早期客户要亲手拉" in md
    js = c.get("/api/annotations/export.json").json()
    assert {a["id"] for a in js} == {q["id"], t["id"]}
    assert annotations.counts(api.con)[bid] == {"highlights": 0, "notes": 0, "questions": 0}


def test_migration_11_tables(tmp_path):
    con = db.connect(tmp_path / "e.db")
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"annotations", "links", "ai_outputs"} <= names
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION >= 11


def test_delete_takes_the_words_along_and_book_delete_warns(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    a = c.post("/api/annotations", json={"kind": "comment", "anchor": ANCHOR, "quote": "能力圈", "book_id": bid,
                                         "text": "批注原话"}).json()
    note_live = lambda: api.con.execute("SELECT deleted_at FROM notes WHERE id=?", (a["note_id"],)).fetchone()["deleted_at"] is None
    c.post(f"/api/annotations/{a['id']}/delete")
    assert not note_live()                     # gone from 我的想法 too
    c.post(f"/api/annotations/{a['id']}/restore")
    assert note_live()
    # emptied first, then deleted and restored: the emptied words stay emptied
    c.patch(f"/api/annotations/{a['id']}", json={"text": ""})
    c.post(f"/api/annotations/{a['id']}/delete"); c.post(f"/api/annotations/{a['id']}/restore")
    assert not note_live()
    # too long: a readable 422, not a 500
    assert c.patch(f"/api/annotations/{a['id']}", json={"text": "字" * 30000}).status_code == 422
    # deleting the book asks first
    r = c.delete(f"/api/books/{bid}")
    assert r.status_code == 409 and "学习记录" in r.json()["detail"]
    assert c.delete(f"/api/books/{bid}", params={"force": True}).status_code == 200
    assert c.get("/api/annotations").json() == []            # not left behind without a book


def test_export_has_every_record(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    api.con.executemany("INSERT INTO annotations(book_id, source_title, kind, color, anchor, quote, tags) "
                        "VALUES (?, 'n', 'highlight', 'yellow', '{}', ?, '[]')", [(bid, f"q{i}") for i in range(1203)])
    api.con.commit()
    assert len(c.get("/api/annotations/export.json").json()) == 1203
    assert c.get("/api/annotations/export.md").text.count("> q") == 1203
    assert len(c.get("/api/annotations").json()) == 200
