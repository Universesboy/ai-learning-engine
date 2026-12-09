"""My notes: free-standing notes, their export, delete and restore."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from .. import media, notes
from .. import api as core

router = APIRouter()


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
        return notes.get(core.con, note_id)
    except KeyError:
        raise HTTPException(404, "没有这条想法")


@router.get("/api/notes")
def notes_list(q: str = "", book_id: int | None = None, stance: str | None = None, deleted: bool = False):
    return notes.search(core.con, q, book_id, stance, deleted)


@router.get("/api/notes/export.md", response_class=PlainTextResponse)
def notes_export(q: str = "", book_id: int | None = None, stance: str | None = None):
    items = notes.search(core.con, q, book_id, stance, False, limit=100000)
    return PlainTextResponse(notes.to_markdown(items), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=my-notes.md"})


@router.post("/api/notes")
def notes_create(body: NoteIn):
    try:
        return notes.create(core.con, body.body, book_id=body.book_id, concept_id=body.concept_id, t_start=body.t_start,
                            quote=body.quote, stance=body.stance, tags=body.tags, origin=body.origin,
                            voice_key=media.safe_key(body.voice_key) if body.voice_key else None)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.get("/api/notes/{note_id}")
def notes_get(note_id: int):
    return _note_or_404(note_id)


@router.patch("/api/notes/{note_id}")
def notes_edit(note_id: int, body: NoteEdit):
    _note_or_404(note_id)
    d = body.model_dump(exclude_unset=True)
    try:
        return notes.update(core.con, note_id, body=d.get("body"), stance=d["stance"] if "stance" in d else "__keep__",
                            tags=d.get("tags"), reason=d.get("reason"))
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.post("/api/notes/{note_id}/delete")
def notes_delete(note_id: int):
    _note_or_404(note_id)
    return notes.set_deleted(core.con, note_id, True)


@router.post("/api/notes/{note_id}/restore")
def notes_restore(note_id: int):
    _note_or_404(note_id)
    return notes.set_deleted(core.con, note_id, False)
