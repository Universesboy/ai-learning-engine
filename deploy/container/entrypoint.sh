#!/bin/sh
# serve: restore data from R2, run the app, keep copying changes back, flush everything on SIGTERM.
# seed:  one-off upload of an existing data folder (mounted at /seed) to R2, used once when moving in.
# restore: download the cloud data into the folder mounted at /data (rolling back to the PC).
# Without R2_BUCKET the app simply runs on the local disk (handy for trying the image).
set -eu
DATA="${ENGINE_DATA:-/data}"
mkdir -p "$DATA"
PORT="${PORT:-8000}"
FILES="--include /books/** --include /covers/** --include /artifacts/**"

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
  for d in books covers artifacts; do [ -d "/seed/$d" ] && cp -r "/seed/$d" "$DATA/"; done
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
  litestream replicate -config /etc/litestream.yml -exec "sleep 15"
  echo "seed done"
  exit 0
fi

if [ -n "${REMOTE:-}" ]; then
  litestream restore -config /etc/litestream.yml -if-db-not-exists -if-replica-exists "$DATA/engine.db"
  rclone copy "$REMOTE" "$DATA" $FILES --log-level ERROR
  litestream replicate -config /etc/litestream.yml \
    -exec "uvicorn lengine.api:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips=*" &
else
  uvicorn lengine.api:app --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips='*' &
fi
APP=$!

( stamp="$DATA/.pushed"; touch "$stamp"
  while sleep 60; do
    if [ -n "$(find "$DATA/books" "$DATA/covers" "$DATA/artifacts" -newer "$stamp" -type f 2>/dev/null | head -1)" ]; then
      touch "$stamp.new"; push_files && mv "$stamp.new" "$stamp"
    fi
  done ) &
SYNC=$!

stop() {
  kill "$SYNC" 2>/dev/null || true
  kill -TERM "$APP" 2>/dev/null || true   # litestream stops uvicorn, then flushes the last WAL pages to R2
  wait "$APP" 2>/dev/null || true
  push_files
  exit 0
}
trap stop TERM INT
wait "$APP"
kill "$SYNC" 2>/dev/null || true
push_files
