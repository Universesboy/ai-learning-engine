Vendored from https://github.com/johnfactotum/foliate-js at commit 78914ae (2026-05-01), MIT (see LICENSE).
The author recommends vendoring a fixed commit because the API is not stable; the npm package named
"foliate-js" is a third-party publish and is not used. Only the EPUB-related modules are copied; pdf.js is a
stub (PDFs use the app's own pdf.js viewer). Upgrade = copy a newer commit in a separate PR and re-run the
reader's Playwright checks.
