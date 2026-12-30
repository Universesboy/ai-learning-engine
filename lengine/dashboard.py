"""Dashboard data, computed from the database only (no placeholders).

Everything is aggregated with a fixed number of queries per page, so the cost does not grow with one
query per concept as the library grows.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone

from . import clock, daily, feedback, mastery, practice, review
from .db import rows
from .llm import cost_usd, rates

STATUS_WEAK = ("needs_relearning", "shaky", "cannot_apply_yet")


def _progress(con: sqlite3.Connection, book_id: int | None = None, until: str | None = None,
              now: datetime | None = None) -> dict[int, dict]:
    """Five-dimension mastery per concept with any evidence (two queries). With `until` (history replay),
    decay is left out: the cards only hold their current state, not their state on that day."""
    ids = None
    if book_id:
        ids = [r[0] for r in con.execute("SELECT id FROM concepts WHERE book_id=?", (book_id,))]
    ev = practice.evidence(con, ids, until)
    rec = {} if until else review.recall_map(con, list(ev), now)
    return {cid: mastery.concept_status(e, {d: v["recall"] for d, v in rec.get(cid, {}).items()})
            for cid, e in ev.items()}


def _cards(con: sqlite3.Connection, book_id: int | None, now: datetime) -> dict[int, dict]:
    """Per concept: the earliest due dimension and the lowest recall probability."""
    ids = [r[0] for r in con.execute("SELECT id FROM concepts WHERE book_id=?", (book_id,))] if book_id else None
    out = {}
    for cid, dims in review.recall_map(con, ids, now).items():
        out[cid] = {"due": min(v["due"] for v in dims.values()),
                    "retrievability": min(v["recall"] for v in dims.values())}
    return out


def _end_of_today(now: datetime) -> datetime:
    local = clock.local(now)
    return datetime.combine(local.date(), time(23, 59, 59), tzinfo=local.tzinfo).astimezone(timezone.utc)


def _concepts(con, book_id: int | None, now: datetime) -> list[dict]:
    sql = ("SELECT c.id, c.book_id, c.chapter_id, c.name, c.kind, c.form, c.pages, c.summary FROM concepts c"
           + (" WHERE c.book_id=?" if book_id else ""))
    cs = rows(con.execute(sql, (book_id,) if book_id else ()))
    prog, cards = _progress(con, book_id, now=now), _cards(con, book_id, now)
    empty = mastery.concept_status({})
    for c in cs:
        c.update(prog.get(c["id"], empty))
        card = cards.get(c["id"])
        c["due"] = card["due"] if card else None
        c["forgetting_risk"] = round(1 - card["retrievability"], 3) if card else None
        c["pages"] = json.loads(c["pages"] or "[]")
    return cs


def _usage(con, book_id: int | None = None) -> dict:
    # priced per call band: Haiku's higher card applies to single prompts over 100k tokens, not to totals
    sql = ("SELECT purpose, model, prompt_tokens > 100000 big, count(*) calls, sum(prompt_tokens) prompt_tokens, "
           "sum(completion_tokens) completion_tokens, round(sum(seconds),1) seconds FROM llm_usage"
           + (" WHERE book_id=?" if book_id else "") + " GROUP BY purpose, model, big")
    merged: dict[tuple, dict] = {}
    for u in rows(con.execute(sql, (book_id,) if book_id else ())):
        pt, ct = u["prompt_tokens"] or 0, u["completion_tokens"] or 0
        r = rates(u["model"], bool(u["big"]))
        c = None if r is None else (pt * r[0] + ct * r[1]) / 1e6
        m = merged.setdefault((u["purpose"], u["model"]), {"purpose": u["purpose"], "model": u["model"], "calls": 0,
                                                            "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0, "usd": 0.0})
        m["calls"] += u["calls"]; m["prompt_tokens"] += pt; m["completion_tokens"] += ct; m["seconds"] += u["seconds"] or 0
        m["usd"] = None if c is None or m["usd"] is None else m["usd"] + c
    items = list(merged.values())
    total = 0.0
    for u in items:
        u["seconds"] = round(u["seconds"], 1)
        if u["usd"] is not None:
            u["usd"] = round(u["usd"], 4)
            total += u["usd"]
    return {"items": items, "usd": round(total, 4), "calls": sum(u["calls"] for u in items)}


def _book_format(b: dict) -> str | None:
    from .reader import book_format  # reader imports nothing from here; kept local like the others below
    return book_format(b)


def _book_summary(b: dict, concepts: list[dict], chapters: list[dict], due_cut: str) -> dict:
    total = len(concepts)
    mastered = sum(c["status"] == "mastered" for c in concepts)
    started = sum(c["status"] != "not_started" for c in concepts)
    # front matter, appendices and acknowledgements that are not planned for mapping don't count as "unfinished"
    planned = [ch for ch in chapters if ch.get("map_status") != "not_planned" or ch.get("map_built_at")]
    mapped = sum(1 for ch in planned if ch.get("map_built_at"))
    chapters = planned
    return {
        **{k: b.get(k) for k in ("id", "title", "author", "category", "domain", "created_at", "page_count", "status",
                                 "kind", "collection_prefix", "source_type")},
        "format": _book_format(b),
        "category_suggestion": _suggestion(b),
        "chapters": len(chapters), "chapters_mapped": mapped, "concepts": total, "mastered": mastered,
        "started": started, "weak": sum(c["status"] in STATUS_WEAK for c in concepts),
        "due": sum(1 for c in concepts if c["due"] and c["due"] <= due_cut),
        "progress": round(mastered / total, 3) if total else 0.0,
        "ai_status": "done" if chapters and mapped == len(chapters) else "partial" if mapped else "not_started",
    }


def _suggestion(b: dict) -> dict | None:
    from .shelf import suggestion
    return suggestion(b)


def _job_brief(con, job: dict) -> dict:
    from .pipeline import STAGES
    k = con.execute("SELECT done, total FROM job_stages WHERE job_id=? AND stage='knowledge'", (job["id"],)).fetchone()
    return {**job, "stage_label": dict(STAGES).get(job["stage"], job["stage"]),
            "chapters_done": k["done"] if k else 0, "chapters_total": k["total"] if k else 0}


def library(con: sqlite3.Connection, now: datetime | None = None, episodes: bool = False) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    due_cut = _end_of_today(now).isoformat()
    # podcasts and videos have their own sections; the library is the bookshelf (episodes=True: everything)
    books = rows(con.execute("SELECT * FROM books" + ("" if episodes else " WHERE coalesce(source_type,'book')='book'") +
                             " ORDER BY id DESC"))
    concepts = _concepts(con, None, now)
    chapters = rows(con.execute("SELECT id, book_id, map_built_at, map_status FROM chapters"))
    jobs = {r["book_id"]: r for r in rows(con.execute(
        "SELECT j.id, j.book_id, j.status, j.stage, j.estimate_usd, j.error FROM jobs j "
        "WHERE j.id IN (SELECT max(id) FROM jobs GROUP BY book_id)"))}
    last = {r["book_id"]: r["last"] for r in con.execute(
        "SELECT c.book_id, max(a.created_at) last FROM attempts a JOIN concepts c ON c.id=a.concept_id GROUP BY c.book_id")}
    repair = defaultdict(int)
    from .knowledge import chapters_needing_repair
    for ch in chapters_needing_repair(con):
        repair[ch["book_id"]] += 1
    from .reader import shelf_state
    reading = shelf_state(con)
    from .annotations import counts as record_counts
    recs = record_counts(con)
    out = []
    for b in books:
        s = _book_summary(b, [c for c in concepts if c["book_id"] == b["id"]],
                          [ch for ch in chapters if ch["book_id"] == b["id"]], due_cut)
        s["last_studied"] = last.get(b["id"])
        s["needs_repair"] = repair.get(b["id"], 0)
        s["job"] = _job_brief(con, jobs[b["id"]]) if b["id"] in jobs else None
        s["reading"] = reading.get(b["id"])
        s["records"] = recs.get(b["id"])   # 划线 · 笔记 · 待解决的疑问, for the shelf card
        out.append(s)
    return out


def _mastery_trend(con, days: int = 30) -> list[dict]:
    """Concepts mastered as of the end of each day that had attempts (replayed from history)."""
    day_rows = [r["day"] for r in con.execute(
        "SELECT DISTINCT date(created_at) day FROM attempts ORDER BY day DESC LIMIT ?", (days,))]
    out = []
    for day in reversed(day_rows):
        nxt = (datetime.fromisoformat(day) + timedelta(days=1)).strftime("%Y-%m-%d")
        prog = _progress(con, until=nxt)
        n = con.execute("SELECT count(*) n, round(avg(score),3) avg FROM attempts WHERE date(created_at)=? "
                        f"AND question_id NOT IN {feedback.WRONG}", (day,)).fetchone()
        out.append({"day": day, "mastered": sum(p["status"] == "mastered" for p in prog.values()),
                    "evidence": len(prog), "attempts": n["n"], "avg_score": n["avg"]})
    return out


def _feed(con: sqlite3.Connection) -> dict:
    """What 今天 offers to pick up again: episodes in progress, what came in lately, the text being read and the
    articles not read yet. Small on purpose: the page used to load every episode to find these few."""
    ep = ("SELECT b.id, b.title, b.series, b.source_type kind, b.duration_sec, b.published_at, b.created_at, p.position_sec, p.updated_at listened_at "
          "FROM books b LEFT JOIN playback p ON p.book_id=b.id WHERE b.source_type IN ('podcast','video') ")
    listening = rows(con.execute(ep + "AND p.completed_at IS NULL AND p.position_sec > 5 ORDER BY p.updated_at DESC LIMIT 3"))
    for e in listening:
        e["listened"] = round(min(1.0, e["position_sec"] / e["duration_sec"]), 3) if e["duration_sec"] else None
    # an import can bring in years of old episodes at once: within one day of arrival the latest published come first
    fresh = rows(con.execute(ep + "AND p.book_id IS NULL ORDER BY date(b.created_at) DESC, b.published_at DESC, b.id DESC LIMIT 5"))
    reading = con.execute(
        "SELECT b.id, b.title, b.source_type kind, r.progression, r.updated_at FROM reading_state r JOIN books b ON b.id=r.book_id "
        "LEFT JOIN article_meta m ON m.book_id=b.id WHERE r.finished_at IS NULL AND r.progression > 0 AND m.deleted_at IS NULL "
        "AND coalesce(m.status, 'reading') NOT IN ('read', 'practiced') ORDER BY r.updated_at DESC LIMIT 1").fetchone()
    unread = ("FROM article_meta m JOIN books b ON b.id=m.book_id WHERE b.source_type='article' AND m.status='unread' AND m.deleted_at IS NULL")
    return {
        "listening": listening, "fresh": fresh, "reading": dict(reading) if reading else None,
        "unread_count": con.execute("SELECT count(*) " + unread).fetchone()[0],
        "unread": rows(con.execute("SELECT b.id, b.title, b.author, b.created_at, substr(m.conclusion, 1, 160) conclusion " + unread +
                                   " ORDER BY coalesce(m.collected_on, date(b.created_at)) DESC, b.id DESC LIMIT 4")),
    }


def overview(con: sqlite3.Connection, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    due_cut = _end_of_today(now).isoformat()
    everything = library(con, now, episodes=True)   # "正在学习" and repairs include podcast/video episodes
    lib = [b for b in everything if (b.get("source_type") or "book") == "book"]
    concepts = _concepts(con, None, now)
    titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM books")}  # episodes too
    total = len(concepts)
    mastered = sum(c["status"] == "mastered" for c in concepts)
    weak = sorted((c for c in concepts if c["status"] in STATUS_WEAK), key=lambda c: c["mastery"])[:8]
    due = sorted((c for c in concepts if c["due"] and c["due"] <= due_cut), key=lambda c: c["due"])
    recent = rows(con.execute(
        "SELECT a.id, a.created_at, a.score, a.error_type, COALESCE(a.dim, q.dim, q.level) level, q.qtype, c.id concept_id, c.name concept, c.book_id "
        "FROM attempts a JOIN questions q ON q.id=a.question_id JOIN concepts c ON c.id=a.concept_id "
        "ORDER BY a.id DESC LIMIT 12"))
    for r in recent:
        r["book"] = titles.get(r["book_id"])
    learning = sorted((b for b in everything if b["started"]), key=lambda b: b["last_studied"] or "", reverse=True)
    status_counts = defaultdict(int)
    for c in concepts:
        status_counts[c["status"]] += 1
    trend = _mastery_trend(con)
    week_ago = trend[-8]["mastered"] if len(trend) >= 8 else (trend[0]["mastered"] if trend else 0)
    return {
        "kpis": {
            # the same concepts 今日复习 will offer now, plus the cards falling due later today
            "due_today": len({c["id"] for c in due} | {i["concept_id"] for i in daily.queue(con, now)}), "books": len(lib), "books_learning": sum((b.get("source_type") or "book") == "book" for b in learning),
            "concepts": total, "mastered": mastered, "mastery_rate": round(mastered / total, 4) if total else 0.0,
            "with_evidence": sum(c["status"] != "not_started" for c in concepts),
            "attempts": con.execute("SELECT count(*) FROM attempts").fetchone()[0],
            "mastered_change": mastered - week_ago if trend else None,
        },
        "status_counts": dict(status_counts),
        "due": [{**{k: c[k] for k in ("id", "name", "book_id", "due", "forgetting_risk", "status")},
                 "book": titles.get(c["book_id"])} for c in due[:10]],
        "weak": [{**{k: c[k] for k in ("id", "name", "book_id", "status", "mastery", "can_apply")},
                  "book": titles.get(c["book_id"])} for c in weak],
        "recent": recent, "learning": learning[:4], "books": lib[:4], "trend": trend, "usage": _usage(con),
        "feed": _feed(con),
        "needs_repair": sum(b["needs_repair"] for b in lib),   # the repair banner works on the bookshelf
    }


def book_detail(con: sqlite3.Connection, book_id: int, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    due_cut = _end_of_today(now).isoformat()
    book = dict(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    from .reader import book_format, get_position
    fmt = book_format(book)
    book["format"] = fmt
    book["source_kind"] = "pdf" if fmt == "pdf" else "text"  # text: "pages" are paragraphs (Markdown, text, EPUB)
    book["reading"] = get_position(con, book_id)
    book["category_suggestion"] = _suggestion(book)
    chapters = rows(con.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY ord", (book_id,)))
    concepts = _concepts(con, book_id, now)
    prereq = rows(con.execute(
        "SELECT p.concept_id source, p.requires_id target FROM prerequisites p JOIN concepts c ON c.id=p.concept_id "
        "WHERE c.book_id=?", (book_id,)))
    from .knowledge import chapters_needing_repair
    repair_ids = {c["id"] for c in chapters_needing_repair(con, book_id)}
    for ch in chapters:
        cs = [c for c in concepts if c["chapter_id"] == ch["id"]]
        ch["concepts"] = len(cs)
        ch["mastered"] = sum(c["status"] == "mastered" for c in cs)
        ch["started"] = sum(c["status"] != "not_started" for c in cs)
        ch["weak"] = sum(c["status"] in STATUS_WEAK for c in cs)
        ch["due"] = sum(1 for c in cs if c["due"] and c["due"] <= due_cut)
        ch["needs_repair"] = ch["id"] in repair_ids
        for k in ("core_ideas", "arguments", "cases"):
            ch[k] = json.loads(ch.get(k) or "[]")
    from . import practice
    return {"book": book, "summary": _book_summary(book, concepts, chapters, due_cut), "chapters": chapters,
            "concepts": concepts, "prerequisites": prereq, "mistakes": practice.mistakes(con, book_id)[:30],
            "usage": _usage(con, book_id)}


def field(con: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Every concept in the library with its mastery state, laid out book > chapter (for the overview map)."""
    now = now or datetime.now(timezone.utc)
    concepts = _concepts(con, None, now)
    chapters = {r["id"]: dict(r) for r in con.execute("SELECT id, book_id, ord, title FROM chapters")}
    # podcast/video episodes appear once they have concepts (122 empty episodes would only add blank headings)
    books = rows(con.execute("SELECT id, title FROM books WHERE coalesce(source_type,'book')='book' "
                             "OR id IN (SELECT DISTINCT book_id FROM concepts) ORDER BY id"))
    order = {b["id"]: i for i, b in enumerate(books)}
    concepts.sort(key=lambda c: (order.get(c["book_id"], 0), chapters.get(c["chapter_id"], {}).get("ord", 0), c["id"]))
    return {"books": books,
            "chapters": [{"id": ch["id"], "book_id": ch["book_id"], "ord": ch["ord"], "title": ch["title"]}
                         for ch in sorted(chapters.values(), key=lambda ch: (order.get(ch["book_id"], 0), ch["ord"]))],
            "concepts": [[c["id"], c["chapter_id"], c["name"], c["status"],
                          None if c["forgetting_risk"] is None else round(1 - c["forgetting_risk"], 2)] for c in concepts]}


def graph(con: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Everything the knowledge graph page draws: books, chapters (topic level), concepts with mastery,
    evidence-backed relations and the chapter maps' own prerequisites. The page builds its views client-side."""
    now = now or datetime.now(timezone.utc)
    concepts = _concepts(con, None, now)
    books = rows(con.execute("SELECT id, title, author FROM books WHERE coalesce(source_type,'book')='book' "
                             "OR id IN (SELECT DISTINCT book_id FROM concepts) ORDER BY id"))
    count = defaultdict(int)
    for c in concepts:
        count[c["chapter_id"]] += 1
    chapters = [{"id": r["id"], "book_id": r["book_id"], "ord": r["ord"], "title": r["title"], "concepts": count[r["id"]],
                 "summary": r["summary"]} for r in con.execute("SELECT id, book_id, ord, title, summary FROM chapters ORDER BY book_id, ord")
                if count[r["id"]]]
    return {
        "books": books, "chapters": chapters,
        "concepts": [[c["id"], c["chapter_id"], c["book_id"], c["name"], c["status"]] for c in concepts],
        "relations": [[r[0], r[1], r[2], r[3], r[4]] for r in con.execute(
            "SELECT id, source_id, target_id, type, confidence FROM relations")],
        "prerequisites": [[r[0], r[1]] for r in con.execute("SELECT concept_id, requires_id FROM prerequisites")],
    }


# kept for the scripted run and older callers
def home(con: sqlite3.Connection) -> dict:
    o = overview(con)
    return {"books": library(con), "trend": o["trend"], "recent": o["recent"], "usage": o["usage"]["items"],
            "due_total": o["kpis"]["due_today"]}


def book_overview(con: sqlite3.Connection, book_id: int) -> dict:
    d = book_detail(con, book_id)
    weak = [c for c in d["concepts"] if c["status"] in STATUS_WEAK]
    return {**d, "weak": weak, "due": review.due_cards(con, book_id)}
