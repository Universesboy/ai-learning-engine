"""原文阅读器: original file with Range, EPUB import (stdlib), 文字版 paragraphs, search, positions, preferences."""
import io
import sqlite3
import zipfile

import pytest

from lengine import db, epub, reader
from tests.fake_llm import FakeLLM
from tests.test_flow import wait_job
from tests.test_pipeline import PDF, _app

CONTAINER = """<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>"""
OPF = """<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>穷查理的思维模型</dc:title><dc:creator>测试作者</dc:creator>
<dc:language>zh</dc:language></metadata>
<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="cover" href="text/cover.xhtml" media-type="application/xhtml+xml"/>
<item id="c1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
<item id="c2" href="text/ch%202.xhtml" media-type="application/xhtml+xml"/>
<item id="notes" href="text/notes.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="cover"/><itemref idref="c1"/><itemref idref="c2"/><itemref idref="notes" linear="no"/></spine></package>"""
NAV = """<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body>
<nav epub:type="toc"><ol><li><a href="text/ch1.xhtml">第一章 逆向思考</a><ol><li><a href="text/ch1.xhtml#s2">反过来想</a></li></ol></li>
<li><a href="text/ch%202.xhtml">第二章 能力圈</a></li></ol></nav></body></html>"""


def xhtml(body: str) -> str:
    return f'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title><style>p{{}}</style></head><body>{body}</body></html>'


CH1 = xhtml("<h1>第一章 逆向思考</h1><p>反过来想，总是反过来想。</p><p id='s2'>如果我知道我会死在哪里，<em>我就永远不去那里</em>。</p>"
            "<ul><li>避免愚蠢</li><li>而不是追求聪明</li></ul><script>alert(1)</script>")
CH2 = xhtml("<h1>第二章 能力圈</h1><p>知道自己不知道什么。" + "能力圈的边界比大小更重要。" * 200 + "</p>")


def make_epub(path, encryption: str | None = None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", CONTAINER)
        if encryption:
            z.writestr("META-INF/encryption.xml", encryption)
        z.writestr("OEBPS/content.opf", OPF)
        z.writestr("OEBPS/nav.xhtml", NAV)
        z.writestr("OEBPS/text/cover.xhtml", xhtml("<img src='c.jpg' alt=''/>"))
        z.writestr("OEBPS/text/ch1.xhtml", CH1)
        z.writestr("OEBPS/text/ch 2.xhtml", CH2)
        z.writestr("OEBPS/text/notes.xhtml", xhtml("<p>注释</p>"))
    path.write_bytes(buf.getvalue())
    return path


def test_epub_is_read_with_its_own_toc_and_text_kept_verbatim(tmp_path):
    book = epub.read(make_epub(tmp_path / "b.epub"))
    assert book.title == "穷查理的思维模型" and book.author == "测试作者"
    assert book.spine == ["OEBPS/text/cover.xhtml", "OEBPS/text/ch1.xhtml", "OEBPS/text/ch 2.xhtml"]  # linear=no left out
    assert [(t.title, t.depth) for t in book.toc] == [("第一章 逆向思考", 0), ("反过来想", 1), ("第二章 能力圈", 0)]
    text = book.texts["OEBPS/text/ch1.xhtml"]
    assert "如果我知道我会死在哪里，我就永远不去那里。" in text and "alert" not in text and "- 避免愚蠢" in text
    pages, chapters, hrefs = epub.structure(book)
    assert [c.title for c in chapters] == ["第一章 逆向思考", "第二章 能力圈"]
    assert chapters[0].page_start == 1 and chapters[1].page_start == 2 and chapters[1].page_end == len(pages) > 2
    assert hrefs[0] == "OEBPS/text/ch1.xhtml" and set(hrefs[1:]) == {"OEBPS/text/ch 2.xhtml"}
    assert chapters[0].sections == [("反过来想", 1)]
    # every character of the chapter survives the cut into pages
    assert "".join(pages[1:]).replace("\n", "").count("能力圈的边界比大小更重要。") == 200


def test_drm_protected_epub_is_refused_with_a_reason(tmp_path):
    enc = ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
           '<enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></enc:EncryptedData></encryption>')
    with pytest.raises(epub.EpubError, match="DRM"):
        epub.read(make_epub(tmp_path / "drm.epub", enc))
    font_only = enc.replace("http://www.w3.org/2001/04/xmlenc#aes128-cbc", "http://www.idpf.org/2008/embedding")
    assert epub.read(make_epub(tmp_path / "fonts.epub", font_only)).title  # font obfuscation is not DRM
    (tmp_path / "bad.epub").write_bytes(b"not a zip")
    with pytest.raises(epub.EpubError, match="zip"):
        epub.read(tmp_path / "bad.epub")


def test_epub_upload_imports_chapters_and_opens_in_the_reader(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    data = make_epub(tmp_path / "src.epub").read_bytes()
    up = c.post("/api/books", files={"file": ("穷查理.epub", data, "application/epub+zip")}).json()
    j = wait_job(c, up["job_id"])
    assert j["status"] == "waiting", j
    m = c.get(f"/api/books/{up['book_id']}/reader").json()
    assert m["book"]["format"] == "epub" and m["views"] == ["original", "text"] and m["note"] is None
    assert m["book"]["author"] == "测试作者"  # from the EPUB's own metadata
    assert m["book"]["title"] == "穷查理的思维模型"  # the EPUB's own title, not the file name "穷查理"
    assert [t["title"] for t in m["toc"]] == ["第一章 逆向思考", "第二章 能力圈"]
    assert m["toc"][1]["locator"] == "OEBPS/text/ch 2.xhtml"
    f = c.get(m["file"]["url"])
    assert f.status_code == 200 and f.content == data and f.headers["content-type"] == "application/epub+zip"
    t = c.get(f"/api/books/{up['book_id']}/text?start=1&end=2").json()
    assert t["pages"][0]["locator"] == "OEBPS/text/ch1.xhtml" and t["pages"][0]["markdown"].startswith("# 第一章")
    hit = c.get(f"/api/books/{up['book_id']}/search", params={"q": "永远不去"}).json()
    assert hit["total"] == 1 and hit["hits"][0]["chapter"] == "第一章 逆向思考"
    assert c.get(f"/api/books/{up['book_id']}/cover").status_code == 404   # no page to render, and no crash


def test_pdf_file_is_served_with_range_and_text_view_and_search_work(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    with PDF.open("rb") as f:
        up = c.post("/api/books", files={"file": ("econ.pdf", f, "application/pdf")}).json()
    wait_job(c, up["job_id"])
    bid = up["book_id"]
    m = c.get(f"/api/books/{bid}/reader").json()
    assert m["book"]["format"] == "pdf" and m["views"] == ["original", "text"] and m["book"]["pages"] > 10
    part = c.get(m["file"]["url"], headers={"Range": "bytes=0-1023"})
    assert part.status_code == 206 and part.content.startswith(b"%PDF") and len(part.content) == 1024
    # never gzipped: pdf.js needs Content-Length (and no encoding) to fetch only the pages it shows
    whole = c.get(m["file"]["url"], headers={"Accept-Encoding": "gzip"})
    assert whole.headers.get("content-encoding", "identity") == "identity"
    assert int(whole.headers["content-length"]) == PDF.stat().st_size
    t = c.get(f"/api/books/{bid}/text?start=5&end=500").json()
    assert t["start"] == 5 and t["end"] == min(5 + reader.MAX_TEXT_PAGES - 1, 500)
    assert all(p["paragraphs"] for p in t["pages"])
    # search ignores line breaks and spacing, and reports chapter + excerpt
    page = t["pages"][0]
    phrase = page["paragraphs"][0][:12]
    hits = c.get(f"/api/books/{bid}/search", params={"q": phrase}).json()
    assert hits["total"] >= 1 and any(h["page"] == 5 for h in hits["hits"])
    assert c.get(f"/api/books/{bid}/search", params={"q": "zzzz不存在的词"}).json()["total"] == 0
    # the original file disappears: the reader falls back to the text view and says why
    (tmp_path / "books" / "econ.pdf").unlink()
    m = c.get(f"/api/books/{bid}/reader").json()
    assert m["views"] == ["text"] and "文字版" in m["note"] and m["file"]["url"] is None
    assert c.get(f"/api/books/{bid}/file").status_code == 404


def test_reflow_joins_printed_lines_without_changing_characters():
    page = "　　第一段的第一行文字很长很长很长很长\n继续第一段，结束。\n　　第二段开始了，这一行也很长很长\n第二段结束。\n\nEnglish line one\nline two."
    paras = reader._reflow(page)
    # the full-width indent marks a paragraph start; the view indents paragraphs with CSS instead
    assert paras == ["第一段的第一行文字很长很长很长很长继续第一段，结束。", "第二段开始了，这一行也很长很长第二段结束。",
                     "English line one line two."]
    assert "".join(paras).replace(" ", "") == page.replace("\n", "").replace(" ", "").replace("　", "")


def test_position_newest_wins_and_prefs_round_trip(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    up = c.post("/api/books", files={"file": ("n.md", "# 一\n\n正文".encode(), "text/markdown")}).json()
    wait_job(c, up["job_id"])
    bid = up["book_id"]
    assert c.get(f"/api/books/{bid}/position").json() is None
    a = c.put(f"/api/books/{bid}/position", json={"locator": {"page": 3}, "progression": 0.4,
                                                    "client_time": "2026-12-06T10:00:00Z", "device": "iPhone"}).json()
    assert a["locator"] == {"page": 3} and a["device"] == "iPhone" and a["finished_at"] is None
    # a tab left open on the PC saves an older position: the newer one stays and is returned
    old = c.put(f"/api/books/{bid}/position", json={"locator": {"page": 1}, "progression": 0.1,
                                                      "client_time": "2026-12-06T09:00:00Z", "device": "PC"}).json()
    assert old["stale"] is True and old["locator"] == {"page": 3}
    done = c.post(f"/api/books/{bid}/position", json={"locator": {"page": 9}, "progression": 1,
                                                        "client_time": "2026-12-06T11:00:00Z"}).json()
    assert done["finished_at"] and done["progression"] == 1
    # a look at the index stays finished; going back into the book is not "finished" any more
    near_end = c.put(f"/api/books/{bid}/position", json={"locator": {"page": 8}, "progression": 0.95,
                                                          "client_time": "2026-12-06T11:01:00Z"}).json()
    assert near_end["finished_at"] == done["finished_at"]
    back = c.put(f"/api/books/{bid}/position", json={"locator": {"page": 3}, "progression": 0.3,
                                                      "client_time": "2026-12-06T11:02:00Z"}).json()
    assert back["finished_at"] is None
    done = c.put(f"/api/books/{bid}/position", json={"locator": {"page": 9}, "progression": 1,
                                                       "client_time": "2026-12-06T11:03:00Z"}).json()
    assert c.put(f"/api/books/{bid}/position", json={"locator": {"x": "y" * 5000}}).status_code == 422
    lib = c.get("/api/library").json()
    assert next(b for b in lib if b["id"] == bid)["reading"]["progression"] == 1
    assert c.get("/api/reader/prefs").json()["prefs"] is None
    p = c.put("/api/reader/prefs", json={"prefs": {"theme": "sepia", "fontSize": 19}}).json()
    assert p["prefs"] == {"theme": "sepia", "fontSize": 19}
    assert c.get("/api/reader/prefs").json()["prefs"]["theme"] == "sepia"
    assert c.get("/api/books/999/reader").status_code == 404


def test_migration_10_sets_formats_from_file_names(tmp_path):
    path = tmp_path / "engine.db"
    con = sqlite3.connect(path)
    con.executescript(db.BASE_SCHEMA)
    con.commit()
    con.close()
    con = db.connect(path)  # runs every migration on a fresh database
    for i, src in enumerate(["/data/books/a.PDF", "/data/books/b.md", "/data/books/c.txt", "/data/books/d.epub", None], 1):
        con.execute("INSERT INTO books(id, title, source_path, format) VALUES (?,?,?,NULL)", (i, f"b{i}", src))
    con.execute("INSERT INTO books(id, title, source_type) VALUES (9, 'ep', 'podcast')")
    db._m10_reader(con)  # idempotent: adding columns twice is a no-op, NULL formats are filled
    got = dict(con.execute("SELECT id, format FROM books ORDER BY id").fetchall())
    assert got == {1: "pdf", 2: "md", 3: "txt", 4: "epub", 5: None, 9: None}
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION >= 10


def test_markdown_book_lists_its_headings_inside_chapters(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    md = "# 合集\n\n" + "\n\n".join(f"## 第{i}篇 判断\n\n" + "正文。" * 400 + "\n\n### 小节\n\n内容" for i in range(1, 4))
    up = c.post("/api/books", files={"file": ("合集.md", md.encode(), "text/markdown")}).json()
    assert wait_job(c, up["job_id"])["status"] == "waiting"
    m = c.get(f"/api/books/{up['book_id']}/reader").json()
    assert m["views"] == ["text"] and m["book"]["format"] == "md"
    titles = [(h["title"], h["depth"]) for h in m["outline"]]
    assert titles[:3] == [("第1篇 判断", 2), ("小节", 3), ("第2篇 判断", 2)] and len(titles) == 6
    assert all(h["chapter_id"] == m["toc"][0]["id"] for h in m["outline"])  # the chapter's own title is not repeated
    assert m["outline"][-1]["page"] >= m["outline"][0]["page"]


def test_epub_text_view_shows_the_books_characters_literally():
    page = "# 第一章 <代码>\n\n写 <div class=\"x\"> 和 2*3*4，_下划线_ 与 [链接](x)。\n\n- 列表项 *星*\n\n1. 不是编号列表\n- 3. 第三步"
    md = reader.epub_markdown(page)
    assert md.startswith("# 第一章 \\<代码\\>")  # the heading marker stays, the text in it is escaped
    assert "\\<div class=\"x\"\\>" in md and "2\\*3\\*4" in md and "\\_下划线\\_" in md
    assert "\n- 列表项 \\*星\\*" in md and "\n1\\. 不是编号列表" in md and "\n- 3\\. 第三步" in md
    # unescaping gives back exactly the page
    import re as _re
    assert _re.sub(r"\\(.)", r"\1", md) == page


def test_search_folds_any_space_and_case_the_same_way(tmp_path):
    con = db.connect(tmp_path / "e.db")
    con.execute("INSERT INTO books(id, title, source_type) VALUES (1, 't', 'book')")
    con.executemany("INSERT INTO pages(book_id, page, text) VALUES (1, ?, ?)",
                    [(1, "学\u3000习方法"), (2, "学\t习"), (3, "ÉMILE 与 İstanbul"), (4, "无关"), (5, "The MARKET\nopens")])
    con.commit()
    assert [h["page"] for h in reader.search(con, 1, "学习")["hits"]] == [1, 2]
    hit = reader.search(con, 1, "émile")["hits"]
    assert len(hit) == 1 and hit[0]["match"] == "ÉMILE"
    assert reader.search(con, 1, "İstanbul")["hits"][0]["match"] == "İstanbul"
    assert [h["match"] for h in reader.search(con, 1, "market opens")["hits"]] == ["MARKET\nopens"]


def test_collection_reads_as_text_and_epub_pages_know_their_document(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    up = c.post("/api/books", files={"file": ("src.epub", make_epub(tmp_path / "src.epub").read_bytes(),
                                              "application/epub+zip")}).json()
    wait_job(c, up["job_id"])
    m = c.get(f"/api/books/{up['book_id']}/reader").json()
    assert m["page_docs"][0] == [1, "OEBPS/text/ch1.xhtml"] and m["page_docs"][1][1] == "OEBPS/text/ch 2.xhtml"
    api.con.execute("UPDATE books SET kind='collection' WHERE id=?", (up["book_id"],))
    api.con.commit()
    m = c.get(f"/api/books/{up['book_id']}/reader").json()
    assert m["views"] == ["text"] and m["file"]["url"] is None and m["note"] is None


def test_epub_title_replaces_only_a_file_name_title(tmp_path, monkeypatch):
    from lengine import pipeline
    p = tmp_path / "books" / "charlie-1a2b3c4d.epub"
    assert pipeline.epub_title("穷查理的思维模型", "charlie", p) == "穷查理的思维模型"   # same-name upload: name-<sha8>
    assert pipeline.epub_title("穷查理的思维模型", "charlie-1a2b3c4d", p) == "穷查理的思维模型"
    assert pipeline.epub_title("穷查理的思维模型", "", p) == "穷查理的思维模型"
    assert pipeline.epub_title("穷查理的思维模型", "我自己起的名字", p) is None       # a typed title is kept
    assert pipeline.epub_title("Unknown", "charlie", p) is None                     # placeholder titles ignored
    assert pipeline.epub_title("  ", "charlie", p) is None
    assert pipeline.epub_title("A\n  Book", "charlie", p) == "A Book"
    # end to end: a title given at upload is kept
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    data = make_epub(tmp_path / "src.epub").read_bytes()
    up = c.post("/api/books", params={"title": "我自己起的名字"},
                files={"file": ("穷查理.epub", data, "application/epub+zip")}).json()
    wait_job(c, up["job_id"])
    assert c.get(f"/api/books/{up['book_id']}/reader").json()["book"]["title"] == "我自己起的名字"
