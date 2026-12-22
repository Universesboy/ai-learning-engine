"""Room on the container's disk for whole media files fetched from R2.

The container has 8 GB in all (instance_type standard-1 in deploy/cloudflare/wrangler.jsonc), shared by the
database, its Litestream copy, the books and every temporary file. Uploads may be up to 5 GB (the Worker's limit in
deploy/cloudflare/src/upload.ts), and faststart holds such a file twice (download + remuxed copy), so one big upload,
or faststart and 自动字幕 at the same time, could fill the disk; a full disk also breaks database writes.

Every whole-file download from R2 goes through r2_download() (tests/test_disk.py checks that no other module runs
`rclone copyto r2:… <local>`). It asks R2 for the size first and claims the room before writing a byte. Claims made
by work still running in this process count as used, so two jobs that each fit alone cannot both start when
together they would not. A refused job raises NoRoom with a message the learner can read; nothing is written.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

RESERVE = 1024 ** 3   # left free for the database, its Litestream copy and the books

_lock = threading.Lock()
_claimed = 0


class NoRoom(RuntimeError):
    """The disk cannot hold this file (as many copies as the work needs) and still keep RESERVE free."""


def existing(f: Path) -> Path:
    """The folder itself, or its nearest parent that exists (a folder not made yet is on its parent's disk)."""
    f = Path(f).absolute()
    while not f.exists() and f != f.parent:
        f = f.parent
    return f


def claimed() -> int:
    """Bytes promised to downloads that are running in this process."""
    return _claimed


@contextmanager
def claim(nbytes: int, *folders: Path):
    """Holds nbytes of room on the disks of these folders for as long as the block runs; raises NoRoom first when
    they cannot spare it (counting what other running work has claimed)."""
    global _claimed
    usages = [shutil.disk_usage(existing(f)) for f in folders]
    if nbytes > min(u.total for u in usages) - RESERVE:
        raise NoRoom(f"文件太大（需要 {nbytes >> 20} MB 临时空间），这台机器的磁盘放不下")
    with _lock:
        room = min(u.free for u in usages) - RESERVE - _claimed
        if nbytes > room:
            raise NoRoom(f"磁盘空间不够：需要 {nbytes >> 20} MB，现在最多能用 {max(0, room) >> 20} MB，稍后再试")
        _claimed += nbytes
    try:
        yield
    finally:
        with _lock:
            _claimed -= nbytes


def _rclone(*args: str, timeout: int = 1800) -> bytes:
    return subprocess.run(["rclone", *args], check=True, capture_output=True, timeout=timeout).stdout


def r2_size(remote: str, rclone=None) -> int:
    """Bytes of one R2 object ("r2:<bucket>/<key>"), from `rclone size --json`."""
    return int(json.loads((rclone or _rclone)("size", "--json", remote, timeout=120))["bytes"])


@contextmanager
def r2_download(remote: str, dest: Path, *, copies: int = 1, rclone=None):
    """Copies the R2 object to dest once room for `copies` times its size is claimed on dest's disk, and keeps that
    room claimed while the block runs (the caller's work on the file, e.g. a remuxed copy beside it).
    Yields the file's size."""
    rclone = rclone or _rclone
    size = r2_size(remote, rclone)
    with claim(size * copies, dest.parent):
        rclone("copyto", remote, str(dest))
        yield size
