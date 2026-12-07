"""我的知识库: the learner's reading records (划线、批注、想法、疑问、收藏, from books and 个人成长 documents) as one
searchable body of knowledge, and one 阅读档案 (reading archive) page per book or document.

Search is hybrid: the words typed (quote, the learner's own words, tags, the book's title) and, when the local
embedding model is there, what they mean ("我在哪儿写过第一性原理？" also finds a note that says "从最基本的事实
推起"). Every result keeps where it came from (book or document, page, the quote), so it can be opened in place.

Nothing here calls a paid model: vectors come from the same local model as concepts (embed.py), computed in a
background thread after a save and topped up before a search. A record's vector is keyed by a hash of its text,
so an edit re-embeds it; a deleted record keeps its vector but is filtered out by the queries.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

import numpy as np

from . import annotations, embed
from .db import rows

log = logging.getLogger(__name__)

KIND = "annotation"           # vectors.kind
# Cosine cut-offs, measured on Qwen3-Embedding-0.6B with Chinese notes (2026-12-06): a question against a note on
# its subject scores 0.38-0.58 while unrelated notes score up to ~0.39, so a hit must clear a floor AND be close
# to the best hit; two notes saying the same thing score 0.6-0.75, unrelated pairs up to ~0.57.
MEANING_MIN = 0.36
MEANING_REL = 0.85            # ... and at least this share of the best hit's score
MEANING_WITH_WORDS = 0.45     # when the words themselves were found, only clearly related extras are added
RELATED_MIN = 0.6             # a record in another book or document saying something close
CONCEPT_MIN = 0.40
INLINE_EMBED = 8              # a search embeds at most this many unindexed records itself; the rest go to the thread
RETRY_AFTER = 600             # seconds: after the model failed to load, semantic work is skipped this long


def _text(a: dict) -> str:
    note = (a.get("note") or {}).get("body") or ""
    tags = " ".join(f"#{t}" for t in a.get("tags") or [])
    return "\n".join(x for x in (a.get("quote") or "", note, tags) if x.strip())[: embed.MAX_CHARS]


def _live_texts(con) -> list[tuple[int, str, str]]:
    """(id, text to embed, when last changed) of every live record with any text."""
    out = []
    for r in rows(con.execute(
            "SELECT a.id, a.quote, a.tags, n.body, max(coalesce(a.updated_at, ''), coalesce(n.updated_at, '')) changed "
            "FROM annotations a LEFT JOIN notes n ON n.id=a.note_id AND n.deleted_at IS NULL WHERE a.deleted_at IS NULL")):
        t = _text({"quote": r["quote"], "note": {"body": r["body"]} if r["body"] else None, "tags": json.loads(r["tags"] or "[]")})
        if t.strip():
            out.append((r["id"], t, r["changed"]))
    return out


def _index(con, limit: int | None = None, newest_first: bool = False, embedder=None) -> tuple[int, int]:
    """Embeds records that have no vector yet or whose text changed, and drops the vectors of records that are
    deleted or have no text left. Returns (embedded, still waiting)."""
    have = {r[0]: r[1] for r in con.execute("SELECT owner_id, hash FROM vectors WHERE kind=? AND model=?", (KIND, embed.MODEL))}
    live = _live_texts(con)
    gone = set(have) - {i for i, _, _ in live}
    if gone:
        con.executemany("DELETE FROM vectors WHERE kind=? AND owner_id=?", [(KIND, i) for i in gone])
        con.commit()
        embed.changed(KIND)
    todo = [(i, t, ch) for i, t, ch in live if have.get(i) != embed._hash(t)]
    if newest_first:   # what was just saved or edited first
        todo.sort(key=lambda x: (x[2], x[0]), reverse=True)
    waiting = len(todo)
    if limit is not None:
        todo = todo[:limit]
    if not todo:
        return 0, waiting
    emb = embedder or _embedder()
    for s in range(0, len(todo), 32):
        part = todo[s:s + 32]
        vecs = emb.passages([t for _, t, _ in part])
        con.executemany("INSERT OR REPLACE INTO vectors(kind, owner_id, model, hash, vec) VALUES (?,?,?,?,?)",
                        [(KIND, i, embed.MODEL, embed._hash(t), v.astype(np.float32).tobytes()) for (i, t, _), v in zip(part, vecs)])
        con.commit()
        embed.changed(KIND)   # an edit keeps the row count; a delete then insert can even reuse the top rowid
    return len(todo), waiting - len(todo)


def index(con, limit: int | None = None, embedder=None) -> int:
    """Embeds what is missing or changed (see _index). Returns how many were embedded."""
    return _index(con, limit, embedder=embedder)[0]


_down_until = 0.0


def _embedder():
    """The embedding model, or EmbedderDown for a while after it failed to load (no model, no network), so that
    every save and keystroke does not try again."""
    global _down_until
    if embed._model is not None:   # loaded, or set by hand (tests, a model that came back)
        return embed._model
    if time.monotonic() < _down_until:
        raise EmbedderDown()
    try:
        return embed.get_embedder()
    except Exception:
        _down_until = time.monotonic() + RETRY_AFTER
        raise


class EmbedderDown(RuntimeError):
    pass


class NoSuchSource(LookupError):
    pass


_bg_lock = threading.Lock()
_bg_again = threading.Event()


def index_later(con) -> None:
    """After a save: embed in a background thread, so the request returns at once. `con` must give each thread its
    own connection (db.ThreadLocalConnection, as the API's does). Saves that arrive while it runs make it go round
    once more."""
    if os.environ.get("ENGINE_NO_BG_INDEX"):   # tests: searches top up inline instead
        return
    _bg_again.set()
    if not _bg_lock.acquire(blocking=False):
        return

    def run():
        try:
            while True:
                try:
                    while _bg_again.is_set():
                        _bg_again.clear()
                        index(con)
                except EmbedderDown:
                    pass
                except Exception:   # a locked database: the next save or search tops up
                    log.warning("indexing reading records failed", exc_info=True)
                finally:
                    _bg_lock.release()
                # a save that came in after the last round but before the release found the lock taken: go again
                if not _bg_again.is_set() or not _bg_lock.acquire(blocking=False):
                    return
        except Exception:
            log.warning("indexing thread stopped", exc_info=True)
    threading.Thread(target=run, name="records-index", daemon=True).start()


def _top_up(con) -> None:
    """Before a search: embed the few most recently changed records here (what was just written is what gets
    searched for) and hand the rest to the background thread. While that thread is running it has them all."""
    if _bg_lock.locked():
        return
    _, waiting = _index(con, limit=INLINE_EMBED, newest_first=True)
    if waiting:
        index_later(con)


def _semantic(con, q: str):
    """(query vector, True) when the embedding model is usable, else (None, False)."""
    try:
        _top_up(con)
    except EmbedderDown:
        return None, False
    except Exception:   # e.g. the database busy with the background thread: search what is indexed already
        log.warning("topping up the record index failed", exc_info=True)
    try:
        return _embedder().query(q), True
    except EmbedderDown:
        return None, False
    except Exception:
        log.warning("semantic search unavailable", exc_info=True)
        return None, False


def _concepts_near(con, vec, k: int = 6) -> list[dict]:
    near = embed.nearest(con, "concept", vec, k=k * 2)
    cut = max(CONCEPT_MIN, near[0][1] * MEANING_REL) if near else 1
    hits = [(i, s) for i, s in near if s >= cut][:k]
    if not hits:
        return []
    by_id = {r["id"]: r for r in rows(con.execute(
        f"SELECT c.id, c.name, c.summary, c.book_id, b.title book_title FROM concepts c JOIN books b ON b.id=c.book_id "
        f"WHERE c.id IN ({','.join('?' * len(hits))})", [i for i, _ in hits]))}
    return [{**by_id[i], "score": round(s, 3)} for i, s in hits if i in by_id]


def _ids(con, kind, color, tag, book_id, doc_path, open_questions) -> set[int]:
    """Ids of the live records that pass the filters (ids only: cheap for thousands of records)."""
    sql, args = "SELECT a.id FROM annotations a WHERE a.deleted_at IS NULL", []
    for col, v in (("kind", kind), ("color", color), ("book_id", book_id), ("doc_path", doc_path)):
        if v is not None and v != "":
            sql += f" AND a.{col}=?"; args.append(v)
    if tag:
        sql += " AND EXISTS (SELECT 1 FROM json_each(a.tags) WHERE value=?)"; args.append(tag)
    if open_questions:
        sql += " AND a.kind='question' AND a.resolved_at IS NULL"
    return {r[0] for r in con.execute(sql, args)}


def search(con, q: str = "", kind: str | None = None, color: str | None = None, tag: str | None = None,
           book_id: int | None = None, doc_path: str | None = None, open_questions: bool = False,
           semantic: bool = True, limit: int = 200) -> dict:
    """Records matching the words first, then records close in meaning (marked match='meaning'), each with where it
    came from; plus the concepts from the books (any book) that the question is about."""
    q = (q or "").strip()
    found = annotations.search(con, q, kind, tag, book_id, color, open_questions, limit=limit, doc_path=doc_path)
    items = [{**a, "match": "words"} for a in found]
    out = {"items": items, "concepts": [], "semantic": False}
    if not q or not semantic:
        return out
    vec, ok = _semantic(con, q)
    out["semantic"] = ok
    if not ok:
        return out
    # only live records that pass the filters compete for the nearest places
    allowed = _ids(con, kind, color, tag, book_id, doc_path, open_questions) - {a["id"] for a in items}
    room = limit - len(items)
    cands = embed.nearest(con, KIND, vec, k=room, allowed=allowed) if allowed and room > 0 else []
    cands = [(i, sc) for i, sc in cands if sc >= MEANING_MIN]
    floor = MEANING_WITH_WORDS if items else MEANING_MIN
    cut = max(floor, cands[0][1] * MEANING_REL) if cands else 1
    for oid, score in cands:
        if score < cut:
            break
        try:
            items.append({**annotations.get(con, oid), "match": "meaning", "score": round(score, 3)})
        except KeyError:
            continue
    out["concepts"] = _concepts_near(con, vec)
    return out


def sources(con) -> dict:
    """What the filters offer: every book and document that has records, and every tag, with counts."""
    src = rows(con.execute(
        "SELECT book_id, doc_path, max(source_title) title, count(*) n, max(created_at) last FROM annotations "
        "WHERE deleted_at IS NULL GROUP BY book_id, doc_path ORDER BY last DESC"))
    tags = rows(con.execute(
        "SELECT j.value tag, count(*) n FROM annotations a, json_each(a.tags) j WHERE a.deleted_at IS NULL "
        "GROUP BY j.value ORDER BY n DESC, tag LIMIT 200"))
    kinds = {r["kind"]: r["n"] for r in con.execute(
        "SELECT kind, count(*) n FROM annotations WHERE deleted_at IS NULL GROUP BY kind")}
    open_q = con.execute("SELECT count(*) FROM annotations WHERE deleted_at IS NULL AND kind='question' "
                         "AND resolved_at IS NULL").fetchone()[0]
    return {"sources": src, "tags": tags, "kinds": kinds, "open_questions": open_q, "total": sum(kinds.values())}


def _chapter_of(chapters: list[dict], page: int | None) -> dict | None:
    if not page:
        return None
    best = None
    for ch in chapters:
        if ch["page_start"] is not None and ch["page_start"] <= page and (best is None or ch["page_start"] >= best["page_start"]):
            best = ch
    return best


def archive(con, book_id: int | None = None, doc_path: str | None = None) -> dict:
    """阅读档案 of one book or document: reading progress, every record grouped by chapter, open questions, tags,
    and what it connects to elsewhere (close records in other books and documents, concepts from any book)."""
    items = annotations.for_source(con, book_id=book_id, doc_path=doc_path)
    out: dict = {"book_id": book_id, "doc_path": doc_path, "records": items}
    if book_id is not None:
        b = con.execute("SELECT id, title, author, format, category FROM books WHERE id=?", (book_id,)).fetchone()
        if not b:
            raise NoSuchSource(book_id)
        out["source"] = dict(b)
        r = con.execute("SELECT progression, updated_at, finished_at, device FROM reading_state WHERE book_id=?", (book_id,)).fetchone()
        out["reading"] = dict(r) if r else None
        chapters = rows(con.execute("SELECT id, ord, title, page_start FROM chapters WHERE book_id=? ORDER BY ord", (book_id,)))
    else:
        out["source"] = {"title": items[0]["source_title"] if items else doc_path.rsplit("/", 1)[-1].removesuffix(".md"),
                         "doc_path": doc_path}
        out["reading"] = None
        chapters = []
    by_ch: dict = {}
    for a in items:
        ch = next((c for c in chapters if c["id"] == a.get("chapter_id")), None) or _chapter_of(chapters, a.get("page"))
        key = ch["id"] if ch else None
        g = by_ch.setdefault(key, {"chapter_id": key, "title": ch["title"] if ch else None, "ord": ch["ord"] if ch else 10 ** 6,
                                   "ids": []})
        g["ids"].append(a["id"])
    out["chapters"] = sorted(by_ch.values(), key=lambda g: g["ord"])
    kinds: dict[str, int] = {}
    tags: dict[str, int] = {}
    for a in items:
        kinds[a["kind"]] = kinds.get(a["kind"], 0) + 1
        for t in a["tags"]:
            tags[t] = tags.get(t, 0) + 1
    out["stats"] = {"kinds": kinds, "total": len(items),
                    "open_questions": sum(1 for a in items if a["kind"] == "question" and not a.get("resolved_at")),
                    "first": min((a["created_at"] for a in items), default=None),
                    "last": max((a["created_at"] for a in items), default=None)}
    out["tags"] = sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))
    out["related"], out["concepts"], out["semantic"] = [], [], False
    try:
        _top_up(con)
    except EmbedderDown:
        return out
    except Exception:   # search what is indexed already
        log.warning("topping up the record index failed", exc_info=True)
    ids = [a["id"] for a in items]
    vecs = {i: v for i in ids if (v := embed.vector_of(con, KIND, i)) is not None}
    if not vecs:
        return out
    out["semantic"] = True
    mine = set(ids)
    elsewhere = {r[0] for r in con.execute("SELECT id FROM annotations WHERE deleted_at IS NULL")} - mine
    other: dict[int, tuple[float, int]] = {}
    for i in ids[:80]:   # a long archive: the first 80 records are plenty to find what it connects to
        v = vecs.get(i)
        if v is None or not elsewhere:
            continue
        for oid, sc in embed.nearest(con, KIND, v, k=4, allowed=elsewhere):
            if sc >= RELATED_MIN and (oid not in other or other[oid][0] < sc):
                other[oid] = (sc, i)
    related = []
    for oid, (sc, near) in sorted(other.items(), key=lambda kv: -kv[1][0])[:12]:
        try:
            related.append({**annotations.get(con, oid), "score": round(sc, 3), "near": near})
        except KeyError:   # gone meanwhile
            continue
    out["related"] = related
    centre = np.mean(np.vstack(list(vecs.values())), axis=0)
    centre /= (np.linalg.norm(centre) or 1)
    out["concepts"] = _concepts_near(con, centre, k=8)
    return out
