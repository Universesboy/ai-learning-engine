"""AI 阅读助手: grounded in numbered sources with checked quotes, kept apart from the learner's records, capped per day."""
import time

from lengine import assistant
from tests.fake_llm import FakeLLM
from tests.test_annotations import _book
from tests.test_pipeline import _app


def _wait(c, out_id):
    for _ in range(100):
        r = c.get(f"/api/ai/{out_id}").json()
        if r["status"] != "running":
            return r
        time.sleep(0.05)
    raise AssertionError("still running")


class PricedFake(FakeLLM):
    """Says which model it is, so runs have a price (the plain fake has none)."""
    def model_for(self, purpose):
        return "claude-haiku-5-5"


def test_run_is_grounded_checked_and_kept_apart(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = _book(c)
    # one of the learner's records, which the assistant may quote as theirs
    c.post("/api/annotations", json={"kind": "thought", "anchor": {}, "quote": "", "book_id": bid,
                                     "text": "能力圈的边界要自己写下来"})
    before = c.get(f"/api/books/{bid}/annotations").json()
    r = c.post("/api/ai/run", json={"task": "explain", "book_id": bid, "quote": "能力圈的边界", "page": 1})
    assert r.status_code == 200, r.text
    out = _wait(c, r.json()["id"])
    assert out["status"] == "draft" and out["label"] == "深度解读" and out["quote"] == "能力圈的边界"
    pts = out["result"]["points"]
    good, made_up, question = pts[0], pts[1], pts[2]
    assert good["verified"] and good["cites"] == ["S1"]
    assert not made_up["verified"] and made_up["cites"] == [] and made_up["quote"] == ""   # quote not in the source: 证据不足
    assert question["type"] == "question" and question["verified"]
    mine = next(p for p in pts if p["cites"] and p["cites"][0].startswith("M"))   # the learner's note, cited as a source
    assert mine["type"] == "inference"   # called 'author' by the model, but a note is not what the book says
    srcs = {s["id"]: s for s in out["citations"]["sources"]}
    assert srcs["S1"]["title"] == "n" and srcs["S1"]["selected"] and srcs["S1"]["book_id"] == bid
    assert srcs["M1"]["annotation_id"] and "能力圈的边界要自己写下来" in srcs["M1"]["text"]
    # the AI never touches the learner's records; its result is a draft until saved
    assert c.get(f"/api/books/{bid}/annotations").json() == before
    assert c.get("/api/ai", params={"book_id": bid}).json()[0]["id"] == out["id"]
    assert c.get("/api/archive", params={"book_id": bid}).json()["ai"] == []
    saved = c.post(f"/api/ai/{out['id']}/save").json()
    assert saved["status"] == "saved" and saved["saved_at"]
    assert [a["id"] for a in c.get("/api/archive", params={"book_id": bid}).json()["ai"]] == [out["id"]]
    # the same request again today is not paid for twice
    again = c.post("/api/ai/run", json={"task": "explain", "book_id": bid, "quote": "能力圈的边界", "page": 1}).json()
    assert again["id"] == out["id"] and again["reused"]
    c.post(f"/api/ai/{out['id']}/delete")
    assert c.get("/api/ai", params={"book_id": bid}).json() == []
    # bad requests
    assert c.post("/api/ai/run", json={"task": "nope", "book_id": bid, "quote": "x"}).status_code == 422
    assert c.post("/api/ai/run", json={"task": "ask", "book_id": bid, "quote": "x"}).status_code == 422
    assert c.post("/api/ai/run", json={"task": "explain", "quote": "x"}).status_code == 422
    assert c.post("/api/ai/run", json={"task": "explain", "doc_path": "../x.md", "quote": "x"}).status_code == 422
    assert c.get("/api/ai/999").status_code == 404


def test_growth_document_and_apply_use_growth_notes(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    root = tmp_path / "growth"
    (root / "resources").mkdir(parents=True, exist_ok=True)
    (root / "resources" / "营销.md").write_text("早期客户要一个一个亲手拉，先别想规模化。\n\n## 渠道\n\n先做口碑。", encoding="utf-8")
    (root / "growth-map.md").write_text("# Growth Map\n\n目标：三个月拿到十个付费教练客户。", encoding="utf-8")
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    r = c.post("/api/ai/run", json={"task": "apply", "doc_path": "resources/营销.md", "quote": "早期客户要一个一个亲手拉"})
    assert r.status_code == 200, r.text
    out = _wait(c, r.json()["id"])
    ids = [s["id"] for s in out["citations"]["sources"]]
    assert "S1" in ids and "G1" in ids
    assert out["citations"]["sources"][0]["doc_path"] == "resources/营销.md"
    assert out["result"]["points"][0]["verified"]
    assert c.post("/api/ai/run", json={"task": "explain", "doc_path": "resources/没有.md", "quote": "x"}).status_code == 422


def test_daily_cap_needs_confirmation(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, PricedFake())
    bid = _book(c)
    assert c.get("/api/ai/budget").json() == {"cap": 1.0, "spent": 0.0}
    # $0.95 already spent today on the assistant: 95 calls of 100k input tokens at Haiku's $0.10/M
    api.con.executemany("INSERT INTO llm_usage(purpose, model, prompt_tokens, completion_tokens) VALUES ('assistant','claude-haiku-5-5',100000,0)",
                        [()] * 95)
    # spend on other purposes does not count
    api.con.execute("INSERT INTO llm_usage(purpose, model, prompt_tokens, completion_tokens) VALUES ('knowledge','claude-sonnet-5-5',9500000,0)")
    api.con.commit()
    assert c.get("/api/ai/budget").json()["spent"] == 0.95
    monkeypatch.setattr(assistant, "OUT_TOKENS", 200_000)   # this run is estimated at ~$0.10
    body = {"task": "critique", "book_id": bid, "quote": "能力圈的边界", "page": 1}
    over = c.post("/api/ai/run", json=body)
    assert over.status_code == 402 and "上限" in over.json()["detail"]
    ok = c.post("/api/ai/run", json={**body, "confirm": True})
    assert ok.status_code == 200 and _wait(c, ok.json()["id"])["status"] == "draft"


def test_day_starts_at_the_learners_midnight():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 7, 5, 30, tzinfo=timezone.utc)   # 22:30 on Dec 6 in UTC-7
    assert assistant._day_start_utc(420, now) == "2026-12-06 07:00:00"
    assert assistant._day_start_utc(0, now) == "2026-12-07 00:00:00"


def test_running_runs_count_against_the_cap_and_unpriced_models_still_cost(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, PricedFake())
    bid = _book(c)
    # a run still in progress counts at its estimate
    api.con.execute("INSERT INTO ai_outputs(task, book_id, body, citations, status) VALUES ('explain', ?, '', ?, 'running')",
                    (bid, '{"est": 1.0}'))
    api.con.commit()
    assert c.get("/api/ai/budget").json()["spent"] == 1.0
    assert c.post("/api/ai/run", json={"task": "critique", "book_id": bid, "quote": "能力圈的边界", "page": 1}).status_code == 402
    # a model with no price is counted at the fallback rate, not as free
    assert assistant._cost("some-other-model", 1_000_000, 0) == 1.0
    # a run cut off by a restart (old, and not running here) stops counting and shows as failed
    api.con.execute("UPDATE ai_outputs SET created_at=datetime('now','-6 minutes') WHERE status='running'")
    api.con.commit()
    assert c.get("/api/ai/budget").json()["spent"] == 0.0
    assert c.get("/api/ai", params={"book_id": bid}).json()[0]["status"] == "failed"
