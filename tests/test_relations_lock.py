"""A malformed answer, or any other error while relations are stored, must not keep SQLite's write lock: every other
write (uploads, the cost log of the model calls still running) would wait 30 s and fail. Seen live 2027-01-02."""
import json
import re
import sqlite3
import threading

import pytest

from lengine import db, relations

TEXT = "价格上升的时候需求量会随之下降这是需求定律"


def _library(tmp_path, n):
    con = db.ThreadLocalConnection(tmp_path / "engine.db")
    con.execute("INSERT INTO books(id, title, source_path) VALUES (1,'书','x')")
    con.execute("INSERT INTO chapters(id, book_id, ord, title, page_start, page_end) VALUES (1,1,1,'章',1,1)")
    con.execute("INSERT INTO chunks(id, book_id, chapter_id, page, ord, text) VALUES (1,1,1,1,1,?)", (TEXT,))
    con.executemany("INSERT INTO concepts(id, key, book_id, chapter_id, name, summary, pages, kind, form) "
                    "VALUES (?,?,1,1,?,'s','[1]','concept','concept')", [(i, f"k{i}", f"n{i}") for i in range(1, n + 2)])
    con.commit()
    return con, [(1, i, 0.9) for i in range(2, n + 2)]


class Model:
    """Answers every pair; spoil(pairs) changes the first call's answer. Later calls wait for `gate`."""
    def __init__(self, spoil=None, gate=None):
        self.spoil, self.gate, self.calls, self._lock = spoil, gate, 0, threading.Lock()

    def complete(self, system, user, purpose="chat", json_mode=False):
        with self._lock:
            self.calls += 1
            first = self.calls == 1
        pairs = [{"id": int(n), "relation": "supports", "confidence": 0.9, "rationale": "r", "quote_a": TEXT, "quote_b": TEXT}
                 for n in re.findall(r"### Pair (\d+)", user)]
        if first and self.spoil:
            self.spoil(pairs)
        elif self.gate:
            self.gate.wait(10)
        return json.dumps({"pairs": pairs}, ensure_ascii=False)


def _can_write(path) -> bool:
    other = sqlite3.connect(path, timeout=0.2)
    try:
        other.execute("BEGIN IMMEDIATE")
        other.rollback()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        other.close()


def _quote_as_list(pairs):
    pairs[1]["quote_a"] = [TEXT]


def _pair_as_text(pairs):
    pairs[1] = "supports"


def _quote_as_number(pairs):
    pairs[1]["quote_b"] = 12


def _relation_as_list(pairs):
    pairs[1].update(relation=["supports"], quote_a=[TEXT])


@pytest.mark.parametrize("spoil", [_relation_as_list, _quote_as_list, _pair_as_text, _quote_as_number])
def test_malformed_pair_is_skipped_and_the_rest_is_kept(tmp_path, spoil):
    con, pairs = _library(tmp_path, 60)
    stats = relations.judge(con, Model(spoil), pairs)
    assert stats == {"supports": 59, "no_answer": 1}   # the bad pair stays unchecked, so a later run asks again
    assert con.execute("SELECT count(*) FROM relation_checks").fetchone()[0] == 59


def test_pairs_that_are_not_a_list_count_as_no_answer(tmp_path):
    con, pairs = _library(tmp_path, 6)

    class Odd:
        def complete(self, *a, **k):
            return '{"pairs": 3}'
    assert relations.judge(con, Odd(), pairs) == {"no_answer": 6}


@pytest.mark.parametrize("word", ["none", "None ", "related"])
def test_none_with_odd_quotes_is_remembered(tmp_path, word):
    con, pairs = _library(tmp_path, 1)

    class Nothing:
        def complete(self, *a, **k):
            return json.dumps({"pairs": [{"id": 1, "relation": word, "quote_a": [], "quote_b": []}]})
    assert relations.judge(con, Nothing(), pairs) == {"none": 1}
    assert con.execute("SELECT result FROM relation_checks").fetchone()[0] == "none"   # not paid for again


def test_error_while_storing_frees_the_lock_and_stops_paying(tmp_path, monkeypatch):
    con, pairs = _library(tmp_path, 120)   # 20 calls
    gate, failed, seen = threading.Event(), threading.Event(), {}
    store, n = relations._store, []

    def broken(*a):
        n.append(1)
        if len(n) == 2:   # one pair of the batch is already written
            failed.set()
            raise sqlite3.IntegrityError("boom")
        return store(*a)
    monkeypatch.setattr(relations, "_store", broken)

    def watch():   # while the other calls are still running
        failed.wait(10)
        threading.Event().wait(0.3)
        seen["can_write"] = _can_write(tmp_path / "engine.db")
        gate.set()
    t = threading.Thread(target=watch)
    t.start()
    model = Model(lambda pairs: None, gate)
    with pytest.raises(sqlite3.IntegrityError):
        relations.judge(con, model, pairs)
    t.join()
    assert seen["can_write"]
    assert model.calls <= 1 + 2 * relations.WORKERS   # calls not started yet are dropped, not paid for
    assert con.execute("SELECT count(*) FROM relation_checks").fetchone()[0] == 0   # no half batch


def test_failed_chapter_map_rolls_back_before_the_retry(tmp_path, monkeypatch):
    from lengine import knowledge
    con, _ = _library(tmp_path, 2)
    monkeypatch.setattr(knowledge, "complete_json", lambda *a, **k: {})
    monkeypatch.setattr(knowledge, "validate", lambda *a: [
        {"key": "a", "name": "甲", "kind": "concept", "form": "concept", "pages": [1], "requires": []},
        {"key": "b", "name": "乙", "kind": "concept", "form": "concept", "summary": ["坏"], "pages": [1], "requires": []}])
    with pytest.raises(sqlite3.Error):
        knowledge.build_chapter_map(con, None, 1)
    assert _can_write(tmp_path / "engine.db")
    assert con.execute("SELECT count(*) FROM concepts").fetchone()[0] == 3   # the old map is still there


def test_job_thread_survives_a_locked_database(tmp_path, monkeypatch):
    """A job whose failure cannot be written at first is still marked failed, and the next job runs."""
    from lengine import pipeline
    monkeypatch.setattr(pipeline, "LOOP_RETRY", 0.05)
    real = db._open

    def quick(path):   # the app waits 30 s for the lock
        c = real(path)
        c.execute("PRAGMA busy_timeout = 50")
        return c
    monkeypatch.setattr(db, "_open", quick)
    con, _ = _library(tmp_path, 1)
    ids = [con.execute("INSERT INTO jobs(book_id, status, stage, options) VALUES (1,'queued','validate','{}')").lastrowid
           for _ in range(2)]
    con.commit()
    runner = pipeline.Runner(con, lambda: None)
    second = threading.Event()
    other = sqlite3.connect(tmp_path / "engine.db", check_same_thread=False)

    def run(job):
        if job["id"] == ids[0]:
            runner.con.execute("UPDATE jobs SET status='running' WHERE id=?", (job["id"],))
            runner.con.commit()
            other.execute("BEGIN IMMEDIATE")   # somebody else holds the lock for a while
            threading.Timer(0.8, other.rollback).start()  # longer than several tries
            raise RuntimeError("boom \ud800")   # text SQLite cannot store as it is
        runner.con.execute("UPDATE jobs SET status='done' WHERE id=?", (job["id"],))
        runner.con.commit()
        second.set()
    monkeypatch.setattr(runner, "_run", run)
    runner.start()
    assert second.wait(5)
    assert [r[0] for r in con.execute("SELECT status FROM jobs ORDER BY id")] == ["failed", "done"]
    other.close()
