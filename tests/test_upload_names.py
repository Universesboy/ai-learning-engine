"""Uploads with odd file names (nightly check 2026-12-05): a name of "." used to write the upload to DATA/books
itself, after which every later upload failed because "books" was a file, not a folder."""
import asyncio

import pytest

from tests.fake_llm import FakeLLM
from tests.test_pipeline import _app
from tests.test_markdown import LESSON


@pytest.mark.parametrize("name", ["", ".", "..", " . ", "..\\\\", "a/.."])
def test_unusable_names_are_refused_and_later_uploads_still_work(tmp_path, monkeypatch, name):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    r = c.post("/api/books", files={"file": (name, LESSON.encode(), "text/markdown")})
    assert r.status_code == 422, r.text
    ok = c.post("/api/books", files={"file": ("lesson.md", LESSON.encode(), "text/markdown")})
    assert ok.status_code == 200 and (tmp_path / "books" / "lesson.md").is_file()
    assert not list(tmp_path.rglob("*.part"))


def test_windows_path_keeps_only_the_file_name(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    r = c.post("/api/books", files={"file": ("C:\\\\Users\\\\me\\\\lesson.md", LESSON.encode(), "text/markdown")})
    assert r.status_code == 200, r.text
    assert (tmp_path / "books" / "lesson.md").is_file()


def test_two_uploads_with_the_same_name_at_once_keep_both_files(tmp_path, monkeypatch):
    """Each upload writes its own temp file; before, both wrote books/<name>.part and mixed their bytes."""
    import httpx
    api, _ = _app(tmp_path, monkeypatch, FakeLLM())
    other = LESSON.replace("导论", "引言")

    async def both():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://t") as c:
            return await asyncio.gather(*(c.post("/api/books", files={"file": ("same.md", body.encode(), "text/markdown")})
                                          for body in (LESSON, other)))

    a, b = asyncio.run(both())
    assert a.status_code == b.status_code == 200
    assert a.json()["book_id"] != b.json()["book_id"]
    saved = sorted(p.read_text(encoding="utf-8") for p in (tmp_path / "books").iterdir() if p.suffix == ".md")
    assert saved == sorted([LESSON, other])
    assert not list(tmp_path.rglob("*.part"))
