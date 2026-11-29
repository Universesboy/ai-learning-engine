"""AI Tutor: a Socratic loop per concept, aware of what the learner already knows.

Before teaching, the tutor reads the learner's five-dimension mastery for this concept, the state of its
prerequisites (from the chapter map and from verified "prerequisite" links across the library), and the
long-term profile (common errors, preferred explanation style). A prerequisite that is not yet understood is
bridged first. The tutor leads with questions and hints instead of handing over answers. When the learner is
wrong it says what is wrong, why, which weak point it connects to, and asks a NEW question to check the fix.

Retrieval reaches beyond the concept's chapter: the rest of the same book, and passages from other books
that the verified knowledge links connect to this concept, labelled with their book so authors stay apart.
The step and transcript are stored, so a learner can leave and resume exactly where they were.
"""
from __future__ import annotations

import json
import sqlite3

from . import ingest, mastery, modes, practice, profile, relations
from .db import j, rows
from .llm import LLM, complete_json

TEACH_SYSTEM = """You are a patient, rigorous Socratic tutor. Teach ONE concept from the learner's book.
What you know about the learner:
- Mastery of this concept by dimension (0-100, "-" = never tested): {dims}
- Prerequisites not yet understood: {gaps}
- Related weak points: {weak}
{profile}
Rules:
- Ground every claim in the excerpts; cite pages like (p.23). Passages marked [其他书《…》] are from other books:
  name the book and keep that author's view separate. Mark anything not in the excerpts "（书外补充）".
- If a prerequisite is not yet understood, start with 2-4 sentences that bridge it (cite its pages), then teach.
- Teach the logic, not just the definition. Prefer the learner's preferred style when known; otherwise pick the
  style that fits the concept. Styles: analogy (生活类比), book_example (书中例子), step_by_step (分步推导),
  counterexample (反例对比), visual (图示和演示).
- Name one common misconception and why it is wrong. Depth follows the mastery above (low -> basics first).
- Socratic: do not lecture everything. Stop at the point where the learner can reason the next step, and ask ONE
  question that makes them reason (not recall).
- Under 350 words.
Return JSON {"explanation": "markdown", "style": "analogy|book_example|step_by_step|counterexample|visual",
 "check_question": "...", "expected_points": ["..."], "pages": [N]}
Write in {lang}."""

FOLLOWUP_SYSTEM = """You are the same Socratic tutor. The learner answered your question (or asked something).
Using only the excerpts:
- If the answer is right and the reasoning is sound: confirm briefly what was right and why, then pose ONE
  application problem in a new situation. understood = true.
- If it is wrong or incomplete: do NOT give the full answer. Say exactly WHAT is wrong, WHY (the likely
  misunderstanding), and which related weak point it connects to if one applies (from the list given). Give a
  hint, then ask a NEW question (different from the last) that checks whether the misunderstanding is fixed.
  understood = false.
- If the learner asks a question, answer it from the excerpts with a hint-first style and end with a question.
Related weak points: {weak}
Return JSON {"reply": "markdown", "understood": true|false,
 "error": {"what": "...", "why": "..."} or null, "related_weak": ["concept name", ...],
 "next_question": "...", "pages": [N]}
Write in {lang}."""


def prerequisites(con: sqlite3.Connection, concept_id: int, progress: dict[int, dict] | None = None) -> list[dict]:
    """Prerequisites from the chapter map and from verified cross-book 'prerequisite' links, with their state."""
    found = {r["id"]: {**r, "source": "chapter"} for r in rows(con.execute(
        "SELECT c.id, c.name, c.book_id FROM prerequisites p JOIN concepts c ON c.id=p.requires_id WHERE p.concept_id=?",
        (concept_id,)))}
    for r in rows(con.execute(
            "SELECT c.id, c.name, c.book_id FROM relations r JOIN concepts c ON c.id=r.source_id "
            "WHERE r.type='prerequisite' AND r.target_id=?", (concept_id,))):
        found.setdefault(r["id"], {**r, "source": "link"})
    out = []
    for cid, r in found.items():
        p = (progress or {}).get(cid) or practice.concept_progress(con, cid)
        und = p["dims"]["understand"]
        gap = p["status"] in ("not_started", "needs_relearning") or (und["n"] > 0 and und["level"] < mastery.WEAK)
        out.append({"id": cid, "name": r["name"], "source": r["source"], "status": p["status"], "gap": gap})
    return sorted(out, key=lambda x: not x["gap"])


def related_weak(con: sqlite3.Connection, concept_id: int, limit: int = 4) -> list[dict]:
    """Concepts linked to this one (chapter prerequisites or verified links) that the learner has answered and is weak on."""
    ids = {r[0] for r in con.execute("SELECT requires_id FROM prerequisites WHERE concept_id=? UNION "
                                     "SELECT concept_id FROM prerequisites WHERE requires_id=?", (concept_id, concept_id))}
    ids |= {r[0] if r[0] != concept_id else r[1] for r in con.execute(
        "SELECT source_id, target_id FROM relations WHERE source_id=? OR target_id=?", (concept_id, concept_id))}
    ids.discard(concept_id)
    out = []
    for cid in ids:
        p = practice.concept_progress(con, cid)
        if p["status"] in ("needs_relearning", "shaky", "cannot_apply_yet"):
            name = con.execute("SELECT name FROM concepts WHERE id=?", (cid,)).fetchone()
            if name:
                weakest = min(mastery.DIMS, key=lambda d: p["dims"][d]["level"] if p["dims"][d]["n"] else 101)
                out.append({"id": cid, "name": name[0], "status": p["status"], "weakest": weakest})
    return out[:limit]


def _context(con, concept: dict) -> str:
    """Chapter passages, then the rest of the book, then passages of linked concepts in other books."""
    q = f"{concept['name']} {concept['summary']}"
    hits = ingest.search(con, concept["book_id"], q, k=5, chapter_id=concept["chapter_id"])
    seen = {h["id"] for h in hits}
    hits += [h for h in ingest.search(con, concept["book_id"], q, k=4) if h["id"] not in seen][:2]
    lines = [f"[p.{h['page']}] {h['text']}" for h in hits]
    others = []
    for r in rows(con.execute(
            "SELECT DISTINCT CASE WHEN r.source_id=? THEN r.target_id ELSE r.source_id END oid FROM relations r "
            "JOIN concepts s ON s.id=r.source_id JOIN concepts t ON t.id=r.target_id "
            "WHERE (r.source_id=? OR r.target_id=?) AND s.book_id != t.book_id ORDER BY r.confidence DESC LIMIT 2",
            (concept["id"], concept["id"], concept["id"]))):
        oc = relations._concepts(con, {r["oid"]}).get(r["oid"])
        p = relations.passage(con, oc) if oc else None
        if p:
            others.append(f"[其他书《{oc['book']}》{oc['author'] or ''} p.{p['page']}] {p['text']}")
    return "\n".join(lines + others)


def _errors(con, concept_id: int) -> list[str]:
    return [r["error_type"] for r in con.execute(
        "SELECT error_type FROM attempts WHERE concept_id=? AND score<0.7 ORDER BY id DESC LIMIT 5", (concept_id,))]


def _dims_line(prog: dict) -> str:
    return ", ".join(f"{mastery.DIM_LABEL[d]} {round(v['level']) if v['n'] else '-'}" for d, v in prog["dims"].items())


def start_lesson(con: sqlite3.Connection, llm: LLM, concept_id: int, lang: str = "Chinese") -> dict:
    c = dict(con.execute("SELECT c.*, b.domain FROM concepts c JOIN books b ON b.id=c.book_id WHERE c.id=?",
                         (concept_id,)).fetchone())
    prog = practice.concept_progress(con, concept_id)
    tools = modes.choose_tools(c["kind"], c["form"], c["domain"], prog["mastery"])
    pre = prerequisites(con, concept_id)
    gaps = [p for p in pre if p["gap"]]
    weak = related_weak(con, concept_id)
    system = (TEACH_SYSTEM.replace("{dims}", _dims_line(prog))
              .replace("{gaps}", ", ".join(f"{g['name']}（{g['status']}）" for g in gaps) or "none")
              .replace("{weak}", ", ".join(f"{w['name']}（weakest: {mastery.DIM_LABEL[w['weakest']]}）" for w in weak) or "none")
              .replace("{profile}", profile.for_tutor(con)).replace("{lang}", lang))
    user = (f"Concept: {c['name']}\nSummary: {c['summary']}\nMisconceptions: {c['confusions']}\n"
            f"Recent errors on it: {', '.join(_errors(con, concept_id)) or 'none'}\n"
            + "".join(f"Prerequisite to bridge: {g['name']}\n" for g in gaps[:2])
            + f"Excerpts:\n{_context(con, c)}")
    data = complete_json(llm, system, user, purpose="teach", book_id=c["book_id"])
    style = data.get("style") if data.get("style") in profile.STYLES else None
    transcript = [{"role": "teacher", **data}]
    sid = con.execute("INSERT INTO sessions(book_id, chapter_id, concept_id, step, transcript, style, updated_at) "
                      "VALUES (?,?,?,?,?,?,datetime('now'))",
                      (c["book_id"], c["chapter_id"], concept_id, "check", j(transcript), style)).lastrowid
    con.commit()
    return {"session_id": sid, "concept": c["name"], "tools": tools, "prerequisites": pre, "gaps": gaps,
            "related_weak": weak, "style_label": profile.STYLES.get(style), **data}


def respond(con: sqlite3.Connection, llm: LLM, session_id: int, message: str, lang: str = "Chinese") -> dict:
    s = dict(con.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone())
    c = dict(con.execute("SELECT * FROM concepts WHERE id=?", (s["concept_id"],)).fetchone())
    transcript = json.loads(s["transcript"])
    history = "\n".join(f"{t['role']}: {t.get('explanation') or t.get('reply') or t.get('text')}"
                        f" {t.get('check_question') or t.get('next_question') or ''}" for t in transcript[-6:])
    weak = related_weak(con, c["id"])
    data = complete_json(llm, FOLLOWUP_SYSTEM.replace("{lang}", lang)
                         .replace("{weak}", ", ".join(w["name"] for w in weak) or "none"),
                         f"Concept: {c['name']}\nExcerpts:\n{_context(con, c)}\n\nConversation so far:\n{history}\n\n"
                         f"Learner: {message}", purpose="teach", book_id=c["book_id"])
    transcript += [{"role": "learner", "text": message}, {"role": "teacher", **data}]
    step = "apply" if data.get("understood") else "check"
    if s["step"] == "apply" and data.get("understood"):
        step = "practice"
    turn = sum(t["role"] == "learner" for t in transcript)
    understood_at = s.get("understood_at_turn") or (turn if data.get("understood") else None)
    con.execute("UPDATE sessions SET step=?, transcript=?, understood_at_turn=?, updated_at=datetime('now') WHERE id=?",
                (step, j(transcript), understood_at, session_id))
    con.commit()
    names = {w["name"]: w["id"] for w in weak}
    linked = [{"name": n, "id": names.get(n)} for n in (data.get("related_weak") or []) if isinstance(n, str)]
    return {"step": step, **data, "related_weak": linked}
