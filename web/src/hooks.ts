import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import { onAwake, stillWaiting } from './wake'

const kept = new Map<string, unknown>()

/** keep: the last answer is shown at once when the page is opened again, while a fresh one loads quietly behind it.
 *  A failed refresh still sets error, so the page can say that what it shows is from before (StaleNotice).
 *  For pages that only show the data; a form filled once from it would keep the old values. */
export function useApi<T>(path: string | null, { keep = false }: { keep?: boolean } = {}) {
  const [data, setData] = useState<T | null>(() => (keep && path ? kept.get(path) as T | undefined : null) ?? null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const latest = useRef(0)   // an answer that arrives after a newer request was sent is dropped
  const load = useCallback(async (quiet = false) => {
    if (!path) return
    const mine = ++latest.current
    const old = keep ? kept.get(path) as T | undefined : undefined
    if (old !== undefined) setData(old)
    else if (!quiet) setLoading(true)
    try {
      const fresh = await api<T>(path)
      if (mine !== latest.current) return
      if (keep) kept.set(path, fresh)
      setData(fresh); setError(null)
    } catch (e: any) {
      if (mine !== latest.current) return
      // while the app wakes (503), keep showing loading: the banner reloads this path once it is up
      if (!quiet && !(e instanceof ApiError && e.waking && stillWaiting())) setError(e.message)
    } finally { if (mine === latest.current) setLoading(false) }
  }, [path, keep])
  useEffect(() => { load() }, [load])
  // shown from an edge snapshot while the app woke up: swap in the live data without a loading state
  useEffect(() => (path ? onAwake(path, () => load(stillWaiting())) : undefined), [path, load])
  const reload = useCallback(() => load(), [load])
  return { data, error, loading, reload, setData }
}

export type ThemePref = 'system' | 'light' | 'dark'
export function useTheme(): [ThemePref, (t: ThemePref) => void] {
  const read = (): ThemePref => { try { return (localStorage.getItem('theme') as ThemePref) || 'system' } catch { return 'system' } }
  const [theme, setTheme] = useState<ThemePref>(read)
  useEffect(() => {
    const el = document.documentElement
    if (theme === 'system') delete el.dataset.theme; else el.dataset.theme = theme
    try { theme === 'system' ? localStorage.removeItem('theme') : localStorage.setItem('theme', theme) } catch { /* private mode */ }
  }, [theme])
  return [theme, setTheme]
}

/** true when the page is in dark mode (system or forced), re-evaluated when it changes */
export function useIsDark() {
  const get = () => {
    const forced = document.documentElement.dataset.theme
    return forced ? forced === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches
  }
  const [dark, setDark] = useState(get)
  useEffect(() => {
    const mq = matchMedia('(prefers-color-scheme: dark)')
    const update = () => setDark(get())
    const obs = new MutationObserver(update)
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    mq.addEventListener('change', update)
    return () => { obs.disconnect(); mq.removeEventListener('change', update) }
  }, [])
  return dark
}

export function cssVar(name: string) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

/** whether a media query matches, kept up to date as the window is resized */
export function useMedia(query: string) {
  const [on, setOn] = useState(() => typeof matchMedia !== 'undefined' && matchMedia(query).matches)
  useEffect(() => {
    const mq = matchMedia(query)
    const update = () => setOn(mq.matches)
    update()
    mq.addEventListener('change', update)
    return () => mq.removeEventListener('change', update)
  }, [query])
  return on
}
