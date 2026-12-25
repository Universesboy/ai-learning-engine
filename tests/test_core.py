from datetime import datetime, timedelta, timezone

from lengine import daily, db, mastery, modes, practice, review

T0 = datetime(2026, 11, 27, 15, tzinfo=timezone.utc)


def test_thin_or_easy_evidence_is_capped():
    assert mastery.evidence_score([(1.0, 2, None)]) == 50          # one answer: at most 50
    assert mastery.evidence_score([(1.0, 2, None)] * 2) == 80      # two: at most 80
    assert mastery.evidence_score([(1.0, 1, None)] * 5) == 75      # easy questions alone never pass 75
    assert mastery.evidence_score([(1.0, 3, None)] * 3) == 100
    assert mastery.evidence_score([(1.0, 3, 1)] * 3) == 85         # right but unsure counts a little less
    # a hard miss weighs more than an easy hit
    assert mastery.evidence_score([(1.0, 1, None), (0.0, 3, None), (1.0, 2, None)]) < 60


def _ev(**dims):
    return {d: [(s, 3, 3)] * n for d, (s, n) in dims.items()}


def test_mastered_needs_all_five_dimensions():
    four = _ev(understand=(1, 3), recall=(1, 3), explain=(1, 3), reason=(1, 3))
    assert mastery.concept_status(four)["status"] == "cannot_apply_yet"
    assert mastery.concept_status({**four, **_ev(apply=(1, 3))})["status"] == "mastered"
    assert mastery.concept_status(_ev(recall=(0.1, 2)))["status"] == "needs_relearning"
    assert mastery.concept_status({})["status"] == "not_started"
    # decay: the same evidence with a faded recall card is no longer mastered
    faded = mastery.concept_status({**four, **_ev(apply=(1, 3))}, {"recall": 0.5})
    assert faded["status"] != "mastered" and faded["dims"]["recall"]["shown"] == 50


def test_review_rule_follows_the_chain():
    def step(**shown):
        dims = {d: {"shown": shown.get(d, 90), "level": shown.get(d, 90), "recall": 0.95} for d in mastery.DIMS}
        return mastery.next_step(dims)
    assert step(understand=40)["action"] == "relearn"
    assert step(recall=30, explain=10)["dim"] == "recall"      # the first weak link, not the weakest
    assert step(explain=50)["dim"] == "explain"
    assert step(reason=50)["dim"] == "reason"
    assert step(apply=50)["dim"] == "apply"
    assert step(reason=70, apply=65) == {"dim": "apply", "action": "firm", "why": "基本掌握但还不牢：巩固应用"}
    assert step()["action"] == "check"


def _con():
    con = db.connect(":memory:")
    con.execute("INSERT INTO books(id,title) VALUES (1,'b')")
    con.execute("INSERT INTO concepts(id,book_id,key,name,kind,form) VALUES (1,1,'a','A','concept','parametric'),"
                "(2,1,'b','B','concept','parametric'),(3,1,'c','C','concept','parametric')")
    return con


def test_review_schedules_by_score_once_per_day():
    con = _con()
    good = review.review(con, 1, "recall", 1.0, T0)
    bad = review.review(con, 2, "recall", 0.1, T0)
    assert good["due"] > bad["due"]
    again = review.review(con, 1, "recall", 0.0, T0 + timedelta(minutes=5))   # same day: not counted again
    assert not again["counted"] and again["due"] == good["due"]
    assert [d["concept_id"] for d in review.due_cards(con, 1, T0 + timedelta(hours=1))] == [2]


def _answer(con, cid, dim, score, when, difficulty=3):
    qid = con.execute("INSERT INTO questions(concept_id, qtype, level, dim, difficulty, prompt, answer) "
                      "VALUES (?,?,?,?,?,?,?)", (cid, "fill_in", "recall", dim, difficulty, "q", "x")).lastrowid
    return practice.grade(con, None, qid, "x" if score else "wrong", confidence=3, now=when)


def test_unreviewed_concepts_come_back_after_30_and_90_days():
    """Simulated clock: a concept learned well drops out of the queue, then decays back into it."""
    con = _con()
    for day in range(3):  # three days of perfect answers on every dimension
        for d in mastery.DIMS:
            _answer(con, 1, d, 1, T0 + timedelta(days=day))
    t = T0 + timedelta(days=3)
    st = practice.concept_progress(con, 1, t)
    assert st["status"] == "mastered", st
    assert daily.queue(con, t) == []
    at30 = practice.concept_progress(con, 1, T0 + timedelta(days=33))
    at90 = practice.concept_progress(con, 1, T0 + timedelta(days=93))
    assert at90["mastery"] < at30["mastery"] < st["mastery"]
    q90 = daily.queue(con, T0 + timedelta(days=93))
    assert [i["concept_id"] for i in q90] == [1] and q90[0]["due_dims"]
    assert daily.queue(con, T0 + timedelta(days=33))  # due again within a month as well


def test_scores_move_as_expected_after_answers():
    con = _con()
    r1 = _answer(con, 2, "explain", 1, T0)
    assert r1["status"]["dims"]["explain"]["score"] == 50       # one answer: capped
    r2 = _answer(con, 2, "explain", 1, T0 + timedelta(days=1))
    assert r2["status"]["dims"]["explain"]["score"] == 80
    r3 = _answer(con, 2, "explain", 0, T0 + timedelta(days=2))
    assert r3["status"]["dims"]["explain"]["score"] < 80         # a miss pulls it down
    assert r3["status"]["dims"]["apply"]["n"] == 0               # other dimensions untouched
    # today's queue picks the first weak link for this concept and respects the daily limit
    item = daily.queue(con, T0 + timedelta(days=2, hours=1))[0]
    assert item["concept_id"] == 2 and item["dim"] == "understand"  # nothing on understanding yet: relearn first
    assert daily.answered_today(con, T0 + timedelta(days=2, hours=1)) == 1


def test_one_perfect_round_is_unproven_not_misunderstood():
    """Acceptance finding: a first round of perfect answers was capped at 50 and routed to relearning."""
    con = _con()
    for d in mastery.DIMS:
        _answer(con, 3, d, 1, T0)
    st = practice.concept_progress(con, 3, T0 + timedelta(hours=1))
    assert all(v["shown"] == 50 for v in st["dims"].values())
    assert st["status"] == "shaky" and st["next"]["action"] == "firm"
    assert daily.queue(con, T0 + timedelta(hours=1)) == []   # comes back when its cards are due, not at once
    assert daily.queue(con, T0 + timedelta(days=30))


def test_copied_explanations_are_capped():
    src = "需求定律是指在其他条件不变的情况下，商品价格上升时需求量下降，价格下降时需求量上升。"
    assert practice.copied_share("需求定律是指在其他条件不变的情况下，商品价格上升时需求量下降", src) > 0.9
    assert practice.copied_share("就像奶茶涨价了，大家就少买几杯，便宜了就多买，这就是需求定律在生活里的样子", src) < 0.2


def test_mode_selection():
    assert modes.choose_tools("concept", "parametric", "economics")[0] == "interactive_sim"
    assert modes.choose_tools("concept", "derivation", "math_physics")[0] == "manim"
    assert "flashcards" in modes.choose_tools("memory", "definition")
    assert modes.choose_tools("concept", "parametric", mastery=0.9)[0] == "case_study"


class _Grader:
    """Grades open answers like a model would; first reply in English, as Haiku sometimes does."""
    def __init__(self, score):
        self.score, self.calls = score, []

    def complete(self, system, user, purpose="chat", json_mode=False):
        import json
        self.calls.append(system)
        fb = "Good start, but think about trade-offs." if len(self.calls) == 1 else "方向对，但想想代价是什么？"
        return json.dumps({"score": self.score, "error_type": "incomplete", "feedback": fb})


def test_copied_low_scored_explanation_is_flagged_and_feedback_is_chinese():
    con = _con()
    con.execute("UPDATE concepts SET summary='需求定律是指在其他条件不变的情况下，商品价格上升时需求量下降，价格下降时需求量上升。' WHERE id=1")
    qid = con.execute("INSERT INTO questions(concept_id, qtype, level, dim, difficulty, prompt, answer, rubric) "
                      "VALUES (1,'short_answer','understand','explain',2,'用自己的话解释需求定律','x','y')").lastrowid
    g = _Grader(0.45)
    r = practice.grade(con, g, qid, "需求定律是指在其他条件不变的情况下，商品价格上升时需求量下降", 3, T0)
    assert r["error_type"] == "copied_text" and r["score"] == 0.45 and "原句" in r["feedback"]
    assert len(g.calls) == 2 and "简体中文" in g.calls[0]     # English feedback was asked again in Chinese
    assert "代价" in r["feedback"]


def test_warmup_offers_new_concepts_and_an_answer_puts_one_into_review():
    con = _con()
    ids = [i["concept_id"] for i in daily.warmup(con)]
    assert ids and len(ids) == len(set(ids)) <= daily.WARMUP
    con.execute("INSERT INTO prerequisites(concept_id, requires_id) VALUES (?,?)", (ids[0], ids[1]))
    assert [i["concept_id"] for i in daily.warmup(con)][0] == ids[1]            # what the first one builds on comes first
    con.execute("DELETE FROM prerequisites")
    con.execute("INSERT INTO books(id, title) VALUES (77, '另一本')")
    other = con.execute("INSERT INTO concepts(book_id, key, name, kind, form) VALUES (77,'z','别的书','concept','text')").lastrowid
    assert other in [i["concept_id"] for i in daily.warmup(con)][:2]            # takes turns between books
    assert other not in [i["concept_id"] for i in daily.warmup(con, skip=[other])]
    con.execute("INSERT INTO concepts(book_id, key, name, kind, form) VALUES (77,'z2','别的书','concept','text')")
    assert [i["name"] for i in daily.warmup(con, n=50)].count("别的书") == 1     # the same name in two chapters
    assert "别的书" not in [i["name"] for i in daily.warmup(con, skip=[other], n=50)]
    # a round keeps its own concepts and drops the one just answered; the question asks for understanding
    con.execute("INSERT INTO questions(concept_id, qtype, level, dim, difficulty, prompt, answer) VALUES (?,?,?,?,?,?,?)",
                (ids[1], "fill_in", "understand", "understand", 2, "q", "x"))
    item = daily.next_item(con, lambda: None, skip=[ids[0]], now=T0, warm=ids[:2])
    assert item["item"]["concept_id"] == ids[1] and item["question"] and "relearn" in item
    _answer(con, ids[1], "understand", 1, T0)
    assert daily.next_item(con, lambda: None, skip=[ids[0]], now=T0, warm=ids[:2])["reason"] == "empty"
    assert ids[1] not in [i["concept_id"] for i in daily.warmup(con)]
    assert ids[1] in [i["concept_id"] for i in daily.queue(con, T0 + timedelta(days=30))]
