"""Studying: concept maps, lessons and tutor sessions, questions and answers, visuals, review, insights and the learner profile."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import daily, db, feedback, insights, knowledge, listened, mastery, media, practice, profile, recall, records, relations, teacher, visuals
from .. import api as core

router = APIRouter()


class Reply(BaseModel):
    message: str


class Answer(BaseModel):
    response: str
    confidence: int | None = None  # 1 unsure, 2 somewhat, 3 sure


class NextReview(BaseModel):
    skip: list[int] = []
    skip_records: list[int] = []
    warm: list[int] | None = None      # a warm-up round: these concepts instead of today's queue


class RecordReview(BaseModel):
    rating: str
    reflection: str = ""
    resolved: bool = False
    client_id: str | None = None


@router.post("/api/chapters/{chapter_id}/map")
def build_map(chapter_id: int):
    return {"concepts": knowledge.build_chapter_map(core.con, core.llm(), chapter_id)}


@router.get("/api/concepts/{concept_id}")
def concept(concept_id: int):
    r = core.con.execute("SELECT c.*, b.title AS book_title, b.source_type, ch.title AS chapter_title FROM concepts c "
                    "JOIN books b ON b.id=c.book_id LEFT JOIN chapters ch ON ch.id=c.chapter_id WHERE c.id=?",
                    (concept_id,)).fetchone()
    if not r:
        raise HTTPException(404, "concept not found")
    c = dict(r)
    c["requires"] = db.rows(core.con.execute("SELECT c.id, c.name FROM prerequisites p JOIN concepts c ON c.id=p.requires_id "
                                        "WHERE p.concept_id=?", (concept_id,)))
    c["required_by"] = db.rows(core.con.execute("SELECT c.id, c.name FROM prerequisites p JOIN concepts c ON c.id=p.concept_id "
                                           "WHERE p.requires_id=?", (concept_id,)))
    c["attempts"] = db.rows(core.con.execute("SELECT a.created_at, a.score, a.error_type, a.feedback, a.confidence, COALESCE(a.dim, q.dim, q.level) level, q.prompt "
                                        "FROM attempts a JOIN questions q ON q.id=a.question_id WHERE a.concept_id=? "
                                        "ORDER BY a.id DESC LIMIT 20", (concept_id,)))
    c["progress"] = practice.concept_progress(core.con, concept_id)
    c["artifacts"] = db.rows(core.con.execute("SELECT id, kind, meta FROM artifacts WHERE concept_id=?", (concept_id,)))
    c["relations"] = relations.for_concept(core.con, concept_id)
    if c["source_type"] in media.SOURCE_TYPES:  # "第几分第几秒": each cited page's start in the episode
        times = media.page_times(core.con, c["book_id"])
        c["cites"] = [{"page": p, "t": times.get(p)} for p in json.loads(c["pages"] or "[]")]
    return c


@router.post("/api/concepts/{concept_id}/lesson")
def lesson(concept_id: int):
    return teacher.start_lesson(core.con, core.llm(), concept_id)


@router.post("/api/sessions/{session_id}/reply")
def reply(session_id: int, body: Reply):
    return teacher.respond(core.con, core.llm(), session_id, body.message)


@router.post("/api/concepts/{concept_id}/questions")
def questions(concept_id: int, dims: str | None = None):
    """One question per dimension (all five by default, or e.g. ?dims=explain,apply); open ones are reused."""
    want = [d for d in (dims or "").split(",") if d in mastery.DIMS] or None
    return [practice.public(q) for q in practice.questions_for(core.con, core.llm, concept_id, want)]


@router.post("/api/questions/{question_id}/answer")
def answer(question_id: int, body: Answer):
    q = core.con.execute("SELECT qtype FROM questions WHERE id=?", (question_id,)).fetchone()
    if not q:
        raise HTTPException(404, "这道题已经不在了，刷新一下再继续")
    needs_llm = q["qtype"] not in ("single_choice", "true_false", "fill_in")
    return practice.grade(core.con, core.llm() if needs_llm else None, question_id, body.response, body.confidence)


class QuestionFeedback(BaseModel):
    kind: str | None = None      # too_easy / wrong / unhelpful; None takes it back


@router.post("/api/questions/{question_id}/feedback")
def question_feedback(question_id: int, body: QuestionFeedback):
    """The learner's word on the question itself; a faulty one stops counting (see feedback.py)."""
    try:
        feedback.save(core.con, question_id, body.kind)
    except KeyError:
        raise HTTPException(404, "question not found")
    except ValueError as e:
        raise HTTPException(422, str(e))
    cid = core.con.execute("SELECT concept_id FROM questions WHERE id=?", (question_id,)).fetchone()[0]
    return {"kind": body.kind, "status": practice.concept_progress(core.con, cid)}


@router.post("/api/concepts/{concept_id}/visual")
def visual(concept_id: int, kind: str = "interactive_sim"):
    if kind == "manim":
        return visuals.manim_animation(core.con, core.llm(), concept_id, str(core.DATA / "artifacts"))
    return visuals.interactive_page(core.con, core.llm(), concept_id, str(core.DATA / "artifacts"))


@router.get("/api/artifacts/{artifact_id}")
def artifact(artifact_id: int):
    r = core.con.execute("SELECT path FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
    if not r or not r["path"]:
        raise HTTPException(404)
    p = Path(r["path"])
    if not p.exists():  # database copied from another machine: look in this machine's artifacts folder
        p = core.DATA / "artifacts" / p.name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@router.get("/api/review/due")
def due():
    from .. import review
    return review.due_cards(core.con)


@router.get("/api/review/today")
def review_today():
    return {**daily.today(core.con), "listened": listened.waiting(core.con)}


@router.get("/api/review/warmup")
def review_warmup(skip: str = ""):
    """A few concepts never practised, to start with when nothing is due. skip: ids already offered."""
    return daily.warmup(core.con, [int(x) for x in skip.split(",") if x.isdigit()][:500])


@router.post("/api/review/next")
def review_next(body: NextReview):
    return daily.next_item(core.con, core.llm, body.skip, skip_records=body.skip_records, warm=body.warm)


@router.post("/api/review/record/{ann_id}")
def review_record(ann_id: int, body: RecordReview):
    """回顾 one of the learner's records: how well they remember it, and how they see it now (kept as a new 想法)."""
    try:
        out = recall.answer(core.con, ann_id, body.rating, body.reflection[:4000], body.resolved,
                            client_id=(body.client_id or "")[:60] or None)
    except KeyError:
        raise HTTPException(404)
    except recall.RecallError as e:
        raise HTTPException(422, str(e))
    if out["reflection_id"]:
        records.index_later(core.con)
    return out


@router.get("/api/insights")
def get_insights():
    """Learning insights from the learner's own answers; sections without enough data say how much is missing."""
    return insights.build(core.con)


class ProfilePatch(BaseModel):
    preferred_style: str | None = None
    hide_pair: list[int] | None = None
    show_pair: list[int] | None = None
    note: str | None = None


@router.get("/api/profile")
def get_profile():
    return profile.build(core.con)


@router.patch("/api/profile")
def patch_profile(body: ProfilePatch):
    if body.preferred_style not in (None, "", *profile.STYLES):
        raise HTTPException(400, "unknown style")
    for pair in (body.hide_pair, body.show_pair):
        if pair is not None and len(pair) != 2:
            raise HTTPException(400, "a pair is two concept ids")
    profile.update(core.con, body.preferred_style, body.hide_pair, body.show_pair, body.note)
    return profile.build(core.con)
