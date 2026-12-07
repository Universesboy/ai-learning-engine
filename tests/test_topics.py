"""主题 for episodes: several per episode, apart from 来源 (books.series); filed by hand one at a time or in bulk,
proposed by the model and applied only when accepted. The model is faked."""
import json

from lengine import db, topics
from tests.fake_llm import FakeLLM
from tests.test_organize import _ep
from tests.test_pipeline import _app


def test_migration_turns_pending_category_proposals_into_topic_proposals(tmp_path):
    con = db.connect(tmp_path / "e.db")
    con.execute("INSERT INTO books(title, source_type, series, series_suggestion, status) VALUES "
                "('a','podcast','会员播客',?, 'ready'), ('b','video','马斯克访谈',?, 'ready')",
                (json.dumps({"category": "美股投资", "new": True, "reason": "讲美股"}), json.dumps({"error": "x"})))
    con.execute("UPDATE books SET topic_suggestion=NULL")
    db._m13_media_topics(con)
    rows = {r["title"]: r for r in con.execute("SELECT title, series, topic_suggestion FROM books")}
    assert json.loads(rows["a"]["topic_suggestion"]) == {"topics": ["美股投资"], "reason": "讲美股"}
    assert rows["b"]["topic_suggestion"] is None and rows["b"]["series"] == "马斯克访谈"   # sources untouched


def test_bulk_and_single_filing_keep_the_source(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, b = _ep(c, "2026-01-01_一.m4a"), _ep(c, "2026-01-02_二.m4a")
    v = _ep(c, "2026-01-03_三.mp4", type_="video")
    api.con.execute("UPDATE books SET series='马斯克访谈' WHERE id=?", (v,)); api.con.commit()

    r = c.post("/api/media/topics/tag", json={"ids": [a, b, v], "add": [" AI 产业 ", "美股"]}).json()
    assert r["episodes"] == 3 and r["added"] == 6
    again = c.post("/api/media/topics/tag", json={"ids": [a, v], "add": ["ai 产业"]}).json()   # same name, any case
    assert again["added"] == 0
    t = {x["name"]: x for x in c.get("/api/media/topics").json()["topics"]}
    assert t["AI 产业"]["podcast"] == 2 and t["AI 产业"]["video"] == 1
    ep = c.get(f"/api/media/{v}").json()["episode"]
    assert ep["topics"] == ["AI 产业", "美股"] and ep["series"] == "马斯克访谈"    # a topic never replaces the source

    assert c.post("/api/media/topics/tag", json={"ids": [a, b], "remove": ["美股"]}).json()["removed"] == 2
    assert c.put(f"/api/media/{a}/topics", json={"names": ["人物", "AI 产业"]}).json()["topics"] == ["AI 产业", "人物"]
    assert c.put(f"/api/media/{a}/topics", json={"names": ["x" * 21]}).status_code == 422      # checked first
    assert c.get(f"/api/media/{a}").json()["episode"]["topics"] == ["AI 产业", "人物"]       # nothing half-applied
    assert c.post("/api/media/topics/tag", json={"ids": [9999], "add": ["人物"]}).status_code == 404

    listed = {e["id"]: e for e in c.get("/api/media?type=podcast").json()["episodes"]}
    assert listed[a]["topics"] == ["AI 产业", "人物"] and listed[b]["topics"] == ["AI 产业"]
    info = c.get("/api/media/topics").json()
    assert info["untagged"] == {"podcast": 0, "video": 0}
    assert {"name": "马斯克访谈", "podcast": 0, "video": 1} in info["sources"]

    # deleting an episode drops its links
    c.delete(f"/api/books/{b}")
    assert {x["name"]: x for x in c.get("/api/media/topics").json()["topics"]}["AI 产业"]["podcast"] == 1


def test_topics_create_rename_merge_delete_order(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, b = _ep(c, "2026-01-01_一.m4a"), _ep(c, "2026-01-02_二.m4a")
    assert c.post("/api/media/topics", json={"name": " 中美 关系 "}).json()["name"] == "中美 关系"
    assert c.post("/api/media/topics", json={"name": "中美　关系"}).status_code == 409        # full-width space
    c.post("/api/media/topics/tag", json={"ids": [a], "add": ["中美 关系"]})
    c.post("/api/media/topics/tag", json={"ids": [a, b], "add": ["地缘政治"]})
    r = c.patch("/api/media/topics", json={"old": "中美 关系", "new": "中美"}).json()
    assert r["moved"] == 1 and c.get(f"/api/media/{a}").json()["episode"]["topics"][0] == "中美"
    clash = c.patch("/api/media/topics", json={"old": "中美", "new": "地缘政治"})
    assert clash.status_code == 409 and "合并" in clash.json()["detail"]
    m = c.patch("/api/media/topics", json={"old": "中美", "new": "地缘政治", "merge": True}).json()
    assert m["merged"] and [x["name"] for x in m["topics"]] == ["地缘政治"]
    assert c.get(f"/api/media/{a}").json()["episode"]["topics"] == ["地缘政治"]               # no duplicate link
    c.post("/api/media/topics", json={"name": "空的"})
    assert [x["name"] for x in c.post("/api/media/topics/order", json={"names": ["空的", "地缘政治"]}).json()["topics"]] == ["空的", "地缘政治"]
    assert c.post("/api/media/topics/delete", json={"name": "地缘政治"}).json()["moved"] == 2
    assert c.get(f"/api/media/{a}").json()["episode"]["topics"] == []                          # episode stays
    assert c.post("/api/media/topics/delete", json={"name": "没有"}).status_code == 404


def test_ai_proposals_apply_only_when_accepted(tmp_path, monkeypatch):
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    a = _ep(c, "2026-03-23_美股投资框架.m4a")
    b = _ep(c, "2026-03-25_赵本山关系网.m4a")
    d = _ep(c, "2026-03-26_跳过这一集.m4a")
    f = _ep(c, "2026-03-27_只给格式名.m4a")
    g = _ep(c, "2026-03-28_讲很多.m4a")
    v = _ep(c, "2026-03-29_视频.mp4", type_="video")
    api.con.execute("UPDATE books SET series='马斯克访谈' WHERE id=?", (v,)); api.con.commit()
    c.post("/api/media/topics", json={"name": "人物背景"})
    c.post("/api/media/topics/tag", json={"ids": [v], "add": ["AI产业"]})
    info = c.get("/api/media/topics").json()
    assert info["to_sort"] == 5 and info["estimate_usd"] > 0            # v already has a topic

    r = c.post("/api/media/topics/suggest", json={}).json()
    by = {s["book_id"]: s for s in r["suggestions"]}
    assert by[b]["topics"] == ["人物背景"] and by[a]["topics"] == ["美股投资"]
    assert "error" in by[f]                                              # formats and sources are not topics
    assert "error" in by[d] and llm.calls.count("topics") == 1          # one call for the batch
    assert by[g]["topics"] == ["人物背景", "AI产业", "美股投资"]          # at most three
    assert r["remaining"] == 0
    assert c.get(f"/api/media/{a}").json()["episode"]["topics"] == []    # nothing filed yet
    assert c.get(f"/api/media/{a}").json()["episode"]["topic_suggestion"]["topics"] == ["美股投资"]

    s = c.get("/api/media/topics").json()["suggestions"]
    assert s["count"] == 3
    counts = {x["name"]: x for x in s["topics"]}
    assert counts["人物背景"]["count"] == 2 and not counts["人物背景"]["new"] and counts["美股投资"]["new"]

    # before accepting: rename a proposed topic everywhere, drop another
    assert c.post("/api/media/topics/suggested", json={"old": "美股投资", "new": "美股"}).json()["changed"] == 2
    c.post("/api/media/topics/suggested", json={"old": "AI产业", "new": None})
    assert c.get(f"/api/media/{g}").json()["episode"]["topic_suggestion"]["topics"] == ["人物背景", "美股"]

    assert c.post("/api/media/topics/accept", json={"ids": [b]}).json()["accepted"] == 1
    assert c.get(f"/api/media/{b}").json()["episode"]["topics"] == ["人物背景"]
    c.post("/api/media/topics/dismiss", json={"ids": [a]})
    assert c.post("/api/media/topics/accept", json={}).json()["accepted"] == 1             # only g is left
    assert c.get(f"/api/media/{g}").json()["episode"]["topics"] == ["人物背景", "美股"]
    assert c.get(f"/api/media/{a}").json()["episode"]["topics"] == []
    assert c.get("/api/media/topics").json()["suggestions"]["count"] == 0
    assert api.con.execute("SELECT by FROM episode_topics et JOIN media_topics t ON t.id=et.topic_id "
                           "WHERE book_id=? AND t.name='美股'", (g,)).fetchone()[0] == "ai"
    # the dismissed and skipped ones are not paid for again; 重新整理 covers them
    assert c.get("/api/media/topics").json()["to_sort"] == 0
    assert c.get("/api/media/topics?everything=true").json()["to_sort"] >= 3


def test_a_source_that_is_really_a_topic_becomes_one(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, b = _ep(c, "2026-01-01_一.m4a"), _ep(c, "2026-01-02_二.m4a")
    api.con.execute("UPDATE books SET series='美股投资'"); api.con.commit()
    r = c.post("/api/media/topics/from-source", json={"name": "美股投资"}).json()
    assert r["moved"] == 2
    ep = c.get(f"/api/media/{a}").json()["episode"]
    assert ep["topics"] == ["美股投资"] and ep["series"] is None
    assert c.post("/api/media/topics/from-source", json={"name": "美股投资"}).status_code == 404


def test_estimate_for_the_whole_archive_is_small():
    assert 0.05 < topics.estimate(1296) < 0.2


def test_review_round_1_fixes(tmp_path, monkeypatch):
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    a = _ep(c, "2026-01-01_一.m4a")
    c.post("/api/media/topics/tag", json={"ids": [a], "add": ["ai产业"]})
    # only the spelling changes: the new spelling is kept
    assert c.patch("/api/media/topics", json={"old": "ai产业", "new": "AI产业"}).json()["name"] == "AI产业"
    assert [t["name"] for t in c.get("/api/media/topics").json()["topics"]] == ["AI产业"]
    assert "主题名最多" in c.post("/api/media/topics", json={"name": "长" * 21}).json()["detail"]

    # deleting a topic takes it out of pending proposals too
    b, d = _ep(c, "2026-01-02_美股.m4a"), _ep(c, "2026-01-03_美股二.m4a")
    c.post("/api/media/topics/suggest", json={"ids": [b, d]})
    c.post("/api/media/topics/accept", json={"ids": [b]})
    c.post("/api/media/topics/delete", json={"name": "美股投资"})
    c.post("/api/media/topics/accept", json={})
    assert "美股投资" not in [t["name"] for t in c.get("/api/media/topics").json()["topics"]]

    # 重新整理: a skip made in this run is not sent again in the same run
    s1 = _ep(c, "2026-01-04_跳过一.m4a")
    r = c.post("/api/media/topics/suggest", json={"everything": True}).json()
    assert any(x["book_id"] == s1 and "error" in x for x in r["suggestions"])
    n = llm.calls.count("topics")
    r2 = c.post("/api/media/topics/suggest", json={"everything": True, "since": r["since"]}).json()
    assert all(x["book_id"] != s1 for x in r2["suggestions"]) and r2["remaining"] == 0
    assert llm.calls.count("topics") <= n + 1


def test_migration_skips_proposals_that_name_a_source(tmp_path):
    con = db.connect(tmp_path / "e.db")
    con.execute("INSERT INTO books(title, source_type, series, series_suggestion, status) VALUES "
                "('a','video','马斯克访谈',?, 'ready')", (json.dumps({"category": "马斯克访谈"}),))
    con.execute("UPDATE books SET topic_suggestion=NULL")
    db._m13_media_topics(con)
    assert con.execute("SELECT topic_suggestion FROM books").fetchone()[0] is None


def test_review_round_2_fixes(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    a, b = _ep(c, "2026-01-01_一.m4a"), _ep(c, "2026-01-02_二.m4a")
    r = c.post("/api/media/topics/suggest", json={"everything": True}).json()
    c.post("/api/media/topics/accept", json={"ids": [a]})          # accepted during the run: not proposed again
    c.post("/api/media/topics/dismiss", json={"ids": [b]})         # dismissed during the run: same
    assert c.get("/api/media/topics?everything=true").json()["to_sort"] == 2   # a new 重新整理 run covers both again
    r2 = c.post("/api/media/topics/suggest", json={"everything": True, "since": r["since"]}).json()
    assert r2["suggestions"] == [] and r2["remaining"] == 0
    # a spelling-only edit of a suggested topic that already exists keeps the stored name
    c.post("/api/media/topics", json={"name": "AI产业"})
    assert c.post("/api/media/topics/suggested", json={"old": "人物背景", "new": "ai产业"}).json()["name"] == "AI产业"


def test_migration_skips_format_names(tmp_path):
    con = db.connect(tmp_path / "e.db")
    con.execute("INSERT INTO books(title, source_type, series_suggestion, status) VALUES ('a','podcast',?, 'ready')",
                (json.dumps({"category": "会员播客"}),))
    con.execute("UPDATE books SET topic_suggestion=NULL")
    db._m13_media_topics(con)
    assert con.execute("SELECT topic_suggestion FROM books").fetchone()[0] is None


def test_later_batches_see_names_proposed_earlier(tmp_path, monkeypatch):
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    a, b = _ep(c, "2026-01-01_美股一.m4a"), _ep(c, "2026-01-02_二.m4a")
    c.post("/api/media/topics/suggest", json={"ids": [a]})          # proposes 美股投资, not accepted yet
    seen = []
    orig = llm.complete
    monkeypatch.setattr(llm, "complete", lambda system, user, **k: (seen.append(system), orig(system, user, **k))[1])
    c.post("/api/media/topics/suggest", json={"ids": [b]})
    assert "美股投资" in seen[0].split("Existing topics:")[1]
