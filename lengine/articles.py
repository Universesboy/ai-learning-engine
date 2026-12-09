"""文章: articles in the library, one record each, read with the same reader as books.

An article is a books row with source_type 'article' (growth_store.add_article writes the text as a readable
Markdown file; nothing is sent to a model). article_meta holds how it is filed and the learner's reading status.
This module lists, searches, files and imports them:
  - one article at a time (pasted text, or a Markdown file with an optional "key: value" block on top);
  - many at once from a Notion export (Markdown & CSV, the zip as downloaded): the CSV carries the properties,
    each page's .md its text. An import is previewed first and never creates an article twice: it is matched by
    the Notion page id, then by link, then by title.
Imported fields can be filled again by a later import; the reading status is the learner's and is never
overwritten by one. Nothing is hard deleted.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import growth_store as gs, ingest
from .db import rows

STATUS = {"pending": "待分析", "unread": "未读", "reading": "在读", "read": "已读", "practiced": "已实践"}
STATUS_BY_LABEL = {v: k for k, v in STATUS.items()}
SOURCE_CHECKS = ("已读原文", "第三方转述", "未读到原文")
OUTCOMES = ("待观察", "应验", "证伪", "到期未决")
MAX_ZIP_BYTES = 80 * 1024 * 1024          # all members, uncompressed
MAX_ZIP_FILES = 3000
MAX_TEXT = 2_000_000                       # growth_store.add_article's own limit, checked in the preview
MAX_ITEMS = 2000
# Notion's property names → ours (a Markdown file's own block may use either)
FIELDS = {"标题": "title", "作者": "author", "原文链接": "url", "类型": "kinds", "分析视角": "lenses", "发布日期": "published_on",
          "收录日期": "collected_on", "核心结论": "conclusion", "行动建议": "actions", "原文核对": "source_check",
          "阅读状态": "status", "我已阅读": "read", "证伪条件": "falsify", "到期日": "due_on", "预测结果": "outcome",
          "证伪清单得分": "score"}
TEXT_FIELDS = ("conclusion", "actions", "falsify")
_ID = re.compile(r"\b([0-9a-f]{32})\b")


class ArticleError(ValueError):
    """A rejected request; the message is shown to the learner as is."""


# ---- reading values the way an export writes them -------------------------------------------------------------
def _date(value) -> str | None:
    """A date as YYYY-MM-DD from the ways Notion writes one (ISO, "December 6, 2026", "2026/12/06", "2026年12月6日",
    with or without a time, or a range: its start). None when it is not a date."""
    s = str(value or "").strip()
    if not s:
        return None
    s = re.split(r"\s*(?:→|->)\s*", s)[0].strip()
    m = re.match(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        s = re.sub(r"\s+\d{1,2}:\d{2}.*$", "", s)
        for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%m/%d/%Y"):
            try:
                t = datetime.strptime(s, fmt)
                y, mo, d = t.year, t.month, t.day
                break
            except ValueError:
                continue
        else:
            return None
    try:
        return datetime(y, mo, d).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _list(value) -> list[str]:
    if isinstance(value, list):
        parts = value
    else:
        s = str(value or "").strip()
        try:
            parts = json.loads(s) if s.startswith("[") else re.split(r"\s*[,，、]\s*", s)
        except ValueError:
            parts = re.split(r"\s*[,，、]\s*", s)
    return list(dict.fromkeys(str(p).strip()[:40] for p in parts if str(p).strip()))[:12]


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("yes", "true", "1", "__yes__", "是", "✓", "checked")


def clean(raw: dict) -> dict:
    """One article as given (our field names or Notion's) → the fields we keep. Unknown keys are dropped; a value
    that cannot be read (a date that is not a date) is left out rather than guessed."""
    d = {FIELDS.get(k, k): v for k, v in raw.items()}
    out: dict = {"title": str(d.get("title") or "").strip()[:300], "text": str(d.get("text") or "").strip()}
    out["author"] = str(d.get("author") or "").strip()[:200] or None
    url = str(d.get("url") or "").strip()
    out["url"] = url if re.match(r"^https?://\S+$", url, re.I) else None
    out["kinds"], out["lenses"] = _list(d.get("kinds")), _list(d.get("lenses"))
    for k in ("published_on", "collected_on", "due_on"):
        out[k] = _date(d.get(k))
    for k in TEXT_FIELDS:
        out[k] = str(d.get(k) or "").strip()[:4000] or None
    check = str(d.get("source_check") or "").strip()
    out["source_check"] = check if check in SOURCE_CHECKS else None
    outcome = str(d.get("outcome") or "").strip()
    out["outcome"] = outcome if outcome in OUTCOMES else None
    status = str(d.get("status") or "").strip()
    out["status"] = status if status in STATUS else STATUS_BY_LABEL.get(status, "unread")
    if _truthy(d.get("read")) and out["status"] in ("pending", "unread", "reading"):
        out["status"] = "read"
    try:
        out["score"] = float(d["score"]) if str(d.get("score") or "").strip() else None
    except (TypeError, ValueError):
        out["score"] = None
    out["origin"] = str(d.get("origin") or "").strip()[:40] or None
    out["origin_ref"] = str(d.get("origin_ref") or "").strip()[:200] or None
    return out


# ---- files ------------------------------------------------------------------------------------------------------
def parse_markdown(text: str, name: str = "", keys: frozenset = frozenset()) -> dict:
    """A Markdown file as one article: "# title", then an optional block of "key: value" lines (Notion writes a
    page's properties this way), then the text. Without a heading the file name is the title. keys: more property names to take as part of
    that block (the columns of the export's table), so a column we do not keep is not left in the text."""
    lines = text.replace("\r\n", "\n").lstrip("﻿").split("\n")
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    item: dict = {}
    if i < len(lines) and lines[i].startswith("# "):
        item["title"] = lines[i][2:].strip()
        i += 1
    else:
        item["title"] = re.sub(r"\s+[0-9a-f]{32}$", "", Path(name).stem).strip()
    j = i
    while j < len(lines) and not lines[j].strip():
        j += 1
    props: dict = {}
    while j < len(lines):
        m = re.match(r"^([^:：\n]{1,12})[:：]\s*(.*)$", lines[j])
        if not m or not (m.group(1).strip() in FIELDS or m.group(1).strip() in FIELDS.values() or m.group(1).strip() in keys):
            break
        props[m.group(1).strip()] = m.group(2).strip()
        j += 1
    if props:
        i = j
    props.pop("标题", None), props.pop("title", None)
    item.update(props)
    item["text"] = "\n".join(lines[i:]).strip()
    m = _ID.search(Path(name).stem)
    if m:
        item["origin"], item["origin_ref"] = "notion", f"notion:{m.group(1)}"
    return item


def _key(title: str) -> str:
    return re.sub(r"\s+", " ", title or "").strip().lower()


def _members(data: bytes, depth: int = 0, budget: list[int] | None = None) -> list[tuple[str, bytes]]:
    """The .md and .csv files of an export, read in memory (a Notion export may wrap its parts in inner zips).
    Nothing is written to disk and sizes are capped: an archive is untrusted input."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ArticleError("这个压缩包打不开：请用 Notion 导出时下载的 zip 原件")
    infos = [i for i in z.infolist() if not i.is_dir()]
    budget = budget if budget is not None else [MAX_ZIP_FILES, MAX_ZIP_BYTES]   # one allowance for the whole upload,
    budget[0] -= len(infos)                                                     # inner archives included
    budget[1] -= sum(i.file_size for i in infos)
    if budget[0] < 0 or budget[1] < 0:
        raise ArticleError("压缩包太大：请只导出文章库这一个数据库")
    out: list[tuple[str, bytes]] = []
    for i in infos:
        low = i.filename.lower()
        if low.endswith((".md", ".csv")):
            out.append((i.filename, z.read(i)))
        elif low.endswith(".zip") and depth < 2:
            out += _members(z.read(i), depth + 1, budget)
    return out


def parse_notion_export(data: bytes) -> list[dict]:
    """Every page of an exported database: properties from the CSV (the "_all" one when there are two), text
    from the page's .md, matched by title. A page whose text is missing is still listed, with empty text."""
    files = _members(data)
    tables = sorted((name for name, _ in files if name.lower().endswith(".csv")), key=lambda n: (not n.lower().endswith("_all.csv"), len(n)))
    try:
        table = list(csv.DictReader(io.StringIO(dict(files)[tables[0]].decode("utf-8-sig", "replace")))) if tables else []
    except csv.Error:
        raise ArticleError("导出包里的 CSV 读不出来：请重新从 Notion 导出")
    keys = frozenset((k or "").strip() for k in (table[0] if table else {}))
    pages = [parse_markdown(raw.decode("utf-8", "replace"), name, keys) for name, raw in files if name.lower().endswith(".md")]
    by_title: dict[str, list[dict]] = {}
    for p in pages:
        by_title.setdefault(_key(p["title"]), []).append(p)
    if not tables:
        return pages
    out, used = [], set()
    for row in table:
        row = {k.strip(): v.strip() for k, v in row.items() if isinstance(k, str) and isinstance(v, str)}
        title = row.get("标题") or row.get("Name") or row.get("title") or ""
        if not title:
            continue
        page = next((p for p in by_title.get(_key(title), []) if id(p) not in used), None)
        if page:
            used.add(id(page))
        out.append({**(page or {}), **{k: v for k, v in row.items() if k in FIELDS and v}, "title": title,
                    "text": (page or {}).get("text", "")})
    out += [p for p in pages if id(p) not in used and p.get("text")]   # a page the table does not list
    return out


def parse_upload(name: str, data: bytes) -> list[dict]:
    low = (name or "").lower()
    if low.endswith(".zip"):
        items = parse_notion_export(data)
    elif low.endswith((".md", ".markdown", ".txt")):
        items = [parse_markdown(data.decode("utf-8", "replace"), name)]
    elif low.endswith(".json"):
        try:
            body = json.loads(data.decode("utf-8-sig"))
        except ValueError:
            raise ArticleError("这个 JSON 文件读不出来")
        items = body.get("articles") if isinstance(body, dict) else body
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            raise ArticleError("JSON 里要是一组文章：[{\"title\": …, \"text\": …}]")
    else:
        raise ArticleError("支持 Notion 导出的 zip、单篇的 .md / .txt，或一组文章的 .json")
    if len(items) > MAX_ITEMS:
        raise ArticleError(f"一次最多导入 {MAX_ITEMS} 篇")
    return items


# ---- records ----------------------------------------------------------------------------------------------------
def action_items(text: str | None) -> list[dict]:
    """The next steps of an article one by one: "1) … 2) …" numbering, else one per line. Each has a key made
    from its own words, so a task made from it is still found after the list is reordered."""
    text = (text or "").strip()
    if not text:
        return []
    # numbered steps count only when the numbers run 1, 2, 3 …: "预算 10) 元" or "RFC 12." is not a list
    found = re.finditer(r"(?:^|(?<=[\s；;。，,：:？?！!]))\s*(?:(\d{1,2})[)）]|[（(](\d{1,2})[)）]|(\d{1,2})[.、](?!\d))\s*", text)
    marks = []
    for m in found:                       # a number out of turn ("（1）" inside step 3) is part of the text
        if int(next(g for g in m.groups() if g)) == len(marks) + 1:
            marks.append(m)
    if len(marks) >= 2:
        lead = text[:marks[0].start()].strip()
        parts = ([] if lead.endswith(("：", ":")) else [lead]) + [
            text[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(text))] for i, m in enumerate(marks)]
    else:
        parts = [re.sub(r"^\s*[-*•]\s+", "", x) for x in text.splitlines()]
    out, seen = [], set()
    for x in parts:
        x = x.strip().strip("；;").strip()
        key = hashlib.sha256(_key(x).encode("utf-8")).hexdigest()[:12]
        if x and key not in seen:
            seen.add(key)
            out.append({"key": key, "text": x})
    return out


def _tasks(con, book_id: int | None = None) -> dict[str, dict]:
    """Tasks made from articles' next steps, by their source_ref ("article:<book>:<key>")."""
    like = f"article:{book_id}:%" if book_id else "article:%"
    return {r["source_ref"]: dict(r) for r in con.execute(
        "SELECT t.id, t.project_id, t.status, t.source_ref, coalesce(t.deleted_at, p.deleted_at) AS deleted_at, p.name AS project "
        "FROM project_tasks t "
        "JOIN growth_projects p ON p.id=t.project_id WHERE t.source_ref LIKE ?", (like,))}


def _view(r: dict, tasks: dict[str, dict] | None = None) -> dict:
    r["kinds"], r["lenses"] = json.loads(r.get("kinds") or "[]"), json.loads(r.get("lenses") or "[]")
    r["status"] = r.get("status") or "unread"
    r["status_label"] = STATUS[r["status"]]
    ref = r.pop("origin_ref", None) or ""
    r["notion_url"] = f"https://www.notion.so/{ref[7:]}" if re.fullmatch(r"notion:[0-9a-f]{32}", ref) else None
    r["action_items"] = action_items(r.get("actions"))
    for it in r["action_items"]:
        t = (tasks or {}).get(f"article:{r['id']}:{it['key']}")
        it["task"] = {k: t[k] for k in ("id", "project_id", "project", "status")} if t and not t["deleted_at"] else None
    return r


def make_task(con, book_id: int, key: str, project_id: int) -> dict:
    """One next step of an article becomes a task of a 个人成长 project, tied to the article. Only ever on the
    learner's own click; the same step twice gives the task already made (a deleted one is put back)."""
    a = get(con, book_id)
    item = next((i for i in a["action_items"] if i["key"] == key), None)
    if not item:
        raise ArticleError("这条行动建议已经改过了，刷新后再试")
    ref = f"article:{book_id}:{key}"
    old = _tasks(con, book_id).get(ref)
    try:
        if old and not old["deleted_at"]:
            tid = old["id"]
        elif old:
            # the task was deleted, or its project was: it comes back in the project chosen now
            if not con.execute("SELECT 1 FROM growth_projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone():
                raise gs.GrowthDataError("没有这个项目")
            tid = old["id"]
            con.execute("UPDATE project_tasks SET project_id=?, deleted_at=NULL, updated_at=datetime('now') WHERE id=?", (project_id, tid))
            gs._log(con, "task", tid, "restore")
        else:
            title = item["text"] if len(item["text"]) <= 300 else item["text"][:299] + "…"
            tid = gs.add_task(con, project_id, {"title": title}, source_ref=ref, commit=False)["id"]
        gs.link(con, "book", book_id, "task", tid, "practices", note=f"来自文章《{a['title']}》的行动建议", commit=False)
        con.commit()
    except gs.GrowthDataError as e:
        con.rollback()
        raise ArticleError(str(e))
    except Exception:
        con.rollback()
        raise
    return get(con, book_id)


_SELECT = ("SELECT b.id, b.title, b.author, b.external_url AS url, b.created_at, b.page_count, m.kinds, m.lenses, m.published_on, "
           "m.collected_on, m.conclusion, m.actions, m.source_check, m.status, m.read_at, m.falsify, m.due_on, m.outcome, m.score, "
           "m.origin, m.origin_ref, m.origin_changed_at, m.deleted_at FROM books b LEFT JOIN article_meta m ON m.book_id=b.id WHERE b.source_type='article'")


def get(con, book_id: int) -> dict:
    r = con.execute(_SELECT + " AND b.id=?", (book_id,)).fetchone()
    if not r:
        raise KeyError(book_id)
    return _view(dict(r), _tasks(con, book_id))


def is_due(a: dict, today: str) -> bool:
    """A prediction whose day has come and that has no verdict yet (待观察 is not a verdict)."""
    return bool(a.get("due_on")) and a["due_on"] <= today and (a.get("outcome") or "待观察") == "待观察" and not a.get("deleted_at")


def _today(today: str | None) -> str:
    return _date(today) or datetime.now(timezone.utc).strftime("%Y-%m-%d")


def due(con, today: str | None = None) -> list[dict]:
    """Articles to check today, oldest due first: a short list for 今天 and the top of 文章."""
    day = _today(today)
    items = [_view(r) for r in rows(con.execute(_SELECT + " AND m.due_on IS NOT NULL AND m.deleted_at IS NULL ORDER BY m.due_on, b.id"))]
    return [{k: a[k] for k in ("id", "title", "author", "url", "falsify", "due_on", "outcome", "conclusion")} for a in items if is_due(a, day)]


def listing(con, q: str = "", kind: str | None = None, author: str | None = None, status: str | None = None,
            deleted: bool = False, today: str | None = None) -> dict:
    """Articles, unread first then newest. q looks in the title, author, conclusion and next steps, and in the
    text (full-text index): a text match carries the passage it was found in."""
    tasks = _tasks(con)
    items = [_view(r, tasks) for r in rows(con.execute(_SELECT + " ORDER BY b.id DESC"))]
    removed = sum(bool(a["deleted_at"]) for a in items)
    items = [a for a in items if bool(a["deleted_at"]) == deleted]
    facets = {"kinds": sorted({k for a in items for k in a["kinds"]}), "authors": sorted({a["author"] for a in items if a["author"]}),
              "status": {s: sum(a["status"] == s for a in items) for s in STATUS}, "total": len(items), "removed": removed, "due": sum(is_due(a, _today(today)) for a in items)}
    q = (q or "").strip()[:200]
    if q:
        hits: dict[int, str] = {}
        # the full-text index works in 3-grams, so a two-character word (定价, 估值) is not in it: a query with
        # such a word is looked up by reading the articles' own passages instead (hundreds of them, not the books')
        words = re.findall(r"\w+", q.lower())[:8]
        fts = ingest.fts_query(q, op="AND") if words and all(len(w) > 2 for w in words) else None
        if fts:
            found_rows = con.execute(
                "SELECT c.book_id, c.text FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid "
                "JOIN books b ON b.id=c.book_id AND b.source_type='article' "
                "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 2000", (fts,))
        elif words:
            found_rows = con.execute(
                "SELECT c.book_id, c.text FROM chunks c JOIN books b ON b.id=c.book_id AND b.source_type='article' "
                "WHERE " + " AND ".join("instr(lower(c.text), ?) > 0" for _ in words) + " ORDER BY c.book_id, c.ord", words)
        else:
            found_rows = []
        for r in found_rows:
            hits.setdefault(r["book_id"], r["text"])
        low = q.lower()
        found = []
        for a in items:
            meta = " ".join(str(a[k] or "") for k in ("title", "author", "conclusion", "actions")).lower()
            if low in meta or a["id"] in hits:
                found.append({**a, "match": None if low in meta else _snippet(hits[a["id"]], q)})
        items = found
    if kind:
        items = [a for a in items if kind in a["kinds"]]
    if author:
        items = [a for a in items if a["author"] == author]
    if status:
        items = [a for a in items if a["status"] == status]
    from .annotations import counts
    from .reader import shelf_state
    recs, reading = counts(con), shelf_state(con)
    order = {"reading": 0, "unread": 1, "pending": 2, "read": 3, "practiced": 4}
    for a in items:
        a["records"], a["reading"] = recs.get(a["id"]), reading.get(a["id"])
    items.sort(key=lambda a: (order[a["status"]], -(datetime.strptime(a["collected_on"], "%Y-%m-%d").toordinal() if a["collected_on"] else 0), -a["id"]))
    return {"items": items, "facets": facets, "status_labels": STATUS, "outcomes": list(OUTCOMES)}


def _snippet(text: str, q: str, size: int = 90) -> str:
    low, at = text.lower(), -1
    for word in [q] + q.split():
        at = low.find(word.lower())
        if at >= 0:
            break
    a = max(0, at - size // 2) if at >= 0 else 0
    return ("…" if a else "") + re.sub(r"\s+", " ", text[a:a + size * 2]).strip() + ("…" if a + size * 2 < len(text) else "")


_META = ("kinds", "lenses", "published_on", "collected_on", "conclusion", "actions", "source_check", "falsify", "due_on",
         "outcome", "score", "origin", "origin_ref")


def _write_meta(con, book_id: int, a: dict, fresh: bool) -> bool:
    """Files an article. On a row that exists only fields that are still empty are filled (an import never
    replaces what is there), and the reading status is left alone."""
    vals = {k: (json.dumps(a[k], ensure_ascii=False) if k in ("kinds", "lenses") else a.get(k)) for k in _META}
    if fresh:
        con.execute(f"INSERT INTO article_meta(book_id, status, read_at, {', '.join(_META)}) VALUES (?,?,?,{','.join('?' * len(_META))})",
                    (book_id, a["status"], datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if a["status"] in ("read", "practiced") else None,
                     *vals.values()))
        return False
    now = dict(con.execute("SELECT * FROM article_meta WHERE book_id=?", (book_id,)).fetchone())
    fill = {k: v for k, v in vals.items() if v not in (None, "[]") and now[k] in (None, "", "[]")}
    if fill:
        con.execute(f"UPDATE article_meta SET {', '.join(k + '=?' for k in fill)}, updated_at=datetime('now') WHERE book_id=?",
                    (*fill.values(), book_id))
    return bool(fill)


def _existing(con, a: dict) -> int | None:
    if a["origin_ref"]:
        r = con.execute("SELECT book_id FROM article_meta WHERE origin_ref=?", (a["origin_ref"],)).fetchone()
        if r:
            return r[0]
    # a page that carries its own id is matched by that id or by its link, never by its title alone: two pages
    # of one export may share a title, and merging them would drop the second one's text
    found = gs.find_source(con, a["url"], None if a["origin_ref"] else a["title"])
    return found["id"] if found else None


def _not_article(con, book_id: int | None) -> bool:
    """The link belongs to a book or an episode: that source is not filed as an article (and stays deletable)."""
    return bool(book_id) and not con.execute("SELECT 1 FROM books WHERE id=? AND source_type='article'", (book_id,)).fetchone()


OTHER_SOURCE = "这个链接已经是书或听看里的一个来源，不能再当文章添加"


def save(con, data_dir: Path, raw: dict) -> dict:
    """One article in: created, or matched to the one already there (whose text is never replaced)."""
    a = clean(raw)
    if not a["title"]:
        raise ArticleError("文章要有标题")
    book_id = _existing(con, a)
    if _not_article(con, book_id):
        raise ArticleError(OTHER_SOURCE)
    created = book_id is None
    try:
        if created:
            book_id = gs.add_article(con, data_dir, title=a["title"], url=a["url"], author=a["author"], text=a["text"],
                                     match_title=not a["origin_ref"])["book_id"]
        has = con.execute("SELECT 1 FROM article_meta WHERE book_id=?", (book_id,)).fetchone()
        if a["origin_ref"] and con.execute("SELECT 1 FROM article_meta WHERE origin_ref=? AND book_id<>?", (a["origin_ref"], book_id)).fetchone():
            a["origin_ref"] = None
        filled = _write_meta(con, book_id, a, fresh=not has)
        con.commit()
    except gs.GrowthDataError as e:
        con.rollback()
        raise ArticleError(str(e))
    except Exception:
        con.rollback()
        raise
    return {"book_id": book_id, "created": created, "filled": filled and not created}


def import_items(con, data_dir: Path, items: list[dict], dry_run: bool = True) -> dict:
    """Preview (dry_run) or import. Each item is reported as new, exists (already in the library) or invalid, and
    the same article twice in one file is counted once."""
    report, seen = [], set()
    for raw in items:
        a = clean(raw)
        row = {"title": a["title"], "author": a["author"], "url": a["url"], "chars": len(a["text"]), "notes": []}
        key = a["origin_ref"] or gs._norm_url(a["url"], strict=False) or _key(a["title"])
        if not a["title"]:
            row.update(state="invalid", notes=["没有标题"])
        elif key in seen:
            row.update(state="duplicate", notes=["这个文件里出现了两次，只导入第一次"])
        else:
            seen.add(key)
            book_id = _existing(con, a)
            if _not_article(con, book_id):
                row.update(state="invalid", notes=[OTHER_SOURCE])
                report.append(row)
                continue
            row["state"] = "exists" if book_id else "new"
            if not book_id and con.execute("SELECT 1 FROM books WHERE source_type='article' AND lower(trim(title))=lower(trim(?))", (a["title"],)).fetchone():
                row["notes"].append("已有一篇同名文章，这篇会另存一篇")
            if not a["text"]:
                row["notes"].append("没有正文，只会记下标题和属性")
            if not a["url"]:
                row["notes"].append("没有原文链接")
            if len(a["text"]) > MAX_TEXT and not book_id:
                row.update(state="invalid", notes=["正文太长，导不进来"])
                report.append(row)
                continue
            if book_id and con.execute("SELECT 1 FROM article_meta WHERE book_id=? AND deleted_at IS NOT NULL", (book_id,)).fetchone():
                row["notes"].append("之前从列表里移除过，导入不会把它放回来")
            if not dry_run:
                row["book_id"] = save(con, data_dir, raw)["book_id"]
        report.append(row)
    count = lambda s: sum(r["state"] == s for r in report)
    return {"dry_run": dry_run, "total": len(report), "new": count("new"), "exists": count("exists"),
            "invalid": count("invalid"), "duplicate": count("duplicate"), "items": report}


def update(con, book_id: int, changes: dict) -> dict:
    """The learner's own filing of an article: status, kinds, lenses, dates, conclusion, next steps, outcome."""
    get(con, book_id)
    allowed = {"status", "kinds", "lenses", "published_on", "collected_on", "conclusion", "actions", "source_check",
               "falsify", "due_on", "outcome"}
    bad = set(changes) - allowed
    if bad:
        raise ArticleError(f"不能改这些：{sorted(bad)}")
    if any((isinstance(v, dict) or isinstance(v, list) != (k in ("kinds", "lenses"))) and v is not None for k, v in changes.items()):
        raise ArticleError("类型和分析视角是列表，其余是一段文字")
    if "status" in changes and changes["status"] not in STATUS:
        raise ArticleError(f"阅读状态只能是 {list(STATUS)}")
    for k in ("published_on", "collected_on", "due_on"):
        if changes.get(k) and not _date(changes[k]):
            raise ArticleError("日期要写成 2026-12-08 这样")
    if changes.get("source_check") and changes["source_check"] not in SOURCE_CHECKS:
        raise ArticleError(f"原文核对只能是 {list(SOURCE_CHECKS)}")
    if changes.get("outcome") and changes["outcome"] not in OUTCOMES:
        raise ArticleError(f"预测结果只能是 {list(OUTCOMES)}")
    if not con.execute("SELECT 1 FROM article_meta WHERE book_id=?", (book_id,)).fetchone():
        con.execute("INSERT INTO article_meta(book_id) VALUES (?)", (book_id,))
    sets: dict = {}
    for k, v in changes.items():
        if k in ("kinds", "lenses"):
            sets[k] = json.dumps(_list(v), ensure_ascii=False)
        elif k in ("published_on", "collected_on", "due_on"):
            sets[k] = _date(v)
        elif k == "status":
            sets[k] = v
            sets["read_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if v in ("read", "practiced") else None
        else:
            sets[k] = str(v).strip()[:4000] if v not in (None, "") else None
    if sets:
        con.execute(f"UPDATE article_meta SET {', '.join(k + '=?' for k in sets)}, updated_at=datetime('now') WHERE book_id=?",
                    (*sets.values(), book_id))
    con.commit()
    return get(con, book_id)


def seen_change(con, book_id: int) -> dict:
    """The reader has seen that the Notion page's text changed: the mark goes until it changes again."""
    get(con, book_id)
    con.execute("UPDATE article_meta SET origin_changed_at=NULL WHERE book_id=?", (book_id,))
    con.commit()
    return get(con, book_id)


def set_deleted(con, book_id: int, on: bool) -> dict:
    """Takes an article off the list (or puts it back). The text, highlights and notes stay."""
    get(con, book_id)
    if not con.execute("SELECT 1 FROM article_meta WHERE book_id=?", (book_id,)).fetchone():
        con.execute("INSERT INTO article_meta(book_id) VALUES (?)", (book_id,))
    con.execute("UPDATE article_meta SET deleted_at=CASE WHEN ? THEN datetime('now') END, updated_at=datetime('now') WHERE book_id=?",
                (on, book_id))
    con.commit()
    return get(con, book_id)
