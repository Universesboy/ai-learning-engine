"""The loop that lets the app fit itself to the learner: the next dimension the day after, questions written from what
the learner did, and the learner's word on a question."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from lengine import dashboard, daily, db, feedback, insights, mastery, pipeline, practice, profile

T0 = datetime(2026, 12, 25, 23, 8, tzinfo=timezone.utc)      # when the five live answers were given
DAY = timedelta(days=1)


def _con(n=5):
    con = db.connect(":memory:")
    con.execute("INSERT INTO books(id,title) VALUES (1,'书')")
    for i in range(1, n + 1):
        con.execute("INSERT INTO concepts(id,book_id,key,name,kind,form,summary) VALUES (?,1,?,?,'concept','text','摘要')", (i, f"k{i}", f"概念{i}"))
    con.commit()
    return con


def _answer(con, cid, dim, right, when, difficulty=2, prompt=None):
    qid = con.execute("INSERT INTO questions(concept_id, qtype, level, dim, difficulty, prompt, answer) VALUES (?,'fill_in','recall',?,?,?,'x')",
                      (cid, dim, difficulty, prompt or f"{dim} {when.isoformat()} 的题")).lastrowid
    practice.grade(con, None, qid, "x" if right else "完全不对", confidence=3, now=when)
    return qid


class Writer:
    """Returns the given prompts one call after another and keeps what it was told."""
    def __init__(self, *prompts, dim="recall"):
        self.prompts, self.dim, self.told = list(prompts), dim, []

    def complete(self, system, user, purpose="chat", json_mode=False):
        self.told.append(user)
        return json.dumps({"questions": [{"dim": self.dim, "qtype": "short_answer", "difficulty": 2, "prompt": self.prompts.pop(0), "answer": "x"}]})


# ---- the next dimension the day after -----------------------------------------------------------------------
def test_five_right_first_answers_bring_the_next_dimension_the_day_after():
    con = _con()
    for i in range(1, 6):
        _answer(con, i, "understand", True, T0 + timedelta(minutes=i))
    assert daily.queue(con, T0 + timedelta(minutes=10)) == []           # not again on the same day
    q = daily.queue(con, T0 + DAY)
    assert [i["dim"] for i in q] == ["recall"] * 5 and not any(i["due_dims"] for i in q)
    assert q[0]["why"] == "理解过关了，接着第一次测记忆"                  # not "you cannot remember it"
    assert dashboard.overview(con, T0 + DAY)["kpis"]["due_today"] == 5   # 今天 says the same as 复习


def test_one_new_dimension_a_day_until_all_five_were_asked():
    con = _con(1)
    seen = []
    for d in range(5):
        q = daily.queue(con, T0 + d * DAY) if d else [{"dim": "understand"}]
        seen.append(q[0]["dim"])
        _answer(con, 1, q[0]["dim"], True, T0 + d * DAY)
        assert daily.queue(con, T0 + d * DAY + timedelta(minutes=1)) == []
    assert seen == list(mastery.DIMS)
    assert daily.queue(con, T0 + 5 * DAY) == []    # all asked: from here on the cards decide


def test_a_missed_dimension_is_practised_before_a_new_one():
    con = _con(1)
    _answer(con, 1, "understand", False, T0)
    assert daily.queue(con, T0 + DAY)[0]["dim"] == "understand"


# ---- insights always say what is next -----------------------------------------------------------------------
def test_there_is_always_a_next_step_or_a_reason():
    con = _con()
    for i in range(1, 4):
        _answer(con, i, "understand", True, T0)
    same_day = insights.next_actions(con, profile.all_progress(con, T0), T0)
    assert [a["kind"] for a in same_day] == ["warmup"] and same_day[0]["link"] == "/review"
    assert insights.next_actions(con, profile.all_progress(con, T0 + DAY), T0 + DAY)[0]["kind"] == "review"
    for i in (4, 5):
        _answer(con, i, "understand", True, T0)
    rest = insights.next_actions(con, profile.all_progress(con, T0), T0)
    assert [a["kind"] for a in rest] == ["rest"] and rest[0]["link"] is None and rest[0]["why"]


def test_the_daily_limit_is_given_as_the_reason(monkeypatch):
    con = _con()
    _answer(con, 1, "understand", True, T0)
    monkeypatch.setattr(daily, "DAILY_LIMIT", 1)
    a = insights.next_actions(con, profile.all_progress(con, T0), T0)
    assert a[0]["kind"] == "rest" and "做满" in a[0]["why"]


# ---- questions fitted to the learner ------------------------------------------------------------------------
def test_the_writer_is_told_how_the_learner_did():
    con = _con(2)
    profile.update(con, note="我是羽毛球教练")
    _answer(con, 1, "recall", True, T0, prompt="第一道问过的题")
    _answer(con, 1, "recall", True, T0 + DAY)
    _answer(con, 2, "recall", True, T0)
    _answer(con, 2, "recall", False, T0 + DAY)
    up, down = Writer("新题甲"), Writer("新题乙")
    practice.generate_questions(con, up, 1, ["recall"])
    practice.generate_questions(con, down, 2, ["recall"])
    assert "recall: difficulty 3" in up.told[0] and "go deeper" in up.told[0]
    assert "recall: difficulty 1" in down.told[0] and "different angle" in down.told[0] and "forgot_fact" in down.told[0]
    assert "第一道问过的题" in up.told[0] and "我是羽毛球教练" in up.told[0]


def test_a_repeated_question_is_asked_for_again_and_never_kept():
    con = _con(1)
    _answer(con, 1, "recall", True, T0, prompt="17×24 的答案大约在几百之间，为什么？")
    w = Writer("18×24 的答案大约在几百之间，为什么？", "换一个完全不同的生活场景来考同一件事")
    assert [q["prompt"] for q in practice.generate_questions(con, w, 1, ["recall"])] == ["换一个完全不同的生活场景来考同一件事"]
    assert len(w.told) == 2
    stubborn = Writer(*["17×24 的答案大约在几百之间，为什么？"] * 2)
    assert practice.generate_questions(con, stubborn, 1, ["recall"]) == [] and len(stubborn.told) == 2   # stops after one retry


# ---- the learner's word on a question -----------------------------------------------------------------------
def test_a_faulty_question_stops_counting_and_can_be_taken_back():
    con = _con(1)
    _answer(con, 1, "recall", True, T0)
    before = con.execute("SELECT state, due FROM dim_cards").fetchone()
    bad = _answer(con, 1, "recall", False, T0 + 9 * DAY)
    after = con.execute("SELECT state, due FROM dim_cards").fetchone()
    assert profile.common_errors(con)
    feedback.save(con, bad, "wrong")
    assert practice.concept_progress(con, 1, T0 + 9 * DAY)["dims"]["recall"]["n"] == 1
    assert con.execute("SELECT due FROM dim_cards").fetchone()["due"] == before["due"]
    assert profile.common_errors(con) == [] and practice.mistakes(con, 1) == []
    assert con.execute("SELECT count(*) FROM attempts").fetchone()[0] == 2      # nothing the learner did is removed
    feedback.save(con, bad, None)
    assert practice.concept_progress(con, 1, T0 + 9 * DAY)["dims"]["recall"]["n"] == 2
    assert con.execute("SELECT due FROM dim_cards").fetchone()["due"] == after["due"]


def test_the_only_answer_being_faulty_leaves_the_concept_unpractised():
    con = _con(1)
    feedback.save(con, _answer(con, 1, "understand", False, T0), "wrong")
    assert practice.concept_progress(con, 1, T0)["status"] == "not_started"
    assert con.execute("SELECT count(*) FROM dim_cards").fetchone()[0] == 0
    assert daily.queue(con, T0 + DAY) == [] and [c["concept_id"] for c in daily.warmup(con)] == [1]


def test_a_question_flagged_before_answering_is_replaced_by_a_harder_one():
    con = _con(1)
    first = practice.questions_for(con, lambda: Writer("一眼就能看出答案的题"), 1, ["recall"])[0]
    feedback.save(con, first["id"], "too_easy")
    w = Writer("需要把两个想法连起来才能答的新题目")
    second = practice.questions_for(con, lambda: w, 1, ["recall"])[0]
    assert second["prompt"].startswith("需要把") and "difficulty 3" in w.told[0] and "一眼就能看出答案的题" in w.told[0]


def test_feedback_is_checked_and_does_not_outlive_its_question():
    con = _con(1)
    qid = _answer(con, 1, "recall", True, T0)
    with pytest.raises(ValueError):
        feedback.save(con, qid, "boring")
    with pytest.raises(KeyError):
        feedback.save(con, 999, "wrong")
    feedback.save(con, qid, "wrong")
    pipeline.clear_book(con, 1, keep_pages=False)
    assert feedback.load(con) == {}       # SQLite may give the id to a new question


# ---- found in review ----------------------------------------------------------------------------------------
def test_an_old_flag_gives_way_to_a_newer_answer():
    con = _con(1)
    qid = practice.generate_questions(con, Writer("被说太简单的那一道题"), 1, ["recall"])[0]["id"]
    feedback.save(con, qid, "too_easy")
    _answer(con, 1, "recall", False, T0, difficulty=3)
    plan = practice._plan(con, 1, ["recall"])
    assert "difficulty 2" in plan and "too easy" not in plan


def test_a_flag_starts_from_the_flagged_question():
    con = _con(1)
    _answer(con, 1, "recall", True, T0, difficulty=1)
    feedback.save(con, practice.generate_questions(con, Writer("还是太简单的一道题目"), 1, ["recall"])[0]["id"], "too_easy")
    assert "difficulty 3" in practice._plan(con, 1, ["recall"])


def test_good_questions_survive_a_failed_retry():
    con = _con(1)
    _answer(con, 1, "recall", True, T0, prompt="早就问过的那一道记忆题")

    class Drops:
        n = 0

        def complete(self, *a, **k):
            self.n += 1
            if self.n > 1:
                raise TimeoutError
            return json.dumps({"questions": [{"dim": "recall", "prompt": "早就问过的那一道记忆题", "answer": "x"},
                                             {"dim": "reason", "prompt": "条件变了会怎样", "answer": "x"}]})
    assert [q["dim"] for q in practice.generate_questions(con, Drops(), 1, ["recall", "reason"])] == ["reason"]


def test_a_card_carried_over_from_before_the_dimensions_survives_a_flag():
    con = _con(1)
    _answer(con, 1, "recall", True, T0)
    old = con.execute("SELECT state, due FROM dim_cards").fetchone()
    con.execute("INSERT INTO cards(concept_id, state, due) VALUES (1,?,?)", (old["state"], old["due"]))
    feedback.save(con, _answer(con, 1, "recall", False, T0 + 9 * DAY), "wrong")
    assert con.execute("SELECT due FROM dim_cards").fetchone()["due"] == old["due"]


def test_an_answer_to_a_question_already_called_faulty_schedules_nothing():
    con = _con(1)
    q = practice.generate_questions(con, Writer("这道题本身就有问题"), 1, ["recall"])[0]["id"]
    feedback.save(con, q, "wrong")
    con.execute("UPDATE questions SET qtype='fill_in' WHERE id=?", (q,))
    practice.grade(con, None, q, "x", 3, now=T0)
    assert con.execute("SELECT count(*) FROM dim_cards").fetchone()[0] == 0
