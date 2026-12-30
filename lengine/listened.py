"""听完就用上: an episode really played to 80% asks for one sentence, then up to three questions on what was heard.

What counts as heard: the players report the stretches that went by at playing speed (web/src/heard.ts); a jump adds
nothing. Their union is kept per episode, so an hour heard in three sittings counts, and the same minute twice
counts once. The saved position (playback) is not used: dragging the bar to the end moves it too.

The learner's sentence comes first and is an ordinary 想法 (notes). With subtitles, one model call then writes the
questions from the heard parts only, each tied to a sentence of the subtitles that the program checks. A question
belongs to a small concept of the episode, so its answer enters 今日复习 like any other. Without subtitles it ends
with the sentence. Its AI cost shares the assistant's daily cap. Nothing here changes or removes learning records.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from . import assistant, clock, feedback, notes, practice
from .db import j, rows
from .llm import LLM, complete_json

SHARE = 0.8
JOIN_SEC = 1.5            # stretches this close together are one: the players report about 4 times a second
MAX_RANGES = 500
MAX_QUESTIONS = 3
MAX_CHARS = 24_000        # subtitles sent to the model; a longer episode is sampled evenly over what was heard
SAMPLES = 8
MIN_CHARS = 200
OUT_TOKENS = 1500         # what the answer is budgeted at, for the estimate
SHOWN = 3                 # episodes offered in 今日复习, newest first
SHOWN_DAYS = 14
TAG = "最值得记的一点"
PURPOSE = assistant.PURPOSE_LISTENED
DIMS = ("understand", "recall", "apply")

SYSTEM = """You write questions for a learner who has just listened to an episode. Use ONLY the subtitle excerpts given:
they are the parts the learner really heard. Subtitles may contain recognition errors: read past them, never ask about them.
Pick up to %d ideas that are worth keeping (a judgement, a cause, a method; not trivia such as dates, names or who spoke), each a
different idea, from different parts of the episode. Fewer is fine when the excerpts carry fewer. One question per idea:
- understand: why it holds or what problem it solves (single_choice with 3-4 options, or short_answer)
- recall: say the idea from memory (short_answer)
- apply: a NEW everyday or work situation where the idea must be used (application)
The question must make sense to someone who heard the episode without seeing the excerpts.
If the learner wrote what they found most useful, let one question go deeper into that, when the excerpts cover it.
Return JSON {"items":[{"name":"the idea as a short noun phrase","summary":"the idea in 1-2 sentences, as the speaker puts it",
"quote":"copied EXACTLY from one excerpt, 10-60 characters, the passage the question rests on",
"dim":"understand|recall|apply","qtype":"single_choice|short_answer|application","difficulty":1-3,"prompt":"...",
"choices":["A ...","B ..."] (single_choice only),"answer":"always: the correct letter, or for open answers a model answer in 1-3 sentences",
"rubric":"for open answers: the 2-3 points a full answer must contain"}]}
Write in Simplified Chinese.""" % MAX_QUESTIONS


class ListenedError(ValueError):
    """Shown to the learner as is."""


# ---- what was heard ----------------------------------------------------------------------------------------

def merge(ranges, limit: float | None = None) -> list[list[float]]:
    """Sorted, clipped to [0, limit], overlapping or touching stretches joined. Anything that is not a stretch is dropped."""
    ok = []
    for r in ranges or []:
        a, b = float(r[0]), float(r[1])
        if not (math.isfinite(a) and math.isfinite(b)):
            continue
        a, b = max(0.0, a), min(b, limit) if limit else b
        if b > a:
            ok.append((a, b))
    out: list[list[float]] = []
    for a, b in sorted(ok):
        if out and a <= out[-1][1] + JOIN_SEC:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [[round(a, 1), round(b, 1)] for a, b in out]


_write = threading.Lock()     # one process serves the app: two saves at once must not lose a stretch


def record(con: sqlite3.Connection, book_id: int, ranges, duration: float | None) -> bool:
    """Adds what was just heard. True once the episode is over the line, now or before: said with every save, as the
    answer to the one that crossed it may never reach the page (a phone being locked)."""
    with _write:
        old = con.execute("SELECT ranges, heard_at FROM listening WHERE book_id=?", (book_id,)).fetchone()
        had = json.loads(old["ranges"]) if old else []
        known = con.execute("SELECT duration_sec FROM books WHERE id=?", (book_id,)).fetchone()[0]
        length = next((d for d in (duration, known) if d and math.isfinite(d) and d > 0), None)
        now = merge([*had, *(ranges or [])], length)[:MAX_RANGES]
        sec = round(sum(b - a for a, b in now), 1)
        before = bool(old and old["heard_at"])
        first = bool(length and sec >= SHARE * length and not before)
        if not now or (now == had and not first):
            return before
        con.execute("INSERT INTO listening(book_id, ranges, heard_sec, heard_at) VALUES (?,?,?,CASE WHEN ? THEN datetime('now') END) "
                    "ON CONFLICT(book_id) DO UPDATE SET ranges=excluded.ranges, heard_sec=excluded.heard_sec, "
                    "heard_at=coalesce(listening.heard_at, excluded.heard_at), updated_at=datetime('now')",
                    (book_id, j(now), sec, 1 if first else 0))
        con.commit()
        return first or before


# ---- where the learner is with an episode ------------------------------------------------------------------

def _row(con, book_id: int) -> dict:
    r = con.execute("SELECT l.*, b.transcript_status FROM listening l JOIN books b ON b.id=l.book_id "
                    "WHERE l.book_id=? AND l.heard_at IS NOT NULL", (book_id,)).fetchone()
    if not r:
        raise ListenedError("这一集还没有听到 80%")
    return dict(r)


def _questions(con, ids: list[int]) -> list[dict]:
    """The questions of an episode, in order. Ones deleted with a rebuilt map are gone."""
    if not ids:
        return []
    found = {q["id"]: q for q in rows(con.execute(f"SELECT * FROM questions WHERE id IN ({','.join('?' * len(ids))})", ids))}
    answered = {r[0] for r in con.execute(f"SELECT question_id FROM attempts WHERE question_id IN ({','.join('?' * len(ids))})", ids)}
    said = feedback.load(con)
    return [{**practice.public(found[i]), "concept_id": found[i]["concept_id"], "answered": i in answered or i in said} for i in ids if i in found]


def view(con: sqlite3.Connection, book_id: int) -> dict | None:
    """None until the episode was heard. `done`: nothing left to ask for."""
    try:
        r = _row(con, book_id)
    except ListenedError:
        return None
    qs = _questions(con, json.loads(r["question_ids"]))
    can_ask = r["transcript_status"] == "ready"
    note = r["takeaway_note_id"] is not None
    done = r["dismissed_at"] is not None or (note and (not can_ask or (bool(qs) and all(q["answered"] for q in qs))))
    return {"heard_at": r["heard_at"], "heard_sec": r["heard_sec"], "written": note, "can_ask": can_ask, "questions": qs, "done": done}


def waiting(con: sqlite3.Connection) -> list[dict]:
    """For 今日复习: the episodes heard lately that still wait for the sentence or an answer."""
    out = []
    for r in con.execute("SELECT b.id, b.title, b.source_type FROM listening l JOIN books b ON b.id=l.book_id "
                         "WHERE l.dismissed_at IS NULL AND l.heard_at >= datetime('now', ?) ORDER BY l.heard_at DESC, b.id DESC",
                         (f"-{SHOWN_DAYS} days",)).fetchall():
        v = view(con, r["id"])
        if v and not v["done"]:
            out.append({"id": r["id"], "title": r["title"], "source_type": r["source_type"], "listened": v})
            if len(out) == SHOWN:
                break
    return out


def dismiss(con: sqlite3.Connection, book_id: int) -> dict:
    _row(con, book_id)
    con.execute("UPDATE listening SET dismissed_at=coalesce(dismissed_at, datetime('now')) WHERE book_id=?", (book_id,))
    con.commit()
    return view(con, book_id)


def write(con: sqlite3.Connection, book_id: int, text: str) -> dict:
    """The learner's sentence, kept as a 想法 on the episode. The same words again (double tap, retry)
    are one 想法; other words, from a page opened earlier or on another device, are kept as one more."""
    with _write:
        first = _row(con, book_id)["takeaway_note_id"] is None
        said = [n["body"] for n in notes.for_book(con, book_id) if TAG in n["tags"]]
        if first or (text or "").strip() not in said:
            try:
                n = notes.create(con, (text or "").strip(), book_id=book_id, tags=[TAG])
            except notes.NoteError as e:
                raise ListenedError(str(e))
            con.execute("UPDATE listening SET takeaway_note_id=coalesce(takeaway_note_id, ?) WHERE book_id=?", (n["id"], book_id))
            con.commit()
    return view(con, book_id)


# ---- the questions -----------------------------------------------------------------------------------------

def _flat(s: str) -> str:
    return re.sub(r"[\W_]+", "", s or "").lower()


def heard_cues(con, book_id: int, ranges: list[list[float]]) -> list[dict]:
    """The subtitle lines whose middle was heard."""
    out, i = [], 0
    for c in con.execute("SELECT t_start, t_end, text_s FROM media_cues WHERE book_id=? ORDER BY t_start, ord", (book_id,)):
        mid = (c["t_start"] + (c["t_end"] if c["t_end"] is not None else c["t_start"])) / 2
        while i < len(ranges) and ranges[i][1] < mid:
            i += 1
        if i < len(ranges) and ranges[i][0] <= mid:
            out.append(dict(c))
    return out


def _sample(cues: list[dict]) -> list[list[dict]]:
    """All of it as one block, or SAMPLES blocks spread evenly over what was heard when it is too long."""
    total = sum(len(c["text_s"]) for c in cues)
    if total <= MAX_CHARS:
        return [cues] if cues else []
    blocks: list[list[dict]] = [[] for _ in range(SAMPLES)]
    share, at = total / SAMPLES, 0
    for c in cues:
        k = min(SAMPLES - 1, int(at / share))
        if at - k * share < MAX_CHARS / SAMPLES:
            blocks[k].append(c)
        at += len(c["text_s"])
    return [b for b in blocks if b]


def _prompt(con, book_id: int, blocks: list[list[dict]], sentence: str) -> str:
    title = con.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()[0]
    names = [r[0] for r in con.execute("SELECT name FROM concepts WHERE book_id=? ORDER BY importance DESC, id LIMIT 60", (book_id,))]
    return (f"Episode: {title}\nThe learner's most useful point: {sentence or '-'}\n"
            f"Ideas this episode already has (use the same name when your question is about one of them): {'、'.join(names) or '-'}\n\n"
            + "\n\n".join(f"Excerpt {n}:\n" + " ".join(c["text_s"] for c in b) for n, b in enumerate(blocks, 1)))


def _place(quote: str, blocks: list[list[dict]]) -> float | None:
    """The second the quoted passage starts at, or None when it is not in what was sent."""
    want = _flat(quote)
    if len(want) < 6:
        return None
    for b in blocks:
        text, starts = "", []
        for c in b:
            starts.append((len(text), c["t_start"]))
            text += _flat(c["text_s"])
        at = text.find(want)
        if at >= 0:
            return next(t for pos, t in reversed(starts) if pos <= at)
    return None


def _checked(data: dict, blocks: list[list[dict]]) -> list[dict]:
    """The items that hold: a passage found in the subtitles, a question, and for a choice an answer among the options."""
    out, names = [], set()
    for it in data.get("items") or []:
        if not isinstance(it, dict) or it.get("dim") not in DIMS:
            continue
        name, prompt, answer = (str(it.get(k) or "").strip() for k in ("name", "prompt", "answer"))
        t = _place(str(it.get("quote") or ""), blocks)
        if it.get("qtype") != "single_choice":
            answer = answer or practice._text(it.get("rubric")).strip()    # Haiku sometimes gives an open question only its points
        if not name or not prompt or not answer or name in names or t is None:
            continue
        if it.get("qtype") == "single_choice":
            # graded by the first letter (practice._deterministic), so each option needs its own; recall never shows options
            opts = it["choices"] if isinstance(it.get("choices"), list) else []
            letters = [str(o).strip()[:1].upper() for o in opts]
            if it["dim"] == "recall" or len(opts) < 2 or letters != list("ABCDEF"[:len(opts)]) or answer[:1].upper() not in letters:
                continue
        names.add(name)
        out.append({**it, "name": name, "prompt": prompt, "answer": answer, "t": t})
    return out[:MAX_QUESTIONS]


def _store(con, book_id: int, items: list[dict]) -> list[int]:
    ids = []
    for it in items:
        p = con.execute("SELECT page FROM pages WHERE book_id=? AND t_start<=? ORDER BY t_start DESC LIMIT 1", (book_id, it["t"])).fetchone() \
            or con.execute("SELECT page FROM pages WHERE book_id=? ORDER BY page LIMIT 1", (book_id,)).fetchone()
        page = p["page"]
        same = con.execute("SELECT id FROM concepts WHERE book_id=? AND name=? ORDER BY id LIMIT 1", (book_id, it["name"])).fetchone()
        if same:
            cid = same["id"]
        else:
            ch = con.execute("SELECT id FROM chapters WHERE book_id=? AND page_start<=? AND page_end>=? ORDER BY ord LIMIT 1",
                             (book_id, page, page)).fetchone()
            cid = con.execute("INSERT INTO concepts(book_id, chapter_id, key, name, kind, form, summary, quote, pages) "
                              "VALUES (?,?,?,?,'concept','definition',?,?,?)",
                              (book_id, ch["id"] if ch else None, f"heard-{uuid.uuid4().hex[:12]}", it["name"],
                               str(it.get("summary") or ""), str(it["quote"]), j([page]))).lastrowid
        ids.append(practice.store_question(con, cid, it["dim"], {**it, "pages": [page]})["id"])
    return ids


_asking = threading.Lock()    # one at a time: a double tap waits and gets the questions the first one paid for


def ask(con: sqlite3.Connection, llm_factory, book_id: int) -> dict:
    """Up to three questions on the heard parts, once per episode."""
    with _asking:
        r = _row(con, book_id)
        if r["takeaway_note_id"] is None:
            raise ListenedError("先写一句最值得记的一点")
        if r["transcript_status"] != "ready":
            raise ListenedError("这一集没有字幕，不能出题")
        if _questions(con, json.loads(r["question_ids"])):
            return view(con, book_id)
        blocks = _sample(heard_cues(con, book_id, json.loads(r["ranges"])))
        if sum(len(c["text_s"]) for b in blocks for c in b) < MIN_CHARS:
            raise ListenedError("听过的部分字幕太少，出不了题")
        note = con.execute("SELECT body FROM notes WHERE id=? AND deleted_at IS NULL", (r["takeaway_note_id"],)).fetchone()
        user = _prompt(con, book_id, blocks, note["body"][:500] if note else "")
        llm = llm_factory()
        off = clock.local(datetime.now(timezone.utc)).utcoffset()
        assistant.check_budget(con, llm, PURPOSE, len(SYSTEM) + len(user), OUT_TOKENS, -int(off.total_seconds() // 60))
        items = _checked(complete_json(llm, SYSTEM, user, purpose=PURPOSE, book_id=book_id), blocks)
        if not items:
            raise ListenedError("这次没有出成题，再试一次")
        try:
            con.execute("UPDATE listening SET question_ids=? WHERE book_id=?", (j(_store(con, book_id, items)), book_id))
            con.commit()
        except Exception:
            con.rollback()     # a transaction left open on this thread would lock the database for all others
            raise
        return view(con, book_id)
