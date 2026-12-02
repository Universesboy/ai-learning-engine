# Running the learning engine on Cloudflare

The app runs in a Cloudflare Container behind https://learn.colinbadminton.com, so it works when the PC is off.

```
phone ──► Cloudflare Access (email code, 1-month session) ──► Worker (checks the Access token)
                                                              └─► one container: FastAPI app (Dockerfile)
                                                                    ├─ engine.db ⇄ R2 via Litestream (every 5 s)
                                                                    └─ books/, covers/, artifacts/, growth/ ⇄ R2 via rclone
```

- The container's disk is wiped whenever it sleeps. On start it restores `engine.db` and the book files from R2,
  and on SIGTERM it flushes both before exiting.
- It sleeps after 10 minutes without requests (sleeping is free), except while a book is being processed:
  the Worker asks `/api/busy` first.
- Only one instance ever runs, because two processes writing one SQLite file would corrupt it.
- workers.dev and preview URLs are off, so the only way in is the Access-protected hostname. The Worker also
  verifies the Access token itself.

## Cost

- Workers Paid, $5/month (already on the account). It includes 25 GiB-hours of memory, 375 vCPU-minutes and
  200 GB-hours of disk each month.
- `standard-1` (4 GiB, measured peak 2.1 GB): about $0.04 per hour awake beyond the included amount, so roughly
  $1/month at one hour a day. Nothing while asleep.
- R2: the database is a few MB and the books are tens of MB, well inside the 10 GB free tier.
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

`npx wrangler deploy` after pulling the new code. The data stays in R2.

## Rolling back to the PC

Bring the cloud data down into a new folder, then point the PC at it:
```
docker run --rm --env-file deploy\cloudflare\seed.env -v "%cd%\data-cloud:/data" learning-engine restore
```
Rename `data-cloud` to `data` (keep the old one aside) and run `start_windows.bat` as before.
