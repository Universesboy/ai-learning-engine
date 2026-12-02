"""Phase 6: tutor context, learner profile, insights, and a two-week simulation of scripted learners."""
import random
from datetime import datetime, timedelta, timezone

from lengine import daily, db, insights, mastery, practice, profile, teacher
from tests.fake_llm import FakeLLM

T0 = datetime(2026, 11, 2, 12, tzinfo=timezone.utc)  # a Monday


def _con(n=6):
    con = db.connect(":memory:")
    con.execute("INSERT INTO books(id,title) VALUES (1,'书甲'),(2,'书乙')")
    for i in range(1, n + 1):
        con.execute("INSERT INTO concepts(id,book_id,key,name,kind,form,summary) VALUES (?,?,?,?,?,?,?)",
                    (i, 1 if i <= n // 2 else 2, f"k{i}", f"概念{i}", "concept", "parametric", f"概念{i}的摘要"))
    return con


def _answer(con, cid, dim, right, when, difficulty=3):
    qid = con.execute("INSERT INTO questions(concept_id, qtype, level, dim, difficulty, prompt, answer) "
                      "VALUES (?,?,?,?,?,?,?)", (cid, "fill_in", "recall", dim, difficulty, "q", "需求量")).lastrowid
    return practice.grade(con, None, qid, "需求量" if right else "不知道", confidence=3, now=when)


def test_migration_5_adds_profile_and_session_columns():
    con = db.connect(":memory:")
    cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    assert {"style", "understood_at_turn"} <= cols
    assert con.execute("SELECT count(*) FROM learner_profile").fetchone()[0] == 0
    assert db.SCHEMA_VERSION >= 5


def test_insights_say_how_much_data_is_missing():
    con = _con()
    empty = insights.build(con, T0)
    assert empty["retention"]["needed"] == insights.MIN_RETENTION and not empty["retention"]["ready"]
    assert not empty["trend"]["ready"] and empty["trend"]["needed_weeks"] == insights.MIN_WEEKS
    assert empty["actions"][0]["kind"] == "start"
    _answer(con, 1, "recall", True, T0)
    _answer(con, 1, "recall", True, T0 + timedelta(days=2))
    r = insights.retention(con)
    assert r["total"] == 1 and r["needed"] == insights.MIN_RETENTION - 1
    assert all(p["rate"] is None for p in r["points"])   # never a rate from fewer than MIN_BUCKET answers


def test_prerequisite_gaps_come_from_chapter_map_and_links():
    con = _con()
    con.execute("INSERT INTO prerequisites VALUES (2, 1)")                       # 2 needs 1 (same chapter map)
    con.execute("INSERT INTO relations(source_id,target_id,type,method) VALUES (4,2,'prerequisite','model')")  # 4 -> 2
    for d in mastery.DIMS:   # concept 1 understood well, concept 4 never studied
        for k in range(3):
            _answer(con, 1, d, True, T0 + timedelta(days=k))
    pre = {p["id"]: p for p in teacher.prerequisites(con, 2)}
    assert pre[1]["source"] == "chapter" and not pre[1]["gap"]
    assert pre[4]["source"] == "link" and pre[4]["gap"] and pre[4]["status"] == "not_started"
    assert teacher.prerequisites(con, 2)[0]["id"] == 4    # gaps first


def test_tutor_uses_profile_and_records_style_and_understanding():
    con = _con()
    con.execute("INSERT INTO chunks(book_id,page,ord,text) VALUES (1,24,0,'概念2 需求定律的文字')")
    con.execute("INSERT INTO prerequisites VALUES (2, 1)")
    llm = FakeLLM()
    start = teacher.start_lesson(con, llm, 2)
    assert [g["id"] for g in start["gaps"]] == [1] and start["style_label"] == "生活类比"
    wrong = teacher.respond(con, llm, start["session_id"], "不知道")
    assert not wrong["understood"] and wrong["error"]["what"] and wrong["step"] == "check"
    assert wrong["related_weak"] == []          # the model named 供给, which is not a weak concept here: dropped
    assert wrong["next_question"] != start["check_question"]
    right = teacher.respond(con, llm, start["session_id"], "因为替代效应")
    assert right["understood"] and right["step"] == "apply"
    s = con.execute("SELECT style, understood_at_turn FROM sessions WHERE id=?", (start["session_id"],)).fetchone()
    assert s["style"] == "analogy" and s["understood_at_turn"] == 2


class _Recorder(FakeLLM):
    def __init__(self):
        super().__init__()
        self.prompts = []

    def complete(self, system, user, purpose="chat", json_mode=False):
        self.prompts.append((system, user))
        return super().complete(system, user, purpose, json_mode)


def test_follow_up_questions_climb_once_each_and_the_lesson_ends():
    """Colin's finding: after right answers the tutor kept asking the same estimation task with new numbers."""
    con = _con()
    con.execute("INSERT INTO chunks(book_id,page,ord,text) VALUES (1,24,0,'概念2 需求定律的文字')")
    llm = _Recorder()
    sid = teacher.start_lesson(con, llm, 2)["session_id"]
    moves = []
    for _ in range(3):
        r = teacher.respond(con, llm, sid, "因为替代效应")
        moves.append((r["move"], r["step"]))
    assert moves == [("transfer", "apply"), ("limits", "apply"), ("done", "practice")]
    assert r["next_question"] is None
    system, user = llm.prompts[-1]
    assert "do NOT ask another question" in system and "Questions already asked" in user
    assert user.count("\n- ") == 3                       # all three earlier questions are listed for the model
    assert "different part of life or work" in llm.prompts[1][0]   # first follow-up after the check is a transfer
    assert "never re-ask the same kind of task" in system


def test_two_misses_reveal_the_answer_and_move_on():
    con = _con()
    con.execute("INSERT INTO chunks(book_id,page,ord,text) VALUES (1,24,0,'概念2 需求定律的文字')")
    llm = _Recorder()
    sid = teacher.start_lesson(con, llm, 2)["session_id"]
    assert teacher.respond(con, llm, sid, "因为替代效应")["move"] == "transfer"
    first = teacher.respond(con, llm, sid, "不知道")
    assert first["move"] == "transfer" and not first["revealed"]
    assert "try the SAME question again" in llm.prompts[-1][0]
    second = teacher.respond(con, llm, sid, "不知道")
    assert second["move"] == "limits" and second["revealed"]
    assert "explain the answer to the last question plainly" in llm.prompts[-1][0]


def test_profile_style_needs_three_sessions_and_learner_can_override():
    con = _con()
    for ok in (2, None):
        con.execute("INSERT INTO sessions(concept_id, style, understood_at_turn) VALUES (1,'analogy',?)", (ok,))
    p = profile.preferred_style(con)
    assert p["style"] is None and p["needed"] == 1
    con.execute("INSERT INTO sessions(concept_id, style, understood_at_turn) VALUES (1,'analogy',1)")
    for _ in range(3):
        con.execute("INSERT INTO sessions(concept_id, style, understood_at_turn) VALUES (1,'step_by_step',NULL)")
    p = profile.preferred_style(con)
    assert p["style"] == "analogy" and p["source"] == "auto" and p["sessions"] == 3
    profile.update(con, preferred_style="counterexample", note="喜欢先看例子")
    p = profile.build(con)
    assert p["preferred_style"]["style"] == "counterexample" and p["preferred_style"]["source"] == "user"
    assert p["note"] == "喜欢先看例子" and "喜欢先看例子" in profile.for_tutor(con)
    profile.update(con, preferred_style="")    # clearing goes back to what the records say
    assert profile.preferred_style(con)["source"] == "auto"


def test_confusable_pairs_need_evidence_and_can_be_hidden():
    con = _con()
    con.execute("INSERT INTO relations(source_id,target_id,type,rationale,method) VALUES (1,4,'similar_to','都讲价格','model'),"
                "(2,5,'similar_to','都讲成本','model')")
    assert profile.confusable_pairs(con, profile.all_progress(con, T0)) == []   # similar, but no evidence of confusion
    qid = con.execute("INSERT INTO questions(concept_id,qtype,level,dim,prompt,answer,choices) "
                      "VALUES (1,'single_choice','understand','understand','q','A','[]')").lastrowid
    practice.grade(con, None, qid, "B", 3, T0)          # a misconception on concept 1
    pairs = profile.confusable_pairs(con, profile.all_progress(con, T0))
    assert [(p["a"], p["b"]) for p in pairs] == [(1, 4)] and "概念误解" in pairs[0]["evidence"]
    profile.update(con, hide_pair=[4, 1])
    assert profile.confusable_pairs(con, profile.all_progress(con, T0)) == []
    profile.update(con, show_pair=[1, 4])
    assert len(profile.confusable_pairs(con, profile.all_progress(con, T0))) == 1


LEARNERS = {  # chance of answering right, per dimension; each learner has one real weakness
    "weak_explain": {"understand": 0.9, "recall": 0.85, "explain": 0.3, "reason": 0.8, "apply": 0.8},
    "weak_apply": {"understand": 0.9, "recall": 0.9, "explain": 0.85, "reason": 0.8, "apply": 0.25},
    "weak_recall": {"understand": 0.9, "recall": 0.3, "explain": 0.85, "reason": 0.85, "apply": 0.8},
    "weak_reason": {"understand": 0.85, "recall": 0.9, "explain": 0.8, "reason": 0.3, "apply": 0.75},
}


def _simulate(skill: dict, seed: int):
    """Two weeks: study two new concepts a day for three days (one round of all five dimensions each), then
    every day work through today's review queue up to the daily limit, answering by the learner's skill."""
    rnd = random.Random(seed)
    con = _con()
    for day in range(14):
        t = T0 + timedelta(days=day, hours=1)
        if day < 3:
            for cid in (2 * day + 1, 2 * day + 2):
                for k, d in enumerate(mastery.DIMS):
                    _answer(con, cid, d, rnd.random() < skill[d], t + timedelta(minutes=k))
        done = 0
        for item in daily.queue(con, t + timedelta(hours=2)):
            if done >= daily.DAILY_LIMIT:
                break
            _answer(con, item["concept_id"], item["dim"], rnd.random() < skill[item["dim"]],
                    t + timedelta(hours=2, minutes=done))
            done += 1
    return con, T0 + timedelta(days=14)


def test_two_week_simulated_learners_get_pointed_at_their_real_weakness():
    for name, skill in LEARNERS.items():
        weak = min(skill, key=skill.get)
        for seed in range(3):
            con, now = _simulate(skill, seed)
            data = insights.build(con, now)
            dims = {d: v["avg"] for d, v in data["overview"]["dimensions"].items() if v["avg"] is not None}
            assert min(dims, key=dims.get) == weak, (name, seed, dims)
            first = data["actions"][0]
            assert first["kind"] == "dimension" and first["dim"] == weak, (name, seed, data["actions"])
            assert first["targets"] and first["link"].endswith(f"practice={weak}")
            assert data["weakness"]["concepts"][0]["weakest_dim"] in mastery.DIMS
            assert data["trend"]["ready"] and len(data["trend"]["points"]) >= 2
            assert data["profile"]["weakest_dim"] == weak


def test_retention_curve_appears_once_there_is_enough_data():
    con, now = _simulate(LEARNERS["weak_apply"], 0)
    r = insights.retention(con)
    assert r["ready"] and r["total"] >= insights.MIN_RETENTION
    shown = [p for p in r["points"] if p["rate"] is not None]
    assert shown and all(p["n"] >= insights.MIN_BUCKET and 0 <= p["rate"] <= 1 for p in shown)
