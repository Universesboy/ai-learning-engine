/**
 * The app's icons and web manifest, answered here without the Access check.
 *
 * iOS Safari fetches the home-screen icon (apple-touch-icon) without the Access cookie, so behind Access it got
 * the login page and fell back to a grey letter. These few files hold nothing private. Cloudflare Access has a
 * Bypass application for learn.colinbadminton.com/icons/* and /manifest.webmanifest so such requests reach the
 * Worker, and the Worker answers them from copies bundled at deploy time: they never wake the container, and no
 * other path is opened.
 */
import touchIcon from "../../../web/public/icons/apple-touch-icon.png";
import icon192 from "../../../web/public/icons/icon-192.png";
import icon512 from "../../../web/public/icons/icon-512.png";
import maskable512 from "../../../web/public/icons/maskable-512.png";
import iconSvg from "../../../web/public/icons/icon.svg";
import manifest from "../../../web/public/manifest.webmanifest";

const FILES: Record<string, [ArrayBuffer | string, string]> = {
  "/icons/apple-touch-icon.png": [touchIcon, "image/png"],
  "/icons/icon-192.png": [icon192, "image/png"],
  "/icons/icon-512.png": [icon512, "image/png"],
  "/icons/maskable-512.png": [maskable512, "image/png"],
  "/icons/icon.svg": [iconSvg, "image/svg+xml"],
  "/manifest.webmanifest": [manifest, "application/manifest+json"],
};

/** The response for a public file, or null when the path is not one of them. */
export function publicFile(request: Request, path: string): Response | null {
  const file = FILES[path];
  if (!file || (request.method !== "GET" && request.method !== "HEAD")) return null;
  const [body, type] = file;
  return new Response(request.method === "HEAD" ? null : body, {
    headers: {
      "content-type": type,
      // a day: a new icon shows up within a day after a deploy, and a re-added home-screen icon picks it up at once
      "cache-control": "public, max-age=86400",
      "x-content-type-options": "nosniff",
    },
  });
}
