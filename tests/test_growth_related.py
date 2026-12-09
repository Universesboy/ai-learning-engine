"""跨文章关联: suggestions pair texts the learner already has, nothing is linked until they accept, and a dismissed
pair is not offered again. All data is made up; vectors come from the deterministic fake embedder."""
import importlib

import pytest
from fastapi.testclient import TestClient

from lengine import annotations, db, embed, growth_related as gr, growth_store as gs
from tests.fake_llm import FakeEmbedder


@pytest.fixture
def con():
    c = db.connect(":memory:")
    db.migrate(c)
    return c


def _readings(con, tmp_path):
    a = gs.create_review(con, gs.add_article(con, tmp_path, title="假文章甲", text="正文甲")["book_id"])
    b = gs.create_review(con, gs.add_article(con, tmp_path, title="假文章乙", text="正文乙")["book_id"])
    c = gs.create_review(con, gs.add_article(con, tmp_path, title="假文章丙", text="正文丙")["book_id"])
    return a, b, c


def test_suggestions_pair_real_texts_and_wait_for_the_learner(con, tmp_path):
    a, b, c = _readings(con, tmp_path)
    emb = FakeEmbedder()
    assert gr.suggest(con, a["id"], embedder=emb)["items"] == []                     # nothing written yet: nothing suggested
    na = gs.add_review_note(con, a["id"], "前十个客户要一个一个亲手找来")
    gs.add_review_note(con, a["id"], "完全无关的一句话abcdefg")
    hb = annotations.create(con, kind="highlight", anchor={}, quote="前十个客户要一个一个亲手找来", book_id=b["book_id"], page=3)
    gs.add_review_note(con, c["id"], "定价先于产品xyz", kind="reflection")
    got = gr.suggest(con, a["id"], embedder=emb)
    assert got["available"] and [i["review_id"] for i in got["items"]] == [b["id"]]   # 丙 is not close: not offered
    it = got["items"][0]
    assert (it["mine"]["kind"], it["mine"]["id"], it["mine"]["label"]) == ("note", na["id"], "我的笔记")
    assert (it["theirs"]["kind"], it["theirs"]["id"], it["theirs"]["page"]) == ("annotation", hb["id"], 3)
    assert it["mine"]["text"] == it["theirs"]["text"] == "前十个客户要一个一个亲手找来" and it["score"] >= gr.MIN_SCORE
    assert gs.review(con, a["id"])["links"] == []                                    # looking links nothing
    with pytest.raises(gs.GrowthDataError):                                          # a text that is not that reading's
        gr.decide(con, a["id"], b["id"], "accept", {"kind": "note", "id": 999}, {"kind": "annotation", "id": hb["id"]})
    done = gr.decide(con, a["id"], b["id"], "accept", {"kind": "note", "id": na["id"]}, {"kind": "annotation", "id": hb["id"]})
    link = gs.review(con, a["id"])["links"][0]
    assert done["status"] == "accepted" and (link["kind"], link["ref_id"], link["origin"]) == ("review", b["id"], "suggested")
    assert "前十个客户要一个一个亲手找来" in link["note"] and "假文章乙" in link["note"]   # the tie says what it rests on
    assert gr.suggest(con, a["id"], embedder=emb)["items"] == []                     # already tied: not offered again
    assert gr.suggest(con, b["id"], embedder=emb)["items"] == []                     # ... from the other side either
    gs.unlink(con, link["id"])
    assert [i["review_id"] for i in gr.suggest(con, a["id"], embedder=emb)["items"]] == [b["id"]]
    assert gr.decide(con, b["id"], a["id"], "dismiss")["status"] == "dismissed"
    assert gr.suggest(con, a["id"], embedder=emb)["items"] == [] and gs.review(con, a["id"])["links"] == []
    assert con.execute("SELECT count(*) FROM ai_suggestions WHERE kind='link'").fetchone()[0] == 2   # one accepted, one dismissed


def test_suggestions_follow_edits_and_deletes(con, tmp_path):
    from lengine import notes
    a, b, _ = _readings(con, tmp_path)
    emb = FakeEmbedder()
    na = gs.add_review_note(con, a["id"], "渠道要先选一个集中打")
    nb = gs.add_review_note(con, b["id"], "渠道要先选一个集中打")
    assert len(gr.suggest(con, a["id"], embedder=emb)["items"]) == 1
    notes.update(con, nb["id"], body="改成了别的内容qwerty")                           # an edit re-embeds
    assert gr.suggest(con, a["id"], embedder=emb)["items"] == []
    notes.update(con, nb["id"], body="渠道要先选一个集中打")
    notes.set_deleted(con, na["id"], True)                                           # a deleted note is no basis
    assert gr.suggest(con, a["id"], embedder=emb)["items"] == []
    notes.set_deleted(con, na["id"], False)
    gs.set_deleted(con, "review", b["id"], True)                                     # nor is a deleted reading
    assert gr.suggest(con, a["id"], embedder=emb)["items"] == []
    with pytest.raises(gs.GrowthDataError):
        gr.decide(con, a["id"], b["id"], "dismiss")
    with pytest.raises(gs.GrowthDataError):
        gr.decide(con, a["id"], a["id"], "dismiss")

    class Broken:
        def passages(self, texts):
            raise RuntimeError("no model")
    gs.set_deleted(con, "review", b["id"], False)
    gs.add_review_note(con, b["id"], "一条还没有向量的新笔记")
    assert gr.suggest(con, a["id"], embedder=Broken())["available"] is False          # says so, instead of "nothing related"


def test_related_api(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    embed.set_embedder(FakeEmbedder())
    c = TestClient(api.app)
    ids = []
    for t in ("假文章甲", "假文章乙"):
        r = c.post("/api/growth/reviews", json={"title": t, "text": "正文" + t}).json()
        ids.append(r["id"])
        n = c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "同一句判断同一句判断"}).json()
        ids.append(n["id"])
    ra, na, rb, nb = ids
    got = c.get(f"/api/growth/reviews/{ra}/related").json()
    assert [i["review_id"] for i in got["items"]] == [rb]
    body = {"other_id": rb, "action": "accept", "mine": {"kind": "note", "id": na}, "theirs": {"kind": "note", "id": nb}}
    assert c.post(f"/api/growth/reviews/{ra}/related", json={**body, "action": "x"}).status_code == 422
    assert c.post(f"/api/growth/reviews/{ra}/related", json=body).json()["status"] == "accepted"
    assert c.get(f"/api/growth/reviews/{rb}").json()["links"][0]["ref_id"] == ra
    assert c.get(f"/api/growth/reviews/{ra}/related").json()["items"] == []
    assert c.get("/api/growth/reviews/999/related").status_code == 404


def test_accept_never_overwrites_the_learners_own_link(con, tmp_path):
    a, b, _ = _readings(con, tmp_path)
    emb = FakeEmbedder()
    na = gs.add_review_note(con, a["id"], "渠道要先选一个集中打")
    hb = annotations.create(con, kind="highlight", anchor={}, quote="短", text="渠道要先选一个集中打", book_id=b["book_id"], page=2)
    it = gr.suggest(con, a["id"], embedder=emb)["items"][0]
    assert it["theirs"]["text"] == "短\n我的批注：渠道要先选一个集中打"               # what is shown is what was compared
    mine, theirs = {"kind": "note", "id": na["id"]}, {"kind": "annotation", "id": hb["id"]}
    own = gs.link(con, "review", b["id"], "review", a["id"], note="我自己写的理由")    # by hand, the other way round
    with pytest.raises(gs.GrowthDataError):                                          # a stale suggestion cannot touch it
        gr.decide(con, a["id"], b["id"], "accept", mine, theirs)
    gs.unlink(con, own["id"])
    back = gr.decide(con, a["id"], b["id"], "accept", mine, theirs)["link"]
    assert (back["id"], back["note"], back["origin"]) == (own["id"], "我自己写的理由", "user")
    assert con.execute("SELECT count(*) FROM links WHERE a_kind='review' AND b_kind='review'").fetchone()[0] == 1
    gs.unlink(con, own["id"])
    gr.decide(con, a["id"], b["id"], "dismiss")
    gr.decide(con, b["id"], a["id"], "dismiss")                                      # twice is remembered once
    assert con.execute("SELECT count(*) FROM ai_suggestions WHERE status='dismissed'").fetchone()[0] == 1
    again = gs.create_review(con, a["book_id"])                                      # a second reading of the same source
    with pytest.raises(gs.GrowthDataError):
        gr.decide(con, a["id"], again["id"], "dismiss")


def test_note_check_compares_my_notes_with_the_source(tmp_path, monkeypatch):
    """对照原文看我的笔记: an assistant run over the learner's review notes and the closest passages of the source.
    It is kept in ai_outputs; the notes are untouched; the same notes on the same day are not paid for twice."""
    from tests.fake_llm import FakeLLM
    from tests.test_assistant import _wait
    from tests.test_pipeline import _app
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    text = "前十个客户要一个一个亲手找来。\n\n不要一开始就想规模化，先做不能规模化的事情。"
    r = c.post("/api/growth/reviews", json={"title": "假文章甲", "text": text}).json()
    bid = r["book_id"]
    no = c.post("/api/ai/run", json={"task": "note_check", "book_id": bid})
    assert no.status_code == 422 and "还没有你的笔记" in no.json()["detail"]
    n = c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "前十个客户要一个一个亲手找来，我理解是先靠人脉"}).json()
    c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "和我的产品的关系还没想清楚", "kind": "reflection"})
    run = c.post("/api/ai/run", json={"task": "note_check", "book_id": bid})
    assert run.status_code == 200, run.text
    out = _wait(c, run.json()["id"])
    assert out["status"] == "draft" and out["label"] == "对照原文看我的笔记"
    srcs = {s["id"]: s for s in out["citations"]["sources"]}
    assert "前十个客户" in srcs["S1"]["text"] and srcs["M1"]["text"].startswith("（我的笔记）") and srcs["M2"]["text"].startswith("（我的思考）")
    pts = out["result"]["points"]
    assert pts[0]["verified"] and not pts[1]["verified"]                           # the made-up quote is marked, not trusted
    assert c.get(f"/api/growth/reviews/{r['id']}").json()["my_notes"][0]["body"] == n["body"]   # their words are untouched
    assert [a["task"] for a in c.get(f"/api/growth/reviews/{r['id']}").json()["ai"]] == ["note_check"]
    assert c.post("/api/ai/run", json={"task": "note_check", "book_id": bid}).json()["reused"]
    c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "又补了一条"})
    assert not c.post("/api/ai/run", json={"task": "note_check", "book_id": bid}).json().get("reused")
    bare = c.post("/api/growth/reviews", json={"title": "只有标题的假书"}).json()
    c.post(f"/api/growth/reviews/{bare['id']}/notes", json={"body": "随便写一句"})
    none = c.post("/api/ai/run", json={"task": "note_check", "book_id": bare["book_id"]})
    assert none.status_code == 422 and "没有保存原文" in none.json()["detail"]
    assert c.post("/api/ai/run", json={"task": "note_check", "doc_path": "journal.md"}).status_code == 422


def test_note_check_uses_the_newest_notes_and_gives_each_one_a_passage(tmp_path, monkeypatch):
    """More notes than fit: the newest ones are compared (a new note always changes the run), each note's closest
    passage comes before anyone's second, and a passage is not cut before the part that matched."""
    from lengine import assistant
    from tests.fake_llm import FakeLLM
    from tests.test_pipeline import _app
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    words = ["定价", "获客", "留存", "复购", "口碑", "渠道", "文案", "漏斗", "访谈", "竞品", "定位", "品牌", "社群", "裂变", "续费"]
    paras = [f"第{i}节讲{w}。" + "这里是铺垫的话。" * 135 + f"关键句：{w}要先小范围验证{i}。" for i, w in enumerate(words)]
    r = c.post("/api/growth/reviews", json={"title": "假长文", "text": "\n\n".join(paras)}).json()
    for i, w in enumerate(words[:14]):
        c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": f"{w}要先小范围验证{i}"})
    g = assistant.gather(api.con, task="note_check", book_id=r["book_id"], doc_path=None, quote="", question="")
    notes = [s for s in g["sources"] if s["id"].startswith("M")]
    passages = [s for s in g["sources"] if s["id"].startswith("S")]
    assert len(notes) == 12 and "获客" not in notes[0]["text"] and "裂变" in notes[-1]["text"]   # the oldest two are left out
    assert all("book_id" not in s for s in notes) and "14 notes" in g["partial"]
    assert len(passages) == 8 and len({s["text"] for s in passages}) == 8
    for s, w in zip(passages, words[2:10]):                      # one passage per note, whole: the matching line is at its end
        assert f"关键句：{w}要先小范围验证" in s["text"]
    c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "续费要先小范围验证14"})
    g2 = assistant.gather(api.con, task="note_check", book_id=r["book_id"], doc_path=None, quote="", question="")
    assert g2["version"] != g["version"] and "续费" in g2["sources"][-1]["text"]


def test_ai_proposes_a_level_from_my_records_and_i_decide(tmp_path, monkeypatch):
    """提议能力等级: refused without a record tied to the skill; the proposal is held to the rules of a manual
    assessment and waits in ai_suggestions; only the learner's answer writes an assessment."""
    from tests.fake_llm import FakeLLM
    from tests.test_assistant import _wait
    from tests.test_pipeline import _app
    llm = FakeLLM()
    api, c = _app(tmp_path, monkeypatch, llm)
    sk = c.post("/api/growth/skills", json={"name": "定价"}).json()
    c.post(f"/api/growth/skills/{sk['id']}/assess", json={"level": 2, "evidence_type": "self"})
    run = lambda: c.post("/api/ai/run", json={"task": "assess", "doc_path": f"skill:{sk['id']}"})
    none = run()
    assert none.status_code == 422 and "还没有可以依据的记录" in none.json()["detail"]
    assert c.post("/api/ai/run", json={"task": "wrapup", "doc_path": f"skill:{sk['id']}"}).status_code == 422
    assert c.post("/api/ai/run", json={"task": "assess", "doc_path": "skill:999"}).status_code == 422
    r = c.post("/api/growth/reviews", json={"title": "假文章乙", "text": "先定价再做产品。"}).json()
    note = c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "我的理解：先问愿意付多少，再决定做什么"}).json()
    c.post("/api/growth/links", json={"a_kind": "skill", "a_id": sk["id"], "b_kind": "review", "b_id": r["id"], "type": "evidence"})
    out = _wait(c, run().json()["id"])
    p = out["result"]["proposal"]
    # asked for level 6 on a "project" with only a reading note behind it: lowered to what a note can carry
    assert (p["level"], p["asked"], p["evidence_type"], p["cites"]) == (4, 6, "recall", ["M1"])
    assert (p["evidence_kind"], p["evidence_id"], p["current"]) == ("note", note["id"], 2) and "M1" not in p["reason"]
    assert out["suggestion"]["status"] == "pending" and out["doc_path"] == f"skill:{sk['id']}"
    assert c.get(f"/api/growth/skills/{sk['id']}").json()["level"]["level"] == 2           # nothing written yet
    assert run().json()["reused"]
    sid = p["suggestion_id"]
    assert c.post(f"/api/growth/suggestions/{sid}/decide", json={"action": "accept", "level": 5}).status_code == 422   # the manual rule holds
    assert api.con.execute("SELECT status FROM ai_suggestions WHERE id=?", (sid,)).fetchone()[0] == "pending"
    ok = c.post(f"/api/growth/suggestions/{sid}/decide", json={"action": "accept", "level": 3}).json()
    a = c.get(f"/api/growth/skills/{sk['id']}").json()["assessments"][0]
    assert ok["status"] == "accepted" and (a["level"], a["source"], a["evidence_type"]) == (3, "ai_confirmed", "recall")
    assert a["note"].startswith("（AI 提议第 4 级，我改成第 3 级）")
    assert c.get(f"/api/ai/{out['id']}").json()["suggestion"] == {**c.get(f"/api/ai/{out['id']}").json()["suggestion"], "status": "accepted", "level": 3}
    assert c.post(f"/api/growth/suggestions/{sid}/decide", json={"action": "dismiss"}).status_code == 422   # answered once
    # a new assessment makes it a new question; a proposal that cites no record is not offered; a dismissed one is kept
    llm.proposal = {"level": 7, "evidence_type": "feedback", "cites": [], "reason": "猜的"}
    out2 = _wait(c, run().json()["id"])
    assert out2["id"] != out["id"] and out2["result"]["proposal"] is None and out2["suggestion"] is None
    c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "又想到：保证条款也是价格的一部分"})
    llm.proposal = {"level": 3, "evidence_type": "self", "cites": ["M1"], "reason": ""}
    out3 = _wait(c, run().json()["id"])
    assert out3["result"]["proposal"]["evidence_type"] == "recall"
    assert c.post(f"/api/growth/suggestions/{out3['result']['proposal']['suggestion_id']}/decide", json={"action": "dismiss"}).json() == {"status": "dismissed"}
    assert len(c.get(f"/api/growth/skills/{sk['id']}").json()["assessments"]) == 2
    assert [x[0] for x in api.con.execute("SELECT status FROM ai_suggestions WHERE kind='assessment' ORDER BY id")] == ["accepted", "dismissed"]


def test_a_level_of_practice_needs_a_project_record(tmp_path, monkeypatch):
    """A proposal reaches 用过一次 or higher only when it cites a finished task or a result of a linked project;
    an unfinished task, a task with nothing delivered and a deleted review are not records to judge from."""
    from lengine import growth_assess as ga
    from tests.fake_llm import FakeLLM
    from tests.test_pipeline import _app
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    con = api.con
    sk = c.post("/api/growth/skills", json={"name": "销售"}).json()
    pj = c.post("/api/growth/projects", json={"name": "假项目"}).json()
    done = c.post(f"/api/growth/projects/{pj['id']}/tasks", json={"title": "做 5 次对话"}).json()
    c.patch(f"/api/growth/tasks/{done['id']}", json={"status": "done", "deliverable": "5 份对话记录"})
    bare = c.post(f"/api/growth/projects/{pj['id']}/tasks", json={"title": "没写交付物"}).json()
    c.patch(f"/api/growth/tasks/{bare['id']}", json={"status": "done"})
    c.post(f"/api/growth/projects/{pj['id']}/tasks", json={"title": "还没做", "deliverable": "计划"})
    r = c.post("/api/growth/reviews", json={"title": "假文章丙", "text": "正文。"}).json()
    c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "一条笔记"})
    for kind, rid in (("project", pj["id"]), ("review", r["id"])):
        c.post("/api/growth/links", json={"a_kind": "skill", "a_id": sk["id"], "b_kind": kind, "b_id": rid})
    g = ga.gather(con, f"skill:{sk['id']}")
    ms = [s for s in g["sources"] if s["id"].startswith("M")]
    assert [(s["evidence_kind"], s["evidence_id"]) for s in ms] == [("task", done["id"]), ("note", 1)] and g["current"] is None
    assert ms[0]["id"] == "M1"                                         # project records first, whatever was linked first
    p = ga.proposal({"level": 5, "evidence_type": "project", "cites": ["M2", "M1"], "reason": "做过"}, g)
    assert (p["level"], p["evidence_type"], p["evidence_kind"], p["evidence_id"]) == (5, "project", "task", done["id"])
    assert ga.proposal({"level": 5, "evidence_type": "project", "cites": ["M2"]}, g)["level"] == 4     # the note alone
    for word in ("exercise", "feedback"):        # a note is not practice, whatever the model calls it
        low = ga.proposal({"level": 7, "evidence_type": word, "cites": ["M2"]}, g)
        assert (low["level"], low["evidence_type"], low["evidence_kind"]) == (4, "recall", "note")
    up = ga.proposal({"level": 5, "evidence_type": "recall", "cites": ["M1"]}, g)   # and a finished task is not mere recall
    assert (up["level"], up["asked"], up["evidence_type"]) == (5, 5, "project")
    assert ga.proposal({"level": 3, "cites": [{"id": "M1"}, ["M1"]]}, g) is None and ga.proposal({"level": 3, "cites": 5}, g) is None
    assert ga.proposal({"level": True, "cites": ["M1"]}, g) is None and ga.proposal({"level": 9, "cites": ["M1"]}, g) is None
    c.post(f"/api/growth/review/{r['id']}/delete", json={"on": True})
    assert len([s for s in ga.gather(con, f"skill:{sk['id']}")["sources"] if s["id"].startswith("M")]) == 1
    # many readings linked before the project do not crowd its records out; a task of a deleted project is not counted
    for i in range(4):
        x = c.post("/api/growth/reviews", json={"title": f"假文章{i}", "text": "正文。"}).json()
        for k in range(5):
            c.post(f"/api/growth/reviews/{x['id']}/notes", json={"body": f"笔记 {i}-{k}"})
        c.post("/api/growth/links", json={"a_kind": "skill", "a_id": sk["id"], "b_kind": "review", "b_id": x["id"]})
    kinds = [s["evidence_kind"] for s in ga.gather(con, f"skill:{sk['id']}")["sources"] if s["id"].startswith("M")]
    assert kinds == ["task"] + ["note"] * 11
    pj2 = c.post("/api/growth/projects", json={"name": "假项目二"}).json()
    t2 = c.post(f"/api/growth/projects/{pj2['id']}/tasks", json={"title": "直接关联的任务"}).json()
    c.patch(f"/api/growth/tasks/{t2['id']}", json={"status": "done", "evidence": "截图"})
    c.post("/api/growth/links", json={"a_kind": "skill", "a_id": sk["id"], "b_kind": "task", "b_id": t2["id"]})
    assert [s.get("evidence_kind") for s in ga.gather(con, f"skill:{sk['id']}")["sources"]].count("task") == 2
    c.post(f"/api/growth/project/{pj2['id']}/delete", json={"on": True})
    assert [s.get("evidence_kind") for s in ga.gather(con, f"skill:{sk['id']}")["sources"]].count("task") == 1


def test_an_accepted_ai_level_is_dated_by_the_learners_own_day(tmp_path, monkeypatch):
    """The container's clock is UTC: accepting an AI level proposal at 6 PM in Vancouver used to date the
    assessment tomorrow. The page sends its own date (server day ± 1); an old page that sends none still works."""
    from datetime import date, timedelta
    from tests.fake_llm import FakeLLM
    from tests.test_assistant import _wait
    from tests.test_pipeline import _app
    from lengine import growth_store
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    sk = c.post("/api/growth/skills", json={"name": "定价"}).json()
    r = c.post("/api/growth/reviews", json={"title": "假文章丁", "text": "先定价再做产品。"}).json()
    c.post("/api/growth/links", json={"a_kind": "skill", "a_id": sk["id"], "b_kind": "review", "b_id": r["id"]})
    server = date(2026, 12, 9)
    monkeypatch.setattr(growth_store, "server_day", lambda: server)     # the clock cannot cross midnight mid-test

    def proposal(n: int) -> int:
        c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": f"我的理解{n}：先问愿意付多少"})   # a new record = a new run
        out = _wait(c, c.post("/api/ai/run", json={"task": "assess", "doc_path": f"skill:{sk['id']}"}).json()["id"])
        return out["result"]["proposal"]["suggestion_id"]

    local = (server - timedelta(days=1)).isoformat()            # evening in Vancouver: the server is a day ahead
    sid = proposal(1)
    for bad in ((server - timedelta(days=2)).isoformat(), "明天"):
        assert c.post(f"/api/growth/suggestions/{sid}/decide", json={"action": "accept", "today": bad}).status_code == 422
    assert c.post(f"/api/growth/suggestions/{sid}/decide", json={"action": "accept", "today": local}).json()["status"] == "accepted"
    assert c.get(f"/api/growth/skills/{sk['id']}").json()["assessments"][0]["assessed_on"] == local
    sid = proposal(2)
    c.post(f"/api/growth/suggestions/{sid}/decide", json={"action": "accept"})
    assert c.get(f"/api/growth/skills/{sk['id']}").json()["assessments"][0]["assessed_on"] == server.isoformat()
    sid = proposal(3)
    assert c.post(f"/api/growth/suggestions/{sid}/decide", json={"action": "dismiss", "today": "x"}).json() == {"status": "dismissed"}
