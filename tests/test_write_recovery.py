"""After a write failed because the database was locked, the same thread's connection must work again.
Seen live 2027-01-02: uploads kept answering 500 after the lock was gone, until a restart."""
import sqlite3

import pytest

from lengine import db


@pytest.fixture
def con(tmp_path, monkeypatch):
    real = db._open

    def quick(path):   # the app waits 30 s for the lock
        c = real(path)
        c.execute("PRAGMA busy_timeout = 50")
        return c
    monkeypatch.setattr(db, "_open", quick)
    return db.ThreadLocalConnection(tmp_path / "engine.db")


def _add(con, title):
    con.execute("SELECT id FROM books WHERE title=?", (title,)).fetchone()   # like the upload route: read, then write
    con.execute("INSERT INTO books(title, source_path) VALUES (?, 'x')", (title,))
    con.commit()


def test_writes_work_again_after_the_lock_is_gone(con, tmp_path):
    other = sqlite3.connect(tmp_path / "engine.db")
    other.execute("BEGIN IMMEDIATE")
    for title in ("a", "b"):   # the second try is what fixed the old snapshot
        with pytest.raises(sqlite3.OperationalError):
            _add(con, title)
    assert not con.in_transaction
    other.execute("INSERT INTO books(title, source_path) VALUES ('other', 'x')")
    other.commit()
    _add(con, "c")
    assert [r[0] for r in con.execute("SELECT title FROM books ORDER BY id")] == ["other", "c"]
    other.close()


def test_executemany_is_covered_too(con, tmp_path):
    other = sqlite3.connect(tmp_path / "engine.db")
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError):
        con.executemany("INSERT INTO books(title, source_path) VALUES (?, 'x')", [("a",), ("b",)])
    assert not con.in_transaction
    other.rollback()
    other.close()


def test_earlier_writes_of_the_transaction_stay_with_the_caller(con):
    con.execute("INSERT INTO books(title, source_path) VALUES ('kept', 'x')")
    with pytest.raises(sqlite3.Error):
        con.execute("INSERT INTO books(title) VALUES (?)", (["bad"],))
    assert con.in_transaction
    con.commit()
    assert con.execute("SELECT title FROM books").fetchone()[0] == "kept"


def test_text_that_cannot_be_stored_leaves_nothing_open(con):
    with pytest.raises(UnicodeEncodeError):
        con.execute("INSERT INTO books(title, source_path) VALUES (?, 'x')", ("\ud83d",))   # half an emoji
    assert not con.in_transaction
    _add(con, "ok")
