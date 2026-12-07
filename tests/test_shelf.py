"""Bookshelf: categories (model suggests, learner decides) and collections (X article batches in one book)."""
from lengine import db, shelf
from tests.fake_llm import FakeLLM
from tests.test_flow import wait_job
from tests.test_pipeline import _app


def batch(n: int, first: int) -> bytes:
    arts = "\n\n".join(f"# Article {first + i}\n\n第{first + i}篇文章的正文，讲 agent 和 verification。" for i in range(n))
    return f"# 导读：X 文章研读（{n} 篇）\n\n这一批的导读。\n\n{arts}".encode()


def upload(c, name: str, body: bytes, **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    up = c.post(f"/api/books?{q}", files={"file": (name, body, "text/markdown")}).json()
    return up, wait_job(c, up["job_id"])


def test_merge_x_batches_into_one_collection_and_append_later_uploads(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, _ = upload(c, "X文章研读-2026-12.md", batch(3, 1))
    b, _ = upload(c, "X文章研读-2026-12b.md", batch(2, 4))
    other, _ = upload(c, "陶瑞学.md", "# 第1讲\n\n别的书。".encode())
    before = shelf.counts(api.con)
    hit = list(api.con.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH '\"第5篇\"'"))[0][0]

    hl = c.post("/api/annotations", json={"kind": "comment", "anchor": {"quote": {"exact": "第5篇"}, "href": "c1.xhtml", "cfi": "epubcfi(/6/2!)", "page": 2}, "quote": "第5篇",
                                          "book_id": b["book_id"], "page": 2, "text": "批注"}).json()
    dry = c.post("/api/books/merge", json={"target_id": a["book_id"], "source_ids": [b["book_id"]]}).json()
    assert dry["dry_run"] and dry["after"][str(a["book_id"])]["chapters"] == 7
    assert shelf.counts(api.con) == before  # a dry run changes nothing

    r = c.post("/api/books/merge", json={"target_id": a["book_id"], "source_ids": [b["book_id"]], "dry_run": False,
                                        "title": "X 文章研读", "prefix": "X文章研读"}).json()
    assert r["backup"] and list((tmp_path / "artifacts" / "backups").glob("engine-before-merge-*.db"))
    after = shelf.counts(api.con)
    assert after[a["book_id"]]["chapters"] == 7 and b["book_id"] not in after
    # highlights and notes follow the pages to their new numbers
    moved = c.get(f"/api/books/{a['book_id']}/annotations").json()
    assert [(m["id"], m["page"], m["note"]["body"]) for m in moved] == [(hl["id"], 2 + r["merged"][0]["page_offset"], "批注")]
    assert moved[0]["anchor"] == {"quote": {"exact": "第5篇"}}   # pointers into the old file are dropped
    assert after[a["book_id"]]["chunks"] == before[a["book_id"]]["chunks"] + before[b["book_id"]]["chunks"]
    assert after[other["book_id"]] == before[other["book_id"]]  # other books untouched
    assert after["fts"] == before["fts"]
    assert list(api.con.execute("SELECT count(*) FROM chunks_fts f JOIN chunks c ON c.id=f.rowid "
                                "WHERE chunks_fts MATCH '\"第5篇\"' AND c.book_id=?", (a["book_id"],)))[0][0] == hit
    detail = c.get(f"/api/books/{a['book_id']}").json()
    chs = detail["chapters"]
    assert detail["book"]["title"] == "X 文章研读" and detail["book"]["kind"] == "collection"
    assert [ch["title"] for ch in chs][4:6] == ["导读：X 文章研读（2 篇）", "Article 4"]
    assert [ch["kind"] for ch in chs if ch["title"].startswith("导读")] == ["front", "front"]
    assert all(ch["map_status"] == "not_planned" for ch in chs if ch["kind"] == "front")
    pages = [(ch["page_start"], ch["page_end"]) for ch in chs]
    assert all(p[1] < q[0] for p, q in zip(pages, pages[1:]))  # no overlapping page ranges after renumbering
    assert {ch["part"] for ch in chs} == {"X文章研读-2026-12", "X文章研读-2026-12b"}

    # a later batch goes into the collection by its name, no new book
    n_books = len(c.get("/api/library").json())
    up, j = upload(c, "X文章研读-2026-12c-DanKoe.md", batch(2, 6))
    assert up["append_to"] == a["book_id"] and j["status"] == "waiting" and j["book_id"] == a["book_id"]
    assert len(c.get("/api/library").json()) == n_books
    chs = c.get(f"/api/books/{a['book_id']}").json()["chapters"]
    assert len(chs) == 10 and chs[-1]["title"] == "Article 7"
    # opting out keeps it on its own
    up, _ = upload(c, "X文章研读-单独.md", batch(1, 9), append_to=0)
    assert up["append_to"] is None and len(c.get("/api/library").json()) == n_books + 1
    # a collection can't be rebuilt from one of its files
    assert c.post(f"/api/books/{a['book_id']}/reprocess").status_code == 409


def test_merge_refuses_books_with_a_knowledge_map(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, _ = upload(c, "a.md", batch(1, 1))
    b, _ = upload(c, "b.md", batch(1, 2))
    api.con.execute("INSERT INTO concepts(book_id, chapter_id, key, name, kind, form) VALUES (?,?,?,?,?,?)",
                    (b["book_id"], None, "k", "概念", "concept", "definition"))
    api.con.commit()
    r = c.post("/api/books/merge", json={"target_id": a["book_id"], "source_ids": [b["book_id"]], "dry_run": False})
    assert r.status_code == 409 and "知识图谱" in r.json()["detail"]
    assert len(c.get("/api/library").json()) == 2


def test_category_is_suggested_on_import_and_only_applied_when_accepted(tmp_path, monkeypatch):
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    up, _ = upload(c, "econ-notes.md", "# 需求\n\n价格与需求量。".encode())
    book = next(b for b in c.get("/api/library").json() if b["id"] == up["book_id"])
    assert book["category"] is None and book["category_suggestion"]["category"] == "经济"
    assert llm.calls.count("category") == 1 and "knowledge" not in llm.calls
    assert c.patch(f"/api/books/{up['book_id']}", json={"category": "随便写"}).status_code == 422
    lib = c.patch(f"/api/books/{up['book_id']}", json={"category": "经济"}).json()
    assert next(b for b in lib if b["id"] == up["book_id"])["category"] == "经济"
    assert c.patch(f"/api/books/{up['book_id']}", json={"category": ""}).status_code == 200  # cleared
    assert c.get("/api/categories").json()["categories"][0] == "投资"
    # backfill only asks for books that have neither a category nor a suggestion
    assert c.post("/api/library/category-suggestions").json()["suggestions"] == []
    assert len(c.post("/api/library/category-suggestions?redo=true").json()["suggestions"]) == 1


def test_migration_6_adds_shelf_columns():
    con = db.connect(":memory:")
    cols = {r[1] for r in con.execute("PRAGMA table_info(books)")}
    assert {"kind", "collection_prefix", "category_suggestion"} <= cols and db.SCHEMA_VERSION >= 6
    con.execute("INSERT INTO books(title) VALUES ('b')")
    assert con.execute("SELECT kind FROM books").fetchone()[0] == "book"


def test_merge_guards(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, _ = upload(c, "a.md", "# 前言：为什么写\n\n序。\n\n# 第一章\n\n正文。".encode())
    b, _ = upload(c, "b.md", batch(1, 2))
    assert c.post("/api/books/merge", json={"target_id": a["book_id"], "source_ids": [b["book_id"]], "prefix": "  ",
                                            "dry_run": False}).status_code == 422
    c.post("/api/books/merge", json={"target_id": a["book_id"], "source_ids": [b["book_id"]], "dry_run": False})
    chs = c.get(f"/api/books/{a['book_id']}").json()["chapters"]
    assert chs[0]["kind"] == "body" and chs[0]["map_status"] == "pending"  # the target's own preface is left alone
    assert [ch["map_status"] for ch in chs if ch["title"].startswith("导读")] == ["not_planned"]
    # merged without a prefix it is still a collection: it can't be rebuilt from its first file
    assert c.post(f"/api/books/{a['book_id']}/reprocess").status_code == 409
    # uploading a merged file again is recognised as a duplicate of the collection
    again = c.post("/api/books", files={"file": ("b-again.md", batch(1, 2), "text/markdown")}).json()
    assert again["duplicate"] and again["book_id"] == a["book_id"]


def test_old_free_text_category_counts_as_unsorted_and_does_not_block_edits(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, _ = upload(c, "a.md", "# 第一章\n\n正文。".encode())
    api.con.execute("UPDATE books SET category='行为经济学', category_suggestion=NULL WHERE id=?", (a["book_id"],))
    api.con.commit()
    assert c.patch(f"/api/books/{a['book_id']}", json={"title": "新书名"}).status_code == 200
    assert [s["book_id"] for s in c.post("/api/library/category-suggestions").json()["suggestions"]] == [a["book_id"]]


def test_merge_into_nothing_and_deleted_collections(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, _ = upload(c, "a.md", "# 前言\n\n序。\n\n# 第一章\n\n正文。".encode())
    c.post("/api/books/merge", json={"target_id": a["book_id"], "source_ids": [], "title": "改名", "dry_run": False})
    book = c.get(f"/api/books/{a['book_id']}").json()["book"]
    assert book["title"] == "改名" and book["kind"] == "book"  # nothing merged: still an ordinary book
    b, _ = upload(c, "b.md", batch(1, 2))
    c.post("/api/books/merge", json={"target_id": a["book_id"], "source_ids": [b["book_id"]], "prefix": "合集",
                                     "dry_run": False})
    chs = c.get(f"/api/books/{a['book_id']}").json()["chapters"]
    assert chs[0]["kind"] == "body"  # a book's own 前言 is never demoted, even with a prefix
    assert c.post("/api/books", files={"file": ("again.md", batch(1, 2), "text/markdown")}).json()["job_id"] is None
    c.delete(f"/api/books/{a['book_id']}")
    assert not list((tmp_path / "books").glob("b*.md"))  # the merged file went with the collection
    up, _ = upload(c, "again.md", batch(1, 2))
    assert not up["duplicate"]  # the collection is gone, so the file can be imported again
