"""全站搜索: one box over everything in the app. Two questions, asked separately so the first can be instant:

- names(): books, articles, episodes, concepts by their names, and the learner's own notes and marked passages;
- text(): the places inside subtitles, books and articles where the words are said.

Reads only; no model, no embeddings, no cost."""
from __future__ import annotations

import re

from . import annotations, notes
from .db import rows
from .ingest import fts_query
from .media import to_simplified

MAX_TERMS = 6
PER_SOURCE = 2        # passages from one book or episode, so a single long book cannot fill the list


def _terms(q: str) -> list[str]:
    return list(dict.fromkeys(t for t in q.lower().split() if t))[:MAX_TERMS]


def _variants(q: str) -> list[str]:
    """The query as typed, and in simplified Chinese when that differs (subtitles are stored simplified)."""
    q = " ".join((q or "").split())[:100]
    return list(dict.fromkeys(v for v in (q, to_simplified(q)) if v))


def _rank(name: str, variants: list[str]) -> int:
    """0 the name itself, 1 starts with it, 2 has it in one piece, 3 has all the words somewhere."""
    low = name.lower()
    best = 3
    for v in variants:
        v = v.lower()
        best = min(best, 0 if low == v else 1 if low.lstrip("《").startswith(v) else 2 if v in low else 3)
    return best


def _where(columns: list[str], variants: list[str]) -> tuple[str, list[str]]:
    """Every word in one of the columns, for any spelling of the query."""
    either, args = [], []
    for v in variants:
        every = []
        for t in _terms(v):
            every.append("(" + " OR ".join(f"lower(coalesce({c},'')) LIKE ? ESCAPE '\\'" for c in columns) + ")")
            args += [notes._like(t)] * len(columns)
        either.append("(" + " AND ".join(every) + ")")
    return "(" + " OR ".join(either) + ")", args


def _best(found: list[dict], variants: list[str], limit: int, key: str = "title") -> dict:
    found.sort(key=lambda r: _rank(r[key], variants))      # stable: the query's own order breaks ties
    return {"items": found[:limit], "total": len(found), "q": variants[-1]}      # q: simplified, for the list's own box


def names(con, q: str, limit: int = 6) -> dict:
    variants = _variants(q)
    empty = {"items": [], "total": 0}
    out = {k: dict(empty) for k in ("books", "articles", "episodes", "concepts", "notes", "records")}
    if not variants:
        return out
    where, args = _where(["b.title", "b.author"], variants)
    found = rows(con.execute(
        "SELECT b.id, b.title, b.author, b.source_type FROM books b LEFT JOIN article_meta m ON m.book_id=b.id "
        f"WHERE coalesce(b.source_type,'book') NOT IN ('podcast','video') AND m.deleted_at IS NULL AND {where} "
        "ORDER BY b.id DESC", args))
    out["books"] = _best([r for r in found if r["source_type"] != "article"], variants, limit)
    out["articles"] = _best([r for r in found if r["source_type"] == "article"], variants, limit)
    where, args = _where(["title", "series"], variants)
    out["episodes"] = _best(rows(con.execute(
        "SELECT id, title, series, source_type, published_at, duration_sec FROM books "
        f"WHERE source_type IN ('podcast','video') AND {where} ORDER BY published_at DESC, id DESC", args)), variants, limit)
    where, args = _where(["c.name"], variants)
    out["concepts"] = _best(rows(con.execute(
        "SELECT c.id, c.name, c.summary, b.title AS book_title FROM concepts c JOIN books b ON b.id=c.book_id "
        f"LEFT JOIN article_meta m ON m.book_id=b.id WHERE m.deleted_at IS NULL AND {where} ORDER BY c.importance DESC, c.id", args)), variants, limit, "name")
    # own words: what was marked while reading, then what was written down elsewhere
    marks, own = {}, {}
    spelling = {"records": (-1, ""), "notes": (-1, "")}      # the lists search one spelling: link with the one that finds most
    for v in variants:
        a, n = annotations.search(con, v, limit=200), notes.search(con, v, limit=200)
        marks |= {r["id"]: r for r in a}
        own |= {r["id"]: r for r in n}
        spelling = {"records": max(spelling["records"], (len(a), v), key=lambda x: x[0]),
                    "notes": max(spelling["notes"], (len(n), v), key=lambda x: x[0])}
    for a in marks.values():
        own.pop(a["note_id"], None)          # the note of a marked passage is that record, not a second result
    out["records"] = {"q": spelling["records"][1], "total": len(marks), "items": [
        {k: a[k] for k in ("id", "book_id", "doc_path", "source_title", "kind", "quote", "page")}
        | {"text": (a["note"] or {}).get("body")} for a in list(marks.values())[:limit]]}
    out["notes"] = {"q": spelling["notes"][1], "total": len(own), "items": [
        {k: n[k] for k in ("id", "book_id", "source_type", "book_title", "source_title", "t_start", "body", "quote")}
        for n in list(own.values())[:limit]]}
    return out


def _snippet(text: str, terms: list[str], before: int = 30, size: int = 110) -> tuple[str, str]:
    """The words with some text around them, and the piece of the original that matched (the reader looks for it)."""
    text = re.sub(r"\s+", " ", text)
    low = text.lower()
    at, hit = min(((low.find(t), t) for t in terms if t in low), default=(0, ""))
    start = max(0, at - before)
    return (("…" if start else "") + text[start:start + size].strip() + ("…" if start + size < len(text) else ""),
            text[at:at + len(hit)])


_EDGE = "\"'“”‘’「」『』《》〈〉()（）[]【】{}?？!！.。,，;；:：、…"     # around a term, not part of it

_FROM = ("JOIN books b ON b.id=c.book_id LEFT JOIN article_meta m ON m.book_id=b.id WHERE m.deleted_at IS NULL")


def _index_query(con, words: list[str]) -> str | None:
    """A full-text query for these words, or None when one of them is too short for the index. The index holds 3-letter
    pieces, and most Chinese names and terms have two characters: those are looked up by the pieces they start."""
    parts = []
    for w in words:
        if len(w) >= 3:
            parts.append(fts_query(w, limit=24, op="AND"))
        elif len(w) == 2:
            con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.passage_pieces USING fts5vocab('main','chunks_fts','row')")
            pieces = [r[0].replace('"', '""') for r in con.execute(
                "SELECT term FROM temp.passage_pieces WHERE term>=? AND term<?", (w, w + "\U0010ffff"))]
            if not pieces:
                return None
            parts.append(" OR ".join(f'"{p}"' for p in pieces))
        else:
            return None
    return " AND ".join(f"({p})" for p in parts) if parts else None


def _passages(con, variant: str):
    """Where the words are, best first: by relevance, or the newest book first when a word has two characters (they are
    in too many passages for relevance to say much)."""
    cols = "SELECT c.id, c.book_id, c.page, c.t_start, b.title, b.source_type, b.format"
    terms = _terms(variant)
    words = re.findall(r"\w+", variant.lower())
    match = _index_query(con, words)
    if match:
        order = "bm25(chunks_fts)" if all(len(w) >= 3 for w in words) else "c.book_id DESC, c.id"
        # the index knows no punctuation: "100%" is looked up as "100" and "self-driving" as two words, so what was
        # typed is checked in the text (quotes and a question mark around it are not part of it)
        exact = [e for e in (t.strip(_EDGE) for t in terms) if e and not re.fullmatch(r"\w+", e)]
        sql = f"{cols} FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid {_FROM} AND chunks_fts MATCH ?"
        found = con.execute(f"{sql}{' AND instr(lower(c.text), ?)' * len(exact)} ORDER BY {order}",
                            (match, *exact)).fetchall()
        if not found and exact and order.startswith("bm25"):
            # written another way in the text (an en dash, a line break, a capital É): the words alone, as before
            found = con.execute(f"{sql} ORDER BY {order}", (match,)).fetchall()
        if found or order.startswith("bm25"):
            return found
    # read every passage: a word of one character, or two that only ever end a passage (no piece starts with them).
    # lower() is most of the cost of this scan, and Chinese has no case
    test = " AND ".join("instr(c.text, ?)" if t.lower() == t.upper() else "instr(lower(c.text), ?)" for t in terms)
    return con.execute(f"{cols} FROM chunks c {_FROM} AND {test} ORDER BY c.book_id DESC, c.id", terms)


def text(con, q: str, limit: int = 8) -> dict:
    """{moments: in subtitles, with the second; passages: in books and articles, with the page}."""
    out: dict = {"moments": [], "passages": []}
    variants = _variants(q)
    if not variants or len(variants[0].replace(" ", "")) < 2:
        return out
    terms = [e for v in variants for e in (t.strip(_EDGE) for t in _terms(v)) if e]     # "关税20%？" shows 关税20%
    seen: set[tuple[int, int]] = set()           # one hit per page: another on it would open the same place
    per: dict[int, int] = {}
    for v in variants:
        for r in _passages(con, v):
            spoken = r["source_type"] in ("podcast", "video")
            group = out["moments" if spoken else "passages"]
            if (r["book_id"], r["page"]) in seen or len(group) >= limit or per.get(r["book_id"], 0) >= PER_SOURCE or (spoken and r["t_start"] is None):
                continue
            seen.add((r["book_id"], r["page"]))
            per[r["book_id"]] = per.get(r["book_id"], 0) + 1
            snippet, hit = _snippet(con.execute("SELECT text FROM chunks WHERE id=?", (r["id"],)).fetchone()[0], terms)
            group.append({"book_id": r["book_id"], "title": r["title"], "source_type": r["source_type"], "snippet": snippet}
                         | ({"t_start": r["t_start"]} if spoken else {"page": r["page"], "hit": hit, "format": r["format"]}))
            if all(len(g) >= limit for g in out.values()):
                return out
    return out
