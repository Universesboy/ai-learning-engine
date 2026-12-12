"""分类 and 播放列表 for episodes: the learner's own categories (create, rename, merge, delete), AI suggestions
that apply only when accepted, and ordered playlists. The model is faked."""
import pytest

from lengine import db, organize
from tests.fake_llm import FakeLLM
from tests.test_pipeline import _app


def _ep(c, name, size=1000, type_="podcast"):
    r = c.post("/api/media/uploaded", json={"source_type": type_, "key": f"upload/{abs(hash(name)) % 10**32:032x}.m4a",
                                             "name": name, "size": size, "mime": "audio/mp4", "duration": 600})
    assert r.status_code == 200, r.text
    return r.json()["book_id"]


def test_migration_seeds_categories_from_existing_series(tmp_path):
    con = db.connect(tmp_path / "e.db")
    con.execute("INSERT INTO books(title, source_type, series, status) VALUES ('a','podcast','答疑','ready'), "
                "('b','podcast','答疑','ready'), ('c','video',NULL,'ready')")
    con.execute("DELETE FROM media_categories")
    db._m9_media_categories_playlists(con)
    assert [c["name"] for c in organize.categories(con)] == ["答疑", None]
    assert organize.categories(con)[0]["podcast"] == 2 and organize.categories(con)[1]["video"] == 1


def test_categories_create_rename_merge_delete(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a = _ep(c, "2026-03-15_赵乐际：半部论语进常委.m4a")
    b = _ep(c, "2026-03-07_答疑：如何拓展社会关系.m4a")
    assert c.get(f"/api/media/{a}").json()["episode"]["series"] is None        # no rule matched: unsorted
    assert c.get(f"/api/media/{b}").json()["episode"]["series"] == "答疑"      # a title rule still places it

    assert c.post("/api/media/categories", json={"name": " 人物 背景 "}).json()["name"] == "人物 背景"
    assert c.post("/api/media/categories", json={"name": "人物　背景"}).status_code == 422   # same name, full-width space
    assert c.patch(f"/api/media/{a}", json={"series": "人物 背景"}).status_code == 200
    names = [x["name"] for x in c.get("/api/media/categories").json()["categories"]]
    assert "人物 背景" in names and names[-1] is None

    r = c.patch("/api/media/categories", json={"old": "人物 背景", "new": "人物"})
    assert r.json()["moved"] == 1 and c.get(f"/api/media/{a}").json()["episode"]["series"] == "人物"
    clash = c.patch("/api/media/categories", json={"old": "人物", "new": "答疑"})
    assert clash.status_code == 409 and "合并" in clash.json()["detail"]
    merged = c.patch("/api/media/categories", json={"old": "人物", "new": "答疑", "merge": True}).json()
    assert merged["merged"] and c.get(f"/api/media/{a}").json()["episode"]["series"] == "答疑"
    assert "人物" not in [x["name"] for x in merged["categories"]]

    gone = c.post("/api/media/categories/delete", json={"name": "答疑"}).json()
    assert gone["moved"] == 2
    assert all(c.get(f"/api/media/{i}").json()["episode"]["series"] is None for i in (a, b))   # episodes stay
    assert c.post("/api/media/categories/delete", json={"name": "没有"}).status_code == 404


def test_ai_suggestions_apply_only_when_accepted(tmp_path, monkeypatch):
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    a = _ep(c, "2026-03-23_核心会员内部分享三期：美股投资框架.m4a")   # rule → 核心会员会议
    b = _ep(c, "2026-03-25_赵本山关系网的致命缺陷.m4a")
    d = _ep(c, "2026-03-26_跳过这一集.m4a")
    f = _ep(c, "2026-03-27_只给格式名.m4a")
    c.post("/api/media/categories", json={"name": "人物背景"})
    info = c.get("/api/media/categories?type=podcast").json()
    assert info["to_sort"] == 3 and info["estimate_usd"] > 0          # a already has a category

    r = c.post("/api/media/categories/suggest", json={"type": "podcast"}).json()
    by = {s["book_id"]: s for s in r["suggestions"]}
    assert by[b]["category"] == "人物背景" and by[b]["new"] is False
    assert "error" in by[f]                                                # a format name is not a topic
    assert "error" in by[d] and llm.calls.count("category") == 1          # one call for the batch
    assert c.get(f"/api/media/{b}").json()["episode"]["series"] is None   # nothing filed yet
    assert r["remaining"] == 0                                             # d is remembered, not paid for again
    c.post("/api/media/categories/suggest", json={"type": "podcast"})
    assert llm.calls.count("category") == 1

    c.post("/api/media/categories/suggest", json={"ids": [a]})            # explicit ids may re-sort a filed one
    sug = {s["book_id"]: s for s in c.get("/api/media/categories").json()["suggestions"]}
    assert sug[a]["category"] == "美股投资" and sug[a]["new"] is True

    assert c.post("/api/media/categories/accept", json={"ids": [b]}).json()["accepted"] == 1
    assert c.get(f"/api/media/{b}").json()["episode"]["series"] == "人物背景"
    c.post("/api/media/categories/dismiss", json={"ids": [a]})
    assert c.get(f"/api/media/{a}").json()["episode"]["series"] == "核心会员会议"
    assert c.get("/api/media/categories").json()["suggestions"] == []


def test_playlists_order_membership_and_cleanup(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, b, v = _ep(c, "2026-01-01_一.m4a"), _ep(c, "2026-01-02_二.m4a"), _ep(c, "2026-01-03_三.mp4", type_="video")
    p = c.post("/api/playlists", json={"name": " 美股系列 ", "book_ids": [b, a]}).json()
    assert p["name"] == "美股系列" and [i["id"] for i in p["items"]] == [b, a]
    r = c.post(f"/api/playlists/{p['id']}/items", json={"book_id": v}).json()
    assert r["added"] and [i["id"] for i in r["items"]] == [b, a, v]
    assert c.post(f"/api/playlists/{p['id']}/items", json={"book_id": a}).json()["added"] is False   # no duplicate
    order = c.post(f"/api/playlists/{p['id']}/order", json={"book_ids": [v, a]}).json()
    assert [i["id"] for i in order["items"]] == [v, a, b]
    q = c.post("/api/playlists", json={"name": "也放这里", "book_ids": [a]}).json()
    assert sorted(c.get(f"/api/media/{a}").json()["episode"]["playlists"]) == sorted([p["id"], q["id"]])
    lists = {x["id"]: x for x in c.get("/api/playlists").json()}
    assert lists[p["id"]]["count"] == 3 and lists[p["id"]]["duration_sec"] == 1800
    rem = c.post(f"/api/playlists/{p['id']}/items/remove", json={"book_id": a}).json()
    assert [i["id"] for i in rem["items"]] == [v, b]
    assert c.post("/api/playlists", json={"name": "  "}).status_code == 422
    assert c.post(f"/api/playlists/{p['id']}/items", json={"book_id": 9999}).status_code == 404
    assert c.post(f"/api/playlists/{p['id']}/delete").json()["ok"]
    assert c.get(f"/api/playlists/{p['id']}").status_code == 404
    assert c.get(f"/api/media/{a}").json()["episode"]["playlists"] == [q["id"]]   # episodes and other lists stay


def test_spellings_are_unified_and_edits_validate_first(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, b = _ep(c, "2026-01-01_一.m4a"), _ep(c, "2026-01-02_二.m4a")
    con = api.con
    con.execute("UPDATE books SET series='AI  产业' WHERE id=?", (a,))
    con.execute("UPDATE books SET series='ai 产业' WHERE id=?", (b,))
    con.commit()
    cats = {x["name"]: x["podcast"] for x in c.get("/api/media/categories").json()["categories"]}
    assert cats.get("AI 产业") == 2 and "ai 产业" not in cats          # one category, every episode counted
    assert c.patch(f"/api/media/{a}", json={"series": "美股", "published_at": "2026/1/1"}).status_code == 422
    assert c.get(f"/api/media/{a}").json()["episode"]["series"] == "AI 产业"   # nothing half-applied
    # subtitles arriving later never refile an unsorted upload into the import's default
    c.patch(f"/api/media/{a}", json={"series": None})
    from tests.test_media import vtt
    up = c.post(f"/api/media/{a}/subtitles", files={"file": ("x.vtt", vtt(3).encode(), "text/vtt")})
    assert up.status_code == 200, up.text
    assert c.get(f"/api/media/{a}").json()["episode"]["series"] is None


def test_skipped_episodes_retry_with_resort_and_long_names_stay_usable(tmp_path, monkeypatch):
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    d = _ep(c, "2026-03-26_跳过这一集.m4a")
    c.post("/api/media/categories/suggest", json={"type": "podcast"})
    assert c.get(f"/api/media/{d}").json()["episode"]["suggestion"] is None       # no "undefined" chip
    assert c.get("/api/media/categories?type=podcast").json()["to_sort"] == 0
    assert c.get("/api/media/categories?type=podcast&everything=true").json()["to_sort"] == 1   # 重新整理 retries it
    long = "一个很长很长的频道名字超过二十个字的那种频道名称啊"
    api.con.execute("UPDATE books SET series=? WHERE id=?", (long, d)); api.con.commit()
    e = _ep(c, "2026-03-27_另一集.m4a")
    c.get("/api/media/categories")
    assert c.patch(f"/api/media/{e}", json={"series": long}).status_code == 200    # on the list: accepted as is
    assert c.patch(f"/api/media/{e}", json={"title": "新标题", "series": long + "再长"}).status_code == 422
    assert c.get(f"/api/media/{e}").json()["episode"]["title"] != "新标题"         # nothing half-applied


def test_source_playlists_follow_the_source_field(tmp_path, monkeypatch):
    """每个来源自动是一个播放列表: counts, date order both ways, moving an episode moves it between lists,
    episodes without a 来源 make no list, and the manual playlists are untouched."""
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a = _ep(c, "a1.m4a", type_="video")
    b = _ep(c, "a2.m4a", type_="video")
    d = _ep(c, "m1.m4a", type_="video")
    e = _ep(c, "loose.m4a", type_="video")
    for i, (bid, series, day) in enumerate([(a, "AntonioX", "2025-01-02"), (b, "AntonioX", "2026-03-04"),
                                            (d, "马斯克访谈", "2024-05-06")]):
        assert c.patch(f"/api/media/{bid}", json={"series": series, "published_at": day}).status_code == 200
    manual = c.post("/api/playlists", json={"name": "我的", "book_ids": [d]}).json()["id"]

    lists = c.get("/api/playlists/sources").json()
    by = {x["name"]: x for x in lists}
    assert set(by) == {"AntonioX", "马斯克访谈"} and by["AntonioX"]["count"] == 2 and by["AntonioX"]["duration_sec"] == 1200
    assert e not in [i["id"] for x in lists for i in c.get("/api/playlists/source", params={"name": x["name"]}).json()["items"]]

    new = c.get("/api/playlists/source", params={"name": "antoniox"}).json()   # same name ignoring case
    assert new["name"] == "AntonioX" and new["id"] == "src:AntonioX" and [x["id"] for x in new["items"]] == [b, a]
    old = c.get("/api/playlists/source", params={"name": "AntonioX", "order": "old"}).json()
    assert [x["id"] for x in old["items"]] == [a, b]

    assert c.patch(f"/api/media/{a}", json={"series": "马斯克访谈"}).status_code == 200
    assert [x["id"] for x in c.get("/api/playlists/source", params={"name": "AntonioX"}).json()["items"]] == [b]
    assert {x["id"] for x in c.get("/api/playlists/source", params={"name": "马斯克访谈"}).json()["items"]} == {a, d}

    assert c.get("/api/playlists/source", params={"name": "没有"}).status_code == 404
    assert [x["id"] for x in c.get("/api/playlists").json()] == [manual]        # manual lists stay as they were
    assert c.get(f"/api/playlists/{manual}").json()["items"][0]["id"] == d
