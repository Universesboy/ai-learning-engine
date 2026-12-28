"""HTTP API + single-page dashboard. Run: uvicorn lengine.api:app --port 8000"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from . import clock, dashboard, db, maintenance, pipeline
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


class LearnerZone:
    """Each request's X-TZ-Offset (the browser's getTimezoneOffset) is the learner's zone while it runs (clock.py)."""
    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        value = next((v.decode("latin-1") for k, v in scope.get("headers") or [] if k == clock.HEADER.encode()), None)
        token = clock.set_offset(value)
        try:
            await self.inner(scope, receive, send)
        finally:
            clock.reset(token)


app.add_middleware(LearnerZone)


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


# UPLOADS stays here because it follows ENGINE_DATA, which tests change by reloading this module.
UPLOADS = DATA / "media" / "upload"
from .routes import (ai as ai_routes, annotations as annotations_routes, articles as article_routes,  # noqa: E402
                     growth as growth_routes, links as links_routes, media as media_routes, notes as notes_routes,
                     search as search_routes, study as study_routes, upload as upload_routes)
for _part in (study_routes, links_routes, growth_routes, media_routes, upload_routes, article_routes, notes_routes,
              ai_routes, annotations_routes, search_routes):          # routes are matched in this order (first match answers)
    app.include_router(_part.router)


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
