import { useEffect, useState } from 'react'
import { ageText, giveUp, isWaking, markAwake, oldestSnapshot, setWaking, subscribe } from '../wake'

const POLL_MS = 3000
const GIVE_UP_MS = 8 * 60_000   // a wake takes one or two minutes; the old waking page also stopped at 8

async function engineReady(): Promise<boolean> {
  const r = await fetch('/api/engine-state', { cache: 'no-store' })
  if (r.status === 404) return true   // run locally without the Cloudflare Worker: nothing sleeps
  return r.ok ? Boolean(((await r.json()) as { ready?: boolean }).ready) : false
}

/**
 * The app sleeps after a while; waking takes a minute or two. The page itself and media files never wait for it,
 * and some lists and episode pages show an edge snapshot meanwhile. This banner says so (and how old the snapshot
 * is), asks the Worker every few seconds whether the app is up (asking also keeps it waking), then refreshes the
 * pages that showed a snapshot or were waiting. It checks once when the site opens, so pages without a snapshot
 * say "waking" instead of loading silently.
 */
export default function WakeBanner() {
  const [waking, setWakingState] = useState(isWaking)
  const [since, setSince] = useState<string | null>(oldestSnapshot)
  const [done, setDone] = useState(false)
  useEffect(() => subscribe(() => { setWakingState(isWaking()); setSince(oldestSnapshot()) }), [])
  useEffect(() => { engineReady().then(ready => { if (!ready) setWaking() }).catch(() => {}) }, [])
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    if (!waking) return
    let stop = false
    let timer = 0
    let waited = 0              // only time the page was visible counts toward giving up
    let last = Date.now()
    setSlow(false)
    const check = async () => {
      if (stop) return
      const now = Date.now()
      if (!document.hidden) waited += now - last
      last = now
      if (document.hidden) { timer = window.setTimeout(check, POLL_MS); return }   // no wake-ups from a background tab
      try {
        if (await engineReady()) {
          if (stop) return
          setSlow(false)
          if (markAwake() > 0) { setDone(true); window.setTimeout(() => setDone(false), 2500) }
          return
        }
      } catch { /* offline for a moment: ask again */ }
      if (stop) return
      if (waited > GIVE_UP_MS) { setSlow(true); giveUp(); return }
      timer = window.setTimeout(check, POLL_MS)
    }
    timer = window.setTimeout(check, POLL_MS)
    return () => { stop = true; window.clearTimeout(timer) }
  }, [waking])
  if (waking) {
    const age = since ? ageText(since) : null
    return (
      <div className="wake-bar" role="status">
        <span className="wake-dot" aria-hidden="true" />
        <span>{age
          ? <>学习引擎正在唤醒，先显示{/^\d/.test(age) ? ' ' : ''}{age}保存的内容，可以直接播放。</>
          : '学习引擎正在唤醒，一两分钟后自动加载。'}</span>
      </div>
    )
  }
  if (slow) return <div className="wake-bar" role="status"><span>唤醒比平时久很多，可能出了问题。过一会儿手动刷新再试。</span></div>
  if (done) return <div className="wake-bar ok" role="status"><span>已唤醒，内容已更新</span></div>
  return null
}
