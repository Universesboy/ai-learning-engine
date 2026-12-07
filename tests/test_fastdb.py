"""The container's fast start (deploy/container/fastdb.py).

rclone is replaced by a small script that maps r2:<bucket>/... onto a local folder, and litestream by a fake that
reports a TXID from a file. When REAL_LITESTREAM names a real litestream 0.5 binary, the last test also runs the
whole cycle (replicate, save, start from the copy, replicate, restore) against a local file replica.
"""
import importlib.util
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "container" / "fastdb.py"

FAKE_RCLONE = r"""#!/usr/bin/env python3
import os, shutil, sys
from pathlib import Path
root = Path(os.environ["FAKE_R2"])
def local(arg):
    return root / arg.split(":", 1)[1] if arg.startswith("r2:") else Path(arg)
cmd, args = sys.argv[1], [a for a in sys.argv[2:] if not a.startswith("--") and a not in ("ERROR", "8")]
if os.environ.get("FAKE_RCLONE_FAIL") == cmd:
    sys.exit(1)
if cmd == "copyto":
    dst = local(args[1]); dst.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(local(args[0]), dst)
elif cmd == "cat":
    p = local(args[0])
    if not p.exists(): sys.exit(3)
    sys.stdout.write(p.read_text())
elif cmd == "rcat":
    p = local(args[0]); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(sys.stdin.read())
elif cmd == "deletefile":
    p = local(args[0])
    if not p.exists(): sys.exit(4)
    p.unlink()
else:
    sys.exit(2)
"""

FAKE_LITESTREAM = r"""#!/usr/bin/env python3
import json, os, sys
txid = open(os.environ["FAKE_TXID"]).read().strip()
if sys.argv[1] != "ltx" or txid == "fail": sys.exit(1)
print(json.dumps([] if txid == "none" else [{"level": 0, "min_txid": "0000000000000001", "max_txid": txid}]))
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _exe(bin_dir / "rclone", FAKE_RCLONE)
    _exe(bin_dir / "litestream", FAKE_LITESTREAM)
    (tmp_path / "r2").mkdir()
    (tmp_path / "txid").write_text("00000000000000a7")
    config = tmp_path / "litestream.yml"
    config.write_text(f"dbs:\n  - path: ${{DBPATH}}\n    replica:\n      type: file\n"
                      f"      path: {tmp_path / 'replica'}\n      sync-interval: 1s\n")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_R2", str(tmp_path / "r2"))
    monkeypatch.setenv("FAKE_TXID", str(tmp_path / "txid"))
    monkeypatch.setenv("R2_BUCKET", "bucket")
    monkeypatch.setenv("LITESTREAM_CONFIG", str(config))
    monkeypatch.setenv("DBPATH", str(tmp_path / "live" / "engine.db"))
    return tmp_path


def fastdb(*args: str) -> int:
    return subprocess.run([sys.executable, str(SCRIPT), *args], env=os.environ.copy()).returncode


def make_db(path: Path, rows: int = 300) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS t(id INTEGER PRIMARY KEY, body TEXT)")
    con.executemany("INSERT INTO t(body) VALUES (?)", [(f"第{i}行" * 40,) for i in range(rows)])
    con.commit()
    keep = sqlite3.connect(path)   # a second connection keeps the WAL from being folded on close
    con.close()
    return keep


def count(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT count(*) FROM t").fetchone()[0]
    finally:
        con.close()


def marker(env) -> Path:
    return env / "r2" / "bucket" / "fast" / "marker.json"


def test_save_then_load_gives_the_same_database(env):
    live = env / "live" / "engine.db"
    keep = make_db(live)
    keep.close()
    assert fastdb("save", str(live)) == 0
    saved = json.loads(marker(env).read_text())
    assert saved["txid"] == "00000000000000a7"
    assert not Path(f"{live}-wal").exists() or Path(f"{live}-wal").stat().st_size == 0

    fresh = env / "fresh" / "engine.db"
    fresh.parent.mkdir()
    assert fastdb("load", str(fresh)) == 0
    assert fresh.read_bytes() == live.read_bytes()
    assert count(fresh) == 300
    assert not marker(env).exists(), "a fast copy is used once"
    assert not Path(f"{fresh}.fast-part").exists()


def test_load_refuses_a_copy_the_replica_has_moved_past(env):
    live = env / "live" / "engine.db"
    make_db(live).close()
    assert fastdb("save", str(live)) == 0
    (env / "txid").write_text("00000000000000a8")   # something was replicated after the copy
    fresh = env / "fresh.db"
    assert fastdb("load", str(fresh)) == 1
    assert not fresh.exists()


@pytest.mark.parametrize("txid", ["fail", "none"])
def test_load_refuses_when_the_replica_cannot_be_read(env, txid):
    live = env / "live" / "engine.db"
    make_db(live).close()
    assert fastdb("save", str(live)) == 0
    (env / "txid").write_text(txid)
    assert fastdb("load", str(env / "fresh.db")) == 1
    assert not (env / "fresh.db").exists()


def test_load_refuses_a_damaged_copy(env):
    live = env / "live" / "engine.db"
    make_db(live).close()
    assert fastdb("save", str(live)) == 0
    m = json.loads(marker(env).read_text())
    m["sha256"] = "0" * 64
    marker(env).write_text(json.dumps(m))
    fresh = env / "fresh.db"
    assert fastdb("load", str(fresh)) == 1
    assert not fresh.exists() and not Path(f"{fresh}.fast-part").exists()


def test_load_refuses_a_truncated_download(env):
    live = env / "live" / "engine.db"
    make_db(live).close()
    assert fastdb("save", str(live)) == 0
    gz = env / "r2" / "bucket" / "fast" / "engine.db.gz"
    gz.write_bytes(gz.read_bytes()[:100])
    assert fastdb("load", str(env / "fresh.db")) == 1
    assert not (env / "fresh.db").exists()


def test_load_without_marker_or_with_a_database_does_nothing(env):
    fresh = env / "fresh.db"
    assert fastdb("load", str(fresh)) == 1          # nothing saved yet
    live = env / "live" / "engine.db"
    make_db(live).close()
    assert fastdb("save", str(live)) == 0
    before = live.read_bytes()
    assert fastdb("load", str(live)) == 1           # never overwrites a database that is there
    assert live.read_bytes() == before
    assert marker(env).exists()


def test_save_writes_no_marker_when_it_cannot_finish(env, monkeypatch):
    live = env / "live" / "engine.db"
    make_db(live).close()
    assert fastdb("save", str(live)) == 0
    (env / "txid").write_text("fail")
    assert fastdb("save", str(live)) == 1
    assert not marker(env).exists(), "the old marker goes first, so a failed save leaves none"
    (env / "txid").write_text("00000000000000a7")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    assert fastdb("save", str(live)) == 1
    assert not marker(env).exists()


def test_save_refuses_while_a_reader_holds_old_pages(env):
    live = env / "live" / "engine.db"
    keep = make_db(live)
    reader = sqlite3.connect(live)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM t").fetchone()   # a read snapshot older than the next write
    keep.execute("INSERT INTO t(body) VALUES ('later')")
    keep.commit()
    try:
        assert fastdb("save", str(live)) == 1
        assert not marker(env).exists()
    finally:
        reader.rollback()
        reader.close()
        keep.close()


@pytest.mark.skipif(not os.environ.get("REAL_LITESTREAM"), reason="set REAL_LITESTREAM to a litestream 0.5 binary")
def test_full_cycle_with_real_litestream(env, monkeypatch):
    real_bin = env / "real-bin"
    real_bin.mkdir()
    (real_bin / "litestream").symlink_to(os.environ["REAL_LITESTREAM"])
    monkeypatch.setenv("PATH", f"{real_bin}{os.pathsep}{os.environ['PATH']}")
    def replicate(db: Path, rows: int) -> None:
        os.environ["DBPATH"] = str(db)
        make_db(db, 0).close()          # Litestream watches a database that exists when it starts
        writer = f"{sys.executable} -c \"import sys, time; sys.path.insert(0, '{ROOT}'); " \
                 f"from tests.test_fastdb import make_db; from pathlib import Path; " \
                 f"make_db(Path('{db}'), {rows}).close(); time.sleep(2)\""
        subprocess.run(["litestream", "replicate", "-config", os.environ["LITESTREAM_CONFIG"], "-exec", writer],
                       check=True, capture_output=True)

    first = env / "boot1" / "engine.db"
    replicate(first, 2000)
    os.environ["DBPATH"] = str(first)
    assert fastdb("save", str(first)) == 0

    restored = env / "restored1.db"
    subprocess.run(["litestream", "restore", "-config", os.environ["LITESTREAM_CONFIG"], "-o", str(restored),
                    str(first)], check=True, capture_output=True)
    assert restored.read_bytes() == first.read_bytes(), "the fast copy is exactly what litestream restore gives"

    second = env / "boot2" / "engine.db"       # in the container both starts use /data/engine.db
    second.parent.mkdir()
    os.environ["DBPATH"] = str(second)
    assert fastdb("load", str(second)) == 0
    replicate(second, 500)                       # the next session starts from the copy and writes more
    assert fastdb("save", str(second)) == 0
    third = env / "boot3" / "engine.db"
    third.parent.mkdir()
    os.environ["DBPATH"] = str(third)
    assert fastdb("load", str(third)) == 0
    assert count(third) == 2500
    os.environ["DBPATH"] = str(second)

    final = env / "restored2.db"
    subprocess.run(["litestream", "restore", "-config", os.environ["LITESTREAM_CONFIG"], "-o", str(final),
                    str(second)], check=True, capture_output=True)
    con = sqlite3.connect(final)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()
    assert count(final) == 2500
