"""Bilingual edition: paragraph pairs, cost estimate, cache on retry, split on a wrong count. Scripted model."""
import json
import re
from pathlib import Path

from tests.fake_llm import FakeLLM
from tests.test_flow import wait_job
from tests.test_pipeline import PDF, _app


class TranslatingLLM(FakeLLM):
    """Answers translate calls with "中:<English>"; can drop one paragraph or fail until healed."""
    def __init__(self, drop_when_more_than: int | None = None, fail: bool = False):
        super().__init__()
        self.drop, self.fail, self.batches = drop_when_more_than, fail, 0

    def complete(self, system, user, purpose="chat", json_mode=False):
        if purpose != "translate":
            return super().complete(system, user, purpose, json_mode)
        self.calls.append(purpose)
        self.batches += 1
        if self.fail:
            raise RuntimeError("simulated overload")
        req = json.loads(user)
        zh = ["中:" + p["en"][:40] for p in req["paragraphs"]]
        if self.drop and len(zh) > self.drop:
            zh = zh[:-1]  # a wrong count: the program must split the batch and ask again
        return json.dumps({"title": "章:" + req["chapter"], "zh": zh})


def _imported(c):
    with PDF.open("rb") as f:
        up = c.post("/api/books", files={"file": ("econ.pdf", f, "application/pdf")}).json()
    wait_job(c, up["job_id"])
    return up["book_id"]


def test_bilingual_edition_is_a_new_book_with_paragraph_pairs(tmp_path, monkeypatch):
    llm = TranslatingLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    src = _imported(c)

    est = c.get(f"/api/books/{src}/translate/estimate").json()
    assert est["paragraphs"] > 0 and est["calls"] > 0 and est["usd"] is not None and est["model"]
    assert "translate" not in llm.calls  # the estimate costs nothing

    r = c.post(f"/api/books/{src}/translate").json()
    j = wait_job(c, r["job_id"], until=("done", "failed"))
    assert j["status"] == "done", j["error"]
    assert j["kind"] == "translate" and j["progress"] == 1.0
    assert llm.batches == est["calls"]

    book = dict(api.con.execute("SELECT * FROM books WHERE id=?", (r["book_id"],)).fetchone())
    assert book["title"].endswith("（中英双语）") and book["format"] == "md"
    text = Path(book["source_path"]).read_text(encoding="utf-8")
    assert re.search(r"^# .+｜章:", text, re.M)          # chapter headings carry both titles
    pairs = re.findall(r"^(?!中:|#)(.+)\n\n中:(.+)$", text, re.M)
    assert len(pairs) > 10 and all(zh.strip() == en[:40].strip() for en, zh in pairs)

    # the new book then runs the normal import and stops at the cost confirmation, like an upload
    nj = c.get(f"/api/books/{r['book_id']}/job").json()
    nj = wait_job(c, nj["id"])
    assert nj["kind"] == "ingest" and nj["status"] == "waiting" and nj["chapters_total"] > 0
    # the source keeps its own job; a second edition while none is running is allowed
    assert c.get(f"/api/books/{src}/job").json()["kind"] == "ingest"


def test_wrong_count_is_split_and_retry_reuses_finished_batches(tmp_path, monkeypatch):
    llm = TranslatingLLM(drop_when_more_than=3)
    api, c = _app(tmp_path, monkeypatch, llm)
    src = _imported(c)
    r = c.post(f"/api/books/{src}/translate").json()
    j = wait_job(c, r["job_id"], until=("done", "failed"))
    assert j["status"] == "done", j["error"]
    text = Path(api.con.execute("SELECT source_path FROM books WHERE id=?", (r["book_id"],)).fetchone()[0]).read_text("utf-8")
    assert text.count("\n中:") > 10

    # a failed run keeps what was translated: the retry pays only for the rest
    llm2 = TranslatingLLM(fail=True)
    api._llm = llm2
    api.con.execute("DELETE FROM llm_cache WHERE key IN (SELECT key FROM llm_cache WHERE purpose='translate' LIMIT 2)")
    api.con.commit()
    r2 = c.post(f"/api/books/{src}/translate").json()
    j2 = wait_job(c, r2["job_id"], until=("done", "failed"))
    assert j2["status"] == "failed" and "2 / " in j2["error"]
    assert c.post(f"/api/books/{src}/translate").status_code == 409  # the failed one is retried, not duplicated
    llm2.fail, llm2.batches = False, 0
    c.post(f"/api/jobs/{r2['job_id']}/retry")
    assert wait_job(c, r2["job_id"], until=("done", "failed"))["status"] == "done"
    assert llm2.batches == 2


def test_translate_refuses_missing_and_unfinished_books(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, TranslatingLLM())
    assert c.post("/api/books/999/translate").status_code == 404
    assert c.get("/api/books/999/translate/estimate").status_code == 404


def test_pdf_paragraphs_rejoin_lines_and_keep_headings_and_bullets():
    from lengine.translate import _pdf_paragraphs
    text = ("FOCUS: PEOPLE, SCHOOLS, AND THE\nPOTENTIAL TO LEARN\nThe scientific literatures are volu­\nminous and we illus-\ntrate three\n"
            "16 HOW PEOPLE LEARN, EXPANDED EDITION\ndecisions.\n• First, we focus on\nhuman learning.\n• Second, schools.")
    assert _pdf_paragraphs(text) == [
        "FOCUS: PEOPLE, SCHOOLS, AND THE POTENTIAL TO LEARN",
        "The scientific literatures are voluminous and we illustrate three decisions.",
        "• First, we focus on human learning.",
        "• Second, schools."]


def test_source_cannot_be_reprocessed_or_deleted_while_its_edition_is_unfinished(tmp_path, monkeypatch):
    llm = TranslatingLLM(fail=True)
    api, c = _app(tmp_path, monkeypatch, llm)
    src = _imported(c)
    r = c.post(f"/api/books/{src}/translate").json()
    assert wait_job(c, r["job_id"], until=("done", "failed"))["status"] == "failed"
    assert c.post(f"/api/books/{src}/reprocess").status_code == 409
    assert c.delete(f"/api/books/{src}").status_code == 409
    assert c.post(f"/api/books/{r['book_id']}/translate").status_code == 409  # an edition is not translated again
    assert c.post(f"/api/books/{r['book_id']}/reprocess").status_code == 409  # nor reprocessed before it exists
    llm.fail = False
    c.post(f"/api/jobs/{r['job_id']}/retry")
    assert wait_job(c, r["job_id"], until=("done", "failed"))["status"] == "done"
    text = Path(api.con.execute("SELECT source_path FROM books WHERE id=?", (r["book_id"],)).fetchone()[0]).read_text("utf-8")
    assert text.startswith("# ") and "仅供个人学习" in text  # no stray text before the first chapter
    assert c.delete(f"/api/books/{src}").status_code == 200
