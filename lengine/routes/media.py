"""Podcasts and videos: the media library, its categories and topics, playlists, episodes, subtitles and transcripts."""
from __future__ import annotations

import os
import re
import shutil

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .. import assistant, dashboard, faststart, knowledge, listened, media, notes, organize, pipeline, topics, transcribe, xvideo
from .. import api as core

router = APIRouter()


# ---- podcasts and videos ------------------------------------------------------------------------------
class Progress(BaseModel):
    position: float
    duration: float | None = None
    completed: bool = False
    heard: list[tuple[float, float]] = []   # the stretches played since the player opened, jumps left out


class Takeaway(BaseModel):
    text: str


def _episode_or_404(book_id: int) -> dict:
    r = core.con.execute("SELECT * FROM books WHERE id=? AND source_type IN ('podcast','video')", (book_id,)).fetchone()
    if not r:
        raise HTTPException(404, "没有这一集")
    return dict(r)


@router.get("/api/media")
def media_list(type: str = "podcast"):
    if type not in media.SOURCE_TYPES:
        raise HTTPException(422, "type 只能是 podcast 或 video")
    return {"episodes": media.episodes(core.con, type), "series": [c["name"] for c in organize.categories(core.con) if c["name"]]}


@router.get("/api/media/search")
def media_search(q: str, type: str | None = None):
    if type is not None and type not in media.SOURCE_TYPES:
        raise HTTPException(422, "type 只能是 podcast 或 video")
    if len(q.strip()) < 2:
        return []
    return media.search(core.con, q.strip(), type)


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


@router.get("/api/media/categories")
def media_categories(type: str | None = None, everything: bool = False):
    """The learner's categories with episode counts, and what AI 整理分类 would cover (count and estimate)."""
    todo = organize.to_sort(core.con, _type_or_none(type), everything=everything)
    return {"categories": organize.categories(core.con), "to_sort": len(todo),
            "estimate_usd": organize.estimate(len(todo)), "batch": organize.BATCH,
            "suggestions": organize.suggestions(core.con, type)}


@router.post("/api/media/categories")
def media_category_create(body: CategoryName):
    return {"name": _organize(organize.create, core.con, body.name), "categories": organize.categories(core.con)}


@router.patch("/api/media/categories")
def media_category_rename(body: CategoryRename):
    r = _organize(organize.rename, core.con, body.old, body.new, body.merge)
    return {**r, "categories": organize.categories(core.con)}


@router.post("/api/media/categories/delete")
def media_category_delete(body: CategoryName):
    r = _organize(organize.delete, core.con, body.name)
    return {**r, "categories": organize.categories(core.con)}


@router.post("/api/media/categories/order")
def media_category_order(body: Names):
    organize.reorder(core.con, body.names)
    return {"categories": organize.categories(core.con)}


@router.post("/api/media/categories/suggest")
def media_category_suggest(body: Ids):
    """AI suggestions for the given episodes (the page sends one batch at a time and shows progress), or for
    the next batch of unsorted ones. Only suggestions are stored."""
    ids = body.ids if body.ids is not None else organize.to_sort(core.con, _type_or_none(body.type), everything=body.everything)
    ids = ids[:organize.BATCH]
    try:
        out = organize.suggest(core.con, core.llm(), ids)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"AI 分类失败：{str(e)[:200]}")
    return {"suggestions": out, "remaining": len(organize.to_sort(core.con, body.type, everything=body.everything))}


@router.post("/api/media/categories/accept")
def media_category_accept(body: Ids):
    n = organize.accept(core.con, body.ids, _type_or_none(body.type))
    return {"accepted": n, "categories": organize.categories(core.con)}


@router.post("/api/media/categories/dismiss")
def media_category_dismiss(body: Ids):
    organize.dismiss(core.con, body.ids or [])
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


@router.get("/api/media/topics")
def media_topics(type: str | None = None, everything: bool = False):
    """The learner's topics with counts, 来源 with counts, what AI 整理主题 would cover (count, estimate), and the
    pending proposals."""
    t = _type_or_none(type)
    todo = topics.to_sort(core.con, t, everything=everything)
    return {"topics": topics.topics(core.con), "untagged": topics.untagged(core.con), "sources": topics.sources(core.con),
            "to_sort": len(todo), "estimate_usd": topics.estimate(len(todo)), "batch": topics.BATCH,
            "suggestions": topics.suggestions(core.con, t)}


@router.post("/api/media/topics")
def media_topic_create(body: CategoryName):
    return {"name": _topics(topics.create, core.con, body.name), "topics": topics.topics(core.con)}


@router.patch("/api/media/topics")
def media_topic_rename(body: CategoryRename):
    return {**_topics(topics.rename, core.con, body.old, body.new, body.merge), "topics": topics.topics(core.con)}


@router.post("/api/media/topics/delete")
def media_topic_delete(body: CategoryName):
    return {**_topics(topics.delete, core.con, body.name), "topics": topics.topics(core.con)}


@router.post("/api/media/topics/order")
def media_topic_order(body: Names):
    topics.reorder(core.con, body.names)
    return {"topics": topics.topics(core.con)}


@router.post("/api/media/topics/tag")
def media_topic_tag(body: TopicTag):
    """Many episodes at once: add and/or remove topics (adding one an episode has changes nothing)."""
    return {**_topics(topics.tag, core.con, body.ids, body.add, body.remove), "topics": topics.topics(core.con)}


@router.put("/api/media/{book_id}/topics")
def media_topic_set(book_id: int, body: TopicSet):
    return {"topics": _topics(topics.set_topics, core.con, book_id, body.names)}


@router.post("/api/media/topics/from-source")
def media_topic_from_source(body: CategoryName):
    """A 来源 that is really a topic becomes one: its episodes get the topic and lose the source."""
    return {**_topics(topics.from_source, core.con, body.name), "topics": topics.topics(core.con)}


@router.post("/api/media/topics/suggest")
def media_topic_suggest(body: Ids):
    """AI proposals for the given episodes, or the next batch of unsorted ones (the page loops with progress)."""
    t = _type_or_none(body.type)
    since = body.since or topics.now(core.con)
    ids = body.ids if body.ids is not None else topics.to_sort(core.con, t, everything=body.everything, since=since)
    ids = ids[:topics.BATCH]
    try:
        out = topics.suggest(core.con, core.llm(), ids)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"AI 整理主题失败：{str(e)[:200]}")
    return {"suggestions": out, "since": since,
            "remaining": len(topics.to_sort(core.con, t, everything=body.everything, since=since))}


@router.post("/api/media/topics/accept")
def media_topic_accept(body: Ids):
    return {"accepted": topics.accept(core.con, body.ids, _type_or_none(body.type)), "topics": topics.topics(core.con)}


@router.post("/api/media/topics/dismiss")
def media_topic_dismiss(body: Ids):
    topics.dismiss(core.con, body.ids or [])
    return {"ok": True}


@router.post("/api/media/topics/suggested")
def media_topic_suggested(body: TopicSuggestedEdit):
    """Before accepting: rename a proposed topic in every proposal, or drop it (new=null)."""
    return _topics(topics.edit_suggested, core.con, body.old, body.new)


class PlaylistIn(BaseModel):
    name: str
    book_ids: list[int] = []


class PlaylistItem(BaseModel):
    book_id: int


class PlaylistOrder(BaseModel):
    book_ids: list[int]


@router.get("/api/playlists")
def playlists_list():
    return organize.playlists(core.con)


@router.get("/api/playlists/sources")
def source_playlists():
    """One automatic list per 来源; registered before /api/playlists/{pid} so the path is not read as an id."""
    return organize.source_playlists(core.con)


@router.get("/api/playlists/source")
def source_playlist(name: str, order: str = "new"):
    return _organize(organize.source_playlist, core.con, name, order)


@router.post("/api/playlists")
def playlist_create(body: PlaylistIn):
    pid = _organize(organize.create_playlist, core.con, body.name, body.book_ids)
    return organize.playlist(core.con, pid)


@router.get("/api/playlists/{pid}")
def playlist_detail(pid: int):
    return _organize(organize.playlist, core.con, pid)


@router.patch("/api/playlists/{pid}")
def playlist_rename(pid: int, body: PlaylistIn):
    _organize(organize.rename_playlist, core.con, pid, body.name)
    return organize.playlist(core.con, pid)


@router.post("/api/playlists/{pid}/delete")
def playlist_delete(pid: int):
    _organize(organize.delete_playlist, core.con, pid)
    return {"ok": True}


@router.post("/api/playlists/{pid}/items")
def playlist_add(pid: int, body: PlaylistItem):
    added = _organize(organize.add, core.con, pid, body.book_id)
    return {"added": added, **organize.playlist(core.con, pid)}


@router.post("/api/playlists/{pid}/items/remove")
def playlist_remove(pid: int, body: PlaylistItem):
    _organize(organize.playlist, core.con, pid)
    organize.remove(core.con, pid, body.book_id)
    return organize.playlist(core.con, pid)


@router.post("/api/playlists/{pid}/order")
def playlist_order(pid: int, body: PlaylistOrder):
    _organize(organize.reorder_playlist, core.con, pid, body.book_ids)
    return organize.playlist(core.con, pid)


@router.get("/api/media/{book_id}")
def media_detail(book_id: int):
    """One episode: player source, synced transcript, segments, and the learning side (concepts with the
    second each citation starts at)."""
    ep = _episode_or_404(book_id)
    d = dashboard.book_detail(core.con, book_id)
    times = media.page_times(core.con, book_id)
    for c in d["concepts"]:
        c["cites"] = [{"page": p, "t": times.get(p)} for p in c["pages"]]
    chapters = [{k: ch[k] for k in ("id", "ord", "title", "map_status", "map_error", "concepts", "mastered", "started",
                                     "weak", "due", "summary", "core_ideas", "page_start", "page_end")}
                for ch in d["chapters"]]
    for ch in chapters:
        ch["t_start"], ch["t_end"] = times.get(ch["page_start"]), None
    job = core.con.execute("SELECT id FROM jobs WHERE book_id=? ORDER BY id DESC LIMIT 1", (book_id,)).fetchone()
    pb = core.con.execute("SELECT position_sec, duration_sec, completed_at, updated_at FROM playback WHERE book_id=?", (book_id,)).fetchone()
    est = None
    if ep["transcript_status"] == "ready":
        todo = [r[0] for r in core.con.execute("SELECT id FROM chapters WHERE book_id=? AND map_status<>'done'", (book_id,))]
        est = pipeline.estimate_map_cost(core.con, book_id, todo) if todo else None
    book = {k: ep[k] for k in ("id", "title", "source_type", "series", "tier", "published_at", "duration_sec",
                               "external_url", "transcript_status", "media_note", "media_mime")}
    book["suggestion"] = organize.suggestion(ep.get("series_suggestion"))
    book["topics"] = topics.of(core.con, [book_id]).get(book_id, [])
    book["topic_suggestion"] = topics.suggestion(ep.get("topic_suggestion"))
    book["playlists"] = organize.memberships(core.con, book_id)
    book["media_url"] = media.media_url(ep)
    book["embed"] = {"kind": ep["embed_kind"], "id": ep["embed_id"]} if ep.get("embed_kind") else None
    tr = None
    if ep["transcript_status"] != "ready":
        status, err = ep.get("transcribe_status"), ep.get("transcribe_error")
        if status == "running" and not transcribe.is_running(book_id):   # cut off by a restart or redeploy
            status, err = "failed", "上次生成被中断（服务重启），可以重新开始"
        tr = {"available": _transcribe_available() and bool(ep.get("media_key") or ep.get("media_path")),
              "estimate_usd": transcribe.estimate_usd(ep["duration_sec"]), "status": status, "error": err}
    return {"episode": book, "transcribe": tr, "notes": notes.for_book(core.con, book_id), "cues": media.cues(core.con, book_id), "chapters": chapters, "concepts": d["concepts"],
            "summary": d["summary"], "playback": dict(pb) if pb else None, "listened": listened.view(core.con, book_id), "estimate": est,
            "job": pipeline.job_view(core.con, job["id"]) if job else None,
            "path": [{"id": c["id"], "name": c["name"], "chapter_id": c["chapter_id"]} for c in knowledge.learning_path(core.con, book_id)]}


@router.post("/api/media/{book_id}/progress")
def media_progress(book_id: int, body: Progress):
    """Called every few seconds while playing and on pause/leave (sendBeacon), so another device resumes here."""
    _episode_or_404(book_id)
    saved = media.save_progress(core.con, book_id, body.position, body.duration, body.completed)
    return {**saved, "just_heard": listened.record(core.con, book_id, body.heard, body.duration)}


def _listened(fn, *a):
    try:
        return fn(core.con, *a)
    except listened.ListenedError as e:
        raise HTTPException(409, str(e))


@router.post("/api/media/{book_id}/takeaway")
def media_takeaway(book_id: int, body: Takeaway):
    """听完就用上: the one sentence worth keeping, saved as a 想法."""
    _episode_or_404(book_id)
    return _listened(listened.write, book_id, body.text)


@router.post("/api/media/{book_id}/listened/questions")
def media_listened_questions(book_id: int):
    """Up to three questions on the parts that were heard (one model call, once per episode)."""
    _episode_or_404(book_id)
    try:
        return _listened(listened.ask, core.llm, book_id)
    except HTTPException:
        raise
    except assistant.BudgetExceeded as e:
        raise HTTPException(402, f"今天的 AI 额度（${e.cap:.2f}）用完了，你写的已经存好，明天再来出题")
    except Exception as e:
        raise HTTPException(502, f"出题失败，你写的已经存好，可以再试一次：{str(e)[:200]}")


@router.post("/api/media/{book_id}/listened/dismiss")
def media_listened_dismiss(book_id: int):
    _episode_or_404(book_id)
    return _listened(listened.dismiss, book_id)


@router.post("/api/media/{book_id}/learn")
def media_learn(book_id: int):
    """开始学习: the knowledge map for this one episode only (cost shown on the button beforehand)."""
    ep = _episode_or_404(book_id)
    if ep["transcript_status"] != "ready":
        raise HTTPException(409, "这一集还没有字幕（待转录），暂时不能生成知识点")
    active = core.con.execute("SELECT id FROM jobs WHERE book_id=? AND status IN ('queued','running')", (book_id,)).fetchone()
    if active:
        return pipeline.job_view(core.con, active["id"])
    if not core.con.execute("SELECT 1 FROM chapters WHERE book_id=? AND map_status<>'done'", (book_id,)).fetchone():
        raise HTTPException(409, "这一集的知识点已经全部生成")
    core.runner.start()
    return pipeline.job_view(core.con, core.runner.create_media_job(book_id))


@router.post("/api/media/import")
async def media_import(file: UploadFile):
    """A bundle from scripts/import_podcasts.py --bundle (metadata + subtitles; the audio goes to R2 separately).
    Re-importing the same bundle changes nothing."""
    blob = await file.read(media.MAX_BUNDLE + 1)
    if len(blob) > media.MAX_BUNDLE:
        raise HTTPException(413, "导入包太大（上限 60 MB）")
    try:
        report = await run_in_threadpool(media.import_bundle, core.con, blob)  # seconds of parsing: keep the server responsive
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {k: (len(v) if k in ("imported", "transcript_added", "updated", "skipped") else v) for k, v in report.items()}


class EpisodeEdit(BaseModel):
    title: str | None = None
    series: str | None = None
    published_at: str | None = None
    tier: str | None = None


@router.patch("/api/media/{book_id}")
def media_edit(book_id: int, body: EpisodeEdit):
    _episode_or_404(book_id)
    fields = body.model_dump(exclude_unset=True)
    try:
        series = fields.pop("series", ...)
        name = organize.checked(core.con, series) if series is not ... else ...   # every check before any write
        media.check_edit(fields)
        media.edit_episode(core.con, book_id, fields)
        if name is not ... and name != _episode_or_404(book_id)["series"]:
            organize.set_category(core.con, book_id, name)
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


@router.get("/api/media/uploaded/find")
def media_upload_find(name: str, size: int):
    """Before uploading: is this file (same name and size) already an episode?"""
    return {"episode": media.find_upload(core.con, name, size)}


@router.post("/api/media/uploaded")
def media_uploaded(body: Uploaded):
    """Registers a file the browser has finished uploading (to R2 online, to this computer locally)."""
    local = (core.UPLOADS / body.key[len(media.UPLOAD_PREFIX):]) if body.key.startswith(media.UPLOAD_PREFIX) else None
    on_disk = bool(local and local.is_file())
    try:
        result = media.register_upload(core.con, source_type=body.source_type, key=body.key, name=body.name, size=body.size,
                                       mime=body.mime, duration=body.duration, title=body.title,
                                       media_path=str(local) if on_disk else None)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if result["status"] == "created" and not on_disk and os.environ.get("R2_BUCKET"):
        faststart.start(core.con, [media.safe_key(body.key)])   # index to the front, so phones start playing at once
    return result


@router.post("/api/faststart")
def media_faststart():
    """Once for files uploaded before faststart existed: checks every uploaded episode in R2 in the background."""
    if not os.environ.get("R2_BUCKET"):
        raise HTTPException(400, "只在线上（文件存在 R2）时需要")
    return {"queued": len(faststart.start(core.con, faststart.uploaded_keys(core.con))), **faststart.state()}


@router.get("/api/faststart")
def media_faststart_state():
    return faststart.state()


class Link(BaseModel):
    url: str
    title: str | None = None


@router.post("/api/media/link")
def media_link(body: Link):
    """A YouTube or Bilibili link becomes a video episode that plays embedded. An X post link is downloaded in the
    background instead (xvideo.py): the answer is {"status": "queued"} or, when it is already in, "exists"."""
    if xvideo.is_link(body.url):
        post = xvideo.parse_link(body.url)
        old = media.find_episode(core.con, "video", xvideo.external_id(post["id"]))
        if old:
            return {"status": "exists", "book_id": old["id"], "start": None}
        art = core.con.execute("SELECT book_id FROM article_meta WHERE origin_ref=?", (xvideo.external_id(post["id"]),)).fetchone()
        if art:   # kept as an article earlier (its video could not be saved)
            return {"status": "article", "book_id": None, "article_id": art[0], "start": None}
        _x_enqueue([post["id"]], None, False)
        return {"status": "queued", "book_id": None, "start": None}
    try:
        return media.register_link(core.con, body.url, body.title)
    except ValueError as e:
        raise HTTPException(422, str(e))


class XImport(BaseModel):
    urls: list[str] = []          # post links, or bare post ids
    series: str | None = None     # 分类 for the new episodes
    transcribe: bool = False      # AI subtitles right after each download (Workers AI, costs; see the estimate)
    min_seconds: float = 0        # skip shorter videos (clips, memes); a single pasted link is always kept


def _x_transcriber(con, book_id: int):
    return transcribe.run_here(con, book_id)


def _x_enqueue(ids: list[str], series: str | None, with_subtitles: bool, min_seconds: float = 0) -> dict:
    return xvideo.enqueue(core.con, ids, data_dir=core.DATA, uploads=core.UPLOADS, series=(series or "").strip() or None,
                          min_seconds=max(0.0, min_seconds),
                          transcriber=_x_transcriber if with_subtitles and _transcribe_available() else None)


@router.post("/api/xvideo")
def media_x_import(body: XImport):
    """Many X posts at once (a whole account's videos): each is downloaded and kept, one at a time in the
    background; posts whose video cannot be kept become articles. Sending the same list again skips what is in."""
    ids, bad = [], []
    for u in body.urls[:5000]:
        u = str(u).strip()
        if re.fullmatch(r"\d{5,25}", u):
            ids.append(u)
        elif xvideo.is_link(u):
            ids.append(xvideo.parse_link(u)["id"])
        elif u:
            bad.append(u[:120])
    if not ids:
        raise HTTPException(422, "没有找到 X 帖子链接")
    r = _x_enqueue(ids, body.series, body.transcribe, body.min_seconds)
    return {**r, "invalid": bad}


@router.get("/api/xvideo")
def media_x_state():
    return xvideo.state()


@router.post("/api/media/{book_id}/subtitles")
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
        r = await run_in_threadpool(media.add_subtitles, core.con, book_id, text)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"ok": True, "warnings": r["warnings"]}


def _transcribe_available() -> bool:
    return bool(shutil.which("ffmpeg")) and bool(os.environ.get("R2_BUCKET") or os.environ.get("TRANSCRIBE_URL"))


@router.post("/api/media/{book_id}/transcribe")
def media_transcribe(book_id: int):
    """自动字幕 (Workers AI Whisper), started by the learner after seeing the estimate."""
    ep = _episode_or_404(book_id)
    if ep["transcript_status"] == "ready":
        raise HTTPException(409, "这一集已经有字幕了")
    if not _transcribe_available():
        raise HTTPException(503, "这里没有配置语音转写（只在线上可用）")
    transcribe.start(core.con, book_id)
    return {"ok": True}
