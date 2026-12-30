"""Books: adding one, its processing jobs, editing, merging, covers, and the original-text reader."""
from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import annotations, dashboard, faststart, ingest, knowledge, maintenance, pipeline, reader, shelf, transcribe, xvideo
from .. import api as core

router = APIRouter()


class Confirm(BaseModel):
    chapter_ids: list[int] | None = None


class BookEdit(BaseModel):
    title: str | None = None
    author: str | None = None
    category: str | None = None


@router.post("/api/books")
async def upload(file: UploadFile, title: str | None = None, domain: str = "general", license: str | None = None,
                 author: str | None = None, category: str | None = None, auto_map: bool = False,
                 append_to: int | None = None):
    """Saves the file and returns at once; validation, extraction and structure run as a background job.
    append_to: the collection to add the chapters to. Left out, a file whose name (or title) starts with a
    collection's prefix goes to that collection; 0 keeps it as a book of its own."""
    if append_to is None:
        append_to = shelf.collection_for(core.con, title or file.filename or "")
    elif append_to and not core.con.execute("SELECT 1 FROM books WHERE id=? AND kind='collection'", (append_to,)).fetchone():
        raise HTTPException(404, "合集不存在")
    if category and category not in shelf.CATEGORIES:
        raise HTTPException(422, f"分类只能是：{'、'.join(shelf.CATEGORIES)}")
    name = Path((file.filename or "").replace("\\", "/")).name
    if not name.strip(". "):  # "", ".", "..": would land on (or replace) the books folder itself
        raise HTTPException(422, "文件名无效")
    dest = core.DATA / "books" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    # One temp file per upload: two uploads of the same name at once must not write into each other.
    tmp = dest.with_name(f".{name}.{uuid.uuid4().hex[:12]}.part")
    h = hashlib.sha256()
    try:
        with tmp.open("wb") as f:
            while chunk := await file.read(1 << 20):
                h.update(chunk)
                f.write(chunk)
    except BaseException:  # upload cut off: leave no half file behind
        tmp.unlink(missing_ok=True)
        raise
    sha = h.hexdigest()
    dup = core.con.execute("SELECT id FROM books WHERE file_sha256=?", (sha,)).fetchone()
    merged = None if dup else core.con.execute("SELECT m.book_id id FROM merged_files m JOIN books b ON b.id=m.book_id "
                                          "WHERE m.file_sha256=?", (sha,)).fetchone()
    if merged:  # already part of a collection; its import job is long gone
        tmp.unlink(missing_ok=True)
        return {"book_id": merged["id"], "job_id": None, "duplicate": True}
    if dup:  # same file already imported: don't process (or pay for) it twice
        tmp.unlink(missing_ok=True)
        job = core.con.execute("SELECT id FROM jobs WHERE book_id=? ORDER BY id DESC LIMIT 1", (dup["id"],)).fetchone()
        return {"book_id": dup["id"], "job_id": job["id"] if job else None, "duplicate": True}
    if dest.exists():  # a different file with the same name: keep both
        dest = dest.with_name(f"{dest.stem}-{sha[:8]}{dest.suffix}")
    tmp.replace(dest)
    book_id = core.con.execute(
        "INSERT INTO books(title, source_path, domain, license, file_sha256, author, category, status, format) VALUES (?,?,?,?,?,?,?,?,?)",
        (title or dest.stem, str(dest), domain, license, sha, author, category, "processing",
         reader.book_format({"source_path": str(dest)}))).lastrowid
    core.con.commit()
    core.runner.start()
    job_id = core.runner.create_job(book_id, {"auto_map": auto_map, **({"append_to": append_to} if append_to else {})})
    return {"book_id": book_id, "job_id": job_id, "duplicate": False, "append_to": append_to or None}


def _job_or_404(job_id: int) -> dict:
    if not core.con.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
        raise HTTPException(404, "job not found")
    return pipeline.job_view(core.con, job_id)


@router.get("/api/jobs")
def jobs(active: bool = True):
    """Latest job of each book; with active=1 only those still needing attention (running, waiting, failed)."""
    ids = [r[0] for r in core.con.execute("SELECT max(id) FROM jobs GROUP BY book_id")]
    out = [pipeline.job_view(core.con, i) for i in ids]
    if active:
        out = [x for x in out if x["status"] in ("queued", "running", "waiting", "failed")]
    return out


@router.get("/api/busy")
def busy():
    """Whether background work is still running. The Cloudflare host asks before letting the container sleep,
    because sleeping wipes the disk and would cut a book's processing short."""
    job = core.con.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone()
    return {"busy": bool(job) or maintenance._state["running"] or transcribe.busy() or faststart.busy() or xvideo.busy()}


@router.get("/api/jobs/{job_id}")
def job(job_id: int):
    return _job_or_404(job_id)


@router.get("/api/books/{book_id}/job")
def book_job(book_id: int):
    r = core.con.execute("SELECT id FROM jobs WHERE book_id=? ORDER BY id DESC LIMIT 1", (book_id,)).fetchone()
    return pipeline.job_view(core.con, r["id"]) if r else None


@router.get("/api/books/{book_id}/estimate")
def estimate(book_id: int, chapter_ids: str | None = None):
    ids = [int(x) for x in chapter_ids.split(",") if x] if chapter_ids else None
    return pipeline.estimate_map_cost(core.con, book_id, ids)


@router.get("/api/books/{book_id}/translate/estimate")
def translate_estimate(book_id: int):
    """Cost of a Chinese-English bilingual edition of this book (nothing is called yet)."""
    from .. import translate
    if not core.con.execute("SELECT 1 FROM books WHERE id=?", (book_id,)).fetchone():
        raise HTTPException(404, "book not found")
    return translate.estimate(core.con, book_id)


@router.post("/api/books/{book_id}/translate")
def translate_book(book_id: int):
    """Starts the bilingual edition: a new book whose job translates, then imports it like an uploaded file."""
    core.runner.start()
    try:
        new_id, job_id = core.runner.create_translate_job(book_id, core.DATA / "books")
    except LookupError:
        raise HTTPException(404, "book not found")
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"book_id": new_id, "job_id": job_id}


@router.post("/api/jobs/{job_id}/confirm")
def confirm(job_id: int, body: Confirm | None = None):
    _job_or_404(job_id)
    core.runner.start()
    core.runner.confirm_map(job_id, body.chapter_ids if body else None)
    return pipeline.job_view(core.con, job_id)


@router.post("/api/books/{book_id}/reprocess")
def reprocess(book_id: int, reocr: bool = False, force: bool = False):
    """Re-import from the PDF with the current rules; the old structure and maps are replaced."""
    core._book_or_404(book_id)
    if core.con.execute("SELECT 1 FROM books WHERE id=? AND kind='collection'", (book_id,)).fetchone():
        raise HTTPException(409, "合集由多次导入拼成，不能从单个文件重新处理")
    src = _pdf_path(book_id)
    if not src:
        raise HTTPException(409, "这台电脑上找不到这本书的 PDF 文件，请把它放回 data/books 或重新上传")
    core.con.execute("UPDATE books SET source_path=? WHERE id=?", (str(src), book_id))
    core.con.commit()
    core.runner.start()
    try:
        job_id = core.runner.reprocess(book_id, reocr=reocr, force=force)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"book_id": book_id, "job_id": job_id}


@router.delete("/api/books/{book_id}")
def delete_book(book_id: int, force: bool = False):
    core._book_or_404(book_id)
    if core.con.execute("SELECT 1 FROM article_meta m JOIN books b ON b.id=m.book_id WHERE m.book_id=? AND b.source_type='article'", (book_id,)).fetchone():
        # an article's record is never hard-deleted (its filing row forbids it): it is taken off the list instead
        raise HTTPException(409, "这是文章库里的一篇文章，不能在这里删除：请在「文章」里把它移出列表")
    if core.con.execute("SELECT 1 FROM jobs WHERE book_id=? AND status IN ('queued','running')", (book_id,)).fetchone():
        raise HTTPException(409, "这本书正在处理中，等处理停下后再删除")
    if pipeline.translating_from(core.con, book_id):
        raise HTTPException(409, "这本书的双语版还在生成（或等待重试），完成或删除那本双语书后再删除")
    # learning history and the learner's highlights/notes (a reprocess keeps those, a delete would orphan them)
    n = pipeline.learning_history(core.con, book_id) + len(annotations.for_source(core.con, book_id=book_id))
    # 个人成长 阅读复盘 keep their own title and notes when the source goes (the link to it becomes empty)
    n += core.con.execute("SELECT count(*) FROM reading_reviews WHERE book_id=? AND deleted_at IS NULL", (book_id,)).fetchone()[0]
    if n and not force:
        raise HTTPException(409, f"这本书已有 {n} 条学习记录，删除后无法恢复")
    src = _pdf_path(book_id)
    merged_srcs = [Path(r["source_path"]) for r in core.con.execute(
        "SELECT source_path FROM merged_files WHERE book_id=? AND source_path IS NOT NULL", (book_id,))]
    records = [a["id"] for a in annotations.for_source(core.con, book_id=book_id)]
    pipeline.clear_book(core.con, book_id, keep_pages=False)
    core.con.execute("DELETE FROM job_stages WHERE job_id IN (SELECT id FROM jobs WHERE book_id=?)", (book_id,))
    core.con.execute("DELETE FROM jobs WHERE book_id=?", (book_id,))
    core.con.execute("DELETE FROM listening WHERE book_id=?", (book_id,))   # what was heard of an episode; its sentence stays in 想法
    core.con.execute("DELETE FROM books WHERE id=?", (book_id,))
    core.con.execute("UPDATE links SET deleted_at=coalesce(deleted_at, datetime('now')) "
                "WHERE (a_kind='book' AND a_id=?) OR (b_kind='book' AND b_id=?)", (book_id, book_id))
    core.con.execute("DELETE FROM merged_files WHERE book_id=?", (book_id,))
    core.con.execute("DELETE FROM media_cues WHERE book_id=?", (book_id,))   # episodes: subtitles and listening position
    core.con.execute("DELETE FROM playback WHERE book_id=?", (book_id,))
    # its highlights and notes go to the bin with it (soft: never hard-deleted), in the same commit as the book
    for rid in records:
        annotations.set_deleted(core.con, rid, True, commit=False)
        core.con.execute("UPDATE links SET deleted_at=coalesce(deleted_at, datetime('now')) "
                    "WHERE (a_kind='annotation' AND a_id=?) OR (b_kind='annotation' AND b_id=?)", (rid, rid))
    core.con.commit()
    for f in ([src] if src else []) + merged_srcs:  # a collection also owns the files merged into it
        if (core.DATA / "books").resolve() in f.resolve().parents:  # only the app's own copy
            f.unlink(missing_ok=True)
    (core.DATA / "covers" / f"{book_id}.jpg").unlink(missing_ok=True)
    return dashboard.library(core.con)


@router.post("/api/jobs/{job_id}/retry")
def retry(job_id: int):
    _job_or_404(job_id)
    core.runner.start()
    core.runner.retry(job_id)
    return pipeline.job_view(core.con, job_id)


@router.get("/api/books/{book_id}")
def book(book_id: int):
    core._book_or_404(book_id)
    o = dashboard.book_detail(core.con, book_id)
    o["path"] = [{"id": c["id"], "name": c["name"], "chapter_id": c["chapter_id"]}
                 for c in knowledge.learning_path(core.con, book_id)]
    # older clients
    o["weak"] = [c for c in o["concepts"] if c["status"] in dashboard.STATUS_WEAK]
    from .. import review
    o["due"] = review.due_cards(core.con, book_id)
    return o


@router.patch("/api/books/{book_id}")
def edit_book(book_id: int, body: BookEdit):
    core._book_or_404(book_id)
    if body.category is not None:
        try:
            shelf.set_category(core.con, book_id, body.category)
        except ValueError as e:
            raise HTTPException(422, str(e))
    for field in ("title", "author"):
        value = getattr(body, field)
        if value is not None:
            core.con.execute(f"UPDATE books SET {field}=?, updated_at=datetime('now') WHERE id=?", (value.strip() or None, book_id))
    core.con.commit()
    return dashboard.library(core.con)


class Merge(BaseModel):
    target_id: int
    source_ids: list[int]
    title: str | None = None
    prefix: str | None = None   # later uploads starting with this go into the target
    dry_run: bool = True


@router.get("/api/categories")
def categories():
    return {"categories": shelf.CATEGORIES, "hints": shelf.CATEGORY_HINTS}


@router.post("/api/books/{book_id}/category/suggest")
def suggest_category(book_id: int):
    core._book_or_404(book_id)
    return shelf.suggest_category(core.con, core.llm(), book_id)


@router.post("/api/library/category-suggestions")
def suggest_categories(redo: bool = False):
    """Suggestions for every book without a category (one Haiku call each, ~$0.001); nothing is applied."""
    cond, params = shelf.unsorted_sql()
    sql = (f"SELECT id FROM books WHERE {cond} AND coalesce(source_type,'book')='book'"  # episodes are not shelved
           + ("" if redo else " AND category_suggestion IS NULL"))
    out = []
    for r in core.con.execute(sql, params).fetchall():
        try:
            out.append({"book_id": r["id"], **shelf.suggest_category(core.con, core.llm(), r["id"])})
        except HTTPException:
            raise
        except Exception as e:
            out.append({"book_id": r["id"], "error": str(e)[:200]})
    return {"suggestions": out, "library": dashboard.library(core.con)}


@router.post("/api/books/merge")
def merge_books(body: Merge):
    """Merges books into one collection. dry_run (default) reports what would move and changes nothing;
    a real run first copies the whole database to artifacts/backups."""
    core._book_or_404(body.target_id)
    if body.prefix is not None and not body.prefix.strip():
        raise HTTPException(422, "合集前缀不能为空")
    before = shelf.counts(core.con)
    done = False
    try:
        if body.dry_run:
            report = shelf.merge_books(core.con, body.target_id, body.source_ids, commit=False, own_overview=bool(body.prefix))
            after = shelf.counts(core.con)
            core.con.rollback()
            return {"dry_run": True, **report, "before": before, "after": after}
        dest = shelf.backup(core.con, core.DATA, "before-merge")
        report = shelf.merge_books(core.con, body.target_id, body.source_ids, commit=False, own_overview=bool(body.prefix))
        if report["merged"] or body.prefix:
            shelf.make_collection(core.con, body.target_id, body.prefix, body.title)
        elif body.title and body.title.strip():
            core.con.execute("UPDATE books SET title=?, updated_at=datetime('now') WHERE id=?", (body.title.strip(), body.target_id))
        core.con.commit()
        done = True
    except ValueError as e:
        raise HTTPException(409, str(e))
    finally:
        if not done:  # a dry run, a refusal or any error: nothing stays pending on this thread's connection
            core.con.rollback()
    return {"dry_run": False, **report, "backup": dest.name, "before": before, "after": shelf.counts(core.con),
            "library": dashboard.library(core.con)}


def _pdf_path(book_id: int) -> Path | None:
    """The book's PDF on this computer: its recorded path, or a file of the same name in data/books."""
    r = core.con.execute("SELECT source_path FROM books WHERE id=?", (book_id,)).fetchone()
    src = Path((r and r["source_path"]) or "")
    for cand in (src, core.DATA / "books" / src.name):
        if cand.name and cand.exists():
            return cand
    return None


@router.get("/api/books/{book_id}/cover")
def cover(book_id: int):
    """The book's real first page, rendered once and cached. 404 when the PDF is not on this machine."""
    r = core.con.execute("SELECT source_path, cover_path FROM books WHERE id=?", (book_id,)).fetchone()
    if not r:
        raise HTTPException(404)
    cached = core.DATA / "covers" / f"{book_id}.jpg"
    if cached.exists():
        return FileResponse(cached, headers={"Cache-Control": "max-age=86400"})
    src = _pdf_path(book_id)
    if not src or src.suffix.lower() != ".pdf":  # Markdown/text/EPUB have no first page to render
        raise HTTPException(404, "PDF not available on this computer")
    import pypdfium2 as pdfium
    cached.parent.mkdir(parents=True, exist_ok=True)
    with ingest.PDFIUM_LOCK:  # pdfium must not run on two threads at once (the import job may be extracting)
        pdf = pdfium.PdfDocument(str(src))
        page = pdf[0]
        img = page.render(scale=360 / page.get_width()).to_pil().convert("RGB")
        page.close()
        pdf.close()
    img.save(cached, quality=82)
    core.con.execute("UPDATE books SET cover_path=? WHERE id=?", (str(cached), book_id))
    core.con.commit()
    return FileResponse(cached, headers={"Cache-Control": "max-age=86400"})


# ---- 原文阅读器 -------------------------------------------------------------------------------------
class Position(BaseModel):
    locator: dict
    progression: float = 0
    chapter_id: int | None = None
    client_time: str | None = None
    device: str | None = None


class ReaderPrefs(BaseModel):
    prefs: dict


_FILE_TYPES = {"pdf": "application/pdf", "epub": "application/epub+zip", "md": "text/markdown; charset=utf-8",
               "txt": "text/plain; charset=utf-8"}


def _reader_book(book_id: int) -> dict:
    r = core.con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
    if not r:
        raise HTTPException(404, "没有这本书")
    return dict(r)


@router.get("/api/books/{book_id}/reader")
def reader_meta(book_id: int):
    _reader_book(book_id)
    try:
        return reader.meta(core.con, book_id, core.DATA)
    except reader.ReaderError as e:
        raise HTTPException(422, str(e))


@router.get("/api/books/{book_id}/file", include_in_schema=False)
def reader_file(book_id: int):
    """The original file, with HTTP Range (pdf.js fetches only the pages it shows). Private: never cached by a
    shared cache, only by this browser."""
    book = _reader_book(book_id)
    f = reader.source_file(book, core.DATA)
    if not f:
        raise HTTPException(404, "原始文件不在这里，只能阅读文字版")
    fmt = reader.book_format(book) or ""
    return FileResponse(f, media_type=_FILE_TYPES.get(fmt, "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=86400", "Accept-Ranges": "bytes",
                                 # identity: keeps GZipMiddleware off it, which would drop Content-Length and
                                 # make pdf.js download the whole book instead of the pages it shows
                                 "Content-Encoding": "identity",
                                 "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})


@router.get("/api/books/{book_id}/text")
def reader_text(book_id: int, start: int = 1, end: int = 1):
    _reader_book(book_id)
    return reader.text(core.con, book_id, start, end)


@router.get("/api/books/{book_id}/search")
def reader_search(book_id: int, q: str):
    _reader_book(book_id)
    return reader.search(core.con, book_id, q[:200])


@router.get("/api/books/{book_id}/position")
def reader_position(book_id: int):
    _reader_book(book_id)
    return reader.get_position(core.con, book_id)


@router.put("/api/books/{book_id}/position")
def reader_save_position(book_id: int, body: Position):
    _reader_book(book_id)
    try:
        return reader.save_position(core.con, book_id, body.locator, body.progression, body.client_time, body.device,
                                    body.chapter_id)
    except reader.ReaderError as e:
        raise HTTPException(422, str(e))


@router.post("/api/books/{book_id}/position")
def reader_save_position_beacon(book_id: int, body: Position):
    """Same as PUT, for navigator.sendBeacon when the page is closed (a beacon can only POST)."""
    return reader_save_position(book_id, body)


@router.get("/api/reader/prefs")
def reader_prefs():
    return reader.get_prefs(core.con)


@router.put("/api/reader/prefs")
def reader_save_prefs(body: ReaderPrefs):
    try:
        return reader.save_prefs(core.con, body.prefs)
    except reader.ReaderError as e:
        raise HTTPException(422, str(e))
