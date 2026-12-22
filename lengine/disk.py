"""Room on the container's disk for whole media files fetched from R2.

The container has 8 GB in all (instance_type standard-1 in deploy/cloudflare/wrangler.jsonc), shared by the
database, its Litestream copy, the books and every temporary file. Uploads may be up to 5 GB (the Worker's limit in
deploy/cloudflare/src/upload.ts), and faststart holds such a file twice (download + remuxed copy), so one big upload,
or faststart and 自动字幕 at the same time, could fill the disk; a full disk also breaks database writes.

Every whole-file download from R2 goes through r2_download() (tests/test_disk.py checks that no other module runs
`rclone copyto r2:… <local>`). It asks R2 for the size first and claims the room before writing a byte. Claims made
by work still running in this process count as used, so two jobs that each fit alone cannot both start when
together they would not. Only the part of a claim not written yet counts: what a job has already written to its own
folder is gone from the disk's free space, and counting it in the claim too would refuse work that fits.
A refused job raises NoRoom with a message the learner can read; nothing is written.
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
_claims: list["_Claim"] = []


class _Claim:
    """nbytes promised to a job that writes into `folder`, a folder only this job writes to (its own temp folder):
    bytes it has written there since the claim was made are already out of the disk's free space, so they no longer
    count. Another writer in the same folder would shrink this claim, so the folder must be private to the job."""

    def __init__(self, nbytes: int, folder: Path):
        self.nbytes, self.folder = nbytes, folder
        self.start = _size(folder)

    def outstanding(self) -> int:
        return max(0, self.nbytes - max(0, _size(self.folder) - self.start))


def _size(folder: Path) -> int:
    """Bytes in the files under folder (0 when it does not exist yet)."""
    total = 0
    try:
        for p in Path(folder).rglob("*"):
            try:
                if p.is_file():
                    st = p.stat()
                    # blocks the file holds on the disk, what disk_usage counts: rclone preallocates the whole
                    # destination (fallocate) before the data arrives, so st_size would lag behind `free`
                    total += max(st.st_size, getattr(st, "st_blocks", 0) * 512)
            except OSError:
                pass   # removed meanwhile
    except OSError:
        pass
    return total


class NoRoom(RuntimeError):
    """The disk cannot hold this file (as many copies as the work needs) and still keep RESERVE free."""


def existing(f: Path) -> Path:
    """The folder itself, or its nearest parent that exists (a folder not made yet is on its parent's disk)."""
    f = Path(f).absolute()
    while not f.exists() and f != f.parent:
        f = f.parent
    return f


def claimed() -> int:
    """Bytes promised to downloads running in this process and not written yet."""
    with _lock:
        return sum(c.outstanding() for c in _claims)


@contextmanager
def claim(nbytes: int, folder: Path, *others: Path):
    """Holds nbytes of room for work that writes into `folder` (private to it, see _Claim) for as long as the block
    runs; raises NoRoom first
    when the disks of folder and `others` cannot spare it (counting what other running work has yet to write)."""
    usages = [shutil.disk_usage(existing(f)) for f in (folder, *others)]
    if nbytes > min(u.total for u in usages) - RESERVE:
        raise NoRoom(f"文件太大（需要 {nbytes >> 20} MB 临时空间），这台机器的磁盘放不下")
    with _lock:
        # outstanding first, free second: bytes written in between then count twice (refuses a little early)
        # instead of not at all
        pending = sum(c.outstanding() for c in _claims)
        usages = [shutil.disk_usage(existing(f)) for f in (folder, *others)]
        room = min(u.free for u in usages) - RESERVE - pending
        if nbytes > room:
            raise NoRoom(f"磁盘空间不够：需要 {nbytes >> 20} MB，现在最多能用 {max(0, room) >> 20} MB，稍后再试")
        mine = _Claim(nbytes, folder)
        _claims.append(mine)
    try:
        yield
    finally:
        with _lock:
            _claims.remove(mine)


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
