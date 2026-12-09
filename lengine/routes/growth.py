"""个人成长: the growth map files, and goals, skills, projects, tasks, reading reviews and the journal."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel

from .. import growth, growth_assess, growth_import as growth_md, growth_related, growth_store, notes
from .. import api as core

router = APIRouter()


@router.get("/api/growth")
def growth_tree():
    """Personal growth notes (Markdown kept by another Claude project), grouped for the page's tabs."""
    return growth.tree(core.DATA / "growth")


@router.get("/api/growth/file")
def growth_file(path: str):
    try:
        return growth.read(core.DATA / "growth", path)
    except growth.GrowthError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError:
        raise HTTPException(404, "没有这个文件")


@router.post("/api/growth/import")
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
        saved = growth.save(core.DATA / "growth", uploads, skipped)
    except growth.GrowthError as e:
        raise HTTPException(400, str(e))
    return {"saved": saved, "skipped": len(skipped), "skipped_names": skipped[:20], **growth.tree(core.DATA / "growth")}


# ---- 个人成长 data (goals, skills, projects, reading reviews) ------------------------------------------------
def _g(fn, *args, **kw):
    """Runs a growth_store call, turning its errors into the status codes the page shows."""
    try:
        return fn(*args, **kw)
    except growth_store.GrowthDataError as e:
        raise HTTPException(422, str(e))
    except KeyError:
        raise HTTPException(404, "没有这条记录")


GROWTH_ENTITIES = ("goal", "skill", "project", "task", "review", "resource")


@router.get("/api/growth/data")
def growth_data(archived: bool = False):
    return growth_store.snapshot(core.con, archived)


@router.get("/api/growth/import-md")
def growth_import_preview():
    """What the one-time move from the old Markdown files would create; nothing is written."""
    return growth_md.preview(core.con, core.DATA / "growth")


@router.post("/api/growth/import-md")
def growth_import_apply():
    return _g(growth_md.apply, core.con, core.DATA / "growth")


@router.post("/api/growth/goals")
def growth_goal_create(body: dict):
    return _g(growth_store.create_goal, core.con, body)


@router.patch("/api/growth/goals/{goal_id}")
def growth_goal_update(goal_id: int, body: dict):
    return _g(growth_store.update_goal, core.con, goal_id, body)


@router.post("/api/growth/skills")
def growth_skill_create(body: dict):
    return _g(growth_store.create_skill, core.con, body)


@router.get("/api/growth/skills/{skill_id}")
def growth_skill(skill_id: int):
    return _g(growth_store.skill, core.con, skill_id)


@router.patch("/api/growth/skills/{skill_id}")
def growth_skill_update(skill_id: int, body: dict):
    return _g(growth_store.update_skill, core.con, skill_id, body)


class Assessment(BaseModel):
    level: int
    evidence_type: str
    evidence_kind: str | None = None
    evidence_id: int | None = None
    note: str | None = None
    assessed_on: str | None = None


@router.post("/api/growth/skills/{skill_id}/assess")
def growth_skill_assess(skill_id: int, body: Assessment):
    """A confirmed assessment by the learner (an AI proposal reaches here only through the learner's OK)."""
    return _g(growth_store.assess, core.con, skill_id, body.level, body.evidence_type, evidence_kind=body.evidence_kind,
              evidence_id=body.evidence_id, note=body.note, assessed_on=body.assessed_on)


class SuggestionAnswer(BaseModel):
    action: str
    level: int | None = None
    today: str | None = None   # the learner's own date (YYYY-MM-DD): the accepted level is dated by it


@router.post("/api/growth/suggestions/{suggestion_id}/decide")
def growth_suggestion_decide(suggestion_id: int, body: SuggestionAnswer):
    """The learner's answer to an AI level proposal: accept (as proposed, or with their own level) or dismiss."""
    return _g(growth_assess.decide, core.con, suggestion_id, body.action, body.level, body.today)


@router.post("/api/growth/resources")
def growth_resource_create(body: dict):
    return _g(growth_store.create_resource, core.con, body)


@router.patch("/api/growth/resources/{resource_id}")
def growth_resource_update(resource_id: int, body: dict):
    return _g(growth_store.update_resource, core.con, resource_id, body)


@router.post("/api/growth/projects")
def growth_project_create(body: dict):
    return _g(growth_store.create_project, core.con, body)


@router.get("/api/growth/projects/{project_id}")
def growth_project(project_id: int):
    return _g(growth_store.project, core.con, project_id)


@router.patch("/api/growth/projects/{project_id}")
def growth_project_update(project_id: int, body: dict):
    return _g(growth_store.update_project, core.con, project_id, body)


@router.post("/api/growth/projects/{project_id}/tasks")
def growth_task_create(project_id: int, body: dict):
    return _g(growth_store.add_task, core.con, project_id, body)


@router.patch("/api/growth/tasks/{task_id}")
def growth_task_update(task_id: int, body: dict):
    return _g(growth_store.update_task, core.con, task_id, body)


@router.post("/api/growth/projects/{project_id}/results")
def growth_result_create(project_id: int, body: dict):
    return _g(growth_store.add_result, core.con, project_id, body)


@router.get("/api/growth/reviews")
def growth_reviews(q: str = "", domain: str | None = None):
    return growth_store.list_reviews(core.con, q, domain)


class ReviewCreate(BaseModel):
    book_id: int | None = None     # an existing book or article
    title: str | None = None       # ... or a new article: title, link, author, the text read (often an excerpt)
    url: str | None = None
    author: str | None = None
    text: str | None = None
    read_on: str | None = None
    domain: str | None = None
    topic: str | None = None


@router.post("/api/growth/reviews")
def growth_review_create(body: ReviewCreate):
    """A reading review. A new article is matched to an existing source by link or title first, so the same
    article is never created twice."""
    def run():
        book_id = body.book_id
        created = False
        fields = {k: v for k, v in (("read_on", body.read_on), ("domain", body.domain), ("topic", body.topic)) if v is not None}
        growth_store.check_review_fields(fields)  # a bad date must not leave a new article behind
        if book_id is None:
            src = growth_store.add_article(core.con, core.DATA, title=body.title or "", url=body.url, author=body.author, text=body.text)
            book_id, created = src["book_id"], src["created"]
        return {**growth_store.create_review(core.con, book_id, fields), "source_created": created}
    return _g(run)


@router.get("/api/growth/reviews/{review_id}")
def growth_review(review_id: int):
    return _g(growth_store.review, core.con, review_id)


@router.patch("/api/growth/reviews/{review_id}")
def growth_review_update(review_id: int, body: dict):
    return _g(growth_store.update_review, core.con, review_id, body)


class ReviewNote(BaseModel):
    body: str
    kind: str = "note"         # note (我的笔记) or reflection (我的思考)
    title: str | None = None
    tags: list[str] = []


@router.post("/api/growth/reviews/{review_id}/notes")
def growth_review_note(review_id: int, body: ReviewNote):
    def run():
        try:
            return growth_store.add_review_note(core.con, review_id, body.body, body.kind, body.title, body.tags)
        except notes.NoteError as e:
            raise growth_store.GrowthDataError(str(e))
    return _g(run)


class RelatedDecision(BaseModel):
    other_id: int
    action: str                # accept or dismiss
    mine: dict | None = None   # {kind, id} of the text on this reading's side
    theirs: dict | None = None


@router.get("/api/growth/reviews/{review_id}/related")
def growth_review_related(review_id: int):
    """Other readings with a note or highlight close to one of this reading's (local embedding model, no paid AI)."""
    return _g(growth_related.suggest, core.con, review_id)


@router.post("/api/growth/reviews/{review_id}/related")
def growth_review_related_decide(review_id: int, body: RelatedDecision):
    return _g(growth_related.decide, core.con, review_id, body.other_id, body.action, body.mine, body.theirs)


class JournalEntry(BaseModel):
    body: str
    title: str | None = None
    tags: list[str] = []
    kind: str = "journal"      # journal or weekly


@router.post("/api/growth/journal")
def growth_journal(body: JournalEntry):
    def run():
        try:
            return growth_store.add_journal(core.con, body.body, body.title, body.tags, body.kind)
        except notes.NoteError as e:
            raise growth_store.GrowthDataError(str(e))
    return _g(run)


@router.get("/api/growth/journal")
def growth_journal_list(kind: str = "journal", q: str = "", tag: str | None = None):
    return _g(growth_store.list_journal, core.con, kind, q, tag)


@router.get("/api/growth/week")
def growth_week(start: str, tz: int = 0):
    """What the records show for the week starting on this Monday; tz is the browser's offset from UTC in minutes."""
    return _g(growth_store.week_evidence, core.con, start, tz)


class GrowthLink(BaseModel):
    a_kind: str
    a_id: int
    b_kind: str
    b_id: int
    type: str = "related"
    note: str | None = None


@router.post("/api/growth/links")
def growth_link(body: GrowthLink):
    return _g(growth_store.link, core.con, body.a_kind, body.a_id, body.b_kind, body.b_id, body.type, body.note)


@router.post("/api/growth/links/{link_id}/delete")
def growth_unlink(link_id: int):
    _g(growth_store.unlink, core.con, link_id)
    return {"ok": True}


class Flag(BaseModel):
    on: bool = True


@router.post("/api/growth/{entity}/{row_id}/archive")
def growth_archive(entity: str, row_id: int, body: Flag):
    return _g(growth_store.set_archived, core.con, entity, row_id, body.on)


@router.post("/api/growth/{entity}/{row_id}/delete")
def growth_delete(entity: str, row_id: int, body: Flag):
    """Soft delete (on=false restores); linked notes and highlights are never touched."""
    return _g(growth_store.set_deleted, core.con, entity, row_id, body.on)


@router.get("/api/growth/{entity}/{row_id}/history")
def growth_history(entity: str, row_id: int):
    if entity not in GROWTH_ENTITIES:
        raise HTTPException(404, "没有这种记录")
    return growth_store.history(core.con, entity, row_id)
