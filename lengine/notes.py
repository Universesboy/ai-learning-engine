"""边听边记: the learner's own thoughts, written or spoken while listening, reading or reviewing.

Rules (the database enforces the first two with triggers, see db._m8_notes_and_uploads):
- the words are kept exactly as written; every create / edit / delete / restore appends to note_versions,
  which can never be changed or deleted, so v1 is always the original thought;
- a note is only ever soft deleted (deleted_at) and can be restored;
- a note on an episode remembers the second it was written at and the subtitle line playing then (quote),
  so it links back into the audio; the title is copied into source_title so the note still makes sense if
  the episode or book is deleted later;
- no AI writes here. Anything an AI proposes about notes lives elsewhere and needs the learner's OK.
"""
from __future__ import annotations

import json
import re
import sqlite3

from .db import rows

STANCES = ("agree", "disagree", "question", "idea", "action")
STANCE_LABEL = {"agree": "认同", "disagree": "不认同", "question": "疑问", "idea": "联想", "action": "要去做"}
ORIGINS = ("typed", "voice", "dictation")
MAX_BODY = 20_000
MAX_TAGS = 12


class NoteError(ValueError):
    pass


def _clean_tags(tags) -> list[str]:
    out: list[str] = []
    for t in tags or []:
        t = re.sub(r"\s+", " ", str(t)).strip().lstrip("#")[:30]
        if t and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


def _check(body: str | None, stance: str | None, origin: str | None = None) -> None:
    if body is not None and not body.strip():
        raise NoteError("想法不能是空的")
    if body is not None and len(body) > MAX_BODY:
        raise NoteError(f"一条想法最多 {MAX_BODY} 字")
    if stance is not None and stance not in STANCES:
        raise NoteError(f"标记只能是 {STANCES}")
    if origin is not None and origin not in ORIGINS:
        raise NoteError(f"来源只能是 {ORIGINS}")


def quote_at(con, book_id: int, t: float) -> str | None:
    """The subtitle line playing at second t (the last one that started at or before it)."""
    r = con.execute("SELECT text_s FROM media_cues WHERE book_id=? AND t_start<=? ORDER BY t_start DESC LIMIT 1",
                    (book_id, t + 0.3)).fetchone()
    return r["text_s"] if r else None


def _version(con, note: dict, action: str, reason: str | None = None) -> None:
    con.execute("INSERT INTO note_versions(note_id, version, action, body, stance, tags, reason) VALUES (?,?,?,?,?,?,?)",
                (note["id"], note["version"], action, note["body"], note["stance"], note["tags"], reason))


def _row(con, note_id: int) -> dict:
    r = con.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
    if not r:
        raise KeyError(note_id)
    return dict(r)


def _view(n: dict) -> dict:
    n = dict(n)
    n["tags"] = json.loads(n.get("tags") or "[]")
    return n


def create(con: sqlite3.Connection, body: str, *, book_id: int | None = None, concept_id: int | None = None,
           t_start: float | None = None, quote: str | None = None, stance: str | None = None, tags=None,
           origin: str = "typed", voice_key: str | None = None) -> dict:
    _check(body, stance, origin)
    title = None
    if book_id is not None:
        b = con.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()
        if not b:
            raise NoteError("没有这一集或这本书")
        title = b["title"]
    if concept_id is not None:
        c = con.execute("SELECT name, book_id FROM concepts WHERE id=?", (concept_id,)).fetchone()
        if not c:
            raise NoteError("没有这个知识点")
        book_id = book_id or c["book_id"]
        title = title or c["name"]
    if t_start is not None:
        t_start = max(0.0, float(t_start))
        if quote is None and book_id is not None:
            quote = quote_at(con, book_id, t_start)
    cur = con.execute(
        "INSERT INTO notes(book_id, concept_id, source_title, t_start, quote, body, stance, tags, origin, voice_key) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (book_id, concept_id, title, t_start, (quote or None) and quote[:500], body, stance,
         json.dumps(_clean_tags(tags), ensure_ascii=False), origin, voice_key))
    note = _row(con, cur.lastrowid)
    _version(con, note, "create")
    con.commit()
    return _view(note)


def update(con, note_id: int, *, body: str | None = None, stance: str | None = "__keep__", tags=None,
           reason: str | None = None) -> dict:
    old = _row(con, note_id)
    if old["deleted_at"]:
        raise NoteError("这条想法已删除，先恢复再修改")
    _check(body, None if stance == "__keep__" else stance)
    new = {"body": body if body is not None else old["body"],
           "stance": old["stance"] if stance == "__keep__" else stance,
           "tags": json.dumps(_clean_tags(tags), ensure_ascii=False) if tags is not None else old["tags"]}
    if all(new[k] == old[k] for k in new):
        return _view(old)
    con.execute("UPDATE notes SET body=?, stance=?, tags=?, version=version+1, updated_at=datetime('now') WHERE id=?",
                (new["body"], new["stance"], new["tags"], note_id))
    note = _row(con, note_id)
    _version(con, note, "edit", (reason or "").strip()[:300] or None)
    con.commit()
    return _view(note)


def set_deleted(con, note_id: int, deleted: bool, commit: bool = True) -> dict:
    old = _row(con, note_id)
    if bool(old["deleted_at"]) == deleted:
        return _view(old)
    con.execute("UPDATE notes SET deleted_at=CASE WHEN ? THEN datetime('now') END, version=version+1, "
                "updated_at=datetime('now') WHERE id=?", (1 if deleted else 0, note_id))
    note = _row(con, note_id)
    _version(con, note, "delete" if deleted else "restore")
    if commit:
        con.commit()
    return _view(note)


def get(con, note_id: int) -> dict:
    n = _view(_row(con, note_id))
    n["versions"] = rows(con.execute("SELECT version, action, body, stance, tags, reason, created_at FROM note_versions "
                                     "WHERE note_id=? ORDER BY version", (note_id,)))
    for v in n["versions"]:
        v["tags"] = json.loads(v["tags"] or "[]")
    return n


def _like(s: str) -> str:
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search(con, q: str = "", book_id: int | None = None, stance: str | None = None, deleted: bool = False,
           limit: int = 500) -> list[dict]:
    """Newest first. q matches the words, the quoted subtitle, the title and tags (Chinese substring, any case)."""
    where, args = ["(n.deleted_at IS NOT NULL) = ?"], [1 if deleted else 0]
    if book_id is not None:
        where.append("n.book_id=?")
        args.append(book_id)
    if stance:
        where.append("n.stance=?")
        args.append(stance)
    for term in [t for t in re.split(r"\s+", q.strip()) if t][:6]:
        where.append("(lower(n.body) LIKE ? ESCAPE '\\' OR lower(coalesce(n.quote,'')) LIKE ? ESCAPE '\\' "
                     "OR lower(coalesce(n.source_title,'')) LIKE ? ESCAPE '\\' OR lower(n.tags) LIKE ? ESCAPE '\\')")
        args += [_like(term.lower())] * 4
    sql = ("SELECT n.*, b.source_type, b.title AS book_title FROM notes n LEFT JOIN books b ON b.id=n.book_id "
           f"WHERE {' AND '.join(where)} ORDER BY n.created_at DESC, n.id DESC LIMIT ?")
    return [_view(r) for r in rows(con.execute(sql, [*args, limit]))]


def for_book(con, book_id: int) -> list[dict]:
    """An episode's notes in listening order (those without a time last)."""
    return [_view(r) for r in rows(con.execute(
        "SELECT * FROM notes WHERE book_id=? AND deleted_at IS NULL ORDER BY t_start IS NULL, t_start, id", (book_id,)))]


def _fmt(sec) -> str:
    s = int(sec or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def to_markdown(items: list[dict]) -> str:
    """Grouped by episode/book, in the order given; the learner's words verbatim."""
    out = ["# 我的想法", ""]
    groups: dict[str, list[dict]] = {}
    for n in items:
        groups.setdefault(n.get("book_title") or n.get("source_title") or "随手记", []).append(n)
    for title, ns in groups.items():
        out += [f"## {title}", ""]
        for n in sorted(ns, key=lambda n: (n.get("t_start") is None, n.get("t_start") or 0, n["id"])):
            head = []
            if n.get("t_start") is not None:
                head.append(f"[{_fmt(n['t_start'])}]")
            if n.get("stance"):
                head.append(f"【{STANCE_LABEL.get(n['stance'], n['stance'])}】")
            head.append(f"{(n.get('created_at') or '')[:16]}")
            out.append(f"- {' '.join(head)}")
            if n.get("quote"):
                out.append(f"  > {n['quote']}")
            out += ["  " + line for line in n["body"].splitlines()]
            if n.get("tags"):
                out.append("  " + " ".join(f"#{t}" for t in n["tags"]))
            out.append("")
    return "\n".join(out).rstrip() + "\n"
