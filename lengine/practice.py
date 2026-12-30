"""Practice & Assessment, by mastery dimension.

Each question tests one of the five dimensions (see mastery.py) and has a difficulty (1-3):
  understand  why it holds / what problem it solves        single choice or short answer
  recall      produce it from memory, no hints             fill-in or short answer (never multiple choice)
  explain     explain it to a beginner in your own words   short answer, graded down for copying the book
  reason      what if a condition changes; assumptions     short answer
  apply       a new case not in the book                   application / case analysis
Choice / true-false / fill-in are graded by the program; open answers by the model against a rubric,
with an error type so review knows *why*. An explanation that copies long runs of the book's text is
capped by the program, whatever the model said, because reciting is not explaining.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone

from . import feedback, ingest, mastery, review
from .db import j, rows
from .llm import LLM, complete_json
from .similarity import similarity

ERROR_TYPES = ["none", "misconception", "incomplete", "calculation", "misread_question",
               "cannot_transfer", "forgot_fact", "copied_text"]
QTYPES = ("single_choice", "true_false", "fill_in", "short_answer", "application", "case_analysis")
_CJK = re.compile(r"[\u3400-\u9fff]")
COPY_CAP = 0.5          # explain answers that mostly copy the book score at most this
SAME_QUESTION = 0.8     # a new question this similar to one already asked is a repeat
PAST_QUESTIONS = 30     # the newest questions asked on a concept: shown to the model and checked against
COPY_RATIO = 0.5        # share of the answer made of 10-character runs found in the book

GEN_SYSTEM = """You write practice questions for ONE concept from a book, grounded ONLY in the excerpts given.
Write exactly one question for each requested dimension:
- understand: why the idea holds or what problem it solves (single_choice with 3-4 options, or short_answer)
- recall: produce the idea, definition or key fact from memory WITHOUT hints (fill_in or short_answer; never options)
- explain: explain it to a beginner in your own words, e.g. with an everyday analogy (short_answer)
- reason: what would change if a condition changed, or what assumptions and limits the idea has (short_answer)
- apply: a NEW situation not in the book where the learner must use the idea (application or case_analysis)
difficulty: 1 = straight from the text, 2 = needs connecting two points, 3 = transfer or a subtle trap: do not reuse
the book's own example, set it in another situation where the idea must be recognised.
Use the concept's known misconceptions as distractors and traps.
You are told how this learner did so far. Fit the questions to it: keep to the difficulty asked for each dimension,
aim at the errors they made, and take the angle asked for. Never repeat, reword or re-dress a question from
"Already asked": another number, name or option order on the same task is still the same question.
Return JSON {"questions":[{"dim":"understand|recall|explain|reason|apply","qtype":"single_choice|true_false|fill_in|short_answer|application|case_analysis",
"difficulty":1-3,"prompt":"...","choices":["A ...","B ..."] (single_choice only),
"answer":"correct letter, true/false, the exact fill-in word, or a model answer",
"rubric":"for open answers: the 2-4 points a full answer must contain","pages":[N]}]}
Write in {lang}."""

GRADE_SYSTEM = """Grade a learner's answer against the rubric and model answer. Be fair but strict about reasoning.
The question tests the "{dim}" dimension: {dim_desc}
Return JSON {"score": 0..1, "error_type": one of %s, "feedback": "2-4 sentences: what is right, what is missing,
and one question that makes the learner think rather than giving the full answer away", "pages": [N]}
Write the feedback in the same language as the question.""" % ERROR_TYPES

DIM_DESC = {
    "understand": "does the learner know why it holds and what problem it solves?",
    "recall": "can the learner produce the key content from memory? Wording may differ; content must be right.",
    "explain": "could a beginner follow this explanation? Reward own words, examples and analogies; "
               "reciting the book's sentences is not explaining.",
    "reason": "does the learner trace what changes when a condition changes, and name assumptions and limits?",
    "apply": "does the learner use the idea correctly on the new case, not just restate it?",
}


def _excerpts(con, c: dict) -> list[dict]:
    return ingest.search(con, c["book_id"], f"{c['name']} {c['summary']}", k=6, chapter_id=c["chapter_id"])


def _plan(con: sqlite3.Connection, concept_id: int, dims: list[str]) -> str:
    """What the question writer is told about the learner: per dimension how the last answers went, the difficulty and
    the angle that follow from it, and the errors made on this concept. Rules, not a model: same records, same plan."""
    said = feedback.load(con)
    lines = []
    for d in dims:
        past = rows(con.execute(
            f"SELECT a.question_id, a.score, a.error_type, q.difficulty, q.prompt FROM attempts a JOIN questions q ON q.id=a.question_id "
            f"WHERE a.concept_id=? AND COALESCE(a.dim, q.dim)=? AND a.question_id NOT IN {feedback.WRONG} ORDER BY a.id DESC LIMIT 2",
            (concept_id, d)))
        # flagged without an answer, after the last answered one: the latest thing the learner said about this dimension
        newest = past[0]["question_id"] if past else 0
        flagged = next((r for r in con.execute(
            "SELECT id, difficulty FROM questions WHERE concept_id=? AND dim=? AND id>? AND id NOT IN (SELECT question_id FROM attempts) "
            "ORDER BY id DESC", (concept_id, d, newest)) if said.get(r["id"]) in ("too_easy", "unhelpful")), None)
        kind = said[flagged["id"]] if flagged else said.get(newest)
        if not past:
            diff, how = 2, "never tested"
        else:
            last = past[0]
            how = "last answers (newest first): " + ", ".join(f"{round(p['score'] * 100)}%" for p in past)
            diff = last["difficulty"] or 2
            if last["score"] < 0.6:
                diff -= 1
                how += f"; missed it ({last['error_type'] or 'incomplete'}): approach the same idea from a different angle"
            elif len(past) == 2 and min(p["score"] for p in past) >= 0.85:
                diff += 1
                how += "; right twice in a row: go deeper"
        if flagged:
            diff = flagged["difficulty"] or 2
        if kind == "too_easy":
            diff += 1
            how += "; the learner called the last question too easy"
        if kind == "unhelpful":
            how += "; the learner found the last question unhelpful: ask about something that matters more, another way"
        lines.append(f"- {d}: difficulty {min(3, max(1, diff))}; {how}")
    return "\n".join(lines)


def _asked(con: sqlite3.Connection, concept_id: int) -> list[str]:
    """The newest questions the learner has seen on this concept (answered or flagged)."""
    return [r[0] for r in con.execute(
        f"SELECT prompt FROM questions WHERE concept_id=? AND (id IN (SELECT question_id FROM attempts) OR id IN {feedback.FLAGGED}) "
        "ORDER BY id DESC LIMIT ?", (concept_id, PAST_QUESTIONS))]


def _repeats(prompt: str, asked: list[str]) -> bool:
    return any(similarity(prompt, p) >= SAME_QUESTION for p in asked)


def generate_questions(con: sqlite3.Connection, llm: LLM, concept_id: int, dims: list[str] | None = None,
                       lang: str = "Chinese") -> list[dict]:
    """One new question per requested dimension (default: all five), in one model call, fitted to what the learner
    did so far. A repeat of a question already asked is thrown away and asked for once more."""
    from . import profile   # profile reads practice
    dims = [d for d in (dims or mastery.DIMS) if d in mastery.DIMS]
    asked = _asked(con, concept_id)
    c = dict(con.execute("SELECT * FROM concepts WHERE id=?", (concept_id,)).fetchone())
    excerpts = "\n".join(f"[p.{h['page']}] {h['text']}" for h in _excerpts(con, c))
    user = (f"Dimensions: {', '.join(dims)}\nConcept: {c['name']}\nSummary: {c['summary']}\n"
            f"Misconceptions: {c['confusions']}\nFormulas: {c['formulas']}\n\n"
            f"The learner on this concept:\n{_plan(con, concept_id, dims)}\n{profile.for_tutor(con)}\n\n"
            "Already asked:\n" + ("\n".join(f"- {p[:200]}" for p in asked) or "- none")
            + f"\n\nExcerpts:\n{excerpts}")
    system = GEN_SYSTEM.replace("{lang}", lang)
    data = complete_json(llm, system, user, purpose="practice", book_id=c["book_id"])
    fresh: dict[str, dict] = {}
    repeated: dict[str, str] = {}
    for again in (False, True):
        for q in data.get("questions") or []:
            dim = isinstance(q, dict) and (q.get("dim") or mastery.LEVEL_TO_DIM.get(q.get("level", "")))
            if not dim or not q.get("prompt") or dim not in dims or dim in fresh:
                continue
            if _repeats(str(q["prompt"]), asked):
                repeated[dim] = str(q["prompt"])
            else:
                fresh[dim] = q
        repeated = {d: p for d, p in repeated.items() if d not in fresh}
        if again or not repeated:
            break
        try:
            data = complete_json(llm, system, user.replace(f"Dimensions: {', '.join(dims)}", f"Dimensions: {', '.join(d for d in dims if d in repeated)}", 1)
                                 + "\n\nYour last try repeated questions already asked:\n" + "\n".join(f"- {p[:200]}" for p in repeated.values())
                                 + "\nAsk about a different part of the idea.", purpose="practice", book_id=c["book_id"])
        except Exception:
            if not fresh:
                raise
            break   # the good ones are paid for: keep them; the missing dimension is asked for next time
    out = [store_question(con, concept_id, dim, q) for dim, q in fresh.items()]
    con.commit()
    return out


def store_question(con: sqlite3.Connection, concept_id: int, dim: str, q: dict) -> dict:
    """Saves a question the model wrote, its type and difficulty put right; the caller commits."""
    qtype = q.get("qtype") if q.get("qtype") in QTYPES else "short_answer"
    if dim == "recall" and qtype in ("single_choice", "true_false"):
        qtype = "short_answer"  # recognising is not recalling
    if qtype == "single_choice" and not q.get("choices"):
        qtype = "short_answer"
    try:
        diff = min(3, max(1, int(q.get("difficulty") or 2)))
    except (TypeError, ValueError):
        diff = 2
    level = {"recall": "recall", "apply": "apply"}.get(dim, "understand")
    qid = con.execute(
        "INSERT INTO questions(concept_id, qtype, level, dim, difficulty, prompt, choices, answer, rubric, pages) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (concept_id, qtype, level, dim, diff, q["prompt"], j(q.get("choices") if qtype == "single_choice" else None),
         str(q.get("answer", "")), _text(q.get("rubric")), j(q.get("pages", [])))).lastrowid
    return {**q, "id": qid, "dim": dim, "qtype": qtype, "difficulty": diff}


def _text(v) -> str:
    """A rubric is asked for as text; now and then it comes as a list of points."""
    return "；".join(map(str, v)) if isinstance(v, list) else str(v or "")


def open_questions(con: sqlite3.Connection, concept_id: int, dims: list[str] | None = None) -> list[dict]:
    """Questions already written, not yet answered and not flagged (reused before paying for new ones)."""
    qs = rows(con.execute("SELECT * FROM questions WHERE concept_id=? AND id NOT IN (SELECT question_id FROM attempts) "
                          f"AND id NOT IN {feedback.FLAGGED} ORDER BY id", (concept_id,)))
    return [q for q in qs if not dims or q.get("dim") in dims]


def questions_for(con, llm_factory, concept_id: int, dims: list[str] | None = None) -> list[dict]:
    """One open question per requested dimension, writing only the missing ones."""
    want = list(dims or mastery.DIMS)
    have: dict[str, dict] = {}
    for q in open_questions(con, concept_id, want):
        have.setdefault(q["dim"], q)
    missing = [d for d in want if d not in have]
    if missing:
        for q in generate_questions(con, llm_factory(), concept_id, missing):
            have.setdefault(q["dim"], q)
    return [have[d] for d in want if d in have]


def _deterministic(q: dict, response: str) -> dict | None:
    ans = (q["answer"] or "").strip()
    r = response.strip()
    if q["qtype"] == "single_choice":
        ok = r[:1].upper() == ans[:1].upper()
        return {"score": 1.0 if ok else 0.0, "error_type": "none" if ok else "misconception",
                "feedback": "正确。" if ok else f"正确答案是 {ans}。"}
    if q["qtype"] == "true_false":
        norm = lambda s: s.lower() in ("true", "t", "对", "正确", "是", "yes", "√")
        ok = norm(r) == norm(ans)
        return {"score": 1.0 if ok else 0.0, "error_type": "none" if ok else "misconception",
                "feedback": "正确。" if ok else f"答案是 {ans}。"}
    if q["qtype"] == "fill_in":
        s = similarity(r, ans)
        return {"score": 1.0 if s >= 0.85 else 0.0, "error_type": "none" if s >= 0.85 else "forgot_fact",
                "feedback": "正确。" if s >= 0.85 else f"答案是 {ans}。"}
    return None


def copied_share(answer: str, source: str, run: int = 10) -> float:
    """Share of the answer's characters covered by runs of `run` characters that also appear in the source."""
    a = re.sub(r"\s+", "", answer)
    s = re.sub(r"\s+", "", source)
    if len(a) < run * 2:
        return 0.0
    grams = {s[i:i + run] for i in range(len(s) - run + 1)}
    covered = [False] * len(a)
    for i in range(len(a) - run + 1):
        if a[i:i + run] in grams:
            for k in range(i, i + run):
                covered[k] = True
    return sum(covered) / len(a)


def grade(con: sqlite3.Connection, llm: LLM | None, question_id: int, response: str,
          confidence: int | None = None, now: datetime | None = None) -> dict:
    q = dict(con.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone())
    dim = q.get("dim") or mastery.LEVEL_TO_DIM.get(q["level"], "understand")
    result = _deterministic(q, response)
    if result is None:
        if llm is None:
            raise RuntimeError("open answers need a model to grade")
        system = GRADE_SYSTEM.replace("{dim}", dim).replace("{dim_desc}", DIM_DESC[dim])
        zh = bool(_CJK.search(q["prompt"]))
        if zh:
            system += "\nThe question is in Chinese: write the feedback in Simplified Chinese (反馈必须用简体中文)."
        user = (f"Question: {q['prompt']}\nModel answer: {q['answer']}\nRubric: {q['rubric']}\n"
                f"Learner answer: {response}")
        result = complete_json(llm, system, user, purpose="grading", book_id=_book_of(con, q["concept_id"]))
        if zh and not _CJK.search(str(result.get("feedback", ""))):  # Haiku sometimes answers in English anyway
            result = complete_json(llm, system + "\n上一次的反馈用了英文。这次请全部用简体中文写 feedback。", user,
                                   purpose="grading", book_id=_book_of(con, q["concept_id"]))
        try:
            result["score"] = max(0.0, min(1.0, float(result.get("score", 0))))
        except (TypeError, ValueError):
            result["score"] = 0.0
        if result.get("error_type") not in ERROR_TYPES:
            result["error_type"] = "incomplete" if result["score"] < 1 else "none"
    if dim == "explain":
        c = dict(con.execute("SELECT * FROM concepts WHERE id=?", (q["concept_id"],)).fetchone())
        source = " ".join(h["text"] for h in _excerpts(con, c)) + " " + (c.get("summary") or "")
        share = copied_share(response, source)
        if share >= COPY_RATIO:
            result["score"] = min(result["score"], COPY_CAP)
            result["error_type"] = "copied_text"
            result["feedback"] = (f"这段回答约 {round(share * 100)}% 是书里的原句。解释要用你自己的话，"
                                  "试着举一个生活里的例子讲给没读过这本书的人听。 " + str(result.get("feedback", "")))
    conf = confidence if confidence in (1, 2, 3) else None
    now = now or datetime.now(timezone.utc)
    con.execute("INSERT INTO attempts(question_id, concept_id, response, score, error_type, feedback, dim, confidence, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (question_id, q["concept_id"], response, result["score"], result["error_type"], result.get("feedback", ""),
                 dim, conf, now.strftime("%Y-%m-%d %H:%M:%S")))
    sched = review.review(con, q["concept_id"], dim, result["score"], now, commit=False)
    if feedback.load(con).get(question_id) == "wrong":   # flagged meanwhile, on another device
        feedback.rebuild_card(con, q["concept_id"], dim)
        sched["counted"] = False
    con.commit()
    return {**result, "dim": dim, "next_review": sched["due"], "counted": sched["counted"],
            "status": concept_progress(con, q["concept_id"], now)}


def _book_of(con, concept_id: int) -> int | None:
    r = con.execute("SELECT book_id FROM concepts WHERE id=?", (concept_id,)).fetchone()
    return r["book_id"] if r else None


def evidence(con: sqlite3.Connection, concept_ids: list[int] | None = None, until: str | None = None
             ) -> dict[int, dict[str, list]]:
    """{concept_id: {dim: [(score, difficulty, confidence), ...oldest first]}} in one query."""
    sql = ("SELECT a.concept_id, a.score, a.confidence, COALESCE(a.dim, q.dim) dim, q.level, q.difficulty "
           f"FROM attempts a JOIN questions q ON q.id=a.question_id WHERE a.question_id NOT IN {feedback.WRONG}")
    args: list = []
    if concept_ids is not None:
        if not concept_ids:
            return {}
        sql += f" AND a.concept_id IN ({','.join('?' * len(concept_ids))})"
        args += concept_ids
    if until:
        sql += " AND a.created_at < ?"
        args.append(until)
    out: dict[int, dict[str, list]] = {}
    for r in con.execute(sql + " ORDER BY a.id", args):
        dim = r["dim"] or mastery.LEVEL_TO_DIM.get(r["level"], "understand")
        out.setdefault(r["concept_id"], {}).setdefault(dim, []).append((r["score"], r["difficulty"], r["confidence"]))
    return out


def concept_progress(con: sqlite3.Connection, concept_id: int, now: datetime | None = None) -> dict:
    ev = evidence(con, [concept_id]).get(concept_id, {})
    rec = {d: v["recall"] for d, v in review.recall_map(con, [concept_id], now).get(concept_id, {}).items()}
    st = mastery.concept_status(ev, rec)
    st["next"] = mastery.next_step(st["dims"]) if st["status"] != "not_started" else None
    return st


def mistakes(con: sqlite3.Connection, book_id: int) -> list[dict]:
    return rows(con.execute(
        "SELECT a.id, a.created_at, a.response, a.score, a.error_type, a.feedback, q.prompt, q.answer, "
        "COALESCE(a.dim, q.dim, q.level) level, c.name AS concept, q.pages FROM attempts a JOIN questions q ON q.id=a.question_id "
        f"JOIN concepts c ON c.id=a.concept_id WHERE c.book_id=? AND a.score < 0.7 AND a.question_id NOT IN {feedback.WRONG} ORDER BY a.id DESC", (book_id,)))


def public(q: dict) -> dict:
    """A question as shown to the learner (no answer or rubric)."""
    out = {k: (json.loads(q[k]) if k in ("choices", "pages") and isinstance(q.get(k), str) else q.get(k))
           for k in ("id", "qtype", "level", "dim", "difficulty", "prompt", "choices", "pages")}
    out["dim"] = out["dim"] or mastery.LEVEL_TO_DIM.get(q.get("level", ""), "understand")
    return out
