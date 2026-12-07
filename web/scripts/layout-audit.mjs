// npm run layout:audit [-- <episode url> <shots dir>]: scroll-and-cover check of an episode page at 10 screen sizes
// (DESIGN.md › Layout › Scroll and layering). Prints how much of the screen pinned things cover at 0/30/60/100% scroll.
// Set PIN=1 to measure with 📌 固定视频 on. Needs a local server (uvicorn lengine.api:app --port 8000) with a video
// imported: python scripts/import_podcasts.py --video fixtures/sample-video/sample.mp4 --title 样例
// Playwright is not a dependency; Claude cloud sessions have it.
import { createRequire } from "node:module";
let chromium;
try { ({ chromium } = createRequire(import.meta.url)("playwright")); } catch { throw new Error("needs Playwright: npm i -g playwright && npx playwright install chromium"); }
const url = process.argv[2] || "http://localhost:8000/videos/1";
if (!/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?\//.test(url)) throw new Error("layout:audit runs against a local server only");
const shots = process.argv[3];
const VPS = [[1920,1080],[1440,900],[1366,768],[1024,768],[768,1024],[430,932],[390,844],[375,812],[375,667],[844,390]];
const b = await chromium.launch();
for (const [w,h] of VPS) {
  const phone = w < 761 || h < 500;
  const p = await b.newPage({ viewport: { width: w, height: h }, isMobile: phone && w < 500, hasTouch: phone });
  if (process.env.PIN) await p.addInitScript(() => localStorage.setItem("player-pinned", "yes"));
  await p.goto(url, { waitUntil: "networkidle" });
  await p.waitForTimeout(500);
  const res = [];
  for (const f of [0, .3, .6, 1]) {
    await p.evaluate((f) => window.scrollTo(0, (document.documentElement.scrollHeight - innerHeight) * f), f);
    await p.waitForTimeout(200);
    res.push(await p.evaluate(() => {
      const vh = innerHeight; const spans = [];
      for (const el of document.querySelectorAll("body *")) {
        const s = getComputedStyle(el); if (s.position !== "fixed" && s.position !== "sticky") continue;
        const r = el.getBoundingClientRect(); if (r.height < 4 || r.bottom <= 0 || r.top >= vh || s.display === "none") continue;
        if (el.closest(".sidebar, nav.side, aside")) continue;
        if (s.position === "sticky" && Math.abs(r.top - (parseFloat(s.top) || 0)) > 1.5 && Math.abs(vh - r.bottom - (parseFloat(s.bottom)||0)) > 1.5) continue;
        if (r.left > innerWidth * 0.6 || r.right < innerWidth * 0.3) continue;
        spans.push([Math.max(0, r.top), Math.min(vh, r.bottom)]);
      }
      // union of the covered rows, so nested or overlapping pinned things count once
      spans.sort((a, b) => a[0] - b[0]); let cov = 0, end = 0;
      for (const [a, b] of spans) { if (b > end) { cov += b - Math.max(a, end); end = b; } }
      return Math.round(cov / vh * 100);
    }));
  }
  const sw = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  console.log(`${w}x${h}: cover% at 0/.3/.6/1 = ${res.join("/")}  hoverflow=${sw}`);
  if (shots) { await p.evaluate(() => window.scrollTo(0, (document.documentElement.scrollHeight - innerHeight) * .6)); await p.waitForTimeout(200); await p.screenshot({ path: `${shots}/${w}x${h}.png` }); }
  await p.close();
}
await b.close();
