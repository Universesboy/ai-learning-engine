import { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { getDocument, GlobalWorkerOptions, PDFDataRangeTransport, RenderingCancelledException, TextLayer } from 'pdfjs-dist'
import type { PDFDocumentProxy, PDFPageProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { findRange, flashRange, pageScroll } from './find'
import { ReaderPrefs } from './prefs'
import { ReaderViewHandle, Relocation, Target, TocItem } from './types'

GlobalWorkerOptions.workerSrc = workerUrl

/**
 * 原版 PDF: the printed pages, drawn by pdf.js, with its invisible text layer on top so text can be selected
 * and searched. Built for very long books (4440 pages): the file is fetched in 256 KB ranges as pages are
 * needed, page boxes are laid out from the first page's size and corrected when a page loads, and only the
 * pages on screen plus two on each side hold a canvas.
 */

const GAP = 14
const OVERSCAN = 2
const MAX_CANVAS_PIXELS = 4096 * 4096  // iOS Safari drops canvases above ~16.7 MP

/**
 * Fetches the file in pieces with HTTP Range. Needed because the cloud app streams responses without a
 * Content-Length, and pdf.js only uses ranges when the first response has one: it would download the whole book
 * (40 MB for a 4440-page PDF) before showing page 1. The size comes from the server's book metadata.
 */
class RangeTransport extends PDFDataRangeTransport {
  private stopped = false
  constructor(private url: string, size: number) { super(size, null) }
  requestDataRange(begin: number, end: number) {
    const get = (attempt: number): Promise<void> => fetch(this.url, { headers: { Range: `bytes=${begin}-${end - 1}` }, credentials: 'same-origin' })
      .then(r => { if (r.status !== 206) throw new Error(`HTTP ${r.status}`); return r.arrayBuffer() })
      .then(b => { if (!this.stopped) this.onDataRange(begin, new Uint8Array(b)) })
      .catch(e => { if (!this.stopped && attempt < 3) return new Promise(res => setTimeout(res, 800 * (attempt + 1))).then(() => get(attempt + 1)); throw e })
    get(0).catch(() => { /* pdf.js shows the page as failed; scrolling back retries */ })
  }
  abort() { this.stopped = true }
}

interface Props {
  url: string
  size?: number | null           // bytes, from the reader metadata: lets pdf.js fetch only the pages it needs
  prefs: ReaderPrefs
  dark: boolean
  toc: TocItem[]
  initial: Target | null
  onRelocate: (r: Relocation) => void
  onReady: (info: { pages: number }) => void
  onError: (message: string) => void
  onTap?: (zone: 'left' | 'center' | 'right') => void
}

interface Size { w: number; h: number }

export const PdfView = forwardRef<ReaderViewHandle, Props>(function PdfView(p, ref) {
  const scroller = useRef<HTMLDivElement>(null)
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null)
  const [base, setBase] = useState<Size | null>(null)
  const sizes = useRef(new Map<number, Size>())
  const [sizeTick, setSizeTick] = useState(0)
  const [box, setBox] = useState({ w: 0, h: 0 })
  const [range, setRange] = useState<[number, number]>([1, 1])
  const pendingFlash = useRef<{ page: number; query: string } | null>(null)
  const initialDone = useRef(false)
  const current = useRef(1)
  const relocate = useRef(p.onRelocate)
  relocate.current = p.onRelocate

  // open the document
  useEffect(() => {
    let dead = false
    const task = getDocument({
      ...(p.size ? { range: new RangeTransport(p.url, p.size), length: p.size } : { url: p.url }),
      rangeChunkSize: 262144, disableAutoFetch: true, disableStream: true,
      cMapUrl: '/pdfjs/cmaps/', cMapPacked: true, standardFontDataUrl: '/pdfjs/standard_fonts/', wasmUrl: '/pdfjs/wasm/',
      withCredentials: true,
    })
    task.promise.then(async d => {
      if (dead) return
      const first = await d.getPage(1)
      const v = first.getViewport({ scale: 1 })
      sizes.current.set(1, { w: v.width, h: v.height })
      setBase({ w: v.width, h: v.height })
      setDoc(d)
      p.onReady({ pages: d.numPages })
    }).catch(e => {
      if (!dead) p.onError(e?.name === 'PasswordException' ? '这个 PDF 有密码保护，无法打开。' : `PDF 打开失败：${e?.message ?? e}`)
    })
    return () => { dead = true; task.destroy() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [p.url])

  // container size
  useLayoutEffect(() => {
    const el = scroller.current
    if (!el) return
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }))
    ro.observe(el)
    setBox({ w: el.clientWidth, h: el.clientHeight })
    return () => ro.disconnect()
  }, [])

  const n = doc?.numPages ?? 0
  const scale = useMemo(() => {
    if (!base || !box.w) return 1
    const pad = box.w < 640 ? 8 : 32
    const fitW = (box.w - pad * 2) / base.w
    const fit = p.prefs.pdfFit === 'page' ? Math.min(fitW, (box.h - GAP * 2) / base.h) : Math.min(fitW, 1100 / base.w)
    return fit * p.prefs.pdfZoom
  }, [base, box, p.prefs.pdfFit, p.prefs.pdfZoom])

  // page tops at the current scale (prefix sums; a page not loaded yet is assumed to be the first page's size)
  const tops = useMemo(() => {
    const t = new Float64Array(n + 2)
    let y = GAP
    for (let i = 1; i <= n; i++) {
      t[i] = y
      y += (sizes.current.get(i)?.h ?? base?.h ?? 800) * scale + GAP
    }
    t[n + 1] = y
    return t
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [n, scale, base, sizeTick])

  const pageAt = useCallback((y: number) => {
    let lo = 1, hi = Math.max(1, n)
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1
      if (tops[mid] <= y) lo = mid; else hi = mid - 1
    }
    return lo
  }, [tops, n])

  const report = useCallback(() => {
    const el = scroller.current
    if (!el || !n) return
    const probe = el.scrollTop + el.clientHeight * 0.3
    const page = pageAt(probe)
    const h = tops[page + 1] - tops[page] - GAP
    const offset = Math.min(1, Math.max(0, (el.scrollTop - tops[page]) / Math.max(1, h)))
    current.current = page
    const ch = p.toc.find(c => c.page_start <= page && page <= c.page_end) ?? null
    const left = ch ? ch.page_end - page : null
    relocate.current({
      locator: { view: 'original', page, offset: Math.round(offset * 1000) / 1000 },
      progression: n ? (page - 1 + offset) / n : 0,
      chapterId: ch?.id ?? null,
      label: `第 ${page} / ${n} 页`,
      chapterLeft: left == null ? null : left === 0 ? '本章最后一页' : `本章还剩 ${left} 页`,
    })
  }, [n, pageAt, tops, p.toc])

  const updateRange = useCallback(() => {
    const el = scroller.current
    if (!el || !n) return
    const a = pageAt(el.scrollTop), b = pageAt(el.scrollTop + el.clientHeight)
    setRange(r => {
      const next: [number, number] = [Math.max(1, a - OVERSCAN), Math.min(n, b + OVERSCAN)]
      return r[0] === next[0] && r[1] === next[1] ? r : next
    })
  }, [n, pageAt])

  const goTo = useCallback((t: Target) => {
    const el = scroller.current
    if (!el || !n) return
    let page = t.page ?? (t.chapterId != null ? p.toc.find(c => c.id === t.chapterId)?.page_start : undefined)
      ?? (t.fraction != null ? Math.floor(t.fraction * n) + 1 : undefined) ?? 1
    page = Math.min(n, Math.max(1, page))
    const h = tops[page + 1] - tops[page] - GAP
    el.scrollTop = tops[page] + (t.offset ?? 0) * h - (t.offset ? 0 : GAP / 2)
    if (t.query) pendingFlash.current = { page, query: t.query }
    updateRange()
    report()
  }, [n, tops, p.toc, updateRange, report])

  // keep the reading position when the scale changes (zoom, rotate, window resize)
  const anchor = useRef<{ page: number; offset: number } | null>(null)
  useLayoutEffect(() => {
    const el = scroller.current
    if (!el || !n) return
    if (anchor.current) {
      const { page, offset } = anchor.current
      const h = tops[page + 1] - tops[page] - GAP
      el.scrollTop = tops[page] + offset * h
    }
    updateRange()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scale])

  // first position once the document is laid out
  useEffect(() => {
    if (!doc || !base || !box.w || initialDone.current) return
    initialDone.current = true
    goTo(p.initial ?? { page: 1 })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc, base, box.w])

  const onScroll = useCallback(() => {
    const el = scroller.current
    if (!el || !n) return
    const page = pageAt(el.scrollTop + el.clientHeight * 0.3)
    const h = tops[page + 1] - tops[page] - GAP
    anchor.current = { page, offset: (el.scrollTop - tops[page]) / Math.max(1, h) }
    updateRange()
    report()
  }, [n, pageAt, tops, updateRange, report])

  // a loaded page with another size than assumed: re-lay out, keeping the page being read in place
  const onSize = useCallback((page: number, s: Size) => {
    const old = sizes.current.get(page)
    if (old && Math.abs(old.h - s.h) < 0.5 && Math.abs(old.w - s.w) < 0.5) return
    sizes.current.set(page, s)
    setSizeTick(t => t + 1)
  }, [])
  useLayoutEffect(() => {
    const el = scroller.current
    if (!el || !anchor.current) return
    const { page, offset } = anchor.current
    const h = tops[page + 1] - tops[page] - GAP
    const want = tops[page] + offset * h
    if (Math.abs(el.scrollTop - want) > 1) el.scrollTop = want
  }, [sizeTick, tops])

  const onTextReady = useCallback((page: number, layer: HTMLElement) => {
    const f = pendingFlash.current
    if (!f || f.page !== page) return
    pendingFlash.current = null
    const r = findRange(layer, f.query)
    const host = scroller.current
    if (r && host) {
      flashRange(r, host)
      const rect = r.getBoundingClientRect(), hb = host.getBoundingClientRect()
      if (rect.top < hb.top + 60 || rect.bottom > hb.bottom - 60) host.scrollTop += rect.top - hb.top - hb.height / 3
    }
  }, [])

  useImperativeHandle(ref, () => ({
    goTo,
    next: () => { if (scroller.current) pageScroll(scroller.current, 1) },
    prev: () => { if (scroller.current) pageScroll(scroller.current, -1) },
  }), [goTo])

  const onClick = (e: React.MouseEvent) => {
    if (!p.onTap || window.getSelection()?.toString()) return
    const x = e.clientX / window.innerWidth
    p.onTap(x < 0.3 ? 'left' : x > 0.7 ? 'right' : 'center')
  }

  const slots = []
  if (doc && base) {
    for (let i = range[0]; i <= range[1]; i++) {
      const s = sizes.current.get(i) ?? base
      slots.push(<PdfPage key={i} doc={doc} page={i} scale={scale} top={tops[i]} width={s.w * scale} height={s.h * scale}
        onSize={onSize} onTextReady={onTextReady} />)
    }
  }
  const tint = p.prefs.pdfTint ? (p.dark ? 'rd-pdf-invert' : p.prefs.theme === 'sepia' ? 'rd-pdf-sepia' : p.prefs.theme === 'green' ? 'rd-pdf-green' : '') : ''
  return (
    <div ref={scroller} className={`rd-pdf ${tint}`} onScroll={onScroll} onClick={onClick} tabIndex={-1} aria-label="PDF 页面">
      <div className="rd-pdf-track" style={{ height: n ? tops[n + 1] : '100%' }}>
        {slots}
      </div>
      {!doc && <div className="rd-loading">正在打开 PDF……</div>}
    </div>
  )
})

function PdfPage({ doc, page, scale, top, width, height, onSize, onTextReady }: {
  doc: PDFDocumentProxy; page: number; scale: number; top: number; width: number; height: number
  onSize: (page: number, s: Size) => void; onTextReady: (page: number, layer: HTMLElement) => void
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const textRef = useRef<HTMLDivElement>(null)
  const holder = useRef<HTMLDivElement>(null)
  const [state, setState] = useState<'loading' | 'done' | 'error'>('loading')
  useEffect(() => {
    let dead = false
    let pg: PDFPageProxy | null = null
    let renderTask: ReturnType<PDFPageProxy['render']> | null = null
    let textLayer: TextLayer | null = null
    // a short delay: pages flying past during a fast scroll are never fetched or drawn
    const t = window.setTimeout(async () => {
      try {
        pg = await doc.getPage(page)
        if (dead) return
        const v1 = pg.getViewport({ scale: 1 })
        onSize(page, { w: v1.width, h: v1.height })
        const viewport = pg.getViewport({ scale })
        const canvas = canvasRef.current!
        let ratio = Math.min(window.devicePixelRatio || 1, 2.5)
        if (viewport.width * viewport.height * ratio * ratio > MAX_CANVAS_PIXELS)
          ratio = Math.sqrt(MAX_CANVAS_PIXELS / (viewport.width * viewport.height))
        canvas.width = Math.floor(viewport.width * ratio)
        canvas.height = Math.floor(viewport.height * ratio)
        canvas.style.width = `${viewport.width}px`
        canvas.style.height = `${viewport.height}px`
        renderTask = pg.render({ canvas, viewport, transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined })
        await renderTask.promise
        if (dead) return
        const layerEl = textRef.current!
        layerEl.replaceChildren()
        holder.current?.style.setProperty('--total-scale-factor', String(scale))
        textLayer = new TextLayer({ textContentSource: pg.streamTextContent({ includeMarkedContent: true }), container: layerEl, viewport })
        await textLayer.render()
        if (dead) return
        const end = document.createElement('div')
        end.className = 'endOfContent'
        layerEl.appendChild(end)
        setState('done')
        onTextReady(page, layerEl)
      } catch (e) {
        if (!dead && !(e instanceof RenderingCancelledException)) setState('error')
      }
    }, 60)
    return () => {
      dead = true
      window.clearTimeout(t)
      renderTask?.cancel()
      textLayer?.cancel()
      pg?.cleanup()
      const c = canvasRef.current
      if (c) { c.width = 0; c.height = 0 }  // give the memory back at once (iOS keeps it otherwise)
    }
  }, [doc, page, scale, onSize, onTextReady])
  return (
    <div ref={holder} className="rd-pdf-page" data-page={page}
      style={{ top, width, height, ['--total-scale-factor' as string]: scale, ['--scale-round-x' as string]: '1px', ['--scale-round-y' as string]: '1px' }}>
      <canvas ref={canvasRef} aria-hidden="true" />
      <div ref={textRef} className="textLayer" />
      {state !== 'done' && <span className="rd-pdf-num">{state === 'error' ? `第 ${page} 页加载失败，滚动离开再回来可重试` : page}</span>}
    </div>
  )
}
