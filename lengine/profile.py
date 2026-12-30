"""Long-term learner profile, derived from the learner's own records and correctable by them.

- common errors: error types of answers scored below 0.7, most frequent first;
- confusable pairs: concepts the knowledge links call similar (Phase 4) where the learner has missed at least
  one of the two with a misconception, or both are weak. Grounded in evidence, never guessed;
- preferred explanation style: the style after which the learner most often understood in tutor sessions
  (needs at least 3 sessions with that style), unless the learner set one themselves;
- weakest dimension: the practised dimension with the lowest average level.

Everything the learner changes is stored in learner_profile and wins over what is derived.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter

from . import feedback, mastery, practice, review
from .db import rows

STYLES = {"analogy": "生活类比", "book_example": "书中例子", "step_by_step": "分步推导", "counterexample": "反例对比",
          "visual": "图示和演示"}
MIN_STYLE_SESSIONS = 3
ERROR_LABEL = {"misconception": "概念误解", "incomplete": "回答不完整", "calculation": "计算错误",
               "misread_question": "审题错误", "cannot_transfer": "不会迁移应用", "forgot_fact": "记忆遗忘",
               "copied_text": "照搬原文"}


def _get(con, key: str, default=None):
    r = con.execute("SELECT value FROM learner_profile WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def _set(con, key: str, value) -> None:
    con.execute("INSERT INTO learner_profile(key, value, updated_at) VALUES (?,?,datetime('now')) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False)))
    con.commit()


def common_errors(con: sqlite3.Connection, limit: int = 5) -> list[dict]:
    c = Counter(r[0] for r in con.execute("SELECT error_type FROM attempts WHERE score < 0.7 AND error_type IS NOT NULL "
                                          f"AND error_type != 'none' AND question_id NOT IN {feedback.WRONG}"))
    return [{"type": k, "label": ERROR_LABEL.get(k, k), "count": n} for k, n in c.most_common(limit)]


def confusable_pairs(con: sqlite3.Connection, progress: dict[int, dict] | None = None, limit: int = 8) -> list[dict]:
    hidden = {tuple(x) for x in _get(con, "hidden_pairs", [])}
    miscon = {r[0] for r in con.execute("SELECT DISTINCT concept_id FROM attempts WHERE error_type='misconception' "
                                          f"AND question_id NOT IN {feedback.WRONG}")}
    progress = progress if progress is not None else {}
    weak = {cid for cid, p in progress.items() if p["status"] in ("needs_relearning", "shaky")}
    out = []
    for r in rows(con.execute(
            "SELECT r.source_id a, r.target_id b, r.rationale, s.name an, t.name bn, sb.title abook, tb.title bbook "
            "FROM relations r JOIN concepts s ON s.id=r.source_id JOIN concepts t ON t.id=r.target_id "
            "JOIN books sb ON sb.id=s.book_id JOIN books tb ON tb.id=t.book_id WHERE r.type='similar_to'")):
        key = (min(r["a"], r["b"]), max(r["a"], r["b"]))
        if key in hidden:
            continue
        missed = {r["a"], r["b"]} & miscon
        if missed or (r["a"] in weak and r["b"] in weak):
            out.append({"a": r["a"], "b": r["b"], "a_name": r["an"], "b_name": r["bn"], "a_book": r["abook"],
                        "b_book": r["bbook"], "why": r["rationale"],
                        "evidence": "答错过其中一个（概念误解）" if missed else "两个都还不牢"})
    return out[:limit]


def style_stats(con: sqlite3.Connection) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for r in con.execute("SELECT style, understood_at_turn FROM sessions WHERE style IS NOT NULL"):
        s = stats.setdefault(r["style"], {"sessions": 0, "understood": 0, "label": STYLES.get(r["style"], r["style"])})
        s["sessions"] += 1
        s["understood"] += r["understood_at_turn"] is not None
    return stats


def preferred_style(con: sqlite3.Connection) -> dict:
    user = _get(con, "preferred_style")
    if user in STYLES:
        return {"style": user, "label": STYLES[user], "source": "user"}
    best = None
    for k, s in style_stats(con).items():
        if s["sessions"] >= MIN_STYLE_SESSIONS:
            rate = s["understood"] / s["sessions"]
            if best is None or rate > best[1]:
                best = (k, rate, s["sessions"])
    if best:
        return {"style": best[0], "label": STYLES.get(best[0], best[0]), "source": "auto",
                "rate": round(best[1], 2), "sessions": best[2]}
    return {"style": None, "label": None, "source": None,
            "needed": MIN_STYLE_SESSIONS - max([s["sessions"] for s in style_stats(con).values()] or [0])}


def dimension_levels(progress: dict[int, dict]) -> dict[str, dict]:
    """Average level per dimension over concepts with answers on it."""
    out = {}
    for d in mastery.DIMS:
        vals = [p["dims"][d]["level"] for p in progress.values() if p["dims"][d]["n"]]
        out[d] = {"avg": round(sum(vals) / len(vals), 1) if vals else None, "concepts": len(vals)}
    return out


def all_progress(con: sqlite3.Connection, now=None) -> dict[int, dict]:
    ev = practice.evidence(con)
    rec = review.recall_map(con, list(ev), now)
    return {cid: mastery.concept_status(e, {d: v["recall"] for d, v in rec.get(cid, {}).items()}) for cid, e in ev.items()}


def build(con: sqlite3.Connection, now=None, progress: dict[int, dict] | None = None) -> dict:
    progress = progress if progress is not None else all_progress(con, now)
    dims = dimension_levels(progress)
    practised = {d: v for d, v in dims.items() if v["avg"] is not None}
    weakest = min(practised, key=lambda d: practised[d]["avg"]) if practised else None
    return {"common_errors": common_errors(con), "confusable_pairs": confusable_pairs(con, progress),
            "preferred_style": preferred_style(con), "style_stats": style_stats(con), "styles": STYLES,
            "dimensions": dims, "weakest_dim": weakest, "note": _get(con, "note", "")}


def update(con: sqlite3.Connection, preferred_style: str | None = None, hide_pair: list[int] | None = None,
           show_pair: list[int] | None = None, note: str | None = None) -> None:
    if preferred_style is not None:
        _set(con, "preferred_style", preferred_style if preferred_style in STYLES else None)
    if hide_pair or show_pair:
        hidden = {tuple(x) for x in _get(con, "hidden_pairs", [])}
        if hide_pair:
            hidden.add((min(hide_pair), max(hide_pair)))
        if show_pair:
            hidden.discard((min(show_pair), max(show_pair)))
        _set(con, "hidden_pairs", sorted(hidden))
    if note is not None:
        _set(con, "note", note[:500])


def for_tutor(con: sqlite3.Connection) -> str:
    """A few lines for the tutor's prompt."""
    p = preferred_style(con)
    errs = ", ".join(f"{e['label']}×{e['count']}" for e in common_errors(con, 3)) or "none yet"
    note = _get(con, "note", "")
    return (f"Preferred explanation style: {p['label'] or 'unknown yet'}\nCommon errors: {errs}"
            + (f"\nLearner's own note: {note}" if note else ""))
