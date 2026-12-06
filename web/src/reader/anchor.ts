/**
 * Anchoring a highlight to the text, robust to the text moving (W3C Web Annotation selectors, recovered the way
 * Hypothesis does it):
 *   1. TextPositionSelector: character offsets inside a root element (a page). Tried first, kept only if the
 *      text found there is still the quote.
 *   2. TextQuoteSelector: the exact text with 32 characters before and after. Every place the text occurs is
 *      scored by how much of the prefix/suffix still matches and how near it is to the old position.
 *   3. The same, ignoring whitespace (a PDF's text layer and the 文字版 break lines differently).
 * If none is found the record is "orphaned": still listed with its quote, just not drawn.
 */

export interface QuoteSel { exact: string; prefix: string; suffix: string }
export interface PosSel { start: number; end: number }
export interface TextAnchor { quote: QuoteSel; position: PosSel }

const CONTEXT = 32

interface Flat { text: string; nodes: Text[]; starts: number[] }

function flatten(root: Node): Flat {
  const nodes: Text[] = [], starts: number[] = []
  let text = ''
  const w = (root.ownerDocument ?? document).createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: n => (n.parentElement?.closest('.rd-pageno, .rd-ocr, script, style') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  })
  for (let n = w.nextNode() as Text | null; n; n = w.nextNode() as Text | null) {
    nodes.push(n); starts.push(text.length); text += n.data
  }
  return { text, nodes, starts }
}

function offsetOf(f: Flat, node: Node, offset: number): number | null {
  if (node.nodeType === Node.TEXT_NODE) {
    const i = f.nodes.indexOf(node as Text)
    if (i >= 0) return f.starts[i] + offset
  }
  // an element boundary (or a text node that is left out, like a page number): the first text after it
  const r = (node.ownerDocument ?? document).createRange()
  try { r.setStart(node, node.nodeType === Node.TEXT_NODE ? 0 : offset) } catch { return null }
  for (let i = 0; i < f.nodes.length; i++) if (r.comparePoint(f.nodes[i], 0) >= 0) return f.starts[i]
  return f.text.length
}

function point(f: Flat, at: number, end: boolean): [Text, number] | null {
  for (let i = 0; i < f.nodes.length; i++) {
    const s = f.starts[i], e = s + f.nodes[i].data.length
    if (at < e || (at === e && (end || i === f.nodes.length - 1))) return [f.nodes[i], at - s]
  }
  return null
}

export type FlatCache = Map<Node, Flat>
const flat = (root: Node, cache?: FlatCache) => {
  let f = cache?.get(root)
  if (!f) { f = flatten(root); cache?.set(root, f) }
  return f
}

export function rangeAt(root: Node, start: number, end: number, cache?: FlatCache): Range | null {
  const f = flat(root, cache)
  const a = point(f, start, false), b = point(f, end, true)
  if (!a || !b) return null
  const r = (root.ownerDocument ?? document).createRange()
  r.setStart(a[0], a[1]); r.setEnd(b[0], b[1])
  return r
}

/** The anchor of a selected range, relative to root (the part of the range outside root is cut off). */
export function describe(range: Range, root: Element): TextAnchor | null {
  const f = flatten(root)
  if (!f.text) return null
  const inside = (n: Node) => root.contains(n)
  let start = inside(range.startContainer) ? offsetOf(f, range.startContainer, range.startOffset) : 0
  let end = inside(range.endContainer) ? offsetOf(f, range.endContainer, range.endOffset) : f.text.length
  if (start == null || end == null) return null
  if (end < start) [start, end] = [end, start]
  const exact = f.text.slice(start, end)
  if (!exact.trim()) return null
  return {
    quote: { exact, prefix: f.text.slice(Math.max(0, start - CONTEXT), start), suffix: f.text.slice(end, end + CONTEXT) },
    position: { start, end },
  }
}

function commonSuffix(a: string, b: string) { let n = 0; while (n < a.length && n < b.length && a[a.length - 1 - n] === b[b.length - 1 - n]) n++; return n }
function commonPrefix(a: string, b: string) { let n = 0; while (n < a.length && n < b.length && a[n] === b[n]) n++; return n }

/** Where the anchor is now inside root, or null (orphaned here). */
export function resolve(a: Partial<TextAnchor>, root: Element, cache?: FlatCache): Range | null {
  const f = flat(root, cache)
  const q = a.quote
  if (!q?.exact) return null
  const p = a.position
  // 1. same place, same text
  if (p && f.text.slice(p.start, p.end) === q.exact) return rangeAt(root, p.start, p.end, cache)
  // 2. the quote, best context match
  let best = -1, bestScore = -Infinity
  for (let i = f.text.indexOf(q.exact); i >= 0; i = f.text.indexOf(q.exact, i + 1)) {
    const before = f.text.slice(Math.max(0, i - CONTEXT), i), after = f.text.slice(i + q.exact.length, i + q.exact.length + CONTEXT)
    const score = commonSuffix(before, q.prefix) + commonPrefix(after, q.suffix) - (p ? Math.abs(i - p.start) / 1000 : 0)
    if (score > bestScore) { bestScore = score; best = i }
  }
  if (best >= 0) return rangeAt(root, best, best + q.exact.length, cache)
  // 3. ignoring whitespace
  const keep: number[] = []
  let squeezed = ''
  for (let i = 0; i < f.text.length; i++) if (!/\s/.test(f.text[i])) { keep.push(i); squeezed += f.text[i] }
  const want = q.exact.replace(/\s+/g, '')
  if (!want) return null
  const at = squeezed.indexOf(want)
  if (at < 0) return null
  return rangeAt(root, keep[at], keep[at + want.length - 1] + 1, cache)
}

/** A range's rectangles relative to an element (for floating toolbars). */
export function boxOf(range: Range): DOMRect | null {
  const rects = Array.from(range.getClientRects()).filter(r => r.width > 0 && r.height > 0)
  if (!rects.length) return null
  const l = Math.min(...rects.map(r => r.left)), t = Math.min(...rects.map(r => r.top))
  const r = Math.max(...rects.map(x => x.right)), b = Math.max(...rects.map(x => x.bottom))
  return new DOMRect(l, t, r - l, b - t)
}
