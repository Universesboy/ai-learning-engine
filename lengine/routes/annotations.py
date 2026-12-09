"""Reading records: highlights, comments, thoughts, favourites and questions on a book or episode, their exports, and the archive."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from .. import annotations, assistant, records
from .. import api as core

router = APIRouter()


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
        return annotations.get(core.con, ann_id)
    except KeyError:
        raise HTTPException(404, "没有这条记录")


@router.get("/api/annotations")
def annotations_list(q: str = "", kind: str | None = None, tag: str | None = None, book_id: int | None = None,
                     color: str | None = None, open_questions: bool = False, doc_path: str | None = None,
                     client_id: str | None = None):
    if client_id is not None:   # a device asking what became of a record it queued
        r = core.con.execute("SELECT id FROM annotations WHERE client_id=?", (client_id[:80],)).fetchone()
        return [annotations.get(core.con, r["id"])] if r else []
    if doc_path is not None:
        return annotations.for_source(core.con, doc_path=doc_path)
    return annotations.search(core.con, q, kind, tag, book_id, color, open_questions)


@router.get("/api/books/{book_id}/annotations")
def annotations_for_book(book_id: int):
    return annotations.for_source(core.con, book_id=book_id)


@router.get("/api/annotations/export.md", response_class=PlainTextResponse)
def annotations_export_md(book_id: int | None = None, doc_path: str | None = None):
    items = (annotations.for_source(core.con, doc_path=doc_path) if doc_path
             else annotations.search(core.con, book_id=book_id, limit=None))
    items.sort(key=lambda a: (a["source_title"] or "", a.get("page") or 0, a["id"]))
    return PlainTextResponse(annotations.to_markdown(items), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=reading-records.md"})


@router.get("/api/annotations/export.json")
def annotations_export_json():
    return JSONResponse(annotations.search(core.con, limit=None),
                        headers={"Content-Disposition": "attachment; filename=reading-records.json"})


@router.post("/api/annotations")
def annotations_create(body: AnnotationIn):
    try:
        out = annotations.create(core.con, **body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))
    records.index_later(core.con)   # meaning search: embed it in the background
    return out


@router.patch("/api/annotations/{ann_id}")
def annotations_edit(ann_id: int, body: AnnotationEdit):
    _annotation_or_404(ann_id)
    try:
        out = annotations.update(core.con, ann_id, **body.model_dump(exclude_unset=True))
    except annotations.AnnotationConflict as e:
        raise HTTPException(409, str(e))
    except ValueError as e:   # AnnotationError, NoteError (too long…)
        raise HTTPException(422, str(e))
    records.index_later(core.con)
    return out


@router.get("/api/archive")
def archive(book_id: int | None = None, doc_path: str | None = None):
    """阅读档案 of one book (book_id) or 个人成长 document (doc_path)."""
    if (book_id is None) == (doc_path is None):
        raise HTTPException(422, "要指明是哪本书或哪篇文档")
    try:
        out = records.archive(core.con, book_id=book_id, doc_path=doc_path)
    except records.NoSuchSource:
        raise HTTPException(404, "没有这本书")
    out["ai"] = assistant.listing(core.con, book_id, doc_path, saved_only=True)   # AI 分析, kept apart from the records
    return out


@router.post("/api/annotations/{ann_id}/delete")
def annotations_delete(ann_id: int):
    _annotation_or_404(ann_id)
    return annotations.set_deleted(core.con, ann_id, True)


@router.post("/api/annotations/{ann_id}/restore")
def annotations_restore(ann_id: int):
    _annotation_or_404(ann_id)
    return annotations.set_deleted(core.con, ann_id, False)
