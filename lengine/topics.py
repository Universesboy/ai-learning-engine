"""主题 for episodes (podcasts and videos): what an episode is about, apart from where it comes from.

books.series stays the episode's 来源 (马斯克访谈, 核心会员会议…, set by imports and title rules); a topic never
replaces it. An episode can have several topics. The learner owns the list (media_topics: names and order,
empty ones included) and files episodes by hand, one at a time or many at once. The model only proposes
(books.topic_suggestion, 1-3 topic names per episode); nothing is filed until the learner accepts, and the
learner can rename or drop a proposed topic across every proposal before accepting them all.
"""
from __future__ import annotations

import json
import sqlite3

from .llm import complete_json, cost_usd
from .organize import EPISODE, MAX_NAME, norm

MAX_PER_EPISODE = 3
MAX_KNOWN = 60          # topic names shown to the model as existing (the learner's, then the most proposed)
BATCH = 25                  # episodes per model call: one call sees the whole batch, so names stay consistent
EST_TOKENS = (1600, 140)    # per call fixed prompt, per episode answer (up to 3 names and a reason)
EST_PER_EPISODE_IN = 150    # title, source, date and the subtitles' opening


class Exists(Exception):
    """Renaming onto a name that is already a topic: merge only when asked."""


def _find(con, name: str) -> sqlite3.Row | None:
    """The stored topic that is the same name ignoring case and width (NFKC)."""
    key = name.casefold()
    for r in con.execute("SELECT id, name FROM media_topics"):
        if r["name"].casefold() == key:
            return r
    return None


def _ensure(con, name: str) -> sqlite3.Row:
    found = _find(con, name)
    if found:
        return found
    nxt = con.execute("SELECT coalesce(max(ord), 0) + 1 FROM media_topics").fetchone()[0]
    tid = con.execute("INSERT INTO media_topics(name, ord) VALUES (?,?)", (name, nxt)).lastrowid
    return con.execute("SELECT id, name FROM media_topics WHERE id=?", (tid,)).fetchone()


def _norm(name: str | None, limit: bool = True) -> str | None:
    try:
        return norm(name, limit)
    except ValueError:
        raise ValueError(f"主题名最多 {MAX_NAME} 个字") from None


def _checked(con, name: str | None) -> str:
    """A name to file under: an existing topic as stored, or a new one that fits (raises before writing)."""
    n = _norm(name, limit=False)
    if not n:
        raise ValueError("主题名不能是空的")
    found = _find(con, n)
    return found["name"] if found else _norm(n)


def _type_sql(source_type: str | None, alias: str = "") -> tuple[str, list]:
    return (f" AND {alias}source_type=?", [source_type]) if source_type else ("", [])


def _excluded(con) -> set[str]:
    """Names that say where an episode comes from or how it was published, never what it is about."""
    from .media import DEFAULT_SERIES, SERIES_RULES
    out = {DEFAULT_SERIES, *(n for n, _ in SERIES_RULES)}
    out |= {r[0] for r in con.execute(f"SELECT DISTINCT series FROM books WHERE {EPISODE} AND series IS NOT NULL")}
    return {n.casefold() for n in out if n}


# ---- the learner's list -----------------------------------------------------------------------------------
def topics(con) -> list[dict]:
    counts: dict[int, dict] = {}
    for r in con.execute("SELECT et.topic_id, b.source_type, count(*) n FROM episode_topics et "
                         "JOIN books b ON b.id=et.book_id GROUP BY et.topic_id, b.source_type"):
        counts.setdefault(r["topic_id"], {})[r["source_type"]] = r["n"]
    return [{"name": r["name"], "podcast": counts.get(r["id"], {}).get("podcast", 0),
             "video": counts.get(r["id"], {}).get("video", 0)}
            for r in con.execute("SELECT id, name FROM media_topics ORDER BY ord, id")]


def untagged(con) -> dict:
    out = {"podcast": 0, "video": 0}
    for r in con.execute(f"SELECT source_type, count(*) n FROM books WHERE {EPISODE} AND NOT EXISTS "
                         "(SELECT 1 FROM episode_topics et WHERE et.book_id=books.id) GROUP BY source_type"):
        out[r["source_type"]] = r["n"]
    return out


def sources(con) -> list[dict]:
    """来源 (books.series) with counts per kind; None is 未标来源."""
    out: dict = {}
    for r in con.execute(f"SELECT series, source_type, count(*) n FROM books WHERE {EPISODE} GROUP BY series, source_type"):
        out.setdefault(r["series"], {"name": r["series"], "podcast": 0, "video": 0})[r["source_type"]] = r["n"]
    named = sorted((v for k, v in out.items() if k), key=lambda v: -(v["podcast"] + v["video"]))
    return named + ([out[None]] if None in out else [])


def create(con, name: str) -> str:
    n = _norm(name)
    if not n:
        raise ValueError("主题名不能是空的")
    if _find(con, n):
        raise FileExistsError(f"已经有「{_find(con, n)['name']}」了")
    _ensure(con, n)
    con.commit()
    return n


def rename(con, old: str, new: str, merge: bool = False) -> dict:
    """Every episode follows the new name. Onto an existing topic: merges only when asked."""
    src = _find(con, norm(old, limit=False) or "")
    if not src:
        raise LookupError("没有这个主题")
    dst_name = _checked(con, new)
    existing = _find(con, dst_name)
    if existing and existing["id"] == src["id"]:
        dst_name = _norm(new)          # the same topic in another spelling (ai产业 → AI产业): take the new one
    if existing and existing["id"] != src["id"]:
        if not merge:
            raise Exists(f"已经有「{existing['name']}」了，要把「{src['name']}」合并进去吗？")
        moved = con.execute("INSERT OR IGNORE INTO episode_topics(book_id, topic_id, by, created_at) "
                            "SELECT book_id, ?, by, created_at FROM episode_topics WHERE topic_id=?",
                            (existing["id"], src["id"])).rowcount
        con.execute("DELETE FROM episode_topics WHERE topic_id=?", (src["id"],))
        con.execute("DELETE FROM media_topics WHERE id=?", (src["id"],))
        dst_name = existing["name"]
    else:
        moved = con.execute("SELECT count(*) FROM episode_topics WHERE topic_id=?", (src["id"],)).fetchone()[0]
        con.execute("UPDATE media_topics SET name=? WHERE id=?", (dst_name, src["id"]))
    _rename_in_suggestions(con, src["name"], dst_name)
    con.commit()
    return {"name": dst_name, "moved": moved, "merged": bool(existing and existing["id"] != src["id"])}


def delete(con, name: str) -> dict:
    """The topic goes; its episodes stay (they only lose this topic)."""
    src = _find(con, norm(name, limit=False) or "")
    if not src:
        raise LookupError("没有这个主题")
    moved = con.execute("DELETE FROM episode_topics WHERE topic_id=?", (src["id"],)).rowcount
    con.execute("DELETE FROM media_topics WHERE id=?", (src["id"],))
    _rename_in_suggestions(con, src["name"], None)   # or 全部接受 would bring it back
    con.commit()
    return {"moved": moved}


def reorder(con, names: list[str]) -> None:
    for i, n in enumerate(names):
        con.execute("UPDATE media_topics SET ord=? WHERE name=?", (i + 1, n))
    con.commit()


# ---- filing episodes ------------------------------------------------------------------------------------
def of(con, book_ids: list[int] | None = None) -> dict[int, list[str]]:
    """Each episode's topics, in the learner's order."""
    sql = "SELECT et.book_id, t.name FROM episode_topics et JOIN media_topics t ON t.id=et.topic_id"
    params: list = []
    if book_ids is not None:
        if not book_ids:
            return {}
        sql += f" WHERE et.book_id IN ({','.join('?' * len(book_ids))})"
        params = list(book_ids)
    out: dict[int, list[str]] = {}
    for r in con.execute(sql + " ORDER BY t.ord, t.id", params):
        out.setdefault(r["book_id"], []).append(r["name"])
    return out


def _episodes(con, ids: list[int]) -> list[int]:
    ids = list(dict.fromkeys(int(i) for i in ids))
    found: set[int] = set()
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        found |= {r[0] for r in con.execute(f"SELECT id FROM books WHERE {EPISODE} AND id IN ({','.join('?' * len(chunk))})", chunk)}
    return [i for i in ids if i in found]


def tag(con, book_ids: list[int], add: list[str] = (), remove: list[str] = (), by: str = "me") -> dict:
    """Adds and removes topics on many episodes at once; adding one an episode already has changes nothing."""
    ids = _episodes(con, book_ids)
    if not ids:
        raise LookupError("没有选中节目")
    add_names = [_checked(con, n) for n in add]          # every name is checked before anything is written
    added = removed = 0
    for n in dict.fromkeys(add_names):
        tid = _ensure(con, n)["id"]
        added += con.executemany("INSERT OR IGNORE INTO episode_topics(book_id, topic_id, by) VALUES (?,?,?)",
                                 [(b, tid, by) for b in ids]).rowcount
    for n in remove:
        t = _find(con, norm(n, limit=False) or "")
        if t:
            removed += con.executemany("DELETE FROM episode_topics WHERE book_id=? AND topic_id=?",
                                       [(b, t["id"]) for b in ids]).rowcount
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        con.execute(f"UPDATE books SET updated_at=datetime('now') WHERE id IN ({','.join('?' * len(chunk))})", chunk)
    con.commit()
    return {"episodes": len(ids), "added": added, "removed": removed}


def set_topics(con, book_id: int, names: list[str]) -> list[str]:
    """One episode's full set (the episode page). Topics it keeps keep who filed them."""
    if not _episodes(con, [book_id]):
        raise LookupError("没有这一集")
    wanted = list(dict.fromkeys(_checked(con, n) for n in names))
    current = of(con, [book_id]).get(book_id, [])
    gone = [n for n in current if n not in wanted]
    new = [n for n in wanted if n not in current]
    if gone or new:
        tag(con, [book_id], add=new, remove=gone)
    return of(con, [book_id]).get(book_id, [])


def from_source(con, name: str) -> dict:
    """A 来源 that is really a topic (a 分类 from before topics existed): its episodes get it as a topic and lose
    it as a source."""
    rows = [r[0] for r in con.execute(f"SELECT id FROM books WHERE {EPISODE} AND series=?", (name,))]
    if not rows:
        raise LookupError("没有这个来源")
    tag(con, rows, add=[name])
    con.execute(f"UPDATE books SET series=NULL WHERE {EPISODE} AND series=?", (name,))
    con.execute("DELETE FROM media_categories WHERE name=?", (name,))
    con.commit()
    return {"moved": len(rows), "name": _checked(con, name)}


# ---- AI proposals ---------------------------------------------------------------------------------------
def suggestion(raw) -> dict | None:
    """A stored proposal that names topics (an error marker from a skipped episode is not one)."""
    if not raw:
        return None
    try:
        s = raw if isinstance(raw, dict) else json.loads(raw)
    except ValueError:
        return None
    return s if isinstance(s, dict) and s.get("topics") else None


def to_sort(con, source_type: str | None = None, everything: bool = False, since: str | None = None) -> list[int]:
    """Episodes without a topic and without a proposal; with everything, also ones that have topics (重新整理)
    and ones the model skipped before, except those skipped during this run (since: when the run started), so a
    run never pays for the same skip twice."""
    sql = f"SELECT id FROM books WHERE {EPISODE}"
    params: list = []
    if everything:
        sql += " AND (topic_suggestion IS NULL OR json_extract(topic_suggestion, '$.topics') IS NULL)"
        if since:   # not again in this run: skipped, dismissed or accepted (updated_at) since it started
            sql += (" AND coalesce(json_extract(topic_suggestion, '$.at'), '') < ?"
                    " AND (topic_suggestion IS NOT NULL OR coalesce(updated_at, '') < ?)")
            params += [since, since]
    else:
        sql += " AND topic_suggestion IS NULL AND NOT EXISTS (SELECT 1 FROM episode_topics et WHERE et.book_id=books.id)"
    t, tp = _type_sql(source_type)
    return [r[0] for r in con.execute(sql + t + " ORDER BY published_at DESC, id DESC", params + tp)]


def now(con) -> str:
    return con.execute("SELECT datetime('now')").fetchone()[0]


def estimate(n: int, model: str = "claude-haiku-5-5") -> float:
    if not n:
        return 0.0
    total = 0.0
    for i in range(0, n, BATCH):     # priced per call: a model's price band depends on one call's prompt size
        k = min(BATCH, n - i)
        total += cost_usd(model, EST_TOKENS[0] + k * EST_PER_EPISODE_IN, k * EST_TOKENS[1]) or 0
    return round(total, 4)


def _opening(con, book_id: int) -> str:
    return "".join(r["text_s"] or r["text"] for r in con.execute(
        "SELECT text, text_s FROM media_cues WHERE book_id=? ORDER BY ord LIMIT 10", (book_id,)))[:200]


SYSTEM = (
    "You sort a learner's podcast and video episodes by TOPIC: what each episode is about, as the learner would "
    "look for it later across sources (e.g. what Musk, Jensen Huang and a Chinese political commentator each said "
    "about the same thing). Give each episode 1 to 3 topics, most important first; one is fine when that is all it "
    "covers. A topic is never a format, membership level, series, channel, show, source or the speaker's own name "
    "(not 核心会员会议, 会员播客, 直播, 访谈, 马斯克访谈, 马斯克, 黄仁勋, 巴菲特). Prefer the existing topics whenever "
    "one fits. Only when none fits, use a short new topic name (2-8 Chinese characters, e.g. AI产业, 美股投资, "
    "SpaceX与航天, 电动车与特斯拉, 中美关系, 高层人物背景, 价值投资, 创业与管理); reuse the same new name for similar "
    "episodes and keep new names few and broad: a library of a thousand episodes should end up with a few dozen "
    "topics, so a near-synonym of an existing topic (政府效率改革 vs DOGE与政府效率) is the existing topic. "
    "Reply in Chinese.\n"
    "Existing topics: {names}\n"
    'JSON: {{"items": [{{"id": number, "topics": [string], "reason": one short sentence}}]}}')


def suggest(con, llm, ids: list[int]) -> list[dict]:
    """One model call per BATCH episodes. Stores proposals only; never files an episode."""
    excluded = _excluded(con)
    names = [t["name"] for t in topics(con)]
    # names the model already made up in earlier batches count as existing too: each page request is one batch,
    # and without them every batch invents its own spelling (1286 live episodes gave 489 names, 2026-12-07)
    names += [t["name"] for t in suggestions(con, limit=0)["topics"][:MAX_KNOWN] if t["name"] not in names]
    out: list[dict] = []
    for i in range(0, len(ids), BATCH):
        part = ids[i:i + BATCH]
        chunk = [dict(r) for r in con.execute(
            f"SELECT id, title, source_type, series, published_at FROM books WHERE {EPISODE} "
            f"AND id IN ({','.join('?' * len(part))})", part)]
        if not chunk:
            continue
        system = SYSTEM.format(names="、".join(names) if names else "(none yet)")
        user = "\n".join(
            f"- id={e['id']} [{'视频' if e['source_type'] == 'video' else '播客'}"
            f"{'，' + e['series'] if e['series'] else ''}{'，' + e['published_at'] if e['published_at'] else ''}] {e['title']}"
            + (f"\n  开头：{op}" if (op := _opening(con, e['id'])) else "") for e in chunk)
        data = complete_json(llm, system, user, purpose="topics")
        got = {}
        for it in data.get("items") or []:
            try:
                got[int(it.get("id"))] = it
            except (TypeError, ValueError, AttributeError):
                continue
        for e in chunk:
            it = got.get(e["id"]) or {}
            raw = it.get("topics")
            picked: list[str] = []
            for t in raw if isinstance(raw, list) else [raw] if isinstance(raw, str) else []:
                try:
                    n = norm(str(t or ""))
                except ValueError:
                    continue
                known = _find(con, n) if n else None
                if not n or (not known and n.casefold() in excluded):
                    continue      # a source or format is not a topic (see SYSTEM)
                n = known["name"] if known else n
                if n not in picked:
                    picked.append(n)
            picked = picked[:MAX_PER_EPISODE]
            if not picked:
                # remembered, so the automatic run does not pay for it again; 重新整理 retries it
                con.execute("UPDATE books SET topic_suggestion=? WHERE id=? AND "
                            "(topic_suggestion IS NULL OR json_extract(topic_suggestion, '$.topics') IS NULL)",
                            (json.dumps({"error": "AI 没给出主题", "at": now(con)}, ensure_ascii=False), e["id"]))
                out.append({"book_id": e["id"], "title": e["title"], "error": "没有给出主题"})
                continue
            s = {"topics": picked, "reason": str(it.get("reason") or "")[:200]}
            con.execute("UPDATE books SET topic_suggestion=? WHERE id=?", (json.dumps(s, ensure_ascii=False), e["id"]))
            out.append({"book_id": e["id"], "title": e["title"], **s})
            names += [n for n in picked if n not in names]   # the next batch sees the names this one made up
        con.commit()
    return out


def _pending(con, source_type: str | None = None):
    t, params = _type_sql(source_type)
    for r in con.execute(f"SELECT id, title, source_type, series, topic_suggestion FROM books WHERE {EPISODE} "
                         f"AND topic_suggestion IS NOT NULL{t} ORDER BY published_at DESC, id DESC", params):
        s = suggestion(r["topic_suggestion"])
        if s:
            yield r, s


def suggestions(con, source_type: str | None = None, limit: int = 60) -> dict:
    """Pending proposals: how many, every proposed topic with its count (new ones marked), and the first rows."""
    known = {t["name"].casefold() for t in topics(con)}
    rows, per_topic, n = [], {}, 0
    current = None
    for r, s in _pending(con, source_type):
        n += 1
        for name in s["topics"]:
            per_topic[name] = per_topic.get(name, 0) + 1
        if len(rows) < limit:
            rows.append(r)
    if rows:
        current = of(con, [r["id"] for r in rows])
    return {
        "count": n,
        "topics": sorted(({"name": k, "count": v, "new": k.casefold() not in known} for k, v in per_topic.items()),
                         key=lambda x: -x["count"]),
        "rows": [{"book_id": r["id"], "title": r["title"], "source_type": r["source_type"], "source": r["series"],
                  "current": (current or {}).get(r["id"], []), "topics": suggestion(r["topic_suggestion"])["topics"],
                  "new": [t for t in suggestion(r["topic_suggestion"])["topics"] if t.casefold() not in known],
                  "reason": suggestion(r["topic_suggestion"]).get("reason", "")} for r in rows],
    }


def accept(con, ids: list[int] | None = None, source_type: str | None = None) -> int:
    """Files the proposed topics (marked by=ai) and clears the proposals. Existing topics stay."""
    picked = [(r["id"], s["topics"]) for r, s in _pending(con, source_type) if ids is None or r["id"] in ids]
    for book_id, names in picked:
        good = []
        for n in names:
            try:
                good.append(_checked(con, n))
            except ValueError:
                continue
        for n in dict.fromkeys(good):
            tid = _ensure(con, n)["id"]
            con.execute("INSERT OR IGNORE INTO episode_topics(book_id, topic_id, by) VALUES (?,?, 'ai')", (book_id, tid))
        con.execute("UPDATE books SET topic_suggestion=NULL, updated_at=datetime('now') WHERE id=?", (book_id,))
    con.commit()
    return len(picked)


def dismiss(con, ids: list[int]) -> None:
    """Dropped proposals are remembered as dismissed, so the automatic run does not propose them again."""
    mark = json.dumps({"error": "不要", "at": now(con)}, ensure_ascii=False)
    con.executemany("UPDATE books SET topic_suggestion=? WHERE id=?", [(mark, i) for i in ids])
    con.commit()


def _rename_in_suggestions(con, old: str, new: str | None) -> int:
    """Renames (or with new=None drops) a topic inside every pending proposal; a proposal left empty goes."""
    n = 0
    key = old.casefold()
    for r in con.execute("SELECT id, topic_suggestion FROM books WHERE topic_suggestion IS NOT NULL").fetchall():
        s = suggestion(r["topic_suggestion"])
        if not s or not any(t.casefold() == key for t in s["topics"]):
            continue
        names = list(dict.fromkeys(new if t.casefold() == key else t for t in s["topics"] if new or t.casefold() != key))
        val = (json.dumps({**s, "topics": names}, ensure_ascii=False) if names
               else json.dumps({"error": "不要", "at": now(con)}, ensure_ascii=False))
        con.execute("UPDATE books SET topic_suggestion=? WHERE id=?", (val, r["id"]))
        n += 1
    return n


def edit_suggested(con, old: str, new: str | None) -> dict:
    """Before accepting: rename a proposed topic in every proposal (onto an existing name merges), or drop it."""
    old_n = norm(old, limit=False)
    if not old_n:
        raise ValueError("主题名不能是空的")
    new_n = _checked(con, new) if new is not None else None
    if new_n and new_n.casefold() == old_n.casefold() and not _find(con, new_n):
        new_n = _norm(new)             # only the spelling changes
    n = _rename_in_suggestions(con, old_n, new_n)
    con.commit()
    return {"changed": n, "name": new_n}
