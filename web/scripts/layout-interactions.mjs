// npm run layout:interactions: real-browser checks of the episode player (固定视频, 记一下 while scrolled down, jump
// back to the player) at 1366×768, 390×844 and a phone on its side. Same local server as layout:audit.
import { createRequire } from "node:module";
let chromium;
try { ({ chromium } = createRequire(import.meta.url)("playwright")); } catch { throw new Error("needs Playwright: npm i -g playwright && npx playwright install chromium"); }
const b = await chromium.launch(); let fail = 0;
const ok = (c, m) => { console.log(`${c ? "✓" : "✗"} ${m}`); if (!c) fail++; };
for (const [w, h] of [[1366, 768], [390, 844], [844, 390]]) {
  const p = await b.newPage({ viewport: { width: w, height: h }, hasTouch: w < 900 });
  await p.goto("http://localhost:8000/videos/1", { waitUntil: "networkidle" });
  const bottom = async () => { await p.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight)); await p.waitForTimeout(250); };
  await bottom();
  const st = () => p.evaluate(() => { const el = document.querySelector(".player-sticky"); if (!el) return { cls: "", top: 0, barTop: null }; const r = el.getBoundingClientRect(); const bar = el.querySelector(".note-bar")?.getBoundingClientRect(); return { cls: el.className, top: Math.round(r.top), barTop: bar ? Math.round(bar.top) : null }; });
  if (!(await p.$(".player-sticky .player-video, .player-sticky .embed-box"))) { ok(false, `${w}x${h} 页面上没有视频（需要导入一个视频）`); await p.close(); continue; }
  const s0 = await st();
  ok(s0.barTop !== null && s0.barTop >= -1 && s0.barTop < h, `${w}x${h} 翻到底「记一下」条仍在屏幕上 (bar top ${s0.barTop})`);
  // 记一下 while scrolled down
  await p.click(".note-btn"); await p.waitForTimeout(300);
  const ta = await p.evaluate(() => { const t = document.querySelector(".nc-body"); if (!t) return null; const r = t.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, focused: document.activeElement === t }; });
  ok(ta && ta.top >= 0 && ta.bottom <= h + 1, `${w}x${h} 翻到底点「记一下」，输入框在屏幕内 ${ta ? Math.round(ta.top) + "-" + Math.round(ta.bottom) : "无"}`);
  await p.keyboard.press("Escape"); await p.waitForTimeout(200);
  const closeBtn = await p.$(".note-composer button:has-text('取消'), .note-composer [aria-label='关闭']");
  if (await p.$(".nc-body")) { if (closeBtn) await closeBtn.click(); await p.waitForTimeout(200); }
  ok(!(await p.$(".nc-body")), `${w}x${h} 关掉输入框`);
  if (h > 560) {
    // pin toggle
    await bottom();
    await p.click(".note-pin"); await p.waitForTimeout(300);
    const s1 = await st();
    ok(s1.cls.includes("pinned") && s1.top >= -1, `${w}x${h} 点 📌 后视频固定在上方 (top ${s1.top})`);
    await p.reload({ waitUntil: "networkidle" }); await bottom();
    ok((await st()).cls.includes("pinned"), `${w}x${h} 刷新后仍记得固定`);
    await p.click(".note-pin"); await p.waitForTimeout(200); await bottom();
    const s2 = await st();
    ok(!s2.cls.includes("pinned") && s2.top < -10, `${w}x${h} 取消固定后视频随页面滚走 (top ${s2.top})`);
  } else ok(!(await p.isVisible(".note-pin")), `${w}x${h} 矮屏不显示固定开关`);
  // jump from a time chip reveals the player
  await bottom();
  const chip = await p.$(".ep-learn .time-chip");
  if (chip && await chip.isVisible()) {
    await chip.click(); await p.waitForTimeout(900);
    const r = await p.evaluate(() => { const v = document.querySelector(".player-sticky .player-video, .player-sticky .embed-box")?.getBoundingClientRect(); return v ? { top: Math.round(v.top), bottom: Math.round(v.bottom) } : { top: -9999 }; });
    ok(r.top >= -2 && r.top < h * 0.6, `${w}x${h} 点「▶ 00:00」跳转后视频回到屏幕上 (top ${r.top})`);
  } else console.log(`- ${w}x${h} 学习时间按钮不在当前标签，跳过`);
  await p.close();
}
await b.close(); console.log(fail ? `${fail} 项失败` : "全部通过"); process.exit(fail ? 1 : 0);
