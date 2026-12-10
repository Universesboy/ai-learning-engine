"""Faststart for uploaded podcasts and videos: move the MP4 index (moov) in front of the media data (mdat).

Phone recorders and many exports write moov at the end. The player streams with preload="metadata", and iPhone
Safari reads only the start of the file first, so such a file starts slowly or not at all until the end is fetched.
ffmpeg remuxes it without re-encoding (`-c copy -movflags +faststart`): same audio and video, same length.

Online the file lives in R2 under media/<key>; rclone (configured in the container) reads its first bytes, and only
when moov comes after mdat downloads it, remuxes, checks the result, keeps the original under
backups/media-original/<key> and writes the new file over the same key, so links and episodes stay the same.
Runs in a background thread after an upload is registered, and once over existing uploads (POST /api/faststart).
"""
from __future__ import annotations

import os
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

from . import media

EXTENSIONS = {".m4a", ".mp4", ".m4v", ".mov"}
HEAD_BYTES = 256 * 1024
BACKUP_PREFIX = "backups/media-original/"
_lock = threading.Lock()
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
    out = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-f", "null", "-t", "0", "-"],
                         capture_output=True, timeout=120).stderr.decode(errors="ignore")
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Duration:"):
            h, m, s = line.split(",")[0].split()[1].split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def fix(key: str, *, bucket: str | None = None, head=read_head, rclone=_rclone, remuxer=remux,
        duration=_duration) -> str:
    """'ok' (already faststart or not an MP4-family file), 'fixed', or 'unknown'. Raises on failure."""
    bucket = bucket or os.environ.get("R2_BUCKET")
    if not bucket or Path(key).suffix.lower() not in EXTENSIONS:
        return "ok"
    first = moov_first(head(bucket, key))
    if first is not False:
        return "ok" if first else "unknown"
    with tempfile.TemporaryDirectory(prefix="faststart-") as tmp:
        src, dst = Path(tmp) / f"in{Path(key).suffix}", Path(tmp) / f"out{Path(key).suffix}"
        rclone("copyto", _remote(bucket, media.MEDIA_PREFIX + key), str(src))
        remuxer(src, dst)
        with dst.open("rb") as f:
            remuxed_head = f.read(HEAD_BYTES)
        if moov_first(remuxed_head) is not True:
            raise RuntimeError("重新封装后索引仍不在文件开头")
        a, b = duration(src), duration(dst)
        if a and abs(a - b) > 1.0:
            raise RuntimeError(f"重新封装后时长不一致（{a:.1f}s → {b:.1f}s）")
        rclone("copyto", _remote(bucket, media.MEDIA_PREFIX + key), _remote(bucket, BACKUP_PREFIX + key))
        rclone("copyto", str(dst), _remote(bucket, media.MEDIA_PREFIX + key))
    return "fixed"


def _run(keys: list[str], **kw) -> None:
    for key in keys:
        try:
            result = fix(key, **kw)
            _state["checked"] += 1
            if result == "fixed":
                _state["fixed"] += 1
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the rest
            _state["failed"] += 1
            msg = e.stderr.decode(errors="ignore")[-300:] if isinstance(e, subprocess.CalledProcessError) and e.stderr else str(e)
            _state["last_error"] = f"{key}: {msg}"[:500]
        finally:
            with _lock:
                _running.discard(key)


def start(keys: list[str], **kw) -> list[str]:
    """Checks these media keys in a background thread; returns the ones queued (not already being checked)."""
    with _lock:
        todo = [k for k in dict.fromkeys(keys) if k not in _running and Path(k).suffix.lower() in EXTENSIONS]
        _running.update(todo)
    if todo:
        threading.Thread(target=_run, args=(todo,), kwargs=kw, daemon=True, name="faststart").start()
    return todo


def uploaded_keys(con) -> list[str]:
    """Media keys of every uploaded episode stored in R2 (not on this computer)."""
    rows = con.execute("SELECT media_key FROM books WHERE media_key LIKE ? AND (media_path IS NULL OR media_path='')",
                       (media.UPLOAD_PREFIX + "%",)).fetchall()
    return [r["media_key"] for r in rows]
