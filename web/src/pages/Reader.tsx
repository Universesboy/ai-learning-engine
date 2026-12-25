import { useTitle } from '../nav'
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useReaderPrefs, themeOf, THEMES, FONTS, WIDTHS, ReaderPrefs } from '../reader/prefs'
import { deviceLabel, pickStart, usePositionSaver } from '../reader/position'
import { probe } from '../reader/find'
import { DrawnRecord, EpubTocItem, Locator, ReaderMeta, ReaderViewHandle, Relocation, SavedPosition, SearchHit, Selected, Target, ViewKind } from '../reader/types'
import { TextView } from '../reader/TextView'
import { boxOf, describe } from '../reader/anchor'
import { AnnColor, AnnKind, Annotation, useAnnotations } from '../reader/annotations'
import { clearPaint, hitTest, locate, paint, Painted } from '../reader/highlights'
import { Draft, NoteSheet, NotesPanel, SelectionBar } from '../reader/NotesUI'
import { AiPanel, AiSelection, AiSource } from '../reader/AiPanel'
import { bookTitle } from '../title'
import { isSearchKey, openSearch } from '../search'

// pdf.js (~400 KB) and foliate-js load only for the books that need them
const PdfView = lazy(() => import('../reader/PdfView').then(m => ({ default: m.PdfView })))
const EpubView = lazy(() => import('../reader/EpubView').then(m => ({ default: m.EpubView })))
import '../reader.css'

/**
 * 原文阅读器. One shell for every format: top bar (back, title, contents, search, display, focus), the page,
 * and a bottom bar (progress, page or chapter, time left, previous / next). Three renderers sit inside:
 * pdf.js for 原版 PDF, foliate-js for EPUB, and the app's own typesetting for 文字版 and Markdown.
 * Keys: ← → / space turn pages, T contents, / search, A display, N records, F focus, Esc closes or leaves focus.
 * Selecting text offers highlights in five colours, 批注 / 想法 / 疑问 / 收藏; the records are drawn over the text
 * (never changing it) and listed in 本书记录.
 */

type Panel = 'toc' | 'search' | 'settings' | 'notes' | 'ai' | null

const I = (d: JSX.Element) => <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{d}</svg>
const Ic = {
  back: I(<path d="M15 5l-7 7 7 7" />),
  toc: I(<><path d="M4 6h16M4 12h10M4 18h13" /></>),
  search: I(<><circle cx="11" cy="11" r="6.5" /><path d="m20 20-4.2-4.2" /></>),
  type: I(<><path d="M4 19 9.5 5h1L16 19M6.3 14h7.4" /><path d="M17 19l2.5-6.5h.5L22.5 19M18 17h3.6" /></>),
  focus: I(<><path d="M4 9V5h4M20 9V5h-4M4 15v4h4M20 15v4h-4" /></>),
  prev: I(<path d="M15 6l-6 6 6 6" />),
  next: I(<path d="M9 6l6 6-6 6" />),
  close: I(<path d="M6 6l12 12M18 6 6 18" />),
  notes: I(<><path d="M6 3.5h9l3.5 3.5v13.5H6z" /><path d="M9 11h6.5M9 14.5h6.5M9 18h4" /></>),
  ai: I(<><path d="M12 3.5l1.9 4.6 4.6 1.9-4.6 1.9L12 16.5l-1.9-4.6L5.5 10l4.6-1.9z" /><path d="M18.5 15.5l.8 1.9 1.9.8-1.9.8-.8 1.9-.8-1.9-1.9-.8 1.9-.8z" /></>),
}

function useMeta(id: number) {
  const [meta, setMeta] = useState<ReaderMeta | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let stop = false
    const load = (attempt: number) => api<ReaderMeta>(`/books/${id}/reader`).then(m => { if (!stop) setMeta(m) }).catch(e => {
      // the cloud app sleeps when idle and takes a minute to wake: retry a few times before giving up
      if (stop) return
      if (attempt < 4 && (e.status === 0 || e.status === 502 || e.status === 503)) window.setTimeout(() => load(attempt + 1), 4000 * (attempt + 1))
      else setError(e.message)
    })
    load(0)
    return () => { stop = true }
  }, [id])
  return { meta, error }
}

export default function Reader() {
  const { id } = useParams()
  const bookId = Number(id)
  const [params, setParams] = useSearchParams()
  const nav = useNavigate()
  const loc = useLocation()
  const { meta, error } = useMeta(bookId)
  useTitle(bookTitle(meta?.book.title))
  const [prefs, setPrefs] = useReaderPrefs()
  const [panel, setPanel] = useState<Panel>(null)
  const [chrome, setChrome] = useState(true)
  const [reloc, setReloc] = useState<Relocation | null>(null)
  const [viewError, setViewError] = useState<string | null>(null)
  const [toast, setToast] = useState<{ text: string; action?: { label: string; run: () => void } } | null>(null)
  const [epubToc, setEpubToc] = useState<EpubTocItem[]>([])
  const [pdfPages, setPdfPages] = useState<number | null>(null)
  const viewRef = useRef<ReaderViewHandle & { search?: (q: string) => Promise<SearchHit[]> }>(null)
  const { save, lastLocalTime } = usePositionSaver(bookId)
  const theme = themeOf(prefs)
  const ann = useAnnotations({ bookId })
  const [sel, setSel] = useState<Selected | null>(null)
  const [tapped, setTapped] = useState<{ id: Annotation['id']; rect: DOMRect } | null>(null)
  const [sheet, setSheet] = useState<{ key: number; ref: Annotation['id'] | null; draft: (Draft & { sel: Selected }) | null } | null>(null)
  // the sheet being written: kept after it closes, so that words typed just before closing are still saved to it
  const sheetRef = useRef(sheet)
  if (sheet) sheetRef.current = sheet
  const sheetOpen = useRef<number | null>(null)
  sheetOpen.current = sheet?.key ?? null
  const stageRef = useRef<HTMLElement>(null)
  const painted = useRef<Painted[]>([])
  const [missing, setMissing] = useState<Set<Annotation['id']>>(() => new Set())
  const findAnn = (ref: Annotation['id'] | null | undefined) => (ref == null ? null : ann.items.find(x => x.id === ref || x.client_id === ref) ?? null)

  // which view: ?view=text|original, else the book's default; an original that fails falls back to text
  const [view, setView] = useState<ViewKind | null>(null)
  useEffect(() => {
    if (!meta) return
    const asked = (params.get('view') ?? (params.get('page') ? null : pickStart(bookId, meta.position)?.locator.view)) as ViewKind | null
    setView(asked && meta.views.includes(asked) ? asked : meta.default_view)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meta])

  // where to open: a page or search hit in the URL, else the newer of this device's and the server's position
  const start = useMemo<Target | null>(() => {
    if (!meta || !view) return null
    const page = Number(params.get('page')) || undefined
    const q = params.get('q') || undefined
    if (page) {
      const doc = meta.book.format === 'epub' && view === 'original' ? docOf(meta, page) : undefined
      return doc ? { href: doc, page, query: q } : { page, query: q }
    }
    const s = pickStart(bookId, meta.position)
    return s ? targetIn(view, s.locator, meta, meta.position?.progression ?? s.locator.fraction ?? 0, null) : null
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meta, view == null])
  // a link into the book (page numbers, search) is used once, so that a reload goes back to where reading got to
  // Looking something up (a citation, a search hit) is not reading on: the saved position stays where it was
  // until the reader moves on from there themselves, and they are offered the way back.
  // How: while a lookup is open, positions the view reports by itself (getting to the cited place, a font
  // change, a resize, switching 原版/文字版) are not saved; the first one after the reader moves (keys,
  // buttons, slider, taps, wheel or touch scrolling, a swipe or scroll inside the EPUB) is, and ends it.
  const lookup = useRef<{ userMoved: boolean } | null>(null)
  const userMove = useCallback(() => { if (lookup.current) lookup.current.userMoved = true }, [])
  const viewNow = useRef(view)
  viewNow.current = view
  useEffect(() => {
    if (!view || !meta || !(params.has('page') || params.has('q'))) return
    setParams(p => { const n = new URLSearchParams(p); n.delete('page'); n.delete('q'); return n }, { replace: true, state: loc.state })
    lookup.current = { userMoved: false }
    const s = pickStart(bookId, meta.position)
    if (s) setToast({
      text: '从引用打开，不会改动你的阅读进度',
      action: { label: '回到上次读到的地方', run: () => {
        lookup.current = null
        const v = viewNow.current
        if (v) viewRef.current?.goTo(targetIn(v, s.locator, meta, meta.position?.progression ?? 0, null))
      } },
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view == null])

  useEffect(() => {
    if (!meta?.position?.device || params.get('page')) return
    const s = pickStart(bookId, meta.position)
    if (s?.fromDevice && s.fromDevice !== deviceLabel()) setToast({ text: `已回到你在${s.fromDevice}上读到的位置` })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meta])

  // a newer position from another device while this tab was in the background: offer it, never jump by itself
  useEffect(() => {
    const onVis = async () => {
      if (document.visibilityState !== 'visible') return
      try {
        const pos = await api<SavedPosition | null>(`/books/${bookId}/position`)
        if (pos?.client_time && pos.client_time > lastLocalTime() && pos.device && pos.device !== deviceLabel()) {
          const l = pos.locator
          setToast({ text: `${pos.device}上读到了更后面（${Math.round(pos.progression * 100)}%）`,
            action: { label: '跳过去', run: () => viewRef.current?.goTo({ page: l.page, offset: l.offset, cfi: l.cfi, fraction: l.fraction }) } })
        }
      } catch { /* offline */ }
    }
    document.addEventListener('visibilitychange', onVis)
    return () => document.removeEventListener('visibilitychange', onVis)
  }, [bookId, lastLocalTime])

  useEffect(() => { if (!toast) return; const t = window.setTimeout(() => setToast(null), toast.action ? 9000 : 4000); return () => window.clearTimeout(t) }, [toast])

  const onRelocate = useCallback((r: Relocation) => {
    setReloc(r)
    if (lookup.current) {
      if (!lookup.current.userMoved && !r.byReader) return
      lookup.current = null
    }
    save(r)
  }, [save])

  const pendingStart = useRef<Target | null>(null)
  const switchView = (to: ViewKind) => {
    if (!meta || to === view) return
    setViewError(null)
    setView(to)
    setParams(p => { const n = new URLSearchParams(p); n.set('view', to); n.delete('page'); n.delete('q'); return n }, { replace: true, state: loc.state })
    pendingStart.current = reloc ? targetIn(to, reloc.locator, meta, reloc.progression, reloc.chapterId) : null
  }
  const initialFor = (v: ViewKind | null): Target | null => (pendingStart.current && v ? pendingStart.current : start)

  // keys
  const onKey = useCallback((e: KeyboardEvent) => {
    if (isSearchKey(e)) { e.preventDefault(); openSearch(); return }   // the EPUB page is a frame: its keys only come here
    const tag = (e.target as HTMLElement)?.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || e.metaKey || e.ctrlKey || e.altKey) return
    const v = viewRef.current
    switch (e.key) {
      case 'ArrowRight': case 'PageDown': if (!panel) { userMove(); v?.next(); e.preventDefault() } break
      case 'ArrowLeft': case 'PageUp': if (!panel) { userMove(); v?.prev(); e.preventDefault() } break
      case ' ': if (!panel) { userMove(); e.shiftKey ? v?.prev() : v?.next(); e.preventDefault() } break
      case 't': case 'T': setPanel(p => p === 'toc' ? null : 'toc'); break
      case '/': setPanel('search'); e.preventDefault(); break
      case 'a': case 'A': setPanel(p => p === 'settings' ? null : 'settings'); break
      case 'n': case 'N': setPanel(p => p === 'notes' ? null : 'notes'); break
      case 'i': case 'I': setPanel(p => p === 'ai' ? null : 'ai'); break
      case 'f': case 'F': setChrome(c => !c); setPanel(null); break
      case 'Escape': if (sel || tapped) { setSel(null); setTapped(null); window.getSelection()?.removeAllRanges() } else if (panel) setPanel(null); else if (!chrome) setChrome(true); break
    }
  }, [panel, chrome, userMove, sel, tapped])
  useEffect(() => { window.addEventListener('keydown', onKey); return () => window.removeEventListener('keydown', onKey) }, [onKey])

  const onTap = useCallback((zone: 'left' | 'center' | 'right') => {
    if (panel) { setPanel(null); return }
    if (zone === 'center' || !prefs.tapToTurn || window.innerWidth >= 900) { if (zone === 'center') setChrome(c => !c); return }
    userMove()
    zone === 'left' ? viewRef.current?.prev() : viewRef.current?.next()
  }, [panel, prefs.tapToTurn, userMove])

  // desktop focus mode: moving the pointer to the top or bottom edge brings the bars back
  useEffect(() => {
    if (chrome) return
    const onMove = (e: MouseEvent) => { if (e.clientY < 40 || e.clientY > window.innerHeight - 40) setChrome(true) }
    window.addEventListener('mousemove', onMove)
    return () => window.removeEventListener('mousemove', onMove)
  }, [chrome])

  // a search hit is a lookup too: the reading position stays until the reader reads on from there
  const look = (t: Target, what = '搜索结果') => {
    const back = reloc
    if (!lookup.current && back && meta) {
      setToast({ text: `跳到了${what}，阅读进度还在原处`, action: { label: '回到原处', run: () => {
        lookup.current = null
        const v = viewNow.current
        if (v) viewRef.current?.goTo(targetIn(v, back.locator, meta, back.progression, back.chapterId))
      } } })
    }
    lookup.current = { userMoved: false }
    viewRef.current?.goTo(t)
    if (window.innerWidth < 1100 || !prefs.showToc) setPanel(null)
  }
  const go = (t: Target) => { lookup.current = null; viewRef.current?.goTo(t); if (window.innerWidth < 1100 || !prefs.showToc) setPanel(null) }

  // ——— records ———
  const clearSel = () => { window.getSelection()?.removeAllRanges(); setSel(null) }
  // 问 AI: the selected passage (or a tapped record's) goes to the AI panel
  const [aiSel, setAiSel] = useState<AiSelection | null>(null)
  const askAi = () => {
    const cur = findAnn(tapped?.id)
    if (cur) setAiSel({ quote: cur.quote, page: cur.page ?? cur.anchor?.page ?? null, anchor: cur.anchor })
    else if (sel) { const f = fields(sel); setAiSel({ quote: f.quote, page: f.page, anchor: f.anchor }) }
    clearSel(); setTapped(null); setPanel('ai')
  }
  useEffect(() => { setAiSel(null) }, [bookId])
  const openAiSource = (s: AiSource, quote: string | null): boolean => {
    if (s.book_id !== bookId || !s.page) return false
    const q = (s.selected && quote ? quote : '').replace(/\s+/g, ' ').trim().slice(0, 30)
    look({ page: s.page, query: q || undefined, anywhere: true }, 'AI 引用的原文')
    return true
  }
  const fields = (s: Selected) => ({ anchor: s.anchor, quote: s.quote, page: s.page ?? (s.anchor.href && meta ? pageOfDoc(meta, s.anchor.href) : null), chapter_id: reloc?.chapterId ?? null })
  const onColor = (c: AnnColor) => {
    const cur = findAnn(tapped?.id)
    if (cur) { ann.update(cur.id, { color: c }); setTapped(null); return }
    if (sel) { ann.create({ kind: 'highlight', color: c, ...fields(sel) }); clearSel() }
  }
  const onKind = (k: AnnKind) => {
    if (!sel) return
    if (k === 'favorite') { ann.create({ kind: 'favorite', ...fields(sel) }); setToast({ text: '已收藏这段' }); clearSel(); return }
    if (k === 'question') {
      const a = ann.create({ kind: 'question', color: 'purple', ...fields(sel) })
      setSheet({ key: Date.now(), ref: a.id, draft: null }); clearSel(); return
    }
    setSheet({ key: Date.now(), ref: null, draft: { kind: k, quote: sel.quote, sel } }); clearSel()
  }
  const copy = (text: string) => {
    navigator.clipboard?.writeText(text).then(() => setToast({ text: '已复制' }), () => setToast({ text: '复制失败，请长按选择复制' }))
  }
  const del = (ref: Annotation['id']) => {
    const a = findAnn(ref)
    ann.remove(ref); setTapped(null); setSheet(null)
    if (a) setToast({ text: '已删除这条记录', action: { label: '撤销', run: () => {
      if (!ann.restore(a)) ann.create({ kind: a.kind, anchor: a.anchor, quote: a.quote, color: a.color, text: a.note?.body, tags: a.tags, page: a.page, chapter_id: a.chapter_id })
    } } })
  }
  const sheetText = (text: string) => {
    const s = sheetRef.current
    if (!s) return
    if (s.ref != null) { ann.update(s.ref, { text }); return }
    if (s.draft && text.trim()) {
      const a = ann.create({ kind: s.draft.kind, text, ...fields(s.draft.sel) })
      const next = { ...s, ref: a.id, draft: null }
      sheetRef.current = next
      if (sheetOpen.current === s.key) setSheet(next)
    }
  }
  const jump = (a: Annotation) => {
    if (!meta) return
    const q = a.quote.replace(/\s+/g, ' ').trim().slice(0, 30)
    const page = a.page ?? a.anchor?.page ?? undefined
    if (epubOriginal) {
      const href = a.anchor?.href ?? (page ? docOf(meta, page) : undefined)
      if (a.anchor?.cfi && a.anchor.view === 'original') look({ cfi: a.anchor.cfi }, '这条记录')
      else if (href) look({ href, query: q }, '这条记录')
    } else if (page) look({ page, query: q, anywhere: true }, '这条记录')   // made in another view it may sit a page off
    setSheet(null)
  }
  const addThought = () => {
    const page = reloc?.locator.page ?? null
    setSheet({ key: Date.now(), ref: null, draft: { kind: 'thought', quote: '', sel: { anchor: { view, page, chapter_id: reloc?.chapterId ?? null }, quote: '', page, rect: new DOMRect() } } })
  }
  const docked = window.matchMedia?.('(pointer: coarse)').matches || window.innerWidth < 700

  const epubOriginal = view === 'original' && meta?.book.format === 'epub'

  // a selection in the 文字版 or on a PDF page: anchored to the text of its page
  useEffect(() => {
    if (!view || epubOriginal) return
    let t = 0, down = false
    const check = () => {
      const s = window.getSelection()
      if (!s || s.isCollapsed || !s.rangeCount) { setSel(null); return }
      const r = s.getRangeAt(0)
      const stage = stageRef.current
      if (!stage || !stage.contains(r.commonAncestorContainer)) return
      const el = r.startContainer.nodeType === Node.ELEMENT_NODE ? r.startContainer as Element : r.startContainer.parentElement
      const holder = el?.closest<HTMLElement>('[data-page]')
      const root = holder?.matches('.rd-pdf-page') ? holder.querySelector('.textLayer') : holder
      if (!holder || !root) return
      const d = describe(r, root), rect = boxOf(r)
      if (!d || !rect) return
      const page = Number(holder.dataset.page)
      setTapped(null)
      setSel({ anchor: { view, page, ...d }, quote: d.quote.exact, page, rect })
    }
    const later = (ms: number) => { window.clearTimeout(t); t = window.setTimeout(check, ms) }
    const onSel = () => { if (!down) later(300) }
    const onDown = () => { down = true }
    const onUp = () => { down = false; later(30) }
    const onScroll = () => { setTapped(null); if (window.getSelection()?.isCollapsed === false) later(120) }
    document.addEventListener('selectionchange', onSel)
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('pointerup', onUp)
    document.addEventListener('pointercancel', onUp)
    const stage = stageRef.current
    stage?.addEventListener('scroll', onScroll, true)
    return () => {
      window.clearTimeout(t)
      document.removeEventListener('selectionchange', onSel)
      document.removeEventListener('pointerdown', onDown)
      document.removeEventListener('pointerup', onUp)
      document.removeEventListener('pointercancel', onUp)
      stage?.removeEventListener('scroll', onScroll, true)
    }
  }, [view, epubOriginal, !!meta])  // eslint-disable-line react-hooks/exhaustive-deps

  // drawing the records over the 文字版 / PDF text layer, again whenever pages come and go
  const activeId = tapped?.id ?? sheet?.ref ?? null
  const repaint = useCallback(() => {
    const stage = stageRef.current
    if (!stage || !view || epubOriginal) { painted.current = []; clearPaint(); return }
    const roots = new Map<number, Element>()
    stage.querySelectorAll<HTMLElement>('[data-page]').forEach(h => {
      const root = h.matches('.rd-pdf-page') ? h.querySelector('.textLayer') : h
      if (root?.textContent?.trim()) roots.set(Number(h.dataset.page), root)
    })
    painted.current = locate(ann.items, roots, view)
    paint(painted.current, ann.items, activeId)
    const got = new Set(painted.current.map(p => p.id))
    const miss = new Set(ann.items.filter(a => a.quote && !got.has(a.id) && a.page != null && roots.has(a.page) && !a.anchor?.href).map(a => a.id))
    setMissing(old => (old.size === miss.size && Array.from(miss).every(x => old.has(x)) ? old : miss))
  }, [ann.items, view, epubOriginal, activeId])
  const repaintRef = useRef(repaint)
  repaintRef.current = repaint
  useEffect(() => { repaint() }, [repaint])
  useEffect(() => {
    const stage = stageRef.current
    if (!stage) return
    let t = 0
    const mo = new MutationObserver(() => { window.clearTimeout(t); t = window.setTimeout(() => repaintRef.current(), 120) })
    mo.observe(stage, { childList: true, subtree: true })
    return () => { mo.disconnect(); window.clearTimeout(t); clearPaint() }
  }, [!!meta, view])  // eslint-disable-line react-hooks/exhaustive-deps

  // the EPUB view draws its own: it gets each record with the EPUB document it belongs to
  const records = useMemo<DrawnRecord[]>(() => (!meta || !epubOriginal ? [] : ann.items.filter(a => a.quote).map(a => ({
    id: a.id, kind: a.kind, color: a.color, anchor: a.anchor,
    href: a.anchor?.href ?? ((a.page ?? a.anchor?.page) ? docOf(meta, a.page ?? a.anchor?.page) : undefined),
  }))), [ann.items, meta, epubOriginal])

  if (error) return <div className="rd-root rd-fatal"><p>{error}</p><Link to={`/library/${bookId}`}>回到书的页面</Link></div>
  if (!meta || !view) return <div className="rd-root" style={{ background: theme.bg }}><div className="rd-loading">正在打开……</div></div>

  const pinned = prefs.showToc && panel !== 'search' && panel !== 'settings' && panel !== 'notes' && panel !== 'ai'
  const tappedAnn = findAnn(tapped?.id)
  const sheetAnn = findAnn(sheet?.ref)
  const fmt = meta.book.format
  const commonTap = prefs.tapToTurn ? onTap : (z: 'left' | 'center' | 'right') => { if (z === 'center') onTap(z) }
  const viewKey = `${view}-${fmt}`
  const pct = Math.round((reloc?.progression ?? 0) * 1000) / 10

  return (
    <div className={`rd-root theme-${theme.id}${chrome ? '' : ' focus'}${pinned ? ' toc-pinned' : ''}`}
      style={{ ['--rd-bg' as string]: theme.bg, ['--rd-fg' as string]: theme.fg }} data-dark={theme.dark || undefined}>
      <header className="rd-top" aria-hidden={!chrome || undefined}>
        <button className="rd-icon" onClick={() => ((loc.state as { back?: boolean } | null)?.back ? nav(-1) : nav(`/library/${bookId}`))} aria-label="返回">{Ic.back}</button>
        <div className="rd-title">
          <b>{bookTitle(meta.book.title)}</b>
          <span>{reloc?.label ?? ''}</span>
        </div>
        {meta.views.length > 1 && (
          <div className="rd-seg" role="group" aria-label="版式">
            <button aria-pressed={view === 'original'} onClick={() => switchView('original')}>原版</button>
            <button aria-pressed={view === 'text'} onClick={() => switchView('text')}>文字版</button>
          </div>
        )}
        <button className="rd-icon" aria-pressed={panel === 'toc'} onClick={() => setPanel(p => p === 'toc' ? null : 'toc')} aria-label="目录 (T)" title="目录 (T)">{Ic.toc}</button>
        <button className="rd-icon" aria-pressed={panel === 'search'} onClick={() => setPanel(p => p === 'search' ? null : 'search')} aria-label="搜索 (/)" title="搜索 (/)">{Ic.search}</button>
        <button className="rd-icon" aria-pressed={panel === 'notes'} onClick={() => setPanel(p => p === 'notes' ? null : 'notes')} aria-label="本书记录 (N)" title="本书记录 (N)">
          {Ic.notes}{ann.items.length > 0 && <span className="rd-badge">{ann.items.length}</span>}</button>
        <button className="rd-icon" aria-pressed={panel === 'ai'} onClick={() => setPanel(p => p === 'ai' ? null : 'ai')} aria-label="AI 助手 (I)" title="AI 助手 (I)">{Ic.ai}</button>
        <button className="rd-icon" aria-pressed={panel === 'settings'} onClick={() => setPanel(p => p === 'settings' ? null : 'settings')} aria-label="显示设置 (A)" title="显示设置 (A)">{Ic.type}</button>
        <button className="rd-icon rd-hide-sm" onClick={() => { setChrome(false); setPanel(null) }} aria-label="专注阅读 (F)" title="专注阅读 (F)">{Ic.focus}</button>
      </header>

      {(meta.note || viewError) && chrome && <div className="rd-note" role="status">{viewError ?? meta.note}</div>}

      <main ref={stageRef} className="rd-stage" onClickCapture={e => {
        // a click on drawn text opens that record instead of turning the page or showing the bars
        if (epubOriginal || !window.getSelection()?.isCollapsed) return
        const h = hitTest(painted.current, e.clientX, e.clientY)
        if (h) { e.stopPropagation(); setSel(null); setTapped({ id: h.id, rect: boxOf(h.range) ?? new DOMRect(e.clientX, e.clientY, 0, 0) }) }
        else if (tapped) { e.stopPropagation(); setTapped(null) }
      }} onWheel={userMove} onTouchMove={userMove} onPointerDown={e => {
        const t = e.target as HTMLElement  // dragging a scroll bar is moving on too
        if (t.scrollHeight > t.clientHeight + 2 && e.nativeEvent.offsetX > t.clientWidth) userMove()
      }}><Suspense fallback={<div className="rd-loading">正在打开……</div>}>
        {view === 'original' && fmt === 'pdf' && meta.file.url && (
          <PdfView key={viewKey} ref={viewRef} url={meta.file.url} size={meta.file.size} prefs={prefs} dark={theme.dark} toc={meta.toc}
            initial={initialFor(view)} onRelocate={onRelocate} onReady={i => setPdfPages(i.pages)} onTap={commonTap}
            onError={m => { setViewError(`${m} 已切换到文字版。`); if (meta.views.includes('text')) setView('text') }} />
        )}
        {view === 'original' && fmt === 'epub' && meta.file.url && (
          <EpubView key={viewKey} ref={viewRef as any} url={meta.file.url} toc={meta.toc} prefs={prefs} initial={initialFor(view)}
            onRelocate={onRelocate} onReady={i => setEpubToc(i.toc)} onTap={commonTap} onKey={onKey}
            records={records} onSelect={s => { setSel(s); if (s) setTapped(null) }} onOpenRecord={(id, rect) => { setSel(null); setTapped({ id, rect }) }}
            onError={m => { setViewError(`${m} 已切换到文字版。`); if (meta.views.includes('text')) setView('text') }} />
        )}
        {view === 'text' && (
          <TextView key={viewKey} ref={viewRef} bookId={bookId} format={fmt} toc={meta.toc} pages={meta.book.pages} prefs={prefs}
            initial={initialFor(view)} onRelocate={onRelocate} onReady={() => {}} onError={setViewError} onTap={commonTap} />
        )}
      </Suspense></main>

      <footer className="rd-bottom" aria-hidden={!chrome || undefined}>
        <button className="rd-icon" onClick={() => { userMove(); viewRef.current?.prev() }} aria-label="上一页">{Ic.prev}</button>
        {prefs.showProgress && (
          <ProgressSlider value={reloc?.progression ?? 0} label={`${pct}%`} onCommit={v => {
            userMove()
            if (view === 'original' && fmt === 'epub') viewRef.current?.goTo({ fraction: v })
            else viewRef.current?.goTo({ page: Math.max(1, Math.min(pdfPages ?? meta.book.pages, Math.floor(v * (pdfPages ?? meta.book.pages)) + 1)) })
          }} />
        )}
        <span className="rd-left">{reloc?.chapterLeft ?? ''}</span>
        <button className="rd-icon" onClick={() => { userMove(); viewRef.current?.next() }} aria-label="下一页">{Ic.next}</button>
      </footer>
      {!chrome && prefs.showProgress && <div className="rd-thin" style={{ width: `${pct}%` }} aria-hidden="true" />}

      {panel === 'toc' || pinned ? (
        <TocPanel meta={meta} epubToc={view === 'original' && fmt === 'epub' ? epubToc : null} current={reloc}
          pinned={pinned && panel !== 'toc'} onClose={() => { setPanel(null); if (prefs.showToc) setPrefs({ showToc: false }) }} go={go} />
      ) : null}
      {panel === 'search' && <SearchPanel bookId={bookId} epub={view === 'original' && fmt === 'epub'} viewRef={viewRef}
        onClose={() => setPanel(null)} go={look} />}
      {panel === 'notes' && <NotesPanel items={ann.items} showPage={fmt === 'pdf'} state={ann.state} error={ann.error} missing={missing}
        exportUrl={`/api/annotations/export.md?book_id=${bookId}`} archiveUrl={`/archive?book=${bookId}`} onClearError={ann.clearError}
        onOpen={a => setSheet({ key: Date.now(), ref: a.id, draft: null })} onJump={jump} onAddThought={addThought} onClose={() => setPanel(null)} />}
      {panel === 'ai' && <AiPanel bookId={bookId} selection={aiSel} onClearSelection={() => setAiSel(null)} onClose={() => setPanel(null)}
        onOpenSource={openAiSource} />}
      {panel === 'settings' && <SettingsPanel prefs={prefs} set={setPrefs} fmt={fmt} view={view} onClose={() => setPanel(null)} />}
      {panel && !pinned && <div className="rd-scrim" onClick={() => setPanel(null)} />}

      {(sel || tappedAnn) && !sheet && (
        <SelectionBar rect={(tappedAnn ? tapped!.rect : sel!.rect)} docked={docked} current={tappedAnn}
          onColor={onColor} onKind={onKind} onAskAi={askAi} onCopy={() => { copy(tappedAnn?.quote ?? sel?.quote ?? ''); if (sel) clearSel(); setTapped(null) }}
          onDelete={tappedAnn ? () => del(tappedAnn.id) : undefined}
          onOpen={tappedAnn ? () => { setSheet({ key: Date.now(), ref: tappedAnn.id, draft: null }); setTapped(null) } : undefined} />
      )}
      {sheet && <>
        <div className="rd-scrim sheet" onClick={() => setSheet(null)} />
        <NoteSheet key={sheet.key} ann={sheetAnn} draft={sheet.draft} state={ann.state} onText={sheetText}
          onKind={k => { if (sheetAnn) ann.update(sheetAnn.id, { kind: k }); else if (sheet.draft) setSheet({ ...sheet, draft: { ...sheet.draft, kind: k } }) }}
          onColor={c => sheetAnn && ann.update(sheetAnn.id, { color: c })} onTags={t => sheetAnn && ann.update(sheetAnn.id, { tags: t })}
          onResolve={r => sheetAnn && ann.update(sheetAnn.id, { resolved: r })} onDelete={() => sheetAnn && del(sheetAnn.id)}
          onJump={sheetAnn?.quote && panel === 'notes' ? () => jump(sheetAnn) : undefined} onClose={() => setSheet(null)} />
      </>}

      {toast && <div className="rd-toast" role="status">{toast.text}{toast.action && <button onClick={() => { toast.action!.run(); setToast(null) }}>{toast.action.label}</button>}</div>}
    </div>
  )
}

function ProgressSlider({ value, label, onCommit }: { value: number; label: string; onCommit: (v: number) => void }) {
  const [drag, setDrag] = useState<number | null>(null)
  const v = drag ?? value
  return (
    <label className="rd-progress">
      <input type="range" min={0} max={1000} value={Math.round(v * 1000)} aria-label="阅读进度"
        onChange={e => setDrag(Number(e.target.value) / 1000)}
        onPointerUp={() => { if (drag != null) { onCommit(drag); setDrag(null) } }}
        onKeyUp={() => { if (drag != null) { onCommit(drag); setDrag(null) } }} />
      <span className="rd-pct">{drag != null ? `${Math.round(drag * 1000) / 10}%` : label}</span>
    </label>
  )
}

function TocPanel({ meta, epubToc, current, pinned, onClose, go }: {
  meta: ReaderMeta; epubToc: EpubTocItem[] | null; current: Relocation | null; pinned: boolean; onClose: () => void; go: (t: Target) => void
}) {
  const list = useRef<HTMLDivElement>(null)
  const page = current?.locator.page
  const curId = current?.chapterId ?? (page ? meta.toc.find(c => c.page_start <= page && page <= c.page_end)?.id : null)
  useEffect(() => { list.current?.querySelector('.on')?.scrollIntoView({ block: 'center' }) }, [])
  const renderEpub = (items: EpubTocItem[], depth: number): JSX.Element[] => items.flatMap(it => [
    <button key={it.href + depth} className={`rd-toc-item${current?.locator.href === it.href ? ' on' : ''}`} style={{ paddingLeft: 16 + depth * 14 }} onClick={() => go({ href: it.href })}>{it.label}</button>,
    ...(it.subitems ? renderEpub(it.subitems, depth + 1) : []),
  ])
  let lastPart: string | null = null
  return (
    <aside className={`rd-panel rd-toc${pinned ? ' pinned' : ''}`} aria-label="目录">
      <div className="rd-panel-head"><b>目录</b><span className="faint">{meta.toc.length ? `${meta.toc.length} 章` : ''}</span>
        <button className="rd-icon" onClick={onClose} aria-label="关闭目录">{Ic.close}</button></div>
      <div className="rd-panel-body" ref={list}>
        {epubToc && epubToc.length ? renderEpub(epubToc, 0) : meta.toc.map(c => {
          const head = c.part && c.part !== lastPart ? <p key={`p${c.id}`} className="rd-toc-part">{c.part}</p> : null
          lastPart = c.part
          return [head,
            <button key={c.id} className={`rd-toc-item${c.id === curId ? ' on' : ''}${c.kind && c.kind !== 'body' ? ' minor' : ''}`}
              onClick={() => go(meta.book.format === 'epub' && c.locator ? { href: c.locator, chapterId: c.id, page: c.page_start } : { chapterId: c.id, page: c.page_start })}>
              <span>{c.title}</span>{meta.book.format === 'pdf' && <span className="rd-toc-page">{c.page_start}</span>}
            </button>,
            ...(meta.outline ?? []).filter(h => h.chapter_id === c.id).map((h, i) => (
              <button key={`${c.id}-h${i}`} className="rd-toc-item sub" style={{ paddingLeft: 16 + Math.max(1, h.depth - 1) * 14 }}
                onClick={() => go({ chapterId: c.id, page: h.page, query: h.title })}>
                <span>{h.title}</span>
              </button>))]
        })}
        {!meta.toc.length && !(epubToc && epubToc.length) && <p className="rd-empty">这本书没有识别出目录。</p>}
      </div>
    </aside>
  )
}

function SearchPanel({ bookId, epub, viewRef, onClose, go }: {
  bookId: number; epub: boolean; viewRef: React.RefObject<ReaderViewHandle & { search?: (q: string) => Promise<SearchHit[]> }>
  onClose: () => void; go: (t: Target) => void
}) {
  const [q, setQ] = useState(() => sessionStorage.getItem(`rd-q:${bookId}`) ?? '')
  const [res, setRes] = useState<{ hits: SearchHit[]; total: number; truncated: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => { input.current?.focus(); input.current?.select() }, [])
  const run = async (e?: React.FormEvent) => {
    e?.preventDefault()
    if (!q.trim()) return
    sessionStorage.setItem(`rd-q:${bookId}`, q)
    setBusy(true)
    try {
      if (epub && viewRef.current?.search) {
        const hits = await viewRef.current.search(q)
        setRes({ hits, total: hits.length, truncated: hits.length >= 300 })
      } else setRes(await api(`/books/${bookId}/search?q=${encodeURIComponent(q)}`))
    } catch { setRes({ hits: [], total: 0, truncated: false }) } finally { setBusy(false) }
  }
  useEffect(() => { if (q) run() }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  let lastCh: string | null = null
  return (
    <aside className="rd-panel rd-search" aria-label="书内搜索">
      <div className="rd-panel-head">
        <form onSubmit={run} className="rd-search-form">
          <input ref={input} className="rd-input" type="search" value={q} onChange={e => setQ(e.target.value)} placeholder="搜索这本书" aria-label="搜索这本书" enterKeyHint="search" />
        </form>
        <button className="rd-icon" onClick={onClose} aria-label="关闭搜索">{Ic.close}</button>
      </div>
      <div className="rd-panel-body">
        {busy && <p className="rd-empty">正在搜索……</p>}
        {res && !busy && <p className="rd-count">{res.total ? `${res.total} 处${res.truncated ? `，显示前 ${res.hits.length} 处` : ''}` : '没有找到。换个说法，或少写几个字试试。'}</p>}
        {res?.hits.map((h, i) => {
          const head = h.chapter && h.chapter !== lastCh ? <p key={`c${i}`} className="rd-toc-part">{h.chapter}</p> : null
          lastCh = h.chapter
          return [head, <button key={i} className="rd-hit" onClick={() => go(h.cfi ? { cfi: h.cfi } : { page: h.page, query: h.match, href: h.locator ?? undefined })}>
            <span className="rd-hit-text">…{h.before}<mark>{h.match}</mark>{h.after}…</span>
            {h.page > 0 && <span className="rd-toc-page">p.{h.page}</span>}
          </button>]
        })}
      </div>
    </aside>
  )
}

function Stepper({ label, value, min, max, step, fmt, onChange }: { label: string; value: number; min: number; max: number; step: number; fmt?: (v: number) => string; onChange: (v: number) => void }) {
  const r = (v: number) => Math.round(v * 100) / 100
  return (
    <div className="rd-row">
      <span>{label}</span>
      <div className="rd-stepper">
        <button onClick={() => onChange(r(Math.max(min, value - step)))} disabled={value <= min} aria-label={`${label}减小`}>−</button>
        <output>{fmt ? fmt(value) : value}</output>
        <button onClick={() => onChange(r(Math.min(max, value + step)))} disabled={value >= max} aria-label={`${label}增大`}>＋</button>
      </div>
    </div>
  )
}

function SettingsPanel({ prefs, set, fmt, view, onClose }: { prefs: ReaderPrefs; set: (p: Partial<ReaderPrefs>) => void; fmt: string; view: ViewKind; onClose: () => void }) {
  const pdfOriginal = fmt === 'pdf' && view === 'original'
  return (
    <aside className="rd-panel rd-settings" aria-label="显示设置">
      <div className="rd-panel-head"><b>显示</b><button className="rd-icon" onClick={onClose} aria-label="关闭设置">{Ic.close}</button></div>
      <div className="rd-panel-body">
        <div className="rd-themes" role="radiogroup" aria-label="背景">
          {THEMES.map(t => <button key={t.id} role="radio" aria-checked={prefs.theme === t.id} onClick={() => set({ theme: t.id })}
            style={{ background: t.bg, color: t.fg }}><span>{t.label}</span></button>)}
        </div>
        {pdfOriginal ? (
          <>
            <div className="rd-row"><span>页面</span>
              <div className="rd-seg small">
                <button aria-pressed={prefs.pdfFit === 'width'} onClick={() => set({ pdfFit: 'width', pdfZoom: 1 })}>适合宽度</button>
                <button aria-pressed={prefs.pdfFit === 'page'} onClick={() => set({ pdfFit: 'page', pdfZoom: 1 })}>整页</button>
              </div></div>
            <Stepper label="缩放" value={prefs.pdfZoom} min={0.5} max={3} step={0.1} fmt={v => `${Math.round(v * 100)}%`} onChange={v => set({ pdfZoom: v })} />
            <label className="rd-row rd-check"><span>页面随主题着色（夜间反色）</span><input type="checkbox" checked={prefs.pdfTint} onChange={e => set({ pdfTint: e.target.checked })} /></label>
            <p className="rd-hint">原版 PDF 保留印刷排版，字体和行距在「文字版」里调整。</p>
          </>
        ) : (
          <>
            <div className="rd-row"><span>字体</span>
              <div className="rd-seg small">{FONTS.map(f => <button key={f.id} aria-pressed={prefs.font === f.id} style={{ fontFamily: f.stack }} onClick={() => set({ font: f.id })}>{f.label}</button>)}</div></div>
            <Stepper label="字号" value={prefs.fontSize} min={13} max={32} step={1} onChange={v => set({ fontSize: v })} />
            <Stepper label="行距" value={prefs.lineHeight} min={1.3} max={2.4} step={0.05} fmt={v => v.toFixed(2)} onChange={v => set({ lineHeight: v })} />
            <Stepper label="段距" value={prefs.paraSpacing} min={0} max={2} step={0.1} fmt={v => `${v.toFixed(1)} 行`} onChange={v => set({ paraSpacing: v })} />
            <div className="rd-row"><span>版心宽度</span>
              <div className="rd-seg small">{WIDTHS.map(([w, l]) => <button key={w} aria-pressed={prefs.width === w} onClick={() => set({ width: w })}>{l}</button>)}</div></div>
            <Stepper label="页边距" value={prefs.margin} min={8} max={96} step={4} fmt={v => `${v}px`} onChange={v => set({ margin: v })} />
            <label className="rd-row rd-check"><span>两端对齐</span><input type="checkbox" checked={prefs.justify} onChange={e => set({ justify: e.target.checked })} /></label>
            {fmt === 'epub' && view === 'original' && <div className="rd-row"><span>翻页方式</span>
              <div className="rd-seg small">
                <button aria-pressed={prefs.epubFlow === 'paginated'} onClick={() => set({ epubFlow: 'paginated' })}>左右翻页</button>
                <button aria-pressed={prefs.epubFlow === 'scrolled'} onClick={() => set({ epubFlow: 'scrolled' })}>上下滚动</button>
              </div></div>}
          </>
        )}
        <label className="rd-row rd-check"><span>宽屏时目录常驻</span><input type="checkbox" checked={prefs.showToc} onChange={e => set({ showToc: e.target.checked })} /></label>
        <label className="rd-row rd-check"><span>显示阅读进度</span><input type="checkbox" checked={prefs.showProgress} onChange={e => set({ showProgress: e.target.checked })} /></label>
        <label className="rd-row rd-check"><span>手机上点左右两侧翻页</span><input type="checkbox" checked={prefs.tapToTurn} onChange={e => set({ tapToTurn: e.target.checked })} /></label>
        <p className="rd-hint">设置自动保存，并同步到你的其他设备。快捷键：← → 翻页 · T 目录 · / 搜索 · A 显示 · F 专注 · Esc 退出</p>
      </div>
    </aside>
  )
}


/**
 * Where a place read in one view is in another. PDF: the same page (PDF pages and text pages are numbered
 * alike). EPUB: the same chapter, then the first words that were on screen (`near`); failing both, the same
 * share of the book.
 */
function targetIn(to: ViewKind, l: Locator, meta: ReaderMeta, progression: number, chapterId: number | null): Target {
  const from = l.view ?? to
  if (from === to) return { page: l.page, offset: l.offset, cfi: l.cfi, fraction: l.fraction ?? (l.page || l.cfi ? undefined : progression) }
  const near = meta.book.format === 'epub' && l.text ? probe(l.text) : undefined
  if (meta.book.format !== 'epub') return { page: l.page ?? Math.max(1, Math.round(progression * meta.book.pages)), offset: l.offset }
  if (to === 'original') {
    const doc = l.page ? docOf(meta, l.page) : undefined
    return doc ? { href: doc, near, page: near ? undefined : l.page } : { fraction: progression }
  }
  const doc = l.href?.split('#')[0]
  const ch = (chapterId != null ? meta.toc.find(c => c.id === chapterId) : undefined) ?? (doc ? meta.toc.find(c => c.locator === doc) : undefined)
  return ch ? { page: ch.page_start, chapterId: ch.id, near } : { page: Math.max(1, Math.round(progression * meta.book.pages)) }
}

/** The first text page of an EPUB document. */
function pageOfDoc(meta: ReaderMeta, href: string): number | null {
  const doc = href.split('#')[0]
  return (meta.page_docs ?? []).find(([, h]) => h === doc)?.[0] ?? null
}

/** The EPUB document a text page came from. */
function docOf(meta: ReaderMeta, page: number): string | undefined {
  let doc: string | undefined
  for (const [first, href] of meta.page_docs ?? []) { if (first > page) break; doc = href }
  return doc
}

