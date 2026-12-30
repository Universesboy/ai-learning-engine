"""听完就用上: what counts as heard, the sentence, the questions on the heard parts and their way into review."""
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from lengine import assistant, daily, db, knowledge, listened, media, notes, practice

LINES = ["先想清楚什么情况下会亏钱，再去想能赚多少钱", "他每次开会之前都先写下反对自己的三个理由",
         "价格低不等于便宜，要看它以后能带来多少现金", "一个人最难的是承认自己看不懂的东西就不碰"]


def _con(minutes=20, transcript="ready"):
    con = db.connect(":memory:")
    con.execute("INSERT INTO books(id,title,source_type,duration_sec,transcript_status) VALUES (1,'一集','podcast',?,?)", (minutes * 60, transcript))
    if transcript == "ready":
        for i in range(minutes * 6):   # one line every 10 seconds, each line different
            con.execute("INSERT INTO media_cues(book_id,ord,t_start,t_end,text,text_s) VALUES (1,?,?,?,?,?)",
                        (i, i * 10, i * 10 + 10, "", f"第{i}句{LINES[i % 4]}"))
        for p in range(minutes // 5):
            con.execute("INSERT INTO pages(book_id,page,text,method,t_start,t_end) VALUES (1,?,'x','subtitle',?,?)", (p + 1, p * 300, p * 300 + 300))
        con.execute("INSERT INTO chapters(id,book_id,ord,title,page_start,page_end,map_status) VALUES (1,1,1,'第一段',1,?,'not_planned')", (minutes // 5,))
    con.commit()
    return con


class Model:
    """Writes one item per quote given; keeps what it was sent."""
    def __init__(self, *items):
        self.items, self.sent = list(items), []

    def complete(self, system, user, purpose="chat", json_mode=False):
        assert purpose == "listened"
        self.sent.append(user)
        return json.dumps({"items": self.items}, ensure_ascii=False)


def _item(name, quote, **k):
    return {"name": name, "summary": "摘要", "quote": quote, "dim": "understand", "qtype": "single_choice", "difficulty": 2,
            "prompt": f"{name}为什么成立？", "choices": ["A 对", "B 不对"], "answer": "A", "rubric": "", **k}


def _heard(con, *ranges, duration=1200):
    return listened.record(con, 1, list(ranges), duration)


def _written(con):
    assert _heard(con, (0, 1000))
    listened.write(con, 1, "先想亏，再想赚")


# ---- what counts as heard ----------------------------------------------------------------------------------
def test_a_bar_dragged_to_90_percent_is_not_heard_and_playing_is():
    con = _con()
    media.save_progress(con, 1, 1080, 1200)
    assert not _heard(con, (0, 5), (1080, 1090)) and listened.view(con, 1) is None
    assert not _heard(con, (0, 940)) and listened.view(con, 1) is None      # with the 10 s at the end: 79%
    assert _heard(con, (0, 960)) and listened.view(con, 1)["heard_sec"] == 970
    assert _heard(con, (0, 1200)) and _heard(con)                           # and with every save from then on
    assert con.execute("SELECT position_sec FROM playback").fetchone()[0] == 1080


def test_sittings_add_up_and_the_same_minutes_count_once():
    con = _con()
    assert not _heard(con, (0, 500)) and not _heard(con, (0, 500)) and not _heard(con, (100, 500))
    assert _heard(con, (500.5, 1000))
    assert json.loads(con.execute("SELECT ranges FROM listening").fetchone()[0]) == [[0, 1000]]


def test_strange_stretches_and_an_unknown_length():
    con = _con()
    assert listened.merge([(5, 5), (9, 3), (float("nan"), 4), (float("-inf"), 4), (-10, 2), (1190, 9999)], 1200) == [[0, 2], [1190, 1200]]
    assert not _heard(con, (300, 200)) and not con.execute("SELECT 1 FROM listening").fetchone()
    con.execute("UPDATE books SET duration_sec=NULL")
    assert not _heard(con, (0, 1000), duration=None) and listened.view(con, 1) is None
    assert _heard(con, (0, 1000), duration=1200)       # the length came later, nothing new was heard
    many = [(i * 4, i * 4 + 1) for i in range(700)]
    assert len(listened.merge(many)) == 700


# ---- the sentence ------------------------------------------------------------------------------------------
def test_the_sentence_comes_first_is_kept_once_and_needs_the_episode_heard():
    con = _con()
    with pytest.raises(listened.ListenedError):
        listened.write(con, 1, "还没听")
    _heard(con, (0, 1000))
    with pytest.raises(listened.ListenedError):
        listened.write(con, 1, "   ")
    with pytest.raises(listened.ListenedError, match="先写"):
        listened.ask(con, lambda: Model(), 1)
    listened.write(con, 1, "先想亏，再想赚")
    v = listened.write(con, 1, "先想亏，再想赚")
    assert v["written"] and not v["done"]
    n = notes.for_book(con, 1)
    assert [(x["body"], x["tags"]) for x in n] == [("先想亏，再想赚", [listened.TAG])]
    listened.write(con, 1, "在另一台设备上写的另一句")          # an older page still asking: nothing written is lost
    assert {x["body"] for x in notes.for_book(con, 1)} == {"先想亏，再想赚", "在另一台设备上写的另一句"}


def test_without_subtitles_it_ends_with_the_sentence():
    con = _con(transcript="pending")
    _heard(con, (0, 1000))
    assert [e["id"] for e in listened.waiting(con)] == [1]
    v = listened.write(con, 1, "值得再听一遍")
    assert v["done"] and not v["can_ask"] and listened.waiting(con) == []
    with pytest.raises(listened.ListenedError, match="没有字幕"):
        listened.ask(con, lambda: pytest.fail("no model call"), 1)


# ---- the questions -----------------------------------------------------------------------------------------
def test_questions_come_from_the_heard_part_and_answers_enter_review():
    con = _con()
    _heard(con, (200, 1200))
    listened.write(con, 1, "先想亏，再想赚")
    m = Model(_item("先算亏损", "第40句先想清楚什么情况下会亏钱"), _item("没听到的", "第3句一个人最难的是承认自己"),
              _item("编的", "字幕里根本没有的一句话"), _item("答案不在选项里", LINES[1], answer="D"),
              _item("没有字母的选项", LINES[1], choices=["看懂再买", "看价格就买"], answer="看懂再买"), _item("回忆给了选项", LINES[1], dim="recall"),
              _item("写反对理由", "他每次开会之前都先写下反对自己", dim="recall", qtype="short_answer", choices=None, answer=None, rubric=["三个", "反对自己的理由"]))
    v = listened.ask(con, lambda: m, 1)
    assert "先想亏，再想赚" in m.sent[0] and "第3句" not in m.sent[0] and "第20句" in m.sent[0]
    assert [q["prompt"] for q in v["questions"]] == ["先算亏损为什么成立？", "写反对理由为什么成立？"]
    assert "answer" not in v["questions"][0]
    assert tuple(con.execute("SELECT answer, rubric FROM questions WHERE qtype='short_answer'").fetchone()) == ("三个；反对自己的理由",) * 2
    c = con.execute("SELECT * FROM concepts WHERE name='先算亏损'").fetchone()
    assert (c["chapter_id"], json.loads(c["pages"])) == (1, [2])          # line 40 starts at 400 s, in the second 5 minutes
    listened.ask(con, lambda: pytest.fail("asked twice"), 1)
    now = datetime.now(timezone.utc)
    assert daily.queue(con, now) == [] and [e["id"] for e in listened.waiting(con)] == [1]
    practice.grade(con, None, v["questions"][0]["id"], "A", 3, now=now)
    assert daily.queue(con, now + timedelta(days=1))[0]["name"] == "先算亏损"
    practice.feedback.save(con, v["questions"][1]["id"], "wrong")       # put aside counts as dealt with
    assert listened.view(con, 1)["done"] and listened.waiting(con) == []


def test_an_idea_already_on_the_map_is_reused_and_a_later_map_keeps_answers():
    con = _con()
    con.execute("INSERT INTO concepts(id,book_id,chapter_id,key,name,kind,form,pages) VALUES (7,1,1,'k','先算亏损','concept','definition','[1]')")
    _written(con)
    v = listened.ask(con, lambda: Model(_item("先算亏损", LINES[0]), _item("新的", LINES[2])), 1)
    assert v["questions"][0]["concept_id"] == 7
    practice.grade(con, None, v["questions"][0]["id"], "A", 3)

    class Map:
        def complete(self, *a, **k):
            return json.dumps({"concepts": [{"key": k, "name": f"别的{k}", "summary": "s", "kind": "concept", "form": "definition",
                                             "requires": [], "pages": [1]} for k in "xyz"]})
    knowledge.build_chapter_map(con, Map(), 1)
    assert con.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
    v = listened.view(con, 1)
    assert len(v["questions"]) == 2 and not v["done"]          # the one not answered yet is still there to answer


def test_a_failed_call_a_useless_answer_and_a_full_day_cost_nothing_written(monkeypatch):
    con = _con()
    _written(con)

    class Down:
        def complete(self, *a, **k):
            raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        listened.ask(con, Down, 1)
    with pytest.raises(listened.ListenedError, match="没有出成题"):
        listened.ask(con, lambda: Model(_item("编的", "字幕里根本没有的一句话")), 1)
    con.execute("INSERT INTO llm_usage(purpose, model, prompt_tokens, completion_tokens) VALUES ('listened','claude-haiku-5-5',0,3000000)")
    assert assistant.spent_today(con) == 1.5          # counted with the assistant's
    with pytest.raises(assistant.BudgetExceeded):
        listened.ask(con, lambda: Model(_item("x", LINES[0])), 1)
    assert con.execute("SELECT count(*) FROM concepts").fetchone()[0] == con.execute("SELECT count(*) FROM questions").fetchone()[0] == 0
    assert listened.view(con, 1)["written"] and not listened.view(con, 1)["done"]


def test_a_long_episode_is_sampled_over_all_of_it():
    con = _con(minutes=600)
    _heard(con, (0, 36000), duration=36000)
    blocks = listened._sample(listened.heard_cues(con, 1, [[0, 36000]]))
    n = sum(len(c["text_s"]) for b in blocks for c in b)
    assert listened.MAX_CHARS * 0.9 < n < listened.MAX_CHARS * 1.05 and len(blocks) == listened.SAMPLES
    assert blocks[-1][0]["t_start"] > 30000


def test_dismissed_and_old_ones_leave_the_review_page():
    con = _con()
    _heard(con, (0, 1000))
    assert listened.dismiss(con, 1)["done"] and listened.waiting(con) == []
    con.execute("UPDATE listening SET dismissed_at=NULL, heard_at=datetime('now','-20 days')")
    assert listened.waiting(con) == [] and not listened.view(con, 1)["done"]     # still on the episode's own page


# ---- the way in: the routes --------------------------------------------------------------------------------
def test_routes_double_submit_cap_and_delete(tmp_path, monkeypatch):
    from lengine import api as core
    con = db.connect(tmp_path / "e.db")
    con.close()
    src = _con()
    con = db.ThreadLocalConnection(tmp_path / "e.db")
    for t in ("books", "media_cues", "pages", "chapters"):
        for r in src.execute(f"SELECT * FROM {t}"):
            con.execute(f"INSERT INTO {t}({','.join(r.keys())}) VALUES ({','.join('?' * len(r))})", tuple(r))
    con.commit()
    monkeypatch.setattr(core, "con", con)
    m = Model(_item("先算亏损", LINES[0]))
    monkeypatch.setattr(core, "llm", lambda: m)
    c = TestClient(core.app)
    assert c.get("/api/media/1").json()["listened"] is None
    assert c.post("/api/media/1/progress", json={"position": 9}).json()["heard"] is False      # an old page still open
    r = c.post("/api/media/1/progress", json={"position": 1000, "duration": 1200, "heard": [[0, 1000]]})
    assert r.json()["heard"] is True
    assert [e["id"] for e in c.get("/api/review/today").json()["listened"]] == [1]
    assert c.post("/api/media/1/takeaway", json={"text": ""}).status_code == 409
    assert c.post("/api/media/1/takeaway", json={"text": "一句"}).json()["written"]
    monkeypatch.setattr(assistant, "CAP_USD", 0.0)
    assert c.post("/api/media/1/listened/questions").status_code == 402
    monkeypatch.setattr(assistant, "CAP_USD", 1.0)
    got = []
    ts = [threading.Thread(target=lambda: got.append(c.post("/api/media/1/listened/questions").json())) for _ in range(3)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(m.sent) == 1 and len({g["questions"][0]["id"] for g in got}) == 1
    assert c.delete("/api/books/1").status_code == 200
    assert con.execute("SELECT count(*) FROM listening").fetchone()[0] == 0 and con.execute("SELECT count(*) FROM notes").fetchone()[0] == 1


def test_a_failed_save_leaves_no_lock_and_the_version_before_can_still_delete(monkeypatch):
    con = _con()
    _written(con)
    monkeypatch.setattr(practice, "store_question", lambda *a: (_ for _ in ()).throw(sqlite3.IntegrityError("x")))
    with pytest.raises(sqlite3.IntegrityError):
        listened.ask(con, lambda: Model(_item("x", LINES[0])), 1)
    assert not con.in_transaction and con.execute("SELECT count(*) FROM concepts").fetchone()[0] == 0
    con.execute("DELETE FROM chapters")               # as every delete does first
    con.execute("DELETE FROM books WHERE id=1")       # code that knows nothing of listening (a rollback, merging books)
    assert con.execute("SELECT count(*) FROM listening").fetchone()[0] == 0


def test_migration_18_only_adds(tmp_path):
    p = tmp_path / "engine.db"
    con = sqlite3.connect(p)
    con.isolation_level = None
    con.executescript(db.BASE_SCHEMA)
    for i in range(17):
        con.execute("BEGIN"); db.MIGRATIONS[i](con); con.execute(f"PRAGMA user_version = {i + 1}"); con.execute("COMMIT")
    con.execute("INSERT INTO books(id,title,source_type) VALUES (1,'一集','podcast')")
    con.execute("INSERT INTO playback(book_id,position_sec,duration_sec) VALUES (1,900,1000)")
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE '%fts%'")]
    before = {t: con.execute(f"SELECT * FROM {t}").fetchall() for t in tables}
    con.close()
    con = db.connect(p)
    assert {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t}")] for t in tables} == before
    assert con.execute("SELECT count(*) FROM listening").fetchone()[0] == 0     # an old position is not taken for listening
    assert list(tmp_path.glob("engine.db.bak-v17-*"))
