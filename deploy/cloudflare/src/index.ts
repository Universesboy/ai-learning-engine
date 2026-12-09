/**
 * Front door for the learning engine on Cloudflare.
 *
 * - Cloudflare Access (Zero Trust) signs people in before a request reaches this Worker. The Worker checks the
 *   Access token as well, so a mistake in the Access settings cannot open the app (or the Claude key) to the web.
 * - Every request goes to one container running the FastAPI app (Dockerfile at the repo root).
 * - Waking from sleep restores engine.db and the book files from R2 before the app listens on 8000, which takes
 *   longer than the library's 20 s default wait; the first request after a sleep waits for it instead of failing
 *   with "The container is not listening".
 * - /media/<key> (podcast and video files) is answered here from the R2 bucket under media/, with HTTP Range, so
 *   seeking works and the container neither wakes nor downloads gigabytes of audio. Only signed-in requests get here.
 * - /api/upload/* and /api/voice/transcribe (browser uploads into R2, speech to text) are answered here too, see
 *   upload.ts. The container reaches Workers AI by calling http://ai.engine, which Engine intercepts below.
 * - The icons and the web manifest are answered before the Access check, from copies bundled here (public.ts), so
 *   iOS can fetch the home-screen icon. Nothing else is open.
 * - After `sleepAfter` without requests the container sleeps, which costs nothing, unless the app reports that a
 *   book is still being processed: sleeping wipes the container's disk and would interrupt that work.
 */
import { Container, getContainer } from "@cloudflare/containers";
import { createRemoteJWKSet, jwtVerify } from "jose";
import { serveMedia } from "./media";
import { publicFile } from "./public";
import { aiGateway, handleUpload } from "./upload";

// Outbound interception needs this entrypoint exported (see @cloudflare/containers README, "Outbound Interception").
export { ContainerProxy } from "@cloudflare/containers";

// The package does not export these option types; take them from the method's widest overload.
type StartArgs = Parameters<Container["startAndWaitForPorts"]>;
type CancellationOptions = NonNullable<StartArgs[1]>;

export class Engine extends Container<Env> {
  defaultPort = 8000;
  sleepAfter = "10m";

  // The app's 自动字幕 posts audio pieces to http://ai.engine/transcribe; this answers with Workers AI, so the
  // container holds no Cloudflare key. Every other host goes to the internet as before (enableInternet).
  // Assigned in a static block, not declared as `static outboundByHost = …`: a class field defines its own
  // property and skips the base class's setter, so the handler never reached the registry ContainerProxy reads,
  // and requests to ai.engine went out to the internet (530). The setter keys the registry by class name.
  static {
    this.outboundByHost = {
      "ai.engine": (req: Request, env: Env) => aiGateway(req, env),
    };
  }

  constructor(ctx: DurableObjectState<{}>, env: Env) {
    super(ctx, env);
    // optional secrets (not in wrangler.jsonc's required list, so absent from the generated Env type)
    const optional = env as unknown as { NOTION_TOKEN?: string; NOTION_ARTICLES_SOURCE?: string };
    this.envVars = {
      CLAUDE_API_KEY: env.CLAUDE_API_KEY,
      R2_BUCKET: env.R2_BUCKET,
      R2_ACCOUNT_ID: env.R2_ACCOUNT_ID,
      R2_ACCESS_KEY_ID: env.R2_ACCESS_KEY_ID,
      R2_SECRET_ACCESS_KEY: env.R2_SECRET_ACCESS_KEY,
      // optional: the Notion → 文章 sync reads the article database with this token (lengine/notion_sync.py)
      ...(optional.NOTION_TOKEN ? { NOTION_TOKEN: optional.NOTION_TOKEN } : {}),
      ...(optional.NOTION_ARTICLES_SOURCE ? { NOTION_ARTICLES_SOURCE: optional.NOTION_ARTICLES_SOURCE } : {}),
    };
  }

  // Cold start = image pull (first start after a deploy) + R2 restore (~190 MB database, ~70 MB books) on 0.5 vCPU.
  static readonly COLD_START: CancellationOptions = { instanceGetTimeoutMS: 60_000, portReadyTimeoutMS: 180_000 };

  override async startAndWaitForPorts(
    portsOrArgs?: StartArgs[0],
    cancellationOptions?: CancellationOptions,
    startOptions?: StartArgs[2],
  ): Promise<void> {
    if (typeof portsOrArgs === "object" && portsOrArgs !== null && !Array.isArray(portsOrArgs)) {
      return super.startAndWaitForPorts({
        ...portsOrArgs,
        cancellationOptions: { ...Engine.COLD_START, ...portsOrArgs.cancellationOptions },
      });
    }
    return super.startAndWaitForPorts(portsOrArgs, { ...Engine.COLD_START, ...cancellationOptions }, startOptions);
  }

  override async onActivityExpired(): Promise<void> {
    try {
      const res = await this.containerFetch("http://engine/api/busy");
      const { busy } = (await res.json()) as { busy?: boolean };
      if (busy) {
        this.renewActivityTimeout(); // asked again after another sleepAfter
        return;
      }
    } catch {
      // the app does not answer: nothing worth keeping it awake for
    }
    await this.stop(); // SIGTERM: the entrypoint flushes the database and files to R2 before exiting
  }
}

let jwks: ReturnType<typeof createRemoteJWKSet> | undefined;

async function signedIn(request: Request, env: Env): Promise<boolean> {
  const token = request.headers.get("cf-access-jwt-assertion");
  if (!token || !env.ACCESS_AUD) return false;
  const issuer = `https://${env.ACCESS_TEAM_DOMAIN}`;
  jwks ??= createRemoteJWKSet(new URL(`${issuer}/cdn-cgi/access/certs`));
  try {
    await jwtVerify(token, jwks, { issuer, audience: env.ACCESS_AUD });
    return true;
  } catch {
    return false;
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const publicResponse = publicFile(request, new URL(request.url).pathname);
    if (publicResponse) return publicResponse;
    if (!(await signedIn(request, env))) {
      return new Response("Sign in through Cloudflare Access first.", { status: 403 });
    }
    const path = new URL(request.url).pathname;
    if (path.startsWith("/media/")) {
      let key: string;
      try { key = decodeURIComponent(path.slice(7)); } catch { return new Response("Not found", { status: 404 }); }
      return serveMedia(request, env, key);
    }
    if (path.startsWith("/api/upload/") || path === "/api/voice/transcribe") {
      return handleUpload(request, env, path);
    }
    const response = await getContainer(env.ENGINE).fetch(request);
    const reason = response.status >= 500 ? await transientReason(response) : null;
    return reason ? startingResponse(request, reason) : response;
  },
} satisfies ExportedHandler<Env>;

// While the container starts (it restores the database first) or shuts down (it saves the fast copy),
// @cloudflare/containers answers 500/503 with one of these texts (dist/lib/container.js): no instance yet, the
// connection dropped, or the port did not answer while starting. Pages get a "waking up" page that reloads itself;
// other requests get 503 with Retry-After. A container that crashes during the port check can still produce
// "not listening", so the page stops reloading after 8 minutes and shows the platform's text. Anything else (an exit
// reported with its code, an error on a request to a running app) passes through unchanged.
const STARTING_HINTS = ["not listening", "did not start after", "timeout", "timed out"];

async function transientReason(response: Response): Promise<string | null> {
  const text = (await response.clone().text()).slice(0, 300);
  const lower = text.toLowerCase();
  const transient =
    text.startsWith("There is no Container instance") ||
    text.startsWith("Container suddenly disconnected") ||
    (text.startsWith("Failed to start container") && STARTING_HINTS.some((hint) => lower.includes(hint))) ||
    (text.startsWith("Error proxying request to container") && lower.includes("not listening"));
  return transient ? text : null;
}

function startingResponse(request: Request, reason: string): Response {
  const headers = { "Retry-After": "5", "Cache-Control": "no-store" };
  const wantsPage = request.method === "GET" && (request.headers.get("accept") ?? "").includes("text/html");
  if (!wantsPage) {
    return Response.json({ detail: "正在唤醒，请几秒后重试" }, { status: 503, headers });
  }
  const page = STARTING_PAGE.replace("{{reason}}", () => escapeHtml(reason.split("\n")[0]));
  return new Response(page, { status: 503, headers: { ...headers, "Content-Type": "text/html; charset=utf-8" } });
}

function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

// Reloads every 5 s. One wait is the run of these pages with less than 2 minutes between them (a reload can take
// ~35 s while the platform waits for the port); after 8 minutes of one wait it stops and says so. Storage errors
// or no JavaScript fall back to a plain reload (the <noscript> refresh).
const STARTING_PAGE = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>正在唤醒</title>
<noscript><meta http-equiv="refresh" content="5"></noscript><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;font:16px/1.6 -apple-system,system-ui,sans-serif;
background:#faf8f5;color:#2b2a28}main{max-width:22rem;padding:2rem;text-align:center}
h1{font-size:1.25rem;margin:0 0 .5rem}p{margin:0;color:#6b675f}small{display:block;margin-top:1.5rem;color:#9a958b;
font-size:.75rem;word-break:break-word}
@media (prefers-color-scheme:dark){body{background:#1c1b19;color:#ece8e1}p{color:#a8a296}}
</style></head><body><main><h1 id="t">正在唤醒学习引擎</h1>
<p id="m">闲置一阵后会休眠，唤醒通常需要一两分钟。页面会自动刷新。</p><small>{{reason}}</small></main>
<script>
var waited = 0;
try {
  var now = Date.now(), last = Number(sessionStorage.getItem("wake-last") || 0);
  var since = now - last > 120000 ? now : Number(sessionStorage.getItem("wake-since") || now);
  waited = now - since;
  if (waited > 480000) {
    sessionStorage.removeItem("wake-since"); sessionStorage.removeItem("wake-last");   // a manual refresh starts over
  } else {
    sessionStorage.setItem("wake-since", String(since)); sessionStorage.setItem("wake-last", String(now));
  }
} catch (e) {}
if (waited > 480000) {
  document.getElementById("t").textContent = "启动比平时久很多";
  document.getElementById("m").textContent = "已经等了 8 分钟，可能出错了。下面是平台返回的原因；过一会儿手动刷新再试。";
} else {
  setTimeout(function () { location.reload(); }, 5000);
}
</script></body></html>`;
