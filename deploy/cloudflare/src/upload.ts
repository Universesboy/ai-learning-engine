/**
 * Uploads from the browser straight into R2, and speech to text with Workers AI. Only reached after the Access
 * check in index.ts, like /media/*. The container is not involved, so a sleeping container need not wake for a
 * 300 MB upload, and its ephemeral disk never holds the file.
 *
 * Uploads use R2 multipart (https://developers.cloudflare.com/r2/api/workers/workers-multipart-usage/): a Worker
 * request body is capped at 100 MB, so the browser sends 20 MB parts, retries a failed part alone, and keeps the
 * uploadId so an upload interrupted by a lock screen or a dropped network resumes where it stopped.
 * Objects go to media/upload/<random>.<ext>; the app then registers the episode (POST /api/media/uploaded).
 *
 * Speech to text: @cf/openai/whisper-large-v3-turbo, $0.000513 per audio minute (checked 2026-12-05,
 * https://developers.cloudflare.com/workers-ai/models/whisper-large-v3-turbo). Two callers:
 * - a voice note from the browser (POST /api/voice/transcribe, a short WAV): the recording is kept in R2 under
 *   media/voice/ next to the note, then transcribed;
 * - the container's 自动字幕, which posts 5-minute MP3 pieces to http://ai.engine/transcribe; Engine intercepts
 *   that host (outbound interception) and calls whisper() here, so the container needs no Cloudflare key.
 */
const PART_SIZE = 20 * 1024 * 1024;
const MAX_VOICE = 12 * 1024 * 1024; // about 6 minutes of 16 kHz mono WAV
const MEDIA_EXT = new Set(["m4a", "mp3", "aac", "ogg", "opus", "wav", "mp4", "m4v", "webm", "mov"]);
const UPLOAD_KEY = /^upload\/[a-f0-9]{32}\.[a-z0-9]{2,4}$/;
export const WHISPER = "@cf/openai/whisper-large-v3-turbo";

type UploadEnv = { MEDIA: R2Bucket; AI: Ai };
const json = (body: unknown, status = 200) => Response.json(body, { status });
const fail = (detail: string, status: number) => json({ detail }, status);
// R2 says NoSuchUpload (code 10024) for an expired or aborted multipart upload: the browser then starts over.
// Anything else is treated as temporary (502) and the browser retries the same part.
const r2Fail = (what: string, e: unknown) => {
  const msg = (e as Error).message || String(e);
  return /NoSuchUpload|\b10024\b/i.test(msg) ? fail("没有这个上传", 404) : fail(`${what}：${msg}`.slice(0, 200), 502);
};

function base64(bytes: Uint8Array): string {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

/** Whisper on one audio file (WAV/MP3/M4A bytes), silence skipped. By default Mandarin with a simplified-leaning
 * prompt; lang "auto" lets Whisper detect the language (downloaded X posts: English, sometimes Spanish). */
export async function whisper(env: { AI: Ai }, audio: Uint8Array, lang: "zh" | "auto" = "zh") {
  return env.AI.run(WHISPER, {
    audio: base64(audio),
    vad_filter: true,
    condition_on_previous_text: false, // avoids repetition loops on long pauses
    ...(lang === "zh" ? { language: "zh", initial_prompt: "以下是普通话的内容，使用简体中文和标点。" } : {}),
  });
}

async function readBody(request: Request, limit: number): Promise<Uint8Array | null> {
  const len = Number(request.headers.get("content-length") || 0);
  if (len > limit) return null;
  const buf = new Uint8Array(await request.arrayBuffer());
  return buf.byteLength > limit ? null : buf;
}

/** The container's speech-to-text calls (outbound interception of http://ai.engine). */
export async function aiGateway(request: Request, env: { AI: Ai }): Promise<Response> {
  const path = new URL(request.url).pathname;
  if (request.method !== "POST" || path !== "/transcribe") return fail("not found", 404);
  const lang = new URL(request.url).searchParams.get("lang") === "auto" ? "auto" : "zh";
  const audio = await readBody(request, 25 * 1024 * 1024);
  if (!audio || !audio.byteLength) return fail("audio piece missing or too large", 413);
  try {
    return json(await whisper(env, audio, lang));
  } catch (e) {
    return fail(`Workers AI: ${(e as Error).message}`.slice(0, 300), 502);
  }
}

export async function handleUpload(request: Request, env: UploadEnv, path: string): Promise<Response> {
  const url = new URL(request.url);
  if (path === "/api/upload/config" && request.method === "GET") {
    return json({ backend: "r2", voice: true, partSize: PART_SIZE });
  }
  if (path === "/api/voice/transcribe" && request.method === "POST") {
    const type = (request.headers.get("content-type") || "").split(";")[0].trim();
    const ext = type === "audio/wav" || type === "audio/x-wav" ? "wav" : type === "audio/mp4" ? "m4a" : type === "audio/webm" ? "webm" : null;
    if (!ext) return fail("录音格式不支持", 415);
    const audio = await readBody(request, MAX_VOICE);
    if (!audio) return fail("录音太长（上限约 6 分钟）", 413);
    if (audio.byteLength < 1000) return fail("录音是空的", 422);
    const key = `voice/${crypto.randomUUID().replaceAll("-", "")}.${ext}`;
    await env.MEDIA.put(`media/${key}`, audio, { httpMetadata: { contentType: type } });
    try {
      const r = await whisper(env, audio);
      return json({ text: (r.text || "").trim(), key });
    } catch (e) {
      return json({ text: "", key, detail: `语音识别暂时不可用：${(e as Error).message}`.slice(0, 200) }, 502);
    }
  }
  if (path === "/api/upload/create" && request.method === "POST") {
    const body = (await request.json().catch(() => null)) as { name?: string; size?: number; type?: string } | null;
    const ext = (body?.name || "").split(".").pop()?.toLowerCase() || "";
    if (!body?.name || !MEDIA_EXT.has(ext)) return fail(`不支持的文件类型 .${ext}`, 422);
    if (!body.size || body.size <= 0 || body.size > 5 * 1024 ** 3) return fail("文件大小不对（上限 5 GB）", 422);
    const key = `upload/${crypto.randomUUID().replaceAll("-", "")}.${ext}`;
    const contentType = /^(audio|video)\/[\w.+-]{1,40}$/.test(body.type || "") ? body.type : undefined;
    const mpu = await env.MEDIA.createMultipartUpload(`media/${key}`, { httpMetadata: contentType ? { contentType } : undefined });
    return json({ key, uploadId: mpu.uploadId, partSize: PART_SIZE });
  }
  const key = url.searchParams.get("key") ?? "";
  if (path === "/api/upload/part" && request.method === "PUT") {
    const uploadId = url.searchParams.get("uploadId") ?? "";
    const part = Number(url.searchParams.get("part"));
    if (!UPLOAD_KEY.test(key) || !uploadId || !Number.isInteger(part) || part < 1 || part > 10000) return fail("没有这个上传", 404);
    if (!request.body) return fail("分片是空的", 400);
    if (Number(request.headers.get("content-length") || 0) > PART_SIZE) return fail("分片太大", 413);
    try {
      const uploaded = await env.MEDIA.resumeMultipartUpload(`media/${key}`, uploadId).uploadPart(part, request.body);
      return json(uploaded);
    } catch (e) {
      return r2Fail("分片上传失败", e);
    }
  }
  if ((path === "/api/upload/complete" || path === "/api/upload/abort") && request.method === "POST") {
    const body = (await request.json().catch(() => null)) as { key?: string; uploadId?: string; parts?: R2UploadedPart[] } | null;
    if (!body?.key || !UPLOAD_KEY.test(body.key) || !body.uploadId) return fail("没有这个上传", 404);
    const mpu = env.MEDIA.resumeMultipartUpload(`media/${body.key}`, body.uploadId);
    try {
      if (path.endsWith("/abort")) {
        await mpu.abort();
        return json({ ok: true });
      }
      const parts = (body.parts || []).map(p => ({ partNumber: Number(p.partNumber), etag: String(p.etag) }));
      const obj = await mpu.complete(parts);
      return json({ key: body.key, size: obj.size });
    } catch (e) {
      return r2Fail("合并分片失败", e);
    }
  }
  return fail("not found", 404);
}
