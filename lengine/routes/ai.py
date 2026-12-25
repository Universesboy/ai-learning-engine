"""AI on demand: run a task on a source, list and save its outputs, the budget, and knowledge search."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import assistant, records
from .. import api as core

router = APIRouter()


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


@router.post("/api/ai/run")
def ai_run(body: AiRun):
    """AI 阅读助手: starts a run and returns it at once (status running); poll GET /api/ai/{id}."""
    try:
        return assistant.start(core.con, core.llm(), **body.model_dump(exclude={"tz_offset"}), tz_offset_min=body.tz_offset)
    except assistant.BudgetExceeded as e:
        raise HTTPException(402, str(e))
    except assistant.AssistantError as e:
        raise HTTPException(422, str(e))


@router.get("/api/ai/budget")
def ai_budget(tz_offset: int | None = None):
    return assistant.budget(core.con, tz_offset)


@router.get("/api/ai")
def ai_list(book_id: int | None = None, doc_path: str | None = None, saved: bool = False):
    return assistant.listing(core.con, book_id, doc_path, saved_only=saved)


def _ai_or_404(out_id: int) -> dict:
    try:
        return assistant.get(core.con, out_id)
    except KeyError:
        raise HTTPException(404, "没有这条 AI 结果")


@router.get("/api/ai/{out_id}")
def ai_get(out_id: int):
    return _ai_or_404(out_id)


@router.post("/api/ai/{out_id}/save")
def ai_save(out_id: int, saved: bool = True):
    _ai_or_404(out_id)
    try:
        return assistant.set_saved(core.con, out_id, saved)
    except assistant.AssistantError as e:
        raise HTTPException(409, str(e))


@router.post("/api/ai/{out_id}/delete")
def ai_delete(out_id: int):
    _ai_or_404(out_id)
    return assistant.delete(core.con, out_id)


@router.get("/api/knowledge/search")
def knowledge_search(q: str = "", kind: str | None = None, color: str | None = None, tag: str | None = None,
                     book_id: int | None = None, doc_path: str | None = None, open_questions: bool = False,
                     semantic: bool = True):
    """我的知识库: the learner's records by words and by meaning, each with where it came from. semantic=false: only
    the words, at once (the first search by meaning loads a model, about 20 s after a start)."""
    return records.search(core.con, q[:200], kind, color, tag, book_id, doc_path, open_questions, semantic)


@router.get("/api/knowledge/sources")
def knowledge_sources():
    return records.sources(core.con)
