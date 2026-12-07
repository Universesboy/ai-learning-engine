import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { api } from '../api'
import { findRange, flashRange, pageScroll, snippetAt } from './find'
import { fontOf, ReaderPrefs } from './prefs'
import { BookFormat, ReaderViewHandle, Relocation, Target, TocItem } from './types'

/**
 * 文字版: one chapter at a time, set in the reader's own type (font, size, leading, measure from the
 * preferences), like a chapter in 微信读书's web reader. Markdown books are rendered from their Markdown;
 * PDF pages are re-flowed into paragraphs by the server; nothing in the words is changed. Each printed page
 * keeps a marker (p.12) so citations and the original view line up.
 */

interface TextPage { page: number; method: string; locator: string | null; markdown?: string; text?: string; paragraphs?: string[] }
const BATCH = 80
const CHARS_PER_MINUTE = 400   // a calm reading speed for Chinese text

interface Props {
  bookId: number
  format: BookFormat
  toc: TocItem[]
  pages: number
  prefs: ReaderPrefs
  initial: Target | null
  onRelocate: (r: Relocation) => void
  onReady: () => void
  onError: (message: string) => void
  onTap?: (zone: 'left' | 'center' | 'right') => void
}

function renderMd(md: string) {
  return DOMPurify.sanitize(marked.parse(md, { async: false, breaks: false }) as string)
}

export const TextView = forwardRef<ReaderViewHandle, Props>(function TextView(p, ref) {
  const scroller = useRef<HTMLDivElement>(null)
  // a book without chapters (should not happen) is read as one chapter
  const chapters = useMemo<TocItem[]>(() => p.toc.length ? p.toc
    : [{ id: -1, ord: 0, title: '正文', page_start: 1, page_end: Math.max(1, p.pages), kind: 'body', part: null, locator: null }], [p.toc, p.pages])
  const [chIdx, setChIdx] = useState<number | null>(null)
  const [pages, setPages] = useState<TextPage[]>([])
  const [loading, setLoading] = useState(false)
  const pendingTarget = useRef<Target | null>(p.initial)
  const relocate = useRef(p.onRelocate)
  relocate.current = p.onRelocate
  const ch = chIdx != null ? chapters[chIdx] : null

  const load = useCallback(async (idx: number, upTo?: number) => {
    const c = chapters[idx]
    setLoading(true)
    try {
      const out: TextPage[] = []
      const last = Math.max(c.page_end, upTo ?? 0)
      // the first batch, plus more when the target page is further in
      for (let s = c.page_start; s <= Math.min(last, Math.max(c.page_start + BATCH - 1, upTo ?? 0)); s += BATCH) {
        const r = await api<{ pages: TextPage[] }>(`/books/${p.bookId}/text?start=${s}&end=${Math.min(c.page_end, s + BATCH - 1)}`)
        out.push(...r.pages)
      }
      setPages(out)
      setChIdx(idx)
      p.onReady()
    } catch (e: any) {
      p.onError(`文字加载失败：${e.message}`)
    } finally { setLoading(false) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapters, p.bookId])

  const loadMore = useCallback(async () => {
    if (!ch || loading || !pages.length) return
    const next = pages[pages.length - 1].page + 1
    if (next > ch.page_end) return
    setLoading(true)
    try {
      const r = await api<{ pages: TextPage[] }>(`/books/${p.bookId}/text?start=${next}&end=${Math.min(ch.page_end, next + BATCH - 1)}`)
      setPages(old => [...old, ...r.pages])
    } finally { setLoading(false) }
  }, [ch, loading, pages, p.bookId])

  // open at the initial target
  useEffect(() => {
    const t = p.initial
    const page = t?.page ?? 1
    const idx = t?.chapterId != null ? chapters.findIndex(c => c.id === t.chapterId) : chapters.findIndex(c => c.page_start <= page && page <= c.page_end)
    load(Math.max(0, idx), t?.page)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const report = useCallback(() => {
    const el = scroller.current
    if (!el || !ch) return
    const y = el.scrollTop + el.clientHeight * 0.2
    const secs = Array.from(el.querySelectorAll<HTMLElement>('[data-page]'))
    let cur = secs[0]
    for (const s of secs) { if (s.offsetTop <= y) cur = s; else break }
    if (!cur) return
    const page = Number(cur.dataset.page)
    const offset = Math.min(1, Math.max(0, (y - cur.offsetTop) / Math.max(1, cur.offsetHeight)))
    const chapterFrac = (el.scrollTop + el.clientHeight) / Math.max(1, el.scrollHeight)
    const total = Math.max(1, p.pages)
    // characters still below the screen in this chapter (loaded part) -> minutes left
    let left = 0
    for (const s of secs) if (s.offsetTop > el.scrollTop + el.clientHeight) left += (s.textContent || '').length
    const notLoaded = pages.length ? Math.max(0, ch.page_end - pages[pages.length - 1].page) : 0
    const minutes = Math.ceil((left + notLoaded * 900) / CHARS_PER_MINUTE)
    const firstPara = Array.from(cur.querySelectorAll('p, li, h1, h2, h3, h4, blockquote')).find(e => (e as HTMLElement).offsetTop + cur.offsetTop >= el.scrollTop) ?? cur
    relocate.current({
      locator: { view: 'text', page, offset: Math.round(offset * 1000) / 1000, text: snippetAt(firstPara) },
      progression: Math.min(1, (page - 1 + offset) / total),
      chapterId: ch.id >= 0 ? ch.id : null,
      label: `${ch.title} · ${Math.round(Math.min(1, chapterFrac) * 100)}%`,
      chapterLeft: chapterFrac >= 0.995 && !notLoaded ? '本章读完' : minutes <= 1 ? '本章还剩 1 分钟' : `本章还剩约 ${minutes} 分钟`,
    })
  }, [ch, pages, p.pages])

  // after a chapter loads: jump to the pending target (or the top), flash a search hit
  useEffect(() => {
    const el = scroller.current
    if (!el || chIdx == null) return
    const t = pendingTarget.current
    pendingTarget.current = null
    requestAnimationFrame(() => {
      if (t?.page) place(el, t, t.offset ? el.clientHeight * 0.2 : 8)
      else el.scrollTop = 0
      report()
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chIdx])

  const goTo = useCallback((t: Target) => {
    const page = t.page ?? (t.chapterId != null ? chapters.find(c => c.id === t.chapterId)?.page_start : undefined)
      ?? (t.fraction != null ? Math.floor(t.fraction * Math.max(1, p.pages)) + 1 : 1)
    const idx = t.chapterId != null ? chapters.findIndex(c => c.id === t.chapterId) : chapters.findIndex(c => c.page_start <= page && page <= c.page_end)
    const target = { ...t, page }
    if (idx === chIdx && pages.some(x => x.page === page)) {
      pendingTarget.current = target
      const el = scroller.current
      if (el) place(el, target, 8)
      pendingTarget.current = null
      report()
      return
    }
    pendingTarget.current = target
    load(Math.max(0, idx), page)
  }, [chapters, chIdx, pages, p.pages, load, report])

  const step = (dir: 1 | -1) => {
    const el = scroller.current
    if (!el) return
    const atEnd = el.scrollTop + el.clientHeight >= el.scrollHeight - 4
    const atTop = el.scrollTop <= 4
    if (dir > 0 && atEnd && chIdx != null && chIdx < chapters.length - 1) { pendingTarget.current = null; load(chIdx + 1); return }
    if (dir < 0 && atTop && chIdx != null && chIdx > 0) {
      const prev = chapters[chIdx - 1]
      pendingTarget.current = { page: prev.page_end, offset: 0.999 }
      load(chIdx - 1, prev.page_end)
      return
    }
    pageScroll(el, dir)
  }

  useImperativeHandle(ref, () => ({ goTo, next: () => step(1), prev: () => step(-1) }))

  const onScroll = () => {
    const el = scroller.current
    if (el && el.scrollTop + el.clientHeight > el.scrollHeight - el.clientHeight) loadMore()
    report()
  }

  const onClick = (e: React.MouseEvent) => {
    if (!p.onTap || window.getSelection()?.toString()) return
    if ((e.target as HTMLElement).closest('a, button')) return
    const x = e.clientX / window.innerWidth
    p.onTap(x < 0.3 ? 'left' : x > 0.7 ? 'right' : 'center')
  }

  const pr = p.prefs
  const style = {
    fontFamily: fontOf(pr).stack, fontSize: pr.fontSize, lineHeight: pr.lineHeight,
    maxWidth: pr.width + pr.margin * 2, paddingLeft: pr.margin, paddingRight: pr.margin,
    ['--rd-para' as string]: `${pr.paraSpacing}em`, textAlign: pr.justify ? 'justify' : 'start',
  } as React.CSSProperties
  const isMd = p.format === 'md' || pages.some(x => x.markdown != null)
  const prevCh = chIdx != null && chIdx > 0 ? chapters[chIdx - 1] : null
  const nextCh = chIdx != null && chIdx < chapters.length - 1 ? chapters[chIdx + 1] : null
  const fullyLoaded = !!ch && !!pages.length && pages[pages.length - 1].page >= ch.page_end

  return (
    <div ref={scroller} className="rd-text" onScroll={onScroll} onClick={onClick} tabIndex={-1}>
      <article className={`rd-text-inner${isMd ? ' rd-md' : ''}`} style={style} lang="zh-CN">
        {prevCh && <button className="rd-chapter-nav" onClick={() => goTo({ chapterId: prevCh.id })}>上一章 · {prevCh.title}</button>}
        {ch && <header className="rd-chapter-head">{ch.part && <p className="rd-part">{ch.part}</p>}<h1>{ch.title}</h1></header>}
        {pages.map(pg => (
          <section key={pg.page} data-page={pg.page} className="rd-page">
            <span className="rd-pageno" aria-label={`第 ${pg.page} 页`}>{p.format === 'pdf' ? `p.${pg.page}` : ''}</span>
            {pg.markdown != null ? <div dangerouslySetInnerHTML={{ __html: renderMd(pg.markdown) }} />
              : pg.paragraphs ? pg.paragraphs.map((t, i) => <p key={i}>{t}</p>)
              : (pg.text ?? '').split(/\n\s*\n/).map((t, i) => <p key={i} style={{ whiteSpace: 'pre-wrap' }}>{t}</p>)}
            {pg.method === 'ocr' && <span className="rd-ocr" title="这一页的文字由 OCR 识别，可能有错字">OCR</span>}
          </section>
        ))}
        {loading && <p className="rd-loading-inline">正在加载……</p>}
        {fullyLoaded && (nextCh
          ? <button className="rd-chapter-nav next" onClick={() => goTo({ chapterId: nextCh.id })}>下一章 · {nextCh.title}</button>
          : <p className="rd-end">全书完</p>)}
      </article>
    </div>
  )
})

/** Scrolls the text view to a target: its page (and share of the page), then, if given, a search hit (flashed)
 * or a remembered snippet (`near`, from the other view: put at the top third, not flashed). */
function place(el: HTMLElement, t: Target, pad: number) {
  const sec = t.page ? el.querySelector<HTMLElement>(`[data-page="${t.page}"]`) : null
  if (sec) el.scrollTop = sec.offsetTop + (t.offset ?? 0) * sec.offsetHeight - pad
  const want = t.query ?? t.near
  if (!want) return
  // on its page; a remembered place or a record made in the EPUB (which knows only its chapter) anywhere
  const r = (sec && findRange(sec, want)) || (t.near || t.anywhere ? findRange(el, want) : null)
  if (!r) return
  const rect = r.getBoundingClientRect(), hb = el.getBoundingClientRect()
  el.scrollTop += rect.top - hb.top - (t.query ? hb.height / 3 : hb.height * 0.12)
  if (t.query) flashRange(r, el)
}
