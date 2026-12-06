"""划线与阅读记录: highlights, comments (批注), thoughts (想法), favourites (收藏) and questions (疑问) on a book
or a 个人成长 document.

What the learner selected (quote) and wrote (a note, versioned by notes.py) are never rewritten by anything
here: edits make a new note version, deletes are soft. A save carries a client_id made on the device, so a
save sent twice (a retry after a dropped connection, two tabs) stores one record.
"""
from __future__ import annotations

import json
import re
import sqlite3

from . import notes
from .db import rows

KINDS = ("highlight", "comment", "thought", "favorite", "question")
KIND_LABEL = {"highlight": "划线", "comment": "批注", "thought": "想法", "favorite": "收藏", "question": "疑问"}
COLORS = ("yellow", "green", "blue", "pink", "purple")   # the five colours; what each means is the learner's own
MAX_ANCHOR = 6000
MAX_QUOTE = 4000


class AnnotationError(ValueError):
    """Shown to the learner as is."""


class AnnotationConflict(AnnotationError):
    """Changed on another device since this one last saw it."""


def _tags(tags) -> list[str]:
    return notes._clean_tags(tags)


def _source(con, book_id: int | None, doc_path: str | None) -> str:
    if (book_id is None) == (doc_path is None):
        raise AnnotationError("要指明是哪本书或哪篇文档")
    if book_id is not None:
        b = con.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()
        if not b:
            raise AnnotationError("没有这本书")
        return b["title"]
    if not re.fullmatch(r"[^\x00]{1,300}\.md", doc_path or "") or doc_path.startswith("/") or ".." in doc_path.split("/"):
        raise AnnotationError("文档路径不对")
    return doc_path.rsplit("/", 1)[-1][:-3]


def _view(con, a: dict) -> dict:
    a = dict(a)
    a["anchor"] = json.loads(a["anchor"] or "{}")
    a["tags"] = json.loads(a["tags"] or "[]")
    a["note"] = None
    if a.get("note_id"):
        n = con.execute("SELECT id, body, version, updated_at, deleted_at FROM notes WHERE id=?", (a["note_id"],)).fetchone()
        a["note"] = dict(n) if n and not n["deleted_at"] else None
    return a


def _row(con, ann_id: int) -> dict:
    r = con.execute("SELECT * FROM annotations WHERE id=?", (ann_id,)).fetchone()
    if not r:
        raise KeyError(ann_id)
    return dict(r)


def get(con, ann_id: int) -> dict:
    return _view(con, _row(con, ann_id))


def create(con: sqlite3.Connection, *, kind: str, anchor: dict, quote: str, book_id: int | None = None,
           doc_path: str | None = None, color: str | None = None, text: str | None = None, tags=None,
           page: int | None = None, chapter_id: int | None = None, client_id: str | None = None) -> dict:
    """A new record. With a client_id that was already saved, the saved record is returned unchanged."""
    if client_id:
        client_id = str(client_id)[:80]
        old = con.execute("SELECT id FROM annotations WHERE client_id=?", (client_id,)).fetchone()
        if old:
            return get(con, old["id"])
    if kind not in KINDS:
        raise AnnotationError("记录类型不对")
    if color is not None and color not in COLORS:
        raise AnnotationError("颜色不对")
    if not isinstance(anchor, dict):
        raise AnnotationError("位置格式不对")
    blob = json.dumps(anchor, ensure_ascii=False)
    if len(blob) > MAX_ANCHOR:
        raise AnnotationError("位置信息太长")
    quote = quote or ""
    if len(quote) > MAX_QUOTE:
        raise AnnotationError(f"一次最多划 {MAX_QUOTE} 字")
    if kind in ("highlight", "favorite", "comment", "question") and not quote.strip():
        raise AnnotationError("先选中原文")
    if kind in ("comment", "thought") and not (text or "").strip():
        raise AnnotationError("写点什么再保存")
    title = _source(con, book_id, doc_path)
    note_id = None
    if (text or "").strip():
        note_id = notes.create(con, text, book_id=book_id, quote=quote[:500] or None, tags=tags,
                               origin="typed")["id"]
        con.execute("UPDATE notes SET source_title=? WHERE id=?", (title, note_id))
    cur = con.execute(
        "INSERT INTO annotations(client_id, book_id, doc_path, source_title, kind, color, anchor, quote, page, "
        "chapter_id, note_id, tags) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (client_id, book_id, doc_path, title, kind, color or ("yellow" if kind == "highlight" else None), blob, quote,
         page, chapter_id, note_id, json.dumps(_tags(tags), ensure_ascii=False)))
    con.commit()
    return get(con, cur.lastrowid)


def update(con, ann_id: int, *, color: str | None = None, kind: str | None = None, tags=None,
           text: str | None = None, resolved: bool | None = None, anchor: dict | None = None,
           status: str | None = None, base_version: int | None = None) -> dict:
    """Changes what the learner changed. base_version, when given, must be the version the device last saw:
    a change made on another device in between is not overwritten (AnnotationError, the device reloads)."""
    a = _row(con, ann_id)
    if a["deleted_at"]:
        raise AnnotationError("这条记录已删除，先恢复再修改")
    if base_version is not None and base_version != a["version"]:
        raise AnnotationConflict("这条记录在别的设备上改过了，已为你载入最新版本")
    sets, args = [], []
    if color is not None:
        if color not in COLORS:
            raise AnnotationError("颜色不对")
        sets.append("color=?"); args.append(color)
    if kind is not None:
        if kind not in KINDS:
            raise AnnotationError("记录类型不对")
        sets.append("kind=?"); args.append(kind)
    if tags is not None:
        sets.append("tags=?"); args.append(json.dumps(_tags(tags), ensure_ascii=False))
    if resolved is not None:
        sets.append("resolved_at=" + ("datetime('now')" if resolved else "NULL"))
    if anchor is not None:  # re-anchored after the text moved: the quote stays as it was selected
        blob = json.dumps(anchor, ensure_ascii=False)
        if len(blob) > MAX_ANCHOR:
            raise AnnotationError("位置信息太长")
        sets.append("anchor=?"); args.append(blob)
    if status is not None:
        if status not in ("active", "orphaned"):
            raise AnnotationError("状态不对")
        sets.append("status=?"); args.append(status)
    if text is not None:
        if a["note_id"]:
            n = con.execute("SELECT deleted_at FROM notes WHERE id=?", (a["note_id"],)).fetchone()
            if text.strip():
                if n and n["deleted_at"]:
                    notes.set_deleted(con, a["note_id"], False)
                notes.update(con, a["note_id"], body=text)
            elif n and not n["deleted_at"]:
                notes.set_deleted(con, a["note_id"], True)   # emptied: the words stay in the note's history
        elif text.strip():
            nid = notes.create(con, text, book_id=a["book_id"], quote=a["quote"][:500] or None, origin="typed")["id"]
            con.execute("UPDATE notes SET source_title=? WHERE id=?", (a["source_title"], nid))
            sets.append("note_id=?"); args.append(nid)
        sets.append("updated_at=datetime('now')")
    if sets:
        con.execute(f"UPDATE annotations SET {', '.join(sets)}, version=version+1, updated_at=datetime('now') "
                    "WHERE id=?", (*args, ann_id))
        con.commit()
    return get(con, ann_id)


def set_deleted(con, ann_id: int, deleted: bool, commit: bool = True) -> dict:
    """Soft delete or restore, together with the learner's words on it (so they leave 我的想法 too). A restore brings
    the words back only if they went with the record, not if they had been emptied before: words that go along
    share the record's deleted_at exactly; otherwise the record's has milliseconds, which a note's never has."""
    a = _row(con, ann_id)
    if bool(a["deleted_at"]) != deleted:
        n = con.execute("SELECT id, deleted_at FROM notes WHERE id=?", (a["note_id"],)).fetchone() if a["note_id"] else None
        if deleted:
            if n and not n["deleted_at"]:
                notes.set_deleted(con, n["id"], True, commit=False)   # one commit for both, below
                stamp = con.execute("SELECT deleted_at FROM notes WHERE id=?", (n["id"],)).fetchone()["deleted_at"]
            else:
                stamp = con.execute("SELECT strftime('%Y-%m-%d %H:%M:%f', 'now')").fetchone()[0]
        else:
            if n and n["deleted_at"] and n["deleted_at"] == a["deleted_at"]:
                notes.set_deleted(con, n["id"], False, commit=False)
            stamp = None
        con.execute("UPDATE annotations SET deleted_at=?, version=version+1, updated_at=datetime('now') WHERE id=?",
                    (stamp, ann_id))
        if commit:
            con.commit()
    return get(con, ann_id)


def for_source(con, book_id: int | None = None, doc_path: str | None = None) -> list[dict]:
    """Every live record of one book or document, in reading order."""
    where, arg = ("book_id=?", book_id) if book_id is not None else ("doc_path=?", doc_path)
    return [_view(con, r) for r in rows(con.execute(
        f"SELECT * FROM annotations WHERE {where} AND deleted_at IS NULL ORDER BY coalesce(page, 0), id", (arg,)))]


def search(con, q: str = "", kind: str | None = None, tag: str | None = None, book_id: int | None = None,
           color: str | None = None, open_questions: bool = False, limit: int | None = 200,
           doc_path: str | None = None) -> list[dict]:
    """The learner's records across every book, newest first. q matches the quote, the learner's words and tags.
    limit=None: all of them (exports)."""
    sql = ("SELECT a.* FROM annotations a LEFT JOIN notes n ON n.id = a.note_id AND n.deleted_at IS NULL "
           "WHERE a.deleted_at IS NULL")
    args: list = []
    if q.strip():
        like = notes._like(q.strip())
        sql += " AND (a.quote LIKE ? ESCAPE '\\' OR n.body LIKE ? ESCAPE '\\' OR a.tags LIKE ? ESCAPE '\\' OR a.source_title LIKE ? ESCAPE '\\')"
        args += [like] * 4
    if kind:
        sql += " AND a.kind=?"; args.append(kind)
    if color:
        sql += " AND a.color=?"; args.append(color)
    if book_id is not None:
        sql += " AND a.book_id=?"; args.append(book_id)
    if doc_path is not None:
        sql += " AND a.doc_path=?"; args.append(doc_path)
    if tag:
        sql += " AND EXISTS (SELECT 1 FROM json_each(a.tags) WHERE value=?)"; args.append(tag)
    if open_questions:
        sql += " AND a.kind='question' AND a.resolved_at IS NULL"
    sql += " ORDER BY a.created_at DESC, a.id DESC"
    if limit is not None:
        sql += " LIMIT ?"; args.append(max(1, min(int(limit), 1000)))
    return [_view(con, r) for r in rows(con.execute(sql, args))]


def counts(con) -> dict[int, dict]:
    """Per book: how many highlights, notes (comments + thoughts) and open questions, for the shelf."""
    out: dict[int, dict] = {}
    for r in con.execute("SELECT book_id, kind, count(*) n, sum(kind='question' AND resolved_at IS NULL) open "
                         "FROM annotations WHERE deleted_at IS NULL AND book_id IS NOT NULL GROUP BY book_id, kind"):
        c = out.setdefault(r["book_id"], {"highlights": 0, "notes": 0, "questions": 0})
        if r["kind"] in ("highlight", "favorite"):
            c["highlights"] += r["n"]
        elif r["kind"] in ("comment", "thought"):
            c["notes"] += r["n"]
        else:
            c["questions"] += r["open"] or 0
    return out


def to_markdown(items: list[dict]) -> str:
    """Records as Markdown, grouped by book, each with where it came from: never locked into this app."""
    out, last = [], None
    for a in items:
        if a["source_title"] != last:
            last = a["source_title"]
            out.append(f"\n## {last}\n")
        where = " · ".join(x for x in (f"第 {a['page']} 页" if a.get("page") else "", a["created_at"] or "") if x)
        head = f"- **{KIND_LABEL.get(a['kind'], a['kind'])}**" + (f"（{a['color']}）" if a.get("color") else "") + f" · {where}"
        out.append(head)
        if a["quote"]:
            out.append("  > " + a["quote"].replace("\n", "\n  > "))
        if a.get("note"):
            out.append("  " + a["note"]["body"].replace("\n", "\n  "))
        if a["tags"]:
            out.append("  " + " ".join(f"#{t}" for t in a["tags"]))
    return "# 明辨 · 阅读记录\n" + "\n".join(out) + "\n"
