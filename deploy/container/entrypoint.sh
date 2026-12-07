#!/bin/sh
# serve: restore data from R2, run the app, keep copying changes back, flush everything on SIGTERM.
# seed:  one-off upload of an existing data folder (mounted at /seed) to R2, used once when moving in.
# restore: download the cloud data into the folder mounted at /data (rolling back to the PC).
# upload-media: copy podcast/video files (folder mounted read-only at /media-src) to R2 under media/, following
#   the list mounted at /upload.tsv (<path inside the folder>\t<R2 key>, from scripts/import_podcasts.py).
# Without R2_BUCKET the app simply runs on the local disk (handy for trying the image).
set -eu
DATA="${ENGINE_DATA:-/data}"
mkdir -p "$DATA"
PORT="${PORT:-8000}"
FILES="--include /books/** --include /covers/** --include /artifacts/** --include /growth/**"
# Starting containers download the same folders except artifacts/backups/ (see /etc/rclone-pull.txt).
PULL="--filter-from /etc/rclone-pull.txt"
boot() { echo "[boot] $(date -u +%H:%M:%S) $*"; }

if [ -n "${R2_BUCKET:-}" ]; then
  : "${R2_ACCESS_KEY_ID:?missing}" "${R2_SECRET_ACCESS_KEY:?missing}"
  export S3_ENDPOINT="${S3_ENDPOINT:-https://${R2_ACCOUNT_ID:?missing}.r2.cloudflarestorage.com}"
  export RCLONE_CONFIG_R2_TYPE=s3 RCLONE_CONFIG_R2_PROVIDER="${RCLONE_PROVIDER:-Cloudflare}" \
         RCLONE_CONFIG_R2_ACCESS_KEY_ID="$R2_ACCESS_KEY_ID" RCLONE_CONFIG_R2_SECRET_ACCESS_KEY="$R2_SECRET_ACCESS_KEY" \
         RCLONE_CONFIG_R2_ENDPOINT="$S3_ENDPOINT" RCLONE_CONFIG_R2_REGION=auto RCLONE_CONFIG_R2_NO_CHECK_BUCKET=true
  REMOTE="r2:${R2_BUCKET}/files"
fi

push_files() {  # quiet, cheap when nothing changed (one listing per folder)
  [ -n "${REMOTE:-}" ] && rclone copy "$DATA" "$REMOTE" $FILES --log-level ERROR || true
}

if [ "${1:-serve}" = "restore" ]; then
  [ -n "${REMOTE:-}" ] || { echo "restore needs R2_BUCKET and the R2 keys"; exit 1; }
  litestream restore -config /etc/litestream.yml "$DATA/engine.db"
  rclone copy "$REMOTE" "$DATA" $FILES --log-level ERROR
  echo "restored into the mounted folder"
  exit 0
fi

if [ "${1:-serve}" = "upload-media" ]; then
  [ -n "${REMOTE:-}" ] || { echo "upload-media needs R2_BUCKET and the R2 keys"; exit 1; }
  [ -f /upload.tsv ] || { echo "mount the list from import_podcasts.py --upload-list at /upload.tsv"; exit 1; }
  n=0; failed=0
  # rclone compares size and time, so running it again skips what is already up and resumes the rest.
  while IFS="$(printf '\t')" read -r rel key; do
    [ -n "$rel" ] || continue
    case "$key" in media/*) ;; *) echo "skipping $rel: key must start with media/"; failed=$((failed+1)); continue ;; esac
    n=$((n+1)); echo "[$n] $key"
    rclone copyto "/media-src/$rel" "r2:${R2_BUCKET}/$key" --s3-upload-concurrency 4 --log-level ERROR \
      || { echo "  failed: $rel"; failed=$((failed+1)); }
  done < /upload.tsv
  echo "media upload: $n files listed, $failed failed"
  rclone size "r2:${R2_BUCKET}/media" 2>/dev/null || true
  [ "$failed" -eq 0 ]
  exit $?
fi

if [ "${1:-serve}" = "seed" ]; then
  [ -n "${REMOTE:-}" ] || { echo "seed needs R2_BUCKET and the R2 keys"; exit 1; }
  [ -f /seed/engine.db ] || { echo "mount your data folder at /seed (it must contain engine.db)"; exit 1; }
  if [ -n "$(rclone lsf "r2:${R2_BUCKET}/engine.db" --max-depth 3 2>/dev/null | head -1)" ]; then
    echo "R2 already holds a database; refusing to overwrite it. Empty the bucket first if you really mean to."
    exit 1
  fi
  # SQLite's backup API gives a consistent copy even if the app on the PC is still running.
  python -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close()" \
    /seed/engine.db "$DATA/engine.db"
  for d in books covers artifacts growth; do [ -d "/seed/$d" ] && cp -r "/seed/$d" "$DATA/"; done
  # The app stores absolute source paths; point the PC's paths at the cloud copy.
  python - "$DATA" <<'PY'
import sqlite3, sys
from pathlib import PureWindowsPath, PurePosixPath
data = sys.argv[1]
con = sqlite3.connect(f"{data}/engine.db")
for bid, src in con.execute("SELECT id, source_path FROM books").fetchall():
    if src:
        name = (PureWindowsPath(src) if "\\" in src else PurePosixPath(src)).name
        con.execute("UPDATE books SET source_path=? WHERE id=?", (f"{data}/books/{name}", bid))
con.commit()
print("books:", con.execute("SELECT count(*) FROM books").fetchone()[0],
      "concepts:", con.execute("SELECT count(*) FROM concepts").fetchone()[0])
PY
  push_files
  # A fresh replica starts without a fast copy (fastdb.py); a marker left from an emptied bucket must not count.
  rclone deletefile "r2:${R2_BUCKET}/fast/marker.json" --log-level ERROR 2>/dev/null || true
  # Replicate until a full snapshot of this database sits in R2 (a big database takes minutes, not seconds).
  litestream replicate -config /etc/litestream.yml -exec "sh -c 'until [ -n \"\$(litestream ltx -level 9 -config /etc/litestream.yml $DATA/engine.db 2>/dev/null | sed 1d)\" ]; do sleep 3; done; sleep 5'"
  # Prove it: restore from R2 into a scratch file and compare the counts with the local copy.
  rm -f /tmp/verify.db
  litestream restore -config /etc/litestream.yml -o /tmp/verify.db "$DATA/engine.db"
  python - "$DATA/engine.db" /tmp/verify.db <<'PY'
import sqlite3, sys
def counts(path):
    con = sqlite3.connect(path)
    return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("books", "chapters", "concepts", "chunks")}
local, cloud = counts(sys.argv[1]), counts(sys.argv[2])
print("local:", local)
print("in R2:", cloud)
sys.exit(0 if local == cloud else "R2 copy does not match the local data")
PY
  echo "seed done"
  exit 0
fi

if [ -n "${REMOTE:-}" ]; then
  boot "start"
  # Fast path: the compressed copy the last clean shutdown left, used only if nothing was replicated after it
  # (fastdb.py checks the marker, the replica's newest TXID and the sha256). Otherwise Litestream rebuilds the
  # database from its files in R2, which takes minutes for a large database.
  if [ ! -f "$DATA/engine.db" ] && python /usr/local/bin/fastdb.py load "$DATA/engine.db"; then
    boot "database from the fast copy"
  else
    litestream restore -config /etc/litestream.yml -if-db-not-exists -if-replica-exists "$DATA/engine.db"
    boot "database from litestream restore"
  fi
  rclone copy "$REMOTE" "$DATA" $PULL --log-level ERROR
  boot "files restored"
  # A new version that migrates the database first keeps a full copy of it in R2 (backups/), because the
  # app's own pre-migration backup lands on this disk, which is wiped on sleep. No copy, no start: the data in
  # R2 stays as it was and the previous version can be deployed again.
  SNAP=$(python - "$DATA/engine.db" /tmp/pre-migration.db <<'PY'
import os, sqlite3, sys
from datetime import datetime, timezone
from lengine.db import SCHEMA_VERSION
src, dest = sys.argv[1:3]
if os.path.exists(src):
    con = sqlite3.connect(src)
    version = con.execute("PRAGMA user_version").fetchone()[0]
    has_data = con.execute("SELECT count(*) FROM sqlite_master WHERE name='books'").fetchone()[0]
    if has_data and version < SCHEMA_VERSION:
        with sqlite3.connect(dest) as out:
            con.backup(out)
        print(f"engine-v{version}-to-v{SCHEMA_VERSION}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.db")
PY
  )
  if [ -n "$SNAP" ]; then
    rclone copyto /tmp/pre-migration.db "r2:${R2_BUCKET}/backups/$SNAP" --log-level ERROR \
      || { echo "pre-migration backup to R2 failed; not starting"; exit 1; }
    rm -f /tmp/pre-migration.db
    echo "pre-migration backup: backups/$SNAP"
  fi
  boot "starting litestream and the app"
  litestream replicate -config /etc/litestream.yml \
    -exec "uvicorn lengine.api:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips=*" &
else
  uvicorn lengine.api:app --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips='*' &
fi
APP=$!

( stamp="$DATA/.pushed"; touch "$stamp"
  while sleep 60; do
    if [ -n "$(find "$DATA/books" "$DATA/covers" "$DATA/artifacts" "$DATA/growth" -newer "$stamp" -type f 2>/dev/null | head -1)" ]; then
      touch "$stamp.new"; push_files && mv "$stamp.new" "$stamp"
    fi
  done ) &
SYNC=$!

stop() {
  # A second TERM while this runs would re-enter stop() and signal Litestream again, which aborts its final sync
  # ("shutdown sync interrupted", seen 2026-12-07 15:59Z): the last seconds of changes and the fast copy are lost.
  # A flag, not trap '': an ignored signal would be inherited by the processes started below.
  [ -n "${STOPPING:-}" ] && return
  STOPPING=1
  kill "$SYNC" 2>/dev/null || true
  kill -TERM "$APP" 2>/dev/null || true   # litestream stops uvicorn, then flushes the last WAL pages to R2
  rc=0; wait "$APP" 2>/dev/null || rc=$?
  # A second TERM cuts this wait short (status > 128) while Litestream is still syncing: keep waiting for it.
  while [ "$rc" -gt 128 ] && kill -0 "$APP" 2>/dev/null; do rc=0; wait "$APP" 2>/dev/null || rc=$?; done
  push_files   # the book files first: the fast copy below is optional, they are not
  # Only after a clean Litestream exit is every change in R2, so only then may the next start use a fast copy.
  if [ -n "${REMOTE:-}" ]; then
    if [ "$rc" -eq 0 ]; then
      python /usr/local/bin/fastdb.py save "$DATA/engine.db" || true
    else
      echo "[boot] litestream exited with $rc; no fast copy, the next start uses litestream restore"
    fi
  fi
  exit 0
}
trap stop TERM INT
wait "$APP"
kill "$SYNC" 2>/dev/null || true
push_files
