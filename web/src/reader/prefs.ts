import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'

/** Reading preferences. Saved on this device at once (the next page load uses them before the network answers)
 *  and on the server a moment later, so another device picks them up; the newer copy wins. */

export type ReaderTheme = 'paper' | 'sepia' | 'green' | 'night' | 'oled'
export type ReaderFont = 'serif' | 'sans' | 'kai'

export interface ReaderPrefs {
  theme: ReaderTheme
  font: ReaderFont
  fontSize: number        // px
  lineHeight: number
  paraSpacing: number     // em between paragraphs
  width: number           // max text column, px
  margin: number          // side padding, px
  justify: boolean
  showToc: boolean        // keep the contents beside the text on wide screens
  showProgress: boolean
  tapToTurn: boolean      // tap the left / right third to turn the page (phones)
  epubFlow: 'paginated' | 'scrolled'
  pdfFit: 'width' | 'page'
  pdfZoom: number         // multiplies the fit
  pdfTint: boolean        // tint PDF pages to the theme (inverted in dark themes)
}

export const DEFAULT_PREFS: ReaderPrefs = {
  theme: 'paper', font: 'serif', fontSize: 19, lineHeight: 1.85, paraSpacing: 0.9, width: 680, margin: 28,
  justify: true, showToc: false, showProgress: true, tapToTurn: true, epubFlow: 'paginated', pdfFit: 'width',
  pdfZoom: 1, pdfTint: true,
}

export const THEMES: { id: ReaderTheme; label: string; bg: string; fg: string; dark: boolean }[] = [
  { id: 'paper', label: '纸白', bg: '#fbfaf6', fg: '#24231f', dark: false },
  { id: 'sepia', label: '米黄', bg: '#f3ead7', fg: '#4a3b2a', dark: false },
  { id: 'green', label: '护眼', bg: '#e4ecd9', fg: '#2a3527', dark: false },
  { id: 'night', label: '夜间', bg: '#1b1f1d', fg: '#c8cdc6', dark: true },
  { id: 'oled', label: '纯黑', bg: '#000000', fg: '#a9aca8', dark: true },
]

export const FONTS: { id: ReaderFont; label: string; stack: string }[] = [
  { id: 'serif', label: '宋体', stack: '"Noto Serif SC", "Source Han Serif SC", "Songti SC", "STSong", "SimSun", Georgia, serif' },
  { id: 'sans', label: '黑体', stack: '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC", system-ui, sans-serif' },
  { id: 'kai', label: '楷体', stack: '"Kaiti SC", "STKaiti", "KaiTi", "楷体", "Noto Serif SC", serif' },
]

export const WIDTHS: [number, string][] = [[560, '窄'], [680, '适中'], [820, '宽'], [1100, '很宽']]

const KEY = 'reader-prefs'
const clamp = (x: number, a: number, b: number) => Math.min(b, Math.max(a, x))

export function sanitize(p: Partial<ReaderPrefs> | null | undefined): ReaderPrefs {
  const o = { ...DEFAULT_PREFS, ...(p || {}) }
  return {
    ...o,
    theme: THEMES.some(t => t.id === o.theme) ? o.theme : 'paper',
    font: FONTS.some(f => f.id === o.font) ? o.font : 'serif',
    fontSize: clamp(Number(o.fontSize) || 19, 13, 32),
    lineHeight: clamp(Number(o.lineHeight) || 1.85, 1.3, 2.4),
    paraSpacing: clamp(Number(o.paraSpacing) || 0, 0, 2),
    width: clamp(Number(o.width) || 680, 420, 1400),
    margin: clamp(Number(o.margin) || 0, 8, 96),
    pdfZoom: clamp(Number(o.pdfZoom) || 1, 0.5, 4),
    epubFlow: o.epubFlow === 'scrolled' ? 'scrolled' : 'paginated',
    pdfFit: o.pdfFit === 'page' ? 'page' : 'width',
  }
}

/** This device's copy. `at` is the server's updated_at of the version it last agreed with (one clock for
 * every device); `dirty` marks a change made here that the server has not taken yet. */
interface Local { prefs: ReaderPrefs; at: string; dirty: boolean }
function readLocal(): Local | null {
  try {
    const raw = localStorage.getItem(KEY)
    if (!raw) return null
    const v = JSON.parse(raw)
    return { prefs: sanitize(v.prefs), at: v.at || '', dirty: !!v.dirty }
  } catch { return null }
}
function writeLocal(l: Local) {
  try { localStorage.setItem(KEY, JSON.stringify(l)) } catch { /* private mode */ }
}

type ServerPrefs = { prefs: Partial<ReaderPrefs> | null; updated_at: string | null }

export function useReaderPrefs(): [ReaderPrefs, (patch: Partial<ReaderPrefs>) => void] {
  const [prefs, setPrefs] = useState<ReaderPrefs>(() => readLocal()?.prefs ?? DEFAULT_PREFS)
  const timer = useRef<number>()
  const push = useCallback((p: ReaderPrefs) => {
    api<ServerPrefs>('/reader/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ prefs: p }) })
      .then(r => {
        const l = readLocal()
        // a newer change made while this one was on its way stays dirty
        if (l && JSON.stringify(l.prefs) === JSON.stringify(p)) writeLocal({ prefs: p, at: r.updated_at || '', dirty: false })
      })
      .catch(() => { /* kept locally (dirty); sent on the next change or the next visit */ })
  }, [])
  // a change made on another device (the server's version moved on) is taken, unless this device has a
  // change of its own that never reached the server: that one is sent instead
  useEffect(() => {
    let stop = false
    api<ServerPrefs>('/reader/prefs').then(r => {
      if (stop) return
      const local = readLocal()
      if (local?.dirty) { push(local.prefs); return }
      if (!r.prefs || (local && local.at === r.updated_at)) return
      const p = sanitize(r.prefs)
      setPrefs(p)
      writeLocal({ prefs: p, at: r.updated_at || '', dirty: false })
    }).catch(() => { /* offline: this device's copy */ })
    return () => { stop = true }
  }, [push])
  const update = useCallback((patch: Partial<ReaderPrefs>) => {
    setPrefs(old => {
      const p = sanitize({ ...old, ...patch })
      writeLocal({ prefs: p, at: readLocal()?.at ?? '', dirty: true })
      window.clearTimeout(timer.current)
      timer.current = window.setTimeout(() => push(p), 800)
      return p
    })
  }, [push])
  return [prefs, update]
}

export const themeOf = (p: ReaderPrefs) => THEMES.find(t => t.id === p.theme) ?? THEMES[0]
export const fontOf = (p: ReaderPrefs) => FONTS.find(f => f.id === p.font) ?? FONTS[0]
