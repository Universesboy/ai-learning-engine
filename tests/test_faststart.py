"""Faststart: uploaded MP4/M4A files with the index (moov) at the end get it moved to the front, losslessly."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lengine import faststart

HAS_FFMPEG = shutil.which("ffmpeg") is not None


def box(kind: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def test_moov_first_reads_top_level_boxes():
    assert faststart.moov_first(box(b"ftyp", b"M4A ") + box(b"moov", b"x" * 20) + box(b"mdat", b"y" * 50)) is True
    assert faststart.moov_first(box(b"ftyp", b"M4A ") + box(b"free") + box(b"mdat", b"y" * 50) + box(b"moov")) is False
    # 64-bit size on mdat still counts as mdat first
    big = (1).to_bytes(4, "big") + b"mdat" + (10**9).to_bytes(8, "big")
    assert faststart.moov_first(box(b"ftyp", b"isom") + big) is False
    assert faststart.moov_first(b"ID3\x03garbage") is None
    assert faststart.moov_first(box(b"ftyp", b"M4A ")) is None   # cut before either box


def test_non_mp4_and_already_faststart_files_are_left_alone():
    calls = []
    head = lambda bucket, key: box(b"ftyp") + box(b"moov") + box(b"mdat")
    assert faststart.fix("upload/a.mp3", bucket="b", head=head, rclone=lambda *a: calls.append(a)) is None
    assert faststart.fix("upload/a.m4a", bucket="b", head=head, rclone=lambda *a: calls.append(a)) is None
    assert calls == []


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")
def test_fix_writes_a_faststart_copy_under_a_new_key_and_keeps_the_original(tmp_path):
    # a real m4a with moov at the end (ffmpeg's default for mp4 output)
    remote = tmp_path / "r2"
    (remote / "media/upload").mkdir(parents=True)
    src = remote / "media/upload/ep.m4a"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-c:a", "aac", str(src)], check=True)
    original = src.read_bytes()
    assert faststart.moov_first(original[:4096]) is False

    def local(path: str) -> Path:   # "r2:bucket/key" → a folder standing in for the bucket
        return remote / path.split("/", 1)[1] if path.startswith("r2:") else Path(path)

    def fake_rclone(cmd, a, b, timeout=0):
        if cmd == "size":   # disk.r2_size: `rclone size --json r2:…`
            return json.dumps({"count": 1, "bytes": local(b).stat().st_size}).encode()
        assert cmd == "copyto"
        dst = local(b)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local(a), dst)
        return b""

    head = lambda bucket, key: (remote / "media" / key).read_bytes()[: faststart.HEAD_BYTES]
    assert faststart.fix("upload/ep.m4a", bucket="b", head=head, rclone=fake_rclone) == "upload/ep.fs.m4a"
    fixed = (remote / "media/upload/ep.fs.m4a").read_bytes()
    assert faststart.moov_first(fixed[:4096]) is True
    assert src.read_bytes() == original                # never overwritten: cached ranges of it stay valid
    assert abs(len(fixed) - len(original)) < 2048      # remux only, no re-encode
    # the copy needs nothing more
    assert faststart.fix("upload/ep.fs.m4a", bucket="b", head=head, rclone=fake_rclone) is None


def test_start_runs_in_background_and_reports_failures(monkeypatch):
    monkeypatch.setattr(faststart, "_state", {"checked": 0, "fixed": 0, "failed": 0, "last_error": None})

    def boom(key, **kw):
        raise RuntimeError("no network")
    monkeypatch.setattr(faststart, "fix", boom)
    queued = faststart.start(None, ["upload/x.m4a", "upload/x.m4a", "upload/y.mp3"])
    assert queued == ["upload/x.m4a"]
    for t in __import__("threading").enumerate():
        if t.name == "faststart":
            t.join(5)
    assert faststart.state()["failed"] == 1 and "no network" in faststart.state()["last_error"]
    assert not faststart.busy()


def test_online_upload_queues_faststart_and_the_one_off_covers_existing_uploads(tmp_path, monkeypatch):
    from tests.fake_llm import FakeLLM
    from tests.test_pipeline import _app
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    queued = []
    monkeypatch.setattr(faststart, "start", lambda con, keys, **kw: queued.extend(keys) or list(keys))
    assert c.post("/api/faststart").status_code == 400          # local install: files are on this computer
    monkeypatch.setenv("R2_BUCKET", "bucket")                   # online: the browser uploaded straight to R2
    reg = c.post("/api/media/uploaded", json={"key": "upload/abc123.m4a", "name": "ep.m4a", "size": 10}).json()
    assert reg["status"] == "created" and queued == ["upload/abc123.m4a"]
    again = c.post("/api/media/uploaded", json={"key": "upload/abc123.m4a", "name": "ep.m4a", "size": 10}).json()
    assert again["status"] == "exists" and queued == ["upload/abc123.m4a"]   # not twice
    queued.clear()
    r = c.post("/api/faststart").json()
    assert queued == ["upload/abc123.m4a"] and r["queued"] == 1
    assert c.get("/api/busy").json()["busy"] is False
    # once fixed, the episode plays the copy and the one-off skips it
    assert faststart.repoint(api.con, "upload/abc123.m4a", "upload/abc123.fs.m4a") == 1
    ep = c.get(f"/api/media/{reg['book_id']}").json()["episode"]
    assert ep["media_url"] == "/media/upload/abc123.fs.m4a"
    assert faststart.uploaded_keys(api.con) == []


def test_duration_unknown_is_zero(tmp_path, monkeypatch):
    class Done:
        stderr = b"  Duration: N/A, start: 0.000000, bitrate: N/A\n"
    monkeypatch.setattr(faststart.subprocess, "run", lambda *a, **k: Done())
    assert faststart._duration(tmp_path / "x.m4a") == 0.0


def test_copy_of_a_deleted_episode_is_removed(monkeypatch):
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE books (id INTEGER PRIMARY KEY, media_key TEXT)")
    con.execute("INSERT INTO books(media_key) VALUES ('upload/gone.m4a'), ('upload/done.fs.m4a')")
    removed = []

    def fix(key, **kw):   # the episode is deleted while its copy is being made
        con.execute("DELETE FROM books WHERE media_key='upload/gone.m4a'")
        return faststart.new_key(key)
    monkeypatch.setattr(faststart, "fix", fix)
    faststart._run(con, ["upload/gone.m4a"], bucket="b", rclone=lambda *a, **k: removed.append(a))
    assert removed == [("deletefile", "r2:b/media/upload/gone.fs.m4a")]
    # a key queued twice: the second run finds the episode already on the copy and touches nothing
    removed.clear()
    faststart._run(con, ["upload/done.m4a"], bucket="b", rclone=lambda *a, **k: removed.append(a))
    assert removed == [] and faststart._played(con, "upload/done.fs.m4a")
