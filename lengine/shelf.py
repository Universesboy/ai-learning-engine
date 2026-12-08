"""Bookshelf: categories for books, and collections (one "book" that keeps growing, e.g. X article reviews).

Categories are one fixed list so the library can group and filter by them (cross-checked against how
Zotero and Calibre do it: one primary place per item, tags for the rest). The model only suggests a
category from that list; the learner accepts or changes it before it is written to `books.category`.

A collection is a normal book with `kind='collection'` and a title prefix. An upload whose file name or
title starts with that prefix is imported as usual and then appended to the collection as new chapters,
so the library keeps one entry instead of one per batch.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from .db import rows
from .llm import complete_json

CATEGORIES = ["投资", "经济", "心理", "成长", "历史", "人物传记", "商业管理", "科技与AI", "哲学思维", "其他"]
CATEGORY_HINTS = {
    "投资": "股票、价值投资、市场、交易、资产配置",
    "经济": "宏观经济、货币、债务、政策、经济学原理",
    "心理": "认知偏差、行为科学、决策心理",
    "成长": "个人成长、习惯、学习方法、表达、职业",
    "历史": "历史事件、文明、国家兴衰、政治",
    "人物传记": "以一个人的生平、言行或思想为主线",
    "商业管理": "公司、管理、组织、创业、商业模式",
    "科技与AI": "人工智能、编程、软件工程、科技产业",
    "哲学思维": "哲学、思维模型、世界观",
    "其他": "以上都不合适",
}
# The first chapter of each X batch is an overview of that batch, not an article: kept, not mapped by default.
FRONT_TITLE = re.compile(r"^\s*(导读|总览|前言)")
OVERVIEW_TITLE = re.compile(r"^\s*(导读|总览)")  # the target's own first batch: batch overviews only, never a book's 前言


# ---- categories -------------------------------------------------------------------------------------
def suggestion(book: dict) -> dict | None:
    raw = book.get("category_suggestion")
    if not raw or isinstance(raw, dict):
        return raw or None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def suggest_category(con: sqlite3.Connection, llm, book_id: int) -> dict:
    """Ask the model for one category from CATEGORIES (title, chapter titles and the opening text only:
    about 2k tokens on Haiku, ~$0.001). Stored as a suggestion; books.category is not touched."""
    book = con.execute("SELECT title, author FROM books WHERE id=?", (book_id,)).fetchone()
    chapters = [r["title"] for r in con.execute("SELECT title FROM chapters WHERE book_id=? ORDER BY ord LIMIT 40", (book_id,))]
    opening = "".join(r["text"] for r in con.execute("SELECT text FROM pages WHERE book_id=? ORDER BY page LIMIT 3", (book_id,)))[:2000]
    system = ("You file books into a personal library. Pick exactly ONE category from the list for the book as a whole, "
              "based on what a reader would look for it under. Reply in Chinese.\n"
              "Categories:\n" + "\n".join(f"- {c}：{h}" for c, h in CATEGORY_HINTS.items()) +
              '\nJSON: {"category": one of the list, "reason": one short sentence in Chinese}')
    user = (f"书名：{book['title']}\n作者：{book['author'] or '未知'}\n目录：\n" + "\n".join(f"- {t}" for t in chapters) +
            f"\n\n开头部分：\n{opening}")
    data = complete_json(llm, system, user, purpose="category", book_id=book_id)
    cat = str(data.get("category") or "").strip()
    out = {"category": cat if cat in CATEGORIES else "其他", "reason": str(data.get("reason") or "")[:200]}
    con.execute("UPDATE books SET category_suggestion=? WHERE id=?", (json.dumps(out, ensure_ascii=False), book_id))
    con.commit()
    return out


def unsorted_sql() -> tuple[str, list[str]]:
    """Books without a category from the list (older free-text values count as unsorted): SQL and its parameters."""
    return f"(category IS NULL OR category NOT IN ({','.join('?' * len(CATEGORIES))}))", list(CATEGORIES)


def set_category(con: sqlite3.Connection, book_id: int, category: str | None) -> None:
    value = (category or "").strip() or None
    if value is not None and value not in CATEGORIES:
        raise ValueError(f"分类只能是：{'、'.join(CATEGORIES)}")
    con.execute("UPDATE books SET category=?, updated_at=datetime('now') WHERE id=?", (value, book_id))
    con.commit()


# ---- collections ------------------------------------------------------------------------------------
def collection_for(con: sqlite3.Connection, name: str) -> int | None:
    """The collection an upload belongs to: its file name or title starts with the collection's prefix."""
    stem = Path(name).stem.strip().lower()
    if not stem:
        return None
    for r in con.execute("SELECT id, collection_prefix FROM books WHERE kind='collection' AND collection_prefix IS NOT NULL "
                         "ORDER BY length(collection_prefix) DESC"):
        prefix = r["collection_prefix"].strip().lower()
        if prefix and stem.startswith(prefix):
            return r["id"]
    return None


def make_collection(con: sqlite3.Connection, book_id: int, prefix: str | None = None, title: str | None = None) -> None:
    """Marks a book as a collection (it can no longer be rebuilt from one file); prefix routes later uploads to it."""
    prefix = (prefix or "").strip() or None
    con.execute("UPDATE books SET kind='collection', collection_prefix=coalesce(?, collection_prefix), "
                "title=coalesce(?, title), updated_at=datetime('now') WHERE id=?", (prefix, (title or "").strip() or None, book_id))


def counts(con: sqlite3.Connection) -> dict:
    """Row counts per book for the tables merging touches, for before/after comparisons."""
    out: dict = {}
    for t in ("chapters", "pages", "chunks", "concepts"):
        for r in con.execute(f"SELECT book_id, count(*) n FROM {t} GROUP BY book_id"):
            out.setdefault(r["book_id"], {})[t] = r["n"]
    out["fts"] = con.execute("SELECT count(*) FROM chunks_fts").fetchone()[0]
    out["attempts"] = con.execute("SELECT count(*) FROM attempts").fetchone()[0]
    return out


def merge_books(con: sqlite3.Connection, target_id: int, source_ids: list[int], commit: bool = True,
                own_overview: bool = False) -> dict:
    """Appends each source book to the target as new chapters (in the given order) and removes the source
    books. Pages and chunks keep their text and get page numbers after the target's last page, so every
    citation still points at the same paragraph. Overview chapters (导读/总览) of the moved batches are kept but
    not mapped by default; own_overview applies that to the target's own chapters too (its first batch). Sources must not have a knowledge map yet: concepts carry
    page lists and learning history, which this does not renumber."""
    source_ids = [s for s in dict.fromkeys(source_ids) if s != target_id]
    if not con.execute("SELECT 1 FROM books WHERE id=?", (target_id,)).fetchone():
        raise ValueError(f"目标书 {target_id} 不存在")
    for sid in source_ids:
        if not con.execute("SELECT 1 FROM books WHERE id=?", (sid,)).fetchone():
            raise ValueError(f"书 {sid} 不存在")
        if con.execute("SELECT 1 FROM concepts WHERE book_id=? LIMIT 1", (sid,)).fetchone():
            raise ValueError(f"书 {sid} 已经建了知识图谱，不能合并（知识点的页码和学习记录不会跟着移动）")
        if con.execute("SELECT 1 FROM jobs WHERE book_id=? AND status IN ('queued','running')", (sid,)).fetchone():
            raise ValueError(f"书 {sid} 正在处理中，等处理停下后再合并")
        if con.execute("SELECT 1 FROM article_meta m JOIN books b ON b.id=m.book_id WHERE m.book_id=? AND b.source_type='article'", (sid,)).fetchone():
            raise ValueError(f"{sid} 是文章库里的一篇文章，不能并进合集")
    moved = []
    # the target's own overview chapters count only when it becomes a collection now (its first batch)
    own_overview = own_overview and con.execute("SELECT kind FROM books WHERE id=?", (target_id,)).fetchone()["kind"] != "collection"
    first_new_ord = con.execute("SELECT coalesce(max(ord), -1) + 1 FROM chapters WHERE book_id=?", (target_id,)).fetchone()[0]
    if source_ids:  # the target's own chapters become the first part, named after its original title
        con.execute("UPDATE chapters SET part=(SELECT title FROM books WHERE id=?) WHERE book_id=? AND part IS NULL",
                    (target_id, target_id))
    for sid in source_ids:
        title = con.execute("SELECT title FROM books WHERE id=?", (sid,)).fetchone()["title"]
        page_off = con.execute("SELECT coalesce(max(page), 0) FROM pages WHERE book_id=?", (target_id,)).fetchone()[0]
        page_off = max(page_off, con.execute("SELECT coalesce(max(page_end), 0) FROM chapters WHERE book_id=?",
                                             (target_id,)).fetchone()[0])
        ord_off = con.execute("SELECT coalesce(max(ord), -1) + 1 FROM chapters WHERE book_id=?", (target_id,)).fetchone()[0]
        n_ch = con.execute("SELECT count(*) FROM chapters WHERE book_id=?", (sid,)).fetchone()[0]
        con.execute("UPDATE pages SET book_id=?, page=page+? WHERE book_id=?", (target_id, page_off, sid))
        con.execute("UPDATE chunks SET book_id=?, page=page+? WHERE book_id=?", (target_id, page_off, sid))
        # each batch becomes a part of the collection; its overview chapter is kept but not mapped by default
        con.execute("UPDATE chapters SET book_id=?, ord=ord+?, page_start=page_start+?, page_end=page_end+?, "
                    "part=coalesce(part, ?) WHERE book_id=?", (target_id, ord_off, page_off, page_off, title, sid))
        con.execute("UPDATE llm_usage SET book_id=? WHERE book_id=?", (target_id, sid))
        con.execute("UPDATE notes SET book_id=? WHERE book_id=?", (target_id, sid))   # 我的想法 follow the pages
        con.execute("UPDATE reading_reviews SET book_id=? WHERE book_id=?", (target_id, sid))  # 个人成长 阅读复盘 too
        # links to the book move with it; one between the two books would become a self-link, so it is dropped
        con.execute("UPDATE links SET deleted_at=coalesce(deleted_at, datetime('now')) WHERE a_kind='book' AND b_kind='book' "
                    "AND ((a_id=? AND b_id=?) OR (a_id=? AND b_id=?))", (sid, target_id, target_id, sid))
        for side in ("a", "b"):
            other = "b" if side == "a" else "a"
            # the collection already has this link (maybe unlinked once): a live one on the source revives it
            con.execute(f"UPDATE links SET deleted_at=NULL WHERE {side}_kind='book' AND {side}_id=? AND EXISTS ("
                        f"SELECT 1 FROM links s WHERE s.{side}_kind='book' AND s.{side}_id=? AND s.deleted_at IS NULL "
                        f"AND s.{other}_kind=links.{other}_kind AND s.{other}_id=links.{other}_id AND s.type=links.type)",
                        (target_id, sid))
            con.execute(f"UPDATE OR IGNORE links SET {side}_id=? WHERE {side}_kind='book' AND {side}_id=?", (target_id, sid))
            con.execute(f"UPDATE links SET deleted_at=coalesce(deleted_at, datetime('now')) WHERE {side}_kind='book' AND {side}_id=?", (sid,))
        # highlights and notes too, onto the pages' new numbers; what pointed into the old file (EPUB document,
        # CFI, page as made) is dropped, so they are found again by their page and words
        con.execute("UPDATE annotations SET book_id=?, page=page+?, source_title=?, "
                    # (a record with no page keeps them: they are all it has)
                    "anchor=CASE WHEN page IS NULL THEN anchor "
                    "ELSE json_remove(anchor, '$.href', '$.cfi', '$.view', '$.page') END WHERE book_id=?",
                    (target_id, page_off, con.execute("SELECT title FROM books WHERE id=?", (target_id,)).fetchone()["title"], sid))
        # the file stays known, so uploading it again is still recognised as a duplicate
        con.execute("INSERT OR REPLACE INTO merged_files(file_sha256, book_id, title, source_path) "
                    "SELECT file_sha256, ?, title, source_path FROM books "
                    "WHERE id=? AND file_sha256 IS NOT NULL", (target_id, sid))
        con.execute("UPDATE merged_files SET book_id=? WHERE book_id=?", (target_id, sid))
        # the source's import jobs have nothing left to do: its chapters now wait in the collection
        con.execute("DELETE FROM job_stages WHERE job_id IN (SELECT id FROM jobs WHERE book_id=?)", (sid,))
        con.execute("DELETE FROM jobs WHERE book_id=?", (sid,))
        con.execute("DELETE FROM books WHERE id=?", (sid,))
        moved.append({"book_id": sid, "title": title, "chapters": n_ch, "page_offset": page_off})
    # mapped chapters keep their map
    for ch in rows(con.execute("SELECT id, title, ord FROM chapters WHERE book_id=? AND kind='body' AND ord>=?",
                               (target_id, 0 if own_overview else first_new_ord))):
        if (FRONT_TITLE if ch["ord"] >= first_new_ord else OVERVIEW_TITLE).match(ch["title"]):
            con.execute("UPDATE chapters SET kind='front', map_status=CASE WHEN map_status='pending' "
                        "THEN 'not_planned' ELSE map_status END WHERE id=?", (ch["id"],))
    if moved:
        make_collection(con, target_id)
    pages = con.execute("SELECT count(*) FROM pages WHERE book_id=?", (target_id,)).fetchone()[0]
    con.execute("UPDATE books SET page_count=?, updated_at=datetime('now') WHERE id=?", (pages, target_id))
    if commit:
        con.commit()
    return {"target_id": target_id, "merged": moved}


def backup(con: sqlite3.Connection, data_dir: Path, label: str) -> Path:
    """A full copy of the database next to the uploaded files (synced to R2 with them on the cloud host)."""
    dest = data_dir / "artifacts" / "backups" / f"engine-{label}-{datetime.now():%Y%m%d-%H%M%S}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(dest)) as out:
        con.backup(out)
    return dest
