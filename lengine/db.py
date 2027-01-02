"""SQLite storage. One file holds every book, the knowledge map and the learner's history.

Schema changes are numbered migrations tracked in `PRAGMA user_version`. Each runs once, only adds
tables/columns (never drops learner data), and an existing database is copied to
`engine.db.bak-<timestamp>` before the first migration touches it.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, source_path TEXT, domain TEXT DEFAULT 'general',
  license TEXT, created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS chapters (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL REFERENCES books(id), ord INTEGER NOT NULL,
  title TEXT NOT NULL, page_start INTEGER, page_end INTEGER, status TEXT DEFAULT 'new'
);
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, chapter_id INTEGER, page INTEGER NOT NULL,
  ord INTEGER NOT NULL, text TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='id', tokenize='trigram');
CREATE TABLE IF NOT EXISTS concepts (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, chapter_id INTEGER, key TEXT NOT NULL,
  name TEXT NOT NULL, kind TEXT NOT NULL, form TEXT NOT NULL, summary TEXT,
  formulas TEXT DEFAULT '[]', examples TEXT DEFAULT '[]', confusions TEXT DEFAULT '[]',
  pages TEXT DEFAULT '[]', UNIQUE(book_id, key)
);
CREATE TABLE IF NOT EXISTS prerequisites (
  concept_id INTEGER NOT NULL, requires_id INTEGER NOT NULL, PRIMARY KEY (concept_id, requires_id)
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY, concept_id INTEGER NOT NULL, qtype TEXT NOT NULL, level TEXT NOT NULL,
  prompt TEXT NOT NULL, choices TEXT, answer TEXT, rubric TEXT, pages TEXT DEFAULT '[]',
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY, question_id INTEGER NOT NULL, concept_id INTEGER NOT NULL,
  response TEXT, score REAL NOT NULL, error_type TEXT, feedback TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS cards (
  concept_id INTEGER PRIMARY KEY, state TEXT NOT NULL, due TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY, book_id INTEGER, chapter_id INTEGER, concept_id INTEGER,
  step TEXT, transcript TEXT DEFAULT '[]', started_at TEXT DEFAULT (datetime('now')), updated_at TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
  id INTEGER PRIMARY KEY, concept_id INTEGER, kind TEXT NOT NULL, path TEXT, meta TEXT DEFAULT '{}',
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS llm_usage (
  id INTEGER PRIMARY KEY, purpose TEXT, model TEXT, prompt_tokens INTEGER, completion_tokens INTEGER,
  seconds REAL, created_at TEXT DEFAULT (datetime('now'))
);
"""


def _script(con, sql: str) -> None:
    """Run several statements inside the caller's transaction (executescript would commit it)."""
    for stmt in sql.split(";"):
        if stmt.strip():
            con.execute(stmt)


def _add_column(con, table: str, column: str, decl: str) -> None:
    cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _m1_book_metadata_and_chapter_scoped_keys(con) -> None:
    """2.0 foundations.

    - concepts were UNIQUE(book_id, key): when two chapters produced the same key, the later chapter's
      concept was silently merged into the earlier one. Rebuild the table as UNIQUE(chapter_id, key),
      keeping every row and id.
    - book metadata (author, category, file hash for de-duplication, page count, cover),
      chapter kind/summary fields, usage per book.
    """
    _script(con, """
    CREATE TABLE concepts_v1 (
      id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, chapter_id INTEGER, key TEXT NOT NULL,
      name TEXT NOT NULL, kind TEXT NOT NULL, form TEXT NOT NULL, summary TEXT,
      formulas TEXT DEFAULT '[]', examples TEXT DEFAULT '[]', confusions TEXT DEFAULT '[]',
      pages TEXT DEFAULT '[]', quote TEXT, importance INTEGER DEFAULT 2,
      created_at TEXT DEFAULT (datetime('now')), UNIQUE(chapter_id, key)
    );
    INSERT INTO concepts_v1(id, book_id, chapter_id, key, name, kind, form, summary, formulas, examples, confusions, pages)
      SELECT id, book_id, chapter_id, key, name, kind, form, summary, formulas, examples, confusions, pages FROM concepts;
    DROP TABLE concepts;
    ALTER TABLE concepts_v1 RENAME TO concepts;
    CREATE INDEX IF NOT EXISTS idx_concepts_book ON concepts(book_id);
    CREATE INDEX IF NOT EXISTS idx_concepts_chapter ON concepts(chapter_id);
    CREATE INDEX IF NOT EXISTS idx_chunks_chapter ON chunks(chapter_id);
    CREATE INDEX IF NOT EXISTS idx_attempts_concept ON attempts(concept_id);
    CREATE INDEX IF NOT EXISTS idx_questions_concept ON questions(concept_id);
    """)
    for col, decl in [("author", "TEXT"), ("category", "TEXT"), ("file_sha256", "TEXT"), ("page_count", "INTEGER"),
                      ("cover_path", "TEXT"), ("status", "TEXT DEFAULT 'ready'"), ("updated_at", "TEXT")]:
        _add_column(con, "books", col, decl)
    for col, decl in [("kind", "TEXT DEFAULT 'body'"), ("summary", "TEXT"), ("core_ideas", "TEXT DEFAULT '[]'"),
                      ("arguments", "TEXT DEFAULT '[]'"), ("map_built_at", "TEXT")]:
        _add_column(con, "chapters", col, decl)
    _add_column(con, "llm_usage", "book_id", "INTEGER")
    # Chapters that already have concepts were mapped before this migration.
    con.execute("UPDATE chapters SET map_built_at = datetime('now') WHERE map_built_at IS NULL AND id IN "
                "(SELECT DISTINCT chapter_id FROM concepts)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_books_sha ON books(file_sha256)")


def _m2_processing_pipeline(con) -> None:
    """Background processing: one job per imported book, 12 stages with their own status, page texts kept
    (so extraction/OCR never repeats), per-chapter map status for resumable parallel extraction, and a
    response cache so a retried or re-imported chapter does not pay twice."""
    _script(con, """
    CREATE TABLE IF NOT EXISTS jobs (
      id INTEGER PRIMARY KEY, book_id INTEGER, kind TEXT NOT NULL DEFAULT 'ingest', status TEXT NOT NULL DEFAULT 'queued',
      stage TEXT, error TEXT, options TEXT DEFAULT '{}', report TEXT DEFAULT '{}', estimate_usd REAL,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')), finished_at TEXT
    );
    CREATE TABLE IF NOT EXISTS job_stages (
      job_id INTEGER NOT NULL, stage TEXT NOT NULL, ord INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
      done INTEGER DEFAULT 0, total INTEGER DEFAULT 0, note TEXT, error TEXT, started_at TEXT, finished_at TEXT,
      PRIMARY KEY (job_id, stage)
    );
    CREATE TABLE IF NOT EXISTS pages (
      book_id INTEGER NOT NULL, page INTEGER NOT NULL, text TEXT NOT NULL, method TEXT NOT NULL DEFAULT 'text',
      PRIMARY KEY (book_id, page)
    );
    CREATE TABLE IF NOT EXISTS llm_cache (
      key TEXT PRIMARY KEY, purpose TEXT, response TEXT NOT NULL, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_jobs_book ON jobs(book_id)
    """)
    for col, decl in [("map_status", "TEXT"), ("map_error", "TEXT"), ("map_attempts", "INTEGER DEFAULT 0"),
                      ("part", "TEXT")]:
        _add_column(con, "chapters", col, decl)
    for col, decl in [("section", "TEXT"), ("content_hash", "TEXT")]:
        _add_column(con, "chunks", col, decl)
    con.execute("UPDATE chapters SET map_status='done' WHERE map_built_at IS NOT NULL AND map_status IS NULL")


def _m3_knowledge_links(con) -> None:
    """Phase 4: local embeddings, evidence-backed relations between concepts (within and across books),
    every judged pair remembered (so nothing is paid for twice), chapter cases, cross-book questions."""
    _script(con, """
    CREATE TABLE IF NOT EXISTS vectors (
      kind TEXT NOT NULL, owner_id INTEGER NOT NULL, model TEXT NOT NULL, hash TEXT, vec BLOB NOT NULL,
      PRIMARY KEY (kind, owner_id, model)
    );
    CREATE TABLE IF NOT EXISTS relations (
      id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, target_id INTEGER NOT NULL, type TEXT NOT NULL,
      rationale TEXT, source_quote TEXT, source_page INTEGER, target_quote TEXT, target_page INTEGER,
      confidence REAL, similarity REAL, method TEXT NOT NULL DEFAULT 'model', model TEXT,
      created_at TEXT DEFAULT (datetime('now')), UNIQUE(source_id, target_id, type)
    );
    CREATE TABLE IF NOT EXISTS relation_checks (
      a INTEGER NOT NULL, b INTEGER NOT NULL, result TEXT NOT NULL, checked_at TEXT DEFAULT (datetime('now')),
      PRIMARY KEY (a, b)
    );
    CREATE TABLE IF NOT EXISTS questions_crossbook (
      id INTEGER PRIMARY KEY, question TEXT NOT NULL, book_ids TEXT, answer TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_rel_source ON relations(source_id);
    CREATE INDEX IF NOT EXISTS idx_rel_target ON relations(target_id)
    """)
    _add_column(con, "chapters", "cases", "TEXT")


def _m4_mastery_dimensions(con) -> None:
    """Phase 5: five mastery dimensions.

    - questions get a dimension and a difficulty (1 easy .. 3 hard); attempts get the dimension and the
      learner's confidence (1 unsure .. 3 sure). Old questions map recall/understand/apply onto the same
      dimensions, so existing answers count as evidence.
    - dim_cards: one FSRS card per concept x dimension. Existing per-concept cards become the recall card
      (they were scheduled by mostly recall practice); the old cards table is kept untouched.
    """
    _add_column(con, "questions", "dim", "TEXT")
    _add_column(con, "questions", "difficulty", "INTEGER DEFAULT 2")
    _add_column(con, "attempts", "dim", "TEXT")
    _add_column(con, "attempts", "confidence", "INTEGER")
    con.execute("UPDATE questions SET dim = CASE level WHEN 'recall' THEN 'recall' WHEN 'apply' THEN 'apply' "
                "ELSE 'understand' END WHERE dim IS NULL")
    con.execute("UPDATE attempts SET dim = (SELECT q.dim FROM questions q WHERE q.id = attempts.question_id) WHERE dim IS NULL")
    _script(con, """
    CREATE TABLE IF NOT EXISTS dim_cards (
      concept_id INTEGER NOT NULL, dim TEXT NOT NULL, state TEXT NOT NULL, due TEXT NOT NULL,
      PRIMARY KEY (concept_id, dim)
    );
    CREATE INDEX IF NOT EXISTS idx_dim_cards_due ON dim_cards(due);
    CREATE INDEX IF NOT EXISTS idx_attempts_created ON attempts(created_at)
    """)
    con.execute("INSERT OR IGNORE INTO dim_cards(concept_id, dim, state, due) SELECT concept_id, 'recall', state, due FROM cards "
                "WHERE state LIKE '{\"%'")


def _m5_tutor_and_profile(con) -> None:
    """Phase 6: the tutor records the explanation style it used and whether the learner got it, and the
    learner can correct the profile derived from their answers (style preference, hidden confusion pairs)."""
    _add_column(con, "sessions", "style", "TEXT")
    _add_column(con, "sessions", "understood_at_turn", "INTEGER")
    _script(con, """
    CREATE TABLE IF NOT EXISTS learner_profile (
      key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT DEFAULT (datetime('now'))
    )
    """)


def _m6_shelf(con) -> None:
    """Bookshelf: a book can be a collection that later uploads are appended to (matched by title prefix),
    and the model's category suggestion is kept apart from books.category until the learner accepts it."""
    _add_column(con, "books", "kind", "TEXT DEFAULT 'book'")
    _add_column(con, "books", "collection_prefix", "TEXT")
    _add_column(con, "books", "category_suggestion", "TEXT")
    # files merged into a collection: their book rows are gone, the duplicate check still needs their hash
    _script(con, """
    CREATE TABLE IF NOT EXISTS merged_files (
      file_sha256 TEXT PRIMARY KEY, book_id INTEGER NOT NULL, title TEXT, source_path TEXT, merged_at TEXT DEFAULT (datetime('now'))
    )
    """)


def _m7_media_sources(con) -> None:
    """Podcasts and videos: a learning source is a book row with a source_type. An episode's transcript is
    stored like a book (pages = about a minute of speech, chapters = about 20 minutes), so knowledge maps,
    questions and FSRS review work unchanged; pages and chunks also carry the seconds they start and end at,
    so a citation can jump back into the audio. Subtitle cues are kept as they are (traditional characters
    included) for the synced transcript, and the playback position lives here so it follows to every device.
    Existing books get source_type 'book' and are otherwise untouched."""
    for col, decl in [("source_type", "TEXT DEFAULT 'book'"), ("external_id", "TEXT"), ("external_url", "TEXT"),
                      ("series", "TEXT"), ("tier", "TEXT"), ("published_at", "TEXT"), ("duration_sec", "REAL"),
                      ("media_key", "TEXT"), ("media_path", "TEXT"), ("media_mime", "TEXT"),
                      ("transcript_status", "TEXT"), ("media_note", "TEXT")]:
        _add_column(con, "books", col, decl)
    for table in ("pages", "chunks"):
        _add_column(con, table, "t_start", "REAL")
        _add_column(con, table, "t_end", "REAL")
    con.execute("UPDATE books SET source_type='book' WHERE source_type IS NULL")
    _script(con, """
    CREATE TABLE IF NOT EXISTS media_cues (
      book_id INTEGER NOT NULL, ord INTEGER NOT NULL, t_start REAL NOT NULL, t_end REAL NOT NULL,
      text TEXT NOT NULL, text_s TEXT NOT NULL, PRIMARY KEY (book_id, ord)
    );
    CREATE TABLE IF NOT EXISTS playback (
      book_id INTEGER PRIMARY KEY, position_sec REAL NOT NULL DEFAULT 0, duration_sec REAL,
      completed_at TEXT, updated_at TEXT DEFAULT (datetime('now'))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_books_external ON books(source_type, external_id) WHERE external_id IS NOT NULL;
    CREATE INDEX IF NOT EXISTS idx_books_source_type ON books(source_type);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_books_media_key ON books(media_key) WHERE media_key IS NOT NULL
    """)


def _m8_notes_and_uploads(con) -> None:
    """边听边记. A note is the learner's own words, kept exactly as written: every create, edit, delete and
    restore adds a row to note_versions, which triggers make append-only; notes themselves can only be soft
    deleted. A note may point at an episode second (t_start, with the subtitle line heard then as quote), a
    book or a concept; if those are deleted the note stays, with the title snapshot in source_title.
    Books gain the fields an episode uploaded from the browser or added as a video link needs."""
    for col, decl in [("media_size", "INTEGER"), ("embed_kind", "TEXT"), ("embed_id", "TEXT"),
                      ("transcribe_status", "TEXT"), ("transcribe_error", "TEXT")]:
        _add_column(con, "books", col, decl)
    _script(con, """
    CREATE TABLE IF NOT EXISTS notes (
      id INTEGER PRIMARY KEY,
      book_id INTEGER REFERENCES books(id) ON DELETE SET NULL,
      concept_id INTEGER REFERENCES concepts(id) ON DELETE SET NULL,
      source_title TEXT, t_start REAL, quote TEXT,
      body TEXT NOT NULL, stance TEXT, tags TEXT NOT NULL DEFAULT '[]',
      origin TEXT NOT NULL DEFAULT 'typed', voice_key TEXT,
      version INTEGER NOT NULL DEFAULT 1,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')), deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_notes_book ON notes(book_id, t_start);
    CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at);
    CREATE TABLE IF NOT EXISTS note_versions (
      id INTEGER PRIMARY KEY, note_id INTEGER NOT NULL, version INTEGER NOT NULL, action TEXT NOT NULL,
      body TEXT NOT NULL, stance TEXT, tags TEXT, reason TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_note_versions ON note_versions(note_id, version)
    """)
    # a trigger body has its own ';', so these run one statement at a time
    for name, event, table, msg in [("note_versions_no_update", "UPDATE", "note_versions", "想法的历史版本不能修改"),
                                    ("note_versions_no_delete", "DELETE", "note_versions", "想法的历史版本不能删除"),
                                    ("notes_no_delete", "DELETE", "notes", "想法只能软删除")]:
        con.execute(f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {event} ON {table} BEGIN SELECT RAISE(ABORT, '{msg}'); END")


def _m9_media_categories_playlists(con) -> None:
    """Episode categories and playlists. The category stays in books.series (what import rules already set);
    media_categories is the learner's list of names, so a new or emptied category still shows, in their order.
    series_suggestion is the model's proposal, applied only when accepted. playlist_items is ordered and an
    episode may be in several lists; removing a list or an episode never touches the other."""
    _add_column(con, "books", "series_suggestion", "TEXT")
    _script(con, """
    CREATE TABLE IF NOT EXISTS media_categories (
      id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, ord INTEGER NOT NULL DEFAULT 0,
      created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS playlists (
      id INTEGER PRIMARY KEY, name TEXT NOT NULL,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS playlist_items (
      playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
      book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
      ord INTEGER NOT NULL, added_at TEXT DEFAULT (datetime('now')),
      PRIMARY KEY (playlist_id, book_id)
    );
    CREATE INDEX IF NOT EXISTS idx_playlist_items_book ON playlist_items(book_id)
    """)
    con.execute("INSERT OR IGNORE INTO media_categories(name, ord) SELECT series, min(id) FROM books "
                "WHERE source_type IN ('podcast','video') AND series IS NOT NULL AND trim(series)<>'' GROUP BY series")


def _m10_reader(con) -> None:
    """原文阅读器. books.format says how the original file is shown (pdf / epub / md / txt; NULL for podcasts and
    videos, which have no reading view). reading_state keeps one reading position per book so it follows to every
    device: locator is the reader's own position (JSON: page, chapter, CFI, a short quote of the text there),
    progression the share of the book read (0..1), device a short label of where it was saved; a save carries
    the client's time and an older save never overwrites a newer one. chapters.locator and pages.locator hold the
    EPUB document a chapter or page comes from, so search hits and citations open at the right place."""
    _add_column(con, "books", "format", "TEXT")
    _add_column(con, "chapters", "locator", "TEXT")
    _add_column(con, "pages", "locator", "TEXT")
    con.execute("UPDATE books SET format = CASE "
                "WHEN lower(source_path) LIKE '%.pdf' THEN 'pdf' WHEN lower(source_path) LIKE '%.epub' THEN 'epub' "
                "WHEN lower(source_path) LIKE '%.md' OR lower(source_path) LIKE '%.markdown' THEN 'md' "
                "WHEN lower(source_path) LIKE '%.txt' THEN 'txt' END "
                "WHERE format IS NULL AND coalesce(source_type, 'book') = 'book'")
    _script(con, """
    CREATE TABLE IF NOT EXISTS reading_state (
      book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
      locator TEXT NOT NULL DEFAULT '{}', progression REAL NOT NULL DEFAULT 0, chapter_id INTEGER,
      device TEXT, client_time TEXT, started_at TEXT DEFAULT (datetime('now')), finished_at TEXT,
      updated_at TEXT DEFAULT (datetime('now'))
    )
    """)


def _m11_annotations(con) -> None:
    """划线与阅读记录. One row per highlight, comment (批注), thought (想法), favourite (收藏) or question (疑问)
    made on a text the learner reads: a book (book_id) or a 个人成长 Markdown file (doc_path). anchor is where it
    sits, in three layers (JSON: the view's own locator — PDF page + rects / EPUB CFI / text page + offsets —,
    a TextPosition and a TextQuote with 32 characters either side), so it can be found again when the text
    shifts; if it can't, status becomes 'orphaned' and the record is kept. quote is the text as selected, never
    changed. The learner's own words live in notes (note_id), which keep every version. client_id makes a retried
    save a no-op. links tie any two records (annotations, notes, concepts, books) together; origin says whether
    the learner made the link or an AI suggested it (and whether the learner then confirmed it). ai_outputs keep
    every AI answer apart from the learner's own records, with what it was asked about and what it cites;
    nothing AI writes goes into notes or annotations."""
    _script(con, """
    CREATE TABLE IF NOT EXISTS annotations (
      id INTEGER PRIMARY KEY,
      client_id TEXT UNIQUE,
      book_id INTEGER REFERENCES books(id) ON DELETE SET NULL,
      doc_path TEXT,
      source_title TEXT,
      kind TEXT NOT NULL,
      color TEXT,
      anchor TEXT NOT NULL DEFAULT '{}',
      quote TEXT NOT NULL DEFAULT '',
      page INTEGER, chapter_id INTEGER,
      note_id INTEGER REFERENCES notes(id),
      tags TEXT NOT NULL DEFAULT '[]',
      status TEXT NOT NULL DEFAULT 'active',
      resolved_at TEXT,
      version INTEGER NOT NULL DEFAULT 1,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')), deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_annotations_book ON annotations(book_id, page);
    CREATE INDEX IF NOT EXISTS idx_annotations_doc ON annotations(doc_path);
    CREATE INDEX IF NOT EXISTS idx_annotations_kind ON annotations(kind, created_at);
    CREATE TABLE IF NOT EXISTS links (
      id INTEGER PRIMARY KEY,
      a_kind TEXT NOT NULL, a_id INTEGER NOT NULL, b_kind TEXT NOT NULL, b_id INTEGER NOT NULL,
      type TEXT NOT NULL DEFAULT 'related', origin TEXT NOT NULL DEFAULT 'user', note TEXT,
      created_at TEXT DEFAULT (datetime('now')), deleted_at TEXT,
      UNIQUE(a_kind, a_id, b_kind, b_id, type)
    );
    CREATE INDEX IF NOT EXISTS idx_links_b ON links(b_kind, b_id);
    CREATE TABLE IF NOT EXISTS ai_outputs (
      id INTEGER PRIMARY KEY,
      task TEXT NOT NULL,
      book_id INTEGER REFERENCES books(id) ON DELETE SET NULL, doc_path TEXT,
      annotation_id INTEGER REFERENCES annotations(id), note_id INTEGER REFERENCES notes(id),
      anchor TEXT, quote TEXT, question TEXT,
      body TEXT NOT NULL, citations TEXT NOT NULL DEFAULT '[]',
      model TEXT, cost_usd REAL,
      status TEXT NOT NULL DEFAULT 'draft',
      created_at TEXT DEFAULT (datetime('now')), saved_at TEXT, deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_ai_outputs_book ON ai_outputs(book_id, created_at)
    """)
    con.execute("CREATE TRIGGER IF NOT EXISTS annotations_no_delete BEFORE DELETE ON annotations "
                "BEGIN SELECT RAISE(ABORT, '阅读记录只能软删除'); END")


def _m12_record_review(con) -> None:
    """回顾: the learner's highlights, notes and questions come back in 今日复习 on a forgetting curve.
    record_cards holds one FSRS card per record (created on its first review; a record without one is new).
    record_reviews logs each counted review, new view or solved question, append-only (a repeated save adds
    nothing): how well the learner remembered it, and, when they wrote down
    how they see it now, the new 想法 record that holds those words (reflection_id)."""
    _script(con, """
    CREATE TABLE IF NOT EXISTS record_cards (
      annotation_id INTEGER PRIMARY KEY REFERENCES annotations(id),
      state TEXT NOT NULL, due TEXT NOT NULL,
      created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_record_cards_due ON record_cards(due);
    CREATE TABLE IF NOT EXISTS record_reviews (
      id INTEGER PRIMARY KEY,
      annotation_id INTEGER NOT NULL REFERENCES annotations(id),
      rating TEXT NOT NULL,
      reflection_id INTEGER REFERENCES annotations(id),
      created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_record_reviews_ann ON record_reviews(annotation_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_record_reviews_day ON record_reviews(created_at)
    """)
    con.execute("CREATE TRIGGER IF NOT EXISTS record_reviews_no_update BEFORE UPDATE ON record_reviews "
                "BEGIN SELECT RAISE(ABORT, '回顾记录只追加'); END")
    con.execute("CREATE TRIGGER IF NOT EXISTS record_reviews_no_delete BEFORE DELETE ON record_reviews "
                "BEGIN SELECT RAISE(ABORT, '回顾记录只追加'); END")


def _m13_media_topics(con) -> None:
    """主题 for episodes, apart from books.series (now shown as 来源: 马斯克访谈, 核心会员会议…, set by imports).
    An episode has any number of topics (the model proposes 1-3); media_topics is the learner's list and its order,
    episode_topics the links, each marked by who filed it (ai: accepted from a suggestion, me: by hand).
    topic_suggestion holds the model's proposal (JSON), applied only when accepted. A proposal still pending
    from 分类 (series_suggestion) becomes a topic proposal; nothing already filed changes."""
    _add_column(con, "books", "topic_suggestion", "TEXT")
    _script(con, """
    CREATE TABLE IF NOT EXISTS media_topics (
      id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, ord INTEGER NOT NULL DEFAULT 0,
      created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS episode_topics (
      book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
      topic_id INTEGER NOT NULL REFERENCES media_topics(id) ON DELETE CASCADE,
      by TEXT NOT NULL DEFAULT 'me', created_at TEXT DEFAULT (datetime('now')),
      PRIMARY KEY (book_id, topic_id)
    );
    CREATE INDEX IF NOT EXISTS idx_episode_topics_topic ON episode_topics(topic_id)
    """)
    import unicodedata
    from .media import DEFAULT_SERIES, SERIES_RULES   # format names (same set topics._excluded uses)
    key = lambda n: unicodedata.normalize("NFKC", str(n)).strip().casefold()
    sources = {key(r[0]) for r in con.execute(
        "SELECT DISTINCT series FROM books WHERE source_type IN ('podcast','video') AND series IS NOT NULL")}
    sources |= {key(DEFAULT_SERIES), *(key(n) for n, _ in SERIES_RULES)}
    for r in con.execute("SELECT id, series_suggestion FROM books WHERE series_suggestion IS NOT NULL "
                         "AND topic_suggestion IS NULL AND source_type IN ('podcast','video')").fetchall():
        try:
            s = json.loads(r[1])
        except ValueError:
            continue
        # a proposed 分类 that is some episode's 来源 or format (马斯克访谈, 核心会员会议) is not a topic
        if isinstance(s, dict) and s.get("category") and key(s["category"]) not in sources:
            con.execute("UPDATE books SET topic_suggestion=? WHERE id=?", (json.dumps(
                {"topics": [str(s["category"])], "reason": str(s.get("reason") or "")}, ensure_ascii=False), r[0]))


def _m14_growth_system(con) -> None:
    """个人成长 as data instead of Markdown: goals (short / mid / long term, a tree), skills (a tree the learner
    extends), confirmed skill assessments, practical projects with tasks and results, and reading reviews (one
    reading of one source, a books row; article is a new source_type). The learner's own words stay in notes
    (notes.kind says note / reflection / journal / weekly, notes.review_id ties a note to a reading review),
    AI output stays in ai_outputs, and every relation between records goes through links.

    Goals, skills, projects and reviews are only archived or soft deleted. growth_changes logs every field edit
    (old and new value), skill_assessments and project_results only take new rows, and an AI suggestion keeps
    its decision once made: all enforced by triggers. source_ref is the stable key of an imported row, so
    running the one-time import from the old Markdown files again finds what it made before."""
    _add_column(con, "notes", "kind", "TEXT")          # NULL = an existing 边听边记 note
    _add_column(con, "notes", "title", "TEXT")
    _add_column(con, "notes", "review_id", "INTEGER")
    _script(con, """
    CREATE TABLE IF NOT EXISTS growth_goals (
      id INTEGER PRIMARY KEY,
      parent_id INTEGER REFERENCES growth_goals(id),
      horizon TEXT NOT NULL CHECK (horizon IN ('short','mid','long')),
      title TEXT NOT NULL, description TEXT, why TEXT, done_criteria TEXT,
      status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('planned','active','paused','done')),
      priority INTEGER NOT NULL DEFAULT 0,
      start_on TEXT, due_on TEXT,
      source_ref TEXT UNIQUE,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')),
      archived_at TEXT, deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_growth_goals_parent ON growth_goals(parent_id);
    CREATE TABLE IF NOT EXISTS growth_skills (
      id INTEGER PRIMARY KEY,
      parent_id INTEGER REFERENCES growth_skills(id),
      name TEXT NOT NULL, definition TEXT,
      knowledge TEXT NOT NULL DEFAULT '[]',
      focus TEXT CHECK (focus IS NULL OR focus IN ('active','next','candidate','paused')),
      sort INTEGER NOT NULL DEFAULT 0,
      source_ref TEXT UNIQUE,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')),
      archived_at TEXT, deleted_at TEXT
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_growth_skills_name ON growth_skills(coalesce(parent_id, 0), lower(name))
      WHERE deleted_at IS NULL;
    CREATE TABLE IF NOT EXISTS skill_assessments (
      id INTEGER PRIMARY KEY,
      skill_id INTEGER NOT NULL REFERENCES growth_skills(id),
      level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 7),
      evidence_type TEXT NOT NULL CHECK (evidence_type IN
        ('self','recall','case','exercise','project','feedback','review')),
      evidence_kind TEXT, evidence_id INTEGER, note TEXT,
      source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user','ai_confirmed','import')),
      assessed_on TEXT NOT NULL DEFAULT (date('now')),
      created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_skill_assessments ON skill_assessments(skill_id, created_at);
    CREATE TABLE IF NOT EXISTS growth_projects (
      id INTEGER PRIMARY KEY,
      name TEXT NOT NULL, objective TEXT,
      success_metrics TEXT NOT NULL DEFAULT '[]',
      status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('planned','active','paused','done')),
      start_on TEXT, due_on TEXT,
      lessons_note_id INTEGER REFERENCES notes(id),
      source_ref TEXT UNIQUE,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')),
      archived_at TEXT, deleted_at TEXT
    );
    CREATE TABLE IF NOT EXISTS project_tasks (
      id INTEGER PRIMARY KEY,
      project_id INTEGER NOT NULL REFERENCES growth_projects(id),
      title TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo','doing','done')),
      deliverable TEXT, evidence TEXT,
      sort INTEGER NOT NULL DEFAULT 0, done_at TEXT,
      source_ref TEXT UNIQUE,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')), deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_project_tasks ON project_tasks(project_id, sort);
    CREATE TABLE IF NOT EXISTS project_results (
      id INTEGER PRIMARY KEY,
      project_id INTEGER NOT NULL REFERENCES growth_projects(id),
      metric TEXT NOT NULL, value REAL, value_text TEXT, note TEXT,
      recorded_on TEXT NOT NULL DEFAULT (date('now')),
      created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_project_results ON project_results(project_id, recorded_on);
    CREATE TABLE IF NOT EXISTS reading_reviews (
      id INTEGER PRIMARY KEY,
      book_id INTEGER REFERENCES books(id) ON DELETE SET NULL,
      source_title TEXT NOT NULL,
      read_on TEXT, domain TEXT, topic TEXT,
      status TEXT NOT NULL DEFAULT 'reading' CHECK (status IN ('reading','done')),
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')), deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_reading_reviews_book ON reading_reviews(book_id);
    CREATE INDEX IF NOT EXISTS idx_notes_review ON notes(review_id);
    CREATE INDEX IF NOT EXISTS idx_notes_kind ON notes(kind, created_at);
    CREATE TABLE IF NOT EXISTS growth_changes (
      id INTEGER PRIMARY KEY,
      entity TEXT NOT NULL, entity_id INTEGER NOT NULL, action TEXT NOT NULL,
      field TEXT, old TEXT, new TEXT,
      created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_growth_changes ON growth_changes(entity, entity_id, created_at);
    CREATE TABLE IF NOT EXISTS ai_suggestions (
      id INTEGER PRIMARY KEY,
      ai_output_id INTEGER REFERENCES ai_outputs(id),
      kind TEXT NOT NULL CHECK (kind IN ('task','project','assessment','link','resource','action')),
      payload TEXT NOT NULL DEFAULT '{}', reason TEXT,
      status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','dismissed')),
      result_kind TEXT, result_id INTEGER,
      created_at TEXT DEFAULT (datetime('now')), decided_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_ai_suggestions ON ai_suggestions(status, created_at)
    """)
    for table, msg in [("growth_goals", "目标只能归档或软删除"), ("growth_skills", "能力只能归档或软删除"),
                       ("growth_projects", "项目只能归档或软删除"), ("project_tasks", "任务只能软删除"),
                       ("reading_reviews", "阅读复盘只能软删除"), ("ai_suggestions", "AI 建议只能标记，不能删除")]:
        con.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} "
                    f"BEGIN SELECT RAISE(ABORT, '{msg}'); END")
    for table, msg in [("skill_assessments", "能力评估只追加"), ("project_results", "项目结果只追加"),
                       ("growth_changes", "修改历史只追加")]:
        for event in ("UPDATE", "DELETE"):
            con.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{event.lower()} BEFORE {event} ON {table} "
                        f"BEGIN SELECT RAISE(ABORT, '{msg}'); END")
    con.execute("CREATE TRIGGER IF NOT EXISTS ai_suggestions_decided BEFORE UPDATE ON ai_suggestions "
                "WHEN OLD.status <> 'pending' BEGIN SELECT RAISE(ABORT, 'AI 建议已经处理过'); END")


def _m15_growth_resources(con) -> None:
    """个人成长的学习资源 as data: one row per book, article, tool or exercise worth doing for a skill, moved out of
    the old resources/*.md lists. tier says how it was filed there (essential / deep / practical / case / reference),
    status is the learner's own progress, book_id points at the source once it is on the shelf. Rows are only
    archived or soft deleted; source_ref is the stable key of an imported row, so importing again creates nothing."""
    _script(con, """
    CREATE TABLE IF NOT EXISTS growth_resources (
      id INTEGER PRIMARY KEY,
      skill_id INTEGER REFERENCES growth_skills(id),
      title TEXT NOT NULL, author TEXT, format TEXT,
      tier TEXT NOT NULL DEFAULT 'essential' CHECK (tier IN ('essential','deep','practical','case','reference')),
      body TEXT,
      links TEXT NOT NULL DEFAULT '[]',
      status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo','doing','done')),
      book_id INTEGER REFERENCES books(id) ON DELETE SET NULL,
      sort INTEGER NOT NULL DEFAULT 0,
      source_ref TEXT UNIQUE,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')),
      archived_at TEXT, deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_growth_resources_skill ON growth_resources(skill_id, sort)
    """)
    con.execute("CREATE TRIGGER IF NOT EXISTS growth_resources_no_delete BEFORE DELETE ON growth_resources "
                "BEGIN SELECT RAISE(ABORT, '学习资源只能归档或软删除'); END")


def _m16_articles(con) -> None:
    """文章: what the library keeps about an article besides its text. The article itself is a books row
    (source_type 'article', as reading reviews already create them), so the reader, highlights and the assistant
    work on it unchanged. One row here per article: how it is filed (kinds, lenses: JSON lists), the dates, the
    one-paragraph conclusion and next steps of its write-up, how far the write-up could check the original
    (source_check), the learner's own reading status, and for a prediction what would prove it wrong and by when.
    origin_ref is the stable key of an imported row ("notion:<page id>"), so importing again creates nothing.
    Rows are only soft deleted. Additive: no existing table or row is changed."""
    _script(con, """
    CREATE TABLE IF NOT EXISTS article_meta (
      book_id INTEGER PRIMARY KEY REFERENCES books(id),
      kinds TEXT NOT NULL DEFAULT '[]', lenses TEXT NOT NULL DEFAULT '[]',
      published_on TEXT, collected_on TEXT,
      conclusion TEXT, actions TEXT, source_check TEXT,
      status TEXT NOT NULL DEFAULT 'unread' CHECK (status IN ('pending','unread','reading','read','practiced')),
      read_at TEXT,
      falsify TEXT, due_on TEXT, outcome TEXT, score REAL,
      origin TEXT, origin_ref TEXT UNIQUE,
      created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')), deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_article_meta_status ON article_meta(status, collected_on)
    """)
    con.execute("CREATE TRIGGER IF NOT EXISTS article_meta_no_delete BEFORE DELETE ON article_meta "
                "BEGIN SELECT RAISE(ABORT, '文章只能软删除'); END")


def _m17_article_sync(con) -> None:
    """Notion → 文章 sync. Three columns on article_meta remember what the Notion page looked like when it was
    last read (its edit time and a hash of its text) and since when its text differs from the copy here;
    article_sync_runs is the log of each sync. Additive: nothing existing is changed."""
    for col in ("origin_edited_at", "origin_text_hash", "origin_changed_at"):
        _add_column(con, "article_meta", col, "TEXT")
    _script(con, """
    CREATE TABLE IF NOT EXISTS article_sync_runs (
      id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'notion',
      started_at TEXT NOT NULL DEFAULT (datetime('now')), finished_at TEXT,
      seen INTEGER NOT NULL DEFAULT 0, added INTEGER NOT NULL DEFAULT 0, filled INTEGER NOT NULL DEFAULT 0,
      changed INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0, error TEXT
    )
    """)


def _m18_listening(con) -> None:
    """听完就用上: per episode, the stretches really played (JSON [[from, to], …] in seconds), when they first reached
    80%, the learner's sentence about it (a row of notes) and the questions asked. Additive: nothing existing is changed;
    playback keeps the position to resume at. CASCADE: deleting an episode also works in the version before this one."""
    _script(con, """
    CREATE TABLE IF NOT EXISTS listening (
      book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
      ranges TEXT NOT NULL DEFAULT '[]', heard_sec REAL NOT NULL DEFAULT 0, heard_at TEXT,
      takeaway_note_id INTEGER REFERENCES notes(id), question_ids TEXT NOT NULL DEFAULT '[]', dismissed_at TEXT,
      created_at TEXT NOT NULL DEFAULT (datetime('now')), updated_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_listening_heard ON listening(heard_at)
    """)


MIGRATIONS = [_m1_book_metadata_and_chapter_scoped_keys, _m2_processing_pipeline, _m3_knowledge_links,
              _m4_mastery_dimensions, _m5_tutor_and_profile, _m6_shelf, _m7_media_sources, _m8_notes_and_uploads,
              _m9_media_categories_playlists, _m10_reader, _m11_annotations,
              _m12_record_review, _m13_media_topics, _m14_growth_system,
              _m15_growth_resources, _m16_articles, _m17_article_sync, _m18_listening]
SCHEMA_VERSION = len(MIGRATIONS)


def _backup(con: sqlite3.Connection, path: Path, version: int) -> Path | None:
    has_data = con.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='books'").fetchone()[0]
    if not has_data:
        return None
    dest = path.with_name(f"{path.name}.bak-v{version}-{datetime.now():%Y%m%d-%H%M%S}")
    with sqlite3.connect(str(dest)) as out:
        con.backup(out)
    return dest


def migrate(con: sqlite3.Connection, path: Path | None = None) -> int:
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return version
    if path is not None:
        _backup(con, path, version)
    con.executescript(BASE_SCHEMA)
    for i in range(version, SCHEMA_VERSION):
        con.execute("BEGIN")
        try:
            MIGRATIONS[i](con)
            con.execute(f"PRAGMA user_version = {i + 1}")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return SCHEMA_VERSION


def _open(path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
    con.execute("PRAGMA busy_timeout = 30000")
    return con


def connect(path: str | Path = "data/engine.db") -> sqlite3.Connection:
    """A single connection with the schema migrated (scripts and tests)."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = _open(path)
    con.isolation_level = None  # migrations manage their own transactions
    migrate(con, None if str(path) == ":memory:" else Path(path))
    con.isolation_level = ""
    return con


class ThreadLocalConnection:
    """One sqlite connection per thread, behind the same interface as a Connection.

    The web server answers requests on a thread pool and background jobs run on their own threads;
    sharing one connection across them is not safe. Modules keep calling `con.execute(...)`.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._local = threading.local()
        connect(self.path).close()  # migrate once, up front

    def _con(self) -> sqlite3.Connection:
        c = getattr(self._local, "con", None)
        if c is None:
            c = self._local.con = _open(self.path)
        return c

    def execute(self, *args):
        return self._write(self._con().execute, args)

    def executemany(self, *args):
        return self._write(self._con().executemany, args)

    def _write(self, run, args):
        """Python opens a transaction before a write and leaves it open when that write fails ("database is locked").
        The next read on this thread then fixes the connection to an old snapshot, and every later write fails at
        once until the app restarts. So a transaction whose first statement failed is closed here: it holds nothing.
        One that already had writes in it is the caller's to commit or roll back."""
        con = self._con()
        open_before = con.in_transaction
        try:
            return run(*args)
        except BaseException:  # also text that cannot be stored, a number too large, a failing generator
            if con.in_transaction and not open_before:
                con.rollback()
            raise

    def __getattr__(self, name):
        return getattr(self._con(), name)


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def j(value) -> str:
    return json.dumps(value, ensure_ascii=False)
