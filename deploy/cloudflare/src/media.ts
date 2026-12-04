/**
 * Podcast and video files from R2 (keys under media/), streamed with HTTP Range so the player can seek without
 * downloading a whole episode. Only reached after the Access check in index.ts.
 * R2 Workers API: https://developers.cloudflare.com/r2/api/workers/workers-api-reference/
 */
const MEDIA_TYPES: Record<string, string> = {
  m4a: "audio/mp4", mp3: "audio/mpeg", aac: "audio/aac", ogg: "audio/ogg", opus: "audio/ogg", wav: "audio/wav",
  mp4: "video/mp4", m4v: "video/mp4", webm: "video/webm", mov: "video/quicktime",
};
const SAFE_KEY = /^[A-Za-z0-9][A-Za-z0-9._\/-]{0,200}$/;

/** One byte range from a Range header against an object of `size` bytes; null = whole file, "bad" = 416. */
export function parseRange(header: string | null, size: number): { offset: number; length: number } | null | "bad" {
  if (!header) return null;
  const m = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!m || (m[1] === "" && m[2] === "")) return null; // multi-range or unknown unit: send the whole file (RFC 9110 allows it)
  if (m[1] === "") {
    const n = Math.min(Number(m[2]), size);
    return n > 0 ? { offset: size - n, length: n } : "bad";
  }
  const start = Number(m[1]);
  const end = m[2] === "" ? size - 1 : Math.min(Number(m[2]), size - 1);
  if (start >= size || end < start) return "bad";
  return { offset: start, length: end - start + 1 };
}

export async function serveMedia(request: Request, env: { MEDIA: R2Bucket }, key: string): Promise<Response> {
  if (request.method !== "GET" && request.method !== "HEAD") return new Response("Method not allowed", { status: 405 });
  if (!SAFE_KEY.test(key) || key.includes("..") || key.includes("//")) return new Response("Not found", { status: 404 });
  const name = `media/${key}`;
  const head = await env.MEDIA.head(name);
  if (!head) return new Response("This file has not been uploaded yet.", { status: 404 });
  const headers = new Headers({
    "accept-ranges": "bytes",
    "cache-control": "private, max-age=3600",
    "content-type": MEDIA_TYPES[key.split(".").pop()!.toLowerCase()] ?? "application/octet-stream",
    etag: head.httpEtag,
  });
  // If-Range: a client resuming with a stale ETag gets the whole (new) file instead of a mismatched piece.
  const ifRange = request.headers.get("if-range");
  let range = ifRange && ifRange !== head.httpEtag ? null : parseRange(request.headers.get("range"), head.size);
  if (range === "bad") {
    headers.set("content-range", `bytes */${head.size}`);
    return new Response(null, { status: 416, headers });
  }
  if (request.method === "HEAD") {
    headers.set("content-length", String(head.size));
    return new Response(null, { status: 200, headers });
  }
  const obj = await env.MEDIA.get(name, range ? { range } : {});
  if (!obj) return new Response("Not found", { status: 404 });
  if (!range) {
    headers.set("content-length", String(head.size));
    return new Response(obj.body, { status: 200, headers });
  }
  headers.set("content-range", `bytes ${range.offset}-${range.offset + range.length - 1}/${head.size}`);
  headers.set("content-length", String(range.length));
  return new Response(obj.body, { status: 206, headers });
}
