import { RefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useLocation, useNavigationType } from 'react-router-dom'

/**
 * Moving between pages: a new page opens at its top, going back returns to where you were, and the browser tab says
 * which page it is. React Router's own <ScrollRestoration> needs a data router; this app uses <BrowserRouter>, so
 * the same idea is done here: one scroll position per history entry (location.key), kept for this browser tab.
 */
const STORE = 'nav-scroll'
const MAX = 60
const RESTORE_MS = 6000   // a list may still be loading: keep trying until it is tall enough, or the reader scrolls

type Entry = { y?: number; rows?: number }
let entries: Map<string, Entry> = (() => {
  try { return new Map<string, Entry>(JSON.parse(sessionStorage.getItem(STORE) || '[]')) } catch { return new Map() }
})()
function remember(key: string, e: Entry) {
  const next = { ...entries.get(key), ...e }
  entries.delete(key)            // re-inserted last, so the oldest entries are the ones dropped
  entries.set(key, next)
  if (entries.size > MAX) entries = new Map([...entries].slice(-MAX))
}
const persist = () => { try { sessionStorage.setItem(STORE, JSON.stringify([...entries])) } catch { /* private mode */ } }

/** The history entry on screen. The first page of a load always has the key 'default', so its address tells them apart. */
function useEntryKey() {
  const { key, pathname, search } = useLocation()
  return key === 'default' ? `default:${pathname}${search}` : key
}

export function ScrollManager() {
  const { pathname } = useLocation()
  const key = useEntryKey()
  const type = useNavigationType()
  const at = useRef({ key, pathname })
  const first = useRef(true)
  const restoring = useRef(false)   // the positions passed on the way down are not where the reader was

  useEffect(() => {
    try { history.scrollRestoration = 'manual' } catch { /* very old browser */ }
    const save = () => { if (!restoring.current) remember(at.current.key, { y: window.scrollY }) }
    const leave = () => { save(); persist() }
    window.addEventListener('scroll', save, { passive: true })
    window.addEventListener('pagehide', leave)
    return () => { window.removeEventListener('scroll', save); window.removeEventListener('pagehide', leave) }
  }, [])

  // before the browser paints, and before the old page's last scroll event could be filed under the new entry
  useLayoutEffect(() => {
    const from = at.current
    at.current = { key, pathname }
    const back = type === 'POP'
    if (first.current) { first.current = false; if (!entries.get(key)?.y) return }
    else if (!back) {
      if (from.pathname !== pathname) window.scrollTo(0, 0)
      else remember(key, { y: window.scrollY })   // same page, new filter or tab in the address: stay put
      return
    }
    const y = entries.get(key)?.y ?? 0
    let frame = 0
    const start = performance.now()
    restoring.current = true
    const stop = () => { restoring.current = false; cancelAnimationFrame(frame); for (const ev of USER) window.removeEventListener(ev, stop) }
    const step = () => {
      const max = document.documentElement.scrollHeight - window.innerHeight
      window.scrollTo(0, Math.min(y, Math.max(0, max)))
      if (max >= y || performance.now() - start > RESTORE_MS) return stop()
      frame = requestAnimationFrame(step)
    }
    for (const ev of USER) window.addEventListener(ev, stop, { passive: true })
    step()
    return stop
  }, [key, pathname, type])
  return null
}
const USER = ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const

const titled = (t?: string | null) => { document.title = t ? `${t} · 明辨` : '明辨' }

/** The section's name in the browser tab, set again on every page change. */
export function usePageTitle(title: string | null | undefined) {
  const { pathname } = useLocation()
  useEffect(() => titled(title), [title, pathname])
}

/** The name of the one thing a page shows (a book, an episode), once it is known. */
export function useTitle(title: string | null | undefined) {
  useEffect(() => { if (title) titled(title) }, [title])
}

/**
 * Long lists: draws the first `step` rows and adds more as the end comes near. Going back to the page draws as many
 * rows as were there before, so the scroll position still exists.
 */
export function useRows(total: number, step = 60): { count: number; end: RefObject<HTMLDivElement>; more: () => void } {
  const key = useEntryKey()
  const [state, setState] = useState(() => ({ key, rows: entries.get(key)?.rows ?? step }))
  // another history entry (a filter changed): start over, in the same render so no long list flashes by
  const rows = state.key === key ? state.rows : entries.get(key)?.rows ?? step
  if (state.key !== key) setState({ key, rows })
  const end = useRef<HTMLDivElement>(null)
  const count = Math.min(total, rows)
  const more = useCallback(() => setState(s => {
    const n = s.rows + step
    remember(s.key, { rows: n })
    return { ...s, rows: n }
  }), [step])
  useEffect(() => {
    const el = end.current
    if (!el || count >= total) return
    const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) more() }, { rootMargin: '1500px 0px' })
    io.observe(el)
    return () => io.disconnect()
  }, [count, total, more])
  return { count, end, more }
}

/** Marks the end of a list that still has rows to draw. The button is for keyboards and screen readers. */
export function MoreRows({ rows, total, unit }: { rows: ReturnType<typeof useRows>; total: number; unit: string }) {
  if (rows.count >= total) return null
  return (
    <div ref={rows.end} className="more-rows">
      <button className="btn small ghost" onClick={rows.more}>再显示一些（还有 {total - rows.count} {unit}）</button>
    </div>
  )
}

/** The text of a search box whose query is kept in the address: typing is written there after a pause, and a change
 *  of address from outside (back, a cleared filter, the menu) shows in the box. */
export function useQueryText(q: string, write: (q: string) => void, wait = 300) {
  const [text, setText] = useState(q)
  const sent = useRef(q)
  const { pathname } = useLocation()
  const put = useRef(write)       // the pause may end after another filter changed: write with the newest address
  put.current = write
  useEffect(() => { if (q !== sent.current) { sent.current = q; setText(q) } }, [q])
  useEffect(() => {
    let t = 0
    const save = () => {
      const next = text.trim()
      // a tap on a link while the next page's code still loads: writing now would replace that navigation. Tried
      // again in case the reader comes back before the page changed
      if (window.location.pathname !== pathname) { t = window.setTimeout(save, wait); return }
      if (next !== sent.current) { sent.current = next; put.current(next) }
    }
    t = window.setTimeout(save, wait)
    return () => window.clearTimeout(t)
  }, [text, wait, pathname])
  return [text, setText] as const
}
