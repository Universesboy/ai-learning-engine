"""边听边记: uploads from the browser, video links, subtitles, notes (verbatim, versioned, soft delete) and
automatic subtitles. No network, no model: the sites and the speech-to-text endpoint are faked."""
import sqlite3

from contextlib import nullcontext

import pytest

from lengine import db, media, notes, transcribe
from tests.fake_llm import FakeLLM
from tests.test_media import vtt
from tests.test_pipeline import _app


def _upload(c, data: bytes, name="2026-11-12_会员直播：美联储.m4a", part=None):
    cfg = c.get("/api/upload/config").json()
    assert cfg["backend"] == "local" and cfg["voice"] is False
    up = c.post("/api/upload/create", json={"name": name, "size": len(data), "type": "audio/mp4"}).json()
    size = part or cfg["partSize"]
    parts = []
    for i in range(0, len(data), size):
        r = c.put(f"/api/upload/part?key={up['key']}&uploadId={up['uploadId']}&part={i // size + 1}", content=data[i:i + size])
        parts.append(r.json())
    done = c.post("/api/upload/complete", json={"key": up["key"], "uploadId": up["uploadId"], "parts": parts}).json()
    return up, done


def test_browser_upload_in_parts_plays_with_range_and_is_not_stored_twice(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    data = bytes(range(256)) * 1000
    up, done = _upload(c, data, part=100_000)   # 3 parts
    assert done["size"] == len(data) and up["key"].startswith("upload/") and up["key"].endswith(".m4a")
    assert not list((tmp_path / "media" / "parts").iterdir())   # parts cleaned up
    reg = c.post("/api/media/uploaded", json={"key": up["key"], "name": "2026-11-12_会员直播：美联储.m4a",
                                              "size": len(data), "mime": "audio/mp4", "duration": 3725.5}).json()
    assert reg["status"] == "created"
    ep = c.get(f"/api/media/{reg['book_id']}").json()
    assert ep["episode"]["title"] == "会员直播：美联储" and ep["episode"]["published_at"] == "2026-11-12"
    assert ep["episode"]["transcript_status"] == "pending" and ep["episode"]["media_url"] == f"/media/{up['key']}"
    assert ep["transcribe"]["estimate_usd"] == pytest.approx(0.0319, abs=1e-3) and ep["transcribe"]["available"] is False
    part = c.get(f"/media/{up['key']}", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.content == data[100:200]
    # the same file again: found before uploading, and registering it twice changes nothing
    found = c.get("/api/media/uploaded/find", params={"name": "2026-11-12_会员直播：美联储.m4a", "size": len(data)}).json()
    assert found["episode"]["id"] == reg["book_id"]
    again = c.post("/api/media/uploaded", json={"key": up["key"], "name": "2026-11-12_会员直播：美联储.m4a", "size": len(data)}).json()
    assert again == {"status": "exists", "book_id": reg["book_id"]}
    # edit the title, then subtitles arrive (.srt) and the episode becomes learnable
    assert c.patch(f"/api/media/{reg['book_id']}", json={"title": "美联储与降息"}).status_code == 200
    srt = "1\n00:00:01,000 --> 00:00:04,500\n第一句讲美联储\n\n2\n00:00:05,000 --> 00:00:09,000\n第二句讲降息的影响\n"
    r = c.post(f"/api/media/{reg['book_id']}/subtitles", files={"file": ("x.srt", srt.encode(), "text/plain")})
    assert r.status_code == 200, r.text
    ep = c.get(f"/api/media/{reg['book_id']}").json()
    assert ep["episode"]["title"] == "美联储与降息" and len(ep["cues"]) == 2 and ep["transcribe"] is None
    assert c.post(f"/api/media/{reg['book_id']}/subtitles", files={"file": ("x.srt", srt.encode())}).status_code == 422


def test_upload_rejects_bad_types_ids_and_incomplete_parts(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    assert c.post("/api/upload/create", json={"name": "a.exe", "size": 3}).status_code == 422
    up = c.post("/api/upload/create", json={"name": "a.mp3", "size": 3}).json()
    assert c.put(f"/api/upload/part?key={up['key']}&uploadId=../../etc&part=1", content=b"x").status_code == 404
    c.put(f"/api/upload/part?key={up['key']}&uploadId={up['uploadId']}&part=2", content=b"x")
    r = c.post("/api/upload/complete", json={"key": up["key"], "uploadId": up["uploadId"], "parts": [{"partNumber": 2}]})
    assert r.status_code == 409
    bad = c.post("/api/media/uploaded", json={"key": "luxue/../x.m4a", "name": "x.m4a", "size": 1})
    assert bad.status_code == 422
    assert c.post("/api/voice/transcribe").status_code == 501


def test_video_links_youtube_and_bilibili(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    monkeypatch.setattr(media, "fetch_video_meta", lambda link: {"title": f"标题 {link['id']}", "author": "作者"})
    monkeypatch.setattr(media.register_link, "__defaults__", (None, media.resolve_short_link, media.fetch_video_meta))
    r = c.post("/api/media/link", json={"url": "https://youtu.be/dQw4w9WgXcQ?t=95"}).json()
    assert r["status"] == "created" and r["start"] == 95
    ep = c.get(f"/api/media/{r['book_id']}").json()["episode"]
    assert ep["embed"] == {"kind": "youtube", "id": "dQw4w9WgXcQ"} and ep["source_type"] == "video"
    assert ep["title"] == "标题 dQw4w9WgXcQ" and ep["media_url"] is None and ep["series"] is None
    same = c.post("/api/media/link", json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=x"}).json()
    assert same["status"] == "exists" and same["book_id"] == r["book_id"]
    b = c.post("/api/media/link", json={"url": "【某视频】 https://www.bilibili.com/video/BV1xx411c7mD/?p=2"}).json()
    assert c.get(f"/api/media/{b['book_id']}").json()["episode"]["embed"] == {"kind": "bilibili", "id": "BV1xx411c7mD?p=2"}
    assert c.post("/api/media/link", json={"url": "https://evil.example/watch?v=dQw4w9WgXcQ"}).status_code == 422
    assert len(c.get("/api/media?type=video").json()["episodes"]) == 2


def test_short_link_must_land_on_bilibili():
    link = media.parse_video_link("https://b23.tv/abcd123", resolve=lambda u: "https://www.bilibili.com/video/BV1xx411c7mD?t=10")
    assert link["kind"] == "bilibili" and link["start"] == 10
    with pytest.raises(ValueError):
        media.parse_video_link("https://b23.tv/abcd123", resolve=lambda u: "https://evil.example/")


def test_notes_keep_original_words_versions_and_only_soft_delete(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = media.import_episode(api.con, {"source_type": "podcast", "external_id": "n1", "title": "一集", "media_key": "luxue/n1.m4a"},
                               media.parse_vtt(vtt(10)))["book_id"]
    n = c.post("/api/notes", json={"book_id": bid, "t_start": 23.0, "body": "我不同意：供给不是唯一原因", "stance": "disagree",
                                   "tags": ["#美联储", "美联储", " 供给 "], "origin": "voice"}).json()
    assert n["quote"] and "第2句" in n["quote"] and n["tags"] == ["美联储", "供给"] and n["source_title"] == "一集"
    e = c.patch(f"/api/notes/{n['id']}", json={"body": "我部分同意", "reason": "又听了一遍"}).json()
    assert e["version"] == 2 and e["stance"] == "disagree"
    full = c.get(f"/api/notes/{n['id']}").json()
    assert [v["body"] for v in full["versions"]] == ["我不同意：供给不是唯一原因", "我部分同意"]
    assert full["versions"][1]["reason"] == "又听了一遍"
    assert c.post("/api/notes", json={"body": "   "}).status_code == 422
    free = c.post("/api/notes", json={"body": "随手的想法，不挂任何来源"}).json()
    assert free["book_id"] is None
    # search: words, quote, title; per episode in listening order
    assert [x["id"] for x in c.get("/api/notes", params={"q": "部分"}).json()] == [n["id"]]
    assert [x["id"] for x in c.get("/api/notes", params={"q": "一集"}).json()] == [n["id"]]
    assert c.get(f"/api/media/{bid}").json()["notes"][0]["id"] == n["id"]
    # delete is soft, restore brings it back, history only grows
    c.post(f"/api/notes/{n['id']}/delete")
    assert c.get("/api/notes").json()[0]["id"] == free["id"] and len(c.get("/api/notes").json()) == 1
    assert c.get("/api/notes", params={"deleted": True}).json()[0]["id"] == n["id"]
    c.post(f"/api/notes/{n['id']}/restore")
    assert [v["action"] for v in c.get(f"/api/notes/{n['id']}").json()["versions"]] == ["create", "edit", "delete", "restore"]
    with pytest.raises(sqlite3.DatabaseError):
        api.con.execute("DELETE FROM notes WHERE id=?", (n["id"],))
    with pytest.raises(sqlite3.DatabaseError):
        api.con.execute("UPDATE note_versions SET body='改写' WHERE note_id=?", (n["id"],))
    api.con.rollback()
    md = c.get("/api/notes/export.md").text
    assert "## 一集" in md and "我部分同意" in md and "【不认同】" in md and "> " in md and "#美联储" in md
    # the episode is deleted: the note stays, with its title snapshot
    c.delete(f"/api/books/{bid}?force=true")
    kept = c.get(f"/api/notes/{n['id']}").json()
    assert kept["book_id"] is None and kept["source_title"] == "一集"


def test_migration_8_upgrades_a_v7_database(tmp_path):
    p = tmp_path / "engine.db"
    con = db.connect(p)
    con.execute("PRAGMA user_version = 7")
    con.execute("DROP TABLE notes")
    con.execute("DROP TABLE note_versions")
    con.execute("INSERT INTO books(title) VALUES ('留着')")
    con.commit()
    con.close()
    con = db.connect(p)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert con.execute("SELECT title FROM books").fetchone()[0] == "留着"
    assert notes.create(con, "x")["version"] == 1
    assert list(tmp_path.glob("engine.db.bak-v7-*"))


def test_auto_subtitles_from_speech_to_text_pieces(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = media.import_episode(api.con, {"source_type": "podcast", "external_id": "t1", "title": "没字幕", "duration_sec": 600,
                                         "media_key": "upload/t1.m4a"}, None)["book_id"]
    pieces = [tmp_path / "p0.mp3", tmp_path / "p1.mp3"]
    for p in pieces:
        p.write_bytes(b"mp3")
    answers = iter([{"segments": [{"start": 0.5, "end": 4.0, "text": "我們今天講美聯儲"}, {"start": 4.0, "end": 9.0, "text": "降息會怎樣影響市場"}]},
                    RuntimeError("timeout"),   # a failed piece is retried
                    {"segments": [{"start": 1.0, "end": 5.0, "text": "第二段講供給和需求"}]}])

    def whisper(_data):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    transcribe.run(api.con, bid, fetch=lambda ep, d: nullcontext(tmp_path / "a.m4a"), splitter=lambda a, d: pieces,
                   whisper=whisper, duration=lambda p: 300.0)
    ep = c.get(f"/api/media/{bid}").json()
    assert ep["episode"]["transcript_status"] == "ready" and "AI 语音识别" in ep["episode"]["media_note"]
    assert [round(x[0], 1) for x in ep["cues"]] == [0.5, 4.0, 301.0] and ep["cues"][0][3] == "我们今天讲美联储"
    usage = api.con.execute("SELECT count(*), sum(prompt_tokens) FROM llm_usage WHERE purpose='transcribe'").fetchone()
    assert tuple(usage) == (2, 600)
    # a failure is recorded on the episode
    bid2 = media.import_episode(api.con, {"source_type": "podcast", "external_id": "t2", "title": "坏", "media_key": "upload/t2.m4a"}, None)["book_id"]
    with pytest.raises(RuntimeError):
        transcribe.run(api.con, bid2, fetch=lambda ep, d: nullcontext(tmp_path / "a.m4a"), splitter=lambda a, d: [],
                       whisper=whisper, duration=lambda p: 1.0)
    tr = c.get(f"/api/media/{bid2}").json()["transcribe"]
    assert tr["status"] == "failed" and "没有可转写" in tr["error"]


def test_interrupted_transcription_can_be_restarted_and_upload_keys_are_bound(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = media.import_episode(api.con, {"source_type": "podcast", "external_id": "s1", "title": "断了", "media_key": "upload/s1.m4a"}, None)["book_id"]
    api.con.execute("UPDATE books SET transcribe_status='running' WHERE id=?", (bid,))   # the container restarted mid-way
    api.con.commit()
    tr = c.get(f"/api/media/{bid}").json()["transcribe"]
    assert tr["status"] == "failed" and "中断" in tr["error"]
    # complete only accepts the key that create issued for this upload
    a = c.post("/api/upload/create", json={"name": "a.mp3", "size": 3}).json()
    b = c.post("/api/upload/create", json={"name": "b.mp3", "size": 3}).json()
    c.put(f"/api/upload/part?key={b['key']}&uploadId={b['uploadId']}&part=1", content=b"abc")
    assert c.put(f"/api/upload/part?key={a['key']}&uploadId={b['uploadId']}&part=1", content=b"x").status_code == 404
    r = c.post("/api/upload/complete", json={"key": a["key"], "uploadId": b["uploadId"], "parts": [{"partNumber": 1}]})
    assert r.status_code == 404
    assert c.post("/api/upload/complete", json={"key": b["key"], "uploadId": b["uploadId"], "parts": [{"partNumber": 1}]}).json()["size"] == 3


def test_piece_duration_without_ffprobe(tmp_path, monkeypatch):
    """The cloud image has ffmpeg but no ffprobe: the length comes from the constant-bitrate size."""
    from lengine import transcribe

    def missing(*a, **k):
        raise FileNotFoundError("ffprobe")
    monkeypatch.setattr(transcribe.subprocess, "run", missing)
    p = tmp_path / "piece0000.mp3"
    p.write_bytes(b"\0" * (300 * 48000 // 8))
    assert abs(transcribe._duration(p) - 300) < 0.01
