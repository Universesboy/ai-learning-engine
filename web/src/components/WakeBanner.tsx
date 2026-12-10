import { useEffect, useState } from 'react'
import { ageText, markAwake, oldestSnapshot, subscribe } from '../wake'

const POLL_MS = 3000

/**
 * Shown while some of the page came from an edge snapshot because the app was asleep: says how old it is, asks the
 * Worker every few seconds whether the app is up (asking also keeps it waking), then refreshes those pages quietly.
 * Playback never waits for this: media files come straight from storage.
 */
export default function WakeBanner() {
  const [since, setSince] = useState<string | null>(oldestSnapshot)
  const [done, setDone] = useState(false)
  useEffect(() => subscribe(() => setSince(oldestSnapshot())), [])
  useEffect(() => {
    if (!since) return
    let stop = false
    let timer = 0
    const check = async () => {
      try {
        const r = await fetch('/api/engine-state', { cache: 'no-store' })
        const { ready } = r.ok ? await r.json() as { ready?: boolean } : { ready: false }
        if (stop) return
        if (ready) { markAwake(); setDone(true); window.setTimeout(() => setDone(false), 2500); return }
      } catch { /* offline for a moment: ask again */ }
      if (!stop) timer = window.setTimeout(check, POLL_MS)
    }
    timer = window.setTimeout(check, POLL_MS)
    return () => { stop = true; window.clearTimeout(timer) }
  }, [since])
  if (since) return (
    <div className="wake-bar" role="status">
      <span className="wake-dot" aria-hidden="true" />
      <span>学习引擎正在唤醒，先显示{/^\d/.test(ageText(since)) ? ' ' : ''}{ageText(since)}保存的内容，可以直接播放。</span>
    </div>
  )
  if (done) return <div className="wake-bar ok" role="status"><span>已唤醒，内容已更新</span></div>
  return null
}
