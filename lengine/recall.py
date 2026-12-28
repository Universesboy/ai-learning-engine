"""回顾: the learner's own highlights, notes and questions come back in 今日复习 on a forgetting curve.

Each record gets an FSRS card on its first review (py-fsrs, like the concept cards in review.py). A record is
first due a day after it was made. The learner says how well they remember it (no AI, no cost) and may write
how they see it now: those words become a new 想法 on the same passage, so old and new views sit side by side
and nothing they wrote before is changed. An open question can be marked solved there.

Records share the daily limit of 今日复习 with the concept questions, at most RECORDS_PER_DAY of them, so the
practice questions are not crowded out.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone

from fsrs import Card, Rating, Scheduler

from . import annotations, clock
from .db import rows

RECORDS_PER_DAY = int(os.environ.get("RECORD_REVIEW_PER_DAY", "5"))
KINDS = ("highlight", "comment", "thought", "favorite", "question")
RATINGS = {"again": Rating.Again, "hard": Rating.Hard, "good": Rating.Good, "easy": Rating.Easy}
RATING_LABEL = {"again": "忘了在说什么", "hard": "有点模糊", "good": "记得", "easy": "很熟"}
REFLECTION_TAG = "回顾"
# no minute-scale learning steps: a record is looked at once a day at most
_sched = Scheduler(desired_retention=0.85, learning_steps=(), relearning_steps=(), enable_fuzzing=False)


class RecallError(ValueError):
    """Shown to the learner as is."""


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _local_day(dt: datetime) -> str:
    return clock.local(dt).date().isoformat()


def _day_start(now: datetime) -> str:
    local = clock.local(now)
    return _iso(local.replace(hour=0, minute=0, second=0, microsecond=0))


def reviewed_today(con: sqlite3.Connection, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    return con.execute("SELECT count(DISTINCT annotation_id) FROM record_reviews WHERE created_at >= ?", (_day_start(now),)).fetchone()[0]


def due(con: sqlite3.Connection, now: datetime | None = None, limit: int = 50) -> list[dict]:
    """Records to look at again, most overdue first: new ones a day after they were made, the rest when their card
    is due. Deleted records, solved questions and the 回顾 thoughts themselves (they are the answers) stay out."""
    now = now or datetime.now(timezone.utc)
    new_before = _iso(now - timedelta(days=1))
    sql = f"""
      SELECT a.id, coalesce(k.due, a.created_at) AS due_at, k.annotation_id IS NOT NULL AS seen
      FROM annotations a LEFT JOIN record_cards k ON k.annotation_id = a.id
      WHERE a.deleted_at IS NULL AND (a.book_id IS NOT NULL OR a.doc_path IS NOT NULL) AND a.kind IN ({','.join('?' * len(KINDS))})
        AND NOT (a.kind = 'question' AND a.resolved_at IS NOT NULL)
        AND a.tags NOT LIKE ?
        AND ((k.annotation_id IS NULL AND a.created_at <= ?) OR k.due <= ?)
        AND a.id NOT IN (SELECT annotation_id FROM record_reviews WHERE created_at >= ?)
      ORDER BY due_at LIMIT ?"""
    args = [*KINDS, f'%"{REFLECTION_TAG}"%', new_before, _iso(now), _day_start(now), limit]
    ids = [r["id"] for r in con.execute(sql, args)]
    return [item(con, i) for i in ids]


def item(con: sqlite3.Connection, ann_id: int) -> dict:
    """A record as the review card shows it, with what the learner wrote on later reviews."""
    a = annotations.get(con, ann_id)
    later = rows(con.execute(
        "SELECT r.created_at, r.rating, r.reflection_id FROM record_reviews r WHERE r.annotation_id=? ORDER BY r.id",
        (ann_id,)))
    views = []
    for r in later:
        if r["reflection_id"]:
            try:
                t = annotations.get(con, r["reflection_id"])
            except KeyError:
                continue
            if not t.get("deleted_at"):
                views.append({"id": t["id"], "created_at": r["created_at"], "text": (t.get("note") or {}).get("body") or ""})
    card = con.execute("SELECT state FROM record_cards WHERE annotation_id=?", (ann_id,)).fetchone()
    return {"record": a, "reviews": len(later), "views": views, "new": card is None}


def answer(con: sqlite3.Connection, ann_id: int, rating: str, reflection: str = "", resolved: bool = False,
           now: datetime | None = None, client_id: str | None = None) -> dict:
    """Schedules the record's next return (once per local day), keeps the learner's new view as a 想法 on the same
    passage, and closes the question if they say it is solved. client_id (one per card shown) makes a repeated save
    (a double click, a retry after a dropped connection) a no-op."""
    now = now or datetime.now(timezone.utc)
    if rating not in RATINGS:
        raise RecallError("请选一个记得的程度")
    a = annotations.get(con, ann_id)
    if a.get("deleted_at"):
        raise RecallError("这条记录已经删除了")
    if a.get("book_id") is None and not a.get("doc_path"):
        raise RecallError("这条记录所在的书已经删除了")
    reflection = (reflection or "").strip()
    ref_id = None
    if reflection:   # first, so that a failure here changes nothing
        tags = [REFLECTION_TAG] + [t for t in a.get("tags") or [] if t != REFLECTION_TAG]   # kept when tags are cut to 12
        try:
            t = annotations.create(con, kind="thought", anchor=a.get("anchor") or {}, quote=a.get("quote") or "",
                                   book_id=a.get("book_id"), doc_path=a.get("doc_path"), text=reflection, tags=tags,
                                   page=a.get("page"), chapter_id=a.get("chapter_id"),
                                   client_id=f"recall-{client_id}" if client_id else None)
        except annotations.AnnotationError as e:
            con.rollback()
            raise RecallError(str(e))
        ref_id = t["id"]
    again = bool(ref_id) and con.execute("SELECT 1 FROM record_reviews WHERE reflection_id=?", (ref_id,)).fetchone() is not None
    row = con.execute("SELECT state FROM record_cards WHERE annotation_id=?", (ann_id,)).fetchone()
    card = Card.from_json(row["state"]) if row else Card()
    counted = not (card.last_review and _local_day(card.last_review) == _local_day(now))
    if counted:
        card, _ = _sched.review_card(card, RATINGS[rating], review_datetime=now)
        con.execute("INSERT INTO record_cards(annotation_id, state, due) VALUES (?,?,?) ON CONFLICT(annotation_id) "
                    "DO UPDATE SET state=excluded.state, due=excluded.due", (ann_id, card.to_json(), _iso(card.due)))
    if ref_id:
        con.execute("INSERT OR IGNORE INTO links(a_kind, a_id, b_kind, b_id, type, origin) VALUES "
                    "('annotation', ?, 'annotation', ?, 'revisits', 'user')", (ref_id, ann_id))
    closed = resolved and a["kind"] == "question" and not a.get("resolved_at")
    if closed:
        annotations.update(con, ann_id, resolved=True)
    if counted or (ref_id and not again) or closed:   # a repeated save (double click, retry) is not a second review
        con.execute("INSERT INTO record_reviews(annotation_id, rating, reflection_id, created_at) VALUES (?,?,?,?)",
                    (ann_id, rating, ref_id, _iso(now)))
    con.commit()
    return {"due": card.due.isoformat(), "counted": counted, "reflection_id": ref_id,
            "days": max(1, round((card.due - now).total_seconds() / 86400))}


def history(con: sqlite3.Connection, ann_id: int) -> list[dict]:
    return rows(con.execute("SELECT rating, reflection_id, created_at FROM record_reviews WHERE annotation_id=? "
                            "ORDER BY id", (ann_id,)))
