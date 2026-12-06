import { FlatCache, resolve, TextAnchor } from './anchor'
import type { Annotation } from './annotations'

/**
 * Drawing records on the 文字版 and the PDF text layer with the CSS Custom Highlight API: the text is never
 * wrapped or changed, the browser just paints ranges (::highlight(rd-yellow) … in reader.css). Records that
 * are not highlights (批注 / 想法 / 疑问 / 收藏) get a dotted underline in their colour, or ink when they have none.
 */

export interface Painted { id: Annotation['id']; range: Range }

const supported = () => typeof CSS !== 'undefined' && 'highlights' in CSS && typeof (window as any).Highlight === 'function'
const NAMES = ['rd-yellow', 'rd-green', 'rd-blue', 'rd-pink', 'rd-purple', 'rd-note', 'rd-active']

/** Every record whose anchor can be found in one of the roots (page → the element holding that page's text, for
 *  the pages on screen now). viewHint: the view drawn ('text' | 'original'), whose own offsets can be trusted. */
export function locate(anns: Annotation[], roots: Map<number, Element>, viewHint?: string): Painted[] {
  const out: Painted[] = []
  const cache: FlatCache = new Map()
  for (const a of anns) {
    const anchor = a.anchor as Partial<TextAnchor> & { page?: number; href?: string; view?: string }
    if (!anchor?.quote?.exact) continue
    const page = a.page ?? anchor.page   // the record's page follows the book (merged into a collection); the anchor's is as made
    // its own page first; made in the other view it may sit a page off (page breaks differ a little); made in
    // the EPUB (one document = several text pages) anywhere in that chapter
    const near = page != null ? [page, page - 1, page + 1] : []
    const tryPages = page == null || anchor.href ? [...near, ...Array.from(roots.keys()).filter(k => !near.includes(k))] : near
    for (const pg of tryPages) {
      const root = roots.get(pg)
      if (!root) continue
      // the stored offsets only mean something in the view (and page) they were taken in
      const r = resolve(pg === page && anchor.view === viewHint ? anchor : { quote: anchor.quote, position: undefined }, root, cache)
      if (r) { out.push({ id: a.id, range: r }); break }
    }
  }
  return out
}

export function paint(painted: Painted[], anns: Annotation[], activeId: Annotation['id'] | null) {
  if (!supported()) return
  const H = (window as any).Highlight
  const by = new Map<string, Range[]>()
  const of = new Map(anns.map(a => [a.id, a]))
  for (const p of painted) {
    const a = of.get(p.id)
    if (!a) continue
    const name = a.kind === 'highlight' ? `rd-${a.color ?? 'yellow'}` : 'rd-note'
    if (!by.has(name)) by.set(name, [])
    by.get(name)!.push(p.range)
    if (a.kind !== 'highlight' && a.color) { const k = `rd-${a.color}`; if (!by.has(k)) by.set(k, []); by.get(k)!.push(p.range) }
  }
  const act = painted.find(p => p.id === activeId)
  for (const n of NAMES) {
    const ranges = n === 'rd-active' ? (act ? [act.range] : []) : by.get(n) ?? []
    if (ranges.length) (CSS as any).highlights.set(n, new H(...ranges))
    else (CSS as any).highlights.delete(n)
  }
}

export function clearPaint() {
  if (!supported()) return
  for (const n of NAMES) (CSS as any).highlights.delete(n)
}

/** The record under a point (a click on highlighted text), the shortest one when several overlap. */
export function hitTest(painted: Painted[], x: number, y: number): Painted | null {
  let best: Painted | null = null, len = Infinity
  for (const p of painted) {
    for (const r of Array.from(p.range.getClientRects())) {
      if (x >= r.left - 1 && x <= r.right + 1 && y >= r.top - 1 && y <= r.bottom + 1) {
        const l = p.range.toString().length
        if (l < len) { best = p; len = l }
        break
      }
    }
  }
  return best
}

export { supported as highlightsSupported }
