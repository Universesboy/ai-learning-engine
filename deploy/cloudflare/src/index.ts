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
 * - After `sleepAfter` without requests the container sleeps, which costs nothing, unless the app reports that a
 *   book is still being processed: sleeping wipes the container's disk and would interrupt that work.
 */
import { Container, getContainer } from "@cloudflare/containers";
import { createRemoteJWKSet, jwtVerify } from "jose";
import { serveMedia } from "./media";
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
    this.envVars = {
      CLAUDE_API_KEY: env.CLAUDE_API_KEY,
      R2_BUCKET: env.R2_BUCKET,
      R2_ACCOUNT_ID: env.R2_ACCOUNT_ID,
      R2_ACCESS_KEY_ID: env.R2_ACCESS_KEY_ID,
      R2_SECRET_ACCESS_KEY: env.R2_SECRET_ACCESS_KEY,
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
    return getContainer(env.ENGINE).fetch(request);
  },
} satisfies ExportedHandler<Env>;
