"""Personal growth notes: import (.md and .zip), listing, reading, and the folder boundary."""
import importlib
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

MAP = "# 测试地图\n\n| 目标 | 期限 |\n|---|---|\n| 假目标 | 90 天 |\n"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    return TestClient(api.app), tmp_path


def md(name, text="# 假标题\n正文\n"):
    return ("files", (name, text.encode(), "text/markdown"))


def zipped(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in entries.items():
            z.writestr(name, text)
    return ("files", ("growth.zip", buf.getvalue(), "application/zip"))


def paths(tree):
    return {f["path"] for s in tree["sections"] for f in s["files"]}


def test_empty_tree(client):
    c, _ = client
    t = c.get("/api/growth").json()
    assert t["count"] == 0 and [s["key"] for s in t["sections"]][:2] == ["overview", "capabilities"]


def test_import_md_and_zip_then_list_and_read(client):
    c, root = client
    r = c.post("/api/growth/import", files=[md("growth-map.md", MAP), md("capabilities.md")])
    assert r.status_code == 200, r.text
    r = c.post("/api/growth/import", files=[zipped({
        "growth/projects/假项目.md": "# 假项目卡\n", "growth/reviews/2026-W48.md": "# W48\n",
        "growth/reviews/2026-W49.md": "# W49\n", "growth/reviews/README.md": "说明\n",
        "__MACOSX/growth/._x.md": "junk", "growth/.DS_Store": "junk"})])
    assert r.status_code == 200, r.text
    t = c.get("/api/growth").json()
    assert paths(t) == {"growth-map.md", "capabilities.md", "projects/假项目.md",
                        "reviews/2026-W48.md", "reviews/2026-W49.md", "reviews/README.md"}
    sec = {s["key"]: s for s in t["sections"]}
    assert sec["overview"]["files"][0]["title"] == "测试地图"
    assert [f["path"] for f in sec["reviews"]["files"]] == ["reviews/2026-W49.md", "reviews/2026-W48.md", "reviews/README.md"]
    assert (root / "growth" / "projects" / "假项目.md").is_file()
    f = c.get("/api/growth/file", params={"path": "growth-map.md"}).json()
    assert f["text"] == MAP and f["section"] == "overview"


def test_same_name_is_overwritten(client):
    c, root = client
    c.post("/api/growth/import", files=[md("journal.md", "# 旧\n")])
    c.post("/api/growth/import", files=[md("journal.md", "# 新\n")])
    assert (root / "growth" / "journal.md").read_text(encoding="utf-8") == "# 新\n"
    assert c.get("/api/growth").json()["count"] == 1


@pytest.mark.parametrize("name", ["../evil.md", "a/../../evil.md", "/etc/evil.md", "C:/evil.md", "..\\evil.md", ".hidden.md"])
def test_traversal_rejected(client, name):
    c, root = client
    r = c.post("/api/growth/import", files=[md(name)])
    assert r.status_code == 400
    assert not (root / "evil.md").exists() and not (root.parent / "evil.md").exists()


def test_zip_traversal_rejects_whole_import(client):
    c, root = client
    r = c.post("/api/growth/import", files=[zipped({"ok.md": "# ok\n", "../evil.md": "x"})])
    assert r.status_code == 400
    assert not (root / "evil.md").exists() and not (root / "growth" / "ok.md").exists()  # all or nothing


@pytest.mark.parametrize("name", ["notes.txt", "page.html", "growth-map.md.exe"])
def test_non_md_rejected(client, name):
    c, root = client
    assert c.post("/api/growth/import", files=[md(name)]).status_code == 400
    assert not (root / "growth").exists() or not any((root / "growth").rglob("*"))


def test_zip_skips_non_md_and_hidden_entries(client):
    """A zipped folder may carry images or editor settings next to the notes: they are skipped, never written."""
    c, root = client
    r = c.post("/api/growth/import", files=[zipped({"g/a.md": "# a\n", "g/pic.png": "x", "g/.obsidian/x.md": "x", "g/run.sh": "x"})])
    assert r.status_code == 200, r.text
    assert r.json()["saved"] == ["a.md"] and r.json()["skipped"] == 3 and sorted(r.json()["skipped_names"]) == ["g/.obsidian/x.md", "g/pic.png", "g/run.sh"]
    assert sorted(p.name for p in (root / "growth").rglob("*")) == ["a.md"]


def test_upper_case_extension_and_folder_names_are_listed(client):
    c, _ = client
    c.post("/api/growth/import", files=[md("Notes.MD"), md("Projects/b.md")])
    t = c.get("/api/growth").json()
    sec = {s["key"]: [f["path"] for f in s["files"]] for s in t["sections"]}
    assert sec["other"] == ["Notes.MD"] and sec["projects"] == ["Projects/b.md"]
    c.post("/api/growth/import", files=[md("Projects/c.md"), md("Projects/d.md")])  # just the section folder: kept
    assert "Projects/c.md" in {f["path"] for s in c.get("/api/growth").json()["sections"] for f in s["files"]}


def test_read_rejects_traversal_and_missing(client):
    c, root = client
    (root / "secret.md").write_text("no", encoding="utf-8")
    assert c.get("/api/growth/file", params={"path": "../secret.md"}).status_code == 400
    assert c.get("/api/growth/file", params={"path": "nope.md"}).status_code == 404
