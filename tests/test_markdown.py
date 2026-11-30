"""Markdown / plain-text notes (e.g. course pages exported from Notion) as books."""

from lengine import db, ingest
from tests.fake_llm import FakeLLM
from tests.test_flow import wait_job
from tests.test_pipeline import _app

LESSON = """# 第1讲 导论：陶瑞是谁

## 学习目标

- 知道他的自我叙述和可信度边界

| 时期 | 主要话题 |
| --- | --- |
| 2024 | 美国大选 |

## 思考题

1. 身份无法核实时怎么判断？

# 第2讲 债务货币化

## 学习目标

- 讲清楚为什么「不可避免」

```python
# not a heading inside a code fence
x = 1
```
"""


def test_top_level_headings_become_chapters_with_sections():
    pages, chs = ingest.markdown_structure(LESSON)
    assert [c.title for c in chs] == ["第1讲 导论：陶瑞是谁", "第2讲 债务货币化"]
    assert [t for t, _ in chs[0].sections] == ["学习目标", "思考题"]
    assert chs[0].page_start == 1 and chs[1].page_start == chs[0].page_end + 1 and chs[1].page_end == len(pages)
    assert "| 2024 | 美国大选 |" in pages[0]  # table rows kept on their own lines


def test_preface_no_headings_and_second_level_fallback():
    _, chs = ingest.markdown_structure("一段说明。\n\n# 第一课\n\n正文")
    assert [c.title for c in chs] == ["前言", "第一课"]
    _, chs = ingest.markdown_structure("只有一段话，没有标题。", "我的笔记")
    assert [c.title for c in chs] == ["我的笔记"]
    _, chs = ingest.markdown_structure("## 甲\n\n内容\n\n## 乙\n\n内容")
    assert [c.title for c in chs] == ["甲", "乙"]


def test_long_chapter_is_split_into_paragraph_pages():
    body = "\n\n".join("知识" * 200 for _ in range(10))  # 10 paragraphs of 400 chars
    pages, chs = ingest.markdown_structure(f"# 长章\n\n{body}")
    assert len(pages) > 1 and chs[0].page_end == len(pages)
    assert all(len(p) <= ingest.TEXT_PAGE_CHARS for p in pages)


def test_ingest_text_keeps_markdown_and_repeated_headings(tmp_path):
    lessons = "\n\n".join(f"# 第{i}课\n\n## 学习目标\n\n- 目标{i}\n\n## 思考题\n\n问题{i}" for i in range(1, 9))
    f = tmp_path / "课程.md"
    f.write_text(lessons, encoding="utf-8")
    con = db.connect(":memory:")
    book = ingest.ingest_text(con, str(f))
    chs = db.rows(con.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY ord", (book,)))
    assert len(chs) == 8 and all(c["map_status"] == "pending" for c in chs)
    text = "\n".join(r["text"] for r in con.execute("SELECT text FROM chunks WHERE chapter_id=?", (chs[0]["id"],)))
    assert "## 学习目标" in text and "- 目标1" in text  # not stripped as a repeated line, not flattened
    assert con.execute("SELECT method FROM pages WHERE book_id=? LIMIT 1", (book,)).fetchone()[0] == "text"


def test_gbk_and_empty_files(tmp_path):
    g = tmp_path / "旧笔记.txt"
    g.write_bytes("# 第一章\n\n中文内容".encode("gbk"))
    assert "中文内容" in ingest.read_text_source(g)
    e = tmp_path / "空.md"
    e.write_text("  \n", encoding="utf-8")
    try:
        ingest.read_text_source(e)
        assert False, "empty file accepted"
    except ValueError:
        pass


def test_markdown_upload_runs_the_same_job_and_waits_for_cost(tmp_path, monkeypatch):
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    up = c.post("/api/books?title=陶瑞学", files={"file": ("陶瑞学.md", LESSON.encode(), "text/markdown")}).json()
    j = wait_job(c, up["job_id"])
    assert j["status"] == "waiting" and j["estimate_usd"] > 0, j
    st = {s["stage"]: s["status"] for s in j["stages"]}
    assert [st[k] for k in ("validate", "extract", "structure", "segment", "chunk")] == ["done"] * 5
    assert "knowledge" not in llm.calls
    chapters = c.get(f"/api/books/{up['book_id']}").json()["chapters"]
    assert [ch["title"] for ch in chapters] == ["第1讲 导论：陶瑞是谁", "第2讲 债务货币化"]
    assert c.get(f"/api/books/{up['book_id']}/cover").status_code == 404
    again = c.post("/api/books", files={"file": ("copy.md", LESSON.encode(), "text/markdown")}).json()
    assert again["duplicate"] and again["book_id"] == up["book_id"]

    c.post(f"/api/jobs/{up['job_id']}/confirm")
    j = wait_job(c, up["job_id"], until=("done", "partial", "failed"))
    assert j["status"] == "done", j["error"]
    assert j["chapters_done"] == 2  # the scripted model cites PDF pages, so no concepts survive here
