"""跨文章关联: readings that say something close to this one, found by the local embedding model (embed.py).

Nothing here is written by a model and nothing is linked on its own. A suggestion is a pair of texts the learner
already has: one of this reading's notes, reflections or highlights, and one from another reading, shown side by
side with how close they are. The learner accepts it (a review-to-review link whose note quotes both texts, so
the tie can always say what it rests on) or dismisses it (kept in ai_suggestions, so it is not offered again).

Vectors: highlights reuse the 我的知识库 index (records.py, vectors.kind='annotation'); notes written on a reading
get their own kind. Both are keyed by a hash of the text, so an edit re-embeds.
"""
from __future__ import annotations

import json
import sqlite3

import numpy as np

from . import embed, records
from . import growth_store as gs
from .db import rows

NOTE_KIND = "review_note"     # vectors.kind for notes and reflections written on a reading
MIN_SCORE = records.RELATED_MIN   # 0.6: two notes saying the same thing score 0.6-0.75 on this model (records.py)
MAX_SUGGESTIONS = 5
QUOTE_CHARS = 200             # how much of each text the link's note keeps


def _index_notes(con, embedder=None) -> None:
    live = [(r["id"], r["body"][: embed.MAX_CHARS]) for r in con.execute(
        "SELECT n.id, n.body FROM notes n JOIN reading_reviews r ON r.id=n.review_id "
        "WHERE n.deleted_at IS NULL AND r.deleted_at IS NULL AND trim(n.body) <> ''")]
    have = {r[0]: r[1] for r in con.execute("SELECT owner_id, hash FROM vectors WHERE kind=? AND model=?", (NOTE_KIND, embed.MODEL))}
    gone = set(have) - {i for i, _ in live}
    if gone:
        con.executemany("DELETE FROM vectors WHERE kind=? AND owner_id=?", [(NOTE_KIND, i) for i in gone])
    todo = [(i, t) for i, t in live if have.get(i) != embed._hash(t)]
    if todo:
        emb = embedder or records._embedder()
        vecs = emb.passages([t for _, t in todo])
        con.executemany("INSERT OR REPLACE INTO vectors(kind, owner_id, model, hash, vec) VALUES (?,?,?,?,?)",
                        [(NOTE_KIND, i, embed.MODEL, embed._hash(t), v.astype(np.float32).tobytes()) for (i, t), v in zip(todo, vecs)])
    if gone or todo:
        con.commit()
        embed.changed(NOTE_KIND)


def _units(con) -> list[dict]:
    """Every text a live reading has: its notes and reflections, and the highlights of its source."""
    out = []
    for r in rows(con.execute(
            "SELECT n.id, n.kind, n.body, n.review_id, r.book_id, r.source_title FROM notes n "
            "JOIN reading_reviews r ON r.id=n.review_id WHERE n.deleted_at IS NULL AND r.deleted_at IS NULL")):
        out.append({"kind": "note", "id": r["id"], "label": "我的思考" if r["kind"] == "reflection" else "我的笔记", "text": r["body"],
                    "page": None, "review_id": r["review_id"], "book_id": r["book_id"], "source_title": r["source_title"]})
    for r in rows(con.execute(
            "SELECT a.id, a.quote, a.tags, a.page, n.body AS note, r.id AS review_id, r.book_id, r.source_title FROM annotations a "
            "JOIN reading_reviews r ON r.book_id=a.book_id LEFT JOIN notes n ON n.id=a.note_id AND n.deleted_at IS NULL "
            "WHERE a.deleted_at IS NULL AND r.deleted_at IS NULL")):
        # the same parts records._text embeds, so what is shown is what was compared
        tags = " ".join(f"#{t}" for t in json.loads(r["tags"] or "[]"))
        text = "\n".join(x for x in (r["quote"] or "", f"我的批注：{r['note']}" if (r["note"] or "").strip() else "", tags) if x.strip())
        if text.strip():
            out.append({"kind": "annotation", "id": r["id"], "label": "原文划线", "text": text, "page": r["page"],
                        "review_id": r["review_id"], "book_id": r["book_id"], "source_title": r["source_title"]})
    return out


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def _decided(con, review_id: int) -> set[int]:
    """Other readings already tied to this one, or whose suggestion was dismissed."""
    out = {l["ref_id"] for l in gs.links_of(con, "review", review_id) if l["kind"] == "review"}
    for r in con.execute("SELECT payload FROM ai_suggestions WHERE kind='link' AND status='dismissed'"):
        p = json.loads(r[0] or "{}")
        if p.get("of") == "review" and review_id in (p.get("a"), p.get("b")):
            out.add(p["b"] if p.get("a") == review_id else p["a"])
    return out


def _view(u: dict) -> dict:
    return {"kind": u["kind"], "id": u["id"], "label": u["label"], "text": u["text"], "page": u["page"], "book_id": u["book_id"]}


def suggest(con, review_id: int, embedder=None) -> dict:
    """Up to five other readings with a text close to one of this reading's, the closest pair for each. `available`
    is False when the embedding model cannot be loaded; an empty list means nothing was close enough."""
    r = gs._one(con, "reading_reviews", review_id)
    units = _units(con)
    mine = [u for u in units if u["review_id"] == review_id]
    theirs = [u for u in units if u["review_id"] != review_id and (u["book_id"] is None or u["book_id"] != r["book_id"])]
    skip = _decided(con, review_id)
    theirs = [u for u in theirs if u["review_id"] not in skip]
    base = {"available": True, "mine": len(mine), "others": len({u["review_id"] for u in theirs}), "min_score": MIN_SCORE, "items": []}
    if not mine or not theirs:
        return base
    try:
        records._index(con, embedder=embedder)
        _index_notes(con, embedder)
    except sqlite3.Error:
        raise
    except Exception:   # no model, no network: say so instead of showing "nothing related"
        records.log.warning("related readings: embedding unavailable", exc_info=True)
        return {**base, "available": False}
    vec = {"note": NOTE_KIND, "annotation": records.KIND}

    def vectors(us):
        got = [(u, embed.vector_of(con, vec[u["kind"]], u["id"])) for u in us]
        got = [(u, v) for u, v in got if v is not None]
        return [u for u, _ in got], (np.vstack([v for _, v in got]) if got else np.zeros((0, embed.DIM), dtype=np.float32))
    mine, m = vectors(mine)
    theirs, t = vectors(theirs)
    if not len(mine) or not len(theirs):
        return base
    sims = m @ t.T
    best: dict[int, tuple[float, int, int]] = {}
    for j, u in enumerate(theirs):
        i = int(np.argmax(sims[:, j]))
        s = float(sims[i, j])
        if s >= MIN_SCORE and s > best.get(u["review_id"], (0.0, 0, 0))[0]:
            best[u["review_id"]] = (s, i, j)
    items = [{"review_id": rid, "source_title": theirs[j]["source_title"], "score": round(s, 3),
              "mine": _view(mine[i]), "theirs": _view(theirs[j])}
             for rid, (s, i, j) in sorted(best.items(), key=lambda kv: (-kv[1][0], kv[0]))[:MAX_SUGGESTIONS]]
    return {**base, "items": items}


def _unit(con, review_id: int, ref: dict) -> dict:
    """The unit a client names, read again from the database and checked to belong to that reading."""
    for u in _units(con):
        if u["review_id"] == review_id and (u["kind"], u["id"]) == (ref.get("kind"), ref.get("id")):
            return u
    raise gs.GrowthDataError("这条依据已经不在了，请重新查找")


def _cut(text: str) -> str:
    t = " ".join(text.split())
    return t if len(t) <= QUOTE_CHARS else t[:QUOTE_CHARS] + "…"


def decide(con, review_id: int, other_id: int, action: str, mine: dict | None = None, theirs: dict | None = None) -> dict:
    """accept: tie the two readings, the link's note quoting both texts. dismiss: remember not to offer it again."""
    if action not in ("accept", "dismiss"):
        raise gs.GrowthDataError("只能采纳或忽略")
    if review_id == other_id:
        raise gs.GrowthDataError("不能关联自己")
    both = [gs._one(con, "reading_reviews", i) for i in (review_id, other_id)]
    if any(r["deleted_at"] for r in both):
        raise gs.GrowthDataError("这条阅读复盘已删除")
    if both[0]["book_id"] is not None and both[0]["book_id"] == both[1]["book_id"]:
        raise gs.GrowthDataError("这两篇是同一个来源")
    a, b = _pair(review_id, other_id)
    payload = {"of": "review", "a": a, "b": b}
    why = "本地向量模型找到的相近内容"
    if action == "dismiss":
        if other_id not in _decided(con, review_id):
            con.execute("INSERT INTO ai_suggestions(kind, payload, reason, status, decided_at) VALUES ('link', ?, ?, 'dismissed', datetime('now'))",
                        (json.dumps(payload), why))
            con.commit()
        return {"status": "dismissed"}
    u, v = _unit(con, review_id, mine or {}), _unit(con, other_id, theirs or {})
    old = rows(con.execute(
        "SELECT * FROM links WHERE a_kind='review' AND b_kind='review' AND type='related' AND ((a_id=? AND b_id=?) OR (a_id=? AND b_id=?)) "
        "ORDER BY deleted_at IS NOT NULL, id", (review_id, other_id, other_id, review_id)))
    if any(l["deleted_at"] is None for l in old):
        raise gs.GrowthDataError("这两篇已经关联了")
    note = f"依据（内容相近）：{u['label']}「{_cut(u['text'])}」 ↔ 《{v['source_title']}》{v['label']}「{_cut(v['text'])}」"
    try:
        if old:   # a tie the learner made and removed: bring that row back, their own note untouched
            con.execute("UPDATE links SET deleted_at=NULL, note=CASE WHEN trim(coalesce(note, ''))='' THEN ? ELSE note END WHERE id=?",
                        (note, old[0]["id"]))
            link = dict(con.execute("SELECT * FROM links WHERE id=?", (old[0]["id"],)).fetchone())
        else:
            link = gs.link(con, "review", review_id, "review", other_id, note=note, origin="suggested", commit=False)
        con.execute("INSERT INTO ai_suggestions(kind, payload, reason, status, result_kind, result_id, decided_at) "
                    "VALUES ('link', ?, ?, 'accepted', 'link', ?, datetime('now'))",
                    (json.dumps({**payload, "mine": [u["kind"], u["id"]], "theirs": [v["kind"], v["id"]], "basis": note}), why, link["id"]))
        con.commit()
    except Exception:
        con.rollback()
        raise
    return {"status": "accepted", "link": link}
