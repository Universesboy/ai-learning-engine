"""The learner's word on a question: 太简单 / 题目有问题 / 没帮助.

Kept under one key of learner_profile, {question id: kind}, so no answer is ever changed or removed.
- wrong: the question itself is faulty. Its answers stop counting everywhere (mastery, errors, retention), the
  dimension's review card is worked out again from the answers that do count, and it is not asked again.
- too_easy / unhelpful: the answers count; the next question on that dimension is harder, or takes another angle.
A question flagged before it was answered is not offered again, whatever the reason. Everything can be undone.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from fsrs import Card

from . import review

KEY = "question_feedback"
KINDS = {"too_easy": "太简单", "wrong": "题目有问题", "unhelpful": "没帮助"}
_FLAGGED = ("SELECT CAST(fj.key AS INTEGER) FROM learner_profile fp, json_each(fp.value) fj "
            f"WHERE fp.key='{KEY}'")
# SQL conditions, to put after AND: on a question id column
FLAGGED = f"({_FLAGGED})"
WRONG = f"({_FLAGGED} AND fj.value='wrong')"


def load(con: sqlite3.Connection) -> dict[int, str]:
    r = con.execute("SELECT value FROM learner_profile WHERE key=?", (KEY,)).fetchone()
    return {int(k): v for k, v in json.loads(r["value"]).items()} if r else {}


def save(con: sqlite3.Connection, question_id: int, kind: str | None) -> None:
    """kind None takes the feedback back."""
    if kind is not None and kind not in KINDS:
        raise ValueError("unknown feedback")
    q = con.execute("SELECT concept_id FROM questions WHERE id=?", (question_id,)).fetchone()
    if not q:
        raise KeyError(question_id)
    before = load(con).get(question_id)
    if before == kind:
        return
    # one statement, so two flags sent at once cannot overwrite each other
    con.execute("INSERT INTO learner_profile(key, value, updated_at) VALUES (?, '{}', datetime('now')) ON CONFLICT(key) DO NOTHING", (KEY,))
    path = f'$."{int(question_id)}"'
    if kind is None:
        con.execute("UPDATE learner_profile SET value=json_remove(value, ?), updated_at=datetime('now') WHERE key=?", (path, KEY))
    else:
        con.execute("UPDATE learner_profile SET value=json_set(value, ?, ?), updated_at=datetime('now') WHERE key=?", (path, kind, KEY))
    if "wrong" in (before, kind):
        for r in con.execute("SELECT DISTINCT dim FROM attempts WHERE question_id=? AND dim IS NOT NULL", (question_id,)).fetchall():
            rebuild_card(con, q["concept_id"], r["dim"])
    con.commit()


def rebuild_card(con: sqlite3.Connection, concept_id: int, dim: str) -> None:
    """The review card as it would be had the faulty questions never been answered, in the caller's
    transaction. A recall card carried over from before the five dimensions (table cards) is the starting point: the
    answers behind it are already in it."""
    kept = con.execute(f"SELECT score, created_at FROM attempts WHERE concept_id=? AND dim=? AND question_id NOT IN {WRONG} "
                       "ORDER BY created_at, id", (concept_id, dim)).fetchall()
    con.execute("DELETE FROM dim_cards WHERE concept_id=? AND dim=?", (concept_id, dim))
    carried = None
    if dim == "recall":
        old = con.execute("SELECT state, due FROM cards WHERE concept_id=? AND state LIKE '{\"%'", (concept_id,)).fetchone()
        if old:
            carried = Card.from_json(old["state"]).last_review
            con.execute("INSERT INTO dim_cards(concept_id, dim, state, due) VALUES (?,?,?,?)", (concept_id, dim, old["state"], old["due"]))
    for a in kept:
        when = datetime.fromisoformat(a["created_at"].replace(" ", "T")).replace(tzinfo=timezone.utc)
        if not carried or when > carried:
            review.review(con, concept_id, dim, a["score"], when, commit=False)


def prune(con: sqlite3.Connection) -> None:
    """Drops the flags of deleted questions, in the caller's transaction: SQLite may give their ids to new ones."""
    for qid in load(con):
        if not con.execute("SELECT 1 FROM questions WHERE id=?", (qid,)).fetchone():
            con.execute("UPDATE learner_profile SET value=json_remove(value, ?) WHERE key=?", (f'$."{qid}"', KEY))
