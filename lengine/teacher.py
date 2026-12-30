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

from . import feedback, ingest, mastery, modes, practice, profile, relations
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
  question that makes them reason (not recall). That question goes only in check_question; the explanation does
  not end with a question.
- Every premise, number and example in your question must match the excerpts; never invent or reverse what the
  book says.
- Under 350 words (Chinese: under 450 characters).
Return JSON {"explanation": "markdown", "style": "analogy|book_example|step_by_step|counterexample|visual",
 "check_question": "...", "expected_points": ["..."], "pages": [N]}
Write in {lang}."""

FOLLOWUP_SYSTEM = """You are the same Socratic tutor. The learner answered your question (or asked something).
Using only the excerpts, judge the answer to the LAST question.
- Right, reasoning sound: understood = true. Reply in at most 3 short sentences: name only what is NEW or notably
  good in this answer (a sharper point, a good extension). Do NOT restate the explanation, the book, or earlier
  replies; no "小结", no bullet lists. Do not nitpick: if the question asked for an estimate, an estimate is right.
- A guess without reasoning ("不知道", "大概…吧") is not understanding: understood = false, and do not praise it.
- Wrong or incomplete: understood = false. Do NOT give the full answer. Say exactly WHAT is wrong and WHY (the
  likely misunderstanding), and the related weak point if one applies (from the list given). One hint. Under 120 words.
- If the learner asks a question, answer it from the excerpts, hint first, in under 120 words.
Next question: {move}
Never repeat a question already asked (listed below), and never re-ask the same kind of task with other numbers or names.
Related weak points: {weak}
related_weak may only contain names from that list, exactly as written; otherwise [].
error.why names the likely misunderstanding only; unless you are told to explain the answer, it must not contain
the right answer either. Cite pages as (p.N).
Every premise in your question must match the excerpts; never invent or reverse what the book says.
Return JSON {"reply": "markdown", "understood": true|false,
 "error": {"what": "...", "why": "..."} or null, "related_weak": ["concept name", ...],
 "next_question": "..." or null, "pages": [N]}
Write in {lang}."""

# After the check question is understood, each later question tests a different skill, once; then the lesson ends.
MOVES = ("check", "transfer", "limits")
MOVE_TEXT = {
    "check": "ask ONE new question, from a different angle, that checks whether the misunderstanding is fixed.",
    "retry": "do NOT move on to a new question: after the hint, ask the learner to try the SAME question again, and set "
             "next_question to that question (lightly reworded at most).",
    "transfer": "ask ONE question where the learner must recognise this concept in a situation from a different part "
                "of life or work (a decision at work, investing, a conversation, the news). Not the same task as before "
                "with new numbers or objects: they should have to spot the concept, not repeat a procedure.",
    "limits": "ask ONE question about its limits: when this idea stops holding or misleads, what changes if an "
              "assumption changes, or how it differs from a confusable concept{cross}.",
    "reveal": "the learner missed this twice. Now explain the answer to the last question plainly in 2-4 sentences "
              "(cite pages), then {then}",
    "done": "do NOT ask another question; set next_question to null. After your reply add one sentence saying the "
            "lesson is complete and that the five-dimension practice will test it.",
}
MISSES_BEFORE_REVEAL = 2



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
        f"SELECT error_type FROM attempts WHERE concept_id=? AND score<0.7 AND question_id NOT IN {feedback.WRONG} ORDER BY id DESC LIMIT 5", (concept_id,))]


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


def _plan(transcript: list[dict], understood: bool) -> tuple[str, str]:
    """(move of the question just answered, move of the next question) from the stored transcript."""
    teacher_turns = [t for t in transcript if t["role"] == "teacher"]
    current = teacher_turns[-1].get("move", "check") if teacher_turns else "check"
    if current not in MOVES:
        current = "check"
    if understood:
        i = MOVES.index(current)
        return current, MOVES[i + 1] if i + 1 < len(MOVES) else "done"
    # each trailing teacher turn at this move asked one question of it; all but the last were missed already
    asked_here = 0
    for t in reversed(teacher_turns):
        if t.get("move", "check") != current:
            break
        asked_here += 1
    if asked_here >= MISSES_BEFORE_REVEAL:
        i = MOVES.index(current)
        return current, MOVES[i + 1] if i + 1 < len(MOVES) else "done"
    return current, current


def _move_text(move: str, cross: str, revealed_then: str | None = None) -> str:
    if revealed_then:
        nxt = MOVE_TEXT[revealed_then].replace("{cross}", cross)
        return MOVE_TEXT["reveal"].replace("{then}", nxt)
    return MOVE_TEXT[move].replace("{cross}", cross)


def _retry_text(move: str, cross: str) -> str:
    return MOVE_TEXT["retry"]


def respond(con: sqlite3.Connection, llm: LLM, session_id: int, message: str, lang: str = "Chinese") -> dict:
    s = dict(con.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone())
    c = dict(con.execute("SELECT * FROM concepts WHERE id=?", (s["concept_id"],)).fetchone())
    transcript = json.loads(s["transcript"])
    if s["step"] == "practice":
        transcript.append({"role": "learner", "text": message})
    asked = [t.get("check_question") or t.get("next_question") for t in transcript if t["role"] == "teacher"]
    asked = [q for q in asked if q]
    history = "\n".join(f"{t['role']}: {t.get('explanation') or t.get('reply') or t.get('text')}"
                        f" {t.get('check_question') or t.get('next_question') or ''}" for t in transcript[-4:])
    weak = related_weak(con, c["id"])
    cross = _cross_hint(con, c["id"])
    # One call: the model judges the answer, and the prompt says which question to ask for either verdict.
    cur = next((t.get("move", "check") for t in reversed(transcript) if t["role"] == "teacher"), "check")
    _, if_right = _plan(transcript, True)
    _, if_wrong = _plan(transcript, False)
    reveal = if_wrong != cur
    move_line = (f"if understood = true, {_move_text(if_right, cross)} "
                 f"If understood = false, {_move_text(if_wrong, cross, if_wrong) if reveal else _retry_text(if_wrong, cross)}")
    if s["step"] == "practice":
        move_line = "the lesson is complete; answer the learner, and only ask a question if they ask for one."
    data = complete_json(llm, FOLLOWUP_SYSTEM.replace("{lang}", lang).replace("{move}", move_line)
                         .replace("{weak}", ", ".join(w["name"] for w in weak) or "none"),
                         f"Concept: {c['name']}\nExcerpts:\n{_context(con, c)}\n\n"
                         f"Questions already asked:\n" + "\n".join(f"- {q}" for q in asked) +
                         f"\n\nConversation so far:\n{history}\n\nLearner: {message}", purpose="teach", book_id=c["book_id"])
    understood = bool(data.get("understood"))
    names = {w["name"]: w["id"] for w in weak}
    linked = [{"name": n, "id": names[n]} for n in (data.get("related_weak") or []) if isinstance(n, str) and n in names]
    data["related_weak"] = [x["name"] for x in linked]  # only real concepts; invented names are dropped
    nxt = if_right if understood else if_wrong
    if s["step"] == "practice":
        nxt = "done"
    if nxt == "done":
        data["next_question"] = None
    if s["step"] != "practice":
        transcript.append({"role": "learner", "text": message})
    transcript.append({"role": "teacher", **data, "move": nxt, "understood": understood})
    step = "practice" if nxt == "done" else ("check" if nxt == "check" else "apply")
    turn = sum(t["role"] == "learner" for t in transcript)
    understood_at = s.get("understood_at_turn") or (turn if understood and cur == "check" else None)
    con.execute("UPDATE sessions SET step=?, transcript=?, understood_at_turn=?, updated_at=datetime('now') WHERE id=?",
                (step, j(transcript), understood_at, session_id))
    con.commit()
    return {"step": step, "move": nxt, "revealed": not understood and reveal, **data, "related_weak": linked}


def _cross_hint(con, concept_id: int) -> str:
    """A confusable or contradicting concept from the verified links, to make the contrast question concrete."""
    r = con.execute(
        "SELECT CASE WHEN r.source_id=? THEN t.name ELSE s.name END n, CASE WHEN r.source_id=? THEN tb.title ELSE sb.title END b "
        "FROM relations r JOIN concepts s ON s.id=r.source_id JOIN concepts t ON t.id=r.target_id "
        "JOIN books sb ON sb.id=s.book_id JOIN books tb ON tb.id=t.book_id "
        "WHERE (r.source_id=? OR r.target_id=?) AND r.type IN ('similar_to','contradicts') ORDER BY r.confidence DESC LIMIT 1",
        (concept_id, concept_id, concept_id, concept_id)).fetchone()
    return f" (for example 「{r['n']}」 from 《{r['b']}》, a verified link)" if r else ""
