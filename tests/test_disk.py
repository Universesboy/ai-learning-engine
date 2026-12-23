"""Whole-file downloads from R2 claim room on the container's disk first (lengine/disk.py).

Second time this class of bug turned up (12-12: X video downloads, xvideo.room_for; 12-22: faststart and 自动字幕
copying a whole upload of up to 5 GB onto the 8 GB disk). test_every_r2_download_goes_through_disk keeps a third
module from fetching a whole file some other way.
"""
import json
import re
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path

import pytest

from lengine import disk, faststart, transcribe, xvideo

MB = 1024 ** 2
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def small_disk(monkeypatch):
    """A 1000 MB disk with `free["mb"]` free and 100 MB kept in reserve."""
    free = {"mb": 900}
    monkeypatch.setattr(disk, "RESERVE", 100 * MB)
    monkeypatch.setattr(disk.shutil, "disk_usage", lambda _p: Usage(1000 * MB, (1000 - free["mb"]) * MB, free["mb"] * MB))
    return free


def fake_rclone(size_mb: int, calls: list):
    def rclone(*args, timeout=0):
        calls.append(args[0])
        if args[0] == "size":
            return json.dumps({"count": 1, "bytes": size_mb * MB}).encode()
        return b""
    return rclone


def test_claim_counts_what_running_work_has_claimed(small_disk, tmp_path):
    with disk.claim(500 * MB, tmp_path):
        assert disk.claimed() == 500 * MB
        with pytest.raises(disk.NoRoom, match="磁盘空间不够"):   # 900 free - 100 reserve - 500 claimed = 300 left
            with disk.claim(400 * MB, tmp_path):
                pass
        with disk.claim(300 * MB, tmp_path):
            pass
    assert disk.claimed() == 0
    with disk.claim(800 * MB, tmp_path):   # released: the whole room is there again
        pass


def test_bytes_a_job_has_written_are_not_counted_twice(monkeypatch, tmp_path):
    """Review 12-22: the written part of a claim is already out of `free`; counting the claim too refused work
    that fits (a 2000 MB faststart blocked a 1500 MB 自动字幕 with almost 2 GB to spare)."""
    monkeypatch.setattr(disk, "RESERVE", 0)
    B = 4096   # whole disk blocks: the claim counts blocks the files hold
    free = {"b": 1000 * B}
    monkeypatch.setattr(disk.shutil, "disk_usage", lambda _p: Usage(2000 * B, 2000 * B - free["b"], free["b"]))
    job = tmp_path / "job"
    job.mkdir()
    with disk.claim(600 * B, job):
        (job / "download").write_bytes(b"x" * 400 * B)   # the job writes 400 of its 600
        free["b"] -= 400 * B
        assert disk.claimed() == 200 * B
        with disk.claim(400 * B, tmp_path / "other"):   # 600 free - 200 still to come = 400: fits
            pass
        with pytest.raises(disk.NoRoom):
            with disk.claim(400 * B + 1, tmp_path / "other"):
                pass


def test_a_file_too_big_for_the_empty_disk_says_so(small_disk, tmp_path):
    with pytest.raises(disk.NoRoom, match="磁盘放不下"):
        with disk.claim(950 * MB, tmp_path):
            pass


def test_faststart_refuses_before_downloading_a_file_the_disk_cannot_hold_twice(small_disk):
    calls = []
    head = lambda bucket, key: faststart_box(b"ftyp") + faststart_box(b"mdat") + faststart_box(b"moov")
    with pytest.raises(disk.NoRoom):   # 500 MB twice = 1000 MB, only 800 MB to spare
        faststart.fix("upload/big.mp4", bucket="b", head=head, rclone=fake_rclone(500, calls),
                      remuxer=lambda a, b: pytest.fail("nothing to remux"))
    assert calls == ["size"]   # asked for the size, wrote nothing
    assert disk.claimed() == 0


def test_faststart_keeps_room_for_both_copies_while_it_works(small_disk):
    calls, seen = [], []

    def remuxer(src, dst):
        seen.append(disk.claimed())
        src.write_bytes(b"")   # stands in for the download
        dst.write_bytes(faststart_box(b"ftyp") + faststart_box(b"moov") + faststart_box(b"mdat"))
    head = lambda bucket, key: faststart_box(b"ftyp") + faststart_box(b"mdat") + faststart_box(b"moov")
    assert faststart.fix("upload/ok.m4a", bucket="b", head=head, rclone=fake_rclone(300, calls), remuxer=remuxer,
                         duration=lambda p: 0) == "upload/ok.fs.m4a"
    assert seen == [600 * MB] and calls == ["size", "copyto", "copyto"] and disk.claimed() == 0


def test_transcribe_refuses_an_online_file_bigger_than_the_room(small_disk, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("R2_BUCKET", "b")
    monkeypatch.setattr(disk, "_rclone", fake_rclone(850, calls))
    with pytest.raises(disk.NoRoom):
        with transcribe.fetch_audio({"media_key": "upload/long.mp4"}, tmp_path):
            pytest.fail("no audio when there is no room")
    assert calls == ["size"]
    calls.clear()
    monkeypatch.setattr(disk, "_rclone", fake_rclone(700, calls))
    with transcribe.fetch_audio({"media_key": "upload/long.mp4"}, tmp_path) as audio:
        assert audio == tmp_path / "audio.mp4" and disk.claimed() == 700 * MB
    assert calls == ["size", "copyto"] and disk.claimed() == 0


def test_transcribe_frees_the_download_once_it_is_cut_into_pieces(tmp_path, monkeypatch):
    from lengine import media
    from tests.fake_llm import FakeLLM
    from tests.test_pipeline import _app
    api, _c = _app(tmp_path, monkeypatch, FakeLLM())
    bid = media.import_episode(api.con, {"source_type": "video", "external_id": "d1", "title": "长视频", "duration_sec": 60,
                                         "media_key": "upload/d1.mp4"}, None)["book_id"]

    @contextmanager
    def fetch(ep, dest):
        audio = dest / "audio.mp4"
        audio.write_bytes(b"x")
        yield audio

    def splitter(audio, dest):
        piece = dest / "piece0000.mp3"
        piece.write_bytes(b"y")
        return [piece]

    seen = {}

    def splitter_spy(audio, dest):
        seen["dir"] = dest
        return splitter(audio, dest)

    def whisper_spy(data):
        seen["files"] = sorted(p.name for p in seen["dir"].iterdir())
        return {"segments": [{"start": 0, "end": 1, "text": "你好"}]}
    transcribe.run(api.con, bid, fetch=fetch, splitter=splitter_spy, whisper=whisper_spy, duration=lambda p: 1.0)
    assert seen["files"] == ["piece0000.mp3"]   # the big download is gone while the pieces are transcribed


def test_x_video_room_leaves_out_what_others_claimed(monkeypatch, tmp_path):
    monkeypatch.setattr(xvideo.shutil, "disk_usage", lambda _p: Usage(1000 * MB, 0, 1000 * MB))
    monkeypatch.setattr(disk, "RESERVE", 0)
    monkeypatch.setattr(xvideo, "RESERVE", 0)
    assert xvideo.room_for(tmp_path) == 500 * MB
    with disk.claim(400 * MB, tmp_path):
        assert xvideo.room_for(tmp_path) == 300 * MB


R2_DOWNLOAD = re.compile(r"""["']copyto["']\s*,\s*(?:f?["']r2:|_remote\()""")


def test_every_r2_download_goes_through_disk():
    """`rclone copyto r2:… <local>` copies a whole object onto the disk: only disk.r2_download may do that, after
    claiming the room. (Uploads, copyto <local> r2:…, are fine anywhere.)"""
    root = Path(disk.__file__).parent
    offenders = []
    for p in sorted(root.rglob("*.py")):
        if p.name != "disk.py":
            text = p.read_text(encoding="utf-8")   # whole text: a call split over lines is caught too
            offenders += [f"{p.relative_to(root.parent)}:{text.count(chr(10), 0, m.start()) + 1}"
                          for m in R2_DOWNLOAD.finditer(text)]
    assert offenders == [], "download from R2 with disk.r2_download so the disk keeps room: " + ", ".join(offenders)
    # and the pattern does catch the old way
    assert R2_DOWNLOAD.search('rclone("copyto", _remote(bucket, key), str(src))')
    assert R2_DOWNLOAD.search('["rclone", "copyto", f"r2:{bucket}/{key}", str(out)]')
    assert R2_DOWNLOAD.search('rclone(\n    "copyto",\n    _remote(bucket, key), str(src))')
    assert not R2_DOWNLOAD.search('rclone("copyto", str(dst), _remote(bucket, key))')


def faststart_box(kind: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload
