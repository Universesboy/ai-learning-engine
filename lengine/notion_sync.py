"""Notion → 文章: new analyses written in the Notion database appear here without anyone moving them.

One direction only. A sync adds the pages that are not here yet (matched by the Notion page id, the same key the
export import uses, or by the article's link) and fills properties that are still empty here. It never changes
the reading status, the text, highlights or notes, and never deletes. When the text of a page already here was
edited in Notion, the article is only marked (origin_changed_at) so the reader can decide what to do.

Needs NOTION_TOKEN (an internal integration with "read content" that the database is shared with). The data
source is NOTION_ARTICLES_SOURCE, or the only one the integration can see. Notion API version 2026-03-11:
POST /v1/data_sources/{id}/query and GET /v1/pages/{id}/markdown (developers.notion.com/reference).
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from pathlib import Path

from . import articles

API = "https://api.notion.com/v1"
VERSION = "2026-03-11"
RETRY_FAILED_AFTER_MIN = 30       # after a failed run, the next automatic one waits this long
MAX_PAGES = 5000
_lock = threading.Lock()


class NotionError(Exception):
    """A sync that cannot go on; the message is shown to the reader as is."""


def configured() -> bool:
    return bool(os.environ.get("NOTION_TOKEN", "").strip())


class Client:
    def __init__(self, token: str | None = None, transport=None, pause: float = 0.35):
        import httpx
        token = (token or os.environ.get("NOTION_TOKEN", "")).strip()
        if not token:
            raise NotionError("还没有设置 Notion 令牌（NOTION_TOKEN）")
        self.pause = pause        # Notion allows about three requests a second
        self.http = httpx.Client(base_url=API, timeout=30, transport=transport,
                                 headers={"Authorization": f"Bearer {token}", "Notion-Version": VERSION})

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        import httpx
        for attempt in range(4):
            try:
                r = self.http.request(method, path, json=body)
            except httpx.HTTPError as e:
                raise NotionError(f"连不上 Notion：{type(e).__name__}")
            if r.status_code == 429 and attempt < 3:
                try:
                    wait = float(r.headers.get("Retry-After", "1"))
                except ValueError:
                    wait = 1.0
                time.sleep(min(max(wait, 0.5), 20))
                continue
            break
        if self.pause:
            time.sleep(self.pause)
        if r.status_code == 401:
            raise NotionError("Notion 不认这个令牌：请检查 NOTION_TOKEN 是否填对")
        if r.status_code in (403, 404):
            raise NotionError("Notion 里读不到：请确认已经把「文章库」数据库共享给这个集成，并且它有读取内容的权限")
        if r.status_code >= 400:
            raise NotionError(f"Notion 返回了错误（{r.status_code}）")
        return r.json()


def data_source(client: Client) -> str:
    """The database to read: the one named in NOTION_ARTICLES_SOURCE, else the only one shared with the token."""
    named = re.sub(r"[^0-9a-fA-F-]", "", os.environ.get("NOTION_ARTICLES_SOURCE", ""))
    if named:
        return named
    found = client.call("POST", "/search", {"filter": {"property": "object", "value": "data_source"}, "page_size": 20})["results"]
    if len(found) == 1:
        return found[0]["id"]
    if not found:
        raise NotionError("这个集成还看不到任何数据库：请在 Notion 的「文章库」页面右上角「···」→「连接」里加上它")
    raise NotionError(f"这个集成能看到 {len(found)} 个数据库，不知道该读哪个：请只共享「文章库」，或者设置 NOTION_ARTICLES_SOURCE")


def pages(client: Client, source: str):
    cursor = None
    for _ in range(MAX_PAGES // 100):
        body = {"page_size": 100, "sorts": [{"timestamp": "last_edited_time", "direction": "descending"}]}
        if cursor:
            body["start_cursor"] = cursor
        got = client.call("POST", f"/data_sources/{source}/query", body)
        yield from (p for p in got.get("results", []) if p.get("object") == "page")
        cursor = got.get("next_cursor")
        if not got.get("has_more") or not cursor:
            return


def _plain(parts) -> str:
    return "".join(p.get("plain_text", "") for p in parts or [])


def value(prop: dict):
    """A Notion property value as the plain text the importer reads (the same shapes a CSV export gives)."""
    t = prop.get("type")
    v = prop.get(t)
    if v is None:
        return ""
    if t in ("title", "rich_text"):
        return _plain(v)
    if t in ("select", "status"):
        return v.get("name", "")
    if t == "multi_select":
        return ", ".join(o.get("name", "") for o in v)
    if t == "date":
        return v.get("start") or ""
    if t == "checkbox":
        return "Yes" if v else "No"
    if t in ("url", "email", "phone_number", "number"):
        return str(v)
    if t == "formula":
        return value({"type": v.get("type"), v.get("type"): v.get(v.get("type"))})
    return ""


def row(page: dict) -> dict:
    """A page of the database as the importer's raw item (Notion's own property names)."""
    out = {name: value(p) for name, p in (page.get("properties") or {}).items() if name in articles.FIELDS}
    title = next((value(p) for p in (page.get("properties") or {}).values() if p.get("type") == "title"), "")
    out["标题"] = out.get("标题") or title
    out["origin"], out["origin_ref"] = "notion", "notion:" + page["id"].replace("-", "")
    return out


def tidy(md: str) -> str:
    """Notion's markdown with the tags a plain Markdown reader cannot show taken out (their text is kept)."""
    md = re.sub(r"<unknown\b[^>]*/>|<empty-block\s*/>", "", md or "")
    md = re.sub(r"<br\s*/?>", "\n", md)
    md = re.sub(r"</?(?:callout|columns|column|synced_block|synced_block_reference|page|database|span|mention-[a-z]+)\b[^>]*>", "", md)
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def markdown(client: Client, page_id: str) -> str:
    got = client.call("GET", f"/pages/{page_id}/markdown")
    if got.get("truncated"):
        raise articles.ArticleError("这一页太长，Notion 没有给全")     # half a text is not stored
    return tidy(got.get("markdown", ""))


def _hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text).strip().encode("utf-8")).hexdigest()[:32]


def _one(con, data_dir: Path, client: Client, page: dict, n: dict) -> None:
    raw, edited = row(page), page.get("last_edited_time") or ""
    if not raw["标题"].strip():
        return
    a = articles.clean(raw)
    book_id = articles._existing(con, a)
    if articles._not_article(con, book_id):
        return                                         # the link is a book or an episode here: left alone
    meta = con.execute("SELECT origin_ref, origin_edited_at, origin_text_hash FROM article_meta WHERE book_id=?",
                       (book_id,)).fetchone() if book_id else None
    if meta and meta["origin_ref"] not in (None, a["origin_ref"]):
        # found by its link, but the article here belongs to another Notion page (a second analysis of the same
        # original): its empty properties may be filled, and it is tracked by its own page only
        n["filled"] += articles.save(con, data_dir, raw)["filled"]
        return
    if meta and meta["origin_edited_at"] == edited and meta["origin_text_hash"]:
        return                                         # nothing changed in Notion since the last look
    text = markdown(client, page["id"])
    differs = False
    if book_id is None:
        raw["text"] = text
        saved = articles.save(con, data_dir, raw)
        book_id = saved["book_id"]
        n["added"] += saved["created"]
    else:
        n["filled"] += articles.save(con, data_dir, raw)["filled"]
        # the text here is never replaced: a different text in Notion only marks the article
        differs = bool(meta and meta["origin_text_hash"] and meta["origin_text_hash"] != _hash(text))
        n["changed"] += differs
    con.execute("UPDATE article_meta SET origin_edited_at=?, origin_text_hash=?, "
                "origin_changed_at=CASE WHEN ? THEN datetime('now') ELSE origin_changed_at END WHERE book_id=?",
                (edited, _hash(text), differs, book_id))
    con.commit()


def run(con, data_dir: Path, client: Client | None = None) -> dict:
    """One sync, start to finish. Returns its row in article_sync_runs. One at a time. A page that cannot be
    read is skipped and counted; the others still arrive."""
    if not _lock.acquire(blocking=False):
        raise NotionError("正在同步，等它跑完")
    try:
        run_id = con.execute("INSERT INTO article_sync_runs(source) VALUES ('notion')").lastrowid
        con.commit()
        n = {"seen": 0, "added": 0, "filled": 0, "changed": 0, "skipped": 0}
        error = None
        try:
            client = client or Client()
            for page in pages(client, data_source(client)):
                if page.get("in_trash") or page.get("archived"):
                    continue
                n["seen"] += 1
                try:
                    _one(con, data_dir, client, page, n)
                except NotionError:
                    raise                              # Notion itself is not answering: stop the run
                except Exception:                      # this page only (too long, an odd property)
                    con.rollback()
                    n["skipped"] += 1
        except NotionError as e:
            error = str(e)
        except Exception as e:                         # recorded, so a broken run is visible on the page
            error = f"同步中断：{type(e).__name__}"
        con.execute("UPDATE article_sync_runs SET finished_at=datetime('now'), seen=?, added=?, filled=?, changed=?, skipped=?, error=? WHERE id=?",
                    (n["seen"], n["added"], n["filled"], n["changed"], n["skipped"], error, run_id))
        con.commit()
        return dict(con.execute("SELECT * FROM article_sync_runs WHERE id=?", (run_id,)).fetchone())
    finally:
        _lock.release()


def status(con) -> dict:
    last = con.execute("SELECT * FROM article_sync_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    return {"configured": configured(), "running": _lock.locked(), "last": dict(last) if last else None}


def start(con, data_dir: Path) -> bool:
    """Starts a sync in the background; False when one is already running."""
    if _lock.locked():
        return False
    threading.Thread(target=lambda: _quiet(con, data_dir), name="notion-sync", daemon=True).start()
    return True


def _quiet(con, data_dir: Path) -> None:
    try:
        run(con, data_dir)
    except NotionError:
        pass                                               # another run got there first


def maybe_start(con, data_dir: Path, every_hours: float = 6) -> bool:
    """The automatic sync: when the article list is opened and the last good sync is older than every_hours
    (a failed one is tried again after RETRY_FAILED_AFTER_MIN). Nothing happens without a token."""
    if not configured() or _lock.locked():
        return False
    fresh = con.execute(
        "SELECT 1 FROM article_sync_runs WHERE (error IS NULL AND finished_at > datetime('now', ?)) "
        "OR started_at > datetime('now', ?) LIMIT 1",
        (f"-{every_hours} hours", f"-{RETRY_FAILED_AFTER_MIN} minutes")).fetchone()
    return False if fresh else start(con, data_dir)
