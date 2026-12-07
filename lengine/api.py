"""HTTP API + single-page dashboard. Run: uvicorn lengine.api:app --port 8000"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import (annotations, assistant, crossbook, daily, dashboard, db, growth, growth_store, ingest, insights, knowledge, maintenance, mastery, media, notes, organize, pipeline, topics, recall, records,
               practice, profile, reader, relations, shelf, teacher, transcribe, visuals)
from . import growth_import as growth_md
from .llm import cost_usd, make_llm

DATA = Path(os.environ.get("ENGINE_DATA", "data"))
con = db.ThreadLocalConnection(DATA / "engine.db")


@asynccontextmanager
async def lifespan(_app):
    from . import relations
    if n := relations.apply_rules(con):  # free: stored relations that fail tightened rules are dropped
        logging.getLogger("uvicorn.error").info("removed %d relations that no longer pass the evidence rules", n)
    runner.start()  # also resumes a job that a restart interrupted
    yield


app = FastAPI(title="明辨 · AI Learning Engine", lifespan=lifespan)
STATIC = Path(__file__).parent / "static"
DIST = STATIC / "dist"
app.add_middleware(GZipMiddleware, minimum_size=1000)


class ImmutableStatic(StaticFiles):
    """Built assets carry a content hash in their name, so browsers may cache them forever."""
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


if (DIST / "assets").exists():
    app.mount("/assets", ImmutableStatic(directory=DIST / "assets"), name="assets")
_llm = None


def llm():
    global _llm
    if _llm is None:
        try:
            _llm = make_llm(con)
        except RuntimeError as e:
            raise HTTPException(503, str(e))
    return _llm


def _pipeline_llm():
    """Model for background jobs; a missing key fails the stage with a readable message."""
    global _llm
    if _llm is None:
        _llm = make_llm(con)
    return _llm


runner = pipeline.Runner(con, _pipeline_llm)




class Reply(BaseModel):
    message: str


class Answer(BaseModel):
    response: str
    confidence: int | None = None  # 1 unsure, 2 somewhat, 3 sure


class NextReview(BaseModel):
    skip: list[int] = []
    skip_records: list[int] = []


class RecordReview(BaseModel):
    rating: str
    reflection: str = ""
    resolved: bool = False
    client_id: str | None = None


class LinkRequest(BaseModel):
    book_ids: list[int]


class Question(BaseModel):
    question: str
    book_ids: list[int] | None = None


class Confirm(BaseModel):
    chapter_ids: list[int] | None = None


class BookEdit(BaseModel):
    title: str | None = None
    author: str | None = None
    category: str | None = None


def _index() -> str:
    page = DIST / "index.html" if (DIST / "index.html").exists() else STATIC / "index.html"
    return page.read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
def index():
    return _index()


@app.get("/api/home")
def home():
    return dashboard.home(con)


@app.get("/api/overview")
def overview():
    return dashboard.overview(con)


@app.get("/api/field")
def field():
    return dashboard.field(con)


@app.get("/api/library")
def library():
    return dashboard.library(con)


@app.post("/api/books")
async def upload(file: UploadFile, title: str | None = None, domain: str = "general", license: str | None = None,
                 author: str | None = None, category: str | None = None, auto_map: bool = False,
                 append_to: int | None = None):
    """Saves the file and returns at once; validation, extraction and structure run as a background job.
    append_to: the collection to add the chapters to. Left out, a file whose name (or title) starts with a
    collection's prefix goes to that collection; 0 keeps it as a book of its own."""
    if append_to is None:
        append_to = shelf.collection_for(con, title or file.filename or "")
    elif append_to and not con.execute("SELECT 1 FROM books WHERE id=? AND kind='collection'", (append_to,)).fetchone():
        raise HTTPException(404, "合集不存在")
    if category and category not in shelf.CATEGORIES:
        raise HTTPException(422, f"分类只能是：{'、'.join(shelf.CATEGORIES)}")
    name = Path((file.filename or "").replace("\\", "/")).name
    if not name.strip(". "):  # "", ".", "..": would land on (or replace) the books folder itself
        raise HTTPException(422, "文件名无效")
    dest = DATA / "books" / name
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
    dup = con.execute("SELECT id FROM books WHERE file_sha256=?", (sha,)).fetchone()
    merged = None if dup else con.execute("SELECT m.book_id id FROM merged_files m JOIN books b ON b.id=m.book_id "
                                          "WHERE m.file_sha256=?", (sha,)).fetchone()
    if merged:  # already part of a collection; its import job is long gone
        tmp.unlink(missing_ok=True)
        return {"book_id": merged["id"], "job_id": None, "duplicate": True}
    if dup:  # same file already imported: don't process (or pay for) it twice
        tmp.unlink(missing_ok=True)
        job = con.execute("SELECT id FROM jobs WHERE book_id=? ORDER BY id DESC LIMIT 1", (dup["id"],)).fetchone()
        return {"book_id": dup["id"], "job_id": job["id"] if job else None, "duplicate": True}
    if dest.exists():  # a different file with the same name: keep both
        dest = dest.with_name(f"{dest.stem}-{sha[:8]}{dest.suffix}")
    tmp.replace(dest)
    book_id = con.execute(
        "INSERT INTO books(title, source_path, domain, license, file_sha256, author, category, status, format) VALUES (?,?,?,?,?,?,?,?,?)",
        (title or dest.stem, str(dest), domain, license, sha, author, category, "processing",
         reader.book_format({"source_path": str(dest)}))).lastrowid
    con.commit()
    runner.start()
    job_id = runner.create_job(book_id, {"auto_map": auto_map, **({"append_to": append_to} if append_to else {})})
    return {"book_id": book_id, "job_id": job_id, "duplicate": False, "append_to": append_to or None}


def _job_or_404(job_id: int) -> dict:
    if not con.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
        raise HTTPException(404, "job not found")
    return pipeline.job_view(con, job_id)


@app.get("/api/jobs")
def jobs(active: bool = True):
    """Latest job of each book; with active=1 only those still needing attention (running, waiting, failed)."""
    ids = [r[0] for r in con.execute("SELECT max(id) FROM jobs GROUP BY book_id")]
    out = [pipeline.job_view(con, i) for i in ids]
    if active:
        out = [x for x in out if x["status"] in ("queued", "running", "waiting", "failed")]
    return out


@app.get("/api/busy")
def busy():
    """Whether background work is still running. The Cloudflare host asks before letting the container sleep,
    because sleeping wipes the disk and would cut a book's processing short."""
    job = con.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone()
    return {"busy": bool(job) or maintenance._state["running"] or transcribe.busy()}


@app.get("/api/jobs/{job_id}")
def job(job_id: int):
    return _job_or_404(job_id)


@app.get("/api/books/{book_id}/job")
def book_job(book_id: int):
    r = con.execute("SELECT id FROM jobs WHERE book_id=? ORDER BY id DESC LIMIT 1", (book_id,)).fetchone()
    return pipeline.job_view(con, r["id"]) if r else None


@app.get("/api/books/{book_id}/estimate")
def estimate(book_id: int, chapter_ids: str | None = None):
    ids = [int(x) for x in chapter_ids.split(",") if x] if chapter_ids else None
    return pipeline.estimate_map_cost(con, book_id, ids)


@app.post("/api/jobs/{job_id}/confirm")
def confirm(job_id: int, body: Confirm | None = None):
    _job_or_404(job_id)
    runner.start()
    runner.confirm_map(job_id, body.chapter_ids if body else None)
    return pipeline.job_view(con, job_id)


@app.post("/api/books/{book_id}/reprocess")
def reprocess(book_id: int, reocr: bool = False, force: bool = False):
    """Re-import from the PDF with the current rules; the old structure and maps are replaced."""
    _book_or_404(book_id)
    if con.execute("SELECT 1 FROM books WHERE id=? AND kind='collection'", (book_id,)).fetchone():
        raise HTTPException(409, "合集由多次导入拼成，不能从单个文件重新处理")
    src = _pdf_path(book_id)
    if not src:
        raise HTTPException(409, "这台电脑上找不到这本书的 PDF 文件，请把它放回 data/books 或重新上传")
    con.execute("UPDATE books SET source_path=? WHERE id=?", (str(src), book_id))
    con.commit()
    runner.start()
    try:
        job_id = runner.reprocess(book_id, reocr=reocr, force=force)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"book_id": book_id, "job_id": job_id}


@app.delete("/api/books/{book_id}")
def delete_book(book_id: int, force: bool = False):
    _book_or_404(book_id)
    if con.execute("SELECT 1 FROM jobs WHERE book_id=? AND status IN ('queued','running')", (book_id,)).fetchone():
        raise HTTPException(409, "这本书正在处理中，等处理停下后再删除")
    # learning history and the learner's highlights/notes (a reprocess keeps those, a delete would orphan them)
    n = pipeline.learning_history(con, book_id) + len(annotations.for_source(con, book_id=book_id))
    # 个人成长 阅读复盘 keep their own title and notes when the source goes (the link to it becomes empty)
    n += con.execute("SELECT count(*) FROM reading_reviews WHERE book_id=? AND deleted_at IS NULL", (book_id,)).fetchone()[0]
    if n and not force:
        raise HTTPException(409, f"这本书已有 {n} 条学习记录，删除后无法恢复")
    src = _pdf_path(book_id)
    merged_srcs = [Path(r["source_path"]) for r in con.execute(
        "SELECT source_path FROM merged_files WHERE book_id=? AND source_path IS NOT NULL", (book_id,))]
    records = [a["id"] for a in annotations.for_source(con, book_id=book_id)]
    pipeline.clear_book(con, book_id, keep_pages=False)
    con.execute("DELETE FROM job_stages WHERE job_id IN (SELECT id FROM jobs WHERE book_id=?)", (book_id,))
    con.execute("DELETE FROM jobs WHERE book_id=?", (book_id,))
    con.execute("DELETE FROM books WHERE id=?", (book_id,))
    con.execute("UPDATE links SET deleted_at=coalesce(deleted_at, datetime('now')) "
                "WHERE (a_kind='book' AND a_id=?) OR (b_kind='book' AND b_id=?)", (book_id, book_id))
    con.execute("DELETE FROM merged_files WHERE book_id=?", (book_id,))
    con.execute("DELETE FROM media_cues WHERE book_id=?", (book_id,))   # episodes: subtitles and listening position
    con.execute("DELETE FROM playback WHERE book_id=?", (book_id,))
    # its highlights and notes go to the bin with it (soft: never hard-deleted), in the same commit as the book
    for rid in records:
        annotations.set_deleted(con, rid, True, commit=False)
        con.execute("UPDATE links SET deleted_at=coalesce(deleted_at, datetime('now')) "
                    "WHERE (a_kind='annotation' AND a_id=?) OR (b_kind='annotation' AND b_id=?)", (rid, rid))
    con.commit()
    for f in ([src] if src else []) + merged_srcs:  # a collection also owns the files merged into it
        if (DATA / "books").resolve() in f.resolve().parents:  # only the app's own copy
            f.unlink(missing_ok=True)
    (DATA / "covers" / f"{book_id}.jpg").unlink(missing_ok=True)
    return dashboard.library(con)


@app.post("/api/jobs/{job_id}/retry")
def retry(job_id: int):
    _job_or_404(job_id)
    runner.start()
    runner.retry(job_id)
    return pipeline.job_view(con, job_id)


def _book_or_404(book_id: int) -> None:
    if not con.execute("SELECT 1 FROM books WHERE id=?", (book_id,)).fetchone():
        raise HTTPException(404, "book not found")


@app.get("/api/books/{book_id}")
def book(book_id: int):
    _book_or_404(book_id)
    o = dashboard.book_detail(con, book_id)
    o["path"] = [{"id": c["id"], "name": c["name"], "chapter_id": c["chapter_id"]}
                 for c in knowledge.learning_path(con, book_id)]
    # older clients
    o["weak"] = [c for c in o["concepts"] if c["status"] in dashboard.STATUS_WEAK]
    from . import review
    o["due"] = review.due_cards(con, book_id)
    return o


@app.patch("/api/books/{book_id}")
def edit_book(book_id: int, body: BookEdit):
    _book_or_404(book_id)
    if body.category is not None:
        try:
            shelf.set_category(con, book_id, body.category)
        except ValueError as e:
            raise HTTPException(422, str(e))
    for field in ("title", "author"):
        value = getattr(body, field)
        if value is not None:
            con.execute(f"UPDATE books SET {field}=?, updated_at=datetime('now') WHERE id=?", (value.strip() or None, book_id))
    con.commit()
    return dashboard.library(con)


class Merge(BaseModel):
    target_id: int
    source_ids: list[int]
    title: str | None = None
    prefix: str | None = None   # later uploads starting with this go into the target
    dry_run: bool = True


@app.get("/api/categories")
def categories():
    return {"categories": shelf.CATEGORIES, "hints": shelf.CATEGORY_HINTS}


@app.post("/api/books/{book_id}/category/suggest")
def suggest_category(book_id: int):
    _book_or_404(book_id)
    return shelf.suggest_category(con, llm(), book_id)


@app.post("/api/library/category-suggestions")
def suggest_categories(redo: bool = False):
    """Suggestions for every book without a category (one Haiku call each, ~$0.001); nothing is applied."""
    cond, params = shelf.unsorted_sql()
    sql = (f"SELECT id FROM books WHERE {cond} AND coalesce(source_type,'book')='book'"  # episodes are not shelved
           + ("" if redo else " AND category_suggestion IS NULL"))
    out = []
    for r in con.execute(sql, params).fetchall():
        try:
            out.append({"book_id": r["id"], **shelf.suggest_category(con, llm(), r["id"])})
        except HTTPException:
            raise
        except Exception as e:
            out.append({"book_id": r["id"], "error": str(e)[:200]})
    return {"suggestions": out, "library": dashboard.library(con)}


@app.post("/api/books/merge")
def merge_books(body: Merge):
    """Merges books into one collection. dry_run (default) reports what would move and changes nothing;
    a real run first copies the whole database to artifacts/backups."""
    _book_or_404(body.target_id)
    if body.prefix is not None and not body.prefix.strip():
        raise HTTPException(422, "合集前缀不能为空")
    before = shelf.counts(con)
    done = False
    try:
        if body.dry_run:
            report = shelf.merge_books(con, body.target_id, body.source_ids, commit=False, own_overview=bool(body.prefix))
            after = shelf.counts(con)
            con.rollback()
            return {"dry_run": True, **report, "before": before, "after": after}
        dest = shelf.backup(con, DATA, "before-merge")
        report = shelf.merge_books(con, body.target_id, body.source_ids, commit=False, own_overview=bool(body.prefix))
        if report["merged"] or body.prefix:
            shelf.make_collection(con, body.target_id, body.prefix, body.title)
        elif body.title and body.title.strip():
            con.execute("UPDATE books SET title=?, updated_at=datetime('now') WHERE id=?", (body.title.strip(), body.target_id))
        con.commit()
        done = True
    except ValueError as e:
        raise HTTPException(409, str(e))
    finally:
        if not done:  # a dry run, a refusal or any error: nothing stays pending on this thread's connection
            con.rollback()
    return {"dry_run": False, **report, "backup": dest.name, "before": before, "after": shelf.counts(con),
            "library": dashboard.library(con)}


def _pdf_path(book_id: int) -> Path | None:
    """The book's PDF on this computer: its recorded path, or a file of the same name in data/books."""
    r = con.execute("SELECT source_path FROM books WHERE id=?", (book_id,)).fetchone()
    src = Path((r and r["source_path"]) or "")
    for cand in (src, DATA / "books" / src.name):
        if cand.name and cand.exists():
            return cand
    return None


@app.get("/api/books/{book_id}/cover")
def cover(book_id: int):
    """The book's real first page, rendered once and cached. 404 when the PDF is not on this machine."""
    r = con.execute("SELECT source_path, cover_path FROM books WHERE id=?", (book_id,)).fetchone()
    if not r:
        raise HTTPException(404)
    cached = DATA / "covers" / f"{book_id}.jpg"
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
    con.execute("UPDATE books SET cover_path=? WHERE id=?", (str(cached), book_id))
    con.commit()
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
    r = con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
    if not r:
        raise HTTPException(404, "没有这本书")
    return dict(r)


@app.get("/api/books/{book_id}/reader")
def reader_meta(book_id: int):
    _reader_book(book_id)
    try:
        return reader.meta(con, book_id, DATA)
    except reader.ReaderError as e:
        raise HTTPException(422, str(e))


@app.get("/api/books/{book_id}/file", include_in_schema=False)
def reader_file(book_id: int):
    """The original file, with HTTP Range (pdf.js fetches only the pages it shows). Private: never cached by a
    shared cache, only by this browser."""
    book = _reader_book(book_id)
    f = reader.source_file(book, DATA)
    if not f:
        raise HTTPException(404, "原始文件不在这里，只能阅读文字版")
    fmt = reader.book_format(book) or ""
    return FileResponse(f, media_type=_FILE_TYPES.get(fmt, "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=86400", "Accept-Ranges": "bytes",
                                 # identity: keeps GZipMiddleware off it, which would drop Content-Length and
                                 # make pdf.js download the whole book instead of the pages it shows
                                 "Content-Encoding": "identity",
                                 "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})


@app.get("/api/books/{book_id}/text")
def reader_text(book_id: int, start: int = 1, end: int = 1):
    _reader_book(book_id)
    return reader.text(con, book_id, start, end)


@app.get("/api/books/{book_id}/search")
def reader_search(book_id: int, q: str):
    _reader_book(book_id)
    return reader.search(con, book_id, q[:200])


@app.get("/api/books/{book_id}/position")
def reader_position(book_id: int):
    _reader_book(book_id)
    return reader.get_position(con, book_id)


@app.put("/api/books/{book_id}/position")
def reader_save_position(book_id: int, body: Position):
    _reader_book(book_id)
    try:
        return reader.save_position(con, book_id, body.locator, body.progression, body.client_time, body.device,
                                    body.chapter_id)
    except reader.ReaderError as e:
        raise HTTPException(422, str(e))


@app.post("/api/books/{book_id}/position")
def reader_save_position_beacon(book_id: int, body: Position):
    """Same as PUT, for navigator.sendBeacon when the page is closed (a beacon can only POST)."""
    return reader_save_position(book_id, body)


@app.get("/api/reader/prefs")
def reader_prefs():
    return reader.get_prefs(con)


@app.put("/api/reader/prefs")
def reader_save_prefs(body: ReaderPrefs):
    try:
        return reader.save_prefs(con, body.prefs)
    except reader.ReaderError as e:
        raise HTTPException(422, str(e))


@app.get("/api/maintenance/repair")
def repair_status():
    return maintenance.status(con)


@app.post("/api/maintenance/repair")
def repair_start():
    return maintenance.start(con, llm())


@app.post("/api/chapters/{chapter_id}/map")
def build_map(chapter_id: int):
    return {"concepts": knowledge.build_chapter_map(con, llm(), chapter_id)}


@app.get("/api/concepts/{concept_id}")
def concept(concept_id: int):
    r = con.execute("SELECT c.*, b.title AS book_title, b.source_type, ch.title AS chapter_title FROM concepts c "
                    "JOIN books b ON b.id=c.book_id LEFT JOIN chapters ch ON ch.id=c.chapter_id WHERE c.id=?",
                    (concept_id,)).fetchone()
    if not r:
        raise HTTPException(404, "concept not found")
    c = dict(r)
    c["requires"] = db.rows(con.execute("SELECT c.id, c.name FROM prerequisites p JOIN concepts c ON c.id=p.requires_id "
                                        "WHERE p.concept_id=?", (concept_id,)))
    c["required_by"] = db.rows(con.execute("SELECT c.id, c.name FROM prerequisites p JOIN concepts c ON c.id=p.concept_id "
                                           "WHERE p.requires_id=?", (concept_id,)))
    c["attempts"] = db.rows(con.execute("SELECT a.created_at, a.score, a.error_type, a.feedback, a.confidence, COALESCE(a.dim, q.dim, q.level) level, q.prompt "
                                        "FROM attempts a JOIN questions q ON q.id=a.question_id WHERE a.concept_id=? "
                                        "ORDER BY a.id DESC LIMIT 20", (concept_id,)))
    c["progress"] = practice.concept_progress(con, concept_id)
    c["artifacts"] = db.rows(con.execute("SELECT id, kind, meta FROM artifacts WHERE concept_id=?", (concept_id,)))
    c["relations"] = relations.for_concept(con, concept_id)
    if c["source_type"] in media.SOURCE_TYPES:  # "第几分第几秒": each cited page's start in the episode
        times = media.page_times(con, c["book_id"])
        c["cites"] = [{"page": p, "t": times.get(p)} for p in json.loads(c["pages"] or "[]")]
    return c


@app.post("/api/concepts/{concept_id}/lesson")
def lesson(concept_id: int):
    return teacher.start_lesson(con, llm(), concept_id)


@app.post("/api/sessions/{session_id}/reply")
def reply(session_id: int, body: Reply):
    return teacher.respond(con, llm(), session_id, body.message)


@app.post("/api/concepts/{concept_id}/questions")
def questions(concept_id: int, dims: str | None = None):
    """One question per dimension (all five by default, or e.g. ?dims=explain,apply); open ones are reused."""
    want = [d for d in (dims or "").split(",") if d in mastery.DIMS] or None
    return [practice.public(q) for q in practice.questions_for(con, llm, concept_id, want)]


@app.post("/api/questions/{question_id}/answer")
def answer(question_id: int, body: Answer):
    q = con.execute("SELECT qtype FROM questions WHERE id=?", (question_id,)).fetchone()
    needs_llm = q["qtype"] not in ("single_choice", "true_false", "fill_in")
    return practice.grade(con, llm() if needs_llm else None, question_id, body.response, body.confidence)


@app.post("/api/concepts/{concept_id}/visual")
def visual(concept_id: int, kind: str = "interactive_sim"):
    if kind == "manim":
        return visuals.manim_animation(con, llm(), concept_id, str(DATA / "artifacts"))
    return visuals.interactive_page(con, llm(), concept_id, str(DATA / "artifacts"))


@app.get("/api/artifacts/{artifact_id}")
def artifact(artifact_id: int):
    r = con.execute("SELECT path FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
    if not r or not r["path"]:
        raise HTTPException(404)
    p = Path(r["path"])
    if not p.exists():  # database copied from another machine: look in this machine's artifacts folder
        p = DATA / "artifacts" / p.name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/review/due")
def due():
    from . import review
    return review.due_cards(con)


@app.get("/api/review/today")
def review_today():
    return daily.today(con)


@app.post("/api/review/next")
def review_next(body: NextReview):
    return daily.next_item(con, llm, body.skip, skip_records=body.skip_records)


@app.post("/api/review/record/{ann_id}")
def review_record(ann_id: int, body: RecordReview):
    """回顾 one of the learner's records: how well they remember it, and how they see it now (kept as a new 想法)."""
    try:
        out = recall.answer(con, ann_id, body.rating, body.reflection[:4000], body.resolved,
                            client_id=(body.client_id or "")[:60] or None)
    except KeyError:
        raise HTTPException(404)
    except recall.RecallError as e:
        raise HTTPException(422, str(e))
    if out["reflection_id"]:
        records.index_later(con)
    return out


@app.get("/api/insights")
def get_insights():
    """Learning insights from the learner's own answers; sections without enough data say how much is missing."""
    return insights.build(con)


class ProfilePatch(BaseModel):
    preferred_style: str | None = None
    hide_pair: list[int] | None = None
    show_pair: list[int] | None = None
    note: str | None = None


@app.get("/api/profile")
def get_profile():
    return profile.build(con)


@app.patch("/api/profile")
def patch_profile(body: ProfilePatch):
    if body.preferred_style not in (None, "", *profile.STYLES):
        raise HTTPException(400, "unknown style")
    for pair in (body.hide_pair, body.show_pair):
        if pair is not None and len(pair) != 2:
            raise HTTPException(400, "a pair is two concept ids")
    profile.update(con, body.preferred_style, body.hide_pair, body.show_pair, body.note)
    return profile.build(con)


@app.get("/api/books/{book_id}/relations")
def book_relations(book_id: int):
    _book_or_404(book_id)
    return relations.for_book(con, book_id)


@app.get("/api/graph")
def graph():
    return dashboard.graph(con)


@app.get("/api/links")
def links():
    """Relation counts plus, per book, whether it is linked yet (for the graph page's call to action)."""
    books = db.rows(con.execute(
        "SELECT b.id, b.title, (SELECT count(*) FROM concepts c WHERE c.book_id=b.id) concepts, "
        "(SELECT count(*) FROM vectors v JOIN concepts c ON c.id=v.owner_id AND v.kind='concept' WHERE c.book_id=b.id) embedded, "
        "(SELECT count(*) FROM chapters ch WHERE ch.book_id=b.id AND ch.summary IS NOT NULL) summarized FROM books b "
        "WHERE coalesce(b.source_type,'book')='book' OR b.id IN (SELECT book_id FROM concepts) ORDER BY b.id"))
    job = con.execute("SELECT id FROM jobs WHERE kind='link' ORDER BY id DESC LIMIT 1").fetchone()
    return {"stats": relations.stats(con), "books": books, "job": pipeline.job_view(con, job["id"]) if job else None}


@app.post("/api/links")
def link_books(body: LinkRequest):
    """Starts linking: embeddings are computed at once (free); the model steps wait for the cost OK."""
    ids = [b for b in body.book_ids if con.execute("SELECT 1 FROM concepts WHERE book_id=? LIMIT 1", (b,)).fetchone()]
    if not ids:
        raise HTTPException(400, "所选的书还没有知识点，先整理知识点再建立关联")
    if con.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone():
        raise HTTPException(409, "有书正在处理中，处理完再建立关联")
    runner.start()
    jid = runner.create_link_job(ids)
    return pipeline.job_view(con, jid)


@app.post("/api/crossbook")
def ask_crossbook(body: Question):
    q = body.question.strip()
    if len(q) < 2:
        raise HTTPException(400, "问题太短")
    return crossbook.answer(con, llm(), q, body.book_ids)


@app.get("/api/crossbook")
def crossbook_history():
    return crossbook.history(con)


@app.get("/api/crossbook/{qid}")
def crossbook_get(qid: int):
    r = crossbook.get(con, qid)
    if r is None:
        raise HTTPException(404)
    return r


@app.get("/api/growth")
def growth_tree():
    """Personal growth notes (Markdown kept by another Claude project), grouped for the page's tabs."""
    return growth.tree(DATA / "growth")


@app.get("/api/growth/file")
def growth_file(path: str):
    try:
        return growth.read(DATA / "growth", path)
    except growth.GrowthError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError:
        raise HTTPException(404, "没有这个文件")


@app.post("/api/growth/import")
async def growth_import(files: list[UploadFile]):
    """.md files (the name may carry a relative folder path) or .zip archives, written under DATA/growth,
    replacing files of the same path. All or nothing: one unsafe or non-.md entry rejects the whole import."""
    uploads, total, skipped = [], 0, []
    for f in files:
        blob = await f.read(growth.MAX_TOTAL + 1 - total)
        total += len(blob)
        if total > growth.MAX_TOTAL:
            raise HTTPException(413, "上传太大（上限 20 MB）")
        uploads.append((f.filename or "", blob))
    try:
        saved = growth.save(DATA / "growth", uploads, skipped)
    except growth.GrowthError as e:
        raise HTTPException(400, str(e))
    return {"saved": saved, "skipped": len(skipped), "skipped_names": skipped[:20], **growth.tree(DATA / "growth")}


# ---- 个人成长 data (goals, skills, projects, reading reviews) ------------------------------------------------
def _g(fn, *args, **kw):
    """Runs a growth_store call, turning its errors into the status codes the page shows."""
    try:
        return fn(*args, **kw)
    except growth_store.GrowthDataError as e:
        raise HTTPException(422, str(e))
    except KeyError:
        raise HTTPException(404, "没有这条记录")


GROWTH_ENTITIES = ("goal", "skill", "project", "task", "review")


@app.get("/api/growth/data")
def growth_data(archived: bool = False):
    return growth_store.snapshot(con, archived)


@app.get("/api/growth/import-md")
def growth_import_preview():
    """What the one-time move from the old Markdown files would create; nothing is written."""
    return growth_md.preview(con, DATA / "growth")


@app.post("/api/growth/import-md")
def growth_import_apply():
    return _g(growth_md.apply, con, DATA / "growth")


@app.post("/api/growth/goals")
def growth_goal_create(body: dict):
    return _g(growth_store.create_goal, con, body)


@app.patch("/api/growth/goals/{goal_id}")
def growth_goal_update(goal_id: int, body: dict):
    return _g(growth_store.update_goal, con, goal_id, body)


@app.post("/api/growth/skills")
def growth_skill_create(body: dict):
    return _g(growth_store.create_skill, con, body)


@app.get("/api/growth/skills/{skill_id}")
def growth_skill(skill_id: int):
    return _g(growth_store.skill, con, skill_id)


@app.patch("/api/growth/skills/{skill_id}")
def growth_skill_update(skill_id: int, body: dict):
    return _g(growth_store.update_skill, con, skill_id, body)


class Assessment(BaseModel):
    level: int
    evidence_type: str
    evidence_kind: str | None = None
    evidence_id: int | None = None
    note: str | None = None
    assessed_on: str | None = None


@app.post("/api/growth/skills/{skill_id}/assess")
def growth_skill_assess(skill_id: int, body: Assessment):
    """A confirmed assessment by the learner (an AI proposal reaches here only through the learner's OK)."""
    return _g(growth_store.assess, con, skill_id, body.level, body.evidence_type, evidence_kind=body.evidence_kind,
              evidence_id=body.evidence_id, note=body.note, assessed_on=body.assessed_on)


@app.post("/api/growth/projects")
def growth_project_create(body: dict):
    return _g(growth_store.create_project, con, body)


@app.get("/api/growth/projects/{project_id}")
def growth_project(project_id: int):
    return _g(growth_store.project, con, project_id)


@app.patch("/api/growth/projects/{project_id}")
def growth_project_update(project_id: int, body: dict):
    return _g(growth_store.update_project, con, project_id, body)


@app.post("/api/growth/projects/{project_id}/tasks")
def growth_task_create(project_id: int, body: dict):
    return _g(growth_store.add_task, con, project_id, body)


@app.patch("/api/growth/tasks/{task_id}")
def growth_task_update(task_id: int, body: dict):
    return _g(growth_store.update_task, con, task_id, body)


@app.post("/api/growth/projects/{project_id}/results")
def growth_result_create(project_id: int, body: dict):
    return _g(growth_store.add_result, con, project_id, body)


@app.get("/api/growth/reviews")
def growth_reviews(q: str = "", domain: str | None = None):
    return growth_store.list_reviews(con, q, domain)


class ReviewCreate(BaseModel):
    book_id: int | None = None     # an existing book or article
    title: str | None = None       # ... or a new article: title, link, author, the text read (often an excerpt)
    url: str | None = None
    author: str | None = None
    text: str | None = None
    read_on: str | None = None
    domain: str | None = None
    topic: str | None = None


@app.post("/api/growth/reviews")
def growth_review_create(body: ReviewCreate):
    """A reading review. A new article is matched to an existing source by link or title first, so the same
    article is never created twice."""
    def run():
        book_id = body.book_id
        created = False
        fields = {k: v for k, v in (("read_on", body.read_on), ("domain", body.domain), ("topic", body.topic)) if v is not None}
        growth_store.check_review_fields(fields)  # a bad date must not leave a new article behind
        if book_id is None:
            src = growth_store.add_article(con, DATA, title=body.title or "", url=body.url, author=body.author, text=body.text)
            book_id, created = src["book_id"], src["created"]
        return {**growth_store.create_review(con, book_id, fields), "source_created": created}
    return _g(run)


@app.get("/api/growth/reviews/{review_id}")
def growth_review(review_id: int):
    return _g(growth_store.review, con, review_id)


@app.patch("/api/growth/reviews/{review_id}")
def growth_review_update(review_id: int, body: dict):
    return _g(growth_store.update_review, con, review_id, body)


class ReviewNote(BaseModel):
    body: str
    kind: str = "note"         # note (我的笔记) or reflection (我的思考)
    title: str | None = None
    tags: list[str] = []


@app.post("/api/growth/reviews/{review_id}/notes")
def growth_review_note(review_id: int, body: ReviewNote):
    def run():
        try:
            return growth_store.add_review_note(con, review_id, body.body, body.kind, body.title, body.tags)
        except notes.NoteError as e:
            raise growth_store.GrowthDataError(str(e))
    return _g(run)


class JournalEntry(BaseModel):
    body: str
    title: str | None = None
    tags: list[str] = []
    kind: str = "journal"      # journal or weekly


@app.post("/api/growth/journal")
def growth_journal(body: JournalEntry):
    def run():
        try:
            return growth_store.add_journal(con, body.body, body.title, body.tags, body.kind)
        except notes.NoteError as e:
            raise growth_store.GrowthDataError(str(e))
    return _g(run)


class GrowthLink(BaseModel):
    a_kind: str
    a_id: int
    b_kind: str
    b_id: int
    type: str = "related"
    note: str | None = None


@app.post("/api/growth/links")
def growth_link(body: GrowthLink):
    return _g(growth_store.link, con, body.a_kind, body.a_id, body.b_kind, body.b_id, body.type, body.note)


@app.post("/api/growth/links/{link_id}/delete")
def growth_unlink(link_id: int):
    _g(growth_store.unlink, con, link_id)
    return {"ok": True}


class Flag(BaseModel):
    on: bool = True


@app.post("/api/growth/{entity}/{row_id}/archive")
def growth_archive(entity: str, row_id: int, body: Flag):
    return _g(growth_store.set_archived, con, entity, row_id, body.on)


@app.post("/api/growth/{entity}/{row_id}/delete")
def growth_delete(entity: str, row_id: int, body: Flag):
    """Soft delete (on=false restores); linked notes and highlights are never touched."""
    return _g(growth_store.set_deleted, con, entity, row_id, body.on)


@app.get("/api/growth/{entity}/{row_id}/history")
def growth_history(entity: str, row_id: int):
    if entity not in GROWTH_ENTITIES:
        raise HTTPException(404, "没有这种记录")
    return growth_store.history(con, entity, row_id)


# ---- podcasts and videos ------------------------------------------------------------------------------
class Progress(BaseModel):
    position: float
    duration: float | None = None
    completed: bool = False


def _episode_or_404(book_id: int) -> dict:
    r = con.execute("SELECT * FROM books WHERE id=? AND source_type IN ('podcast','video')", (book_id,)).fetchone()
    if not r:
        raise HTTPException(404, "没有这一集")
    return dict(r)


@app.get("/api/media")
def media_list(type: str = "podcast"):
    if type not in media.SOURCE_TYPES:
        raise HTTPException(422, "type 只能是 podcast 或 video")
    return {"episodes": media.episodes(con, type), "series": [c["name"] for c in organize.categories(con) if c["name"]]}


@app.get("/api/media/search")
def media_search(q: str, type: str | None = None):
    if type is not None and type not in media.SOURCE_TYPES:
        raise HTTPException(422, "type 只能是 podcast 或 video")
    if len(q.strip()) < 2:
        return []
    return media.search(con, q.strip(), type)


# ---- episode categories (分类) and playlists -----------------------------------------------------------
class CategoryName(BaseModel):
    name: str


class CategoryRename(BaseModel):
    old: str
    new: str
    merge: bool = False


class Names(BaseModel):
    names: list[str]


class Ids(BaseModel):
    ids: list[int] | None = None
    type: str | None = None
    everything: bool = False
    since: str | None = None   # 重新整理: when this run started (skips made since are not retried)


def _type_or_none(type: str | None) -> str | None:
    if type is not None and type not in media.SOURCE_TYPES:
        raise HTTPException(422, "type 只能是 podcast 或 video")
    return type


def _organize(fn, *a, **k):
    try:
        return fn(*a, **k)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/media/categories")
def media_categories(type: str | None = None, everything: bool = False):
    """The learner's categories with episode counts, and what AI 整理分类 would cover (count and estimate)."""
    todo = organize.to_sort(con, _type_or_none(type), everything=everything)
    return {"categories": organize.categories(con), "to_sort": len(todo),
            "estimate_usd": organize.estimate(len(todo)), "batch": organize.BATCH,
            "suggestions": organize.suggestions(con, type)}


@app.post("/api/media/categories")
def media_category_create(body: CategoryName):
    return {"name": _organize(organize.create, con, body.name), "categories": organize.categories(con)}


@app.patch("/api/media/categories")
def media_category_rename(body: CategoryRename):
    r = _organize(organize.rename, con, body.old, body.new, body.merge)
    return {**r, "categories": organize.categories(con)}


@app.post("/api/media/categories/delete")
def media_category_delete(body: CategoryName):
    r = _organize(organize.delete, con, body.name)
    return {**r, "categories": organize.categories(con)}


@app.post("/api/media/categories/order")
def media_category_order(body: Names):
    organize.reorder(con, body.names)
    return {"categories": organize.categories(con)}


@app.post("/api/media/categories/suggest")
def media_category_suggest(body: Ids):
    """AI suggestions for the given episodes (the page sends one batch at a time and shows progress), or for
    the next batch of unsorted ones. Only suggestions are stored."""
    ids = body.ids if body.ids is not None else organize.to_sort(con, _type_or_none(body.type), everything=body.everything)
    ids = ids[:organize.BATCH]
    try:
        out = organize.suggest(con, llm(), ids)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"AI 分类失败：{str(e)[:200]}")
    return {"suggestions": out, "remaining": len(organize.to_sort(con, body.type, everything=body.everything))}


@app.post("/api/media/categories/accept")
def media_category_accept(body: Ids):
    n = organize.accept(con, body.ids, _type_or_none(body.type))
    return {"accepted": n, "categories": organize.categories(con)}


@app.post("/api/media/categories/dismiss")
def media_category_dismiss(body: Ids):
    organize.dismiss(con, body.ids or [])
    return {"ok": True}


# ---- episode topics (主题): several per episode, apart from 来源 (books.series) ------------------------
class TopicTag(BaseModel):
    ids: list[int]
    add: list[str] = []
    remove: list[str] = []


class TopicSet(BaseModel):
    names: list[str]


class TopicSuggestedEdit(BaseModel):
    old: str
    new: str | None = None     # None drops the topic from every proposal


def _topics(fn, *a, **k):
    try:
        return fn(*a, **k)
    except topics.Exists as e:
        raise HTTPException(409, str(e))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/media/topics")
def media_topics(type: str | None = None, everything: bool = False):
    """The learner's topics with counts, 来源 with counts, what AI 整理主题 would cover (count, estimate), and the
    pending proposals."""
    t = _type_or_none(type)
    todo = topics.to_sort(con, t, everything=everything)
    return {"topics": topics.topics(con), "untagged": topics.untagged(con), "sources": topics.sources(con),
            "to_sort": len(todo), "estimate_usd": topics.estimate(len(todo)), "batch": topics.BATCH,
            "suggestions": topics.suggestions(con, t)}


@app.post("/api/media/topics")
def media_topic_create(body: CategoryName):
    return {"name": _topics(topics.create, con, body.name), "topics": topics.topics(con)}


@app.patch("/api/media/topics")
def media_topic_rename(body: CategoryRename):
    return {**_topics(topics.rename, con, body.old, body.new, body.merge), "topics": topics.topics(con)}


@app.post("/api/media/topics/delete")
def media_topic_delete(body: CategoryName):
    return {**_topics(topics.delete, con, body.name), "topics": topics.topics(con)}


@app.post("/api/media/topics/order")
def media_topic_order(body: Names):
    topics.reorder(con, body.names)
    return {"topics": topics.topics(con)}


@app.post("/api/media/topics/tag")
def media_topic_tag(body: TopicTag):
    """Many episodes at once: add and/or remove topics (adding one an episode has changes nothing)."""
    return {**_topics(topics.tag, con, body.ids, body.add, body.remove), "topics": topics.topics(con)}


@app.put("/api/media/{book_id}/topics")
def media_topic_set(book_id: int, body: TopicSet):
    return {"topics": _topics(topics.set_topics, con, book_id, body.names)}


@app.post("/api/media/topics/from-source")
def media_topic_from_source(body: CategoryName):
    """A 来源 that is really a topic becomes one: its episodes get the topic and lose the source."""
    return {**_topics(topics.from_source, con, body.name), "topics": topics.topics(con)}


@app.post("/api/media/topics/suggest")
def media_topic_suggest(body: Ids):
    """AI proposals for the given episodes, or the next batch of unsorted ones (the page loops with progress)."""
    t = _type_or_none(body.type)
    since = body.since or topics.now(con)
    ids = body.ids if body.ids is not None else topics.to_sort(con, t, everything=body.everything, since=since)
    ids = ids[:topics.BATCH]
    try:
        out = topics.suggest(con, llm(), ids)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"AI 整理主题失败：{str(e)[:200]}")
    return {"suggestions": out, "since": since,
            "remaining": len(topics.to_sort(con, t, everything=body.everything, since=since))}


@app.post("/api/media/topics/accept")
def media_topic_accept(body: Ids):
    return {"accepted": topics.accept(con, body.ids, _type_or_none(body.type)), "topics": topics.topics(con)}


@app.post("/api/media/topics/dismiss")
def media_topic_dismiss(body: Ids):
    topics.dismiss(con, body.ids or [])
    return {"ok": True}


@app.post("/api/media/topics/suggested")
def media_topic_suggested(body: TopicSuggestedEdit):
    """Before accepting: rename a proposed topic in every proposal, or drop it (new=null)."""
    return _topics(topics.edit_suggested, con, body.old, body.new)


class PlaylistIn(BaseModel):
    name: str
    book_ids: list[int] = []


class PlaylistItem(BaseModel):
    book_id: int


class PlaylistOrder(BaseModel):
    book_ids: list[int]


@app.get("/api/playlists")
def playlists_list():
    return organize.playlists(con)


@app.post("/api/playlists")
def playlist_create(body: PlaylistIn):
    pid = _organize(organize.create_playlist, con, body.name, body.book_ids)
    return organize.playlist(con, pid)


@app.get("/api/playlists/{pid}")
def playlist_detail(pid: int):
    return _organize(organize.playlist, con, pid)


@app.patch("/api/playlists/{pid}")
def playlist_rename(pid: int, body: PlaylistIn):
    _organize(organize.rename_playlist, con, pid, body.name)
    return organize.playlist(con, pid)


@app.post("/api/playlists/{pid}/delete")
def playlist_delete(pid: int):
    _organize(organize.delete_playlist, con, pid)
    return {"ok": True}


@app.post("/api/playlists/{pid}/items")
def playlist_add(pid: int, body: PlaylistItem):
    added = _organize(organize.add, con, pid, body.book_id)
    return {"added": added, **organize.playlist(con, pid)}


@app.post("/api/playlists/{pid}/items/remove")
def playlist_remove(pid: int, body: PlaylistItem):
    _organize(organize.playlist, con, pid)
    organize.remove(con, pid, body.book_id)
    return organize.playlist(con, pid)


@app.post("/api/playlists/{pid}/order")
def playlist_order(pid: int, body: PlaylistOrder):
    _organize(organize.reorder_playlist, con, pid, body.book_ids)
    return organize.playlist(con, pid)


@app.get("/api/media/{book_id}")
def media_detail(book_id: int):
    """One episode: player source, synced transcript, segments, and the learning side (concepts with the
    second each citation starts at)."""
    ep = _episode_or_404(book_id)
    d = dashboard.book_detail(con, book_id)
    times = media.page_times(con, book_id)
    for c in d["concepts"]:
        c["cites"] = [{"page": p, "t": times.get(p)} for p in c["pages"]]
    chapters = [{k: ch[k] for k in ("id", "ord", "title", "map_status", "map_error", "concepts", "mastered", "started",
                                     "weak", "due", "summary", "core_ideas", "page_start", "page_end")}
                for ch in d["chapters"]]
    for ch in chapters:
        ch["t_start"], ch["t_end"] = times.get(ch["page_start"]), None
    job = con.execute("SELECT id FROM jobs WHERE book_id=? ORDER BY id DESC LIMIT 1", (book_id,)).fetchone()
    pb = con.execute("SELECT position_sec, duration_sec, completed_at, updated_at FROM playback WHERE book_id=?", (book_id,)).fetchone()
    est = None
    if ep["transcript_status"] == "ready":
        todo = [r[0] for r in con.execute("SELECT id FROM chapters WHERE book_id=? AND map_status<>'done'", (book_id,))]
        est = pipeline.estimate_map_cost(con, book_id, todo) if todo else None
    book = {k: ep[k] for k in ("id", "title", "source_type", "series", "tier", "published_at", "duration_sec",
                               "external_url", "transcript_status", "media_note", "media_mime")}
    book["suggestion"] = organize.suggestion(ep.get("series_suggestion"))
    book["topics"] = topics.of(con, [book_id]).get(book_id, [])
    book["topic_suggestion"] = topics.suggestion(ep.get("topic_suggestion"))
    book["playlists"] = organize.memberships(con, book_id)
    book["media_url"] = media.media_url(ep)
    book["embed"] = {"kind": ep["embed_kind"], "id": ep["embed_id"]} if ep.get("embed_kind") else None
    tr = None
    if ep["transcript_status"] != "ready":
        status, err = ep.get("transcribe_status"), ep.get("transcribe_error")
        if status == "running" and not transcribe.is_running(book_id):   # cut off by a restart or redeploy
            status, err = "failed", "上次生成被中断（服务重启），可以重新开始"
        tr = {"available": _transcribe_available() and bool(ep.get("media_key") or ep.get("media_path")),
              "estimate_usd": transcribe.estimate_usd(ep["duration_sec"]), "status": status, "error": err}
    return {"episode": book, "transcribe": tr, "notes": notes.for_book(con, book_id), "cues": media.cues(con, book_id), "chapters": chapters, "concepts": d["concepts"],
            "summary": d["summary"], "playback": dict(pb) if pb else None, "estimate": est,
            "job": pipeline.job_view(con, job["id"]) if job else None,
            "path": [{"id": c["id"], "name": c["name"], "chapter_id": c["chapter_id"]} for c in knowledge.learning_path(con, book_id)]}


@app.post("/api/media/{book_id}/progress")
def media_progress(book_id: int, body: Progress):
    """Called every few seconds while playing and on pause/leave (sendBeacon), so another device resumes here."""
    _episode_or_404(book_id)
    return media.save_progress(con, book_id, body.position, body.duration, body.completed)


@app.post("/api/media/{book_id}/learn")
def media_learn(book_id: int):
    """开始学习: the knowledge map for this one episode only (cost shown on the button beforehand)."""
    ep = _episode_or_404(book_id)
    if ep["transcript_status"] != "ready":
        raise HTTPException(409, "这一集还没有字幕（待转录），暂时不能生成知识点")
    active = con.execute("SELECT id FROM jobs WHERE book_id=? AND status IN ('queued','running')", (book_id,)).fetchone()
    if active:
        return pipeline.job_view(con, active["id"])
    if not con.execute("SELECT 1 FROM chapters WHERE book_id=? AND map_status<>'done'", (book_id,)).fetchone():
        raise HTTPException(409, "这一集的知识点已经全部生成")
    runner.start()
    return pipeline.job_view(con, runner.create_media_job(book_id))


@app.post("/api/media/import")
async def media_import(file: UploadFile):
    """A bundle from scripts/import_podcasts.py --bundle (metadata + subtitles; the audio goes to R2 separately).
    Re-importing the same bundle changes nothing."""
    blob = await file.read(media.MAX_BUNDLE + 1)
    if len(blob) > media.MAX_BUNDLE:
        raise HTTPException(413, "导入包太大（上限 60 MB）")
    try:
        report = await run_in_threadpool(media.import_bundle, con, blob)  # seconds of parsing: keep the server responsive
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {k: (len(v) if k in ("imported", "transcript_added", "updated", "skipped") else v) for k, v in report.items()}


class EpisodeEdit(BaseModel):
    title: str | None = None
    series: str | None = None
    published_at: str | None = None
    tier: str | None = None


@app.patch("/api/media/{book_id}")
def media_edit(book_id: int, body: EpisodeEdit):
    _episode_or_404(book_id)
    fields = body.model_dump(exclude_unset=True)
    try:
        series = fields.pop("series", ...)
        name = organize.checked(con, series) if series is not ... else ...   # every check before any write
        media.check_edit(fields)
        media.edit_episode(con, book_id, fields)
        if name is not ... and name != _episode_or_404(book_id)["series"]:
            organize.set_category(con, book_id, name)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"ok": True}


class Uploaded(BaseModel):
    source_type: str = "podcast"
    key: str
    name: str
    size: int
    mime: str | None = None
    duration: float | None = None
    title: str | None = None


@app.get("/api/media/uploaded/find")
def media_upload_find(name: str, size: int):
    """Before uploading: is this file (same name and size) already an episode?"""
    return {"episode": media.find_upload(con, name, size)}


@app.post("/api/media/uploaded")
def media_uploaded(body: Uploaded):
    """Registers a file the browser has finished uploading (to R2 online, to this computer locally)."""
    local = (UPLOADS / body.key[len(media.UPLOAD_PREFIX):]) if body.key.startswith(media.UPLOAD_PREFIX) else None
    try:
        return media.register_upload(con, source_type=body.source_type, key=body.key, name=body.name, size=body.size,
                                     mime=body.mime, duration=body.duration, title=body.title,
                                     media_path=str(local) if local and local.is_file() else None)
    except ValueError as e:
        raise HTTPException(422, str(e))


class Link(BaseModel):
    url: str
    title: str | None = None


@app.post("/api/media/link")
def media_link(body: Link):
    """A YouTube or Bilibili link becomes a video episode that plays embedded."""
    try:
        return media.register_link(con, body.url, body.title)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/media/{book_id}/subtitles")
async def media_subtitles(book_id: int, file: UploadFile):
    _episode_or_404(book_id)
    if transcribe.is_running(book_id):
        raise HTTPException(409, "AI 正在生成这一集的字幕，等它结束后再上传")
    blob = await file.read(10 * 1024 * 1024 + 1)
    if len(blob) > 10 * 1024 * 1024:
        raise HTTPException(413, "字幕文件太大（上限 10 MB）")
    if transcribe.is_running(book_id):   # started while the file was arriving
        raise HTTPException(409, "AI 正在生成这一集的字幕，等它结束后再上传")
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, "字幕文件要是 UTF-8 编码的 .vtt 或 .srt")
    try:
        r = await run_in_threadpool(media.add_subtitles, con, book_id, text)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"ok": True, "warnings": r["warnings"]}


def _transcribe_available() -> bool:
    return bool(shutil.which("ffmpeg")) and bool(os.environ.get("R2_BUCKET") or os.environ.get("TRANSCRIBE_URL"))


@app.post("/api/media/{book_id}/transcribe")
def media_transcribe(book_id: int):
    """自动字幕 (Workers AI Whisper), started by the learner after seeing the estimate."""
    ep = _episode_or_404(book_id)
    if ep["transcript_status"] == "ready":
        raise HTTPException(409, "这一集已经有字幕了")
    if not _transcribe_available():
        raise HTTPException(503, "这里没有配置语音转写（只在线上可用）")
    transcribe.start(con, book_id)
    return {"ok": True}


# ---- uploads on this computer (online the Worker answers these paths and writes to R2 instead) ---------
UPLOADS = DATA / "media" / "upload"
PART_SIZE = 20 * 1024 * 1024


class UploadStart(BaseModel):
    name: str
    size: int
    type: str | None = None


class UploadRef(BaseModel):
    key: str
    uploadId: str
    parts: list[dict] | None = None


_MEDIA_EXT = {".m4a", ".mp3", ".aac", ".ogg", ".opus", ".wav", ".mp4", ".m4v", ".webm", ".mov"}


def _upload_dir(upload_id: str) -> Path:
    if not upload_id.isalnum() or len(upload_id) != 32:
        raise HTTPException(404, "没有这个上传")
    return DATA / "media" / "parts" / upload_id


@app.get("/api/upload/config")
def upload_config():
    return {"backend": "local", "voice": False, "partSize": PART_SIZE}


@app.post("/api/upload/create")
def upload_create(body: UploadStart):
    ext = Path(body.name).suffix.lower()
    if ext not in _MEDIA_EXT:
        raise HTTPException(422, f"不支持的文件类型 {ext or '（无扩展名）'}")
    uid = uuid.uuid4().hex
    key = f"{media.UPLOAD_PREFIX}{uuid.uuid4().hex}{ext}"
    d = _upload_dir(uid)
    d.mkdir(parents=True)
    (d / "key").write_text(key)   # complete must use the key issued here
    return {"key": key, "uploadId": uid, "partSize": PART_SIZE}


@app.put("/api/upload/part")
async def upload_part(request: Request, key: str, uploadId: str, part: int):
    d = _upload_dir(uploadId)
    if not (d / "key").is_file() or (d / "key").read_text() != key or not 1 <= part <= 10000:
        raise HTTPException(404, "没有这个上传")
    tmp = d / f"{part}.tmp"
    n = 0
    with tmp.open("wb") as f:
        async for chunk in request.stream():
            n += len(chunk)
            if n > PART_SIZE * 2:
                raise HTTPException(413, "分片太大")
            f.write(chunk)
    try:
        tmp.replace(d / f"{part}.part")
    except FileNotFoundError:   # aborted while this part was arriving
        raise HTTPException(404, "没有这个上传")
    return {"partNumber": part, "etag": f"{part}-{n}"}


@app.post("/api/upload/complete")
def upload_complete(body: UploadRef):
    d = _upload_dir(body.uploadId)
    if not (d / "key").is_file() or (d / "key").read_text() != body.key:
        raise HTTPException(404, "没有这个上传")
    key = body.key
    nums = sorted(int(p["partNumber"]) for p in body.parts or [])
    if not nums or nums != list(range(1, len(nums) + 1)) or any(not (d / f"{i}.part").is_file() for i in nums):
        raise HTTPException(409, "分片不完整")
    UPLOADS.mkdir(parents=True, exist_ok=True)
    out = UPLOADS / key[len(media.UPLOAD_PREFIX):]
    with out.open("wb") as f:
        for i in nums:
            with (d / f"{i}.part").open("rb") as src:
                shutil.copyfileobj(src, f)
    shutil.rmtree(d, ignore_errors=True)
    return {"key": key, "size": out.stat().st_size}


@app.post("/api/upload/abort")
def upload_abort(body: UploadRef):
    shutil.rmtree(_upload_dir(body.uploadId), ignore_errors=True)
    return {"ok": True}


@app.post("/api/voice/transcribe")
def voice_transcribe_local():
    raise HTTPException(501, "语音转文字只在线上可用；可以用 iPhone 键盘上的麦克风或 Windows 的 Win+H 听写")


class Text(BaseModel):
    text: str


@app.post("/api/voice/simplify")
def voice_simplify(body: Text):
    """Speech recognition sometimes answers in traditional characters; the note box shows simplified."""
    return {"text": media.to_simplified(body.text[:20000])}


# ---- my notes ------------------------------------------------------------------------------------------
class NoteIn(BaseModel):
    body: str
    book_id: int | None = None
    concept_id: int | None = None
    t_start: float | None = None
    quote: str | None = None
    stance: str | None = None
    tags: list[str] | None = None
    origin: str = "typed"
    voice_key: str | None = None


class NoteEdit(BaseModel):
    body: str | None = None
    stance: str | None = None
    tags: list[str] | None = None
    reason: str | None = None


def _note_or_404(note_id: int) -> dict:
    try:
        return notes.get(con, note_id)
    except KeyError:
        raise HTTPException(404, "没有这条想法")


@app.get("/api/notes")
def notes_list(q: str = "", book_id: int | None = None, stance: str | None = None, deleted: bool = False):
    return notes.search(con, q, book_id, stance, deleted)


@app.get("/api/notes/export.md", response_class=PlainTextResponse)
def notes_export(q: str = "", book_id: int | None = None, stance: str | None = None):
    items = notes.search(con, q, book_id, stance, False, limit=100000)
    return PlainTextResponse(notes.to_markdown(items), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=my-notes.md"})


@app.post("/api/notes")
def notes_create(body: NoteIn):
    try:
        return notes.create(con, body.body, book_id=body.book_id, concept_id=body.concept_id, t_start=body.t_start,
                            quote=body.quote, stance=body.stance, tags=body.tags, origin=body.origin,
                            voice_key=media.safe_key(body.voice_key) if body.voice_key else None)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/notes/{note_id}")
def notes_get(note_id: int):
    return _note_or_404(note_id)


@app.patch("/api/notes/{note_id}")
def notes_edit(note_id: int, body: NoteEdit):
    _note_or_404(note_id)
    d = body.model_dump(exclude_unset=True)
    try:
        return notes.update(con, note_id, body=d.get("body"), stance=d["stance"] if "stance" in d else "__keep__",
                            tags=d.get("tags"), reason=d.get("reason"))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/notes/{note_id}/delete")
def notes_delete(note_id: int):
    _note_or_404(note_id)
    return notes.set_deleted(con, note_id, True)


@app.post("/api/notes/{note_id}/restore")
def notes_restore(note_id: int):
    _note_or_404(note_id)
    return notes.set_deleted(con, note_id, False)


# ---- reading records (highlights, comments, thoughts, favourites, questions) --------------------------------
class AnnotationIn(BaseModel):
    kind: str
    anchor: dict
    quote: str = ""
    book_id: int | None = None
    doc_path: str | None = None
    color: str | None = None
    text: str | None = None
    tags: list[str] | None = None
    page: int | None = None
    chapter_id: int | None = None
    client_id: str | None = None


class AnnotationEdit(BaseModel):
    color: str | None = None
    kind: str | None = None
    tags: list[str] | None = None
    text: str | None = None
    resolved: bool | None = None
    anchor: dict | None = None
    status: str | None = None
    base_version: int | None = None


def _annotation_or_404(ann_id: int) -> dict:
    try:
        return annotations.get(con, ann_id)
    except KeyError:
        raise HTTPException(404, "没有这条记录")


@app.get("/api/annotations")
def annotations_list(q: str = "", kind: str | None = None, tag: str | None = None, book_id: int | None = None,
                     color: str | None = None, open_questions: bool = False, doc_path: str | None = None,
                     client_id: str | None = None):
    if client_id is not None:   # a device asking what became of a record it queued
        r = con.execute("SELECT id FROM annotations WHERE client_id=?", (client_id[:80],)).fetchone()
        return [annotations.get(con, r["id"])] if r else []
    if doc_path is not None:
        return annotations.for_source(con, doc_path=doc_path)
    return annotations.search(con, q, kind, tag, book_id, color, open_questions)


@app.get("/api/books/{book_id}/annotations")
def annotations_for_book(book_id: int):
    return annotations.for_source(con, book_id=book_id)


@app.get("/api/annotations/export.md", response_class=PlainTextResponse)
def annotations_export_md(book_id: int | None = None, doc_path: str | None = None):
    items = (annotations.for_source(con, doc_path=doc_path) if doc_path
             else annotations.search(con, book_id=book_id, limit=None))
    items.sort(key=lambda a: (a["source_title"] or "", a.get("page") or 0, a["id"]))
    return PlainTextResponse(annotations.to_markdown(items), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=reading-records.md"})


@app.get("/api/annotations/export.json")
def annotations_export_json():
    return JSONResponse(annotations.search(con, limit=None),
                        headers={"Content-Disposition": "attachment; filename=reading-records.json"})


@app.post("/api/annotations")
def annotations_create(body: AnnotationIn):
    try:
        out = annotations.create(con, **body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))
    records.index_later(con)   # meaning search: embed it in the background
    return out


@app.patch("/api/annotations/{ann_id}")
def annotations_edit(ann_id: int, body: AnnotationEdit):
    _annotation_or_404(ann_id)
    try:
        out = annotations.update(con, ann_id, **body.model_dump(exclude_unset=True))
    except annotations.AnnotationConflict as e:
        raise HTTPException(409, str(e))
    except ValueError as e:   # AnnotationError, NoteError (too long…)
        raise HTTPException(422, str(e))
    records.index_later(con)
    return out


class AiRun(BaseModel):
    task: str
    book_id: int | None = None
    doc_path: str | None = None
    quote: str = ""
    question: str = ""
    page: int | None = None
    anchor: dict | None = None
    annotation_id: int | None = None
    confirm: bool = False            # the learner agreed to go over today's cap
    tz_offset: int | None = None     # the browser's getTimezoneOffset(), for where "today" starts


@app.post("/api/ai/run")
def ai_run(body: AiRun):
    """AI 阅读助手: starts a run and returns it at once (status running); poll GET /api/ai/{id}."""
    try:
        return assistant.start(con, llm(), **body.model_dump(exclude={"tz_offset"}), tz_offset_min=body.tz_offset)
    except assistant.BudgetExceeded as e:
        raise HTTPException(402, str(e))
    except assistant.AssistantError as e:
        raise HTTPException(422, str(e))


@app.get("/api/ai/budget")
def ai_budget(tz_offset: int | None = None):
    return assistant.budget(con, tz_offset)


@app.get("/api/ai")
def ai_list(book_id: int | None = None, doc_path: str | None = None, saved: bool = False):
    return assistant.listing(con, book_id, doc_path, saved_only=saved)


def _ai_or_404(out_id: int) -> dict:
    try:
        return assistant.get(con, out_id)
    except KeyError:
        raise HTTPException(404, "没有这条 AI 结果")


@app.get("/api/ai/{out_id}")
def ai_get(out_id: int):
    return _ai_or_404(out_id)


@app.post("/api/ai/{out_id}/save")
def ai_save(out_id: int, saved: bool = True):
    _ai_or_404(out_id)
    try:
        return assistant.set_saved(con, out_id, saved)
    except assistant.AssistantError as e:
        raise HTTPException(409, str(e))


@app.post("/api/ai/{out_id}/delete")
def ai_delete(out_id: int):
    _ai_or_404(out_id)
    return assistant.delete(con, out_id)


@app.get("/api/knowledge/search")
def knowledge_search(q: str = "", kind: str | None = None, color: str | None = None, tag: str | None = None,
                     book_id: int | None = None, doc_path: str | None = None, open_questions: bool = False):
    """我的知识库: the learner's records by words and by meaning, each with where it came from."""
    return records.search(con, q[:200], kind, color, tag, book_id, doc_path, open_questions)


@app.get("/api/knowledge/sources")
def knowledge_sources():
    return records.sources(con)


@app.get("/api/archive")
def archive(book_id: int | None = None, doc_path: str | None = None):
    """阅读档案 of one book (book_id) or 个人成长 document (doc_path)."""
    if (book_id is None) == (doc_path is None):
        raise HTTPException(422, "要指明是哪本书或哪篇文档")
    try:
        out = records.archive(con, book_id=book_id, doc_path=doc_path)
    except records.NoSuchSource:
        raise HTTPException(404, "没有这本书")
    out["ai"] = assistant.listing(con, book_id, doc_path, saved_only=True)   # AI 分析, kept apart from the records
    return out


@app.post("/api/annotations/{ann_id}/delete")
def annotations_delete(ann_id: int):
    _annotation_or_404(ann_id)
    return annotations.set_deleted(con, ann_id, True)


@app.post("/api/annotations/{ann_id}/restore")
def annotations_restore(ann_id: int):
    _annotation_or_404(ann_id)
    return annotations.set_deleted(con, ann_id, False)


_MEDIA_HEADERS = {"Cache-Control": "private, max-age=86400", "Accept-Ranges": "bytes"}


@app.get("/media/{key:path}", include_in_schema=False)
def media_file(key: str):
    """Local playback: the episode's file straight from disk. Starlette's FileResponse answers Range requests
    with 206 (seeking fetches only the needed bytes). Online, the Worker serves this path from R2 instead."""
    r = con.execute("SELECT media_path, media_mime FROM books WHERE media_key=?", (key,)).fetchone()
    if not r:
        raise HTTPException(404, "没有这个媒体文件")
    path = Path(r["media_path"] or "")
    if not r["media_path"] or not path.is_file():
        raise HTTPException(404, "这台电脑上找不到这一集的音频文件")
    return FileResponse(path, media_type=r["media_mime"] or "application/octet-stream", headers=_MEDIA_HEADERS)


@app.get("/{path:path}", response_class=HTMLResponse, include_in_schema=False)
def spa(path: str):
    """Client-side routes (e.g. /library/3) all load the single-page app."""
    if path.startswith(("api/", "media/")):
        raise HTTPException(404)
    f = (DIST / path).resolve()
    if path and f.is_file() and DIST.resolve() in f.parents:   # manifest, icons: files at the root of the build
        return FileResponse(f, headers={"Cache-Control": "max-age=3600"})
    return _index()
