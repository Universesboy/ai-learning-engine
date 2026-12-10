/**
 * Edge snapshots: the last good answer of the few read requests that opening 今天 / 听看 / an episode needs, kept in
 * R2 under edge-cache/. While the container sleeps or wakes (about two minutes), the Worker answers these from the
 * snapshot at once and wakes the container in the background, so the list shows and an episode plays straight away
 * (media files already come from R2 without the container). Everything else, and every write, still goes to the
 * container. Snapshots are refreshed whenever the container answers one of these requests, and before it sleeps.
 */

export const SNAPSHOT_PREFIX = "edge-cache/v1/";
export const SNAPSHOT_HEADER = "x-snapshot-at";

// Exact paths only: anything personal that changes often (reviews, notes, search) waits for the live app.
const SNAPSHOT_PATHS = [
  /^\/api\/overview$/,
  /^\/api\/field$/,
  /^\/api\/media$/,
  /^\/api\/media\/topics$/,
  /^\/api\/media\/\d{1,9}$/,
];

/** The R2 key of the snapshot for this GET, or null when the path never gets one. Query order does not matter. */
export function snapshotKey(url: URL): string | null {
  if (!SNAPSHOT_PATHS.some((re) => re.test(url.pathname))) return null;
  const params = [...url.searchParams].sort(([a, x], [b, y]) => (a === b ? (x < y ? -1 : x > y ? 1 : 0) : a < b ? -1 : 1));
  if (params.length > 8) return null;
  const query = new URLSearchParams(params).toString();
  const key = SNAPSHOT_PREFIX + url.pathname.slice(1) + (query ? `?${query}` : "");
  return key.length <= 512 ? key : null;
}

/** Whether a live answer is worth keeping as the snapshot. */
export function cacheable(response: Response): boolean {
  return response.status === 200 && (response.headers.get("content-type") ?? "").includes("application/json");
}

export async function saveSnapshot(bucket: R2Bucket, key: string, body: ArrayBuffer, savedAt = new Date()): Promise<void> {
  await bucket.put(key, body, {
    httpMetadata: { contentType: "application/json" },
    customMetadata: { savedAt: savedAt.toISOString() },
  });
}

/** The stored answer, marked so the page can say it is a few minutes old; null when there is none. */
export async function readSnapshot(bucket: R2Bucket, key: string): Promise<Response | null> {
  const obj = await bucket.get(key);
  if (!obj) return null;
  return new Response(obj.body, {
    headers: {
      "content-type": "application/json",
      "cache-control": "no-store",
      [SNAPSHOT_HEADER]: obj.customMetadata?.savedAt ?? obj.uploaded.toISOString(),
    },
  });
}

interface EpisodeBrief { id: number; position_sec?: number | null; completed_at?: string | null; listened_at?: string | null }

/**
 * What to refresh before the container sleeps: the lists and overview, plus the episodes most likely to be opened
 * next: everything in progress or recently played, then the newest of each list.
 */
export function sleepSnapshotPaths(lists: { podcast?: EpisodeBrief[]; video?: EpisodeBrief[] }, newest = 20, max = 80): string[] {
  const paths = [
    "/api/overview",
    "/api/field",
    "/api/media?type=podcast",
    "/api/media?type=video",
    "/api/media/topics?everything=false",
    "/api/media/topics?everything=false&type=podcast",
    "/api/media/topics?everything=false&type=video",
  ];
  const all = [...(lists.podcast ?? []), ...(lists.video ?? [])];
  const recent = all
    .filter((e) => e.listened_at || (e.position_sec && !e.completed_at))
    .sort((a, b) => String(b.listened_at ?? "").localeCompare(String(a.listened_at ?? "")));
  const ids: number[] = [];
  for (const e of [...recent, ...(lists.podcast ?? []).slice(0, newest), ...(lists.video ?? []).slice(0, newest)]) {
    if (Number.isInteger(e.id) && !ids.includes(e.id)) ids.push(e.id);
  }
  return [...paths, ...ids.slice(0, max).map((id) => `/api/media/${id}`)];
}

export interface ApiDeps {
  ready(): Promise<boolean>;
  wake(): Promise<unknown>;
  live(request: Request): Promise<Response>;
  bucket: R2Bucket;
  waitUntil(promise: Promise<unknown>): void;
}

/**
 * An /api request: the snapshot when the container is not ready and one exists (waking it meanwhile), otherwise the
 * live app, whose good answer becomes the new snapshot. Writes and other paths always go live.
 */
export async function answerApi(request: Request, deps: ApiDeps): Promise<Response> {
  const key = request.method === "GET" ? snapshotKey(new URL(request.url)) : null;
  if (key && !(await deps.ready().catch(() => true))) {
    deps.waitUntil(deps.wake().catch(() => false));
    const snapshot = await readSnapshot(deps.bucket, key).catch(() => null);
    if (snapshot) return snapshot;
  }
  const started = Date.now();
  const response = await deps.live(request);
  const stale = request.method !== "GET" && response.ok ? staleAfterWrite(new URL(request.url)) : null;
  if (stale) {
    // before the write's answer goes out, so a later read always sees the marker
    await Promise.all([
      deps.bucket.put(writeMarkerKey(stale), "", { customMetadata: { at: String(Date.now()) } }),
      deps.bucket.delete(stale),
    ]).catch(() => {});
  }
  if (key && cacheable(response)) {
    const copy = response.clone();
    deps.waitUntil(saveUnlessWritten(deps.bucket, key, copy, started).catch(() => {}));
  }
  return response;
}

/**
 * Stores a live read as the snapshot unless a write to the same episode landed after the read began. Checked before
 * and again after storing, because the write's marker can land between the two steps.
 */
async function saveUnlessWritten(bucket: R2Bucket, key: string, response: Response, started: number): Promise<void> {
  const body = await response.arrayBuffer();
  const written = async () => {
    const marker = await bucket.head(writeMarkerKey(key));   // an error here skips the save (caught by the caller)
    return Boolean(marker && Number(marker.customMetadata?.at ?? 0) >= started);
  };
  if (await written()) return;
  await saveSnapshot(bucket, key, body);
  if (await written()) await bucket.delete(key);
}

/** Where the time of the last write to a snapshot's episode is kept (an empty object). */
export function writeMarkerKey(key: string): string {
  return SNAPSHOT_PREFIX + "_writes/" + key.slice(SNAPSHOT_PREFIX.length);
}

/**
 * A write to an episode (progress, notes, topics, edits) makes its snapshot out of date. Dropping it matters most for
 * the saved position: a snapshot opened later would start at the old place, and its next save would overwrite the
 * newer one. Without a snapshot that page simply waits for the app. A marker with the write's time stops a read that
 * was already on its way from storing the old answer again just after.
 */
export function staleAfterWrite(url: URL): string | null {
  const m = /^\/api\/media\/(\d{1,9})(?:\/|$)/.exec(url.pathname);
  return m ? snapshotKey(new URL(`/api/media/${m[1]}`, url)) : null;
}
