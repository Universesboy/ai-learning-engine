"""Bilingual (English + Chinese) edition of a book: paragraph by paragraph, the original kept verbatim.

The model only writes the Chinese side: it gets a batch of numbered paragraphs and returns the same number
of translations, so the English text in the new book is never rewritten by a model and a batch whose count
does not match is split and asked again. Each batch's answer is kept in `llm_cache`, so a retried or
restarted job pays only for the batches that never finished. The result is a Markdown file ("# " per
chapter, then English paragraph / Chinese paragraph pairs) that is imported as a new book through the
normal import job, so it gets chapters, search, the reader and (after the learner confirms) knowledge maps.

Chapters classified as "skip" (contents, references, index, acknowledgements) are left out.
Cost: purpose "translate", Haiku 5.5 unless LLM_MODEL_TRANSLATE says otherwise.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from . import ingest, reader
from .llm import cost_usd, complete_json

log = logging.getLogger("lengine.translate")

PURPOSE = "translate"
PROMPT_VERSION = "t1"   # part of the cache key: change it when the prompt changes
BATCH_CHARS = 6000      # English characters per model call (~1.5k tokens in, ~2k out)
WORKERS = 5
# Output estimate: Chinese tokens per English token, measured on How People Learn sample batches would refine
# this; 1.3 includes the JSON wrapper and is deliberately on the high side.
OUT_PER_IN = 1.3
PROMPT_TOKENS = 450     # instructions + JSON framing per call

SYSTEM = """You translate English non-fiction (psychology, education, science) into Simplified Chinese for a
bilingual study edition. The reader is an educated Chinese adult studying the field.

Rules:
- Translate each numbered paragraph separately and completely: no omissions, no additions, no summaries,
  no translator notes. Keep numbers, citations such as (Chi et al., 1981) and names of studies unchanged.
- Fluent, precise modern written Chinese, as in a respected academic translation, not word-for-word.
- Use the standard Chinese terms of psychology and education; on a term's first appearance in a paragraph
  add the English in parentheses, e.g. 迁移（transfer）, 元认知（metacognition）. People's names: Chinese
  transliteration followed by the English name in parentheses, e.g. 皮亚杰（Piaget）.
- A paragraph may start or end mid-sentence (page breaks): translate exactly the part that is there.
- A paragraph that is only a figure label, page number or stray characters: return it unchanged.

Return {"title": "<the chapter title in Chinese>", "zh": [...]} with exactly one string per input paragraph,
in the same order."""


@dataclass
class Section:
    title: str
    paragraphs: list[str] = field(default_factory=list)


_RUNNING_HEAD = re.compile(r"^\s*(\d{1,4}\s+[A-Z][A-Z ,.:;'’&-]{6,}|[A-Z][A-Z ,.:;'’&-]{6,}\s+\d{1,4}|\d{1,4})\s*$")


def _is_heading(line: str) -> bool:
    letters = [ch for ch in line if ch.isalpha()]
    return len(letters) >= 4 and all(ch.isupper() for ch in letters) and len(line) <= 120


def _pdf_paragraphs(text: str) -> list[str]:
    """Paragraphs of PDF text: split where chunk_page splits (blank line or a line ending a sentence), before
    a bullet and around an all-capitals heading line, then rejoin the wrapped lines inside a paragraph
    (a hyphen at a line end joins the word; PDF soft hyphens are dropped)."""
    text = re.sub("[\u00ad\ufffe]\\s*", "", text)
    lines = [l for l in text.split("\n") if not _RUNNING_HEAD.match(l)]
    marked = []
    for i, l in enumerate(lines):
        head = _is_heading(l.strip())
        prev_head = i > 0 and _is_heading(lines[i - 1].strip())
        next_head = i + 1 < len(lines) and _is_heading(lines[i + 1].strip())
        if (head and not prev_head) or re.match(r"\s*[•▪●◦–]\s", l):
            marked.append("")  # paragraph break before it (a heading over two lines stays one paragraph)
        marked.append(l)
        if head and not next_head:
            marked.append("")
    text = "\n".join(marked)
    out = []
    for p in re.split(r"\n\s*\n|(?<=[.!?。！？\"”])\n", text):
        p = re.sub(r"(?<=[A-Za-z])-\n(?=[a-z])", "", p.strip())
        p = re.sub(r"\s*\n\s*", " ", p)
        if p:
            out.append(p)
    return out


def _text_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


def sections(con, book_id: int) -> list[Section]:
    """The book's chapters (without contents/references/index) as paragraphs, in reading order."""
    row = con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
    if not row:
        return []
    book = dict(row)
    pdf = reader.book_format(book) == "pdf"
    pages = [r[0] for r in con.execute("SELECT text FROM pages WHERE book_id=? ORDER BY page", (book_id,))]
    if pdf:
        pages = ingest.strip_repeated(pages)
    out = []
    for ch in con.execute("SELECT title, page_start, page_end, kind FROM chapters WHERE book_id=? ORDER BY ord", (book_id,)):
        if ch["kind"] == "skip" or not ch["page_start"]:
            continue
        # pages joined first, so a sentence cut by a page break becomes one paragraph again
        text = "\n".join(pages[ch["page_start"] - 1:ch["page_end"]])
        paras = _pdf_paragraphs(text) if pdf else _text_paragraphs(text)
        # the chapter's own title often opens its first paragraph; the heading already shows it
        bare = re.sub(r"^\s*(chapter\s+)?[0-9ivxlc]+[.:]?\s+", "", ch["title"], flags=re.I).strip()
        if pdf and paras and bare and paras[0].startswith(bare):
            paras[0] = paras[0][len(bare):].strip()
            paras = [p for p in paras if p]
        if paras:
            out.append(Section(ch["title"], paras))
    return out


def batches(secs: list[Section]) -> list[tuple[int, int, int]]:
    """(section index, first paragraph, end paragraph) with at most BATCH_CHARS of English each (a longer
    paragraph is a batch of its own). The chapter title rides along in the first batch of its chapter."""
    out = []
    for si, s in enumerate(secs):
        start, size = 0, 0
        for pi, p in enumerate(s.paragraphs):
            if size and size + len(p) > BATCH_CHARS:
                out.append((si, start, pi))
                start, size = pi, 0
            size += len(p)
        out.append((si, start, len(s.paragraphs)))
    return out


def _tokens(text: str) -> int:
    return ingest._text_tokens(text)  # ~4 characters per English token


def model_name() -> str:
    """The model a translate call will use, resolved like llm.make_llm without creating a client."""
    from .llm import claude_key
    provider = os.environ.get("LLM_PROVIDER", "anthropic" if claude_key() or not os.environ.get("LLM_API_KEY") else "openai")
    default = "claude-haiku-5-5" if provider == "anthropic" else "deepseek-flash"
    return os.environ.get(f"LLM_MODEL_{PURPOSE.upper()}", os.environ.get("LLM_MODEL", default))


def estimate(con, book_id: int) -> dict:
    secs = sections(con, book_id)
    calls = batches(secs)
    words = sum(len(p.split()) for s in secs for p in s.paragraphs)
    model = model_name()
    tin = tout = 0
    usd: float | None = 0.0
    for si, a, b in calls:
        t = _tokens("\n".join(secs[si].paragraphs[a:b]))
        cin, cout = t + PROMPT_TOKENS, int(t * OUT_PER_IN)
        tin, tout = tin + cin, tout + cout
        c = cost_usd(model, cin, cout)
        usd = None if c is None or usd is None else usd + c
    return {"chapters": len(secs), "paragraphs": sum(len(s.paragraphs) for s in secs), "words": words,
            "calls": len(calls), "input_tokens": tin, "output_tokens": tout, "model": model,
            "usd": None if usd is None else round(usd, 2)}


def _key(model: str, title: str, paras: list[str]) -> str:
    raw = json.dumps([PROMPT_VERSION, model, title, paras], ensure_ascii=False)
    return "translate:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cached(con, key: str) -> dict | None:
    r = con.execute("SELECT response FROM llm_cache WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else None


def _ask(llm, title: str, paras: list[str], book_id: int) -> dict:
    """One call -> {"title", "zh"}; on a wrong count the batch is split in halves (a single paragraph is
    asked up to 3 times)."""
    user = json.dumps({"chapter": title, "paragraphs": [{"n": i + 1, "en": p} for i, p in enumerate(paras)]},
                      ensure_ascii=False)
    for _ in range(1 if len(paras) > 1 else 3):
        out = complete_json(llm, SYSTEM, user, PURPOSE, book_id=book_id)
        zh = out.get("zh")
        if isinstance(zh, list) and len(zh) == len(paras) and all(isinstance(x, str) for x in zh):
            t = out.get("title")
            return {"title": t.strip() if isinstance(t, str) else "", "zh": [x.strip() for x in zh]}
    if len(paras) == 1:
        raise ValueError("模型返回的译文段数不对")
    mid = len(paras) // 2
    a, b = _ask(llm, title, paras[:mid], book_id), _ask(llm, title, paras[mid:], book_id)
    return {"title": a["title"] or b["title"], "zh": a["zh"] + b["zh"]}


def translate(con, llm, book_id: int, progress=None, usage_book: int | None = None) -> dict:
    """Translates every batch that is not cached yet. Model calls run in parallel; database reads and
    writes stay on this thread. Returns counts; failed batches are left for a retry. usage_book: the book
    the cost is recorded on (the bilingual edition), defaulting to the source."""
    secs = sections(con, book_id)
    if not secs:
        raise ValueError("原书没有可翻译的正文（可能已被删除或正在重新处理）")
    calls = batches(secs)
    model = getattr(llm, "model_for", lambda _p: model_name())(PURPOSE)
    todo = []
    for si, a, b in calls:
        paras = secs[si].paragraphs[a:b]
        key = _key(model, secs[si].title, paras)
        if _cached(con, key) is None:
            todo.append((key, secs[si].title, paras))
    done, failed = len(calls) - len(todo), 0
    if progress:
        progress(done, len(calls))
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(_ask, llm, title, paras, usage_book or book_id): key for key, title, paras in todo}
        for f in as_completed(futs):
            try:
                res = f.result()
                con.execute("INSERT OR REPLACE INTO llm_cache(key, purpose, response) VALUES (?,?,?)",
                            (futs[f], PURPOSE, json.dumps(res, ensure_ascii=False)))
                con.commit()
                done += 1
            except Exception:
                log.exception("translation batch of book %s", book_id)
                failed += 1
            if progress:
                progress(done, len(calls))
    return {"batches": len(calls), "done": done, "failed": failed, "model": model}


def markdown(con, book_id: int, model: str, title: str) -> str:
    """The bilingual book from cached translations (raises if a batch is missing)."""
    secs = sections(con, book_id)
    if not secs:
        raise ValueError("原书没有可翻译的正文（可能已被删除或正在重新处理）")
    by_sec: dict[int, list[str]] = {}
    titles: dict[int, str] = {}
    for si, a, b in batches(secs):
        got = _cached(con, _key(model, secs[si].title, secs[si].paragraphs[a:b]))
        if got is None:
            raise ValueError("还有未翻译的段落，请先完成翻译")
        by_sec.setdefault(si, []).extend(got["zh"])
        titles.setdefault(si, got.get("title") or "")
    out = []
    for si, s in enumerate(secs):
        en_t, zh_t = _heading(s.title), _heading(titles.get(si) or "")
        out.append(f"# {en_t}｜{zh_t}\n" if zh_t not in ("正文", en_t) else f"# {en_t}\n")
        if si == 0:  # inside the first chapter: text before the first heading would become a chapter of its own
            out.append(f"> 《{title}》：英文原文与中文译文逐段对照；中文由 AI（{model}）翻译，仅供个人学习。\n")
        for en, zh in zip(s.paragraphs, by_sec[si]):
            if _is_heading(en) and zh and zh != en:  # a section heading of the book: "## English｜中文"
                out.append(f"## {en}｜{zh}\n")
                continue
            out.append(_md_safe(en) + "\n")
            if zh and zh != en:
                out.append(_md_safe(zh) + "\n")
    return "\n".join(out)


def _heading(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip() or "正文"


def _md_safe(p: str) -> str:
    """A PDF paragraph that happens to start with "#" must not become a chapter heading."""
    return "\\" + p if p.startswith("#") else p
