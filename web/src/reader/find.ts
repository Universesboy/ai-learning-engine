/** Find text in rendered content the way the server's search does (whitespace ignored, case folded) and show
 *  where it is. This is also the seed of re-anchoring highlights: a quote is located in the live DOM, never by
 *  a stored character offset alone. */

export function findRange(root: Node, needle: string, from = 0): Range | null {
  const want = needle.replace(/\s+/g, '').toLowerCase()
  if (!want) return null
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const map: { node: Text; i: number }[] = []
  let flat = ''
  for (let n = walker.nextNode() as Text | null; n; n = walker.nextNode() as Text | null) {
    const t = n.data
    for (let i = 0; i < t.length; i++) {
      if (!/\s/.test(t[i])) { flat += t[i].toLowerCase(); map.push({ node: n, i }) }
    }
  }
  const at = flat.indexOf(want, from)
  if (at < 0) return null
  const a = map[at], b = map[at + want.length - 1]
  const r = document.createRange()
  r.setStart(a.node, a.i)
  r.setEnd(b.node, b.i + 1)
  return r
}

/** Briefly outline a range: boxes in a layer positioned over `host` (which must be position: relative). */
export function flashRange(range: Range, host: HTMLElement, ms = 2600) {
  const base = host.getBoundingClientRect()
  const layer = document.createElement('div')
  layer.className = 'rd-flash-layer'
  for (const r of Array.from(range.getClientRects())) {
    if (r.width < 1 || r.height < 1) continue
    const box = document.createElement('div')
    box.className = 'rd-flash'
    Object.assign(box.style, { left: `${r.left - base.left + host.scrollLeft}px`, top: `${r.top - base.top + host.scrollTop}px`,
      width: `${r.width}px`, height: `${r.height}px` })
    layer.appendChild(box)
  }
  host.appendChild(layer)
  window.setTimeout(() => layer.remove(), ms)
}

/** A few words at the top of the visible text: stored with a position so it can be checked later. */
export function snippetAt(el: Element | null, max = 60): string | undefined {
  const t = el?.textContent?.replace(/\s+/g, ' ').trim().slice(0, max)
  return t || undefined
}

/** A short piece of text to look for with foliate's search: whitespace kept as single spaces (its search
 * goes word by word), cut at a word end for spaced languages, ~16 characters of CJK. */
export function probe(text: string): string {
  const t = text.replace(/\s+/g, ' ').trim()
  if (!/\s/.test(t.slice(0, 40))) return t.slice(0, 16)
  const cut = t.slice(0, 48)
  const end = cut.lastIndexOf(' ')
  return end > 16 ? cut.slice(0, end).trim() : t.slice(0, 16)
}

/**
 * Scrolls a scrolling view by most of a screen, smoothly. Presses that come while the last scroll is still
 * moving add up (from where that scroll is going, not from where it has got to), so holding the key or tapping
 * fast turns as many screens as pressed.
 */
const goals = new WeakMap<HTMLElement, { top: number; timer: number }>()
export function pageScroll(el: HTMLElement, dir: 1 | -1) {
  const g = goals.get(el)
  const from = g ? g.top : el.scrollTop
  const top = Math.max(0, Math.min(el.scrollHeight - el.clientHeight, from + dir * el.clientHeight * 0.88))
  if (g) window.clearTimeout(g.timer)
  goals.set(el, { top, timer: window.setTimeout(() => goals.delete(el), 450) })
  el.scrollTo({ top, behavior: 'smooth' })
}
