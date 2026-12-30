"""Today's review: which concepts, which dimension, in what order, within the daily limit.

A concept enters today's queue when one of its dimension cards is due, or when a dimension's shown score
has decayed below the weak line. It also comes back the day after its last answer while a dimension was never
asked and everything before it in the chain is fine: a right first answer says nothing about the other four, and
waiting for its own card would leave them untested for a week. One such step per concept per day. For each concept the review rule (mastery.next_step) picks the dimension:
the first weak link in understand > recall > explain > reason > apply, or a spot check when all are solid.
The queue is ordered by the lowest recall probability first. Concepts never practised are for learning,
not review, so they are not in the queue. When nothing is due, warmup() offers a few of them to start with;
answering one gives it cards, and from then on it comes back here like any other.
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, time, timezone
from itertools import zip_longest

from . import clock, mastery, practice, recall, review
from .db import rows

DAILY_LIMIT = int(os.environ.get("REVIEW_DAILY_LIMIT", "20"))
WARMUP = 5
WARMUP_WHY = "还没练过：先看一眼要点，再答一道理解题"


def _start_of_day_utc(now: datetime) -> str:
    local = clock.local(now)
    start = datetime.combine(local.date(), time(0, 0), tzinfo=local.tzinfo).astimezone(timezone.utc)
    return start.strftime("%Y-%m-%d %H:%M:%S")


def answered_today(con: sqlite3.Connection, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    n = con.execute("SELECT count(*) FROM attempts WHERE created_at >= ?", (_start_of_day_utc(now),)).fetchone()[0]
    return n + recall.reviewed_today(con, now)   # a look back at one of the learner's records counts as one


def queue(con: sqlite3.Connection, now: datetime | None = None, book_id: int | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    cards_by = review.recall_map(con, None, now)
    ev = practice.evidence(con)
    ids = sorted(set(cards_by) | set(ev))
    if not ids:
        return []
    meta = {r["id"]: r for r in rows(con.execute(
        f"SELECT c.id, c.name, c.book_id, b.title book FROM concepts c JOIN books b ON b.id=c.book_id "
        f"WHERE c.id IN ({','.join('?' * len(ids))})", ids))}
    out = []
    now_iso = now.isoformat()
    start = _start_of_day_utc(now)
    today_ids = {r[0] for r in con.execute("SELECT DISTINCT concept_id FROM attempts WHERE created_at >= ?", (start,))}
    for cid in ids:
        m = meta.get(cid)
        if not m or (book_id and m["book_id"] != book_id):
            continue
        cards = cards_by.get(cid, {})
        rec = {d: v["recall"] for d, v in cards.items()}
        st = mastery.concept_status(ev.get(cid, {}), rec)
        if st["status"] == "not_started":
            continue
        dims = st["dims"]
        due = [d for d, v in cards.items() if v["due"] <= now_iso]
        decayed = [d for d in mastery.DIMS if dims[d]["n"] and dims[d]["level"] < mastery.WEAK]
        step = mastery.next_step(dims)
        untested = not dims[step["dim"]]["n"] and cid not in today_ids
        if not due and not decayed and not untested:
            continue
        lowest = min(rec.values()) if rec else 1.0
        out.append({"concept_id": cid, "name": m["name"], "book_id": m["book_id"], "book": m["book"],
                    "dim": step["dim"], "action": step["action"], "why": step["why"],
                    "retrievability": round(lowest, 3), "due_dims": due, "mastery": st["mastery"],
                    "status": st["status"], "dims": {d: dims[d]["shown"] for d in mastery.DIMS}})
    out.sort(key=lambda x: (x["retrievability"], x["mastery"]))
    return out


def warmup(con: sqlite3.Connection, skip: list[int] | None = None, only: list[int] | None = None, n: int = WARMUP) -> list[dict]:
    """Concepts never practised, to start with: one book after another (the ones read or studied last first), within
    a book the most important first and prerequisites before what builds on them. Free: reads only.
    only: just these, in this order (a round that has started keeps its concepts)."""
    ev = practice.evidence(con)
    skipped = set(skip or [])
    found = rows(con.execute(
        "SELECT c.id, c.name, c.book_id, b.title book, "
        "(SELECT group_concat(p.requires_id) FROM prerequisites p WHERE p.concept_id=c.id) needs "
        "FROM concepts c JOIN books b ON b.id=c.book_id LEFT JOIN chapters ch ON ch.id=c.chapter_id "
        "LEFT JOIN article_meta m ON m.book_id=b.id LEFT JOIN reading_state r ON r.book_id=b.id "
        "LEFT JOIN (SELECT book_id, max(updated_at) at FROM playback GROUP BY book_id) l ON l.book_id=b.id "
        "WHERE m.deleted_at IS NULL "
        "ORDER BY max(coalesce(r.updated_at,''), coalesce(l.at,'')) DESC, b.id DESC, "
        "c.importance DESC, ch.ord, c.id"))
    fresh = {c["id"]: c for c in found if c["id"] not in ev and c["id"] not in skipped}
    if only is not None:
        chosen = [fresh[i] for i in dict.fromkeys(only) if i in fresh]
    else:
        books: dict[int, list[dict]] = {}
        # two chapters may each have a concept of the same name: one of them, offered or practised, is enough
        same = {(c["book_id"], c["name"]) for c in found if c["id"] in ev or c["id"] in skipped}
        for c in fresh.values():
            if (c["book_id"], c["name"]) not in same:
                same.add((c["book_id"], c["name"]))
                books.setdefault(c["book_id"], []).append(c)
        known = {c["id"] for c in found}
        for b, cs in books.items():   # first those that stand on nothing not yet practised
            ready = [all(int(x) in ev or int(x) not in known for x in (c["needs"] or "").split(",") if x) for c in cs]
            books[b] = [c for c, ok in zip(cs, ready) if ok] + [c for c, ok in zip(cs, ready) if not ok]
        chosen = [c for turn in zip_longest(*books.values()) for c in turn if c][:n]
    none = {d: 0 for d in mastery.DIMS}
    return [{"concept_id": c["id"], "name": c["name"], "book_id": c["book_id"], "book": c["book"], "dim": "understand",
             "action": "relearn", "why": WARMUP_WHY, "retrievability": 0.0, "due_dims": [], "mastery": 0,
             "status": "not_started", "dims": none} for c in chosen]


_CJK = re.compile(r"[\u3400-\u9fff]")


def _same_language(passage: str, summary: str) -> str:
    """Bilingual books put English and Chinese in one chunk: start at the Chinese part when the summary is Chinese."""
    if _CJK.search(summary) and len(_CJK.findall(passage)) > 40:
        first = _CJK.search(passage).start()
        return passage[first:]
    return passage


def today(con: sqlite3.Connection, now: datetime | None = None, book_id: int | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    done = answered_today(con, now)
    q = queue(con, now, book_id)
    rec_left = max(0, recall.RECORDS_PER_DAY - recall.reviewed_today(con, now))
    recs = recall.due(con, now, limit=rec_left) if rec_left and not book_id else []
    return {"limit": DAILY_LIMIT, "done": done, "remaining": max(0, DAILY_LIMIT - done), "queue": q,
            "records": [{"id": r["record"]["id"], "kind": r["record"]["kind"], "quote": r["record"]["quote"][:80],
                         "text": ((r["record"].get("note") or {}).get("body") or "")[:80],
                         "source_title": r["record"].get("source_title"), "new": r["new"]} for r in recs],
            "records_per_day": recall.RECORDS_PER_DAY}


def next_item(con: sqlite3.Connection, llm_factory, skip: list[int] | None = None, now: datetime | None = None,
              skip_records: list[int] | None = None, warm: list[int] | None = None) -> dict:
    """The next question of today's review, writing it only if no open one exists for that dimension. Every
    fourth turn (or when no question is left) it is one of the learner's own records to look back at. warm: the concepts of a warm-up round, instead of the queue."""
    now = now or datetime.now(timezone.utc)
    t = today(con, now)
    if t["remaining"] <= 0:
        return {"done": True, "reason": "limit", "limit": t["limit"], "answered": t["done"]}
    if warm is not None:
        items, recs = warmup(con, skip, only=warm), []
    else:
        items = [i for i in t["queue"] if i["concept_id"] not in set(skip or [])]
        recs = [r for r in t["records"] if r["id"] not in set(skip_records or [])]
    if recs and (not items or t["done"] % 4 == 3):
        return {"done": False, "record": recall.item(con, recs[0]["id"]), "remaining": t["remaining"],
                "answered": t["done"], "limit": t["limit"]}
    if not items:
        return {"done": True, "reason": "empty", "limit": t["limit"], "answered": t["done"]}
    item = items[0]
    qs = practice.questions_for(con, llm_factory, item["concept_id"], [item["dim"]])
    if not qs:
        return {"done": False, "item": item, "question": None, "remaining": t["remaining"]}
    out = {"done": False, "item": item, "question": practice.public(qs[0]), "remaining": t["remaining"],
           "answered": t["done"], "limit": t["limit"], "left_in_queue": len(items)}
    if item["action"] == "relearn":  # free: the concept's summary and an original passage before the question
        c = dict(con.execute("SELECT * FROM concepts WHERE id=?", (item["concept_id"],)).fetchone())
        hits = practice._excerpts(con, c)[:1]
        out["relearn"] = {"summary": c.get("summary"), "passage": _same_language(hits[0]["text"], c.get("summary") or "")[:600] if hits else None,
                          "page": hits[0]["page"] if hits else None}
        src = con.execute("SELECT source_type FROM books WHERE id=?", (c["book_id"],)).fetchone()
        if hits and src and src["source_type"] in ("podcast", "video"):  # the passage is a moment of an episode
            t = con.execute("SELECT t_start FROM pages WHERE book_id=? AND page=?", (c["book_id"], hits[0]["page"])).fetchone()
            out["relearn"].update(source_type=src["source_type"], book_id=c["book_id"], t=t["t_start"] if t else None)
    return out
