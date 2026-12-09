"""文章: the article list, filing, and imports (one article, or a Notion export)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel

from .. import articles, notion_sync
from .. import api as core

router = APIRouter()
MAX_UPLOAD = 60 * 1024 * 1024


def _a(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except articles.ArticleError as e:
        raise HTTPException(422, str(e))
    except KeyError:
        raise HTTPException(404, "没有这篇文章")


@router.get("/api/articles")
def article_list(q: str = "", kind: str | None = None, author: str | None = None, status: str | None = None,
                 deleted: bool = False, today: str | None = None):
    notion_sync.maybe_start(core.con, core.DATA)      # the automatic sync: opening the list is the trigger
    return {**articles.listing(core.con, q, kind, author, status, deleted, today), "sync": notion_sync.status(core.con)}


@router.get("/api/articles/sync")
def article_sync_status():
    return notion_sync.status(core.con)


@router.post("/api/articles/sync")
def article_sync_now():
    """Reads the Notion database now, in the background: new pages are added, nothing here is replaced."""
    if not notion_sync.configured():
        raise HTTPException(409, "还没有设置 Notion 令牌，所以不能同步")
    notion_sync.start(core.con, core.DATA)
    return notion_sync.status(core.con)


@router.get("/api/articles/due")
def article_due(today: str | None = None):
    """Predictions whose day has come and that have no verdict yet. today is the reader's own date (YYYY-MM-DD)."""
    return {"items": articles.due(core.con, today)}


class ArticleIn(BaseModel):
    title: str
    text: str = ""
    url: str | None = None
    author: str | None = None
    kinds: list[str] = []
    collected_on: str | None = None


@router.post("/api/articles")
def article_create(body: ArticleIn):
    """One article from pasted text. The same link or title returns the article already there."""
    if body.url and not body.url.strip().lower().startswith(("http://", "https://")):
        raise HTTPException(422, "链接要以 http:// 或 https:// 开头")
    r = _a(articles.save, core.con, core.DATA, body.model_dump())
    return {**_a(articles.get, core.con, r["book_id"]), "created": r["created"]}


@router.post("/api/articles/import")
async def article_import(file: UploadFile, dry_run: bool = True):
    """A Notion export (.zip), one .md / .txt, or a .json list. dry_run (default) only reports what would be
    imported; send the same file again with dry_run=false to import. No model is called."""
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "文件太大（上限 60 MB）")
    items = _a(articles.parse_upload, file.filename or "", data)
    if not items:
        raise HTTPException(422, "文件里没有找到文章")
    return _a(articles.import_items, core.con, core.DATA, items, dry_run)


@router.get("/api/articles/{book_id}")
def article_get(book_id: int):
    return _a(articles.get, core.con, book_id)


@router.patch("/api/articles/{book_id}")
def article_update(book_id: int, body: dict):
    return _a(articles.update, core.con, book_id, body)


class Flag(BaseModel):
    on: bool = True


@router.post("/api/articles/{book_id}/delete")
def article_delete(book_id: int, body: Flag):
    return _a(articles.set_deleted, core.con, book_id, body.on)


class TaskIn(BaseModel):
    key: str
    project_id: int


@router.post("/api/articles/{book_id}/tasks")
def article_task(book_id: int, body: TaskIn):
    """One of the article's next steps becomes a task of that project (the learner's click, never automatic)."""
    return _a(articles.make_task, core.con, book_id, body.key, body.project_id)


@router.post("/api/articles/{book_id}/seen-change")
def article_seen_change(book_id: int):
    return _a(articles.seen_change, core.con, book_id)
