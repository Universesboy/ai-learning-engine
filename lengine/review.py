"""Memory & Review Engine: one FSRS card per concept x dimension (py-fsrs 6, MIT).

FSRS replaces OpenLingo's SM-2: the open benchmark shows FSRS-6 predicting recall better than SM-2
for 99.6% of users. Each of the five mastery dimensions has its own card, like the several cards of
one Anki note, so remembering a definition does not hide that its application is fading. Retention
targets differ by dimension: plain recall gets a higher target (shorter intervals) than reasoning and
application, which are slower to fade and costlier to test.

A dimension is scheduled at most once per local day: answering three recall questions about one concept
in a row is one review, not three.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from fsrs import Card, Rating, Scheduler

from . import clock
from .mastery import DIMS

RETENTION_BY_DIM = {"recall": 0.92, "understand": 0.9, "explain": 0.88, "reason": 0.86, "apply": 0.86}
_schedulers = {k: Scheduler(desired_retention=v, enable_fuzzing=False) for k, v in RETENTION_BY_DIM.items()}


def scheduler(dim: str) -> Scheduler:
    return _schedulers.get(dim, _schedulers["understand"])


def rating_from_score(score: float) -> Rating:
    if score < 0.4:
        return Rating.Again
    if score < 0.7:
        return Rating.Hard
    if score < 0.95:
        return Rating.Good
    return Rating.Easy


def _local_day(dt: datetime) -> str:
    return clock.local(dt).date().isoformat()


def review(con: sqlite3.Connection, concept_id: int, dim: str, score: float, when: datetime | None = None,
           commit: bool = True) -> dict:
    """Schedule one answer on the concept's card for this dimension (once per local day)."""
    when = when or datetime.now(timezone.utc)
    row = con.execute("SELECT state FROM dim_cards WHERE concept_id=? AND dim=?", (concept_id, dim)).fetchone()
    card = Card.from_json(row["state"]) if row else Card()
    sched = scheduler(dim)
    counted = not (card.last_review and _local_day(card.last_review) == _local_day(when))
    if counted:
        card, _ = sched.review_card(card, rating_from_score(score), review_datetime=when)
        con.execute("INSERT INTO dim_cards(concept_id, dim, state, due) VALUES (?,?,?,?) "
                    "ON CONFLICT(concept_id, dim) DO UPDATE SET state=excluded.state, due=excluded.due",
                    (concept_id, dim, card.to_json(), card.due.isoformat()))
        if commit:
            con.commit()
    return {"due": card.due.isoformat(), "stability": card.stability, "counted": counted,
            "retrievability": sched.get_card_retrievability(card, when)}


def recall_map(con: sqlite3.Connection, concept_ids: list[int] | None = None,
               now: datetime | None = None) -> dict[int, dict[str, dict]]:
    """{concept_id: {dim: {"recall": p, "due": iso}}} for every dimension card (one query)."""
    now = now or datetime.now(timezone.utc)
    sql = "SELECT concept_id, dim, state, due FROM dim_cards"
    args: tuple = ()
    if concept_ids is not None:
        if not concept_ids:
            return {}
        sql += f" WHERE concept_id IN ({','.join('?' * len(concept_ids))})"
        args = tuple(concept_ids)
    out: dict[int, dict[str, dict]] = {}
    for r in con.execute(sql, args):
        card = Card.from_json(r["state"])
        out.setdefault(r["concept_id"], {})[r["dim"]] = {
            "recall": round(scheduler(r["dim"]).get_card_retrievability(card, now), 3), "due": r["due"]}
    return out


def due_cards(con: sqlite3.Connection, book_id: int | None = None, now: datetime | None = None) -> list[dict]:
    """Concepts with at least one dimension due, the earliest due first, with the weakest recall."""
    now = now or datetime.now(timezone.utc)
    sql = ("SELECT k.concept_id, k.dim, k.due, k.state, c.name, c.kind, c.book_id FROM dim_cards k "
           "JOIN concepts c ON c.id = k.concept_id WHERE k.due <= ?")
    args: list = [now.isoformat()]
    if book_id:
        sql += " AND c.book_id = ?"
        args.append(book_id)
    by: dict[int, dict] = {}
    for r in con.execute(sql + " ORDER BY k.due", args):
        p = round(scheduler(r["dim"]).get_card_retrievability(Card.from_json(r["state"]), now), 3)
        d = by.setdefault(r["concept_id"], {"concept_id": r["concept_id"], "name": r["name"], "kind": r["kind"],
                                            "book_id": r["book_id"], "due": r["due"], "retrievability": p, "dims": []})
        d["dims"].append(r["dim"])
        d["retrievability"] = min(d["retrievability"], p)
    return list(by.values())


def forgetting_risk(con: sqlite3.Connection, concept_id: int, now: datetime | None = None) -> float | None:
    dims = recall_map(con, [concept_id], now).get(concept_id)
    if not dims:
        return None
    return round(1 - min(v["recall"] for v in dims.values()), 3)


__all__ = ["DIMS", "review", "recall_map", "due_cards", "forgetting_risk", "rating_from_score", "scheduler"]
