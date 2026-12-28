"""今日复习 counts days in the learner's zone, not the server's (UTC on Cloudflare).

Before: a record or concept answered at 3 PM and again at 5 PM in Vancouver (23:00 and 01:00 UTC) was scheduled
twice, and the daily limit started over in the afternoon. The page sends its getTimezoneOffset() as X-TZ-Offset.
"""
import time
from datetime import datetime, timedelta, timezone

import pytest

from lengine import clock, daily, dashboard, recall, review
from tests.fake_llm import FakeLLM
from tests.test_annotations import _book
from tests.test_pipeline import _app
from tests.test_recall import _rec

VANCOUVER = 420                                                 # getTimezoneOffset() there (UTC-7, what browsers report now)
AFTERNOON = datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc)  # 3 PM in Vancouver
EVENING = AFTERNOON + timedelta(hours=2)                        # 5 PM, the same day there; already tomorrow in UTC


@pytest.fixture
def utc_server(monkeypatch):
    """The container's clock zone."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def in_vancouver():
    token = clock.set_offset(VANCOUVER)
    yield
    clock.reset(token)


def test_a_record_answered_at_3_and_5_pm_is_one_review(tmp_path, monkeypatch, utc_server, in_vancouver):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    h = _rec(c, _book(c), kind="comment", text="要写下来")
    assert recall.answer(api.con, h["id"], "good", now=AFTERNOON)["counted"] is True
    assert recall.answer(api.con, h["id"], "good", now=EVENING)["counted"] is False
    assert recall.reviewed_today(api.con, EVENING) == 1            # the 3 PM one still counts toward today's limit
    assert daily.today(api.con, EVENING)["done"] == 1
    assert recall.reviewed_today(api.con, AFTERNOON + timedelta(hours=18)) == 0   # 9 AM next day: a new day


def test_a_concept_answered_at_3_and_5_pm_is_one_review(tmp_path, monkeypatch, utc_server, in_vancouver):
    api, _ = _app(tmp_path, monkeypatch, FakeLLM())
    api.con.execute("INSERT INTO books(id, title) VALUES (1, 'b')")
    api.con.execute("INSERT INTO concepts(id, book_id, key, name, kind, form) VALUES (1, 1, 'c', 'c', 'term', 'text')")
    assert review.review(api.con, 1, "recall", 0.9, AFTERNOON)["counted"] is True
    assert review.review(api.con, 1, "recall", 0.9, EVENING)["counted"] is False


def test_without_the_header_the_servers_zone_is_used(tmp_path, monkeypatch, utc_server):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    h = _rec(c, _book(c), kind="comment", text="x")
    recall.answer(api.con, h["id"], "good", now=AFTERNOON)
    assert recall.answer(api.con, h["id"], "good", now=EVENING)["counted"] is True   # UTC days, as before


def test_due_today_ends_at_the_learners_midnight(utc_server, in_vancouver):
    end = dashboard._end_of_today(AFTERNOON)
    assert end == datetime(2026, 12, 30, 6, 59, 59, tzinfo=timezone.utc)   # 23:59:59 there


def test_the_header_sets_the_zone_for_the_request(tmp_path, monkeypatch, utc_server):
    _, c = _app(tmp_path, monkeypatch, FakeLLM())
    seen = []
    monkeypatch.setattr(daily, "today", lambda con, *a, **k: seen.append(clock.learner_zone().utcoffset(None)) or {})
    c.get("/api/review/today", headers={"X-TZ-Offset": "420"})
    c.get("/api/review/today", headers={"X-TZ-Offset": "nonsense"})
    c.get("/api/review/today")
    assert seen == [timedelta(hours=-7), timedelta(0), timedelta(0)]
    assert clock.learner_zone().utcoffset(None) == timedelta(0)   # nothing left behind after the request


def test_offsets_outside_real_time_zones_are_ignored():
    assert clock.parse_offset("-840") == -840 and clock.parse_offset(" 720 ") == 720
    assert clock.parse_offset("721") is None and clock.parse_offset("") is None and clock.parse_offset(None) is None
