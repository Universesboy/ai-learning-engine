"""X (Twitter) videos as 听看 episodes: the video is downloaded and kept, not embedded.

An X post's video can disappear (deleted post, suspended account), and X's own player cannot be driven by the
subtitle panel, so a post becomes an uploaded-style episode: the MP4 lives in R2 like a browser upload, with the
moov index in front (phones start at once), and the post's text, date and link as its catalogue entry.

Where the files come from: the post is looked up on FxTwitter's public API (github.com/FixTweet/FxTwitter, the
open-source service behind fxtwitter.com; no account or key, read-only), with vxtwitter as a fallback. Both give
the MP4 variants on video.twimg.com; the highest one whose shorter side is at most MAX_SIDE is downloaded.

A post whose video cannot be had (no video, a live broadcast or Space, deleted, refused) is not lost: it becomes an
article (文章) with the post's text and link and the reason, matched by the post id, so a later run finds it.

Posts are fetched one at a time in a background thread (like 自动字幕), a second apart; an episode that exists is
skipped, so a list can be sent again after a restart. With transcribe=True each new episode then gets subtitles
from Workers AI Whisper in the same thread (one at a time, the language is detected: these posts may be English
or Spanish).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from . import articles, disk, media

MAX_SIDE = 720             # 720p: charts and slides stay readable, about 1 GB per hour of video
MAX_BYTES = 4 * 1024 ** 3  # one post's video; X allows up to 4 hours at 1080p for Premium accounts
APIS = ("https://api.fxtwitter.com/i/status/{id}", "https://api.vxtwitter.com/i/status/{id}")
VIDEO_HOSTS = {"video.twimg.com"}   # where X serves post videos (FxTwitter and vxtwitter both point there); the download
                                    # URL comes from a third-party JSON answer, so nothing else is fetched (redirects too)
MAX_REDIRECTS = 5
KEY_PREFIX = media.UPLOAD_PREFIX + "x/"   # media/upload/x/<post id>.mp4 in R2
PAUSE = 1.0                # seconds between two posts: a polite pace for a free service
RESERVE = 1024 ** 3        # disk left free for the database, its Litestream copy and the books (the container has
                           # 8 GB in all: instance_type standard-1 in deploy/cloudflare/wrangler.jsonc)

_X_LINK = re.compile(r"^https?://(?:www\.|mobile\.|m\.)?(?:x|twitter|fxtwitter|fixupx|vxtwitter)\.com/"
                     r"(?:(?P<user>[A-Za-z0-9_]{1,15})|i(?:/web)?)/status(?:es)?/(?P<id>\d{5,25})")
_RES = re.compile(r"/(\d{2,5})x(\d{2,5})/")


def parse_link(url: str) -> dict:
    """{'id', 'user', 'url'} for an X post link (x.com, twitter.com, mobile, fxtwitter/vxtwitter share links)."""
    url = (url or "").strip()
    m = re.search(r"https?://\S+", url)
    url = m.group(0) if m else url
    m = _X_LINK.match(url)
    if not m:
        raise ValueError("不是 X 帖子的链接")
    user = m.group("user")
    return {"id": m.group("id"), "user": user, "url": f"https://x.com/{user or 'i'}/status/{m.group('id')}"}


def is_link(url: str) -> bool:
    try:
        parse_link(url)
        return True
    except ValueError:
        return False


def external_id(post_id: str) -> str:
    return f"x-{post_id}"


# ---- the post -------------------------------------------------------------------------------------------------
def _side(v: dict) -> int | None:
    if v.get("height") and v.get("width"):
        return min(int(v["width"]), int(v["height"]))
    m = _RES.search(v.get("url") or "")
    return min(int(m.group(1)), int(m.group(2))) if m else None


def video_url_ok(url: str) -> bool:
    """An https URL on X's video host (no credentials, no other port)."""
    import httpx   # lazy like the rest of the module: the app imports xvideo at start-up
    try:
        u = httpx.URL(url or "")
    except Exception:  # noqa: BLE001
        return False
    return u.scheme == "https" and u.host in VIDEO_HOSTS and u.port in (None, 443) and not u.userinfo


def pick_variant(variants: list[dict], max_side: int = MAX_SIDE) -> dict | None:
    """The MP4 to keep: the best one whose shorter side is at most max_side, else the smallest MP4 there is.
    HLS playlists (.m3u8) are left out: an MP4 is one file to store and range-request. A variant on any other
    host than X's video host is left out too (see VIDEO_HOSTS)."""
    mp4 = [v for v in variants or [] if video_url_ok(v.get("url") or "") and (
           (v.get("content_type") or v.get("type") or "").endswith("mp4")
           or (v.get("url") or "").split("?")[0].endswith(".mp4"))]
    if not mp4:
        return None
    def rank(v):
        return (_side(v) or 0, int(v.get("bitrate") or 0))
    fitting = [v for v in mp4 if (_side(v) or 0) <= max_side]
    return max(fitting, key=rank) if fitting else min(mp4, key=rank)


def _date(value) -> str | None:
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d")
        return datetime.strptime(str(value), "%a %b %d %H:%M:%S %z %Y").strftime("%Y-%m-%d")
    except (ValueError, OSError):
        m = re.match(r"(\d{4}-\d\d-\d\d)", str(value))
        return m.group(1) if m else None


def from_fxtwitter(post_id: str, data: dict) -> dict:
    t = data.get("tweet") or {}
    if not t:
        raise LookupError(data.get("message") or "帖子不存在或不可见")
    videos = [m for m in (t.get("media") or {}).get("videos") or [] if (m.get("type") or "video") == "video"]
    v = videos[0] if videos else None
    variants = (v or {}).get("variants") or ([{"url": v["url"], "content_type": "video/mp4", "width": v.get("width"),
                                                "height": v.get("height")}] if v and v.get("url") else [])
    return {"id": post_id, "user": (t.get("author") or {}).get("screen_name"), "name": (t.get("author") or {}).get("name"),
            "text": t.get("text") or "", "date": _date(t.get("created_timestamp") or t.get("created_at")),
            "duration": (v or {}).get("duration"), "variants": variants,
            "url": t.get("url") or f"https://x.com/i/status/{post_id}"}


def from_vxtwitter(post_id: str, data: dict) -> dict:
    if not data.get("tweetID") and not data.get("text"):
        raise LookupError(data.get("error") or "帖子不存在或不可见")
    vids = [m for m in data.get("media_extended") or [] if m.get("type") == "video"]
    v = vids[0] if vids else None
    size = (v or {}).get("size") or {}
    return {"id": post_id, "user": data.get("user_screen_name"), "name": data.get("user_name"), "text": data.get("text") or "",
            "date": _date(data.get("date_epoch") or data.get("date")),
            "duration": ((v or {}).get("duration_millis") or 0) / 1000 or None,
            "variants": [{"url": v["url"], "content_type": "video/mp4", "width": size.get("width"), "height": size.get("height")}] if v else [],
            "url": data.get("tweetURL") or f"https://x.com/i/status/{post_id}"}


def fetch_post(post_id: str, get=None) -> dict:
    """The post's text, date and video variants. get(url) -> (status, json); tries FxTwitter, then vxtwitter."""
    get = get or _get_json
    errors, found, gone = [], None, False
    for api, parse in zip(APIS, (from_fxtwitter, from_vxtwitter)):
        host = api.split("/")[2]
        try:
            status, data = get(api.format(id=post_id))
        except Exception as e:  # noqa: BLE001 - try the other service
            errors.append(f"{host}: {type(e).__name__}")
            continue
        if status != 200 and not (status in (401, 403, 404, 410) and data):   # protected/deleted posts answer with a body
            errors.append(f"{host} {status}")
            continue
        try:
            post = parse(post_id, data or {})
        except LookupError as e:
            errors.append(f"{host}: {e}")
            gone = True
            continue
        if post["variants"]:
            return post
        found = found or post   # a post without a video: the other service may still see one
    if found:
        return found
    if gone:   # a service answered that the post is not there (deleted, private, suspended)
        raise LookupError("；".join(errors))
    raise RuntimeError("；".join(errors))   # only outages or limits: worth trying again later


def _get_json(url: str):
    import httpx
    r = httpx.get(url, timeout=20, headers={"User-Agent": "lengine/1.0 (personal study archive)"}, follow_redirects=True)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, None


def title_of(text: str, limit: int = 80) -> str:
    """The post's first line without links, cut at a word boundary."""
    text = re.sub(r"https?://\S+", "", text or "").strip()
    line = next((l.strip() for l in text.splitlines() if l.strip()), "")
    if len(line) <= limit:
        return line
    cut = line[:limit].rsplit(" ", 1)[0]
    return (cut if len(cut) > limit // 2 else line[:limit]).rstrip(" ,.;:—-") + "…"


# ---- storing --------------------------------------------------------------------------------------------------
class NotRetried(RuntimeError):
    """A failure that the same attempt would repeat (too big, no room): recorded at once, not tried three times."""


class Refused(NotRetried):
    """The video URL (or a redirect) leads off X's video host: nothing is fetched, the post becomes an article."""


class NoRoom(NotRetried):
    """The disk cannot hold this video twice (the download and its remuxed copy) and still keep RESERVE free.
    A full disk also breaks database writes, so the download stops instead."""


def room_for(*folders: Path | None) -> int:
    """The largest video that fits on every disk named: it is there twice (download + faststart copy) until the
    copy is stored. The temp folder may be on another disk than the data and uploads folders."""
    return max(0, (_free(*folders) - RESERVE) // 2)


def _free(*folders: Path | None) -> int:
    """Free bytes on the fullest of these disks, less what faststart or 自动字幕 have claimed for files they are
    fetching right now (disk.claim); a folder not made yet counts as the disk of its nearest parent."""
    pending = disk.claimed()   # first: a byte written meanwhile then counts twice rather than not at all
    return min(shutil.disk_usage(_existing(f)).free for f in folders if f is not None) - pending


def _existing(f: Path) -> Path:
    f = Path(f).absolute()
    while not f.exists() and f != f.parent:
        f = f.parent
    return f


def _length(headers) -> int:
    v = str(headers.get("content-length") or "").strip()
    return int(v) if v.isascii() and v.isdigit() else 0   # missing or odd ("123, 123"): unknown, the running check still applies


def download(url: str, dest: Path, folders: tuple = ()) -> int:
    """Streams the video into dest. folders: the other disks to keep RESERVE free on (data, uploads). The free space
    is checked again every 64 MB, since faststart or a book import may be writing to the same disk meanwhile."""
    import httpx
    disks = (dest.parent, *folders)
    for _ in range(MAX_REDIRECTS + 1):   # redirects followed by hand, so each target is checked before it is fetched
        if not video_url_ok(url):
            raise Refused("视频地址不在 X 的视频服务器上，没有下载")
        with httpx.stream("GET", url, timeout=60, follow_redirects=False, headers={"User-Agent": "Mozilla/5.0"}) as r:
            if r.is_redirect:
                url = str(r.url.join(r.headers["location"]))
                continue
            return _save(r, dest, disks)
    raise RuntimeError("视频地址跳转次数太多")   # on X's own host: a failure that a later try may not repeat


def _save(r, dest: Path, disks: tuple) -> int:
    """Writes the answer's body into dest, keeping RESERVE free on every disk (see download)."""
    n, cap = 0, min(MAX_BYTES, room_for(*disks))
    r.raise_for_status()
    size = _length(r.headers)
    total = min(shutil.disk_usage(_existing(d)).total for d in disks)
    if size > MAX_BYTES or size > (total - RESERVE) // 2:   # would not fit even on an empty disk: give up on it
        raise NotRetried(f"视频太大（{size >> 20} MB），这台机器的磁盘放不下")
    if size > cap:
        raise NoRoom(f"磁盘空间不够：视频 {size >> 20} MB，现在最多能放 {cap >> 20} MB")
    with dest.open("wb") as f:
        for i, chunk in enumerate(r.iter_bytes(1 << 20), 1):
            n += len(chunk)
            if n > MAX_BYTES:
                raise NotRetried("视频太大")
            if i % 64 == 0:   # the n bytes written are already used: the rest and the whole copy still need room
                f.flush()
                cap = min(cap, max(0, _free(*disks) - RESERVE + n - len(chunk)) // 2)
            if n > cap:
                raise NoRoom(f"磁盘空间不够：下载到 {n >> 20} MB 时停下，最多能放 {cap >> 20} MB")
            f.write(chunk)
    return n


def remux(src: Path, dst: Path) -> None:
    """Index to the front without re-encoding (see faststart.py)."""
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-map", "0", "-c", "copy",
                    "-movflags", "+faststart", str(dst)], check=True, capture_output=True, timeout=1800)


def store(path: Path, key: str, uploads: Path | None = None) -> str | None:
    """Online: copy to R2 media/<key>; returns None. Locally: move under uploads; returns the local path."""
    bucket = os.environ.get("R2_BUCKET")
    if bucket:
        subprocess.run(["rclone", "copyto", str(path), f"r2:{bucket}/{media.MEDIA_PREFIX}{key}"],
                       check=True, capture_output=True, timeout=3600)
        return None
    if uploads is None:
        raise RuntimeError("没有地方存视频（既没有 R2，也没有本地上传目录）")
    dest = uploads / key[len(media.UPLOAD_PREFIX):]
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(dest))   # the temp dir may be on another disk
    return str(dest)


def _fallback_article(con, data_dir: Path, post: dict, reason: str, link: str) -> dict:
    who = post.get("user") or "?"
    lines = [post.get("text") or "（帖子没有文字）", "", f"原帖：{link}", f"视频没能保存：{reason}"]
    r = articles.save(con, data_dir, {"title": f"@{who}：{title_of(post.get('text') or '') or post['id']}",
                                      "author": f"{post.get('name') or who} (@{who})" if post.get("user") else None,
                                      "url": link, "text": "\n".join(lines), "published_on": post.get("date"),
                                      "kinds": ["X 视频帖"], "origin": "x", "origin_ref": external_id(post["id"])})
    return {"status": "article", "book_id": r["book_id"], "reason": reason}


def import_post(con, post_id: str, *, data_dir: Path, uploads: Path | None = None, series: str | None = None,
                min_seconds: float = 0, fetch=fetch_post, downloader=download, remuxer=remux, storer=store) -> dict:
    """One post → a video episode (status 'created'), an article when its video cannot be kept ('article'),
    'exists' when it is already in, or 'short' when its video is under min_seconds (nothing is stored: short clips
    and memes are not study material). Raises only on errors worth retrying (network, storage)."""
    ext = external_id(post_id)
    old = media.find_episode(con, "video", ext)
    if old:
        return {"status": "exists", "book_id": old["id"]}
    disks = (data_dir, uploads)
    try:
        post = fetch(post_id)
    except LookupError as e:
        art = con.execute("SELECT book_id FROM article_meta WHERE origin_ref=?", (ext,)).fetchone()
        if art:
            return {"status": "exists", "book_id": art[0]}
        return _fallback_article(con, data_dir, {"id": post_id, "text": ""}, str(e), f"https://x.com/i/status/{post_id}")
    link = f"https://x.com/{post.get('user') or 'i'}/status/{post_id}"
    variant = pick_variant(post["variants"])
    if not variant:
        art = con.execute("SELECT book_id FROM article_meta WHERE origin_ref=?", (ext,)).fetchone()
        if art:
            return {"status": "exists", "book_id": art[0]}
        return _fallback_article(con, data_dir, post, "帖子里没有可下载的视频（可能是直播回放、Space 或图片）", link)
    if min_seconds and post.get("duration") and float(post["duration"]) < min_seconds:
        return {"status": "short", "book_id": None, "duration": float(post["duration"])}
    key = f"{KEY_PREFIX}{post_id}.mp4"
    with tempfile.TemporaryDirectory(prefix="xvideo-") as tmp:
        raw, fs = Path(tmp) / "in.mp4", Path(tmp) / "out.mp4"
        try:
            downloader(variant["url"], raw, disks)
        except Refused as e:   # led off X's video host: keep the text instead
            return _fallback_article(con, data_dir, post, str(e), link)
        except Exception as e:  # noqa: BLE001
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (403, 404, 410):   # gone or refused: keep the text instead
                return _fallback_article(con, data_dir, post, f"视频文件下载被拒（HTTP {code}）", link)
            raise
        remuxer(raw, fs)
        size = fs.stat().st_size
        local = storer(fs, key, uploads)
    title = title_of(post.get("text") or "") or f"@{post.get('user') or 'x'} {post.get('date') or post_id}"
    entry = {"source_type": "video", "external_id": ext, "title": title, "published_at": post.get("date"),
             "duration_sec": float(post["duration"]) if post.get("duration") else None, "external_url": link,
             "media_key": key, "media_mime": "video/mp4", "media_path": local, "series": series}
    r = media.import_episode(con, entry, None)
    note = (post.get("text") or "").strip()
    con.execute("UPDATE books SET media_size=?, media_note=? WHERE id=?",
                (size, ((media.POST_NOTE + note)[:2000] if note else None), r["book_id"]))
    con.commit()
    return {"status": "created", "book_id": r["book_id"]}


# ---- the background queue -------------------------------------------------------------------------------------
_lock = threading.Lock()
_queue: deque = deque()
_queued: set[str] = set()
_state = {"running": False, "current": None, "done": 0, "created": 0, "articles": 0, "exists": 0, "short": 0, "failed": 0,
          "transcribed": 0, "errors": []}


def busy() -> bool:
    return _state["running"]


def state() -> dict:
    with _lock:
        return {**_state, "queued": len(_queue), "errors": list(_state["errors"][-20:])}


def _record(key: str, msg: str | None = None) -> None:
    with _lock:
        _state[key] += 1
        if msg:
            _state["errors"].append(msg[:300])
            del _state["errors"][:-100]


def _work(con) -> None:
    while True:
        with _lock:
            if not _queue:
                _state["running"], _state["current"] = False, None
                return
            post_id, opts, transcriber = _queue.popleft()
            _queued.discard(post_id)
            _state["current"] = post_id
        r = None
        for attempt in range(3):
            try:
                r = import_post(con, post_id, **opts)
                break
            except Exception as e:  # noqa: BLE001 - one post must not stop the rest
                con.rollback()
                if isinstance(e, NoRoom):   # a full disk stops the whole queue: this post and the rest wait, and
                    with _lock:             # the next 导入 of any X link carries on where it stopped
                        _queue.appendleft((post_id, opts, transcriber))
                        _queued.add(post_id)
                        _state["running"], _state["current"] = False, None
                        _state["errors"].append(f"{post_id}: {e}；暂停，{len(_queue)} 个帖子等腾出空间后再导入任意 X 链接时继续"[:300])
                        del _state["errors"][:-100]
                    return
                if attempt == 2 or isinstance(e, NotRetried):
                    msg = e.stderr.decode(errors="ignore")[-200:] if isinstance(e, subprocess.CalledProcessError) and e.stderr else str(e)
                    _record("failed", f"{post_id}: {msg or type(e).__name__}")
                    break
                time.sleep(5 * (attempt + 1))
        if r:
            _record({"created": "created", "article": "articles", "exists": "exists", "short": "short"}[r["status"]])
            if r["status"] == "created" and transcriber:
                try:
                    t = transcriber(con, r["book_id"])   # None: already running; skipped: subtitles came meanwhile
                    if t is not None and t.get("status") != "skipped":
                        _record("transcribed")
                except Exception as e:  # noqa: BLE001 - recorded on the episode too
                    _record("failed", f"{post_id} 字幕: {str(e)[:200]}")
        with _lock:
            _state["done"] += 1
        time.sleep(PAUSE)


def enqueue(con, post_ids: list[str], *, data_dir: Path, uploads: Path | None = None, series: str | None = None,
            transcriber=None, **kw) -> dict:
    """Queues these posts (duplicates and ones already queued are dropped) and starts the worker if idle."""
    opts = {"data_dir": data_dir, "uploads": uploads, "series": series, **kw}   # each request keeps its own settings
    with _lock:
        new = [p for p in dict.fromkeys(str(p) for p in post_ids) if p not in _queued and p != _state["current"]]
        _queue.extend((p, opts, transcriber) for p in new)
        _queued.update(new)
        start = bool(_queue) and not _state["running"]
        if start:
            _state["running"] = True
    if start:
        threading.Thread(target=_work, args=(con,), daemon=True, name="xvideo").start()
    return {"queued": len(new), **state()}
