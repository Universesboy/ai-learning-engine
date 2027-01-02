"""Background processing pipeline: one job per imported book, 12 stages with their own status.

    1 upload  2 validate  3 extract  4 structure  5 segment  6 chunk      (free, seconds)
    7 knowledge  8 classify                                                (model calls, parallel per chapter)
    9 embed  10 graph  11 materials                                        (Phase 4 / on demand)
    12 complete (quality checks)

Design (cross-checked against Huey/RQ-style queues, see the 2.0 audit): job and stage state live in
SQLite, so a page reload or a restart picks up where processing stopped. Work runs on threads inside the
web process — no separate worker to start on Windows. Stages 1-6 always run; the model stages wait for
the learner to confirm the cost estimate unless the job was started with auto_map. Chapters are mapped
in parallel; a failed chapter is retried on its own and never restarts the book. Each chapter becomes
studyable as soon as its own map is done.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from pypdf import PdfReader

from . import feedback, ingest, knowledge
from .db import j, rows

log = logging.getLogger("lengine.pipeline")

STAGES = [
    ("upload", "文件上传"), ("validate", "文件校验"), ("extract", "文本提取"), ("structure", "结构识别"),
    ("segment", "章节切分"), ("chunk", "内容分块"), ("knowledge", "知识提取"), ("classify", "知识分类与去重"),
    ("embed", "向量化"), ("graph", "知识图谱整合"), ("materials", "学习材料"), ("complete", "处理完成"),
]
LATER = {"materials": "学习时按需生成"}
LINK_STAGES = [("embed", "向量化"), ("summaries", "章节要点"), ("relations", "关系发现"), ("complete", "完成")]
TRANSLATE_STAGES = [("translate", "中英双语翻译"), ("build", "生成双语书"), ("complete", "完成")]
SUMMARY_USD = 0.003       # Haiku 5.5 per chapter summary (measured scale: ~9k tokens in, ~1.2k out)
PAIRS_PER_CONCEPT = 2.2   # judged candidate pairs per new concept (思考，快与慢: 915 pairs / 428 concepts)
MAP_WORKERS = 5
MAX_ATTEMPTS = 3
RETRY_DELAY = 2.0  # seconds, grows with each attempt
LOOP_RETRY = 5.0  # seconds before the job thread tries the database again after an error

# Cost model measured on 思考，快与慢 (Sonnet 5.5 knowledge maps, 2026-11-27): input tokens ≈ CJK characters
# + other characters / 4, plus ~1.2k tokens of instructions; ~2.7k output tokens per chapter.
SONNET_IN, SONNET_OUT = 2.0, 10.0


def estimate_tokens(text: str) -> int:
    cjk = sum(1 for ch in text if "㐀" <= ch <= "鿿")
    return int(cjk + (len(text) - cjk) / 4)


def estimate_map_cost(con, book_id: int, chapter_ids: list[int] | None = None) -> dict:
    sql = "SELECT id FROM chapters WHERE book_id=? AND map_status IN ('pending','failed')"
    ids = chapter_ids or [r["id"] for r in con.execute(sql, (book_id,))]
    tin = tout = 0
    for cid in ids:
        text = "".join(r["text"] for r in con.execute("SELECT text FROM chunks WHERE chapter_id=?", (cid,)))
        tin += min(estimate_tokens(text), 90000) + 1200
        tout += 2700
    map_usd = (tin * SONNET_IN + tout * SONNET_OUT) / 1e6
    from .relations import BATCH
    link_usd = len(ids) * SUMMARY_USD + len(ids) * 11 * PAIRS_PER_CONCEPT / BATCH * 0.0023  # Haiku per relation call, measured
    return {"chapters": len(ids), "input_tokens": tin, "output_tokens": tout, "map_usd": round(map_usd, 2),
            "link_usd": round(link_usd, 2), "usd": round(map_usd + link_usd, 2)}



_PLACEHOLDER_TITLES = {"unknown", "untitled", "未知", "无标题"}


def epub_title(own: str | None, current: str | None, path) -> str | None:
    """The EPUB's own title, when the book's title is still just its file name (what the upload page sends).
    A title the learner typed is kept; an empty or placeholder title in the EPUB is ignored."""
    own = re.sub(r"\s+", " ", own or "").strip()[:200]
    if not own or own.lower() in _PLACEHOLDER_TITLES:
        return None
    stem = Path(path).stem.strip()
    file_names = {stem, re.sub(r"-[0-9a-f]{8}$", "", stem)}   # a same-name upload is saved as name-<sha8>
    return own if (current or "").strip() in file_names or not (current or "").strip() else None

class Runner:
    """Runs queued jobs one at a time (chapters inside a job run in parallel)."""

    def __init__(self, con, llm_factory):
        self.con, self.llm_factory = con, llm_factory
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ---- public API -------------------------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            # a job interrupted by a restart continues from its last unfinished stage
            self.con.execute("UPDATE jobs SET status='queued' WHERE status='running'")
            self.con.execute("UPDATE job_stages SET status='pending' WHERE status='running'")
            self.con.execute("UPDATE chapters SET map_status='pending' WHERE map_status='running'")
            self.con.commit()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="pipeline")
            self._thread.start()

    def create_job(self, book_id: int, options: dict) -> int:
        jid = self.con.execute("INSERT INTO jobs(book_id, status, stage, options) VALUES (?,?,?,?)",
                               (book_id, "queued", "validate", j(options))).lastrowid
        self.con.executemany("INSERT INTO job_stages(job_id, stage, ord, status) VALUES (?,?,?,?)",
                             [(jid, s, i, "done" if s == "upload" else "pending") for i, (s, _) in enumerate(STAGES)])
        self.con.commit()
        self.kick()
        return jid

    def create_media_job(self, book_id: int) -> int:
        """"开始学习" on a podcast or video episode: its transcript is already chapters and timed chunks
        (stages 1-6 done at import), so the job starts at the knowledge map, already confirmed."""
        self.con.execute("UPDATE chapters SET map_status='pending', map_error=NULL WHERE book_id=? "
                         "AND map_status IN ('not_planned','failed')", (book_id,))
        est = estimate_map_cost(self.con, book_id)
        jid = self.con.execute("INSERT INTO jobs(book_id, status, stage, options, estimate_usd) VALUES (?,?,?,?,?)",
                               (book_id, "queued", "knowledge", j({"map_confirmed": True, "media": True}), est["usd"])).lastrowid
        first_model_stage = [s for s, _ in STAGES].index("knowledge")
        self.con.executemany("INSERT INTO job_stages(job_id, stage, ord, status, note) VALUES (?,?,?,?,?)",
                             [(jid, s, i, "done" if i < first_model_stage else "pending",
                               "导入字幕时已完成" if 0 < i < first_model_stage else None) for i, (s, _) in enumerate(STAGES)])
        self.con.commit()
        self.kick()
        return jid

    def confirm_map(self, job_id: int, chapter_ids: list[int] | None = None) -> None:
        """The learner accepted the estimate: run the model stages (optionally for chosen chapters only)."""
        job = self._job(job_id)
        if chapter_ids and job["kind"] != "link":
            self.con.execute(f"UPDATE chapters SET map_status='pending', map_error=NULL WHERE book_id=? AND id IN "
                             f"({','.join('?' * len(chapter_ids))})", (job["book_id"], *chapter_ids))
        elif job["kind"] != "link":
            self.con.execute("UPDATE chapters SET map_status='pending', map_error=NULL, map_attempts=0 "
                             "WHERE book_id=? AND map_status='failed'", (job["book_id"],))
        opts = json.loads(job["options"] or "{}")
        opts["map_confirmed"] = True
        for s in (("summaries", "relations", "complete") if job["kind"] == "link" else ("knowledge", "classify", "complete")):
            self._stage(job_id, s, status="pending", error=None)
        self.con.execute("UPDATE jobs SET status='queued', options=?, error=NULL, updated_at=datetime('now') WHERE id=?",
                         (j(opts), job_id))
        self.con.commit()
        self.kick()

    def retry(self, job_id: int) -> None:
        """Re-runs failed stages and failed chapters only; finished chapters are never redone."""
        self.con.execute("UPDATE job_stages SET status='pending', error=NULL WHERE job_id=? AND status='failed'", (job_id,))
        book = self._job(job_id)["book_id"]
        if self.con.execute("SELECT 1 FROM chapters WHERE book_id=? AND map_status='failed'", (book,)).fetchone():
            self.con.execute("UPDATE job_stages SET status='pending', error=NULL WHERE job_id=? "
                             "AND stage IN ('knowledge','classify','complete')", (job_id,))
        self.con.execute("UPDATE chapters SET map_status='pending', map_error=NULL, map_attempts=0 "
                         "WHERE book_id=? AND map_status='failed'", (book,))
        self.con.execute("UPDATE jobs SET status='queued', error=NULL, updated_at=datetime('now') WHERE id=?", (job_id,))
        self.con.commit()
        self.kick()

    def reprocess(self, book_id: int, reocr: bool = False, force: bool = False) -> int:
        """Rebuilds a book from its PDF with the current import code (old imports, fixed structure rules)."""
        if self.con.execute("SELECT 1 FROM jobs WHERE book_id=? AND status IN ('queued','running')", (book_id,)).fetchone():
            raise ValueError("这本书正在处理中")
        if translating_from(self.con, book_id):
            raise ValueError("这本书的双语版还在生成（或等待重试），完成或删除那本双语书后再重新处理")
        if self.con.execute("SELECT 1 FROM jobs WHERE kind='translate' AND book_id=? AND status IN ('queued','running','failed')",
                            (book_id,)).fetchone():
            raise ValueError("这本双语书还没生成完：请在处理面板里从失败的步骤继续，或删除后重新生成")
        n = learning_history(self.con, book_id)
        if n and not force:
            raise ValueError(f"这本书已有 {n} 条学习记录，重新处理会删除它们")
        self.con.execute("UPDATE jobs SET status='superseded' WHERE book_id=? AND status IN ('waiting','failed','partial')", (book_id,))
        clear_book(self.con, book_id, keep_pages=not reocr)
        self.con.execute("UPDATE books SET status='processing', updated_at=datetime('now') WHERE id=?", (book_id,))
        self.con.commit()
        return self.create_job(book_id, {"reprocess": True})

    def kick(self) -> None:
        self._wake.set()

    # ---- loop -------------------------------------------------------------------------------------
    def _loop(self) -> None:
        while True:
            try:
                job = self.con.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            except Exception:  # e.g. the database is locked: this thread must outlive it, or no job runs until a restart
                log.exception("reading the job queue")
                self._release()
                time.sleep(LOOP_RETRY)
                continue
            if not job:
                self._wake.wait(timeout=30)
                self._wake.clear()
                continue
            try:
                self._run(dict(job))
            except Exception as e:  # recorded on the job; never kills the loop
                log.exception("job %s failed", job["id"])
                self._record_failure(job["id"], f"{type(e).__name__}: {e}"[:500])

    def _record_failure(self, job_id: int, error: str) -> None:
        """Waits for a database that takes no writes (no other job could run either): a job left at 'running' would be
        picked up by nobody and keep the container awake. Later tries leave a job alone that was queued again meanwhile."""
        error = error.encode("utf-8", "replace").decode("utf-8")  # a lone surrogate could never be stored
        unchanged = ""
        while True:
            self._release()
            try:
                self.con.execute("UPDATE jobs SET status='failed', error=?, updated_at=datetime('now') WHERE id=?" + unchanged,
                                 (error, job_id))
                self.con.commit()
                return
            except sqlite3.OperationalError:
                log.exception("recording the failure of job %s", job_id)
                unchanged = " AND status='running'"
                time.sleep(LOOP_RETRY)
            except Exception:  # not something waiting can fix: the other jobs go on
                log.exception("recording the failure of job %s", job_id)
                self._release()
                time.sleep(LOOP_RETRY)
                return

    def _release(self) -> None:
        """Ends whatever transaction this thread still has open: half-written rows, and the write lock with them."""
        try:
            self.con.rollback()
        except Exception:
            log.exception("rollback")

    def _job(self, job_id: int) -> dict:
        return dict(self.con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def _stage(self, job_id: int, stage: str, **fields) -> None:
        if fields.get("status") == "running":
            fields.setdefault("started_at", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
        if fields.get("status") in ("done", "failed", "skipped"):
            fields.setdefault("finished_at", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
        sets = ", ".join(f"{k}=?" for k in fields)
        self.con.execute(f"UPDATE job_stages SET {sets} WHERE job_id=? AND stage=?", (*fields.values(), job_id, stage))
        if fields.get("status") == "running":
            self.con.execute("UPDATE jobs SET stage=?, updated_at=datetime('now') WHERE id=?", (stage, job_id))
        self.con.commit()

    def _append_to_collection(self, jid: int, book_id: int, target: int) -> int:
        """The upload belongs to a collection: its chapters join the collection and this job continues there."""
        from . import shelf
        if not self.con.execute("SELECT 1 FROM books WHERE id=?", (target,)).fetchone():
            log.warning("job %s: collection %s is gone, keeping book %s on its own", jid, target, book_id)
            return book_id
        # an older import of the collection that still waits for confirmation is covered by this one
        try:
            self.con.execute("UPDATE jobs SET status='superseded' WHERE book_id=? AND id<>? AND status='waiting'",
                             (target, jid))
            self.con.execute("UPDATE jobs SET book_id=? WHERE id=?", (target, jid))
            report = shelf.merge_books(self.con, target, [book_id], commit=False)
        except Exception:
            self.con.rollback()  # all or nothing: never half a book in the collection
            raise
        n = report["merged"][0]["chapters"] if report["merged"] else 0
        self._stage(jid, "chunk", note=f"已追加到合集：新增 {n} 章")
        self.con.commit()
        return target

    def _suggest_category(self, book_id: int) -> None:
        """One cheap model call (~$0.001) for a category suggestion; never blocks or fails the import."""
        from . import shelf
        try:
            shelf.suggest_category(self.con, self.llm_factory(), book_id)
        except Exception as e:
            log.warning("category suggestion for book %s failed: %s", book_id, e)

    def _status(self, job_id: int, stage: str) -> str:
        return self.con.execute("SELECT status FROM job_stages WHERE job_id=? AND stage=?", (job_id, stage)).fetchone()[0]

    def _run(self, job: dict) -> None:
        if job["kind"] == "link":
            return self._run_link(job)
        if job["kind"] == "translate":
            return self._run_translate(job)
        jid, book_id = job["id"], job["book_id"]
        opts = json.loads(job["options"] or "{}")
        self.con.execute("UPDATE jobs SET status='running', updated_at=datetime('now') WHERE id=?", (jid,))
        self.con.commit()
        book = dict(self.con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
        path = book["source_path"]

        def step(stage, fn):
            if self._status(jid, stage) in ("done", "skipped"):
                return True
            self._stage(jid, stage, status="running", error=None, note=None)
            try:
                note = fn()
                self._stage(jid, stage, status="done", note=note)
                return True
            except Exception as e:
                self._release()
                self._stage(jid, stage, status="failed", error=f"{type(e).__name__}: {e}"[:500])
                log.error("stage %s of job %s: %s", stage, jid, traceback.format_exc())
                self.con.execute("UPDATE jobs SET status='failed', error=?, updated_at=datetime('now') WHERE id=?",
                                 (f"{dict(STAGES)[stage]}失败：{e}"[:500], jid))
                self.con.commit()
                return False

        state: dict = {}

        text_src = bool(path) and ingest.is_text_source(path)

        epub_src = bool(path) and str(path).lower().endswith(".epub")

        def epub_parts():
            if "epub" not in state:
                from . import epub
                b = epub.read(path)
                state["epub_author"] = b.author
                state["epub_title"] = epub_title(b.title, book.get("title"), path)
                if state["epub_title"]:
                    book["title"] = state["epub_title"]
                state["epub"] = epub.structure(b, book.get("title") or "正文")
            return state["epub"]

        def validate():
            if epub_src:
                pages, chapters, _ = epub_parts()
                self.con.execute("UPDATE books SET page_count=?, status='processing', format='epub', "
                                 "author=coalesce(nullif(author, ''), ?), title=coalesce(?, title) WHERE id=?",
                                 (len(pages), state.get("epub_author") or None, state.get("epub_title"), book_id))
                return f"EPUB，{len(chapters)} 章，切成 {len(pages)} 段"
            if text_src:
                n = len(ingest.markdown_structure(ingest.read_text_source(path))[0])
                self.con.execute("UPDATE books SET page_count=?, status='processing' WHERE id=?", (n, book_id))
                return f"文本文件，切成 {n} 段"
            import pypdfium2 as pdfium
            with ingest.PDFIUM_LOCK:
                pdf = pdfium.PdfDocument(path)  # raises on a corrupt or password-protected file
                n = len(pdf)
                pdf.close()
            if n == 0:
                raise ValueError("PDF 没有页面")
            self.con.execute("UPDATE books SET page_count=?, status='processing' WHERE id=?", (n, book_id))
            return f"{n} 页"

        def extract():
            if self.con.execute("SELECT count(*) FROM pages WHERE book_id=?", (book_id,)).fetchone()[0]:
                return "已提取（复用）"
            if epub_src:
                pages, _, hrefs = epub_parts()
                self.con.executemany("INSERT OR REPLACE INTO pages(book_id, page, text, method, locator) VALUES (?,?,?,?,?)",
                                     [(book_id, i + 1, t, "epub", h) for i, (t, h) in enumerate(zip(pages, hrefs))])
                self.con.commit()
                return f"{len(pages)} 段文字，无需 OCR"
            if text_src:
                pages = [(t, "text") for t in ingest.markdown_structure(ingest.read_text_source(path))[0]]
                self.con.executemany("INSERT OR REPLACE INTO pages(book_id, page, text, method) VALUES (?,?,?,?)",
                                     [(book_id, i + 1, t, m) for i, (t, m) in enumerate(pages)])
                self.con.commit()
                return f"{len(pages)} 段文字，无需 OCR"
            def progress(done, total):
                if done % 10 == 0 or done == total:
                    self._stage(jid, "extract", done=done, total=total)
            pages = ingest.extract_pages(path, progress=progress)
            self.con.executemany("INSERT OR REPLACE INTO pages(book_id, page, text, method) VALUES (?,?,?,?)",
                                 [(book_id, i + 1, t, m) for i, (t, m) in enumerate(pages)])
            self.con.commit()
            ocr = sum(m == "ocr" for _, m in pages)
            return f"{len(pages)} 页" + (f"，其中 {ocr} 页用 OCR 识别" if ocr else "，全部为文字层，未使用 OCR")

        def page_texts():
            if "pages" not in state:
                state["pages"] = [(r["text"], r["method"]) for r in
                                  self.con.execute("SELECT text, method FROM pages WHERE book_id=? ORDER BY page", (book_id,))]
            return state["pages"]

        def structure():
            if epub_src:  # chapters follow the book's own table of contents
                state["chapters"] = epub_parts()[1]
            elif text_src:  # chapters follow the file's headings; pages were cut the same way in extract
                state["chapters"] = ingest.markdown_structure(ingest.read_text_source(path))[1]
            else:
                state["chapters"] = ingest.detect_structure(PdfReader(path), [t for t, _ in page_texts()])
            body = sum(c.kind == "body" for c in state["chapters"])
            return f"{len(state['chapters'])} 个部分，其中正文 {body} 章"

        def segment_and_chunk():
            if self.con.execute("SELECT count(*) FROM chapters WHERE book_id=?", (book_id,)).fetchone()[0]:
                return "已切分（复用）"
            if "chapters" not in state:
                structure()
            ingest.write_chapters(self.con, book_id, state["chapters"], [t for t, _ in page_texts()],
                                  clean=not (text_src or epub_src))
            if epub_src:  # a chapter opens at the EPUB document its first page came from
                self.con.execute("UPDATE chapters SET locator=(SELECT p.locator FROM pages p WHERE p.book_id=chapters.book_id "
                                 "AND p.page=chapters.page_start) WHERE book_id=?", (book_id,))
                self.con.commit()
            return f"{len(state['chapters'])} 章"

        for stage, fn in (("validate", validate), ("extract", extract), ("structure", structure)):
            if not step(stage, fn):
                return
        if not step("segment", segment_and_chunk):
            return
        n_chunks = self.con.execute("SELECT count(*) FROM chunks WHERE book_id=?", (book_id,)).fetchone()[0]
        if not step("chunk", lambda: f"{n_chunks} 个文本块，保留页码和小节标题"):
            return
        target = opts.get("append_to")
        if target and target != book_id:
            book_id = self._append_to_collection(jid, book_id, target)
        elif (book.get("source_type") or "book") == "book" and not book.get("category") and not book.get("category_suggestion"):
            self._suggest_category(book_id)

        est = estimate_map_cost(self.con, book_id)
        self.con.execute("UPDATE jobs SET estimate_usd=? WHERE id=?", (est["usd"], jid))
        if not (opts.get("auto_map") or opts.get("map_confirmed")):
            self._stage(jid, "knowledge", status="waiting",
                        note=f"等待确认：{est['chapters']} 章，预计 ${est['usd']:.2f}（知识点 ${est['map_usd']:.2f}，章节要点和跨书关联 ${est['link_usd']:.2f}）")
            self.con.execute("UPDATE jobs SET status='waiting', stage='knowledge', updated_at=datetime('now') WHERE id=?", (jid,))
            self.con.execute("UPDATE books SET status='ready' WHERE id=?", (book_id,))
            self.con.commit()
            return

        if not step("knowledge", lambda: self._map_chapters(jid, book_id)):
            return
        step("classify", lambda: self._classify(book_id))
        step("embed", lambda: self._embed(jid, "embed", [book_id]))
        step("graph", lambda: self._link(jid, "graph", [book_id]))
        for s, note in LATER.items():
            if self._status(jid, s) == "pending":
                self._stage(jid, s, status="skipped", note=note)
        report = quality_report(self.con, book_id)
        self.con.execute("UPDATE jobs SET report=? WHERE id=?", (j(report), jid))
        step("complete", lambda: f"质量检查：{len(report['issues'])} 项提示")
        failed = self.con.execute("SELECT count(*) FROM chapters WHERE book_id=? AND map_status='failed'", (book_id,)).fetchone()[0]
        self.con.execute("UPDATE jobs SET status=?, finished_at=datetime('now'), updated_at=datetime('now'), error=? WHERE id=?",
                         ("partial" if failed else "done", f"{failed} 章知识提取失败，可单独重试" if failed else None, jid))
        self.con.execute("UPDATE books SET status='ready', updated_at=datetime('now') WHERE id=?", (book_id,))
        self.con.commit()

    # ---- stages with real work --------------------------------------------------------------------
    def _map_chapters(self, jid: int, book_id: int) -> str:
        todo = rows(self.con.execute("SELECT id, title FROM chapters WHERE book_id=? AND map_status='pending' ORDER BY ord", (book_id,)))
        planned = self.con.execute("SELECT count(*) FROM chapters WHERE book_id=? AND map_status NOT IN ('not_planned')",
                                   (book_id,)).fetchone()[0]
        done = lambda: self.con.execute("SELECT count(*) FROM chapters WHERE book_id=? AND map_status='done'", (book_id,)).fetchone()[0]
        self._stage(jid, "knowledge", done=done(), total=planned)
        if not todo:
            return f"{done()} / {planned} 章"
        llm = self.llm_factory()

        def one(ch):
            self.con.execute("UPDATE chapters SET map_status='running', map_attempts=map_attempts+1 WHERE id=?", (ch["id"],))
            self.con.commit()
            last = None
            for attempt in range(MAX_ATTEMPTS):
                try:
                    knowledge.build_chapter_map(self.con, llm, ch["id"])
                    self.con.execute("UPDATE chapters SET map_status='done', map_error=NULL WHERE id=?", (ch["id"],))
                    self.con.commit()
                    return True
                except Exception as e:
                    last = e
                    if attempt + 1 < MAX_ATTEMPTS:
                        time.sleep(RETRY_DELAY * (attempt + 1))
            self.con.execute("UPDATE chapters SET map_status='failed', map_error=? WHERE id=?", (str(last)[:300], ch["id"]))
            self.con.commit()
            return False

        with ThreadPoolExecutor(max_workers=MAP_WORKERS) as pool:
            for f in as_completed([pool.submit(one, ch) for ch in todo]):
                f.result()
                self._stage(jid, "knowledge", done=done())
        failed = self.con.execute("SELECT count(*) FROM chapters WHERE book_id=? AND map_status='failed'", (book_id,)).fetchone()[0]
        if failed == len(todo):
            raise RuntimeError(f"全部 {failed} 章失败，请检查 API Key 或网络")
        return f"{done()} / {planned} 章" + (f"，{failed} 章失败可重试" if failed else "")

    # ---- Phase 4: embeddings, chapter summaries, relations -----------------------------------------
    def create_link_job(self, book_ids: list[int], auto: bool = False) -> int:
        """Links existing books: embed (free), then wait for the cost OK, then summaries and relations."""
        jid = self.con.execute("INSERT INTO jobs(book_id, kind, status, stage, options) VALUES (?,?,?,?,?)",
                               (book_ids[0] if len(book_ids) == 1 else None, "link", "queued", "embed",
                                j({"book_ids": book_ids, "map_confirmed": auto}))).lastrowid
        self.con.executemany("INSERT INTO job_stages(job_id, stage, ord, status) VALUES (?,?,?,?)",
                             [(jid, st, i, "pending") for i, (st, _) in enumerate(LINK_STAGES)])
        self.con.commit()
        self.kick()
        return jid

    def _embed(self, jid: int, stage: str, book_ids: list[int]) -> str:
        from . import embed
        n = 0
        for b in book_ids:
            n += embed.index_book(self.con, b, progress=lambda d, t: self._stage(jid, stage, done=d, total=t))["embedded"]
        total = self.con.execute(f"SELECT count(*) FROM concepts WHERE book_id IN ({','.join('?' * len(book_ids))})",
                                 book_ids).fetchone()[0]
        return f"{total} 个知识点已向量化（本次新增 {n}），在本机计算，不花钱"

    def link_estimate(self, book_ids: list[int]) -> dict:
        from . import relations
        q = ",".join("?" * len(book_ids))
        todo = self.con.execute(f"SELECT count(*) FROM chapters WHERE book_id IN ({q}) AND map_built_at IS NOT NULL "
                                f"AND summary IS NULL", book_ids).fetchone()[0]
        rel = relations.estimate(self.con, book_ids)
        return {"chapters": todo, "summaries_usd": round(todo * SUMMARY_USD, 2), **{f"rel_{k}": v for k, v in rel.items()},
                "usd": round(todo * SUMMARY_USD + rel["usd"], 2)}

    def _link(self, jid: int, stage: str, book_ids: list[int]) -> str:
        """Chapter summaries for mapped chapters without one, then relation discovery for these books."""
        from . import embed, relations
        llm = self.llm_factory()
        q = ",".join("?" * len(book_ids))
        chs = [r[0] for r in self.con.execute(f"SELECT id FROM chapters WHERE book_id IN ({q}) AND map_built_at IS NOT NULL "
                                              f"AND summary IS NULL ORDER BY book_id, ord", book_ids)]
        failed = 0
        def summ(cid):
            try:
                knowledge.summarize_chapter(self.con, llm, cid)
                return True
            except Exception:
                log.exception("summary of chapter %s", cid)
                return False
        with ThreadPoolExecutor(max_workers=MAP_WORKERS) as pool:
            for k, ok in enumerate(pool.map(summ, chs), start=1):
                failed += not ok
                self._stage(jid, stage, done=k, total=len(chs), note=f"章节要点 {k} / {len(chs)}")
        for b in book_ids:  # chapter summaries get vectors too (for the topic-level graph and questions)
            embed.index_book(self.con, b)
        pairs = relations.candidates(self.con, book_ids)
        self._stage(jid, stage, done=0, total=len(pairs), note=f"关系发现：{len(pairs)} 对候选")
        st = relations.judge(self.con, llm, pairs, progress=lambda d, t: self._stage(jid, stage, done=d, total=t))
        kept = sum(v for k, v in st.items() if k in relations.TYPES)
        dropped = st.get("unverified", 0)
        return (f"{len(chs) - failed} 章要点；{len(pairs)} 对候选，建立 {kept} 条关系"
                + (f"，{dropped} 条因引用核对不上被丢弃" if dropped else "") + (f"；{failed} 章要点失败" if failed else ""))

    def _run_link(self, job: dict) -> None:
        jid = job["id"]
        opts = json.loads(job["options"] or "{}")
        book_ids = opts.get("book_ids") or []
        self.con.execute("UPDATE jobs SET status='running', updated_at=datetime('now') WHERE id=?", (jid,))
        self.con.commit()
        try:
            if self._status(jid, "embed") != "done":
                self._stage(jid, "embed", status="running", error=None, note=None)
                self._stage(jid, "embed", status="done", note=self._embed(jid, "embed", book_ids))
            if not opts.get("map_confirmed"):
                est = self.link_estimate(book_ids)
                self.con.execute("UPDATE jobs SET estimate_usd=?, status='waiting', stage='summaries', updated_at=datetime('now') "
                                 "WHERE id=?", (est["usd"], jid))
                self._stage(jid, "summaries", status="waiting",
                            note=f"等待确认：{est['chapters']} 章要点 + {est['rel_pairs']} 对候选关系，预计 ${est['usd']:.2f}")
                return
            for st in ("summaries", "relations"):
                if self._status(jid, st) == "done":
                    continue
                self._stage(jid, st, status="running", error=None, note=None)
            note = self._link(jid, "relations", book_ids)
            self._stage(jid, "summaries", status="done", note="见关系发现")
            self._stage(jid, "relations", status="done", note=note)
            self._stage(jid, "complete", status="done", note=note)
            self.con.execute("UPDATE jobs SET status='done', finished_at=datetime('now'), updated_at=datetime('now') WHERE id=?", (jid,))
            self.con.commit()
        except Exception as e:
            log.exception("link job %s", jid)
            self._release()
            self.con.execute("UPDATE job_stages SET status='failed', error=? WHERE job_id=? AND status='running'",
                             (f"{type(e).__name__}: {e}"[:500], jid))
            self.con.execute("UPDATE jobs SET status='failed', error=?, updated_at=datetime('now') WHERE id=?",
                             (f"建立关联失败：{e}"[:500], jid))
            self.con.commit()

    # ---- bilingual edition ------------------------------------------------------------------------
    def create_translate_job(self, source_id: int, books_dir: Path) -> tuple[int, int]:
        """A new book "<title>（中英双语）" whose job translates the source paragraph by paragraph, writes the
        Markdown file and then hands the new book to the normal import job. Returns (book_id, job_id)."""
        from . import translate
        src = self.con.execute("SELECT * FROM books WHERE id=?", (source_id,)).fetchone()
        if not src:
            raise LookupError("book not found")
        src = dict(src)
        if (src.get("kind") or "book") != "book" or (src.get("source_type") or "book") != "book":
            raise ValueError("只有单本书可以生成双语版")
        if self.con.execute("SELECT 1 FROM jobs WHERE kind='translate' AND book_id=?", (source_id,)).fetchone():
            raise ValueError("这本书本身就是双语版")
        if self.con.execute("SELECT 1 FROM jobs WHERE book_id=? AND status IN ('queued','running')", (source_id,)).fetchone():
            raise ValueError("这本书还在导入，导入完成后再生成双语版")
        busy = translating_from(self.con, source_id)
        if busy:
            raise ValueError(f"这本书的双语版已经在生成中（书 {busy}）")
        if not translate.sections(self.con, source_id):
            raise ValueError("这本书没有可翻译的正文")
        stem = re.sub(r"[^\w\-]+", "-", Path(src.get("source_path") or f"book-{source_id}").stem).strip("-")[:80] or f"book-{source_id}"
        dest = books_dir / f"{stem}-bilingual.md"
        n = 2
        while dest.exists() or self.con.execute("SELECT 1 FROM books WHERE source_path=?", (str(dest),)).fetchone():
            dest, n = books_dir / f"{stem}-bilingual-{n}.md", n + 1
        model = translate.model_name()
        book_id = self.con.execute(
            "INSERT INTO books(title, source_path, domain, license, author, category, status, format) VALUES (?,?,?,?,?,?,?,?)",
            (f"{src['title']}（中英双语）", str(dest), src.get("domain") or "general", src.get("license"),
             src.get("author"), src.get("category"), "processing", "md")).lastrowid
        jid = self.con.execute("INSERT INTO jobs(book_id, kind, status, stage, options, estimate_usd) VALUES (?,?,?,?,?,?)",
                               (book_id, "translate", "queued", "translate",
                                j({"source": source_id, "model": model}), translate.estimate(self.con, source_id)["usd"])).lastrowid
        self.con.executemany("INSERT INTO job_stages(job_id, stage, ord, status) VALUES (?,?,?,?)",
                             [(jid, st, i, "pending") for i, (st, _) in enumerate(TRANSLATE_STAGES)])
        self.con.commit()
        self.kick()
        return book_id, jid

    def _run_translate(self, job: dict) -> None:
        from . import translate
        jid, book_id = job["id"], job["book_id"]
        opts = json.loads(job["options"] or "{}")
        src = opts["source"]
        self.con.execute("UPDATE jobs SET status='running', updated_at=datetime('now') WHERE id=?", (jid,))
        self.con.commit()
        try:
            if self._status(jid, "translate") != "done":
                self._stage(jid, "translate", status="running", error=None, note=None)
                llm = self.llm_factory()
                res = translate.translate(self.con, llm, src, progress=lambda d, t: self._stage(jid, "translate", done=d, total=t),
                                          usage_book=book_id)
                if res["failed"]:
                    raise RuntimeError(f"{res['failed']} / {res['batches']} 批翻译失败，可以从失败的步骤继续，已译的不会重译")
                opts["model"] = res["model"]
                self.con.execute("UPDATE jobs SET options=? WHERE id=?", (j(opts), jid))
                self._stage(jid, "translate", status="done", note=f"{res['batches']} 批，模型 {res['model']}")
            if self._status(jid, "build") != "done":
                self._stage(jid, "build", status="running", error=None, note=None)
                book = dict(self.con.execute("SELECT title, source_path FROM books WHERE id=?", (book_id,)).fetchone())
                text = translate.markdown(self.con, src, opts.get("model") or translate.model_name(), book["title"])
                dest = Path(book["source_path"])
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
                import hashlib
                self.con.execute("UPDATE books SET file_sha256=? WHERE id=?",
                                 (hashlib.sha256(dest.read_bytes()).hexdigest(), book_id))
                self._stage(jid, "build", status="done", note=f"{len(text):,} 字符的双语 Markdown")
            # chapters, search and the reader, like any uploaded Markdown book. The import job is created before
            # this one is marked done, and only once, so a restart in between neither loses nor doubles it.
            if not self.con.execute("SELECT 1 FROM jobs WHERE book_id=? AND kind='ingest' AND id>?", (book_id, jid)).fetchone():
                self.create_job(book_id, {})
            self._stage(jid, "complete", status="done", note="已交给导入流程识别章节")
            self.con.execute("UPDATE jobs SET status='done', finished_at=datetime('now'), updated_at=datetime('now') WHERE id=?", (jid,))
            self.con.commit()
        except Exception as e:
            log.exception("translate job %s", jid)
            self._release()
            self.con.execute("UPDATE job_stages SET status='failed', error=? WHERE job_id=? AND status='running'",
                             (f"{type(e).__name__}: {e}"[:500], jid))
            self.con.execute("UPDATE jobs SET status='failed', error=?, updated_at=datetime('now') WHERE id=?",
                             (f"生成双语版失败：{e}"[:500], jid))
            self.con.commit()

    def _classify(self, book_id: int) -> str:
        dups = duplicate_concepts(self.con, book_id)
        return f"知识点类型已校验；发现 {len(dups)} 组可能重复的知识点" if dups else "知识点类型已校验，未发现重复"


def learning_history(con, book_id: int) -> int:
    """Attempts, review cards, lessons and visuals on this book's concepts: never thrown away silently."""
    q = "SELECT count(*) FROM {t} WHERE concept_id IN (SELECT id FROM concepts WHERE book_id=?)"
    return sum(con.execute(q.format(t=t), (book_id,)).fetchone()[0] for t in ("attempts", "cards", "sessions", "artifacts"))


def clear_book(con, book_id: int, keep_pages: bool = True) -> None:
    """Removes everything derived from the PDF (structure, chunks, concepts, links) so it can be rebuilt."""
    concept_ids = "SELECT id FROM concepts WHERE book_id=?"
    con.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE book_id=?)", (book_id,))
    con.execute("DELETE FROM vectors WHERE kind='chunk' AND owner_id IN (SELECT id FROM chunks WHERE book_id=?)", (book_id,))
    con.execute(f"DELETE FROM vectors WHERE kind='concept' AND owner_id IN ({concept_ids})", (book_id,))
    for t, cols in (("prerequisites", ("concept_id", "requires_id")), ("relations", ("source_id", "target_id")),
                    ("relation_checks", ("a", "b"))):
        for col in cols:
            con.execute(f"DELETE FROM {t} WHERE {col} IN ({concept_ids})", (book_id,))
    for t in ("questions", "attempts", "cards", "sessions", "artifacts"):
        con.execute(f"DELETE FROM {t} WHERE concept_id IN ({concept_ids})", (book_id,))
    feedback.prune(con)
    for t in ("concepts", "chunks", "chapters"):
        con.execute(f"DELETE FROM {t} WHERE book_id=?", (book_id,))
    if not keep_pages:
        con.execute("DELETE FROM pages WHERE book_id=?", (book_id,))
    con.commit()


def duplicate_concepts(con, book_id: int) -> list[list[dict]]:
    """Same (normalised) name in different chapters: flagged for review, never merged automatically."""
    import re
    groups: dict[str, list[dict]] = {}
    for c in rows(con.execute("SELECT c.id, c.name, ch.title chapter FROM concepts c JOIN chapters ch ON ch.id=c.chapter_id "
                              "WHERE c.book_id=?", (book_id,))):
        key = re.sub(r"[\s（）()“”\"'：:，,、—\-]", "", c["name"]).lower()
        groups.setdefault(key, []).append(c)
    return [g for g in groups.values() if len({c["chapter"] for c in g}) > 1]


def quality_report(con, book_id: int) -> dict:
    """Basic checks after processing: page coverage, OCR, empty chapters, citations, duplicates."""
    issues: list[dict] = []
    chs = rows(con.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY page_start", (book_id,)))
    n_pages = con.execute("SELECT page_count FROM books WHERE id=?", (book_id,)).fetchone()[0] or 0
    for a, b in zip(chs, chs[1:]):
        if b["page_start"] > a["page_end"] + 1:
            issues.append({"level": "warn", "text": f"第 {a['page_end'] + 1}–{b['page_start'] - 1} 页不属于任何章节"})
        if b["page_start"] <= a["page_end"]:
            issues.append({"level": "warn", "text": f"「{a['title']}」与「{b['title']}」页码重叠"})
    if chs and chs[0]["page_start"] > 1:
        issues.append({"level": "info", "text": f"第 1–{chs[0]['page_start'] - 1} 页是封面或目录，未纳入章节"})
    empty_pages = con.execute("SELECT count(*) FROM pages WHERE book_id=? AND length(trim(text)) < 15", (book_id,)).fetchone()[0]
    if n_pages and empty_pages > n_pages * 0.1:
        issues.append({"level": "warn", "text": f"{empty_pages} 页几乎没有文字，可能是扫描页且 OCR 未能识别"})
    for ch in chs:
        if ch["map_status"] == "done" and not con.execute("SELECT 1 FROM concepts WHERE chapter_id=?", (ch["id"],)).fetchone():
            issues.append({"level": "warn", "text": f"「{ch['title']}」没有提取到知识点"})
        if ch["map_status"] == "failed":
            issues.append({"level": "error", "text": f"「{ch['title']}」知识提取失败：{ch['map_error'] or ''}"[:200]})
    bad = con.execute("SELECT count(*) FROM concepts c JOIN chapters ch ON ch.id=c.chapter_id WHERE c.book_id=? "
                      "AND (c.pages IS NULL OR c.pages='[]')", (book_id,)).fetchone()[0]
    if bad:
        issues.append({"level": "warn", "text": f"{bad} 个知识点没有原文页码"})
    dups = duplicate_concepts(con, book_id)
    if dups:
        issues.append({"level": "info", "text": f"{len(dups)} 组同名知识点出现在不同章节（保留，供你判断是否同一概念）",
                       "items": [[f"{c['name']}（{c['chapter']}）" for c in g] for g in dups[:20]]})
    kinds: dict[str, int] = {}
    for ch in chs:
        kinds[ch["kind"] or "body"] = kinds.get(ch["kind"] or "body", 0) + 1
    return {"issues": issues, "chapters": len(chs), "kinds": kinds, "pages": n_pages,
            "ocr_pages": con.execute("SELECT count(*) FROM pages WHERE book_id=? AND method='ocr'", (book_id,)).fetchone()[0]}


def translating_from(con, source_id: int) -> int | None:
    """The bilingual book still being made from this book (its job queued, running or failed), if any."""
    r = con.execute("SELECT book_id FROM jobs WHERE kind='translate' AND status IN ('queued','running','failed') "
                    "AND json_extract(options, '$.source')=?", (source_id,)).fetchone()
    return r[0] if r else None


def job_view(con, job_id: int) -> dict:
    job = dict(con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    stages = rows(con.execute("SELECT stage, ord, status, done, total, note, error, started_at, finished_at FROM job_stages "
                              "WHERE job_id=? ORDER BY ord", (job_id,)))
    labels = {**dict(STAGES), **dict(LINK_STAGES), **dict(TRANSLATE_STAGES)}
    for s in stages:
        s["label"] = labels.get(s["stage"], s["stage"])
    chapters = rows(con.execute("SELECT id, title, kind, map_status, map_error, page_start, page_end FROM chapters "
                                "WHERE book_id=? ORDER BY ord", (job["book_id"],)))
    planned = [c for c in chapters if c["map_status"] not in ("not_planned", None)]
    weights = {"done": 1, "skipped": 1}
    progress = 0.0
    heavy = {"link": "relations", "translate": "translate"}.get(job["kind"], "knowledge")
    for s in stages:  # the model stage dominates the wall time, so it carries most of the bar
        w = 0.7 if s["stage"] == heavy else 0.3 / (len(stages) - 1)
        if s["stage"] == heavy and s["total"] and s["status"] != "done":
            progress += w * (s["done"] / s["total"])
        else:
            progress += w * weights.get(s["status"], 0)
    concepts = con.execute("SELECT count(*) FROM concepts WHERE book_id=?", (job["book_id"],)).fetchone()[0]
    return {**job, "options": json.loads(job["options"] or "{}"), "report": json.loads(job["report"] or "{}"),
            "stages": stages, "progress": round(min(progress, 1.0), 3), "concepts": concepts,
            "chapters_total": len(planned), "chapters_done": sum(c["map_status"] == "done" for c in planned),
            "chapters_failed": [c for c in chapters if c["map_status"] == "failed"],
            "chapters": chapters}
