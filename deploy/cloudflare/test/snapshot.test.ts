// Run: npm test (node --test with type stripping; no Cloudflare runtime needed).
import assert from "node:assert/strict";
import { test } from "node:test";
import { answerApi, SNAPSHOT_HEADER, sleepSnapshotPaths, snapshotKey, staleAfterWrite } from "../src/snapshot.ts";

class FakeBucket {
  store = new Map<string, { body: ArrayBuffer | string; savedAt?: string; at?: string }>();
  async put(key: string, body: ArrayBuffer | string, opts?: { customMetadata?: { savedAt?: string; at?: string } }) {
    this.store.set(key, { body, savedAt: opts?.customMetadata?.savedAt, at: opts?.customMetadata?.at });
  }
  async head(key: string) {
    const o = this.store.get(key);
    return o ? { customMetadata: { at: o.at } } : null;
  }
  async delete(key: string) { this.store.delete(key); }
  async get(key: string) {
    const o = this.store.get(key);
    if (!o) return null;
    return { body: new Blob([o.body]).stream(), customMetadata: { savedAt: o.savedAt }, uploaded: new Date(0) };
  }
}

function setup(ready: boolean, liveBody = '{"live":true}', status = 200) {
  const bucket = new FakeBucket();
  const pending: Promise<unknown>[] = [];
  const calls = { live: 0, wake: 0 };
  const deps = {
    ready: async () => ready,
    wake: async () => { calls.wake++; return false; },
    live: async () => { calls.live++; return new Response(liveBody, { status, headers: { "content-type": "application/json" } }); },
    bucket: bucket as unknown as R2Bucket,
    waitUntil: (p: Promise<unknown>) => { pending.push(p); },
  };
  return { bucket, deps, calls, settle: () => Promise.all(pending) };
}

const req = (path: string, method = "GET") => new Request(`https://learn.example${path}`, { method });

test("snapshotKey: only the listed read paths, query order ignored", () => {
  assert.equal(snapshotKey(new URL("https://x/api/media?type=video")), "edge-cache/v1/api/media?type=video");
  assert.equal(snapshotKey(new URL("https://x/api/media/topics?type=video&everything=false")),
    snapshotKey(new URL("https://x/api/media/topics?everything=false&type=video")));
  assert.equal(snapshotKey(new URL("https://x/api/media/42")), "edge-cache/v1/api/media/42");
  assert.equal(snapshotKey(new URL("https://x/api/overview")), "edge-cache/v1/api/overview");
  for (const p of ["/api/media/42/progress", "/api/media/search?q=a", "/api/notes", "/api/review", "/api/media/abc"]) {
    assert.equal(snapshotKey(new URL(`https://x${p}`)), null, p);
  }
});

test("container ready: answers live and stores the snapshot", async () => {
  const t = setup(true);
  const res = await answerApi(req("/api/media?type=podcast"), t.deps);
  assert.equal(await res.text(), '{"live":true}');
  assert.equal(res.headers.get(SNAPSHOT_HEADER), null);
  await t.settle();
  assert.ok(t.bucket.store.has("edge-cache/v1/api/media?type=podcast"));
  assert.equal(t.calls.wake, 0);
});

test("container asleep with a snapshot: answers the snapshot at once and wakes it", async () => {
  const t = setup(false);
  await t.bucket.put("edge-cache/v1/api/media/7", new TextEncoder().encode('{"old":1}').buffer as ArrayBuffer,
    { customMetadata: { savedAt: "2026-12-10T08:00:00.000Z" } });
  const res = await answerApi(req("/api/media/7"), t.deps);
  assert.equal(await res.text(), '{"old":1}');
  assert.equal(res.headers.get(SNAPSHOT_HEADER), "2026-12-10T08:00:00.000Z");
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.equal(t.calls.live, 0);
  await t.settle();
  assert.equal(t.calls.wake, 1);
});

test("container asleep without a snapshot: waits for the live app as before", async () => {
  const t = setup(false);
  const res = await answerApi(req("/api/media/8"), t.deps);
  assert.equal(await res.text(), '{"live":true}');
  assert.equal(t.calls.live, 1);
  await t.settle();
  assert.ok(t.bucket.store.has("edge-cache/v1/api/media/8"));
});

test("writes and unlisted paths never use or store snapshots", async () => {
  const t = setup(false);
  await t.bucket.put("edge-cache/v1/api/media/7", new ArrayBuffer(2));
  await answerApi(req("/api/notes", "POST"), t.deps);
  await answerApi(req("/api/notes"), t.deps);
  await t.settle();
  assert.equal(t.calls.live, 2);
  assert.equal(t.calls.wake, 0);
  assert.deepEqual([...t.bucket.store.keys()], ["edge-cache/v1/api/media/7"]);
});

test("errors are not stored as snapshots", async () => {
  const t = setup(true, '{"detail":"x"}', 500);
  await answerApi(req("/api/overview"), t.deps);
  await t.settle();
  assert.equal(t.bucket.store.size, 0);
});

test("sleepSnapshotPaths: lists first, then recent and newest episodes, no duplicates", () => {
  const paths = sleepSnapshotPaths({
    podcast: [{ id: 1 }, { id: 2, position_sec: 30 }],
    video: [{ id: 3, listened_at: "2026-12-09" }, { id: 4 }],
  }, 1);
  assert.ok(paths.includes("/api/media?type=video") && paths.includes("/api/overview"));
  const eps = paths.filter((p) => /^\/api\/media\/\d+$/.test(p));
  assert.deepEqual(eps, ["/api/media/3", "/api/media/2", "/api/media/1"]);
  for (const p of paths) assert.notEqual(snapshotKey(new URL(`https://x${p}`)), null, p);
});

test("a write to an episode drops its snapshot, so an old position is never resumed", async () => {
  const t = setup(true);
  await t.bucket.put("edge-cache/v1/api/media/7", new ArrayBuffer(2));
  await t.bucket.put("edge-cache/v1/api/media/8", new ArrayBuffer(2));
  await answerApi(req("/api/media/7/progress", "POST"), t.deps);
  await t.settle();
  assert.deepEqual([...t.bucket.store.keys()].sort(), ["edge-cache/v1/_writes/api/media/7", "edge-cache/v1/api/media/8"]);
  assert.equal(staleAfterWrite(new URL("https://x/api/media/12")), "edge-cache/v1/api/media/12");
  assert.equal(staleAfterWrite(new URL("https://x/api/notes/3")), null);
});

test("a read that started before a write does not bring the old snapshot back", async () => {
  const t = setup(true);
  let release!: () => void;
  const gate = new Promise<void>((r) => { release = r; });
  t.deps.live = async (r: Request) => {
    if (r.method === "GET") await gate;     // the read is slow; the write lands meanwhile
    return new Response('{"position":5}', { headers: { "content-type": "application/json" } });
  };
  const read = answerApi(req("/api/media/7"), t.deps);
  await new Promise((r) => setTimeout(r, 5));
  await answerApi(req("/api/media/7/progress", "POST"), t.deps);
  await t.settle();
  release();
  await read;
  await t.settle();
  assert.equal(t.bucket.store.has("edge-cache/v1/api/media/7"), false);
});

test("a write to a snapshot path goes live even while the container sleeps", async () => {
  const t = setup(false);
  await t.bucket.put("edge-cache/v1/api/media/7", new ArrayBuffer(2));
  const res = await answerApi(req("/api/media/7", "PATCH"), t.deps);
  assert.equal(await res.text(), '{"live":true}');
  assert.equal(t.calls.live, 1);
  await t.settle();
  assert.equal(t.bucket.store.has("edge-cache/v1/api/media/7"), false);
});
