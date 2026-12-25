"""Podcasts and videos: subtitles become a timed transcript that goes through the same learning flow as a book."""
import sqlite3
from pathlib import Path

import pytest

from lengine import db, media
from tests.fake_llm import FakeLLM
from tests.test_flow import wait_job
from tests.test_pipeline import _app

TRAD = ["當時我們要投資是三千萬美金", "數據很大很多人都奇怪為什麼你們敢來", "我們所做的事情是對國家有利的"]


def vtt(n: int = 45, step: float = 11.0, lines=None, end_pad: float = 0.0) -> str:
    """n cues of `step` seconds each, Chinese text (traditional and simplified mixed, like the real files)."""
    lines = lines or [f"{TRAD[i % 3]}第{i}句讲刘国中和需求" if i % 2 else f"第{i}句讲供给和均衡的关系" for i in range(n)]
    out = ["\ufeffWEBVTT", "X-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:900000", ""]
    for i, line in enumerate(lines):
        a, b = i * step + 0.064, (i + 1) * step + end_pad
        ts = lambda s: f"{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{s % 60:06.3f}"
        out += [str(i + 1), f"{ts(a)} --> {ts(b)}", line, ""]
    return "\r\n".join(out)


def entry(ext="1001", title="【会员直播】 测试/一集？：特殊字符", duration=495.0, **kw):
    return {"source_type": "podcast", "external_id": ext, "title": title, "published_at": "2026-11-12", "tier": "会员",
            "duration_sec": duration, "external_url": f"https://www.patreon.com/posts/{ext}",
            "media_key": f"luxue/{ext}.m4a", **kw}


@pytest.fixture
def short_pages(monkeypatch):
    # the fake model cites pages 24-28 of one chapter: 10-second pages put 45 of them in a single chapter
    monkeypatch.setattr(media, "PAGE_SECONDS", 10)
    monkeypatch.setattr(media.segment, "__defaults__", (10,))


def test_parse_vtt_keeps_milliseconds_and_drops_noise():
    text = vtt(3) + "\r\n4\r\n00:00:40.000 --> 00:00:41.500\r\n(speaking in foreign language)\r\n\r\n" \
                    "5\r\n00:00:42.250 --> 00:00:43.000\r\n<v Lu>最后一句</v>\r\n"
    cues = media.parse_vtt(text)
    assert [c.text for c in cues][-1] == "最后一句" and len(cues) == 4
    assert cues[0].start == pytest.approx(0.064) and cues[-1].start == pytest.approx(42.25)
    assert media.looks_chinese(cues)
    assert not media.looks_chinese(media.parse_vtt(vtt(3, lines=["Mała, mała, z tatami mała.", "Tak, tak.", "Dobra."])))


def test_transcript_is_simplified_for_search_and_keeps_original_cues(short_pages):
    con = db.connect(":memory:")
    r = media.import_episode(con, entry(), media.parse_vtt(vtt()))
    bid = r["book_id"]
    assert r["status"] == "imported"
    cue = con.execute("SELECT text, text_s FROM media_cues WHERE book_id=? AND ord=1", (bid,)).fetchone()
    assert "數據" in cue["text"] and "数据" in cue["text_s"]   # original kept, simplified alongside
    pages = con.execute("SELECT page, t_start, t_end, text FROM pages WHERE book_id=? ORDER BY page", (bid,)).fetchall()
    assert pages[0]["t_start"] == pytest.approx(0.064) and "當" not in "".join(p["text"] for p in pages)
    chunk = con.execute("SELECT t_start FROM chunks WHERE book_id=? AND page=3", (bid,)).fetchone()
    assert chunk["t_start"] == pages[2]["t_start"]
    ch = con.execute("SELECT map_status FROM chapters WHERE book_id=?", (bid,)).fetchall()
    assert {c["map_status"] for c in ch} == {"not_planned"}   # nothing is mapped (or paid for) at import
    hits = media.search(con, "當時我們")                       # traditional query finds the simplified index
    assert hits and hits[0]["book_id"] == bid and hits[0]["t_start"] is not None


def test_reimport_is_idempotent_and_pending_episode_gets_subtitles_later(short_pages):
    con = db.connect(":memory:")
    e = entry()
    assert media.import_episode(con, e, None)["status"] == "imported"
    assert con.execute("SELECT transcript_status FROM books").fetchone()[0] == "pending"
    assert media.import_episode(con, e, None)["status"] == "skipped"
    r = media.import_episode(con, e, media.parse_vtt(vtt()))
    assert r["status"] == "transcript_added"
    n = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("books", "chapters", "pages", "chunks", "media_cues", "chunks_fts")}
    assert media.import_episode(con, e, media.parse_vtt(vtt()))["status"] == "skipped"
    assert {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in n} == n
    # same title, different post: two episodes
    media.import_episode(con, entry(ext="1002"), media.parse_vtt(vtt()))
    assert con.execute("SELECT count(*) FROM books WHERE title=?", (e["title"],)).fetchone()[0] == 2


def test_half_finished_import_is_redone():
    con = db.connect(":memory:")
    r = media.import_episode(con, entry(), media.parse_vtt(vtt()))
    con.execute("UPDATE books SET transcript_status='importing' WHERE id=?", (r["book_id"],))
    con.commit()
    assert media.import_episode(con, entry(), media.parse_vtt(vtt()))["status"] == "imported"
    assert con.execute("SELECT count(*) FROM media_cues").fetchone()[0] == 45


def test_flags_subtitles_that_do_not_match_the_audio_length_and_bad_keys():
    con = db.connect(":memory:")
    r = media.import_episode(con, entry(duration=600.0), media.parse_vtt(vtt()))   # 495 s of subtitles
    assert r["warnings"] and "相差" in con.execute("SELECT media_note FROM books").fetchone()[0]
    ok = media.import_episode(con, entry(ext="2", duration=500.0), media.parse_vtt(vtt()))
    assert ok["warnings"] == []
    with pytest.raises(ValueError):
        media.import_episode(con, entry(ext="3", media_key="../secret.m4a"), None)
    bad = media.import_episode(con, entry(ext="4"), media.parse_vtt(vtt(3, lines=["Tak.", "Nie.", "Dobra."])))
    assert "不是中文" in bad["warnings"][0]
    assert con.execute("SELECT transcript_status FROM books WHERE external_id='4'").fetchone()[0] == "pending"


def test_migration_7_keeps_old_books_and_backs_up(tmp_path):
    p = tmp_path / "engine.db"
    con = db.connect(p)
    con.execute("INSERT INTO books(id, title) VALUES (1, '旧书')")
    con.execute("INSERT INTO chapters(id, book_id, ord, title, page_start, page_end) VALUES (1,1,0,'c',1,2)")
    con.execute("INSERT INTO concepts(id, book_id, chapter_id, key, name, kind, form) VALUES (1,1,1,'k','n','concept','definition')")
    con.execute("INSERT INTO questions(id, concept_id, qtype, level, prompt) VALUES (1,1,'short_answer','recall','q')")
    con.execute("INSERT INTO attempts(question_id, concept_id, score) VALUES (1,1,0.8)")
    con.commit()
    con.close()
    # simulate the pre-7 schema: drop what migration 7 adds
    raw = sqlite3.connect(p)
    raw.executescript("DROP TABLE media_cues; DROP TABLE playback; DROP INDEX idx_books_external; "
                      "DROP INDEX idx_books_source_type; DROP INDEX idx_books_media_key;")
    for col in ("source_type", "external_id", "external_url", "series", "tier", "published_at", "duration_sec",
                "media_key", "media_path", "media_mime", "transcript_status", "media_note"):
        raw.execute(f"ALTER TABLE books DROP COLUMN {col}")
    for t in ("pages", "chunks"):
        raw.execute(f"ALTER TABLE {t} DROP COLUMN t_start")
        raw.execute(f"ALTER TABLE {t} DROP COLUMN t_end")
    raw.execute("PRAGMA user_version = 6")  # as it was before this change
    raw.commit()
    before = {t: raw.execute(f"SELECT * FROM {t}").fetchall() for t in ("chapters", "concepts", "questions", "attempts")}
    raw.close()
    con = db.connect(p)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert list(tmp_path.glob("engine.db.bak-v6-*"))
    assert con.execute("SELECT source_type, title FROM books").fetchone()[:] == ("book", "旧书")
    assert {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t}")] for t in before} == \
           {t: [tuple(r) for r in v] for t, v in before.items()}


def _episode_app(tmp_path, monkeypatch, audio: bytes | None = b"", sub: str | None = None, ext="1001", **kw):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    path = None
    if audio is not None:
        path = tmp_path / "会员" / "2026-11-12_测试：一集？.m4a"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(audio or bytes(range(256)) * 400)
    r = media.import_episode(api.con, entry(ext=ext, media_path=str(path) if path else None, **kw),
                             media.parse_vtt(sub) if sub else None)
    return api, c, r["book_id"]


def test_range_request_returns_206_without_sending_the_whole_file(tmp_path, monkeypatch):
    api, c, bid = _episode_app(tmp_path, monkeypatch)
    data = bytes(range(256)) * 400
    full = c.get("/media/luxue/1001.m4a")
    assert full.status_code == 200 and full.content == data and full.headers["content-type"] == "audio/mp4"
    part = c.get("/media/luxue/1001.m4a", headers={"Range": "bytes=1000-1999", "Accept-Encoding": "gzip"})
    assert part.status_code == 206 and part.content == data[1000:2000]
    assert part.headers["content-range"] == f"bytes 1000-1999/{len(data)}" and "content-encoding" not in part.headers
    tail = c.get("/media/luxue/1001.m4a", headers={"Range": "bytes=-100"})
    assert tail.status_code == 206 and tail.content == data[-100:]
    assert c.get("/media/luxue/9999.m4a").status_code == 404
    assert c.get("/media/..%2Fengine.db").status_code == 404


def test_episode_without_subtitles_plays_and_says_pending(tmp_path, monkeypatch):
    api, c, bid = _episode_app(tmp_path, monkeypatch, sub=None)
    d = c.get(f"/api/media/{bid}").json()
    assert d["episode"]["transcript_status"] == "pending" and d["cues"] == [] and d["concepts"] == []
    assert d["episode"]["media_url"] == "/media/luxue/1001.m4a" and d["estimate"] is None
    assert c.post(f"/api/media/{bid}/learn").status_code == 409
    eps = c.get("/api/media?type=podcast").json()["episodes"]
    assert eps[0]["transcript_status"] == "pending" and eps[0]["listened"] == 0.0 or eps[0]["listened"] is None
    assert c.get("/api/library").json() == []   # episodes are not books on the shelf


def test_audio_missing_on_this_computer_is_a_clear_404(tmp_path, monkeypatch):
    api, c, bid = _episode_app(tmp_path, monkeypatch, audio=None, sub=vtt())
    r = c.get("/media/luxue/1001.m4a")
    assert r.status_code == 404 and "找不到" in r.json()["detail"]


def test_playback_position_is_saved_on_the_server(tmp_path, monkeypatch):
    api, c, bid = _episode_app(tmp_path, monkeypatch, sub=vtt())
    c.post(f"/api/media/{bid}/progress", json={"position": 123.4, "duration": 495})
    assert c.get(f"/api/media/{bid}").json()["playback"]["position_sec"] == 123.4
    c.post(f"/api/media/{bid}/progress", json={"position": 495, "completed": True})
    c.post(f"/api/media/{bid}/progress", json={"position": 12})   # replaying keeps it finished
    ep = c.get("/api/media?type=podcast").json()["episodes"][0]
    assert ep["position_sec"] == 12 and ep["listened"] == 1.0
    assert c.post("/api/media/99999/progress", json={"position": 1}).status_code == 404


def test_learn_episode_end_to_end_with_timed_citations(tmp_path, monkeypatch, short_pages):
    api, c, bid = _episode_app(tmp_path, monkeypatch, sub=vtt())
    d = c.get(f"/api/media/{bid}").json()
    assert d["estimate"]["usd"] > 0 and len(d["cues"]) == 45 and d["chapters"][0]["t_start"] == pytest.approx(0.064)
    job = c.post(f"/api/media/{bid}/learn").json()
    j = wait_job(c, job["id"], until=("done", "partial", "failed"))
    assert j["status"] == "done", j["error"]
    st = {s["stage"]: s["status"] for s in j["stages"]}
    assert st["validate"] == st["chunk"] == "done" and st["knowledge"] == "done"
    assert "category" not in api._llm.calls   # episodes are not shelved, no category call
    d = c.get(f"/api/media/{bid}").json()
    demand = next(x for x in d["concepts"] if x["name"] == "需求")
    page_t = dict(api.con.execute("SELECT page, t_start FROM pages WHERE book_id=?", (bid,)).fetchall())
    assert demand["cites"] == [{"page": 24, "t": page_t[24]}, {"page": 25, "t": page_t[25]}] and page_t[24] > 200
    assert d["episode"]["title"] in [x["title"] for x in c.get("/api/graph").json()["books"]]
    # practice and review run exactly as for a book
    qs = c.post(f"/api/concepts/{demand['id']}/questions?dims=understand,recall,apply").json()
    assert len(qs) == 3
    for q in qs:
        c.post(f"/api/questions/{q['id']}/answer", json={"response": "A" if q["qtype"] == "single_choice" else "很好的回答 需求量", "confidence": 2})
    assert api.con.execute("SELECT count(*) FROM dim_cards WHERE concept_id=?", (demand["id"],)).fetchone()[0] == 3
    assert c.get("/api/review/due").status_code == 200
    # searching the transcript finds the episode and the second to jump to
    hits = c.get("/api/media/search", params={"q": "刘国中", "type": "podcast"}).json()
    assert hits and hits[0]["book_id"] == bid and hits[0]["t_start"] is not None
    # learning twice does not start a second job while one is done
    assert c.post(f"/api/media/{bid}/learn").status_code == 409


def test_bundle_round_trip_and_rejects_foreign_files(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    entries = [entry(ext="1", media_path="C:\\x\\a.m4a"), entry(ext="2", title="没有字幕的一集")]
    blob = media.make_bundle(entries, {"1": vtt()})
    r = c.post("/api/media/import", files={"file": ("b.zip", blob, "application/zip")}).json()
    assert r["imported"] == 2 and [p["external_id"] for p in r["pending"]] == ["2"]
    again = c.post("/api/media/import", files={"file": ("b.zip", blob, "application/zip")}).json()
    assert again["skipped"] == 2 and again["imported"] == 0
    assert api.con.execute("SELECT media_path FROM books WHERE external_id='1'").fetchone()[0] is None  # no PC paths online
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", '{"episodes": []}')
        z.writestr("../evil.sh", "x")
    assert c.post("/api/media/import", files={"file": ("e.zip", buf.getvalue(), "application/zip")}).status_code == 400


def test_import_script_reads_the_catalogue(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("imp", Path(__file__).parents[1] / "scripts" / "import_podcasts.py")
    imp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(imp)
    (tmp_path / "会员").mkdir()
    (tmp_path / "会员" / "2026-11-12_标题：A？.m4a").write_bytes(b"x" * 10)
    (tmp_path / "20261112_1001.zh.vtt").write_text(vtt(), encoding="utf-8")
    (tmp_path / "20261113_1002.en.vtt").write_text(vtt(3, lines=["(speaking in foreign language)"] * 3), encoding="utf-8")
    (tmp_path / "媒体清单.csv").write_text(
        "\ufeffpost_id,标题,日期,档位,时长,音频路径,大小MB,是否成功,失败原因,链接\n"
        "1001,标题：A？,2026-11-12,会员,0:08:15,会员\\2026-11-12_标题：A？.m4a,0.1,成功,,https://p/1001\n"
        "1002,【核心会员线上会议】 B,2026-11-13,核心会员,1:00:00,核心会员\\b.m4a,1,成功,,https://p/1002\n"
        "1003,C,2026-11-14,单独付费或未知,0:10:00,,,失败,当前账号无权限,https://p/1003\n", encoding="utf-8")
    entries, skipped = imp.read_catalogue(tmp_path)
    assert [e["external_id"] for e in entries] == ["1001", "1002"] and skipped[0]["external_id"] == "1003"
    assert entries[0]["duration_sec"] == 495 and entries[1]["series"] == "核心会员会议"
    assert Path(entries[0]["media_path"]).exists() and entries[0]["media_key"] == "luxue/1001.m4a"
    assert imp.subtitle_for(tmp_path, "1001") and imp.subtitle_for(tmp_path, "1002") is None
    dbp = tmp_path / "engine.db"
    assert imp.main(["--root", str(tmp_path), "--db", str(dbp)]) == 0
    assert imp.main(["--root", str(tmp_path), "--db", str(dbp)]) == 0   # re-run: nothing new, no duplicates
    con = db.connect(dbp)
    assert con.execute("SELECT count(*) FROM books").fetchone()[0] == 2
    assert dict(con.execute("SELECT external_id, transcript_status FROM books").fetchall()) == {"1001": "ready", "1002": "pending"}
    lst = tmp_path / "up.tsv"
    imp.main(["--root", str(tmp_path), "--upload-list", str(lst)])
    assert lst.read_text(encoding="utf-8").strip() == "会员/2026-11-12_标题：A？.m4a\tmedia/luxue/1001.m4a"


def _import_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("imp", Path(__file__).parents[1] / "scripts" / "import_podcasts.py")
    imp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(imp)
    return imp


def test_sample_video_end_to_end(tmp_path, monkeypatch):
    """The 视频 section runs the same flow: import, stream with Range, learn, cite back to the second."""
    monkeypatch.setattr(media, "PAGE_SECONDS", 2)       # 96 s sample: 2-second pages so the fake model's cites fit
    monkeypatch.setattr(media.segment, "__defaults__", (2,))
    sample = Path(__file__).parents[1] / "fixtures" / "sample-video" / "sample.mp4"
    imp = _import_script()
    e, sub = imp.video_entry(sample, "样例：需求与供给")
    assert e["source_type"] == "video" and e["media_key"].startswith("video/") and sub
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    r = media.import_manifest(api.con, [e], lambda _e: sub)
    assert len(r["imported"]) == 1 and not r["warnings"], r
    assert len(media.import_manifest(api.con, [e], lambda _e: sub)["skipped"]) == 1
    eps = c.get("/api/media?type=video").json()["episodes"]
    assert [x["title"] for x in eps] == ["样例：需求与供给"] and c.get("/api/media?type=podcast").json()["episodes"] == []
    bid = eps[0]["id"]
    d = c.get(f"/api/media/{bid}").json()
    assert d["episode"]["source_type"] == "video" and d["episode"]["series"] is None and len(d["cues"]) == 48
    part = c.get(d["episode"]["media_url"], headers={"Range": "bytes=0-1023"})
    assert part.status_code == 206 and part.headers["content-type"] == "video/mp4" and part.content == sample.read_bytes()[:1024]
    j = wait_job(c, c.post(f"/api/media/{bid}/learn").json()["id"], until=("done", "partial", "failed"))
    assert j["status"] == "done", j["error"]
    demand = next(x for x in c.get(f"/api/media/{bid}").json()["concepts"] if x["name"] == "需求")
    assert [x["t"] for x in demand["cites"]] == [pytest.approx(46.0), pytest.approx(48.0)]   # page 24 = 24th cue
    hit = c.get("/api/media/search", params={"q": "均衡价格", "type": "video"}).json()[0]
    assert hit["book_id"] == bid and hit["source_type"] == "video"
    concept = c.get(f"/api/concepts/{demand['id']}").json()
    assert concept["source_type"] == "video" and concept["cites"]


def test_two_character_search_and_catalogue_refresh(tmp_path, monkeypatch, short_pages):
    api, c, bid = _episode_app(tmp_path, monkeypatch, sub=vtt())
    hits = c.get("/api/media/search", params={"q": "需求", "type": "podcast"}).json()   # 2 characters: below the trigram size
    assert hits and hits[0]["book_id"] == bid and "需求" in hits[0]["snippet"]
    assert c.get("/api/media/search", params={"q": "数据 刘国中", "type": "podcast"}).json()   # traditional 數據 found as 数据
    assert c.get("/api/media/search", params={"q": "需_", "type": "podcast"}).json() == []   # _ is literal, not a wildcard
    # a corrected title in the catalogue reaches an episode that is already imported; the transcript stays
    pages = api.con.execute("SELECT count(*) FROM pages WHERE book_id=?", (bid,)).fetchone()[0]
    r = media.import_episode(api.con, entry(title="改过的标题", media_path=None), media.parse_vtt(vtt()))
    assert r["status"] == "updated" and api.con.execute("SELECT title FROM books WHERE id=?", (bid,)).fetchone()[0] == "改过的标题"
    assert api.con.execute("SELECT count(*) FROM pages WHERE book_id=?", (bid,)).fetchone()[0] == pages
    assert media.import_episode(api.con, entry(title="改过的标题", media_path=None), None)["status"] == "skipped"
    # a field missing from the catalogue does not erase what is stored
    assert media.import_episode(api.con, entry(title="改过的标题", duration=None), None)["status"] == "skipped"
    assert api.con.execute("SELECT duration_sec FROM books WHERE id=?", (bid,)).fetchone()[0] == 495
    assert media.import_episode(api.con, {**entry(), "title": None, "duration_sec": None}, None)["status"] == "skipped"


def test_pending_episode_keeps_learned_fields_when_subtitles_arrive(tmp_path, monkeypatch, short_pages):
    api, c, bid = _episode_app(tmp_path, monkeypatch, sub=None, duration=None)
    c.post(f"/api/media/{bid}/progress", json={"position": 30, "duration": 495})   # the player learns the length
    r = media.import_episode(api.con, {**entry(duration=None), "media_key": None}, media.parse_vtt(vtt()))
    assert r["status"] == "transcript_added"
    row = api.con.execute("SELECT duration_sec, media_key, transcript_status FROM books WHERE id=?", (bid,)).fetchone()
    assert tuple(row) == (495, "luxue/1001.m4a", "ready")


def test_concept_count_and_delete_clean_up(tmp_path, monkeypatch, short_pages):
    api, c, bid = _episode_app(tmp_path, monkeypatch, sub=vtt())
    j = wait_job(c, c.post(f"/api/media/{bid}/learn").json()["id"], until=("done", "partial", "failed"))
    assert j["status"] == "done"
    n = c.get("/api/media?type=podcast").json()["episodes"][0]["concepts"]
    cid = c.get(f"/api/media/{bid}").json()["concepts"][0]["id"]
    for q in c.post(f"/api/concepts/{cid}/questions?dims=understand,recall").json() * 2:
        c.post(f"/api/questions/{q['id']}/answer", json={"response": "A", "confidence": 2})
    ep = c.get("/api/media?type=podcast").json()["episodes"][0]
    assert ep["concepts"] == n and ep["concepts_started"] == 1   # attempts do not inflate the count
    ov = c.get("/api/overview").json()
    assert ov["learning"][0]["id"] == bid and ov["learning"][0]["source_type"] == "podcast"   # 正在学习 includes episodes
    assert ov["kpis"]["books"] == 0 and ov["kpis"]["books_learning"] == 0 and ov["books"] == []   # but they are not books
    c.post(f"/api/media/{bid}/progress", json={"position": 30})
    assert c.delete(f"/api/books/{bid}?force=true").status_code == 200
    for t in ("media_cues", "playback"):
        assert api.con.execute(f"SELECT count(*) FROM {t} WHERE book_id=?", (bid,)).fetchone()[0] == 0


EN = ["the battle for control of the internet is on", "and how old were you when you started this company", "it was just the nastiest place you can imagine"]


def test_declared_english_video_gets_its_transcript_and_plays_embedded(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    video = {"source_type": "video", "external_id": "youtube-DUhM2-mAdEk", "title": "Elon Musk on Zip2 (1998)", "series": "马斯克访谈",
             "published_at": "1998-01-01", "duration_sec": 33.0, "external_url": "https://www.youtube.com/watch?v=DUhM2-mAdEk"}
    blob = media.make_bundle([{**video, "lang": "en-US"}, {**video, "external_id": "youtube-AAAAAAAAAAA", "title": "no lang"},
                              entry(ext="9")],
                             {"youtube-DUhM2-mAdEk": vtt(3, lines=EN), "youtube-AAAAAAAAAAA": vtt(3, lines=EN), "9": vtt(3, lines=EN)})
    r = c.post("/api/media/import", files={"file": ("b.zip", blob, "application/zip")}).json()
    assert r["imported"] == 3 and r["failed"] == []
    # English is a transcript only where the catalogue says so: an undeclared video and a Chinese podcast still wait
    assert sorted(p["external_id"] for p in r["pending"]) == ["9", "youtube-AAAAAAAAAAA"]
    row = dict(api.con.execute("SELECT * FROM books WHERE external_id='youtube-DUhM2-mAdEk'").fetchone())
    assert row["transcript_status"] == "ready" and (row["embed_kind"], row["embed_id"]) == ("youtube", "DUhM2-mAdEk")
    ep = c.get(f"/api/media/{row['id']}").json()
    assert ep["episode"]["embed"] == {"kind": "youtube", "id": "DUhM2-mAdEk"} and "nastiest place" in ep["cues"][-1][2]
    assert api.con.execute("SELECT embed_kind FROM books WHERE external_id='9'").fetchone()[0] is None   # a podcast file is not embedded
    # the same link pasted later is the same episode, and a second import changes nothing
    assert c.post("/api/media/link", json={"url": "https://youtu.be/DUhM2-mAdEk"}).json()["status"] == "exists"
    again = c.post("/api/media/import", files={"file": ("b.zip", blob, "application/zip")}).json()
    assert again["imported"] == 0 and again["skipped"] == 3


def test_today_feed_offers_what_to_pick_up_again(tmp_path, monkeypatch, short_pages):
    """今天: episodes in progress, new ones, the text being read and unread articles; finished things drop out."""
    api, c, bid = _episode_app(tmp_path, monkeypatch, sub=vtt())
    f = c.get("/api/overview").json()["feed"]
    assert [e["id"] for e in f["fresh"]] == [bid] and f["listening"] == [] and f["reading"] is None and f["unread_count"] == 0
    a, b = (c.post("/api/articles", json={"title": t, "text": "正文。" * 40}).json()["id"] for t in ("甲", "乙"))
    c.post(f"/api/media/{bid}/progress", json={"position": 60})
    api.con.execute("INSERT INTO reading_state(book_id, progression) VALUES (?, 0.4)", (a,))
    api.con.commit()
    f = c.get("/api/overview").json()["feed"]
    assert [e["id"] for e in f["listening"]] == [bid] and f["fresh"] == []        # started: no longer new
    assert f["reading"]["id"] == a and f["unread_count"] == 2 and {x["id"] for x in f["unread"]} == {a, b}
    assert c.patch(f"/api/articles/{a}", json={"status": "read"}).status_code == 200
    c.post(f"/api/articles/{b}/delete", json={"on": True})
    c.post(f"/api/media/{bid}/progress", json={"position": 495, "completed": True})
    f = c.get("/api/overview").json()["feed"]
    assert f == {"listening": [], "fresh": [], "reading": None, "unread_count": 0, "unread": []}
