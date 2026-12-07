"""回顾 and 读完总结: the learner's records come back in 今日复习; a wrap-up of a book rests on their records."""
from datetime import datetime, timedelta, timezone

from lengine import daily, recall
from tests.fake_llm import FakeLLM
from tests.test_annotations import _book
from tests.test_assistant import _wait
from tests.test_pipeline import _app


def _rec(c, bid, **kw):
    body = {"kind": "highlight", "anchor": {"page": 1}, "quote": "能力圈的边界要清楚", "book_id": bid, "page": 1, **kw}
    r = c.post("/api/annotations", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_records_come_back_a_day_later_and_a_new_view_is_kept_apart(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    h = _rec(c, bid, kind="comment", text="要写下来")
    q = _rec(c, bid, kind="question", quote="边界在哪里呢呢", text="怎么判断边界？")
    gone = _rec(c, bid)
    c.post(f"/api/annotations/{gone['id']}/delete")
    assert daily.today(api.con)["records"] == []          # made today: not due yet
    later = datetime.now(timezone.utc) + timedelta(days=1, minutes=5)
    due = [r["record"]["id"] for r in recall.due(api.con, later)]
    assert due == [h["id"], q["id"]]                      # the deleted one stays out
    # how they see it now becomes a new 想法 on the same passage; the old note is unchanged
    out = recall.answer(api.con, h["id"], "good", "现在觉得要每季度复查一次", now=later)
    assert out["counted"] and out["days"] >= 1
    new = api.con.execute("SELECT kind, quote, tags FROM annotations WHERE id=?", (out["reflection_id"],)).fetchone()
    assert new["kind"] == "thought" and new["quote"] == h["quote"] and "回顾" in new["tags"]
    assert api.con.execute("SELECT body FROM notes WHERE id=?", (h["note_id"],)).fetchone()["body"] == "要写下来"
    item = recall.item(api.con, h["id"])
    assert item["views"][0]["text"] == "现在觉得要每季度复查一次" and not item["new"]
    # answered today: not again today, and the reflection itself is not a record to review
    assert [r["record"]["id"] for r in recall.due(api.con, later)] == [q["id"]]
    assert recall.answer(api.con, h["id"], "easy", now=later)["counted"] is False   # once per day
    # an open question can be closed from the review
    c.post(f"/api/review/record/{q['id']}", json={"rating": "hard", "resolved": True})
    assert api.con.execute("SELECT resolved_at FROM annotations WHERE id=?", (q["id"],)).fetchone()[0]
    assert c.post(f"/api/review/record/{q['id']}", json={"rating": "meh"}).status_code == 422
    assert c.post("/api/review/record/9999", json={"rating": "good"}).status_code == 404
    # a retried save (same card) adds no second view and no second review
    h2 = _rec(c, bid, kind="thought", quote="", text="另一个想法")
    body = {"rating": "good", "reflection": "又一次的看法", "client_id": "card-1"}
    first = c.post(f"/api/review/record/{h2['id']}", json=body).json()
    second = c.post(f"/api/review/record/{h2['id']}", json=body).json()
    assert first["reflection_id"] == second["reflection_id"]
    assert api.con.execute("SELECT count(*) FROM record_reviews WHERE annotation_id=?", (h2["id"],)).fetchone()[0] == 1
    assert api.con.execute("SELECT count(*) FROM links WHERE type='revisits' AND b_id=?", (h2["id"],)).fetchone()[0] == 1
    # the review log is append-only
    import sqlite3, pytest
    with pytest.raises(sqlite3.DatabaseError):
        api.con.execute("DELETE FROM record_reviews")


def test_records_share_the_daily_limit_and_come_every_fourth_turn(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    a = _rec(c, bid, kind="thought", quote="", text="想法一")
    api.con.execute("UPDATE annotations SET created_at=datetime('now','-2 days')")
    api.con.commit()
    t = c.get("/api/review/today").json()
    assert [r["id"] for r in t["records"]] == [a["id"]] and t["records_per_day"] == recall.RECORDS_PER_DAY
    nxt = c.post("/api/review/next", json={"skip": []}).json()   # no concept due: the record comes
    assert nxt["record"]["record"]["id"] == a["id"]
    assert c.post("/api/review/next", json={"skip": [], "skip_records": [a["id"]]}).json()["done"]
    before = daily.answered_today(api.con)
    c.post(f"/api/review/record/{a['id']}", json={"rating": "good"})
    assert daily.answered_today(api.con) == before + 1
    assert c.get("/api/review/today").json()["records"] == []


def test_wrapup_rests_on_the_learners_records(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    r = c.post("/api/ai/run", json={"task": "wrapup", "book_id": bid})
    assert r.status_code == 422 and "还没有阅读记录" in r.json()["detail"]
    _rec(c, bid, kind="comment", text="边界要自己写下来")
    _rec(c, bid, kind="favorite", quote="市场先生每天报价")
    r = c.post("/api/ai/run", json={"task": "wrapup", "book_id": bid})
    assert r.status_code == 200, r.text
    out = _wait(c, r.json()["id"])
    assert out["status"] == "draft" and out["label"] == "读完总结" and out["question"] is None
    srcs = {s["id"]: s for s in out["citations"]["sources"]}
    assert srcs["S1"]["text"] == "能力圈的边界要清楚" and "边界要自己写下来" in srcs["M1"]["text"]
    assert out["result"]["points"][0]["verified"]                 # quoted from a passage they marked
    assert [a["text"] for a in out["result"]["actions"]] == ["下周把能力圈写下来"]   # the unsupported one is dropped
    # the same records: no second run today; a new record: a new wrap-up
    assert c.post("/api/ai/run", json={"task": "wrapup", "book_id": bid}).json()["reused"]
    _rec(c, bid, kind="thought", quote="", text="又想到一点")
    again = c.post("/api/ai/run", json={"task": "wrapup", "book_id": bid}).json()
    assert not again.get("reused") and again["id"] != out["id"]


def test_source_ids_stay_out_of_the_prose():
    from lengine.assistant import _plain
    ids = {"M3": {}, "S7": {}}
    assert _plain("回看M3里的两次试验", ids) == "回看你的记录里的两次试验"
    assert _plain("对“估计值”（S7）的理解", ids) == "对“估计值”的理解"
    assert _plain("HSBC2 和 SB12 不是编号", ids) == "HSBC2 和 SB12 不是编号"
    assert _plain("M2 增速放缓，G20 峰会（M9）", ids) == "M2 增速放缓，G20 峰会（M9）"   # not this run's sources
    assert _plain("书中给出了估计方法（S7）", ids, set()) == "书中给出了估计方法"   # a source of the run, not cited
    assert _plain("结合 M3 的想法", ids, set()) == "结合 M3 的想法"   # a bare word is only replaced when cited
