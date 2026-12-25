"""全站搜索: names first, then the places in the texts. No model is called."""
from lengine import annotations, db, media, notes, records, search
from tests.fake_llm import FakeLLM
from tests.test_media import entry, short_pages, vtt  # noqa: F401  (short_pages is a fixture)
from tests.test_pipeline import _app


def _book(con, title, author=None, **kw):
    cols = {"title": title, "author": author, **kw}
    return con.execute(f"INSERT INTO books({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", list(cols.values())).lastrowid


def _chunk(con, book_id, page, text):
    cid = con.execute("INSERT INTO chunks(book_id, page, ord, text) VALUES (?,?,0,?)", (book_id, page, text)).lastrowid
    con.execute("INSERT INTO chunks_fts(rowid, text) VALUES (?,?)", (cid, text))


def test_names_puts_the_closest_name_first_and_reads_traditional():
    con = db.connect(":memory:")
    far = _book(con, "投资者的安全边际：格雷厄姆谈安全边际")
    exact = _book(con, "安全边际", "塞斯·卡拉曼")
    _book(con, "100%_确定", None)
    con.execute("INSERT INTO concepts(book_id, key, name, kind, form) VALUES (?,?,?,?,?)", (exact, "k", "安全边际", "concept", "text"))
    r = search.names(con, "安全邊際")
    assert [b["id"] for b in r["books"]["items"]] == [exact, far]
    assert r["concepts"]["items"][0]["book_title"] == "安全边际"
    assert [b["id"] for b in search.names(con, "卡拉曼 边际")["books"]["items"]] == [exact]   # words may be in author and title
    assert search.names(con, "%")["books"]["total"] == 1                                       # not a wildcard
    assert all(v == {"items": [], "total": 0} for v in search.names(con, "   ").values())


def test_names_finds_episodes_and_own_words_once(short_pages):  # noqa: F811
    con = db.connect(":memory:")
    ep = media.import_episode(con, entry(title="鲁社长谈关税"), media.parse_vtt(vtt()))["book_id"]
    book = _book(con, "基业长青")
    notes.create(con, "关税其实是谈判筹码", book_id=ep, t_start=12.0)
    annotations.create(con, kind="comment", anchor={}, quote="胆大包天的目标", book_id=book, text="这和关税谈判一样", page=3)
    r = search.names(con, "关税")
    assert r["episodes"]["items"][0]["id"] == ep
    assert [n["body"] for n in r["notes"]["items"]] == ["关税其实是谈判筹码"]        # the comment's note is not listed again
    assert r["records"]["items"][0]["text"] == "这和关税谈判一样" and r["records"]["total"] == 1
    assert search.names(con, "關稅")["notes"]["q"] == "关税"          # what the list's own search can find
    notes.create(con, "投資筆記")
    assert search.names(con, "投資")["notes"]["q"] == "投資"


def test_text_finds_the_place_in_subtitles_books_and_articles(short_pages):  # noqa: F811
    con = db.connect(":memory:")
    ep = media.import_episode(con, entry(), media.parse_vtt(vtt()))["book_id"]
    book = _book(con, "经济学")
    for p in range(1, 5):
        _chunk(con, book, p, f"第{p}页。市场会走向\n均衡，Price System 也是。" + "其他内容" * 60)
    r = search.text(con, "均衡")                       # two characters: not in the 3-letter index
    assert {m["book_id"] for m in r["moments"]} == {ep} and r["moments"][0]["t_start"] is not None
    assert len(r["passages"]) == search.PER_SOURCE     # one long book does not fill the list
    assert r["passages"][0]["hit"] == "均衡" and "均衡" in r["passages"][0]["snippet"]
    _chunk(con, book, 9, "这一页的最后两个字是边际")
    assert search.text(con, "边际")["passages"][0]["page"] == 9      # only at the end of a passage: not in the index
    assert search.text(con, "均衡 市场会")["passages"] and not search.text(con, "均衡 没有的")["passages"]
    _chunk(con, book, 10, "税率是20%左右")
    _chunk(con, _book(con, "较新的书"), 1, "在2008年和2020年发生的事情")
    assert [p["page"] for p in search.text(con, "20%")["passages"]] == [10]       # not every 20
    hit = search.text(con, "price system")["passages"][0]
    assert hit["hit"].lower() == "price" and hit["page"] in (1, 2, 3, 4)
    assert search.text(con, "我們所做的事情")["moments"]   # typed in traditional, stored simplified
    assert search.text(con, "衡") == search.text(con, "") == search.text(con, "！？") == {"moments": [], "passages": []}


def test_removed_articles_are_not_found():
    con = db.connect(":memory:")
    a = _book(con, "复利思维", source_type="article")
    con.execute("INSERT INTO article_meta(book_id) VALUES (?)", (a,))
    _chunk(con, a, 1, "复利思维讲的是时间")
    assert search.names(con, "复利")["articles"]["total"] == 1 and search.text(con, "复利思维")["passages"]
    con.execute("INSERT INTO concepts(book_id, key, name, kind, form) VALUES (?,'k','复利','concept','text')", (a,))
    assert search.names(con, "复利")["concepts"]["total"] == 1
    con.execute("UPDATE article_meta SET deleted_at=datetime('now') WHERE book_id=?", (a,))
    gone = search.names(con, "复利")
    assert gone["articles"]["total"] == gone["concepts"]["total"] == 0 and not search.text(con, "复利思维")["passages"]


def test_routes_answer_and_records_can_be_searched_by_words_alone(tmp_path, monkeypatch):
    _, client = _app(tmp_path, monkeypatch, FakeLLM())

    def no_model(*_):
        raise AssertionError("the model must not load")
    monkeypatch.setattr(records, "_semantic", no_model)
    assert client.get("/api/search?q=书").json()["books"]["total"] == 0
    assert client.get("/api/search/text?q=边际").json() == {"moments": [], "passages": []}
    r = client.get("/api/knowledge/search?q=边际&semantic=false")
    assert r.status_code == 200 and r.json()["semantic"] is False
