"""Podcasts and videos as learning sources.

An episode is a row in `books` with `source_type` 'podcast' or 'video'. Its subtitles become the same
structure a book has, so the knowledge map, questions, FSRS review and search need no special case:

    cues (one subtitle line, with start/end seconds)  -> media_cues, kept as written (may be traditional)
    pages  = consecutive cues covering about PAGE_SECONDS of speech, in simplified Chinese, with t_start/t_end
    chapters = consecutive pages covering about CHAPTER_SECONDS (what one knowledge-map call reads)
    chunks = the pages again (ingest.write_chapters), carrying the page's t_start/t_end

A concept cites pages, as for a book; `page_times` turns those into "minute:second" links into the audio.

Subtitles are parsed with webvtt-py (MIT) and converted with OpenCC's dictionaries
(opencc-python-reimplemented, Apache-2.0) rather than a hand-written character table.

The audio itself never enters the database or the files synced at container start: locally it is streamed
from where it lies on disk (`media_path`), on Cloudflare the Worker streams it from R2 under `media/<media_key>`.
"""
from __future__ import annotations

import io
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .db import j, rows
from .ingest import Chapter, write_chapters

SOURCE_TYPES = ("podcast", "video")
PAGE_SECONDS = 60          # a citation points at about a minute of speech
CHAPTER_SECONDS = 20 * 60  # one knowledge-map call reads about 20 minutes (~5k Chinese characters)
MIN_TAIL_SECONDS = 5 * 60  # a shorter last part is folded into the one before
MISMATCH = 0.03            # subtitles ending more than 3% away from the audio's length are flagged
MIME = {".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".aac": "audio/aac", ".ogg": "audio/ogg", ".opus": "audio/ogg",
        ".wav": "audio/wav", ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}
MEDIA_PREFIX = "media/"    # R2 prefix; never synced by rclone at container start


@dataclass
class Cue:
    start: float
    end: float
    text: str


# ---- subtitles ----------------------------------------------------------------------------------------
_TS = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})$")
_NOISE = re.compile(r"^\s*[\[(（【].{0,40}[\])）】]\s*$")  # "(speaking in foreign language)", "[音乐]"


def _seconds(ts: str) -> float:
    m = _TS.match(ts.strip())
    if not m:
        raise ValueError(f"bad timestamp {ts!r}")
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_vtt(text: str) -> list[Cue]:
    """Cues in time order with blank and bracket-only lines dropped. webvtt-py does the parsing; its
    `start_in_seconds` drops the milliseconds, so the timestamps are read from the cue strings."""
    import webvtt
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for c in webvtt.from_buffer(io.StringIO(text)):
        line = re.sub(r"<[^>]+>", "", c.text).replace("\n", " ").strip()  # inline voice/style tags
        if not line or _NOISE.match(line):
            continue
        start, end = _seconds(c.start), _seconds(c.end)
        out.append(Cue(start, max(end, start), line))
    out.sort(key=lambda c: c.start)
    return out


def looks_chinese(cues: list[Cue]) -> bool:
    """Some downloaded tracks are mislabeled machine output in another language (an English or Polish
    'transcript' of Chinese speech). Those are useless for learning: the episode stays 'pending'."""
    body = "".join(c.text for c in cues)
    cjk = sum(1 for ch in body if "㐀" <= ch <= "鿿")
    return len(body) > 0 and cjk / len(body) > 0.3


_cc = None


def to_simplified(text: str) -> str:
    global _cc
    if _cc is None:
        from opencc import OpenCC
        _cc = OpenCC("t2s")
    return _cc.convert(text)


def _join(parts: list[str]) -> str:
    """Cue lines are broken mid-sentence; CJK runs join directly, other text with a space."""
    out = ""
    for p in parts:
        if out and not (re.search(r"[　-鿿＀-￯]$", out) and re.match(r"[　-鿿＀-￯]", p)):
            out += " "
        out += p
    return out


def segment(cues: list[Cue], page_seconds: float = PAGE_SECONDS) -> list[dict]:
    """Pages of consecutive cues, each about page_seconds long (cut at cue boundaries)."""
    pages, cur = [], []
    for c in cues:
        cur.append(c)
        if c.end - cur[0].start >= page_seconds:
            pages.append(cur)
            cur = []
    if cur:
        pages.append(cur)
    return [{"t_start": p[0].start, "t_end": p[-1].end, "text": to_simplified(_join([c.text for c in p]))} for p in pages]


def fmt_time(sec: float | None) -> str:
    sec = int(sec or 0)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def chapters_for(pages: list[dict], chapter_seconds: float = CHAPTER_SECONDS) -> list[Chapter]:
    """Consecutive pages of about chapter_seconds; a short tail joins the previous part."""
    spans, start = [], 0
    for i, p in enumerate(pages):
        if p["t_end"] - pages[start]["t_start"] >= chapter_seconds and i + 1 < len(pages):
            spans.append((start, i))
            start = i + 1
    if pages:
        spans.append((start, len(pages) - 1))
    if len(spans) > 1 and pages[spans[-1][1]]["t_end"] - pages[spans[-1][0]]["t_start"] < MIN_TAIL_SECONDS:
        last = spans.pop()
        spans[-1] = (spans[-1][0], last[1])
    return [Chapter(f"第 {k} 段（{fmt_time(pages[a]['t_start'])}–{fmt_time(pages[b]['t_end'])}）", a + 1, b + 1)
            for k, (a, b) in enumerate(spans, start=1)]


# ---- catalogue ----------------------------------------------------------------------------------------
SERIES_RULES = [  # first match wins; checked against the title
    ("官员背景", re.compile(r"背景介绍|领导人|负责人介绍")),
    ("读书会", re.compile(r"读书会")),
    ("答疑", re.compile(r"答疑")),
    ("核心会员会议", re.compile(r"核心会员")),
    ("会员直播", re.compile(r"直播")),
]


def series_for(title: str, default: str = "会员播客") -> str:
    for name, rx in SERIES_RULES:
        if rx.search(title or ""):
            return name
    return default


def parse_duration(value) -> float | None:
    """'2:08:45', '55:12', '6318.1' or a number of seconds."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    if all(re.fullmatch(r"\d+(\.\d+)?", x) for x in parts) and 2 <= len(parts) <= 3:
        secs = 0.0
        for x in parts:
            secs = secs * 60 + float(x)
        return secs
    return None


def safe_key(key: str) -> str:
    """Media keys become URL paths and R2 object names: ASCII letters, digits, - _ . and / only."""
    key = key.strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,200}", key) or ".." in key or "//" in key:
        raise ValueError(f"媒体文件标识不合法：{key!r}")
    return key


# ---- import -------------------------------------------------------------------------------------------
def find_episode(con, source_type: str, external_id: str) -> dict | None:
    r = con.execute("SELECT * FROM books WHERE source_type=? AND external_id=?", (source_type, str(external_id))).fetchone()
    return dict(r) if r else None


def _clear_transcript(con, book_id: int) -> None:
    con.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE book_id=?)", (book_id,))
    for t in ("chunks", "chapters", "pages", "media_cues"):
        con.execute(f"DELETE FROM {t} WHERE book_id=?", (book_id,))


def _present(meta: dict, old: dict) -> dict:
    """Catalogue fields to write over an existing episode: only those given (a missing field never erases a
    stored one, such as a duration the player learned); a new media key always brings its own content type."""
    out = {k: v for k, v in meta.items() if k != "media_note" and v is not None}
    if "media_key" in out and out["media_key"] != old.get("media_key"):
        out["media_mime"] = meta.get("media_mime")
    return out


def import_episode(con: sqlite3.Connection, entry: dict, cues: list[Cue] | None) -> dict:
    """Registers one episode and, when there are usable subtitles, its transcript.

    entry: source_type, external_id, title, published_at, tier, series, duration_sec, external_url,
    media_key, media_path (local file, optional), media_mime.
    Idempotent per (source_type, external_id): an episode already imported with a transcript is skipped;
    one still waiting for a transcript gets it when subtitles turn up; a half-finished import is redone.
    Returns {"status": imported|skipped|transcript_added|updated, "book_id", "warnings": [...]}.
    """
    st = entry.get("source_type") or "podcast"
    if st not in SOURCE_TYPES:
        raise ValueError(f"来源类型只能是 {SOURCE_TYPES}")
    ext = str(entry["external_id"]).strip()
    if not ext:
        raise ValueError("缺少 external_id")
    key = safe_key(entry["media_key"]) if entry.get("media_key") else None
    usable = bool(cues) and looks_chinese(cues)
    old = find_episode(con, st, ext)
    warnings: list[str] = []
    if cues and not usable:
        warnings.append("字幕不是中文（识别错误的外语字幕），按待转录处理")
    duration = entry.get("duration_sec")
    if usable and duration:
        last = cues[-1].end
        if abs(last - duration) / duration > MISMATCH:
            warnings.append(f"字幕时间轴 {fmt_time(last)} 与音频时长 {fmt_time(duration)} 相差 "
                            f"{abs(last - duration) / duration:.0%}")
    title = (entry.get("title") or "").strip()
    meta = {"title": title or (None if old else ext), "external_url": entry.get("external_url"),
            "series": entry.get("series") or (series_for(title) if st == "podcast" and title else None), "tier": entry.get("tier"),
            "published_at": entry.get("published_at"), "duration_sec": duration, "media_key": key,
            "media_mime": entry.get("media_mime") or MIME.get(Path(key or "").suffix.lower()),
            "media_note": "；".join(warnings) or None}
    if old and (old["transcript_status"] == "ready" or (old["transcript_status"] == "pending" and not usable)):
        # the transcript (and so every concept's citations) stays as it is; catalogue fields are refreshed
        # only fields the catalogue gives: a missing one never erases what is stored (e.g. a duration the player learned)
        fresh = _present(meta, old)
        if entry.get("media_path"):
            fresh["media_path"] = entry["media_path"]
        if old["transcript_status"] == "pending":
            fresh["media_note"] = meta["media_note"]
        changed = {k: v for k, v in fresh.items() if old.get(k) != v}
        if changed:
            con.execute(f"UPDATE books SET {', '.join(f'{k}=?' for k in changed)}, updated_at=datetime('now') WHERE id=?",
                        (*changed.values(), old["id"]))
            con.commit()
        return {"status": "updated" if changed else "skipped", "book_id": old["id"],
                "warnings": warnings if old["transcript_status"] == "pending" else []}
    if old:  # pending -> gets its transcript now, or an import that stopped half-way
        book_id = old["id"]
        _clear_transcript(con, book_id)
        upd = {**_present(meta, old), "media_note": meta["media_note"]}   # the note describes this transcript
        con.execute(f"UPDATE books SET {', '.join(f'{k}=?' for k in upd)}, media_path=coalesce(?, media_path), "
                    "transcript_status='importing', updated_at=datetime('now') WHERE id=?",
                    (*upd.values(), entry.get("media_path"), book_id))
        status = "transcript_added" if old["transcript_status"] == "pending" else "imported"
    else:
        cols = ["source_type", "external_id", "kind", "domain", "status", "transcript_status", "media_path", *meta]
        vals = [st, ext, "book", "general", "ready", "importing", entry.get("media_path"), *meta.values()]
        book_id = con.execute(f"INSERT INTO books({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals).lastrowid
        status = "imported"
    if not usable:
        con.execute("UPDATE books SET transcript_status='pending', page_count=0 WHERE id=?", (book_id,))
        con.commit()
        return {"status": status, "book_id": book_id, "warnings": warnings}
    con.executemany("INSERT INTO media_cues(book_id, ord, t_start, t_end, text, text_s) VALUES (?,?,?,?,?,?)",
                    [(book_id, i, c.start, c.end, c.text, to_simplified(c.text)) for i, c in enumerate(cues)])
    pages = segment(cues)
    con.executemany("INSERT INTO pages(book_id, page, text, method, t_start, t_end) VALUES (?,?,?,?,?,?)",
                    [(book_id, i + 1, p["text"], "subtitle", p["t_start"], p["t_end"]) for i, p in enumerate(pages)])
    con.execute("UPDATE books SET page_count=? WHERE id=?", (len(pages), book_id))
    write_chapters(con, book_id, chapters_for(pages), [p["text"] for p in pages], clean=False)  # commits
    con.execute("UPDATE chunks SET t_start=(SELECT p.t_start FROM pages p WHERE p.book_id=chunks.book_id AND p.page=chunks.page), "
                "t_end=(SELECT p.t_end FROM pages p WHERE p.book_id=chunks.book_id AND p.page=chunks.page) WHERE book_id=?",
                (book_id,))
    # chapters wait for the learner's "开始学习": nothing is sent to the model before that
    con.execute("UPDATE chapters SET map_status='not_planned' WHERE book_id=? AND map_status='pending'", (book_id,))
    con.execute("UPDATE books SET transcript_status='ready' WHERE id=?", (book_id,))
    con.commit()
    return {"status": status, "book_id": book_id, "warnings": warnings}


def import_manifest(con: sqlite3.Connection, entries: list[dict], read_subtitles) -> dict:
    """Imports many episodes; one failure never stops the rest. read_subtitles(entry) -> str | None."""
    report = {"imported": [], "transcript_added": [], "updated": [], "skipped": [], "failed": [], "pending": [], "warnings": []}
    for e in entries:
        ext = str(e.get("external_id"))
        try:
            raw = read_subtitles(e)
            cues = parse_vtt(raw) if raw else None
            r = import_episode(con, e, cues)
        except Exception as ex:  # recorded with its reason, the next episode still runs
            con.rollback()
            report["failed"].append({"external_id": ext, "title": e.get("title"), "error": f"{type(ex).__name__}: {ex}"[:300]})
            continue
        report[r["status"]].append(ext)
        row = con.execute("SELECT transcript_status FROM books WHERE id=?", (r["book_id"],)).fetchone()
        if row["transcript_status"] == "pending":
            report["pending"].append({"external_id": ext, "title": e.get("title")})
        if r["warnings"]:
            report["warnings"].append({"external_id": ext, "title": e.get("title"), "warnings": r["warnings"]})
    return report


# ---- reading ------------------------------------------------------------------------------------------
def page_times(con, book_id: int) -> dict[int, float]:
    return {r["page"]: r["t_start"] for r in con.execute(
        "SELECT page, t_start FROM pages WHERE book_id=? AND t_start IS NOT NULL", (book_id,))}


def media_url(book: dict) -> str | None:
    """Same path locally and online: the local app serves /media/<key> from disk, the Worker from R2."""
    return f"/media/{book['media_key']}" if book.get("media_key") else None


def episodes(con, source_type: str) -> list[dict]:
    """The list page: every episode with listening and learning progress (fixed number of queries)."""
    eps = rows(con.execute(
        "SELECT b.id, b.title, b.series, b.tier, b.published_at, b.duration_sec, b.transcript_status, b.media_note, "
        "b.external_url, p.position_sec, p.completed_at, p.updated_at listened_at FROM books b "
        "LEFT JOIN playback p ON p.book_id=b.id WHERE b.source_type=? ORDER BY b.published_at DESC, b.id DESC",
        (source_type,)))
    concepts = {r["book_id"]: r for r in con.execute(
        "SELECT c.book_id, count(DISTINCT c.id) n, count(DISTINCT a.concept_id) started FROM concepts c "
        "JOIN books b ON b.id=c.book_id AND b.source_type=? LEFT JOIN attempts a ON a.concept_id=c.id GROUP BY c.book_id",
        (source_type,))}
    mapped = {r["book_id"]: (r["done"], r["total"]) for r in con.execute(
        "SELECT ch.book_id, sum(ch.map_status='done') done, count(*) total FROM chapters ch "
        "JOIN books b ON b.id=ch.book_id AND b.source_type=? GROUP BY ch.book_id", (source_type,))}
    for e in eps:
        c = concepts.get(e["id"])
        e["concepts"] = c["n"] if c else 0
        e["concepts_started"] = c["started"] if c else 0
        done, total = mapped.get(e["id"], (0, 0))
        e["chapters_mapped"], e["chapters"] = done or 0, total or 0
        e["listened"] = (1.0 if e["completed_at"] else
                         round(min(1.0, (e["position_sec"] or 0) / e["duration_sec"]), 3) if e["duration_sec"] else None)
    return eps


def cues(con, book_id: int) -> list[list]:
    return [[r["t_start"], r["t_end"], r["text"], r["text_s"]] for r in con.execute(
        "SELECT t_start, t_end, text, text_s FROM media_cues WHERE book_id=? ORDER BY ord", (book_id,))]


def save_progress(con, book_id: int, position: float, duration: float | None = None, completed: bool = False) -> dict:
    """Last listening position (one row per episode). Finishing is remembered; replaying keeps it finished."""
    position = max(0.0, float(position))
    con.execute("INSERT INTO playback(book_id, position_sec, duration_sec, completed_at, updated_at) "
                "VALUES (?,?,?,CASE WHEN ? THEN datetime('now') END, datetime('now')) "
                "ON CONFLICT(book_id) DO UPDATE SET position_sec=excluded.position_sec, "
                "duration_sec=coalesce(excluded.duration_sec, playback.duration_sec), "
                "completed_at=coalesce(playback.completed_at, excluded.completed_at), updated_at=excluded.updated_at",
                (book_id, position, duration, 1 if completed else 0))
    if duration and not con.execute("SELECT duration_sec FROM books WHERE id=?", (book_id,)).fetchone()[0]:
        con.execute("UPDATE books SET duration_sec=? WHERE id=?", (duration, book_id))  # learned from the player
    con.commit()
    return dict(con.execute("SELECT position_sec, duration_sec, completed_at, updated_at FROM playback WHERE book_id=?",
                            (book_id,)).fetchone())


def search(con, query: str, source_type: str | None = None, k: int = 30) -> list[dict]:
    """Search over transcripts; each hit carries the second it starts at. Uses the books' FTS5 trigram index
    when every word has 3+ characters; shorter words (most Chinese names and terms have two) fall back to
    LIKE over the transcript chunks, which is quick at this size (a few MB of text)."""
    from .ingest import fts_query
    q = to_simplified(query).strip()
    terms = list(dict.fromkeys(t for t in re.findall(r"\w+", q.lower()) if t))[:6]
    if not terms:
        return []
    where = "c.t_start IS NOT NULL" + (" AND b.source_type=?" if source_type else "")
    scope = [source_type] if source_type else []
    if all(len(t) >= 3 for t in terms):
        sql = ("SELECT c.book_id, c.page, c.t_start, c.text, b.title, b.source_type, b.published_at FROM chunks_fts "
               "JOIN chunks c ON c.id=chunks_fts.rowid JOIN books b ON b.id=c.book_id "
               f"WHERE chunks_fts MATCH ? AND {where} ORDER BY bm25(chunks_fts) LIMIT ?")
        args = [fts_query(q, limit=24, op="AND"), *scope, k]
    else:
        like = " AND ".join("lower(c.text) LIKE ? ESCAPE '\\'" for _ in terms)
        sql = ("SELECT c.book_id, c.page, c.t_start, c.text, b.title, b.source_type, b.published_at FROM chunks c "
               f"JOIN books b ON b.id=c.book_id WHERE {like} AND {where} "
               "ORDER BY b.published_at DESC, c.book_id DESC, c.page LIMIT ?")
        esc = lambda t: t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")  # noqa: E731
        args = [*(f"%{esc(t)}%" for t in terms), *scope, k]
    hits = rows(con.execute(sql, args))
    for h in hits:
        text = h.pop("text")
        pos = min([i for i in (text.lower().find(t) for t in terms) if i >= 0] or [0])
        h["snippet"] = ("…" if pos > 40 else "") + text[max(0, pos - 40): pos + 80] + "…"
    return hits


def manifest_json(entries: list[dict]) -> str:
    return j({"version": 1, "episodes": entries})


# ---- bundles (moving subtitles and metadata to the online app) ----------------------------------------
MAX_BUNDLE = 60 * 1024 * 1024
_SUB_NAME = re.compile(r"^subs/([A-Za-z0-9_-]{1,64})\.vtt$")


def make_bundle(entries: list[dict], subtitles: dict[str, str]) -> bytes:
    """A zip the online app can import: manifest.json (no local paths) + subs/<external_id>.vtt."""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", manifest_json([{k: v for k, v in e.items() if k != "media_path"} for e in entries]))
        for ext, text in subtitles.items():
            z.writestr(f"subs/{ext}.vtt", text)
    return buf.getvalue()


def import_bundle(con: sqlite3.Connection, blob: bytes) -> dict:
    """Imports a bundle made by make_bundle. Only manifest.json and subs/*.vtt are read; anything else
    (or an oversized entry) rejects the whole bundle before anything is written."""
    import json
    import zipfile
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        raise ValueError("不是 zip 文件")
    subs: dict[str, str] = {}
    manifest = None
    total = 0
    for info in z.infolist():
        if info.is_dir():
            continue
        total += info.file_size
        if total > MAX_BUNDLE * 3:
            raise ValueError("解压后太大")
        if info.filename == "manifest.json":
            manifest = json.loads(z.read(info).decode("utf-8"))
        elif m := _SUB_NAME.match(info.filename):
            subs[m.group(1)] = z.read(info).decode("utf-8-sig")
        else:
            raise ValueError(f"导入包里有不认识的文件：{info.filename[:80]}")
    if not manifest or not isinstance(manifest.get("episodes"), list):
        raise ValueError("导入包缺少 manifest.json")
    entries = []
    for e in manifest["episodes"]:
        if not isinstance(e, dict) or not e.get("external_id"):
            raise ValueError("manifest.json 里有缺少 external_id 的条目")
        e = {k: e.get(k) for k in ("source_type", "external_id", "title", "published_at", "tier", "series",
                                   "duration_sec", "external_url", "media_key", "media_mime")}
        entries.append(e)
    return import_manifest(con, entries, lambda e: subs.get(str(e["external_id"])))
