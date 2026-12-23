"""Faststart for uploaded podcasts and videos: move the MP4 index (moov) in front of the media data (mdat).

Phone recorders and many exports write moov at the end. The player streams with preload="metadata", and iPhone
Safari reads only the start of the file first, so such a file starts slowly or not at all until the end is fetched.
ffmpeg remuxes it without re-encoding (`-c copy -movflags +faststart`): same audio and video, same length.

Online the file lives in R2 under media/<key>; rclone (configured in the container) reads its first bytes, and only
when moov comes after mdat downloads it, remuxes, checks the result and uploads it under a new key
(upload/abc.m4a → upload/abc.fs.m4a), then points the episode at it. The original object stays where it was: a
player that already cached byte ranges of it, an open page or a running transcription keep reading a file whose
offsets match, and it is the backup. Never overwritten in place, because cached ranges of the old layout mixed with
the new one would garble playback.
Runs one file at a time in a background thread after an upload is registered, and once over existing uploads
(POST /api/faststart).
"""
from __future__ import annotations

import os
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

from . import disk, media

EXTENSIONS = {".m4a", ".mp4", ".m4v", ".mov"}
HEAD_BYTES = 256 * 1024
_lock = threading.Lock()
_work = threading.Lock()   # one remux at a time: each downloads a whole file to the container's disk
_running: set[str] = set()
_state = {"checked": 0, "fixed": 0, "failed": 0, "last_error": None}


def busy() -> bool:
    return bool(_running)


def state() -> dict:
    return {**_state, "running": sorted(_running)}


def moov_first(head: bytes) -> bool | None:
    """True when moov comes before mdat in these first bytes, False when mdat comes first, None when unknown."""
    pos = 0
    while pos + 8 <= len(head):
        size, kind = struct.unpack(">I4s", head[pos:pos + 8])
        if size == 1:
            if pos + 16 > len(head):
                return None
            size = struct.unpack(">Q", head[pos + 8:pos + 16])[0]
        elif size == 0:   # the box runs to the end of the file
            size = None
        if kind == b"moov":
            return True
        if kind == b"mdat":
            return False
        if size is None or size < 8:
            return None
        pos += size
    return None


def _remote(bucket: str, key: str) -> str:
    return f"r2:{bucket}/{key}"


def _rclone(*args: str, timeout: int = 1800) -> bytes:
    return subprocess.run(["rclone", *args], check=True, capture_output=True, timeout=timeout).stdout


def read_head(bucket: str, key: str) -> bytes:
    return _rclone("cat", "--count", str(HEAD_BYTES), _remote(bucket, media.MEDIA_PREFIX + key), timeout=120)


def remux(src: Path, dst: Path) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-map", "0", "-c", "copy",
                    "-movflags", "+faststart", str(dst)], check=True, capture_output=True, timeout=1800)


def _duration(path: Path) -> float:
    """Seconds from ffmpeg's header line; 0 when unknown (e.g. 'Duration: N/A'), which skips the comparison."""
    out = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-f", "null", "-t", "0", "-"],
                         capture_output=True, timeout=120).stderr.decode(errors="ignore")
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Duration:"):
            try:
                h, m, s = line.split(",")[0].split()[1].split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            except ValueError:
                return 0.0
    return 0.0


def new_key(key: str) -> str:
    p = Path(key)
    return str(p.with_name(f"{p.stem}.fs{p.suffix}"))


def fix(key: str, *, bucket: str | None = None, head=read_head, rclone=_rclone, remuxer=remux,
        duration=_duration) -> str | None:
    """The key of the faststart copy when one was made, else None (already faststart, unknown layout, or not an
    MP4-family file). Raises on failure."""
    bucket = bucket or os.environ.get("R2_BUCKET")
    if not bucket or Path(key).suffix.lower() not in EXTENSIONS:
        return None
    if moov_first(head(bucket, key)) is not False:
        return None
    target = new_key(key)
    with tempfile.TemporaryDirectory(prefix="faststart-") as tmp:
        src, dst = Path(tmp) / f"in{Path(key).suffix}", Path(tmp) / f"out{Path(key).suffix}"
        # the file is on disk twice (download + remuxed copy) until the copy is stored: room for both, or NoRoom
        with disk.r2_download(_remote(bucket, media.MEDIA_PREFIX + key), src, copies=2, rclone=rclone):
            remuxer(src, dst)
            with dst.open("rb") as f:
                remuxed_head = f.read(HEAD_BYTES)
            if moov_first(remuxed_head) is not True:
                raise RuntimeError("重新封装后索引仍不在文件开头")
            a, b = duration(src), duration(dst)
            if a and abs(a - b) > 1.0:
                raise RuntimeError(f"重新封装后时长不一致（{a:.1f}s → {b:.1f}s）")
            # moving the index (and dropping padding) changes the size a little; a big change means the copy lost data
            if abs(dst.stat().st_size - src.stat().st_size) > max(1024 * 1024, src.stat().st_size // 50):
                raise RuntimeError(f"重新封装后大小变化过大（{src.stat().st_size} → {dst.stat().st_size} 字节）")
            rclone("copyto", str(dst), _remote(bucket, media.MEDIA_PREFIX + target))
    return target


def _played(con, key: str) -> bool:
    return con.execute("SELECT 1 FROM books WHERE media_key=? LIMIT 1", (key,)).fetchone() is not None


def repoint(con, old: str, new: str) -> int:
    """Episodes playing `old` play `new` from now on (same audio, index first)."""
    n = con.execute("UPDATE books SET media_key=? WHERE media_key=?", (new, old)).rowcount
    con.commit()
    return n


def _run(con, keys: list[str], **kw) -> None:
    for key in keys:
        try:
            with _work:
                if con is not None and not _played(con, key):
                    continue   # fixed meanwhile (an earlier run repointed it) or the episode is gone
                target = fix(key, **kw)
                if target and not repoint(con, key, target) and not _played(con, target):
                    # the episode was deleted or changed meanwhile: drop the copy nobody plays
                    (kw.get("rclone") or _rclone)("deletefile", _remote(kw.get("bucket") or os.environ.get("R2_BUCKET", ""),
                                                                       media.MEDIA_PREFIX + target))
                    target = None
            with _lock:
                _state["checked"] += 1
                _state["fixed"] += bool(target)
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the rest
            msg = e.stderr.decode(errors="ignore")[-300:] if isinstance(e, subprocess.CalledProcessError) and e.stderr else str(e)
            with _lock:
                _state["failed"] += 1
                _state["last_error"] = f"{key}: {msg}"[:500]
        finally:
            with _lock:
                _running.discard(key)


def start(con, keys: list[str], **kw) -> list[str]:
    """Checks these media keys in a background thread; returns the ones queued (not already being checked)."""
    with _lock:
        todo = [k for k in dict.fromkeys(keys) if k not in _running and Path(k).suffix.lower() in EXTENSIONS]
        _running.update(todo)
    if todo:
        threading.Thread(target=_run, args=(con, todo), kwargs=kw, daemon=True, name="faststart").start()
    return todo


def uploaded_keys(con) -> list[str]:
    """Media keys of every uploaded episode stored in R2 (not on this computer) that has no faststart copy yet."""
    rows = con.execute("SELECT media_key FROM books WHERE media_key LIKE ? AND media_key NOT LIKE '%.fs.%' "
                       "AND (media_path IS NULL OR media_path='')", (media.UPLOAD_PREFIX + "%",)).fetchall()
    return [r["media_key"] for r in rows]
