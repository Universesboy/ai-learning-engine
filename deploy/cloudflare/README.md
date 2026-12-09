# Running the learning engine on Cloudflare

The app runs in a Cloudflare Container behind https://learn.colinbadminton.com, so it works when the PC is off.

```
phone ──► Cloudflare Access (email code, 1-month session) ──► Worker (checks the Access token)
                                                              └─► one container: FastAPI app (Dockerfile)
                                                                    ├─ engine.db ⇄ R2 via Litestream (every 5 s)
                                                                    └─ books/, covers/, artifacts/, growth/ ⇄ R2 via rclone
                                                              └─► /media/* (podcast/video files): read from R2 media/ by the
                                                                  Worker itself, with Range; the container is not involved
```

- The container's disk is wiped whenever it sleeps. On start it restores `engine.db` and the book files from R2,
  and on SIGTERM it flushes both before exiting.
- Fast start (`deploy/container/fastdb.py`): after Litestream has shut down cleanly, the container also saves a
  gzip copy of the database to `fast/engine.db.gz` with `fast/marker.json` (sha256 and the replica's newest TXID).
  The next start uses that copy, and deletes the marker, only if the replica has not moved since; otherwise it falls
  back to `litestream restore`. Litestream 0.5 uploads the whole database on every start (its local state is wiped
  with the disk), so a restore downloads a chain of whole-database files and took ~4 minutes at 523 MB
  (2026-12-07); the copy is one download. A crash, a failed save or an interrupted shutdown simply means the next
  start is the slow one. Every start step is logged with a `[boot]` timestamp (dashboard → Containers → Logs).
- A start does not download `files/artifacts/backups/` (whole-database copies made before merges, see
  `deploy/container/rclone-pull.txt`); they stay in R2. `restore` to the PC still brings them down.
- While the container is still starting, the Worker answers pages with a "正在唤醒" page that reloads itself every
  5 seconds, and other requests with 503 + `Retry-After`, instead of the platform's 500.
- It sleeps after 10 minutes without requests (sleeping is free), except while a book is being processed:
  the Worker asks `/api/busy` first.
- Only one instance ever runs, because two processes writing one SQLite file would corrupt it.
- workers.dev and preview URLs are off, so the only way in is the Access-protected hostname. The Worker also
  verifies the Access token itself.
- The app icons and the manifest are public: iPhone Safari fetches `apple-touch-icon` without the Access
  cookie, so without this "添加到主屏幕" shows a grey letter instead of the logo. A second Access application,
  *Learning Engine public icons* (paths `/icons/*` and `/manifest.webmanifest`, policy Bypass / Everyone), lets
  those requests through Access, and the Worker serves its own bundled copies of exactly those files
  (`src/public.ts`) before the token check. Nothing else is public. After changing an icon, redeploy the Worker.

## Cost

- Workers Paid, $5/month (already on the account). It includes 25 GiB-hours of memory, 375 vCPU-minutes and
  200 GB-hours of disk each month.
- `standard-1` (4 GiB, measured peak 2.1 GB): about $0.04 per hour awake beyond the included amount, so roughly
  $1/month at one hour a day. Nothing while asleep.
- R2: the database is a few MB and the books are tens of MB, well inside the 10 GB free tier. The podcast audio
  adds about 7 GB (122 episodes), which still fits; beyond 10 GB storage is $0.015 per GB-month. Reads are
  Class B operations (10 million a month free; one seek is one read) and R2 has no egress fees.
- Claude API usage is unchanged.

## First deployment (on the PC, in this folder)

Needs Docker Desktop running and Node.js.

1. `npm install`, then `npx wrangler login` (a browser window asks to allow access).
2. `npx wrangler r2 bucket create learning-engine-data`
3. In the dashboard: R2 → Manage API tokens → Create API token, permission **Object Read & Write**, limited to the
   bucket `learning-engine-data`. Keep the Access Key ID and Secret Access Key for the next steps.
4. Secrets, one at a time (each command asks for the value):
   ```
   npx wrangler secret put CLAUDE_API_KEY
   npx wrangler secret put R2_ACCESS_KEY_ID
   npx wrangler secret put R2_SECRET_ACCESS_KEY
   npx wrangler secret put ACCESS_AUD
   ```
   `ACCESS_AUD` is the "Application Audience (AUD) Tag" of the Access application *Learning Engine*
   (Zero Trust → Access controls → Applications → Learning Engine → Overview).
5. Move the existing data up (once). Copy `seed.env.example` to `seed.env` and fill in the two R2 keys, then from
   the repository root:
   ```
   docker build -t learning-engine .
   docker run --rm --env-file deploy\cloudflare\seed.env -v "%cd%\data:/seed" learning-engine seed
   ```
   It prints the number of books and concepts it uploaded, and refuses to run if R2 already holds a database.
6. `npx wrangler deploy` (the first upload of the ~3 GB image takes a while).
7. Open https://learn.colinbadminton.com in Safari on the phone, sign in with the email code, then
   Share → Add to Home Screen.

After moving, use the cloud copy only. The PC copy no longer receives changes; keep it as a backup.

## Later deployments

Automatic: merging into `main` (or adding `colin-ok` to a PR) runs the **Deploy** workflow. `npx wrangler deploy`
on the PC after pulling still works and does the same thing.

### Automatic deployment

`.github/workflows/deploy.yml`: tests and type check → compare `main` with the last deploy that succeeded → deploy →
comment on the PR with the result (`deploy-notify.yml`).

- Only the Worker or documents changed: `wrangler deploy --containers-rollout=none`. The container is not rebuilt
  or restarted.
- `lengine/`, `requirements.txt`, `Dockerfile` or `deploy/container/` changed: the image is built on the GitHub
  runner and rolled out. The running container gets SIGTERM, flushes the database and files to R2 and restarts;
  a book being processed at that moment is interrupted.
- A database migration needs nothing extra: before migrating, the container stores a full copy of the database
  in R2 under `backups/` and does not start without it (`deploy/container/entrypoint.sh`).
- The very first run has nothing to compare with, so it builds the image.

One-time setup (repository Settings → Secrets and variables → Actions): `CLOUDFLARE_API_TOKEN` and
`CLOUDFLARE_ACCOUNT_ID`. The token needs to deploy Workers and push the container image; if the first run fails
with a permission error, the log names the missing permission.

## Podcasts and videos

The audio is never public: there is no public bucket URL, and `/media/*` is answered by the Worker only after the
Access check. The container never downloads audio, so a sleeping container does not have to wake for playback.

1. Upload the audio to R2 (once; re-running skips files already there). On the PC, from the repository root:
   ```
   python scripts/import_podcasts.py --root "C:\Users\Colin\Desktop\鲁学\patreon_media" --upload-list media-upload.tsv
   docker build -t learning-engine .
   docker run --rm --env-file deploy\cloudflare\seed.env -v "C:\Users\Colin\Desktop\鲁学\patreon_media:/media-src:ro" -v "%cd%\media-upload.tsv:/upload.tsv:ro" learning-engine upload-media
   ```
   The source folder is mounted read-only. The audio goes to `media/luxue/<post_id>.m4a`.
2. `npx wrangler deploy` (adds the R2 binding `MEDIA` and the `/media/*` handler; it also runs the database
   migration the first time the new app starts, see below).
3. Build the episode list and upload it on the 播客 page (右上角「导入」):
   ```
   python scripts/import_podcasts.py --root "C:\Users\Colin\Desktop\鲁学\patreon_media" --bundle luxue-podcasts.zip
   ```
   Re-uploading the same bundle skips every episode; a newer bundle adds new episodes and subtitles.

### From the browser (no PC needed)

- 播客 / 视频 → 「＋ 添加」: choose audio or video files (several at once; a .vtt/.srt with the same name is
  attached). The Worker writes them to R2 under `media/upload/` in 20 MB parts (`src/upload.ts`); an upload cut off
  by a lock screen or network change continues from the last part when the same file is chosen again.
- 视频 → 「＋ 添加」: paste a YouTube or Bilibili link; it plays in the site's own embedded player.
- An episode without subtitles has 「AI 生成字幕」, which shows the estimate first (Workers AI Whisper, $0.000513 per
  audio minute, about $0.03 an hour). The container cuts the audio with ffmpeg and posts the pieces to
  `http://ai.engine/transcribe`; the Worker intercepts that host and runs Workers AI with its `AI` binding
  (no extra key). Voice notes (「说一段」) go to `/api/voice/transcribe` the same way, and the recording is kept in R2
  under `media/voice/`.

The `AI` binding in `wrangler.jsonc` needs nothing beyond Workers Paid. Usage appears in the app's cost report
(purpose `transcribe`) and in the dashboard under Workers AI.

The first start of the new version migrates the database (adds columns and tables only). Its automatic backup
is written to the container's disk, which is wiped on sleep, so take a copy first with the restore command below.

## Rolling back to the PC

Bring the cloud data down into a new folder, then point the PC at it:
```
docker run --rm --env-file deploy\cloudflare\seed.env -v "%cd%\data-cloud:/data" learning-engine restore
```
Rename `data-cloud` to `data` (keep the old one aside) and run `start_windows.bat` as before.


## Notion → 文章 sync (optional)

New pages of a Notion database appear under 文章 by themselves (`lengine/notion_sync.py`): the sync runs when the
article list is opened and the last one is more than 6 hours old, and 立即同步 on that page runs it at once. It only
adds pages and fills empty properties; it never replaces text, reading status, highlights or notes.

One-time setup:
1. https://www.notion.so/profile/integrations → New integration → type *Internal*, capability *Read content* only.
   Copy its secret (it starts with `ntn_`).
2. In Notion, open the database page → `···` → Connections → add that integration. Share only this database with it.
3. Cloudflare dashboard → Workers & Pages → `learning-engine` → Settings → Variables and Secrets → Add → type
   *Secret*, name `NOTION_TOKEN`, value the secret from step 1 → Deploy. (Or `npx wrangler secret put NOTION_TOKEN`.)
4. The container reads the token when it next starts (after it has slept, or after the next deploy).

If the integration can see more than one database, also set `NOTION_ARTICLES_SOURCE` to the data source id.
Without `NOTION_TOKEN` nothing is called and the page shows no sync line.
