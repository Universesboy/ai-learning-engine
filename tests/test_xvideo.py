"""X posts as 听看 episodes (xvideo.py): links, choosing the MP4, downloading into the app, posts without a usable
video becoming articles, idempotent re-runs, the background queue and subtitles in the detected language.
No network: FxTwitter / vxtwitter, the download, ffmpeg and R2 are faked."""
import time

from contextlib import nullcontext

import pytest

from lengine import media, transcribe, xvideo
from tests.fake_llm import FakeLLM
from tests.test_pipeline import _app

PID = "2131458859420270827"
FX = {"code": 200, "tweet": {
    "url": f"https://x.com/alc2022/status/{PID}", "text": "$HIMS is fucked this time, for real\n\nhttps://t.co/abc",
    "created_at": "Thu Dec 11 18:39:27 +0000 2026", "created_timestamp": 1797014367,
    "author": {"screen_name": "alc2022", "name": "Antonio Linares"},
    "media": {"videos": [{"type": "video", "duration": 381.2, "width": 1080, "height": 1920, "variants": [
        {"url": "https://video.twimg.com/a/pl/x.m3u8?tag=29", "content_type": "application/x-mpegURL", "bitrate": 0},
        {"url": "https://video.twimg.com/a/vid/avc1/320x568/a.mp4?tag=29", "content_type": "video/mp4", "bitrate": 632000},
        {"url": "https://video.twimg.com/a/vid/avc1/720x1280/c.mp4?tag=29", "content_type": "video/mp4", "bitrate": 2176000},
        {"url": "https://video.twimg.com/a/vid/avc1/1080x1920/d.mp4?tag=29", "content_type": "video/mp4", "bitrate": 10368000}]}]}}}


def test_links_are_recognised():
    for url in (f"https://x.com/alc2022/status/{PID}", f"https://twitter.com/alc2022/status/{PID}?s=20",
                f"https://mobile.twitter.com/alc2022/status/{PID}/video/1", f"看看这个 https://x.com/i/status/{PID}",
                f"https://fxtwitter.com/alc2022/status/{PID}", f"https://x.com/i/web/status/{PID}"):
        assert xvideo.parse_link(url)["id"] == PID, url
    assert xvideo.parse_link(f"https://x.com/alc2022/status/{PID}")["url"] == f"https://x.com/alc2022/status/{PID}"
    for url in ("https://x.com/alc2022", "https://youtu.be/dQw4w9WgXcQ", "https://example.com/alc2022/status/1234567"):
        assert not xvideo.is_link(url)


def test_the_kept_file_is_at_most_720p_and_mp4():
    variants = FX["tweet"]["media"]["videos"][0]["variants"]
    assert xvideo.pick_variant(variants)["url"].endswith("c.mp4?tag=29")             # 720 wide portrait
    assert xvideo.pick_variant(variants, max_side=480)["url"].endswith("a.mp4?tag=29")
    landscape = [{"url": "https://video.twimg.com/vid/avc1/1920x1080/x.mp4", "content_type": "video/mp4"},
                 {"url": "https://video.twimg.com/vid/avc1/1280x720/y.mp4", "content_type": "video/mp4"}]
    assert xvideo.pick_variant(landscape)["url"].endswith("y.mp4")
    only_big = [{"url": "https://video.twimg.com/vid/avc1/2160x3840/z.mp4", "content_type": "video/mp4"}]
    assert xvideo.pick_variant(only_big)["url"].endswith("z.mp4")                    # better than nothing
    assert xvideo.pick_variant([{"url": "https://video.twimg.com/x.m3u8", "content_type": "application/x-mpegURL"}]) is None


def test_post_lookup_falls_back_and_tells_gone_from_outage():
    calls = []

    def get(url):
        calls.append(url)
        return (500, None) if "fxtwitter" in url else (200, {
            "tweetID": PID, "text": "hola", "user_screen_name": "alc2022", "date_epoch": 1797014367,
            "media_extended": [{"type": "video", "url": "https://video.twimg.com/b/c.mp4", "duration_millis": 5000,
                                "size": {"width": 720, "height": 1280}}]})
    post = xvideo.fetch_post(PID, get)
    assert post["text"] == "hola" and post["duration"] == 5 and post["date"] == "2026-12-11" and len(calls) == 2
    with pytest.raises(LookupError):   # a service says it is not there: the post is gone
        xvideo.fetch_post(PID, lambda u: (404, {"code": 404, "message": "NOT_FOUND"}) if "fx" in u else (404, {"error": "x"}))
    with pytest.raises(LookupError):   # a protected post answers 403 with a body
        xvideo.fetch_post(PID, lambda u: (403, {"code": 403, "message": "PRIVATE_TWEET"}) if "fx" in u else (403, {"error": "x"}))
    with pytest.raises(RuntimeError):  # only outages: try again later, do not turn it into an article
        xvideo.fetch_post(PID, lambda u: (429, None))
    parsed = xvideo.from_fxtwitter(PID, FX)
    assert parsed["user"] == "alc2022" and parsed["date"] == "2026-12-11" and parsed["duration"] == 381.2


def _fakes(tmp_path, fetched=None):
    def fetch(pid):
        if fetched is not None:
            fetched.append(pid)
        return xvideo.from_fxtwitter(pid, FX)

    def downloader(url, dest, _disks=()):
        assert "720x1280" in url
        dest.write_bytes(b"\0\0\0\x18ftypisom" + b"m" * 1000)
        return 1012

    def remuxer(src, dst):
        dst.write_bytes(src.read_bytes())
    return {"fetch": fetch, "downloader": downloader, "remuxer": remuxer}


def test_a_post_becomes_a_kept_video_once(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    fetched = []
    r = xvideo.import_post(api.con, PID, data_dir=api.DATA, uploads=api.UPLOADS, series="AntonioX", **_fakes(tmp_path, fetched))
    assert r["status"] == "created"
    ep = c.get(f"/api/media/{r['book_id']}").json()["episode"]
    assert ep["title"] == "$HIMS is fucked this time, for real" and ep["published_at"] == "2026-12-11"
    assert ep["series"] == "AntonioX" and ep["duration_sec"] == pytest.approx(381.2)
    assert ep["media_url"] == f"/media/upload/x/{PID}.mp4" and ep["transcript_status"] == "pending"
    assert ep["external_url"] == f"https://x.com/alc2022/status/{PID}" and "原帖" in ep["media_note"]
    assert (api.UPLOADS / "x" / f"{PID}.mp4").is_file()
    assert c.get(f"/media/upload/x/{PID}.mp4", headers={"Range": "bytes=0-7"}).status_code == 206
    again = xvideo.import_post(api.con, PID, data_dir=api.DATA, uploads=api.UPLOADS, **_fakes(tmp_path, fetched))
    assert again == {"status": "exists", "book_id": r["book_id"]} and fetched == [PID]   # no second lookup


def test_a_post_without_a_usable_video_becomes_an_article_once(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    no_video = {"tweet": {**FX["tweet"], "media": {}}}
    fx = _fakes(tmp_path)
    fx["fetch"] = lambda pid: xvideo.from_fxtwitter(pid, no_video)
    r = xvideo.import_post(api.con, PID, data_dir=api.DATA, uploads=api.UPLOADS, **fx)
    assert r["status"] == "article"
    art = c.get(f"/api/articles/{r['book_id']}").json()
    assert art["url"] == f"https://x.com/alc2022/status/{PID}" and art["author"] == "Antonio Linares (@alc2022)"
    assert art["title"].startswith("@alc2022：$HIMS")
    assert xvideo.import_post(api.con, PID, data_dir=api.DATA, uploads=api.UPLOADS, **fx)["status"] == "exists"
    # a deleted post keeps at least its link; a refused download keeps the text
    gone = _fakes(tmp_path)
    gone["fetch"] = lambda pid: (_ for _ in ()).throw(LookupError("NOT_FOUND"))
    assert xvideo.import_post(api.con, "1234567890123", data_dir=api.DATA, uploads=api.UPLOADS, **gone)["status"] == "article"
    import httpx
    refused = _fakes(tmp_path)

    def denied(url, dest, _disks=()):
        raise httpx.HTTPStatusError("403", request=httpx.Request("GET", url), response=httpx.Response(403))
    refused["downloader"] = denied
    assert xvideo.import_post(api.con, "2222222222222", data_dir=api.DATA, uploads=api.UPLOADS, **refused)["status"] == "article"
    assert media.find_episode(api.con, "video", "x-2222222222222") is None
    # a redirect off X's video host is not followed: the post keeps its text as an article, not a failure
    off_host = _fakes(tmp_path)

    def redirected(url, dest, _disks=()):
        raise xvideo.Refused("视频地址不在 X 的视频服务器上，没有下载")
    off_host["downloader"] = redirected
    r = xvideo.import_post(api.con, "3333333333333", data_dir=api.DATA, uploads=api.UPLOADS, **off_host)
    assert r["status"] == "article" and media.find_episode(api.con, "video", "x-3333333333333") is None


def test_videos_under_the_minimum_are_skipped(tmp_path, monkeypatch):
    api, _ = _app(tmp_path, monkeypatch, FakeLLM())
    r = xvideo.import_post(api.con, PID, data_dir=api.DATA, uploads=api.UPLOADS, min_seconds=400, **_fakes(tmp_path))
    assert r["status"] == "short" and api.con.execute("SELECT count(*) FROM books").fetchone()[0] == 0
    assert xvideo.import_post(api.con, PID, data_dir=api.DATA, uploads=api.UPLOADS, min_seconds=300, **_fakes(tmp_path))["status"] == "created"


def test_outages_are_retried_not_filed_as_articles(tmp_path, monkeypatch):
    api, _ = _app(tmp_path, monkeypatch, FakeLLM())
    fx = _fakes(tmp_path)
    fx["fetch"] = lambda pid: (_ for _ in ()).throw(RuntimeError("fxtwitter 429"))
    with pytest.raises(RuntimeError):
        xvideo.import_post(api.con, PID, data_dir=api.DATA, uploads=api.UPLOADS, **fx)
    assert api.con.execute("SELECT count(*) FROM books").fetchone()[0] == 0


def test_the_queue_imports_a_list_in_the_background_and_subtitles_in_the_spoken_language(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    monkeypatch.setattr(xvideo, "PAUSE", 0)
    fx = _fakes(tmp_path)
    monkeypatch.setattr(xvideo, "fetch_post", fx["fetch"])
    monkeypatch.setattr(xvideo, "download", fx["downloader"])
    monkeypatch.setattr(xvideo, "remux", fx["remuxer"])
    langs = []

    def whisper(_data, lang=None):
        langs.append(lang)
        return {"segments": [{"start": 0.0, "end": 4.0, "text": "HIMS is down 80% from the highs."}]}

    def transcriber(con, bid):
        return transcribe.run_here(con, bid, fetch=lambda ep, d: nullcontext(tmp_path / "a.mp4"), splitter=lambda a, d: [tmp_path / "p.mp3"],
                                   whisper=whisper, duration=lambda p: 381.2)
    (tmp_path / "p.mp3").write_bytes(b"mp3")
    xvideo.enqueue(api.con, [PID, PID, "2131447519343251555"], data_dir=api.DATA, uploads=api.UPLOADS,
                   series="AntonioX", transcriber=transcriber,
                   fetch=fx["fetch"], downloader=fx["downloader"], remuxer=fx["remuxer"])
    for _ in range(100):
        if not xvideo.busy():
            break
        time.sleep(0.05)
    s = xvideo.state()
    assert s["created"] == 2 and s["transcribed"] == 2 and s["failed"] == 0 and s["queued"] == 0
    assert langs == ["auto", "auto"]
    bid = media.find_episode(api.con, "video", f"x-{PID}")["id"]
    ep = c.get(f"/api/media/{bid}").json()
    assert ep["episode"]["transcript_status"] == "ready" and ep["cues"][0][3] == "HIMS is down 80% from the highs."
    note = ep["episode"]["media_note"]   # the post's text survives the note about AI subtitles, links and blank lines included
    assert note.startswith("原帖：$HIMS is fucked this time, for real\n\nhttps://t.co/abc") and "AI 语音识别" in note
    # Chinese podcasts keep the Mandarin default and the check against mislabeled foreign subtitles
    assert media.speech_lang({"external_id": "upload-abc"}) is None and media.speech_lang({"external_id": f"x-{PID}"}) == "auto"


def test_routes_queue_links_and_answer_exists(tmp_path, monkeypatch):
    api, c = _app(tmp_path, monkeypatch, FakeLLM())
    queued = []
    monkeypatch.setattr(xvideo, "enqueue", lambda con, ids, **kw: queued.extend(ids) or {"queued": len(ids)})
    r = c.post("/api/media/link", json={"url": f"https://x.com/alc2022/status/{PID}"}).json()
    assert r["status"] == "queued" and queued == [PID]
    r = c.post("/api/xvideo", json={"urls": [f"https://twitter.com/alc2022/status/{PID}", "2131447519343251555", "nonsense"],
                                    "series": "AntonioX"}).json()
    assert queued[1:] == [PID, "2131447519343251555"] and r["invalid"] == ["nonsense"]
    assert c.post("/api/xvideo", json={"urls": ["nonsense"]}).status_code == 422
    assert c.get("/api/xvideo").json()["running"] in (False, True)
    media.import_episode(api.con, {"source_type": "video", "external_id": f"x-{PID}", "title": "t"}, None)
    assert c.post("/api/media/link", json={"url": f"https://x.com/alc2022/status/{PID}"}).json()["status"] == "exists"
    xvideo._fallback_article(api.con, api.DATA, {"id": "3333333333333", "text": "t"}, "gone", "https://x.com/i/status/3333333333333")
    assert c.post("/api/media/link", json={"url": "https://x.com/a/status/3333333333333"}).json()["status"] == "article"


def test_each_request_keeps_its_own_settings_in_a_running_queue(tmp_path, monkeypatch):
    api, _ = _app(tmp_path, monkeypatch, FakeLLM())
    monkeypatch.setattr(xvideo, "PAUSE", 0)
    import threading
    gate, seen = threading.Event(), []
    fx = _fakes(tmp_path)
    fetch = fx["fetch"]

    def slow_fetch(pid):
        gate.wait(5)
        return fetch(pid)
    fx["fetch"] = slow_fetch
    xvideo.enqueue(api.con, [PID], data_dir=api.DATA, uploads=api.UPLOADS, series="A",
                   transcriber=lambda con, bid: seen.append(bid) or {}, **fx)
    xvideo.enqueue(api.con, ["2131447519343251555"], data_dir=api.DATA, uploads=api.UPLOADS, series=None, **fx)
    gate.set()
    for _ in range(400):
        if not xvideo.busy():
            break
        time.sleep(0.05)
    a = media.find_episode(api.con, "video", f"x-{PID}")
    b = media.find_episode(api.con, "video", "x-2131447519343251555")
    series = {r[0]: r[1] for r in api.con.execute("SELECT id, series FROM books")}
    assert series[a["id"]] == "A" and series[b["id"]] is None and seen == [a["id"]]


def test_declared_language_allow_list_keeps_the_chinese_check(tmp_path, monkeypatch):
    api, _ = _app(tmp_path, monkeypatch, FakeLLM())
    cues = [media.Cue(i * 5, i * 5 + 5, "This is an English line that was labelled as Mandarin.") for i in range(3)]
    for n, (lang, status) in enumerate((("en", "ready"), ("es", "ready"), ("auto", "ready"),
                                        ("cmn", "pending"), ("zh_hans", "pending"), ("yue", "pending"))):
        bid = media.import_episode(api.con, {"source_type": "podcast", "external_id": f"l{n}", "title": lang, "lang": lang}, cues)["book_id"]
        got = api.con.execute("SELECT transcript_status FROM books WHERE id=?", (bid,)).fetchone()[0]
        assert got == status, lang


class _Stream:
    """httpx.stream stand-in: chunks of a video, with or without a Content-Length header."""
    is_redirect = False

    def __init__(self, chunks, length=None):
        self.chunks, self.headers = chunks, ({"content-length": str(length)} if length is not None else {})
        self.read = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self, _size):
        for c in self.chunks:
            self.read += 1
            yield c


def _disk(monkeypatch, free, total=8 << 30):
    import collections
    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(xvideo.shutil, "disk_usage", lambda _p: usage(total, 0, free))


def test_a_video_the_disk_cannot_hold_twice_is_refused_before_it_fills_the_disk(tmp_path, monkeypatch):
    import httpx
    monkeypatch.setattr(xvideo, "RESERVE", 100)
    _disk(monkeypatch, 100 + 2 * 50)          # room for a 50-byte video: download + its remuxed copy
    s = _Stream([b"x" * 30, b"x" * 30], length=60)
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: s)
    with pytest.raises(xvideo.NoRoom):        # the size is known up front: nothing is downloaded
        xvideo.download("https://video.twimg.com/a.mp4", tmp_path / "in.mp4")
    assert s.read == 0 and not (tmp_path / "in.mp4").exists()

    s = _Stream([b"x" * 30, b"x" * 30, b"x" * 30])   # no Content-Length: stops once past the room
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: s)
    with pytest.raises(xvideo.NoRoom):
        xvideo.download("https://video.twimg.com/a.mp4", tmp_path / "in.mp4")
    assert s.read == 2 and (tmp_path / "in.mp4").stat().st_size == 30

    s = _Stream([b"x" * 25, b"x" * 25], length=50)
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: s)
    assert xvideo.download("https://video.twimg.com/a.mp4", tmp_path / "in.mp4") == 50


def test_a_full_disk_pauses_the_queue_and_the_next_import_carries_on(tmp_path, monkeypatch):
    api, _ = _app(tmp_path, monkeypatch, FakeLLM())
    monkeypatch.setattr(xvideo, "PAUSE", 0)
    fx, tries, full = _fakes(tmp_path), [], [True]

    def downloader(url, dest, disks=()):
        tries.append(url)
        if full[0]:
            raise xvideo.NoRoom("磁盘空间不够")
        return fx["downloader"](url, dest)

    def wait():
        for _ in range(100):
            if not xvideo.busy():
                break
            time.sleep(0.05)
        assert not xvideo.busy()
    before = xvideo.state()
    ids = ["2131447519343259991", "2131447519343259992"]
    xvideo.enqueue(api.con, ids, data_dir=api.DATA, uploads=api.UPLOADS,
                   fetch=fx["fetch"], downloader=downloader, remuxer=fx["remuxer"])
    wait()
    s = xvideo.state()
    assert len(tries) == 1 and s["failed"] == before["failed"] and "磁盘空间不够" in s["errors"][-1]
    assert s["queued"] == 2   # not retried, not counted as failed, and neither post is dropped or filed as an article
    assert api.con.execute("SELECT count(*) FROM books").fetchone()[0] == 0
    full[0] = False   # space freed: the next import carries on (the route needs a link; the queue itself needs none)
    xvideo.enqueue(api.con, [], data_dir=api.DATA, uploads=api.UPLOADS)
    wait()
    s = xvideo.state()
    assert s["queued"] == 0 and s["created"] == before["created"] + 2 and len(tries) == 3


def test_the_room_is_checked_again_while_another_job_fills_the_disk(tmp_path, monkeypatch):
    import collections
    import httpx
    monkeypatch.setattr(xvideo, "RESERVE", 0)
    usage, calls = collections.namedtuple("usage", "total used free"), []

    def disk_usage(_p):   # 1000 bytes free at first; faststart then takes 700 of them
        calls.append(1)
        return usage(8 << 30, 0, 1000 if len(calls) <= 2 else 300 - 64)
    monkeypatch.setattr(xvideo.shutil, "disk_usage", disk_usage)
    s = _Stream([b"x"] * 200)   # 200 bytes, no Content-Length: room for 500 at the start
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: s)
    with pytest.raises(xvideo.NoRoom):
        xvideo.download("https://video.twimg.com/a.mp4", tmp_path / "in.mp4", (tmp_path,))
    assert s.read == 150   # at chunk 64 (63 on disk): (236 free + 63) // 2 = a 149-byte video at most (rest + its copy)


def test_an_odd_content_length_is_treated_as_unknown():
    assert xvideo._length({"content-length": "123, 123"}) == 0 and xvideo._length({}) == 0
    assert xvideo._length({"content-length": "42"}) == 42


def test_a_video_bigger_than_the_whole_disk_is_given_up_not_paused_on(tmp_path, monkeypatch):
    import httpx
    monkeypatch.setattr(xvideo, "RESERVE", 100)
    _disk(monkeypatch, 300, total=300)   # even empty, the disk holds a 100-byte video at most
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: _Stream([b"x" * 101], length=101))
    with pytest.raises(xvideo.NotRetried) as e:
        xvideo.download("https://video.twimg.com/a.mp4", tmp_path / "in.mp4")
    assert not isinstance(e.value, xvideo.NoRoom)   # dropped from the queue instead of blocking it


class _Redirect(_Stream):
    def __init__(self, url, location):
        import httpx
        super().__init__([])
        self.is_redirect, self.url, self.headers = True, httpx.URL(url), {"location": location}


def test_only_x_video_host_is_downloaded_even_after_a_redirect(tmp_path, monkeypatch):
    """The video URL comes from FxTwitter's / vxtwitter's JSON: a variant or a redirect anywhere else than
    https://video.twimg.com (an internal address, plain http, another port) is never fetched."""
    import httpx
    _disk(monkeypatch, 8 << 30)
    assert xvideo.pick_variant([{"url": "http://169.254.169.254/latest.mp4", "content_type": "video/mp4"},
                                {"url": "https://video.twimg.com.evil.example/a.mp4", "content_type": "video/mp4"},
                                {"url": "https://video.twimg.com:8443/a.mp4", "content_type": "video/mp4"},
                                {"url": "https://u:p@video.twimg.com/a.mp4", "content_type": "video/mp4"},
                                {"url": "https://video.twimg.com./a.mp4", "content_type": "video/mp4"}]) is None
    assert xvideo.video_url_ok("https://VIDEO.twimg.com/a.mp4")   # host names are compared lower-cased
    fetched = []

    def stream(_m, url, **kw):
        fetched.append(url)
        assert kw.get("follow_redirects") is False
        if url.endswith("/hop.mp4"):
            return _Redirect(url, "/vid/ok.mp4")                        # same host, relative: followed
        if url.endswith("/away.mp4"):
            return _Redirect(url, "http://10.0.0.5/x.mp4")              # elsewhere: refused before it is fetched
        if url.endswith("/loop.mp4"):
            return _Redirect(url, url)
        return _Stream([b"x" * 10], length=10)
    monkeypatch.setattr(httpx, "stream", stream)
    for bad in ("http://video.twimg.com/a.mp4", "https://127.0.0.1/a.mp4", "file:///etc/passwd"):
        with pytest.raises(xvideo.Refused):
            xvideo.download(bad, tmp_path / "in.mp4")
    assert fetched == []
    assert xvideo.download("https://video.twimg.com/a/hop.mp4", tmp_path / "in.mp4") == 10
    assert fetched[-1] == "https://video.twimg.com/vid/ok.mp4"
    with pytest.raises(xvideo.Refused):
        xvideo.download("https://video.twimg.com/a/away.mp4", tmp_path / "in.mp4")
    assert not any("10.0.0.5" in u for u in fetched)
    with pytest.raises(RuntimeError) as loop:   # a loop on X's own host is a failure to retry, not an article
        xvideo.download("https://video.twimg.com/a/loop.mp4", tmp_path / "in.mp4")
    assert not isinstance(loop.value, xvideo.NotRetried)
