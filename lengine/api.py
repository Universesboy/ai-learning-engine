"""HTTP API + single-page dashboard. Run: uvicorn lengine.api:app --port 8000"""
from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (annotations, assistant, crossbook, daily, dashboard, db, insights, knowledge, maintenance, mastery, media, notes, pipeline, recall, records,
               practice, profile, relations, teacher, visuals)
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


def _book_or_404(book_id: int) -> None:
    if not con.execute("SELECT 1 FROM books WHERE id=?", (book_id,)).fetchone():
        raise HTTPException(404, "book not found")


# ---- routes that live in lengine/routes/ ---------------------------------------------------------------
# Route modules read `con`, `llm()` and `runner` from this module as `core.<name>`, so each is imported here,
# after those exist, and included at the place its routes used to be (the first matching route answers).
from .routes import books as books_routes  # noqa: E402  books, processing jobs, the reader
app.include_router(books_routes.router)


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


# UPLOADS stays here because it follows ENGINE_DATA, which tests change by reloading this module.
UPLOADS = DATA / "media" / "upload"
from .routes import articles as article_routes, growth as growth_routes, media as media_routes, upload as upload_routes  # noqa: E402
app.include_router(growth_routes.router)
app.include_router(media_routes.router)
app.include_router(upload_routes.router)
app.include_router(article_routes.router)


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
