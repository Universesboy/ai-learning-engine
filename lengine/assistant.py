"""AI 阅读助手: deep reading, critical thinking, research within the library, applying it to the learner's life,
and helping the learner form their own view, about a passage, a chapter or a whole book or 个人成长 document.

Grounding (no web search, by Colin's choice on 2026-12-06): the model sees numbered sources and may cite only
those. [S…] are passages of the text being read (the selection with its surroundings, then the closest
passages of the same book or document), [B…] passages from other books in the library (延伸研究), [M…] the
learner's own records (their words, quoted), [G…] their 个人成长 overview (联系我的实际 / 帮我成观点).
Every point is typed (原文事实 / 作者观点 / 推论 / 假设 / 反问). A fact or an author's view must carry a quote
copied from a cited source; the program checks it, and a point whose quote is not found is kept but marked
证据不足 with its citations removed. Titles, pages and chapters come from the database, never the model.

What the AI writes is stored apart from the learner's own records (ai_outputs), as a draft until they press
保存; it never edits a record. Each run costs a little (Haiku by default, purpose "assistant"); a day's spend
is capped (AI_DAILY_CAP_USD, $1 by default) and going over needs the learner's own confirmation.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import crossbook, growth, growth_assess, ingest, records, relations
from .db import rows
from .llm import LLM, complete_json, cost_usd

# a model without a price in llm.PRICES (e.g. another provider) is counted at this rate, so the cap still holds
FALLBACK_USD_PER_M = (1.0, 5.0)


def _cost(model: str | None, prompt_tokens: int, completion_tokens: int) -> float:
    usd = cost_usd(model, prompt_tokens, completion_tokens) if model else None
    if usd is None:
        usd = (prompt_tokens * FALLBACK_USD_PER_M[0] + completion_tokens * FALLBACK_USD_PER_M[1]) / 1e6
    return usd

log = logging.getLogger(__name__)

PURPOSE = "assistant"
PURPOSE_LISTENED = "listened"   # the questions after an episode (listened.py): same daily cap
CAP_USD = float(os.environ.get("AI_DAILY_CAP_USD", "1"))
OUT_TOKENS = 1800             # what a run's answer is budgeted at, for the estimate
CONTEXT_CHARS = 1400          # the selection with its surroundings
PASSAGE_CHARS = 900
STALE_MIN = 5                 # a run still 'running' after this long, that this process isn't running, was cut off (a restart)
HARD_MIN = 15                 # no run takes this long, even one this process holds (a stalled connection)

TASKS = {
    "explain": ("深度解读", """Explain the selected passage in depth: what it says, the key terms, the author's
reasoning step by step, what it assumes, and how it connects to the rest of the text (cite [S…]). Separate what
the text states from your own interpretation."""),
    "critique": ("批判性思考", """Think critically about the passage: the strength of the argument, hidden
assumptions, possible counterexamples, what evidence would be needed, and where other books in the sources or
the learner's own records disagree. Do not attack a straw man: first state the author's best case (cite [S…])."""),
    "extend": ("延伸研究", """Research beyond the passage, but ONLY within the given sources: other passages
of this text and other books in the learner's library [B…]. Point out where other authors agree, add
something, or disagree, and what to read next in the library. There is no web search; if the library does not
cover something, say so in "gaps" instead of using outside knowledge."""),
    "apply": ("联系我的实际", """Connect the passage to the learner's own situation, using ONLY their records
[M…] and their growth notes [G…]. Make a connection only where one really exists and cite it; if nothing in
their notes relates, say so plainly in "gaps" and suggest one question they could ask themselves instead.
Be concrete: an action, a test, a habit, tied to what they wrote."""),
    "own_view": ("帮我成观点", """Help the learner form their OWN view. Do not conclude for them. Lay out the
author's claim (cite [S…]), what the learner has written so far [M…], tensions or contradictions between them,
counter-evidence from other sources, and 3-5 sharp questions (type "question") that would decide the matter.
End without a verdict."""),
    "wrapup": ("读完总结", """The learner finished (or paused) this text. From THEIR records — each [S…] is a
passage they marked (the author's words) and the [M…] with the same number is what they wrote about it —
summarize what they took from it: the main ideas they engaged with (cite), how their own thinking moved, and
where their notes disagree with the author. Then return "actions": 2-5 concrete next steps tied to their records
(cite them), each something they can do in the next week or month ("when"). Put their open questions and what
the records don't cover in "gaps". Do not add ideas from the text they did not mark."""),
    "note_check": ("对照原文看我的笔记", """Compare the learner's own notes on this text — each [M…] is something
they wrote — with the passages of the source [S…] that are closest to those notes. Report, each as a point:
what the source says that their notes captured well (type "author", cite the [S…] and the [M…], quote the
source); what the cited passages say that none of their notes mention (type "author", quote the source);
where a note says something different from, or more than, the source (type "inference", cite both and say
exactly what differs). You see excerpts, not the whole text: say so in "gaps", with what could not be
checked. Do not grade the learner, do not suggest a mastery level, and never rewrite their notes."""),
    "ask": ("提问", """Answer the learner's question about the passage or the text, using only the sources.
If the sources do not answer it, say so in "gaps"."""),
    "assess": growth_assess.TASK,
}
POINT_TYPES = {"fact": "原文事实", "author": "作者观点", "inference": "推论", "hypothesis": "假设", "question": "反问"}
NEEDS_QUOTE = {"fact", "author"}

SYSTEM = """You are a reading assistant for one learner. You work ONLY from the numbered sources given:
[S…] the text being read, [B…] other books in their library, [M…] the learner's own notes (their words),
[G…] the learner's growth notes. No outside knowledge presented as fact, no web.
Task: {task}
Return JSON: {{"summary": "one or two sentences", "points": [{{"text": "...", "type": "fact|author|inference|hypothesis|question",
 "cites": ["S1"], "quote": "copied EXACTLY from one cited source, 8-80 characters"}}], "gaps": "what the sources do not cover, or empty"{actions}}}
Rules:
- type "fact" = what the text literally states; "author" = the author's opinion or argument; "inference" = your
  own reasoning from the sources; "hypothesis" = a guess that would need checking; "question" = a question for
  the learner to think about.
- "fact" and "author" points MUST cite sources and carry an exact quote from one of them. Other types cite when
  they rest on a source.
- Quote the learner's notes [M…] as theirs ("你写过…"); never rewrite or correct them.
- Never write source ids (S1, M3, …) inside "text", "summary" or "gaps": put them only in "cites". Refer to
  a note as "你写的…" or by what it says.
- 4-9 points, each one or two sentences. Write in Chinese."""


class BudgetExceeded(Exception):
    def __init__(self, spent: float, estimate: float, cap: float):
        self.spent, self.estimate, self.cap = spent, estimate, cap
        super().__init__(f"今天 AI 助手已用 ${spent:.3f}，这次约 ${estimate:.3f}，会超过每日上限 ${cap:.2f}。确认后才会继续。")


class AssistantError(ValueError):
    """Shown to the learner as is."""


# ---- sources -----------------------------------------------------------------------------------------------

def _norm(s: str) -> str:
    return "".join((s or "").split())


def _window(text: str, quote: str, size: int) -> str:
    """The part of `text` around the quote (whitespace-insensitive), else its start."""
    if not text:
        return ""
    nq = _norm(quote)[:40]
    if nq:
        # map normalised positions back onto the text
        idx_map, flat = [], []
        for i, ch in enumerate(text):
            if not ch.isspace():
                idx_map.append(i)
                flat.append(ch)
        pos = "".join(flat).find(nq)
        if pos >= 0:
            centre = idx_map[pos]
            start = max(0, centre - size // 2)
            return text[start:start + size]
    return text[:size]


def _book_context(con, book_id: int, page: int | None, quote: str) -> dict | None:
    """The selection in its book with its surroundings: the chunks of its page (±1), else where the quote is."""
    chunks = []
    if page:
        chunks = rows(con.execute(
            "SELECT c.id, c.page, c.text, ch.title chapter FROM chunks c LEFT JOIN chapters ch ON ch.id=c.chapter_id "
            "WHERE c.book_id=? AND c.page BETWEEN ? AND ? ORDER BY c.page, c.ord", (book_id, page - 1, page + 1)))
    text = "\n".join(c["text"] for c in chunks)
    moved = False
    if quote and _norm(quote)[:40] not in _norm(text):
        hits = ingest.search(con, book_id, quote[:60], k=1)
        if hits:
            h = con.execute("SELECT c.id, c.page, c.text, ch.title chapter FROM chunks c LEFT JOIN chapters ch "
                            "ON ch.id=c.chapter_id WHERE c.id=?", (hits[0]["id"],)).fetchone()
            chunks, text, moved = [dict(h)], h["text"], True
    if not chunks:
        return None
    on_page = next((c for c in chunks if c["page"] == page), chunks[0])
    return {"text": _window(text, quote, CONTEXT_CHARS), "page": on_page["page"] if moved or not page else page, "chapter": on_page["chapter"],
            "chunk_ids": [c["id"] for c in chunks]}


def _growth_root() -> Path:
    return Path(os.environ.get("ENGINE_DATA", "data")) / "growth"


def _doc_text(doc_path: str) -> str:
    try:
        return growth.read(_growth_root(), doc_path)["text"]
    except (FileNotFoundError, ValueError):
        raise AssistantError("找不到这篇文档")


def gather(con, *, task: str, book_id: int | None, doc_path: str | None, quote: str, question: str,
           page: int | None = None) -> dict:
    """The numbered sources for one run, and how to show each (title, page, chapter: from the database)."""
    if task not in TASKS:
        raise AssistantError("不支持这个任务")
    if (book_id is None) == (doc_path is None):
        raise AssistantError("要指明是哪本书或哪篇文档")
    if task == "assess" or growth_assess.skill_id_of(doc_path) is not None:   # a skill's page: only its own task
        if task != "assess" or book_id is not None:
            raise AssistantError("这个任务不能用在这里")
        return growth_assess.gather(con, doc_path)
    quote, question = (quote or "").strip()[:2000], (question or "").strip()[:1000]
    if task == "wrapup":
        return _gather_wrapup(con, book_id, doc_path)
    if task == "note_check":
        return _gather_note_check(con, book_id)
    if task == "ask" and not question:
        raise AssistantError("先写下你的问题")
    if not quote and not question:
        raise AssistantError("先选中一段原文，或写下你的问题")
    probe = (question + " " + quote).strip()[:300]
    src: list[dict] = []

    def add(prefix: str, text: str, **meta):
        n = sum(1 for s in src if s["id"].startswith(prefix)) + 1
        src.append({"id": f"{prefix}{n}", "text": text, **meta})

    if book_id is not None:
        b = con.execute("SELECT id, title, author FROM books WHERE id=?", (book_id,)).fetchone()
        if not b:
            raise AssistantError("没有这本书")
        title = b["title"]
        ctx = _book_context(con, book_id, page, quote) if quote else None
        seen = set(ctx["chunk_ids"]) if ctx else set()
        if ctx:
            add("S", ctx["text"], book_id=book_id, title=title, page=ctx["page"], chapter=ctx["chapter"], selected=True)
        for h in ingest.search(con, book_id, probe, k=6):
            if h["id"] in seen or len([s for s in src if s["id"].startswith("S")]) >= 5:
                continue
            seen.add(h["id"])
            ch = con.execute("SELECT title FROM chapters WHERE id=?", (h["chapter_id"],)).fetchone() if h["chapter_id"] else None
            add("S", h["text"][:PASSAGE_CHARS], book_id=book_id, title=title, page=h["page"], chapter=ch["title"] if ch else None)
    else:
        text = _doc_text(doc_path)
        title = doc_path.rsplit("/", 1)[-1].removesuffix(".md")
        add("S", _window(text, quote, CONTEXT_CHARS * 2) if quote else text[:CONTEXT_CHARS * 2], doc_path=doc_path,
            title=title, selected=bool(quote))
    if task in ("extend", "critique", "own_view"):
        others = [r[0] for r in con.execute("SELECT id FROM books WHERE id != ? AND coalesce(source_type,'book')='book'",
                                            (book_id or -1,))]
        if others:
            try:
                for p in crossbook.retrieve(con, probe, others)[:6]:
                    add("B", p["text"][:PASSAGE_CHARS], book_id=p["book_id"], title=p["book"], page=p["page"], chapter=p["chapter"])
            except Exception:
                log.warning("library passages unavailable", exc_info=True)
    mine = records.search(con, probe, limit=8)["items"][:6]
    for a in mine:
        body = (a.get("note") or {}).get("body") or ""
        text = (f"（划的原文）{a['quote']}\n" if a["quote"] else "") + (f"（我写的）{body}" if body else "")
        if text.strip():
            add("M", text[:600], annotation_id=a["id"], book_id=a.get("book_id"), doc_path=a.get("doc_path"),
                title=a.get("source_title"), page=a.get("page"))
    if task in ("apply", "own_view"):
        for name in ("growth-map.md", "capabilities.md"):
            try:
                g = growth.read(_growth_root(), name)["text"]
            except (FileNotFoundError, ValueError):
                continue
            add("G", _window(g, probe, 1800), doc_path=name, title=name.removesuffix(".md"))
    return {"task": task, "book_id": book_id, "doc_path": doc_path, "title": title, "quote": quote,
            "question": question, "sources": src}


WRAPUP_RECORDS = 30


def _gather_wrapup(con, book_id: int | None, doc_path: str | None) -> dict:
    """读完总结: the learner's records on this text, each as the passage they marked [S n] and what they wrote [M n]."""
    from . import annotations
    if book_id is not None:
        b = con.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()
        if not b:
            raise AssistantError("没有这本书")
        title = b["title"]
    else:
        _doc_text(doc_path)
        title = doc_path.rsplit("/", 1)[-1].removesuffix(".md")
    items = [a for a in annotations.for_source(con, book_id=book_id, doc_path=doc_path) if not a.get("deleted_at")]
    if not items:
        raise AssistantError("这里还没有阅读记录：先划线、写批注或想法，再来总结")
    # the ones with the learner's own words first, then the rest in reading order, up to WRAPUP_RECORDS
    items.sort(key=lambda a: (not (a.get("note") or {}).get("body"), a.get("page") or 0, a["id"]))
    items = sorted(items[:WRAPUP_RECORDS], key=lambda a: (a.get("page") or 0, a["id"]))
    src: list[dict] = []
    quotes: set[str] = set()   # a later 想法 on a passage already marked: the passage once
    for n, a in enumerate(items, 1):
        meta = {"annotation_id": a["id"], "book_id": book_id, "doc_path": doc_path, "title": title, "page": a.get("page")}
        q = (a.get("quote") or "").strip()
        if q and q not in quotes:
            quotes.add(q)
            src.append({"id": f"S{n}", "text": a["quote"][:600], **meta})
        body = (a.get("note") or {}).get("body") or ""
        kind = {"question": "（疑问）", "favorite": "（收藏）"}.get(a["kind"], "")
        if body.strip() or kind:
            src.append({"id": f"M{n}", "text": (kind + body)[:600], **meta})
    # what the summary is made of: any change to it (a record, a note edited or deleted on 我的想法) is a new version
    stamp = hashlib.sha1(json.dumps([[s["id"], s["text"]] for s in src], ensure_ascii=False).encode()).hexdigest()[:16]
    return {"task": "wrapup", "book_id": book_id, "doc_path": doc_path, "title": title, "quote": "",
            "question": "", "version": f"{len(items)}/{stamp}", "sources": src}


NOTE_CHECK_NOTES = 12
NOTE_CHECK_PASSAGES = 8


def _gather_note_check(con, book_id: int | None) -> dict:
    """对照原文看我的笔记: what the learner wrote on their reading reviews of this source [M n], and the passages of
    the source closest to those notes [S n] (full-text search; the first passages when nothing matches)."""
    b = con.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone() if book_id is not None else None
    if not b:
        raise AssistantError("要先有这篇的原文，才能对照")
    title = b["title"]
    live = ("FROM notes n JOIN reading_reviews r ON r.id=n.review_id WHERE r.book_id=? AND r.deleted_at IS NULL "
            "AND n.deleted_at IS NULL AND trim(n.body) <> ''")
    total = con.execute(f"SELECT count(*) {live}", (book_id,)).fetchone()[0]
    if not total:
        raise AssistantError("这篇还没有你的笔记或思考：先用自己的话写几句，再来对照原文")
    # the newest notes, shown oldest first: a note added later is always part of the next comparison
    mine = rows(con.execute(f"SELECT n.id, n.kind, n.body {live} ORDER BY n.id DESC LIMIT ?", (book_id, NOTE_CHECK_NOTES)))[::-1]
    per_note = [ingest.search(con, book_id, n["body"][:300], k=2) for n in mine]
    # every note's closest passage first, then the second closest: early notes don't use up all the room
    hits = [h[rank] for rank in range(2) for h in per_note if len(h) > rank]
    if not hits:
        hits = rows(con.execute("SELECT id, page, chapter_id, text FROM chunks WHERE book_id=? ORDER BY page, ord LIMIT ?",
                                (book_id, NOTE_CHECK_PASSAGES)))
    src: list[dict] = []
    seen: set[int] = set()
    for h in hits:
        if h["id"] in seen or len(seen) >= NOTE_CHECK_PASSAGES or "（只记了标题，没有保存原文）" in h["text"]:
            continue
        seen.add(h["id"])
        # the whole passage: the part that matched a note may be at its end
        src.append({"id": f"S{len(seen)}", "text": h["text"], "book_id": book_id, "title": title, "page": h["page"]})
    if not src:
        raise AssistantError("这篇只记了标题，没有保存原文，没法对照")
    for i, n in enumerate(mine, 1):
        # no book_id here: these are the learner's own words, not a place in the source to open
        src.append({"id": f"M{i}", "text": ("（我的思考）" if n["kind"] == "reflection" else "（我的笔记）") + n["body"][:600],
                    "note_id": n["id"], "title": title})
    # what the comparison is made of: a note written, edited or deleted makes it a new version
    stamp = hashlib.sha1(json.dumps([[x["id"], x["text"]] for x in src], ensure_ascii=False).encode()).hexdigest()[:16]
    return {"task": "note_check", "book_id": book_id, "doc_path": None, "title": title, "quote": "", "question": "",
            "version": f"{total}/{stamp}", "sources": src,
            "partial": f"Only the latest {len(mine)} of the learner's {total} notes are included: say so in \"gaps\"."
            if total > len(mine) else ""}


def prompt(g: dict) -> tuple[str, str]:
    label, how = TASKS[g["task"]]
    system = SYSTEM.format(task=f"{label}. {how}", actions=', "actions": [{"text": "...", "when": "...", "cites": ["M1"]}]'
                           if g["task"] == "wrapup" else growth_assess.SHAPE if g["task"] == "assess" else "")
    blocks = []
    for s in g["sources"]:
        where = " | ".join(x for x in (f"《{s['title']}》" if s.get("title") else "", s.get("chapter") or "",
                                       f"p.{s['page']}" if s.get("page") else "", "（选中的原文所在处）" if s.get("selected") else "") if x)
        blocks.append(f"[{s['id']}] {where}\n{s['text']}")
    user = (f"Selected passage: {g['quote']}\n\n" if g["quote"] else "") + \
           (f"Learner's question: {g['question']}\n\n" if g["question"] else "") + \
           (g["partial"] + "\n\n" if g.get("partial") else "") + \
           "Sources:\n\n" + "\n\n".join(blocks)
    return system, user


def estimate(llm: LLM, g: dict) -> tuple[str | None, float]:
    system, user = prompt(g)
    model = llm.model_for(PURPOSE) if hasattr(llm, "model_for") else None
    # Chinese runs close to one token per character; counting characters errs on the high side
    return model, round(_cost(model, len(system) + len(user), OUT_TOKENS), 4)


# ---- budget ------------------------------------------------------------------------------------------------

def _day_start_utc(tz_offset_min: int | None, now: datetime | None = None) -> str:
    """Midnight of the learner's day (getTimezoneOffset minutes from the browser), as the UTC text llm_usage uses."""
    now = now or datetime.now(timezone.utc)
    off = timedelta(minutes=-(tz_offset_min or 0))
    local = now + off
    start = local.replace(hour=0, minute=0, second=0, microsecond=0) - off
    return start.strftime("%Y-%m-%d %H:%M:%S")


def spent_today(con, tz_offset_min: int | None = None) -> float:
    total = 0.0
    for r in con.execute("SELECT model, prompt_tokens, completion_tokens FROM llm_usage WHERE purpose IN (?,?) AND created_at >= ?",
                         (PURPOSE, PURPOSE_LISTENED, _day_start_utc(tz_offset_min))):
        total += _cost(r["model"], r["prompt_tokens"] or 0, r["completion_tokens"] or 0)
    # runs not finished yet count at their estimate, so quick clicks can't pass the cap together
    cur = dict(_current)   # one read: the run thread may clear it meanwhile
    for r in con.execute("SELECT id, citations, created_at FROM ai_outputs WHERE status='running' AND deleted_at IS NULL "
                         "AND created_at >= ?", (_day_start_utc(tz_offset_min),)):
        if _stale(r["id"], r["created_at"]):
            continue
        try:
            est = float(json.loads(r["citations"] or "{}").get("est") or 0)
        except (ValueError, AttributeError):
            continue
        if cur.get("id") == r["id"]:   # its usage may be logged already: count what is left of the estimate
            used = sum(_cost(u["model"], u["prompt_tokens"] or 0, u["completion_tokens"] or 0) for u in con.execute(
                "SELECT model, prompt_tokens, completion_tokens FROM llm_usage WHERE id > ? AND purpose=?",
                (cur["before"], PURPOSE)))
            est = max(0.0, est - used)
        total += est
    return round(total, 4)


def _ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _stale(out_id: int, created_at: str) -> str | None:
    """Why a 'running' row is no longer being worked on, or None. The run talking to the model is never stale:
    it is still billed, and the model call's own timeout ends it."""
    if _current.get("id") == out_id:
        return None
    if out_id not in _live and created_at < _ago(STALE_MIN):
        return "生成中断了（服务器重启），请重试"
    if created_at < _ago(HARD_MIN):
        return "排队太久没有开始，已取消，请重试"
    return None


def check_budget(con, llm: LLM, purpose: str, chars: int, out_tokens: int, tz_offset_min: int | None = None) -> None:
    """For a single call outside start(): raises BudgetExceeded when it would pass today's cap."""
    model = llm.model_for(purpose) if hasattr(llm, "model_for") else None
    est, spent = _cost(model, chars, out_tokens), spent_today(con, tz_offset_min)
    if spent + est > CAP_USD:
        raise BudgetExceeded(spent, est, CAP_USD)


def budget(con, tz_offset_min: int | None = None) -> dict:
    return {"cap": CAP_USD, "spent": spent_today(con, tz_offset_min)}


# ---- runs --------------------------------------------------------------------------------------------------

def _check(points, by_id: dict[str, dict]) -> list[dict]:
    out = []
    for p in points or []:
        if not isinstance(p, dict) or not str(p.get("text", "")).strip():
            continue
        typ = p.get("type") if p.get("type") in POINT_TYPES else "inference"
        cites = [c for c in (p.get("cites") or []) if isinstance(c, str) and c in by_id]
        quote = str(p.get("quote") or "")
        found = [c for c in cites if quote and relations.quote_in(quote, by_id[c]["text"])]
        ok = bool(found)
        if typ in NEEDS_QUOTE and ok and not any(c[0] in "SB" for c in found):
            typ = "inference"   # the quote is the learner's own note or growth file, not what a book says
        if typ in NEEDS_QUOTE and not ok:
            out.append({"text": _plain(p["text"], by_id, set(cites)), "type": typ, "cites": [], "quote": "", "verified": False})
        else:
            out.append({"text": _plain(p["text"], by_id, set(cites)), "type": typ, "cites": cites, "quote": quote if ok else "",
                        "verified": ok or typ not in NEEDS_QUOTE})
    return out


_ID = r"(?<![A-Za-z0-9])[SBMG]\d{1,3}(?![A-Za-z0-9])"
_IDS_PAREN = re.compile(rf"\s*[（(\[]\s*{_ID}(?:\s*[、,，和与/]\s*{_ID})*\s*[)）\]]")
_IDS_BARE = re.compile(rf"{_ID}(?:\s*[、,，和与/]\s*{_ID})*")
_ID_WORD = {"S": "原文", "B": "书库里的书", "M": "你的记录", "G": "你的成长笔记"}


def _plain(text, ids, cited=None) -> str:
    """The model sometimes names sources by id in its prose; the ids belong in cites (the reader sees chips there).
    "(S7)" goes when S7 is one of this run's sources (ids); a bare "M3" in a sentence becomes what it is ("你的记录")
    only when the point cites it (cited; for the summary and gaps, any source of the run): "M2 增速" or "G20" in a
    book about economics are words, not sources."""
    cited = ids if cited is None else cited
    def all_in(m, pool):
        return all(i in pool for i in re.findall(_ID, m.group(0)))
    t = _IDS_PAREN.sub(lambda m: "" if all_in(m, ids) else m.group(0), str(text or ""))
    return _IDS_BARE.sub(lambda m: _ID_WORD[m.group(0)[0]] if all_in(m, cited) else m.group(0), t).strip()


def _actions(actions, by_id: dict[str, dict]) -> list[dict]:
    """读完总结's next steps: kept only when they rest on the learner's records (an unsupported one is dropped)."""
    out = []
    for a in actions or []:
        if not isinstance(a, dict) or not str(a.get("text", "")).strip():
            continue
        cites = [c for c in (a.get("cites") or []) if isinstance(c, str) and c in by_id]
        if cites:
            out.append({"text": _plain(a["text"], by_id, set(cites)), "when": str(a.get("when") or "").strip()[:40], "cites": cites})
    return out[:5]


def get(con, out_id: int) -> dict:
    r = con.execute("SELECT * FROM ai_outputs WHERE id=?", (out_id,)).fetchone()
    if not r:
        raise KeyError(out_id)
    d = dict(r)
    why = _stale(out_id, d["created_at"]) if d["status"] == "running" else None
    if why:   # cut off by a restart, or queued too long: say so instead of spinning forever
        con.execute("UPDATE ai_outputs SET status='failed', body=? WHERE id=? AND status='running'", (why, out_id))
        con.commit()
        return get(con, out_id)
    body = d.pop("body") or ""
    d["result"] = None
    d["error"] = None
    if d["status"] == "failed":
        d["error"] = body or "生成失败"
    elif d["status"] in ("draft", "saved"):
        try:
            d["result"] = json.loads(body)
        except ValueError:
            d["result"] = None
    d["citations"] = json.loads(d["citations"] or "[]")
    d["anchor"] = json.loads(d["anchor"]) if d.get("anchor") else None
    d["label"] = TASKS.get(d["task"], (d["task"],))[0]
    if d["task"] == "assess":
        d["suggestion"] = growth_assess.state(con, out_id)
    return d


def listing(con, book_id: int | None = None, doc_path: str | None = None, saved_only: bool = False,
            limit: int = 50) -> list[dict]:
    sql, args = "SELECT id FROM ai_outputs WHERE deleted_at IS NULL", []
    if book_id is not None:
        sql += " AND book_id=?"; args.append(book_id)
    if doc_path is not None:
        sql += " AND doc_path=?"; args.append(doc_path)
    if saved_only:
        sql += " AND status='saved'"
    sql += " ORDER BY id DESC LIMIT ?"; args.append(limit)
    return [get(con, r[0]) for r in con.execute(sql, args)]


def _key(g: dict) -> str:
    return hashlib.sha1(json.dumps([g["task"], g["book_id"], g["doc_path"], g["quote"], g["question"], g.get("version")],
                                   ensure_ascii=False).encode()).hexdigest()


def start(con, llm: LLM, *, task: str, book_id: int | None = None, doc_path: str | None = None, quote: str = "",
          question: str = "", page: int | None = None, anchor: dict | None = None, annotation_id: int | None = None,
          confirm: bool = False, tz_offset_min: int | None = None, run_in_thread: bool = True) -> dict:
    """Checks the budget, stores a 'running' row and runs the model (in a thread: a phone that drops the
    connection still finds the result when it asks again). The same request twice today returns the first."""
    g = gather(con, task=task, book_id=book_id, doc_path=doc_path, quote=quote, question=question, page=page)
    key = _key(g)
    model, est = estimate(llm, g)
    # the sources are kept whole (they are capped already): a checked quote must be findable where it is shown
    meta = {"key": key, "est": est, "sources": g["sources"]}
    with _start_lock:   # the same-request check, the budget check and the 'running' row go in together
        same = con.execute("SELECT id FROM ai_outputs WHERE deleted_at IS NULL AND status IN ('running','draft','saved') "
                       "AND citations LIKE ? AND created_at >= ? ORDER BY id DESC LIMIT 1",
                           (f'%"key": "{key}"%', _day_start_utc(tz_offset_min))).fetchone()
        if same:
            prev = get(con, same["id"])   # a run cut off by a restart turns 'failed' here and is run again
            if prev["status"] != "failed":
                return {**prev, "reused": True}
        spent = spent_today(con, tz_offset_min)
        if spent + est > CAP_USD and not confirm:
            raise BudgetExceeded(spent, est, CAP_USD)
        out_id = _insert(con, task, book_id, doc_path, annotation_id, anchor, g, meta, model)
    if run_in_thread:
        threading.Thread(target=_run, args=(con, llm, out_id, g), name=f"assistant-{out_id}", daemon=True).start()
    else:
        _run(con, llm, out_id, g)
    return get(con, out_id)


_start_lock = threading.Lock()
_current: dict = {}              # the run holding _run_lock: {"id", "before": last llm_usage id when it began}
_live: set[int] = set()          # runs this process is working on (queued or in progress)


def _insert(con, task, book_id, doc_path, annotation_id, anchor, g, meta, model) -> int:
    cur = con.execute(
        "INSERT INTO ai_outputs(task, book_id, doc_path, annotation_id, anchor, quote, question, body, citations, model, status) "
        "VALUES (?,?,?,?,?,?,?,?,?,?, 'running')",
        (task, book_id, doc_path, annotation_id, json.dumps(anchor, ensure_ascii=False) if anchor else None,
         g["quote"] or None, g["question"] or None, "", json.dumps(meta, ensure_ascii=False), model))
    con.commit()
    _live.add(cur.lastrowid)
    return cur.lastrowid


_run_lock = threading.Lock()   # one run at a time, so that a run's cost is exactly the usage rows it added


def _run(con, llm: LLM, out_id: int, g: dict) -> None:
    try:
        with _run_lock:
            now = get(con, out_id)
            if now["status"] != "running" or now["deleted_at"]:   # given up on or deleted while it waited: don't pay
                if now["status"] == "running":
                    con.execute("UPDATE ai_outputs SET status='failed', body='已删除' WHERE id=?", (out_id,))
                    con.commit()
                return
            _run_locked(con, llm, out_id, g)
    finally:
        _live.discard(out_id)
        if _current.get("id") == out_id:
            _current.clear()


def _run_locked(con, llm: LLM, out_id: int, g: dict) -> None:
    before = con.execute("SELECT coalesce(max(id), 0) FROM llm_usage").fetchone()[0]
    _current.update(id=out_id, before=before)
    try:
        system, user = prompt(g)
        data = complete_json(llm, system, user, PURPOSE, book_id=g["book_id"])
        by_id = {s["id"]: s for s in g["sources"]}
        points = _check(data.get("points"), by_id)
        result = {"summary": _plain(data.get("summary"), by_id), "points": points,
                  "gaps": _plain(data.get("gaps"), by_id),
                  **({"actions": _actions(data.get("actions"), by_id)} if g["task"] == "wrapup" else {}),
                  "stats": {"points": len(points), "verified": sum(1 for p in points if p["verified"] and p["cites"])}}
        if g["task"] == "assess":   # the level is only proposed: it waits in ai_suggestions for the learner's answer
            result["proposal"] = growth_assess.proposal(data.get("proposal"), g)
            if result["proposal"]:
                result["proposal"]["reason"] = _plain(result["proposal"]["reason"], by_id)
                result["proposal"]["suggestion_id"] = growth_assess.record(con, out_id, result["proposal"])
        status, body = "draft", json.dumps(result, ensure_ascii=False)
    except Exception as e:
        log.warning("assistant run %s failed", out_id, exc_info=True)
        status, body = "failed", f"生成失败：{str(e)[:200]}"
    cost, priced = 0.0, True
    for r in con.execute("SELECT model, prompt_tokens, completion_tokens FROM llm_usage WHERE id > ? AND purpose=?",
                         (before, PURPOSE)):
        cost += _cost(r["model"], r["prompt_tokens"] or 0, r["completion_tokens"] or 0)
        priced = priced and cost_usd(r["model"], 0, 0) is not None
    # an unpriced model is capped at the fallback rate, but its card shows no made-up cost
    con.execute("UPDATE ai_outputs SET status=?, body=?, cost_usd=? WHERE id=? AND status='running'",
                (status, body, round(cost, 5) if priced else None, out_id))
    con.commit()
    _current.clear()   # only now: until the row leaves 'running', spent_today counts it through _current


def set_saved(con, out_id: int, saved: bool) -> dict:
    r = get(con, out_id)
    if r["status"] not in ("draft", "saved"):
        raise AssistantError("还没有生成完成，不能保存")
    con.execute("UPDATE ai_outputs SET status=?, saved_at=CASE WHEN ? THEN datetime('now') END WHERE id=?",
                ("saved" if saved else "draft", saved, out_id))
    con.commit()
    return get(con, out_id)


def delete(con, out_id: int) -> dict:
    get(con, out_id)
    con.execute("UPDATE ai_outputs SET deleted_at=datetime('now') WHERE id=?", (out_id,))
    con.commit()
    return get(con, out_id)
