"""Categories and playlists for episodes (podcasts and videos).

Category: one per episode, stored in books.series (the field the import rules already fill, so episodes
imported or uploaded earlier keep what they had). The learner owns the list: media_categories holds every
name, including empty ones, and its order. The model only suggests (books.series_suggestion); nothing is
filed until the learner accepts. It prefers the learner's names and may propose a new one, marked new.

Playlist: an ordered list of episodes of either kind; an episode can be in several. Playing from a playlist
moves on to the next episode when one ends.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata

from .llm import complete_json, cost_usd

EPISODE = "source_type IN ('podcast','video')"
MAX_NAME = 20
BATCH = 25                  # episodes per model call: one call sees the whole batch, so names stay consistent
EST_TOKENS = (1500, 110)    # per call fixed prompt, per episode answer (measured ~97 on 19 real titles)
EST_PER_EPISODE_IN = 80


def norm(name: str | None, limit: bool = True) -> str | None:
    """'  投资 ' / '投资' / full-width spaces: the same name. Empty means uncategorized."""
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name or "")).strip()
    if limit and len(s) > MAX_NAME:
        raise ValueError(f"分类名最多 {MAX_NAME} 个字")
    return s or None


def _find(con, name: str) -> str | None:
    """The stored spelling of a name that is the same ignoring case and width."""
    key = name.casefold()
    for r in con.execute("SELECT name FROM media_categories"):
        if r["name"].casefold() == key:
            return r["name"]
    return None


def _ensure(con, name: str) -> str:
    found = _find(con, name)
    if found:
        return found
    nxt = con.execute("SELECT coalesce(max(ord), 0) + 1 FROM media_categories").fetchone()[0]
    con.execute("INSERT INTO media_categories(name, ord) VALUES (?,?)", (name, nxt))
    return name


def sync(con) -> None:
    """Names set elsewhere (import rules, older edits) join the list."""
    for r in con.execute(f"SELECT DISTINCT series FROM books WHERE {EPISODE} AND series IS NOT NULL").fetchall():
        raw = r["series"]
        n = norm(raw, limit=False)   # older names (a channel, an import) may be longer than a new one may be
        stored = _ensure(con, n) if n else None
        if stored != raw:   # spelled differently from the list ('AI' vs 'ai', spaces): one category, one spelling
            con.execute(f"UPDATE books SET series=? WHERE {EPISODE} AND series=?", (stored, raw))
            if not con.execute(f"SELECT 1 FROM books WHERE {EPISODE} AND series=?", (raw,)).fetchone():
                con.execute("DELETE FROM media_categories WHERE name=? AND name<>?", (raw, stored or ""))
    con.commit()


def categories(con) -> list[dict]:
    sync(con)
    counts = {}
    for r in con.execute(f"SELECT series, source_type, count(*) n FROM books WHERE {EPISODE} GROUP BY series, source_type"):
        counts.setdefault(r["series"], {})[r["source_type"]] = r["n"]
    out = [{"name": r["name"], "podcast": counts.get(r["name"], {}).get("podcast", 0),
            "video": counts.get(r["name"], {}).get("video", 0)}
           for r in con.execute("SELECT name FROM media_categories ORDER BY ord, id")]
    none = counts.get(None, {})
    return out + [{"name": None, "podcast": none.get("podcast", 0), "video": none.get("video", 0)}]


def create(con, name: str) -> str:
    n = norm(name)
    if not n:
        raise ValueError("分类名不能是空的")
    if _find(con, n):
        raise ValueError(f"已经有「{_find(con, n)}」了")
    _ensure(con, n)
    con.commit()
    return n


def rename(con, old: str, new: str, merge: bool = False) -> dict:
    """Renames a category (every episode follows). Renaming onto an existing name merges only when asked."""
    src, dst = _find(con, old), checked(con, new)
    if not src:
        raise LookupError("没有这个分类")
    if not dst:
        raise ValueError("分类名不能是空的")
    existing = _find(con, dst)
    if existing and existing != src:
        if not merge:
            raise FileExistsError(f"已经有「{existing}」了，要把「{src}」合并进去吗？")
        dst = existing
    moved = con.execute(f"UPDATE books SET series=?, updated_at=datetime('now') WHERE {EPISODE} AND series=?",
                        (dst, src)).rowcount
    if existing and existing != src:
        con.execute("DELETE FROM media_categories WHERE name=?", (src,))
    else:
        con.execute("UPDATE media_categories SET name=? WHERE name=?", (dst, src))
    _retarget_suggestions(con, src, dst)
    con.commit()
    return {"name": dst, "moved": moved, "merged": bool(existing and existing != src)}


def delete(con, name: str) -> dict:
    """The category goes; its episodes become uncategorized (never deleted)."""
    src = _find(con, name)
    if not src:
        raise LookupError("没有这个分类")
    moved = con.execute(f"UPDATE books SET series=NULL, updated_at=datetime('now') WHERE {EPISODE} AND series=?",
                        (src,)).rowcount
    con.execute("DELETE FROM media_categories WHERE name=?", (src,))
    _retarget_suggestions(con, src, None)
    con.commit()
    return {"moved": moved}


def reorder(con, names: list[str]) -> None:
    for i, n in enumerate(names):
        con.execute("UPDATE media_categories SET ord=? WHERE name=?", (i + 1, n))
    con.commit()


def _retarget_suggestions(con, old: str, new: str | None) -> None:
    for r in con.execute("SELECT id, series_suggestion FROM books WHERE series_suggestion IS NOT NULL").fetchall():
        s = suggestion(r["series_suggestion"])
        if s and s.get("category") == old:
            if new is None:
                s["new"] = True     # the name is no longer on the list: accepting it would create it again
            else:
                s["category"] = new
            con.execute("UPDATE books SET series_suggestion=? WHERE id=?", (json.dumps(s, ensure_ascii=False), r["id"]))


def checked(con, name: str | None) -> str | None:
    """A name to file under: one already on the list is accepted as stored (older ones may be long); a new one
    must fit MAX_NAME. Raises ValueError before anything is written."""
    n = norm(name, limit=False)
    if not n:
        return None
    return _find(con, n) or norm(n)


def set_category(con, book_id: int, name: str | None) -> str | None:
    n = checked(con, name)
    if n:
        n = _ensure(con, n)
    con.execute("UPDATE books SET series=?, series_suggestion=NULL, updated_at=datetime('now') WHERE id=?", (n, book_id))
    con.commit()
    return n


# ---- AI suggestions ------------------------------------------------------------------------------------
def suggestion(raw) -> dict | None:
    """A stored suggestion that names a category (an error marker from a skipped episode is not one)."""
    if not raw:
        return None
    try:
        s = raw if isinstance(raw, dict) else json.loads(raw)
    except ValueError:
        return None
    return s if isinstance(s, dict) and s.get("category") else None


def to_sort(con, source_type: str | None = None, redo: bool = False, everything: bool = False) -> list[int]:
    """Episodes without a category, plus those that only have the import's catch-all default; with everything,
    every episode (to re-sort ones the title rules filed by format, e.g. 核心会员会议)."""
    from .media import DEFAULT_SERIES
    sql = f"SELECT id FROM books WHERE {EPISODE}" + ("" if everything else " AND (series IS NULL OR series=?)")
    params: list = [] if everything else [DEFAULT_SERIES]
    if source_type:
        sql += " AND source_type=?"
        params.append(source_type)
    if not redo:
        # with everything (重新整理), episodes the model skipped before are tried again
        sql += (" AND (series_suggestion IS NULL OR json_extract(series_suggestion, '$.category') IS NULL)"
                if everything else " AND series_suggestion IS NULL")
    return [r["id"] for r in con.execute(sql + " ORDER BY published_at DESC, id DESC", params)]


def estimate(n: int, model: str = "claude-haiku-5-5") -> float:
    if not n:
        return 0.0
    total = 0.0
    for i in range(0, n, BATCH):     # priced per call: Haiku's band depends on one call's prompt, not the sum
        k = min(BATCH, n - i)
        total += cost_usd(model, EST_TOKENS[0] + k * EST_PER_EPISODE_IN, k * EST_TOKENS[1]) or 0
    return round(total, 4)


def _opening(con, book_id: int) -> str:
    return "".join(r["text_s"] or r["text"] for r in con.execute(
        "SELECT text, text_s FROM media_cues WHERE book_id=? ORDER BY ord LIMIT 8", (book_id,)))[:200]


def suggest(con, llm, ids: list[int]) -> list[dict]:
    """One model call per BATCH episodes. Stores each suggestion; never changes books.series."""
    from .media import DEFAULT_SERIES, SERIES_RULES
    formats = {DEFAULT_SERIES, *(n for n, _ in SERIES_RULES)}
    # the import rules' names say how an episode was published (核心会员会议, 会员播客…), not what it is about:
    # left out, or the model files everything by format (seen on Colin's real titles, 2026-12-05)
    names = [c["name"] for c in categories(con) if c["name"] and c["name"] not in formats]
    out: list[dict] = []
    for i in range(0, len(ids), BATCH):
        chunk = [dict(r) for r in con.execute(
            f"SELECT id, title, source_type, published_at FROM books WHERE {EPISODE} AND id IN ({','.join('?' * len(ids[i:i + BATCH]))})",
            ids[i:i + BATCH])]
        if not chunk:
            continue
        system = (
            "You file a learner's podcast and video episodes (mostly Chinese political-economy commentary) into the "
            "learner's own categories by TOPIC: what the episode is about, as the learner would look for it later. "
            "A category is never a format, membership level, series name, guest or channel (not 核心会员分享, 会员播客, "
            "直播, a YouTube channel); ignore those words in titles. Use one of the existing categories whenever one fits "
            "the topic. Only when none fits, propose a short new topic name (2-6 Chinese characters, e.g. 美股投资, "
            "AI产业, 高层人物背景, 家族与白手套, 人脉经营) and set new=true; reuse the same new name for similar episodes "
            "in this batch, and keep the number of new names small. Reply in Chinese.\n"
            "Existing categories: " + ("、".join(names) if names else "(none yet)") + "\n"
            'JSON: {"items": [{"id": number, "category": string, "new": boolean, "reason": one short sentence}]}')
        user = "\n".join(
            f"- id={e['id']} [{'视频' if e['source_type'] == 'video' else '播客'}{'，' + e['published_at'] if e['published_at'] else ''}] "
            f"{e['title']}" + (f"\n  开头：{op}" if (op := _opening(con, e['id'])) else "") for e in chunk)
        data = complete_json(llm, system, user, purpose="category")
        got = {}
        for it in data.get("items") or []:
            try:
                got[int(it.get("id"))] = it
            except (TypeError, ValueError):
                continue
        for e in chunk:
            it = got.get(e["id"])
            try:
                cat = norm(str((it or {}).get("category") or ""))
            except ValueError:
                cat = None
            if cat and cat in formats:
                cat = None   # a publishing format is not a topic (see above)
            if not cat:
                # remembered, so the automatic run does not pay for it again; 重新整理 or explicit ids retry it
                con.execute("UPDATE books SET series_suggestion=? WHERE id=? AND "
                            "(series_suggestion IS NULL OR json_extract(series_suggestion, '$.category') IS NULL)",
                            (json.dumps({"error": "AI 没给出分类"}, ensure_ascii=False), e["id"]))   # keeps an earlier good one
                out.append({"book_id": e["id"], "title": e["title"], "error": "没有给出分类"})
                continue
            known = _find(con, cat)
            s = {"category": known or cat, "new": not known, "reason": str(it.get("reason") or "")[:200]}
            con.execute("UPDATE books SET series_suggestion=? WHERE id=?", (json.dumps(s, ensure_ascii=False), e["id"]))
            out.append({"book_id": e["id"], "title": e["title"], **s})
        con.commit()
    return out


def suggestions(con, source_type: str | None = None) -> list[dict]:
    sql = f"SELECT id, title, source_type, series, series_suggestion FROM books WHERE {EPISODE} AND series_suggestion IS NOT NULL"
    params: list = []
    if source_type:
        sql += " AND source_type=?"
        params.append(source_type)
    out = []
    for r in con.execute(sql + " ORDER BY published_at DESC, id DESC", params):
        s = suggestion(r["series_suggestion"]) or {}
        if s.get("category"):
            s["new"] = not _find(con, s["category"])
            out.append({"book_id": r["id"], "title": r["title"], "source_type": r["source_type"], "current": r["series"], **s})
    return out


def accept(con, ids: list[int] | None = None, source_type: str | None = None) -> int:
    n = 0
    for s in suggestions(con, source_type):
        if ids is None or s["book_id"] in ids:
            set_category(con, s["book_id"], s["category"])
            n += 1
    return n


def dismiss(con, ids: list[int]) -> None:
    con.executemany("UPDATE books SET series_suggestion=NULL WHERE id=?", [(i,) for i in ids])
    con.commit()


# ---- playlists -----------------------------------------------------------------------------------------
def _name(name: str) -> str:
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name or "")).strip()
    if not s:
        raise ValueError("播放列表名不能是空的")
    if len(s) > 40:
        raise ValueError("播放列表名最多 40 个字")
    return s


def playlists(con) -> list[dict]:
    rows = con.execute(
        "SELECT p.id, p.name, p.updated_at, count(b.id) n, coalesce(sum(b.duration_sec), 0) duration, "
        "sum(CASE WHEN pb.completed_at IS NOT NULL THEN 1 ELSE 0 END) done FROM playlists p "
        "LEFT JOIN playlist_items i ON i.playlist_id=p.id LEFT JOIN books b ON b.id=i.book_id "
        "LEFT JOIN playback pb ON pb.book_id=b.id GROUP BY p.id ORDER BY p.updated_at DESC, p.id DESC").fetchall()
    return [{"id": r["id"], "name": r["name"], "count": r["n"], "duration_sec": r["duration"], "done": r["done"] or 0,
             "updated_at": r["updated_at"]} for r in rows]


def create_playlist(con, name: str, book_ids: list[int] | None = None) -> int:
    pid = con.execute("INSERT INTO playlists(name) VALUES (?)", (_name(name),)).lastrowid
    for b in book_ids or []:
        add(con, pid, b, commit=False)
    con.commit()
    return pid


def _playlist_or_raise(con, pid: int):
    p = con.execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone()
    if not p:
        raise LookupError("没有这个播放列表")
    return p


def rename_playlist(con, pid: int, name: str) -> None:
    _playlist_or_raise(con, pid)
    con.execute("UPDATE playlists SET name=?, updated_at=datetime('now') WHERE id=?", (_name(name), pid))
    con.commit()


def delete_playlist(con, pid: int) -> None:
    """The list goes; its episodes stay."""
    _playlist_or_raise(con, pid)
    con.execute("DELETE FROM playlist_items WHERE playlist_id=?", (pid,))
    con.execute("DELETE FROM playlists WHERE id=?", (pid,))
    con.commit()


def add(con, pid: int, book_id: int, commit: bool = True) -> bool:
    """Appends an episode; False when it is already in the list (order unchanged)."""
    _playlist_or_raise(con, pid)
    if not con.execute(f"SELECT 1 FROM books WHERE id=? AND {EPISODE}", (book_id,)).fetchone():
        raise LookupError("没有这一集")
    nxt = con.execute("SELECT coalesce(max(ord), 0) + 1 FROM playlist_items WHERE playlist_id=?", (pid,)).fetchone()[0]
    added = con.execute("INSERT OR IGNORE INTO playlist_items(playlist_id, book_id, ord) VALUES (?,?,?)",
                        (pid, book_id, nxt)).rowcount > 0
    if added:
        con.execute("UPDATE playlists SET updated_at=datetime('now') WHERE id=?", (pid,))
    if commit:
        con.commit()
    return added


def remove(con, pid: int, book_id: int) -> None:
    con.execute("DELETE FROM playlist_items WHERE playlist_id=? AND book_id=?", (pid, book_id))
    con.execute("UPDATE playlists SET updated_at=datetime('now') WHERE id=?", (pid,))
    con.commit()


def reorder_playlist(con, pid: int, book_ids: list[int]) -> None:
    """book_ids in the new order; ids not in the list are ignored, ones left out keep their place after."""
    _playlist_or_raise(con, pid)
    current = [r[0] for r in con.execute("SELECT book_id FROM playlist_items WHERE playlist_id=? ORDER BY ord", (pid,))]
    seen = [b for b in dict.fromkeys(book_ids) if b in current]
    order = seen + [b for b in current if b not in seen]
    con.executemany("UPDATE playlist_items SET ord=? WHERE playlist_id=? AND book_id=?",
                    [(i + 1, pid, b) for i, b in enumerate(order)])
    con.execute("UPDATE playlists SET updated_at=datetime('now') WHERE id=?", (pid,))
    con.commit()


def playlist(con, pid: int) -> dict:
    p = _playlist_or_raise(con, pid)
    items = [dict(r) for r in con.execute(
        "SELECT b.id, b.title, b.source_type, b.series, b.published_at, b.duration_sec, b.transcript_status, "
        "pb.position_sec, pb.completed_at FROM playlist_items i JOIN books b ON b.id=i.book_id "
        "LEFT JOIN playback pb ON pb.book_id=b.id WHERE i.playlist_id=? ORDER BY i.ord", (pid,))]
    for e in items:
        e["listened"] = (1.0 if e["completed_at"] else
                         round(min(1.0, (e["position_sec"] or 0) / e["duration_sec"]), 3) if e["duration_sec"] else None)
    return {"id": p["id"], "name": p["name"], "items": items}


def memberships(con, book_id: int) -> list[int]:
    return [r[0] for r in con.execute("SELECT playlist_id FROM playlist_items WHERE book_id=?", (book_id,))]


# ---- 来源播放列表: one per 来源 (books.series), computed when read ------------------------------------------
# Not stored as playlist_items: every path that sets a 来源 (imports, X videos, uploads, edits, accepted AI
# suggestions, rename/merge/delete of a 来源) is reflected at once, with nothing to keep in step.
def source_playlists(con) -> list[dict]:
    """Every 来源 that has episodes, in the 来源 order the learner set; one query for all counts."""
    sync(con)
    rows = {r["series"]: r for r in con.execute(
        "SELECT b.series, count(*) n, coalesce(sum(b.duration_sec), 0) duration, "
        "sum(CASE WHEN pb.completed_at IS NOT NULL THEN 1 ELSE 0 END) done, max(b.published_at) latest "
        f"FROM books b LEFT JOIN playback pb ON pb.book_id=b.id WHERE b.{EPISODE} AND b.series IS NOT NULL "
        "GROUP BY b.series")}
    out = []
    for c in con.execute("SELECT name FROM media_categories ORDER BY ord, id"):
        r = rows.get(c["name"])
        if r:
            out.append({"name": r["series"], "count": r["n"], "duration_sec": r["duration"], "done": r["done"] or 0,
                        "latest": r["latest"]})
    return out


def source_playlist(con, name: str, order: str = "new") -> dict:
    """The episodes of one 来源 by date: order 'new' (latest first, the default) or 'old'."""
    sync(con)   # a 来源 written by an import is joined to the list here too, so a direct link finds it
    n = norm(name, limit=False)
    stored = _find(con, n) if n else None
    if not stored:
        raise LookupError("没有这个来源")
    direction = "ASC" if order == "old" else "DESC"
    items = [dict(r) for r in con.execute(
        "SELECT b.id, b.title, b.source_type, b.series, b.published_at, b.duration_sec, b.transcript_status, "
        f"pb.position_sec, pb.completed_at FROM books b LEFT JOIN playback pb ON pb.book_id=b.id "
        f"WHERE b.{EPISODE} AND b.series=? "
        f"ORDER BY b.published_at IS NULL, b.published_at {direction}, b.id {direction}", (stored,))]
    for e in items:
        e["listened"] = (1.0 if e["completed_at"] else
                         round(min(1.0, (e["position_sec"] or 0) / e["duration_sec"]), 3) if e["duration_sec"] else None)
    return {"id": f"src:{stored}", "name": stored, "source": stored, "order": "old" if order == "old" else "new",
            "items": items}
