/**
 * While the container sleeps or wakes, the Worker answers a few read requests (lists, episode pages, 今天) from an
 * edge snapshot and marks them with the x-snapshot-at header (deploy/cloudflare/src/snapshot.ts). This keeps track
 * of which paths showed snapshot content, so a banner can say so and those pages can refresh once the app is up.
 */
export const SNAPSHOT_HEADER = 'x-snapshot-at'
export const AWAKE_EVENT = 'engine-awake'

const served = new Map<string, string>()   // api path → when its snapshot was saved (ISO)
const listeners = new Set<() => void>()
const emit = () => listeners.forEach(fn => fn())

export function noteResponse(path: string, savedAt: string | null) {
  if (savedAt) {
    if (served.get(path) === savedAt) return
    served.set(path, savedAt)
  } else if (!served.delete(path)) return
  emit()
}

/** The oldest snapshot time still on screen, or null when everything shown is live. */
export function oldestSnapshot(): string | null {
  let oldest: string | null = null
  for (const t of served.values()) if (!oldest || t < oldest) oldest = t
  return oldest
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

/** The app is up: pages showing snapshot content reload it quietly (AWAKE_EVENT carries their paths). */
export function markAwake() {
  const paths = new Set(served.keys())
  served.clear()
  emit()
  window.dispatchEvent(new CustomEvent<Set<string>>(AWAKE_EVENT, { detail: paths }))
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
