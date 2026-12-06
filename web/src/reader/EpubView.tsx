import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react'
import { probe } from './find'
import { boxOf, describe, resolve } from './anchor'
import { COLORS } from './annotations'
import { fontOf, ReaderPrefs, themeOf } from './prefs'
import { DrawnRecord, EpubTocItem, ReaderViewHandle, Relocation, SearchHit, Selected, Target, TocItem } from './types'
// @ts-ignore vendored ES module without types
import { Overlayer } from '../vendor/foliate-js/overlayer.js'

/**
 * 原版 EPUB through foliate-js (vendored, see web/src/vendor/foliate-js/README.md): the book's own HTML and
 * images, re-flowed into pages or a scroll, in the reader's font, size, leading and colours. Positions are EPUB
 * CFIs, the standard way to point into an EPUB.
 */

interface FoliateView extends HTMLElement {
  open(book: string | Blob): Promise<void>
  init(o: { lastLocation?: string | null; showTextStart?: boolean }): Promise<void>
  goTo(target: string | number): Promise<unknown>
  goToFraction(f: number): Promise<void>
  next(): Promise<void>
  prev(): Promise<void>
  search(o: { query: string; index?: number; matchCase?: boolean; matchDiacritics?: boolean; matchWholeWords?: boolean }): AsyncGenerator<any>
  clearSearch(): void
  close?(): void
  getCFI(index: number, range: Range): string
  addAnnotation(a: { value: string } & Record<string, unknown>): Promise<unknown>
  deleteAnnotation(a: { value: string }): Promise<unknown>
  book: {
    toc?: EpubTocItem[]; metadata?: { title?: unknown; language?: unknown }; sections: { id: string }[]
    transformTarget?: EventTarget
  }
  renderer: HTMLElement & { setStyles?(css: string): void; next(): Promise<void>; prev(): Promise<void> }
}

interface Props {
  url: string
  toc: TocItem[]                 // the server's chapters; chapter.locator is the EPUB document it opens at
  prefs: ReaderPrefs
  initial: Target | null
  onRelocate: (r: Relocation) => void
  onReady: (info: { toc: EpubTocItem[] }) => void
  onError: (message: string) => void
  onTap?: (zone: 'left' | 'center' | 'right') => void
  onKey?: (e: KeyboardEvent) => void
  records?: DrawnRecord[]
  onSelect?: (s: Selected | null) => void
  onOpenRecord?: (id: DrawnRecord['id'], rect: DOMRect) => void
}

const COLOR_CSS = Object.fromEntries(COLORS.map(c => [c.id, c.css]))
/** Screen coordinates of a rectangle inside a book iframe. */
function onScreen(doc: Document, r: DOMRect) {
  const f = (doc.defaultView?.frameElement as HTMLElement | null)?.getBoundingClientRect()
  return new DOMRect(r.x + (f?.left ?? 0), r.y + (f?.top ?? 0), r.width, r.height)
}

/**
 * EPUBs may carry JavaScript. foliate-js has to give its iframes allow-scripts + allow-same-origin (WebKit bug
 * 218086), so a script in a book would run with this site's cookies. Its README asks for a CSP; we put one into
 * every (X)HTML/SVG document of the book before it is shown (a <meta> CSP is honoured by every browser), and
 * never load the book's own script files at all.
 */
const BOOK_CSP = "script-src 'none'; object-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'"
const XHTML_NS = 'http://www.w3.org/1999/xhtml'
/** A document of the book with nothing in it that can run: <script> elements and on… handler attributes
 * removed, javascript: links neutralised, and (for (X)HTML) a CSP <meta> as the first thing in <head> as a
 * second lock. Parsed, never pattern-matched, so comments or odd markup can't hide anything. */
// elements that run or embed code, or change where links point; SVG animation can set href to javascript:
const DROP = new Set(['script', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet', 'base', 'portal',
  'animate', 'set', 'animatemotion', 'animatetransform', 'handler', 'listener'])
const URL_ATTRS = new Set(['href', 'src', 'action', 'formaction', 'data', 'poster', 'background', 'srcset', 'xlink:href', 'codebase', 'cite', 'longdesc'])
/** Links the book may keep: relative, #fragment, and http(s)/mailto/blob (foliate's own)/data images. Tabs,
 * newlines and control characters are dropped first, as the browser does inside a URL scheme. */
function safeUrl(v: string): boolean {
  const u = v.replace(/[\u0000-\u0020\u007f-\u009f]/g, '').toLowerCase()
  const scheme = /^([a-z][a-z0-9+.-]*):/.exec(u)?.[1]
  // data:image/… is shown as an image (an SVG image runs no script); a frame that could run it is removed
  return !scheme || ['http', 'https', 'mailto', 'tel', 'blob'].includes(scheme) || u.startsWith('data:image/')
}
export function lockDocument(text: string, type: string): string {
  const xml = /xml|svg/i.test(type)
  let doc = new DOMParser().parseFromString(text, (xml ? (/svg/i.test(type) ? 'image/svg+xml' : 'application/xhtml+xml') : 'text/html') as DOMParserSupportedType)
  if (xml && doc.getElementsByTagName('parsererror').length) doc = new DOMParser().parseFromString(text, 'text/html')
  // processing instructions go too: <?xml-stylesheet type="text/xsl"?> could run an XSLT that writes script
  for (const n of Array.from(doc.childNodes)) if (n.nodeType === Node.PROCESSING_INSTRUCTION_NODE) n.remove()
  const isHtml = doc.documentElement.namespaceURI === XHTML_NS || doc instanceof HTMLDocument
  for (const el of Array.from(doc.getElementsByTagName('*'))) {
    if (DROP.has(el.localName.toLowerCase())) { el.remove(); continue }
    if (el.localName.toLowerCase() === 'meta' && /refresh/i.test(el.getAttribute('http-equiv') ?? '')) { el.remove(); continue }
    for (const at of Array.from(el.attributes)) {
      const n = at.localName.toLowerCase()
      if (n.startsWith('on') || (URL_ATTRS.has(n) && !safeUrl(at.value))) el.removeAttributeNode(at)
    }
  }
  if (isHtml) {
    const ns = doc.documentElement.namespaceURI || XHTML_NS
    let head: Element | undefined = doc.getElementsByTagName('head')[0]
    if (!head) { head = doc.createElementNS(ns, 'head'); doc.documentElement.insertBefore(head, doc.documentElement.firstChild) }
    const meta = doc.createElementNS(ns, 'meta')
    meta.setAttribute('http-equiv', 'Content-Security-Policy')
    meta.setAttribute('content', BOOK_CSP)
    head.insertBefore(meta, head.firstChild)
  }
  if (doc instanceof HTMLDocument && !xml) return '<!DOCTYPE html>\n' + doc.documentElement.outerHTML
  return new XMLSerializer().serializeToString(doc)
}
const PASSIVE = /^(image\/(?!svg)|audio\/|video\/|font\/|application\/(x-)?font|application\/vnd\.ms-opentype|text\/css$)/
function guard(book: FoliateView['book']) {
  const t = book.transformTarget
  if (!t) throw new Error('无法安全打开这本书（阅读器缺少内容过滤）')
  t.addEventListener('load', ((e: CustomEvent) => { if (e.detail.isScript) e.detail.allow = false }) as EventListener)
  t.addEventListener('data', ((e: CustomEvent) => {
    // allowlist: passive media pass as they are; everything else (whatever type the book claims: text/xsl,
    // application/xml, none…) is parsed, locked and given a type we chose, so no declared type can sneak a
    // renderable document past the lock
    const d = e.detail
    const type = String(d.type ?? '').toLowerCase().trim()
    if (PASSIVE.test(type)) return
    const svg = type === 'image/svg+xml'
    d.data = Promise.resolve(d.data)
      .then(async (x: unknown) => lockDocument(typeof x === 'string' ? x : x instanceof Blob ? await x.text() : '', svg ? type : 'application/xhtml+xml'))
      .catch(() => '')
    d.type = Promise.resolve(d.data).then((out: string) => svg ? 'image/svg+xml' : out.startsWith('<!DOCTYPE html>') ? 'text/html' : 'application/xhtml+xml')
  }) as EventListener)
}

/** The reader's own web fonts (Noto Serif SC slices), for the book's iframes, which don't see the page's
 * @font-face rules. Font URLs are made absolute: inside a blob: document "/assets/…" resolves to nothing. */
let faces: string | null = null
function fontFaces(): string {
  if (faces != null) return faces
  const out: string[] = []
  for (const sheet of Array.from(document.styleSheets)) {
    let rules: CSSRuleList
    try { rules = sheet.cssRules } catch { continue }
    for (const r of Array.from(rules))
      if (r instanceof CSSFontFaceRule && /Noto Serif SC/.test(r.style.getPropertyValue('font-family')) && r.style.getPropertyValue('font-weight') !== '700')
        out.push(r.cssText.replace(/url\((['"]?)\//g, `url($1${location.origin}/`))
  }
  return (faces = out.join('\n'))
}

function css(p: ReaderPrefs) {
  const t = themeOf(p)
  return `${fontFaces()}
    html { color-scheme: ${t.dark ? 'dark' : 'light'}; }
    html, body { background: transparent !important; color: ${t.fg} !important; }
    body * { color: inherit; background-color: transparent; }
    a:link, a:visited { color: ${t.dark ? '#93caa8' : '#2f6b4f'} !important; }
    html { font-size: ${p.fontSize}px !important; }
    body, p, li, blockquote, dd, div { font-family: ${fontOf(p).stack} !important; }
    p, li, blockquote, dd {
      line-height: ${p.lineHeight} !important;
      text-align: ${p.justify ? 'justify' : 'start'};
      margin-top: 0 !important; margin-bottom: ${p.paraSpacing}em !important;
      hanging-punctuation: allow-end last; widows: 2; orphans: 2;
    }
    h1, h2, h3, h4 { line-height: 1.4 !important; }
    img, svg { max-width: 100%; height: auto; ${t.dark ? 'filter: brightness(.85);' : ''} }
    pre { white-space: pre-wrap !important; }
    ::selection { background: ${t.dark ? 'rgba(147,202,168,.35)' : 'rgba(47,107,79,.22)'}; }
  `
}

export const EpubView = forwardRef<ReaderViewHandle & { search(q: string): Promise<SearchHit[]> }, Props>(function EpubView(p, ref) {
  const host = useRef<HTMLDivElement>(null)
  const view = useRef<FoliateView | null>(null)
  const cb = useRef(p)
  cb.current = p
  const docs = useRef(new Map<number, Document>())                         // the sections loaded now
  const drawn = useRef(new Map<string, DrawnRecord['id']>())               // CFI drawn → record
  const pendingTap = useRef(0)   // a tap waits a moment: if it was on a highlight, it opens that instead

  /** Draws the records of one loaded section. Found again by their words (robust to a re-imported book), the
   *  CFI saved with them is the fallback. */
  const drawSection = (index: number) => {
    const v = view.current, doc = docs.current.get(index), sec = v?.book.sections[index]
    if (!v || !doc || !sec || !doc.body) return
    for (const a of cb.current.records ?? []) {
      if (a.href !== sec.id) continue
      const own = a.anchor.view === 'original' && a.anchor.href === sec.id
      let value: string | undefined
      try {
        const r = a.anchor.quote ? resolve(own ? a.anchor : { quote: a.anchor.quote }, doc.body) : null
        value = r ? v.getCFI(index, r) : own ? a.anchor.cfi : undefined
      } catch { value = undefined }
      if (!value) continue
      drawn.current.set(value, a.id)
      v.addAnnotation({ value, kind: a.kind, color: a.color }).catch(() => {})
    }
  }
  const redraw = () => {
    const v = view.current
    if (!v) return
    const old = Array.from(drawn.current.keys())
    drawn.current.clear()
    for (const i of docs.current.keys()) drawSection(i)
    for (const value of old) if (!drawn.current.has(value)) v.deleteAnnotation({ value }).catch(() => {})
  }

  useEffect(() => {
    let dead = false
    let el: FoliateView | null = null
    ;(async () => {
      try {
        // @ts-ignore vendored ES module without types
        await import('../vendor/foliate-js/view.js')
        if (dead || !host.current) return
        el = document.createElement('foliate-view') as FoliateView
        el.className = 'rd-epub-view'
        host.current.appendChild(el)
        view.current = el
        const res = await fetch(p.url, { credentials: 'same-origin' })
        if (!res.ok) throw new Error(`下载失败（${res.status}）`)
        const blob = await res.blob()
        await el.open(new File([blob], 'book.epub', { type: 'application/epub+zip' }))
        if (dead) return
        guard(el.book)
        applyPrefs(el, cb.current.prefs)
        el.addEventListener('relocate', ((e: CustomEvent) => {
          const d = e.detail
          const frac: number = d.fraction ?? 0
          const loc = d.location
          const href = el?.book.sections[d.section?.current ?? -1]?.id
          const ch = href ? cb.current.toc.find(c => c.locator === href) ?? null : null
          cb.current.onRelocate({
            locator: { view: 'original', cfi: d.cfi, href: d.tocItem?.href, fraction: Math.round(frac * 10000) / 10000, text: d.range?.toString?.().replace(/\s+/g, ' ').trim().slice(0, 60) || undefined },
            progression: frac,
            chapterId: ch?.id ?? null,
            byReader: d.reason === 'snap' || d.reason === 'page' || d.reason === 'scroll',
            label: `${d.tocItem?.label ? d.tocItem.label + ' · ' : ''}${Math.round(frac * 100)}%`,
            chapterLeft: loc && loc.total ? `位置 ${loc.current + 1} / ${loc.total}` : null,
          })
        }) as EventListener)
        el.addEventListener('draw-annotation', ((e: CustomEvent) => {
          const { draw, annotation } = e.detail
          const color = COLOR_CSS[annotation.color] ?? '#b08a2e'
          if (annotation.kind === 'highlight') draw(Overlayer.highlight, { color })
          else draw(Overlayer.underline, { color, width: 2 })
        }) as EventListener)
        el.addEventListener('create-overlay', ((e: CustomEvent) => drawSection(e.detail.index)) as EventListener)
        el.addEventListener('show-annotation', ((e: CustomEvent) => {
          const { value, index, range } = e.detail
          const id = drawn.current.get(value), doc = docs.current.get(index)
          const box = range && boxOf(range)
          if (id != null && doc && box) { window.clearTimeout(pendingTap.current); cb.current.onOpenRecord?.(id, onScreen(doc, box)) }
        }) as EventListener)
        el.addEventListener('load', ((e: CustomEvent) => {
          const doc: Document = e.detail.doc
          const index: number = e.detail.index
          for (const [i, d] of Array.from(docs.current)) if (!d.defaultView) docs.current.delete(i)   // unloaded
          docs.current.set(index, doc)
          // a selection in the book becomes a record the same way as in the other views
          let t = 0
          const check = () => {
            const s = doc.getSelection()
            if (!s || s.isCollapsed || !s.rangeCount) { cb.current.onSelect?.(null); return }
            const r = s.getRangeAt(0)
            const d = describe(r, doc.body), box = boxOf(r)
            if (!d || !box) return
            const href = el?.book.sections[index]?.id
            let cfi: string | undefined
            try { cfi = el?.getCFI(index, r) } catch { /* a selection foliate can't express */ }
            cb.current.onSelect?.({ anchor: { view: 'original', href, cfi, ...d }, quote: d.quote.exact, page: null, rect: onScreen(doc, box) })
          }
          doc.addEventListener('selectionchange', () => { window.clearTimeout(t); t = window.setTimeout(check, 350) })
          doc.addEventListener('pointerup', () => { window.clearTimeout(t); t = window.setTimeout(check, 30) })
          doc.addEventListener('keydown', ev => cb.current.onKey?.(ev))
          doc.addEventListener('click', ev => {
            if (!cb.current.onTap || doc.getSelection()?.toString()) return
            if ((ev.target as Element).closest?.('a')) return
            // the iframe can be wider than the screen (paginated columns): use where the tap is on screen
            const frame = doc.defaultView?.frameElement as HTMLElement | null
            const left = frame ? frame.getBoundingClientRect().left : 0
            const rel = (left + (ev as MouseEvent).clientX) / window.innerWidth
            // foliate tells about a tapped highlight right after this handler (its own click listener)
            window.clearTimeout(pendingTap.current)
            pendingTap.current = window.setTimeout(() => cb.current.onTap?.(rel < 0.3 ? 'left' : rel > 0.7 ? 'right' : 'center'), 0)
          })
        }) as EventListener)
        const t = cb.current.initial
        await el.init({ lastLocation: t?.cfi ?? null, showTextStart: !t?.cfi })
        if (!t?.cfi && t?.href) {
          await el.goTo(t.href)
          const q = t.query ?? t.near ?? (t.page ? await pageStart(cb.current.url, t.page) : null)
          if (q) await seek(el, q, el.book.sections.findIndex(x => x.id === t.href), !!t.query)
        }
        else if (!t?.cfi && t?.fraction != null) await el.goToFraction(t.fraction)
        cb.current.onReady({ toc: el.book.toc ?? [] })
      } catch (e: any) {
        if (!dead) cb.current.onError(`EPUB 打开失败：${e?.message ?? e}`)
      }
    })()
    return () => {
      dead = true
      try { el?.close?.() } catch { /* still opening */ }
      el?.remove(); view.current = null
    }
  }, [p.url])

  useEffect(() => { if (view.current?.renderer) applyPrefs(view.current, p.prefs) }, [p.prefs])
  useEffect(() => { redraw() }, [p.records])  // eslint-disable-line react-hooks/exhaustive-deps

  useImperativeHandle(ref, () => ({
    goTo: (t: Target) => {
      const v = view.current
      if (!v) return
      if (t.cfi) v.goTo(t.cfi)
      else if (t.href) v.goTo(t.href).then(async () => {
        const q = t.query ?? t.near ?? (t.page ? await pageStart(p.url, t.page) : null)
        if (q) seek(v, q, v.book.sections.findIndex(x => x.id === t.href), !!t.query)
      })
      else if (t.fraction != null) v.goToFraction(t.fraction)
    },
    next: () => { view.current?.next() },
    prev: () => { view.current?.prev() },
    search: async (q: string) => {
      const v = view.current
      if (!v || !q.trim()) return []
      const hits: SearchHit[] = []
      for await (const r of v.search({ query: q })) {
        if (r === 'done') break
        for (const s of r.subitems ?? []) {
          if (hits.length >= 300) break
          hits.push({ page: 0, locator: null, chapter_id: null, chapter: r.label ?? null, cfi: s.cfi,
            match: s.excerpt?.match ?? q, before: s.excerpt?.pre ?? '', after: s.excerpt?.post ?? '' })
        }
      }
      return hits
    },
  }), [])

  return <div ref={host} className="rd-epub" />
})

function applyPrefs(el: FoliateView, p: ReaderPrefs) {
  const r = el.renderer
  r.setAttribute('flow', p.epubFlow)
  r.setAttribute('margin', `${Math.max(24, p.margin + 16)}px`)
  r.setAttribute('gap', '6%')
  r.setAttribute('max-inline-size', `${p.width}px`)
  r.setAttribute('max-column-count', p.width >= 1000 ? '2' : '1')
  r.setStyles?.(css(p))
}

/** The first words of a text page (an EPUB document is cut into several), to find where that page starts in
 * the document. */
async function pageStart(fileUrl: string, page: number): Promise<string | null> {
  try {
    const r = await fetch(fileUrl.replace(/\/file$/, `/text?start=${page}&end=${page}`), { credentials: 'same-origin' })
    if (!r.ok) return null
    const md: string = (await r.json()).pages?.[0]?.markdown ?? ''
    const line = md.split('\n').map(l => l.replace(/^(#{1,6} |- )/, '').replace(/\\(.)/g, '$1').trim())
      .find(l => l && !l.startsWith('[图'))
    return line ? probe(line) : null
  } catch { return null }
}

async function seek(v: FoliateView, q: string, index: number, mark = false) {
  // the first match inside the document just opened; a search hit stays marked for a moment, a remembered
  // place (switching views) is not marked at all
  for await (const r of v.search({ query: q, ...(index >= 0 ? { index } : {}) })) {
    if (r === 'done') break
    const cfi = r.cfi ?? r.subitems?.[0]?.cfi
    if (cfi) { await v.goTo(cfi); break }
  }
  if (mark) window.setTimeout(() => v.clearSearch(), 2500)
  else v.clearSearch()
}
