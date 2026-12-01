// App icon for 学习引擎, in the Coachchalk family style (same palette and chalk-stroke look as
// Coach Health and Coachchalk Performance): an open book with one idea on each page, linked over the
// spine to a third idea. logoSvg() is the single source; this script renders every size into public/icons.
// Run after changing the artwork: `node scripts/build-icons.mjs`, then `npm run build`.
import { writeFileSync } from "node:fs";
import { Resvg } from "@resvg/resvg-js";

export const BRAND = { board: "#1E2A24", chalk: "#C8F169", paper: "#F3F1E7" };
/** Same rounding as an iOS icon (about 22.5%), for places where we draw the tile ourselves. */
export const TILE_RADIUS = 230;

/**
 * @param {{radius?: number, simple?: boolean, scale?: number}} o
 *   radius: corner radius on the 1024 canvas (0 for icons the OS masks itself: iOS, maskable).
 *   simple: drop the spine line, which only adds noise at 32 px and below.
 *   scale:  shrink the artwork towards the centre; maskable icons need about 0.78 to stay in the safe circle.
 */
export function logoSvg({ radius = 0, simple = false, scale = 1 } = {}) {
  const { board, chalk } = BRAND;
  const line = (w) => `fill="none" stroke="${chalk}" stroke-width="${w}" stroke-linecap="round" stroke-linejoin="round"`;
  const book = "M512 470 Q 392 400 222 420 L 222 760 Q 392 740 512 810 Q 632 740 802 760 L 802 420 Q 632 400 512 470 Z";
  // Artwork spans y 150-830; shift down 8 px so it sits on the tile's optical centre.
  const t = scale === 1 ? "translate(0 8)" : `translate(512 520) scale(${scale}) translate(-512 -512)`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">`
    + `<rect width="1024" height="1024" rx="${radius}" fill="${board}"/>`
    + `<g transform="${t}">`
    + `<path d="${book}" ${line(simple ? 76 : 64)}/>`
    + (simple ? "" : `<path d="M512 470 L512 810" ${line(64)}/>`)
    + `<path d="M370 590 L 512 250 L 654 590" ${line(simple ? 60 : 48)}/>`
    + `<circle cx="512" cy="230" r="80" fill="${chalk}"/>`
    + `<circle cx="370" cy="600" r="66" fill="${chalk}"/>`
    + `<circle cx="654" cy="600" r="66" fill="${chalk}"/>`
    + `</g></svg>`;
}

const png = (svg, size) => new Resvg(svg, { fitTo: { mode: "width", value: size } }).render().asPng();

if (process.argv[1]?.endsWith("build-icons.mjs")) {
  const dir = new URL("../public/icons/", import.meta.url);
  const files = {
    // iOS and maskable icons must be full-bleed and opaque: the OS rounds the corners itself.
    "apple-touch-icon.png": png(logoSvg(), 180),
    "icon-192.png": png(logoSvg({ radius: TILE_RADIUS }), 192),
    "icon-512.png": png(logoSvg({ radius: TILE_RADIUS }), 512),
    "maskable-512.png": png(logoSvg({ scale: 0.78 }), 512),
    "favicon-32.png": png(logoSvg({ radius: TILE_RADIUS, simple: true }), 32),
    "icon.svg": logoSvg({ radius: TILE_RADIUS, simple: true }),
  };
  for (const [name, data] of Object.entries(files)) writeFileSync(new URL(name, dir), data);
  console.log(Object.fromEntries(Object.entries(files).map(([k, v]) => [k, v.length])));
}
