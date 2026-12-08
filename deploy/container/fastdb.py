"""Fast start for the cloud container: a compressed copy of engine.db saved on a clean shutdown.

Why: the container's disk is wiped when it sleeps. Litestream 0.5 has no local state after that, so every start
uploads the whole database as a new level-0 file, and a later `litestream restore` has to download that chain of
whole-database files one after another (about 1.9 GB for a 523 MB database on 2026-12-07, several minutes).

save DB   After Litestream has exited cleanly (every change is in R2), fold the WAL into the database file, gzip it to
          R2 as fast/engine.db.gz and then write fast/marker.json: the file's sha256 and the newest TXID in the replica.
load DB   Use that copy only when the marker is there, the replica's newest TXID is still the marker's (nothing was
          replicated since), and the download has the marker's sha256. Anything else exits non-zero and the caller
          falls back to `litestream restore`, which is slow but always right.

The checkpointed file is byte-for-byte what `litestream restore` produces at that TXID (checked with Litestream
0.5.18), so Litestream continues from it exactly as it does after a restore. A copy older than the replica would
silently drop the newer changes, which is why the TXID has to match.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

LITESTREAM_CONFIG = os.environ.get("LITESTREAM_CONFIG", "/etc/litestream.yml")
CHUNK = 4 << 20


def remote(name: str) -> str:
    return f"r2:{os.environ['R2_BUCKET']}/fast/{name}"


def log(msg: str) -> None:
    print(f"[fastdb] {time.strftime('%H:%M:%S', time.gmtime())} {msg}", flush=True)


def run(*args: str, check: bool = True, capture: bool = False, timeout: int = 30) -> subprocess.CompletedProcess:
    """Small calls get 30 s: a stalled R2 must not hold a start for long before the fallback."""
    return subprocess.run(args, check=check, text=True, capture_output=capture, timeout=timeout)


def replica_txid(db: Path) -> int | None:
    """The newest TXID across every level of the replica, or None when it cannot be listed."""
    try:
        out = run("litestream", "ltx", "-config", LITESTREAM_CONFIG, "-level", "all", "-json", str(db),
                  capture=True, timeout=60).stdout
        files = json.loads(out or "[]")
    except (subprocess.SubprocessError, ValueError) as e:
        log(f"cannot list the replica: {e}")
        return None
    if not files:
        return None
    return max(int(f["max_txid"], 16) for f in files)


def drop_marker() -> None:
    try:   # a missing marker is normal; any other failure is logged, since a stale marker must not survive
        r = run("rclone", "deletefile", remote("marker.json"), "--log-level", "ERROR", check=False, capture=True)
        if r.returncode != 0 and "not found" not in (r.stderr or "").lower():
            log(f"could not delete the marker: {(r.stderr or '').strip()[-300:]}")
    except subprocess.SubprocessError as e:
        log(f"could not delete the marker: {e}")


def fold_wal(db: Path) -> bool:
    """Checkpoint the WAL into the database file; the last connection to close removes the WAL."""
    con = sqlite3.connect(str(db))
    try:
        busy, _, _ = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        con.close()
    wal = Path(f"{db}-wal")
    return busy == 0 and (not wal.exists() or wal.stat().st_size == 0)


def save(db: Path) -> int:
    if not db.exists():
        log("no database, nothing to save")
        return 1
    drop_marker()
    if not fold_wal(db):
        log("WAL could not be folded into the database; not saving")
        return 1
    txid = replica_txid(db)
    if txid is None:
        log("replica TXID unknown; not saving")
        return 1
    log(f"WAL folded, replica txid {txid:016x}")
    tmp = Path("/tmp/fast-engine.db.gz")
    digest, size = hashlib.sha256(), 0
    with db.open("rb") as src, gzip.open(tmp, "wb", compresslevel=1) as out:
        while chunk := src.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
            out.write(chunk)
    log(f"compressed to {tmp.stat().st_size} bytes")
    try:
        run("rclone", "copyto", str(tmp), remote("engine.db.gz"), "--log-level", "ERROR", timeout=600)
        marker = {"sha256": digest.hexdigest(), "size": size, "txid": f"{txid:016x}",
                  "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        subprocess.run(["rclone", "rcat", remote("marker.json"), "--log-level", "ERROR"],
                       input=json.dumps(marker), text=True, check=True, timeout=30)
    except subprocess.SubprocessError as e:
        log(f"upload failed: {e}")
        return 1
    finally:
        tmp.unlink(missing_ok=True)
    log(f"saved {size} bytes as fast/engine.db.gz, txid {txid:016x}")
    return 0


def load(db: Path) -> int:
    if db.exists():
        log("database already present")
        return 1
    try:
        marker = json.loads(run("rclone", "cat", remote("marker.json"), "--log-level", "ERROR",
                                capture=True).stdout)
        want_sha, want_size, want_txid = marker["sha256"], int(marker["size"]), int(marker["txid"], 16)
    except (subprocess.SubprocessError, ValueError, KeyError, TypeError):
        log("no usable marker; using litestream restore")
        return 1
    txid = replica_txid(db)
    if txid != want_txid:
        log(f"replica moved on (marker {want_txid:016x}, replica {txid if txid is None else f'{txid:016x}'}); "
            "using litestream restore")
        return 1
    log(f"marker and replica checked (txid {want_txid:016x})")
    gz, part = Path("/tmp/fast-engine.db.gz"), Path(f"{db}.fast-part")
    try:
        # At least 120 s, and 2 MB/s of the uncompressed size: past that, litestream restore is the better bet.
        run("rclone", "copyto", remote("engine.db.gz"), str(gz), "--multi-thread-streams", "8",
            "--log-level", "ERROR", timeout=max(120, want_size // (2 << 20)))
        log(f"downloaded {gz.stat().st_size} bytes")
        digest, size = hashlib.sha256(), 0
        with gzip.open(gz, "rb") as src, part.open("wb") as out:
            while chunk := src.read(CHUNK):
                digest.update(chunk)
                size += len(chunk)
                out.write(chunk)
    except (subprocess.SubprocessError, OSError, EOFError) as e:
        log(f"download failed: {e}; using litestream restore")
        part.unlink(missing_ok=True)
        return 1
    finally:
        gz.unlink(missing_ok=True)
    if size != want_size or digest.hexdigest() != want_sha:
        log("copy does not match its marker; using litestream restore")
        part.unlink(missing_ok=True)
        return 1
    # One use only. If this start dies early, the TXID check above still refuses the copy once Litestream has
    # replicated anything, so a failed delete is not fatal.
    drop_marker()
    os.replace(part, db)
    log(f"restored {size} bytes from the fast copy, txid {want_txid:016x}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("save", "load"):
        print("usage: fastdb.py save|load DB", file=sys.stderr)
        return 2
    if shutil.which("rclone") is None or shutil.which("litestream") is None or not os.environ.get("R2_BUCKET"):
        log("rclone, litestream or R2_BUCKET missing")
        return 1
    db = Path(argv[2])
    try:
        return save(db) if argv[1] == "save" else load(db)
    except Exception as e:  # never block the start or the shutdown on this shortcut
        log(f"unexpected error: {e!r}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
