"""2.0 migrations: an old database upgrades in place, keeps every row, and is backed up first."""
import sqlite3
from pathlib import Path

from lengine import db, knowledge
from tests.fake_llm import FakeLLM

OLD = db.BASE_SCHEMA  # the pre-2.0 schema (UNIQUE(book_id, key))


def make_old(path: Path):
    con = sqlite3.connect(path)
    con.executescript(OLD)
    con.execute("INSERT INTO books(id,title) VALUES (1,'b')")
    con.execute("INSERT INTO chapters(id,book_id,ord,title,page_start,page_end) VALUES (1,1,0,'c1',24,26),(2,1,1,'c2',27,30)")
    con.execute("INSERT INTO concepts(id,book_id,chapter_id,key,name,kind,form,pages) VALUES "
                "(1,1,1,'demand','需求','concept','parametric','[24]'),(2,1,2,'other','其他','concept','definition','[27]')")
    # the collision bug's footprint: a prerequisite that crosses chapters
    con.execute("INSERT INTO prerequisites VALUES (2,1)")
    con.execute("INSERT INTO questions(id,concept_id,qtype,level,prompt) VALUES (1,1,'short_answer','recall','q')")
    con.execute("INSERT INTO attempts(question_id,concept_id,score) VALUES (1,1,0.9)")
    con.commit()
    con.close()


def test_upgrade_keeps_rows_and_backs_up(tmp_path):
    p = tmp_path / "engine.db"
    make_old(p)
    con = db.connect(p)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert con.execute("SELECT count(*) FROM concepts").fetchone()[0] == 2
    assert con.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
    assert list(tmp_path.glob("engine.db.bak-v0-*"))
    # the same key may now exist in two chapters
    con.execute("INSERT INTO concepts(book_id,chapter_id,key,name,kind,form) VALUES (1,2,'demand','需求2','concept','definition')")
    assert [c["id"] for c in knowledge.chapters_needing_repair(con)] == [1, 2]
    con.close()
    db.connect(p).close()  # re-opening does not migrate or back up again
    assert len(list(tmp_path.glob("engine.db.bak-*"))) == 1


def test_rebuild_keeps_concepts_with_history(tmp_path):
    p = tmp_path / "engine.db"
    make_old(p)
    con = db.connect(p)
    con.execute("UPDATE chapters SET page_start=24, page_end=28 WHERE id=1")
    con.execute("INSERT INTO chunks(book_id,chapter_id,page,ord,text) VALUES (1,1,24,0,'demand text')")
    knowledge.build_chapter_map(con, FakeLLM(), 1)
    names = {r["name"]: r["id"] for r in con.execute("SELECT id, name FROM concepts WHERE chapter_id=1")}
    assert names["需求"] == 1  # same name: the concept with an attempt keeps its id and history
    assert {"供给", "均衡"} <= set(names)
    assert knowledge.chapters_needing_repair(con) == []  # the crossing prerequisite is gone


def test_old_answers_and_cards_become_dimension_evidence(tmp_path):
    from datetime import datetime, timezone
    from fsrs import Card
    from lengine import practice
    p = tmp_path / "engine.db"
    make_old(p)
    con = sqlite3.connect(p)
    con.execute("INSERT INTO cards(concept_id, state, due) VALUES (1, ?, '2030-01-01')", (Card().to_json(),))
    con.commit()
    con.close()
    con = db.connect(p)
    assert con.execute("SELECT dim FROM attempts").fetchone()[0] == "recall"   # old recall question
    assert con.execute("SELECT dim FROM dim_cards WHERE concept_id=1").fetchone()[0] == "recall"
    st = practice.concept_progress(con, 1, datetime.now(timezone.utc))
    assert st["dims"]["recall"]["n"] == 1 and st["status"] != "not_started"


def test_v13_to_v14_adds_growth_tables_and_keeps_notes(tmp_path):
    """Migration 14 (个人成长): a v13 database with a book, a note and an annotation keeps them as they were."""
    p = tmp_path / "engine.db"
    con = sqlite3.connect(p)
    con.isolation_level = None
    con.executescript(db.BASE_SCHEMA)
    for i in range(13):
        con.execute("BEGIN")
        db.MIGRATIONS[i](con)
        con.execute(f"PRAGMA user_version = {i + 1}")
        con.execute("COMMIT")
    con.execute("INSERT INTO books(id,title) VALUES (1,'b')")
    con.execute("INSERT INTO notes(id,book_id,body) VALUES (1,1,'我的想法')")
    con.close()
    con = db.connect(p)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    note = con.execute("SELECT body, kind, review_id FROM notes WHERE id=1").fetchone()
    assert tuple(note) == ("我的想法", None, None)  # an old note stays a plain note
    for t in ("growth_goals", "growth_skills", "skill_assessments", "growth_projects", "project_tasks",
              "project_results", "reading_reviews", "growth_changes", "ai_suggestions"):
        assert con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0
    assert list(tmp_path.glob("engine.db.bak-v13-*"))
    con.close()


def test_v14_to_v15_adds_resources_and_keeps_growth_rows(tmp_path):
    """Migration 15 (学习资源): a v14 database keeps its goals, skills and assessments exactly, and is backed up first."""
    p = tmp_path / "engine.db"
    con = sqlite3.connect(p)
    con.isolation_level = None
    con.executescript(db.BASE_SCHEMA)
    for i in range(14):
        con.execute("BEGIN")
        db.MIGRATIONS[i](con)
        con.execute(f"PRAGMA user_version = {i + 1}")
        con.execute("COMMIT")
    con.execute("INSERT INTO books(id,title) VALUES (1,'b')")
    con.execute("INSERT INTO growth_goals(id,horizon,title) VALUES (1,'short','假目标')")
    con.execute("INSERT INTO growth_skills(id,name) VALUES (1,'Alpha')")
    con.execute("INSERT INTO skill_assessments(skill_id,level,evidence_type) VALUES (1,2,'self')")
    before = {t: con.execute(f"SELECT * FROM {t}").fetchall() for t in ("books", "growth_goals", "growth_skills", "skill_assessments")}
    con.close()
    con = db.connect(p)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 17
    for t, rows in before.items():
        assert [tuple(r) for r in con.execute(f"SELECT * FROM {t}")] == rows
    assert con.execute("SELECT count(*) FROM growth_resources").fetchone()[0] == 0
    # migration 16 (文章): the filing table is there, empty, and its rows cannot be hard-deleted
    assert con.execute("SELECT count(*) FROM article_meta").fetchone()[0] == 0
    con.execute("INSERT INTO article_meta(book_id) VALUES (1)")
    # migration 17 (Notion 同步): three empty columns on the filing row and an empty sync log
    assert tuple(con.execute("SELECT origin_edited_at, origin_text_hash, origin_changed_at FROM article_meta WHERE book_id=1").fetchone()) == (None, None, None)
    assert con.execute("SELECT count(*) FROM article_sync_runs").fetchone()[0] == 0
    import pytest
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("DELETE FROM article_meta WHERE book_id=1")
    assert list(tmp_path.glob("engine.db.bak-v14-*"))
    con.close()
