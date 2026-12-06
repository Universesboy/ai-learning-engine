"""原文阅读器: what the reading view needs from the server.

The original file is the source of truth for what the reader shows (PDF pages through pdf.js, EPUB through
foliate-js). The pages table (text extracted or OCR'd at import, kept as it was) backs the 文字版 view, search
and citations, and is never rewritten here: paragraphs are re-flowed for display only.

Reading positions follow the book to every device (reading_state). A save carries the time on the device it was
made; an older save (a tab left open on another device) never overwrites a newer one.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from .db import rows

FORMATS = ("pdf", "epub", "md", "txt")
MAX_TEXT_PAGES = 80
SEARCH_LIMIT = 300
PREFS_KEY = "reader_prefs"
MAX_PREFS_BYTES = 8000
_CJK = "　-〿㐀-鿿＀-￯"
_END = re.compile(rf"[。！？!?：:；;…”」』）)\]】.]$")


class ReaderError(ValueError):
    pass


def book_format(book: dict) -> str | None:
    fmt = book.get("format")
    if fmt:
        return fmt
    src = (book.get("source_path") or "").lower()
    for ext, f in ((".pdf", "pdf"), (".epub", "epub"), (".md", "md"), (".markdown", "md"), (".txt", "txt")):
        if src.endswith(ext):
            return f
    return None


def source_file(book: dict, data_dir: Path) -> Path | None:
    """The original file on this machine: its recorded path, or a file of the same name in data/books."""
    src = Path(book.get("source_path") or "")
    for cand in (src, data_dir / "books" / src.name):
        if cand.name and cand.is_file():
            return cand
    return None


def _book(con, book_id: int) -> dict:
    r = con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
    if not r:
        raise KeyError(book_id)
    return dict(r)


def meta(con: sqlite3.Connection, book_id: int, data_dir: Path) -> dict:
    """Everything the reading view needs to open a book: format, which views exist, the table of contents
    (chapters with their page ranges) and the saved position."""
    book = _book(con, book_id)
    fmt = book_format(book)
    if fmt is None:
        raise ReaderError("这一项不是书（播客和视频在「听看」里收听）")
    f = source_file(book, data_dir)
    stats = con.execute("SELECT count(*) n, sum(method='ocr') ocr, sum(length(text)) chars FROM pages WHERE book_id=?",
                        (book_id,)).fetchone()
    n_pages, ocr, chars = stats["n"] or 0, stats["ocr"] or 0, stats["chars"] or 0
    toc = rows(con.execute("SELECT id, ord, title, page_start, page_end, kind, part, locator FROM chapters "
                           "WHERE book_id=? ORDER BY ord", (book_id,)))
    # original view: PDF and EPUB need the file; Markdown/text is always shown as text
    views = []
    # a collection holds the pages of several imports, its file is only the first: text view only
    collection = (book.get("kind") or "book") == "collection"
    if fmt in ("pdf", "epub") and f and not collection:
        views.append("original")
    if n_pages:
        views.append("text")
    note = None
    if fmt in ("pdf", "epub") and not f and not collection:
        note = "原始文件不在云端，只能阅读识别出的文字版。重新上传同一个文件即可恢复原版。"
    elif fmt == "pdf" and n_pages and ocr / n_pages > 0.5 and not collection:
        note = "这本 PDF 是扫描版，原版页面上不能选字；划线和搜索请用文字版。"
    return {
        "book": {"id": book["id"], "title": book["title"], "author": book.get("author"), "format": fmt,
                 "kind": book.get("kind") or "book", "pages": n_pages, "chars": chars, "ocr_pages": ocr},
        "file": {"available": bool(f) and not collection, "url": f"/api/books/{book_id}/file" if f and not collection else None,
                 "size": f.stat().st_size if f and not collection else None},
        "views": views,
        "default_view": views[0] if views else None,
        "note": note,
        "toc": toc,
        "outline": outline(con, book_id, toc) if fmt in ("md", "epub") else [],
        "page_docs": page_docs(con, book_id) if fmt == "epub" else [],
        "position": get_position(con, book_id),
    }


def page_docs(con: sqlite3.Connection, book_id: int) -> list[list]:
    """[[first page, EPUB document], …]: which document of the EPUB each text page came from, as runs, so a
    page number (a citation, the 文字版 position) opens the right document in the original view."""
    out: list[list] = []
    for r in con.execute("SELECT page, locator FROM pages WHERE book_id=? ORDER BY page", (book_id,)):
        if r["locator"] and (not out or out[-1][1] != r["locator"]):
            out.append([r["page"], r["locator"]])
    return out


_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$", re.M)
MAX_OUTLINE = 2000


def outline(con: sqlite3.Connection, book_id: int, toc: list[dict]) -> list[dict]:
    """Headings inside the chapters of a Markdown/EPUB book (the chapter list alone is too coarse for a
    long chapter): every "#".."####" line of the page text, with its page and chapter. A chapter's own
    title is left out."""
    out: list[dict] = []
    titles = {c["id"]: c["title"].strip() for c in toc}
    for r in con.execute("SELECT page, text FROM pages WHERE book_id=? AND text LIKE '%#%' ORDER BY page",
                         (book_id,)):
        ch = next((c for c in toc if (c["page_start"] or 0) <= r["page"] <= (c["page_end"] or 0)), None)
        for m in _HEADING.finditer(r["text"] or ""):
            title = m.group(2).strip()
            if not title or (ch and title == titles.get(ch["id"])):
                continue
            out.append({"title": title[:200], "depth": len(m.group(1)), "page": r["page"],
                        "chapter_id": ch["id"] if ch else None})
            if len(out) >= MAX_OUTLINE:
                return out
    return out


def _reflow(text: str) -> list[str]:
    """Paragraphs of a PDF page's text, for display. PDF text comes as one line per printed line; lines are
    joined (CJK without a space) and a new paragraph starts after a blank line, after an indented line start
    (two spaces or a full-width space, the Chinese paragraph indent), or after a short line that ends a
    sentence. Characters are never changed, added or removed apart from those line breaks."""
    lines = [l.rstrip() for l in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    widths = sorted(len(l.strip()) for l in lines if l.strip())
    typical = widths[int(len(widths) * 0.7)] if widths else 0
    paras: list[str] = []
    cur = ""
    prev_full = True
    for raw in lines:
        line = raw.strip()
        if not line:
            if cur:
                paras.append(cur)
                cur = ""
            prev_full = True
            continue
        indented = bool(re.match(r"^(　|\s{2,})", raw))
        if cur and (indented or (not prev_full and _END.search(cur))):
            paras.append(cur)
            cur = ""
        if not cur:
            cur = line
        elif re.search(rf"[{_CJK}]$", cur) or re.match(rf"^[{_CJK}]", line) or cur.endswith("-"):
            cur += line
        else:
            cur += " " + line
        prev_full = typical == 0 or len(line) >= typical * 0.85
    if cur:
        paras.append(cur)
    return paras


def text(con: sqlite3.Connection, book_id: int, start: int, end: int) -> dict:
    """Pages start..end (at most MAX_TEXT_PAGES) for the 文字版 view. Markdown pages are returned as written
    (the browser renders the Markdown); PDF and EPUB pages as paragraphs."""
    book = _book(con, book_id)
    fmt = book_format(book)
    start = max(1, int(start))
    end = max(start, min(int(end), start + MAX_TEXT_PAGES - 1))
    out = []
    for r in con.execute("SELECT page, text, method, locator FROM pages WHERE book_id=? AND page BETWEEN ? AND ? "
                         "ORDER BY page", (book_id, start, end)):
        item = {"page": r["page"], "method": r["method"], "locator": r["locator"]}
        if r["method"] == "epub":
            item["markdown"] = epub_markdown(r["text"])
        elif fmt in ("md", "txt"):
            item["markdown" if fmt == "md" else "text"] = r["text"]
        else:
            item["paragraphs"] = _reflow(r["text"])
        out.append(item)
    return {"format": fmt, "start": start, "end": end, "pages": out}


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]<>()#+!|~&-])")


def epub_markdown(text: str) -> str:
    """An EPUB page as Markdown for the browser. The page is plain text in which the importer marked only
    headings ("# ") and list items ("- "); everything else is the book's own characters and must show as
    they are, so Markdown and HTML characters in it are escaped (a "<div>" or "2*3*4" in a book about code
    stays literally that)."""
    out = []
    for line in text.split("\n"):
        m = re.match(r"^(#{1,6} |- )(.*)$", line)
        lead, body = (m.group(1), m.group(2)) if m else ("", line)
        body = _MD_SPECIAL.sub(r"\\\1", body)
        body = re.sub(r"^(\s*\d+)([.)])", r"\1\\\2", body)  # "1. " in the book is not a numbered list
        out.append(lead + body)
    return "\n".join(out)


def _fold_char(ch: str) -> str:
    low = ch.lower()
    return low if len(low) == 1 else ch  # one character in, one out: keeps positions aligned


def _fold(s: str) -> str:
    return "".join(_fold_char(c) for c in s if not c.isspace())


def search(con: sqlite3.Connection, book_id: int, q: str, limit: int = SEARCH_LIMIT) -> dict:
    """Exact text search in the book, in reading order. Whitespace and line breaks are ignored on both sides
    (a phrase broken across lines in the PDF is still found); each hit carries its page, chapter and a short
    excerpt around it."""
    needle = _fold(q)
    if len(needle) < 1:
        return {"q": q, "hits": [], "total": 0, "truncated": False}
    chapters = rows(con.execute("SELECT id, title, page_start, page_end FROM chapters WHERE book_id=? ORDER BY ord", (book_id,)))
    def chapter_of(page):
        return next((c for c in chapters if c["page_start"] <= page <= c["page_end"]), None)
    hits, total = [], 0
    # a cheap SQL prefilter on one character of the needle, then an exact match that ignores whitespace and
    # case. The prefilter folds the way the match does: a character without case as it is, an ASCII letter
    # through SQLite's lower() (ASCII only); a query of only non-ASCII cased letters scans every page.
    probe = next((c for c in needle if c.lower() == c.upper()), None)
    where = " AND instr(text, ?) > 0" if probe else ""
    if not probe:
        probe = next((c for c in needle if c.isascii() and c.isalpha()), None)
        where = " AND instr(lower(text), ?) > 0" if probe else ""
    sql = "SELECT page, text, locator FROM pages WHERE book_id=?" + where + " ORDER BY page"
    for r in con.execute(sql, (book_id, probe) if probe else (book_id,)):
        raw = r["text"]
        # map positions in the folded text back to the raw text
        idx, folded = [], []
        for i, ch in enumerate(raw):
            if not ch.isspace():
                idx.append(i)
                folded.append(_fold_char(ch))
        flat = "".join(folded)
        pos = flat.find(needle)
        while pos != -1:
            total += 1
            if len(hits) < limit:
                a, b = idx[pos], idx[pos + len(needle) - 1] + 1
                ch = chapter_of(r["page"])
                hits.append({"page": r["page"], "locator": r["locator"], "chapter_id": ch and ch["id"],
                             "chapter": ch and ch["title"], "match": raw[a:b],
                             "before": re.sub(r"\s+", " ", raw[max(0, a - 40):a]).lstrip(),
                             "after": re.sub(r"\s+", " ", raw[b:b + 40]).rstrip()})
            pos = flat.find(needle, pos + len(needle))
    return {"q": q, "hits": hits, "total": total, "truncated": total > len(hits)}


def get_position(con, book_id: int) -> dict | None:
    r = con.execute("SELECT * FROM reading_state WHERE book_id=?", (book_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["locator"] = json.loads(d["locator"] or "{}")
    return d


def save_position(con, book_id: int, locator: dict, progression: float, client_time: str | None = None,
                  device: str | None = None, chapter_id: int | None = None) -> dict:
    """Keeps the newest position. client_time (ISO 8601 from the device) decides when two devices race; a save
    without one counts as now. Returns what is stored, so a stale client learns the newer position."""
    _book(con, book_id)
    if not isinstance(locator, dict):
        raise ReaderError("位置格式不对")
    blob = json.dumps(locator, ensure_ascii=False)
    if len(blob) > 4000:
        raise ReaderError("位置信息太长")
    progression = min(1.0, max(0.0, float(progression or 0)))
    old = get_position(con, book_id)
    if old and client_time and old.get("client_time") and client_time < old["client_time"]:
        return {**old, "stale": True}
    done = progression >= 0.995
    con.execute(
        "INSERT INTO reading_state(book_id, locator, progression, chapter_id, device, client_time, updated_at, finished_at) "
        "VALUES (?,?,?,?,?,?,datetime('now'), CASE WHEN ? THEN datetime('now') END) ON CONFLICT(book_id) DO UPDATE SET "
        "locator=excluded.locator, progression=excluded.progression, chapter_id=excluded.chapter_id, device=excluded.device, "
        "client_time=excluded.client_time, updated_at=excluded.updated_at, "
        # finished stays set while the reader is near the end (a look at the index or notes), and is cleared
        # when they go back into the book (a reread, or a jump to the end and back)
        "finished_at=CASE WHEN excluded.progression >= 0.995 THEN coalesce(reading_state.finished_at, excluded.finished_at) "
        "WHEN excluded.progression >= 0.9 THEN reading_state.finished_at END",
        (book_id, blob, progression, chapter_id, (device or "")[:40] or None, client_time, 1 if done else 0))
    con.commit()
    return get_position(con, book_id)


def get_prefs(con) -> dict:
    r = con.execute("SELECT value, updated_at FROM learner_profile WHERE key=?", (PREFS_KEY,)).fetchone()
    return {"prefs": json.loads(r["value"]) if r else None, "updated_at": r["updated_at"] if r else None}


def save_prefs(con, prefs: dict) -> dict:
    if not isinstance(prefs, dict):
        raise ReaderError("设置格式不对")
    blob = json.dumps(prefs, ensure_ascii=False)
    if len(blob) > MAX_PREFS_BYTES:
        raise ReaderError("设置内容太长")
    con.execute("INSERT INTO learner_profile(key, value, updated_at) VALUES (?,?,datetime('now')) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at", (PREFS_KEY, blob))
    con.commit()
    return get_prefs(con)


def shelf_state(con) -> dict[int, dict]:
    """Reading position per book for the bookshelf (继续阅读)."""
    return {r["book_id"]: {"progression": r["progression"], "updated_at": r["updated_at"], "finished_at": r["finished_at"]}
            for r in con.execute("SELECT book_id, progression, updated_at, finished_at FROM reading_state")}
