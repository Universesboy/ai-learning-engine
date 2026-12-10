/**
 * While the container sleeps or wakes, the Worker answers a few read requests (lists, episode pages, 今天) from an
 * edge snapshot and marks them with the x-snapshot-at header (deploy/cloudflare/src/snapshot.ts). This keeps track
 * of which paths showed snapshot content, so a banner can say so and those pages can refresh once the app is up.
 */
export const SNAPSHOT_HEADER = 'x-snapshot-at'
export const AWAKE_EVENT = 'engine-awake'

const served = new Map<string, string>()   // api path → when its snapshot was saved (ISO), '' = waiting for the app
let waking = false                          // the app was found asleep (or a request said it is starting)
let gaveUp = false                          // waited far longer than a wake takes: show errors again
const listeners = new Set<() => void>()
const emit = () => listeners.forEach(fn => fn())

export function noteResponse(path: string, savedAt: string | null) {
  if (savedAt) {
    if (served.get(path) === savedAt) return
    served.set(path, savedAt)
  } else if (!served.delete(path)) return
  emit()
}

/** A GET answered "starting, try again" (503): reload it once the app is up. */
export function noteWaking(path: string) {
  if (gaveUp) return   // stopped waiting: the page shows its error and retry button instead
  if (!served.has(path)) served.set(path, '')
  waking = true
  emit()
}

/** The app was found asleep before any snapshot showed (the banner checks once when the page opens). */
export function setWaking() {
  if (waking) return
  waking = true
  emit()
}

/** The oldest snapshot time still on screen, or null when nothing shown is a snapshot. */
export function oldestSnapshot(): string | null {
  let oldest: string | null = null
  for (const t of served.values()) if (t && (!oldest || t < oldest)) oldest = t
  return oldest
}

/** Whether the banner should show: snapshot content on screen, or the app is still waking. */
export function isWaking(): boolean {
  return waking || served.size > 0
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

/** The app is up: pages showing snapshot content reload it quietly (AWAKE_EVENT carries their paths). */
export function markAwake(): number {
  const paths = new Set(served.keys())
  served.clear()
  waking = false
  gaveUp = false
  emit()
  window.dispatchEvent(new CustomEvent<Set<string>>(AWAKE_EVENT, { detail: paths }))
  return paths.size
}

/** Waking took far longer than usual (a crash loop?): stop waiting and let pages show their errors and retry buttons. */
export function giveUp() {
  const paths = new Set(served.keys())
  served.clear()
  waking = false
  gaveUp = true
  emit()
  window.dispatchEvent(new CustomEvent<Set<string>>(AWAKE_EVENT, { detail: paths }))   // reload: errors now show
}

/** Whether a "still starting" error should keep the page loading rather than show the error. */
export function stillWaiting(): boolean {
  return !gaveUp
}

/** Runs fn when the app is up and this path was a snapshot or waiting: for callers of api() outside useApi. */
export function onAwake(path: string, fn: () => void): () => void {
  const handler = (e: Event) => { if ((e as CustomEvent<Set<string>>).detail?.has(path)) fn() }
  window.addEventListener(AWAKE_EVENT, handler)
  return () => window.removeEventListener(AWAKE_EVENT, handler)
}

/** "3 分钟前" style age of a snapshot. */
export function ageText(savedAt: string, now = Date.now()): string {
  const min = Math.max(0, Math.round((now - Date.parse(savedAt)) / 60000))
  if (!Number.isFinite(min)) return '之前'
  if (min < 1) return '刚刚'
  if (min < 60) return `${min} 分钟前`
  if (min < 48 * 60) return `${Math.round(min / 60)} 小时前`
  return `${Math.round(min / 1440)} 天前`
}
