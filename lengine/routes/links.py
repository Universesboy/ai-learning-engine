"""Connections between books: relations, the graph, link suggestions and cross-book questions."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import crossbook, dashboard, db, pipeline, relations
from .. import api as core

router = APIRouter()


class LinkRequest(BaseModel):
    book_ids: list[int]


class Question(BaseModel):
    question: str
    book_ids: list[int] | None = None


@router.get("/api/books/{book_id}/relations")
def book_relations(book_id: int):
    core._book_or_404(book_id)
    return relations.for_book(core.con, book_id)


@router.get("/api/graph")
def graph():
    return dashboard.graph(core.con)


@router.get("/api/links")
def links():
    """Relation counts plus, per book, whether it is linked yet (for the graph page's call to action)."""
    books = db.rows(core.con.execute(
        "SELECT b.id, b.title, (SELECT count(*) FROM concepts c WHERE c.book_id=b.id) concepts, "
        "(SELECT count(*) FROM vectors v JOIN concepts c ON c.id=v.owner_id AND v.kind='concept' WHERE c.book_id=b.id) embedded, "
        "(SELECT count(*) FROM chapters ch WHERE ch.book_id=b.id AND ch.summary IS NOT NULL) summarized FROM books b "
        "WHERE coalesce(b.source_type,'book')='book' OR b.id IN (SELECT book_id FROM concepts) ORDER BY b.id"))
    job = core.con.execute("SELECT id FROM jobs WHERE kind='link' ORDER BY id DESC LIMIT 1").fetchone()
    return {"stats": relations.stats(core.con), "books": books, "job": pipeline.job_view(core.con, job["id"]) if job else None}


@router.post("/api/links")
def link_books(body: LinkRequest):
    """Starts linking: embeddings are computed at once (free); the model steps wait for the cost OK."""
    ids = [b for b in body.book_ids if core.con.execute("SELECT 1 FROM concepts WHERE book_id=? LIMIT 1", (b,)).fetchone()]
    if not ids:
        raise HTTPException(400, "所选的书还没有知识点，先整理知识点再建立关联")
    if core.con.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone():
        raise HTTPException(409, "有书正在处理中，处理完再建立关联")
    core.runner.start()
    jid = core.runner.create_link_job(ids)
    return pipeline.job_view(core.con, jid)


@router.post("/api/crossbook")
def ask_crossbook(body: Question):
    q = body.question.strip()
    if len(q) < 2:
        raise HTTPException(400, "问题太短")
    return crossbook.answer(core.con, core.llm(), q, body.book_ids)


@router.get("/api/crossbook")
def crossbook_history():
    return crossbook.history(core.con)


@router.get("/api/crossbook/{qid}")
def crossbook_get(qid: int):
    r = crossbook.get(core.con, qid)
    if r is None:
        raise HTTPException(404)
    return r
