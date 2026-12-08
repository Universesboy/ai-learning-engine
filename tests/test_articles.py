"""文章: one record per article, imports (pasted, Markdown, a Notion export) and the list with its search."""
import io
import zipfile

from lengine import articles
from tests.fake_llm import FakeLLM
from tests.test_pipeline import _app

PAGE = """# {title}

作者: {author}
原文链接: {url}
类型: AI 工程, 产品
收录日期: December 6, 2026
我已阅读: {read}
分析文档: https://example.com/doc
核心结论: 结论一句话。

**原文：** 这是分析稿的第一段，{word}很重要。

## 一句话结论

先定义什么算完成，再让它拿出证据。
"""
CSV = ("﻿标题,作者,分析文档,原文链接,类型,分析视角,发布日期,收录日期,核心结论,行动建议,原文核对,阅读状态,我已阅读,到期日\n"
       '假文章甲,Addy（假）,,https://x.com/Fake/status/1,"AI 工程, 产品",质量工程,"January 16, 2026","December 6, 2026",结论甲,"1) 做这个；2) 做那个",已读原文,未读,No,\n'
       "假文章乙,Dan（假）,,,学习方法,,2026/12/01,2026-12-02,结论乙,,第三方转述,在读,Yes,\n"
       "只有属性的假文章,,,https://example.com/c,,,,,,,,待分析,No,\n")


def _export(nested: bool = False) -> bytes:
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("文章库 0123/假文章甲 " + "a" * 32 + ".md", PAGE.format(title="假文章甲", author="Addy（假）", url="https://x.com/Fake/status/1", read="No", word="验证"))
        z.writestr("文章库 0123/假文章乙 " + "b" * 32 + ".md", PAGE.format(title="假文章乙", author="Dan（假）", url="", read="Yes", word="复盘"))
        z.writestr("文章库 0123.csv", CSV.encode("utf-8"))
        z.writestr("文章库 0123_all.csv", CSV.encode("utf-8"))
        z.writestr("文章库 0123/图.png", b"\x89PNG")
    if not nested:
        return inner.getvalue()
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("Export-1234-Part-1.zip", inner.getvalue())
    return outer.getvalue()


def test_values_are_read_the_way_notion_writes_them():
    assert [articles._date(x) for x in ("December 6, 2026", "2026/12/06", "2026年12月6日", "2026-12-06T10:00:00", "Dec 6, 2026 → Dec 9, 2026",
                                        "December 6, 2026 3:04 PM", "明天", "2026-13-40", "")] == ["2026-12-06"] * 6 + [None] * 3
    a = articles.clean({"标题": " 题 ", "类型": "AI 工程, 产品，AI 工程", "阅读状态": "已实践", "我已阅读": "Yes", "原文链接": "x.com/a",
                        "原文核对": "乱写", "证伪清单得分": "9", "没见过的列": 1})
    assert (a["title"], a["kinds"], a["status"], a["url"], a["source_check"], a["score"]) == ("题", ["AI 工程", "产品"], "practiced", None, None, 9.0)
    assert articles.clean({"title": "t", "我已阅读": "Yes"})["status"] == "read" and "没见过的列" not in a


def test_a_notion_export_is_previewed_then_imported_once(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    up = lambda dry, data=None: c.post(f"/api/articles/import?dry_run={'true' if dry else 'false'}",
                                       files={"file": ("export.zip", data or _export(), "application/zip")})
    pre = up(True).json()
    assert (pre["total"], pre["new"], pre["exists"], pre["dry_run"]) == (3, 3, 0, True)
    assert "没有正文，只会记下标题和属性" in pre["items"][2]["notes"] and "没有原文链接" in pre["items"][1]["notes"]
    assert c.get("/api/articles").json()["facets"]["total"] == 0           # a preview writes nothing
    done = up(False).json()
    assert done["new"] == 3 and all(i.get("book_id") for i in done["items"])
    again = up(False, _export(nested=True)).json()                         # the same export, wrapped the other way
    assert (again["new"], again["exists"]) == (0, 3)
    lst = c.get("/api/articles").json()
    assert lst["facets"]["total"] == 3 and lst["facets"]["kinds"] == ["AI 工程", "产品", "学习方法"]
    by = {a["title"]: a for a in lst["items"]}
    a, b = by["假文章甲"], by["假文章乙"]
    assert (a["author"], a["url"], a["published_on"], a["collected_on"], a["source_check"], a["status"]) == \
        ("Addy（假）", "https://x.com/Fake/status/1", "2026-01-16", "2026-12-06", "已读原文", "unread")
    assert a["actions"] == "1) 做这个；2) 做那个" and a["lenses"] == ["质量工程"] and a["origin"] == "notion"
    assert (b["status"], b["url"], b["collected_on"]) == ("read", None, "2026-12-02") and by["只有属性的假文章"]["status"] == "pending"
    assert [x["title"] for x in lst["items"]][0] == "假文章甲"              # unread before read
    # the text is the page without its property block, readable in the reader and found by the search
    pages = "".join(r[0] for r in api.con.execute("SELECT text FROM pages WHERE book_id=? ORDER BY page", (a["id"],)))
    assert "这是分析稿的第一段" in pages and "原文链接:" not in pages and "分析文档" not in pages and "一句话结论" in pages
    assert api.con.execute("SELECT source_type, format, status FROM books WHERE id=?", (a["id"],)).fetchone()[:] == ("article", "md", "ready")
    hit = c.get("/api/articles", params={"q": "复盘很重要"}).json()["items"]
    assert [x["title"] for x in hit] == ["假文章乙"] and "复盘很重要" in hit[0]["match"]
    assert [x["title"] for x in c.get("/api/articles", params={"q": "addy"}).json()["items"]] == ["假文章甲"]
    assert [x["title"] for x in c.get("/api/articles", params={"kind": "学习方法"}).json()["items"]] == ["假文章乙"]
    assert [x["title"] for x in c.get("/api/articles", params={"status": "pending"}).json()["items"]] == ["只有属性的假文章"]
    assert c.get("/api/library").json() == []                              # articles are not on the bookshelf
    # the same link in another case, or the same title, is the same article
    same = c.post("/api/articles", json={"title": "换了标题", "url": "https://X.com/fake/status/1/", "text": "别的"}).json()
    assert same["id"] == a["id"] and not same["created"]
    assert c.post("/api/articles", json={"title": "假文章乙", "text": "x"}).json()["id"] == b["id"]


def test_filing_reading_status_and_my_own_articles(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    new = c.post("/api/articles", json={"title": "我贴的假文章", "text": "## 小节\n\n正文一段。", "kinds": ["投资"]}).json()
    assert new["created"] and new["status"] == "unread" and new["kinds"] == ["投资"]
    assert c.post("/api/articles", json={"title": " ", "text": "x"}).status_code == 422
    assert c.post("/api/articles", json={"title": "坏链接", "url": "javascript:alert(1)"}).status_code == 422
    r = c.patch(f"/api/articles/{new['id']}", json={"status": "read", "kinds": ["投资", "产品"], "due_on": "2027/01/31", "outcome": "待观察"}).json()
    assert (r["status"], r["kinds"], r["due_on"], r["outcome"]) == ("read", ["投资", "产品"], "2027-01-31", "待观察") and r["read_at"]
    assert c.patch(f"/api/articles/{new['id']}", json={"status": "unread"}).json()["read_at"] is None
    for bad in ({"status": "done"}, {"due_on": "下周"}, {"title": "改名"}, {"outcome": "也许"}):
        assert c.patch(f"/api/articles/{new['id']}", json=bad).status_code == 422
    assert c.patch("/api/articles/999", json={"status": "read"}).status_code == 404
    # an import fills what is empty and never touches what I set
    md = "# 我贴的假文章\n\n作者: 某人\n阅读状态: 已实践\n类型: 学习方法\n\n导入的正文".encode()
    c.post("/api/articles/import?dry_run=false", files={"file": ("我贴的假文章.md", md, "text/markdown")})
    now = c.get(f"/api/articles/{new['id']}").json()
    assert (now["status"], now["kinds"]) == ("unread", ["投资", "产品"])
    assert "正文一段" in "".join(r[0] for r in api.con.execute("SELECT text FROM pages WHERE book_id=?", (new["id"],)))
    # an article made by a reading review is listed too, and can be filed
    rv = c.post("/api/growth/reviews", json={"title": "复盘里的假文章", "text": "内容"}).json()
    assert {a["title"] for a in c.get("/api/articles").json()["items"]} == {"我贴的假文章", "复盘里的假文章"}
    assert c.patch(f"/api/articles/{rv['book_id']}", json={"status": "reading"}).json()["status"] == "reading"
    # off the list and back; nothing is removed
    assert c.post(f"/api/articles/{new['id']}/delete", json={"on": True}).json()["deleted_at"]
    assert [a["title"] for a in c.get("/api/articles").json()["items"]] == ["复盘里的假文章"]
    assert [a["title"] for a in c.get("/api/articles", params={"deleted": True}).json()["items"]] == ["我贴的假文章"]
    assert api.con.execute("SELECT count(*) FROM books WHERE id=?", (new["id"],)).fetchone()[0] == 1
    c.post(f"/api/articles/{new['id']}/delete", json={"on": False})
    assert c.get("/api/articles").json()["facets"]["total"] == 2


def test_files_that_are_not_an_export_are_refused(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    up = lambda name, data: c.post("/api/articles/import", files={"file": (name, data, "application/octet-stream")})
    assert up("x.zip", b"not a zip").status_code == 422 and up("x.pdf", b"%PDF").status_code == 422
    assert up("x.json", b"{").status_code == 422 and up("x.json", b'{"articles": [1]}').status_code == 422
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("a.png", b"x")
    assert up("x.zip", empty.getvalue()).status_code == 422
    ok = up("x.json", '[{"title": "JSON 假文章", "text": "正文", "url": "https://example.com/j"}]'.encode()).json()
    assert (ok["new"], ok["dry_run"]) == (1, True)
    two = up("x.json", '[{"title": "重复"}, {"title": "重复"}, {"text": "没标题"}]'.encode()).json()
    assert (two["new"], two["duplicate"], two["invalid"]) == (1, 1, 1)


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def test_two_pages_with_one_title_stay_two_articles(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    data = _zip({"库/假周报 " + "c" * 32 + ".md": "# 假周报\n\n第一篇的正文，讲定价。",
                 "库/假周报 " + "d" * 32 + ".md": "# 假周报\n\n第二篇的正文，讲留存。"})
    up = lambda dry: c.post(f"/api/articles/import?dry_run={'true' if dry else 'false'}", files={"file": ("e.zip", data, "application/zip")}).json()
    assert up(True)["new"] == 2
    done = up(False)
    assert (done["new"], done["exists"]) == (2, 0) and len({r["book_id"] for r in done["items"]}) == 2
    assert up(True)["new"] == 0                                             # and importing again adds nothing
    assert len(c.get("/api/articles?q=留存").json()["items"]) == 1


def test_search_finds_an_article_however_many_books_share_the_word(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a = c.post("/api/articles", json={"title": "假文章", "text": "这里提到 keystone 一次。"}).json()
    api.con.execute("INSERT INTO books(id, title) VALUES (900, '假书')")
    for i in range(450):                                                    # a book whose chunks all rank above it
        cur = api.con.execute("INSERT INTO chunks(book_id, page, ord, text) VALUES (900, 1, ?, ?)", (i, "keystone keystone keystone"))
        api.con.execute("INSERT INTO chunks_fts(rowid, text) VALUES (?, ?)", (cur.lastrowid, "keystone keystone keystone"))
    api.con.commit()
    assert [x["id"] for x in c.get("/api/articles?q=keystone").json()["items"]] == [a["id"]]


def test_an_article_is_never_hard_deleted(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a = c.post("/api/articles", json={"title": "假文章", "text": "正文还在。" * 20}).json()
    chunks = lambda: api.con.execute("SELECT count(*) FROM chunks WHERE book_id=?", (a["id"],)).fetchone()[0]
    before = chunks()
    assert before and c.delete(f"/api/books/{a['id']}?force=true").status_code == 409
    assert chunks() == before and c.get(f"/api/articles/{a['id']}").status_code == 200
    assert c.patch(f"/api/articles/{a['id']}", json={"status": ["read"]}).status_code == 422
    # taken off the list: adding it again says so instead of pretending it is there
    c.post(f"/api/articles/{a['id']}/delete", json={"on": True})
    again = c.post("/api/articles", json={"title": "假文章", "text": "x"}).json()
    assert not again["created"] and again["deleted_at"]
    # it is counted, shown on the removed list, and can be put back
    assert c.get("/api/articles").json()["facets"] | {"kinds": 0, "authors": 0, "status": 0} == {"kinds": 0, "authors": 0, "status": 0, "total": 0, "removed": 1, "due": 0}
    assert [x["id"] for x in c.get("/api/articles?deleted=true").json()["items"]] == [a["id"]]
    c.post(f"/api/articles/{a['id']}/delete", json={"on": False})
    f = c.get("/api/articles").json()["facets"]
    assert (f["total"], f["removed"]) == (1, 0)


def test_nested_archives_share_one_size_allowance(monkeypatch):
    monkeypatch.setattr(articles, "MAX_ZIP_BYTES", 5000)
    inner = _zip({"a.md": "# 假\n\n" + "字" * 1000})                         # about 3 KB each
    import pytest
    with pytest.raises(articles.ArticleError):
        articles.parse_notion_export(_zip({f"p{i}.zip": inner for i in range(5)}))


def test_a_link_that_is_a_book_or_an_episode_is_not_filed_as_an_article(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    api.con.execute("INSERT INTO books(id, title, source_type, external_url) VALUES (900, '假播客', 'podcast', 'https://pod.example/e1')")
    api.con.commit()
    assert c.post("/api/articles", json={"title": "假", "url": "https://pod.example/e1"}).status_code == 422
    pre = c.post("/api/articles/import?dry_run=false", files={"file": ("a.json", '[{"title": "假", "url": "https://pod.example/e1"}]', "application/json")}).json()
    assert pre["invalid"] == 1 and pre["new"] == 0
    assert api.con.execute("SELECT count(*) FROM article_meta").fetchone()[0] == 0


def test_a_next_step_becomes_a_task_only_once(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    assert [i["text"] for i in articles.action_items("1) 做这个；2) 做那个，版本 3.5 不拆")] == ["做这个", "做那个，版本 3.5 不拆"]
    assert [i["text"] for i in articles.action_items("第一行\n第二行")] == ["第一行", "第二行"] and articles.action_items(None) == []
    a = c.post("/api/articles", json={"title": "假文章", "text": "正文"}).json()
    a = c.patch(f"/api/articles/{a['id']}", json={"actions": "1) 假行动甲；2) 假行动乙"}).json()
    keys = [i["key"] for i in a["action_items"]]
    assert len(keys) == 2 and all(i["task"] is None for i in a["action_items"])
    p = c.post("/api/growth/projects", json={"name": "假项目"}).json()
    made = c.post(f"/api/articles/{a['id']}/tasks", json={"key": keys[0], "project_id": p["id"]}).json()
    task = made["action_items"][0]["task"]
    assert task["project"] == "假项目" and task["status"] == "todo" and made["action_items"][1]["task"] is None
    again = c.post(f"/api/articles/{a['id']}/tasks", json={"key": keys[0], "project_id": p["id"]}).json()
    assert again["action_items"][0]["task"]["id"] == task["id"]
    tasks = c.get(f"/api/growth/projects/{p['id']}").json()["tasks"]
    assert [(t["title"], t["source_ref"]) for t in tasks] == [("假行动甲", f"article:{a['id']}:{keys[0]}")]
    # the task and the article are tied, and the list carries the task too
    assert api.con.execute("SELECT count(*) FROM links WHERE a_kind='book' AND a_id=? AND b_kind='task' AND b_id=? AND deleted_at IS NULL",
                           (a["id"], task["id"])).fetchone()[0] == 1
    assert c.get("/api/articles").json()["items"][0]["action_items"][0]["task"]["id"] == task["id"]
    # a step that is no longer there, or a project that is not, is refused and nothing is made
    assert c.post(f"/api/articles/{a['id']}/tasks", json={"key": "nope", "project_id": p["id"]}).status_code == 422
    assert c.post(f"/api/articles/{a['id']}/tasks", json={"key": keys[1], "project_id": 999}).status_code == 422
    assert len(c.get(f"/api/growth/projects/{p['id']}").json()["tasks"]) == 1
    # the project goes to the recycle bin: the step is free again, and the same task comes back in the project picked now
    assert [i["text"] for i in articles.action_items("预算 10) 元，另外 20) 元")] == ["预算 10) 元，另外 20) 元"]
    assert [i["text"] for i in articles.action_items("步骤：1) 甲；2) 乙")] == ["甲", "乙"]
    api.con.execute("UPDATE growth_projects SET deleted_at=datetime('now') WHERE id=?", (p["id"],))
    api.con.commit()
    assert c.get(f"/api/articles/{a['id']}").json()["action_items"][0]["task"] is None
    p2 = c.post("/api/growth/projects", json={"name": "假项目二"}).json()
    back = c.post(f"/api/articles/{a['id']}/tasks", json={"key": keys[0], "project_id": p2["id"]}).json()["action_items"][0]["task"]
    assert (back["id"], back["project"]) == (task["id"], "假项目二")
    assert [t["id"] for t in c.get(f"/api/growth/projects/{p2['id']}").json()["tasks"]] == [task["id"]]


def test_a_prediction_is_due_until_it_has_a_verdict(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a = c.post("/api/articles", json={"title": "假预测", "text": "正文"}).json()
    later = c.post("/api/articles", json={"title": "假预测二", "text": "正文"}).json()
    c.patch(f"/api/articles/{a['id']}", json={"due_on": "2026-12-08", "falsify": "假条件", "outcome": "待观察"})
    c.patch(f"/api/articles/{later['id']}", json={"due_on": "2027-01-02"})
    due = lambda day: [x["id"] for x in c.get(f"/api/articles/due?today={day}").json()["items"]]
    assert due("2026-12-07") == [] and due("2026-12-08") == [a["id"]] and due("2027-01-02") == [a["id"], later["id"]]
    assert c.get("/api/articles?today=2026-12-08").json()["facets"]["due"] == 1
    c.patch(f"/api/articles/{a['id']}", json={"outcome": "证伪"})
    assert due("2026-12-08") == [] and c.get("/api/articles?today=2026-12-08").json()["facets"]["due"] == 0
    c.post(f"/api/articles/{later['id']}/delete", json={"on": True})           # off the list: no reminder
    assert due("2027-01-02") == []
