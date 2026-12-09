"""Notion → 文章 sync, against a fake Notion (httpx.MockTransport): nothing here talks to the real API."""
import json

import httpx
import pytest

from lengine import articles, notion_sync
from tests.fake_llm import FakeLLM
from tests.test_pipeline import _app

A, B = "a" * 8 + "-" + "a" * 4 + "-" + "a" * 4 + "-" + "a" * 4 + "-" + "a" * 12, "b" * 8 + "-" + "b" * 4 + "-" + "b" * 4 + "-" + "b" * 4 + "-" + "b" * 12


def _page(pid, title, edited, url=None, kinds=("AI 工程",), read=False, trash=False):
    return {"object": "page", "id": pid, "last_edited_time": edited, "in_trash": trash, "properties": {
        "标题": {"type": "title", "title": [{"plain_text": title}]},
        "作者": {"type": "rich_text", "rich_text": [{"plain_text": "假作者"}]},
        "原文链接": {"type": "url", "url": url},
        "类型": {"type": "multi_select", "multi_select": [{"name": k} for k in kinds]},
        "收录日期": {"type": "date", "date": {"start": "2026-12-08"}},
        "我已阅读": {"type": "checkbox", "checkbox": read},
        "阅读状态": {"type": "select", "select": {"name": "未读"}},
        "核心结论": {"type": "rich_text", "rich_text": [{"plain_text": "假结论"}]},
        "别的列": {"type": "people", "people": []}}}


class FakeNotion:
    def __init__(self):
        self.pages, self.text, self.calls, self.fail = [], {}, [], None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        assert request.headers["Authorization"] == "Bearer fake-token" and request.headers["Notion-Version"] == notion_sync.VERSION
        if self.fail:
            return httpx.Response(self.fail, json={})
        if request.url.path == "/v1/search":
            return httpx.Response(200, json={"results": [{"object": "data_source", "id": "ds1"}]})
        if request.url.path == "/v1/data_sources/ds1/query":
            start = int(json.loads(request.content).get("start_cursor") or 0)
            more = start + 1 < len(self.pages)                       # one page per call: paging is exercised
            return httpx.Response(200, json={"results": self.pages[start:start + 1], "has_more": more, "next_cursor": str(start + 1) if more else None})
        pid = request.url.path.split("/")[3]
        return httpx.Response(200, json={"markdown": self.text.get(pid, "假正文"), "truncated": False, "unknown_block_ids": []})

    def client(self):
        return notion_sync.Client("fake-token", transport=httpx.MockTransport(self), pause=0)


def test_new_pages_arrive_once_and_nothing_here_is_replaced(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.delenv("NOTION_ARTICLES_SOURCE", raising=False)
    assert c.get("/api/articles").json()["sync"] == {"configured": False, "running": False, "last": None}
    assert c.post("/api/articles/sync").status_code == 409             # no token: nothing runs
    n = FakeNotion()
    n.pages = [_page(A, "假分析甲", "2026-12-08T10:00:00.000Z", url="https://x.com/fake/status/1"),
               _page(B, "假分析乙", "2026-12-08T09:00:00.000Z"),
               _page("c" * 32, "回收站里的", "2026-12-08T08:00:00.000Z", trash=True)]
    n.text = {A: "第一段，讲定价。<br>第二行\n\n<callout icon=\"💡\">\n提示里的话\n</callout>\n<unknown url=\"x\" alt=\"embed\"/>", B: "乙的正文"}
    r = notion_sync.run(api.con, api.DATA, n.client())
    assert (r["seen"], r["added"], r["filled"], r["changed"], r["error"]) == (2, 2, 0, 0, None)
    items = {a["title"]: a for a in c.get("/api/articles").json()["items"]}
    a = items["假分析甲"]
    assert (a["author"], a["kinds"], a["collected_on"], a["conclusion"], a["status"]) == ("假作者", ["AI 工程"], "2026-12-08", "假结论", "unread")
    assert a["notion_url"] == "https://www.notion.so/" + "a" * 32 and len(items) == 2
    text = json.dumps(c.get(f"/api/books/{a['id']}/text?start=1&end=9").json(), ensure_ascii=False)
    assert "提示里的话" in text and "callout" not in text and "unknown" not in text
    assert len(c.get("/api/articles?q=定价").json()["items"]) == 1      # the synced text is searchable

    # again with nothing changed in Notion: no page is read again, nothing is added
    n.calls.clear()
    r = notion_sync.run(api.con, api.DATA, n.client())
    assert (r["added"], r["filled"], r["changed"]) == (0, 0, 0) and not [x for x in n.calls if x.endswith("/markdown")]

    # Notion edits: a property filled there fills the empty one here, the reader's status stays, and a changed
    # text only marks the article
    c.patch(f"/api/articles/{a['id']}", json={"status": "read", "conclusion": "我改过的结论"})
    n.pages[0] = _page(A, "假分析甲", "2026-12-09T10:00:00.000Z", url="https://x.com/fake/status/1", read=False)
    n.pages[0]["properties"]["行动建议"] = {"type": "rich_text", "rich_text": [{"plain_text": "1) 假行动"}]}
    n.text[A] = "Notion 里改过的正文"
    r = notion_sync.run(api.con, api.DATA, n.client())
    assert (r["added"], r["filled"], r["changed"]) == (0, 1, 1)
    a = c.get(f"/api/articles/{a['id']}").json()
    assert (a["status"], a["conclusion"], a["actions"]) == ("read", "我改过的结论", "1) 假行动") and a["origin_changed_at"]
    assert "讲定价" in json.dumps(c.get(f"/api/books/{a['id']}/text?start=1&end=9").json(), ensure_ascii=False)
    assert c.post(f"/api/articles/{a['id']}/seen-change").json()["origin_changed_at"] is None
    assert notion_sync.run(api.con, api.DATA, n.client())["changed"] == 0   # marked once per change
    assert c.get("/api/articles").json()["sync"]["last"]["error"] is None


def test_an_export_import_and_a_sync_meet_on_the_same_article(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    articles.save(api.con, api.DATA, {"title": "假分析甲", "text": "导出包里的正文", "origin": "notion", "origin_ref": "notion:" + "a" * 32})
    n = FakeNotion()
    n.pages = [_page(A, "假分析甲（改了标题）", "2026-12-08T10:00:00.000Z")]
    r = notion_sync.run(api.con, api.DATA, n.client())
    assert (r["seen"], r["added"], r["changed"]) == (1, 0, 0)            # first look: a baseline, not a change
    assert c.get("/api/articles").json()["facets"]["total"] == 1


def test_a_failed_sync_says_why_and_is_not_retried_at_once(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    n = FakeNotion()
    n.fail = 401
    r = notion_sync.run(api.con, api.DATA, n.client())
    assert "令牌" in r["error"] and r["finished_at"]
    monkeypatch.setenv("NOTION_TOKEN", "fake-token")
    started = []
    monkeypatch.setattr(notion_sync, "start", lambda con, data: started.append(1) or True)
    assert notion_sync.maybe_start(api.con, api.DATA) is False and not started     # it just failed: wait
    api.con.execute("UPDATE article_sync_runs SET started_at=datetime('now','-2 hours'), finished_at=datetime('now','-2 hours')")
    api.con.commit()
    assert notion_sync.maybe_start(api.con, api.DATA) is True and started
    monkeypatch.delenv("NOTION_TOKEN")
    with pytest.raises(notion_sync.NotionError):
        notion_sync.Client("")


def test_two_pages_about_one_link_do_not_fight_and_a_bad_page_is_skipped(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    n = FakeNotion()
    n.pages = [_page(A, "假分析甲", "2026-12-08T10:00:00.000Z", url="https://x.com/fake/status/1"),
               _page(B, "假分析甲的第二次分析", "2026-12-08T09:00:00.000Z", url="https://x.com/fake/status/1"),
               _page("d" * 32, "坏的一页", "2026-12-08T08:00:00.000Z")]
    n.pages[2]["properties"]["作者"] = {"type": "rich_text", "rich_text": "not a list"}
    n.text = {A: "甲的正文", B: "另一份正文"}
    r = notion_sync.run(api.con, api.DATA, n.client())
    assert (r["seen"], r["added"], r["changed"], r["skipped"], r["error"]) == (3, 1, 0, 1, None)
    for _ in range(2):                                                    # and it stays quiet afterwards
        n.calls.clear()
        r = notion_sync.run(api.con, api.DATA, n.client())
        assert (r["added"], r["changed"]) == (0, 0) and not [x for x in n.calls if x.endswith("/markdown")]
    assert c.get("/api/articles").json()["items"][0]["origin_changed_at"] is None
    assert notion_sync.status(api.con)["running"] is False
