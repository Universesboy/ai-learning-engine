import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { post } from '../api'
import { fmtTime } from '../media'
import { Heard, announceHeard } from '../heard'

export interface PlayerHandle {
  seek: (t: number, play?: boolean) => void
  /** the current second, as far as the player knows it */
  time: () => number
  /** false for players that cannot report their position (Bilibili's embed) */
  timeKnown: boolean
  playing: () => boolean
  pause: () => void
  resume: () => void
}

interface Props {
  episodeId: number
  src: string
  kind: 'audio' | 'video'
  title: string
  artist: string
  /** where to start: a citation's second (?t=) wins over the saved position */
  startAt: number | null
  durationHint: number | null
  onTime?: (t: number) => void
  /** played to the end (a playlist moves on) */
  onEnded?: () => void
  /** start playing as soon as it can (the next episode of a playlist); a refused autoplay just waits for a tap */
  autoPlay?: boolean
  /** started or stopped (the mini player's button) */
  onPlayingChange?: (playing: boolean) => void
  /** the real length, once known */
  onDuration?: (sec: number) => void
}

const RATES = [1, 1.25, 1.5, 1.75, 2]
const SAVE_EVERY_MS = 10_000

/**
 * Audio/video player for a learning episode.
 * - The media element streams with HTTP Range (preload="metadata"), so seeking fetches only what is needed.
 * - The position is saved on the server every 10 s while playing, on pause and when the page is hidden
 *   (sendBeacon), so another device resumes at the same place.
 * - Media Session (https://developer.mozilla.org/docs/Web/API/Media_Session_API) puts the title and the
 *   ±15/30 s buttons on the lock screen and keeps position state in sync.
 * - After a network change the element is reloaded and returns to the last position.
 */
export const MediaPlayer = forwardRef<PlayerHandle, Props>(function MediaPlayer(
  { episodeId, src, kind, title, artist, startAt, durationHint, onTime, onEnded, autoPlay, onPlayingChange, onDuration }, ref) {
  const endedCb = useRef(onEnded)
  endedCb.current = onEnded
  const playingCb = useRef(onPlayingChange)
  playingCb.current = onPlayingChange
  const durationCb = useRef(onDuration)
  durationCb.current = onDuration
  const el = useRef<HTMLMediaElement | null>(null)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(startAt ?? 0)
  const [duration, setDuration] = useState(durationHint ?? 0)
  const [rate, setRate] = useState(() => { try { return Number(localStorage.getItem('media-rate')) || 1 } catch { return 1 } })
  const [error, setError] = useState<string | null>(null)
  const [scrub, setScrub] = useState<number | null>(null)
  const lastSaved = useRef(0)
  const lastPos = useRef(startAt ?? 0)
  const resumeAfterReload = useRef<{ t: number; play: boolean } | null>(null)
  const retries = useRef(0)
  const heard = useRef(new Heard())   // what was really played, for 听完就用上
  const touched = useRef(false)   // played or moved since this page opened; otherwise leaving saves nothing

  const knownDuration = useRef<number | null>(durationHint)
  const save = useCallback((beacon = false, completed = false) => {
    // after leaving the page React has already detached the element: fall back to what was last seen
    const a = el.current
    if (a && !a.seeking) heard.current.tick(a.currentTime, a.playbackRate)
    const position = a?.currentTime || lastPos.current
    const duration = a && isFinite(a.duration) ? a.duration : knownDuration.current
    const body = { position, duration, completed, heard: heard.current.report() }
    lastSaved.current = Date.now()
    const url = `/api/media/${episodeId}/progress`
    if (beacon && navigator.sendBeacon) {
      navigator.sendBeacon(url, new Blob([JSON.stringify(body)], { type: 'application/json' }))
    } else {
      post(url.replace('/api', ''), body).then(r => announceHeard(episodeId, r)).catch(() => { /* next save retries */ })
    }
  }, [episodeId])

  const seek = useCallback((t: number, play = false) => {
    const a = el.current
    if (!a) return
    if (!a.seeking) heard.current.tick(a.currentTime, a.playbackRate)
    a.currentTime = Math.max(0, Math.min(t, isFinite(a.duration) ? a.duration - 0.5 : t))
    setTime(a.currentTime); lastPos.current = a.currentTime; touched.current = true
    if (play) a.play().catch(() => {})
  }, [])
  /** Play from where it was. A stream that failed or that refuses to start again after a long pause in the background
   *  (iOS can drop it; the lock-screen Play button then does nothing) is reloaded and continues from the last position. */
  const resume = useCallback(() => {
    const a = el.current
    if (!a) return
    const reload = () => { resumeAfterReload.current = { t: lastPos.current, play: true }; a.load() }
    if (a.error || a.networkState === HTMLMediaElement.NETWORK_NO_SOURCE) { reload(); return }
    touched.current = true
    a.play().catch((e: DOMException) => {
      // refused (no tap) or interrupted by a pause: nothing to repair; anything else means the stream is gone
      if (e?.name !== 'NotAllowedError' && e?.name !== 'AbortError') reload()
    })
  }, [])

  useImperativeHandle(ref, () => ({
    seek,
    time: () => el.current?.currentTime ?? lastPos.current,
    timeKnown: true,
    playing: () => !!el.current && !el.current.paused,
    pause: () => el.current?.pause(),
    resume,
  }), [seek, resume])

  // start position once the metadata is known
  useEffect(() => {
    const a = el.current
    if (!a) return
    const onMeta = () => {
      setDuration(a.duration || durationHint || 0)
      const r = resumeAfterReload.current
      if (r) { a.currentTime = r.t; if (r.play) a.play().catch(() => {}); resumeAfterReload.current = null; return }
      if (startAt && startAt > 0) a.currentTime = startAt
      if (autoPlay) { touched.current = true; a.play().catch(() => {}) }
    }
    a.addEventListener('loadedmetadata', onMeta)
    return () => a.removeEventListener('loadedmetadata', onMeta)
  }, [src]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (el.current) el.current.playbackRate = rate; try { localStorage.setItem('media-rate', String(rate)) } catch { /* private mode */ } }, [rate])

  // Media Session: lock screen / notification controls
  useEffect(() => {
    const ms = navigator.mediaSession
    if (!ms) return
    try {
      ms.metadata = new MediaMetadata({ title, artist, album: '明辨',
        artwork: [{ src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png' }] })
      const handlers: [MediaSessionAction, MediaSessionActionHandler][] = [
        ['play', () => resume()],
        ['pause', () => el.current?.pause()],
        ['seekbackward', d => seek((el.current?.currentTime ?? 0) - (d.seekOffset || 15))],
        ['seekforward', d => seek((el.current?.currentTime ?? 0) + (d.seekOffset || 30))],
        ['seekto', d => { if (d.seekTime != null) seek(d.seekTime) }],
      ]
      for (const [a, h] of handlers) { try { ms.setActionHandler(a, h) } catch { /* not supported here */ } }
      return () => { for (const [a] of handlers) { try { ms.setActionHandler(a, null) } catch { /* ignore */ } } }
    } catch { return }
  }, [title, artist, seek, resume])
  // closing the player takes its card off the lock screen
  useEffect(() => () => { try { if (navigator.mediaSession) { navigator.mediaSession.metadata = null; navigator.mediaSession.playbackState = 'none' } } catch { /* ignore */ } }, [])

  const setSessionState = (st: MediaSessionPlaybackState) => { try { if (navigator.mediaSession) navigator.mediaSession.playbackState = st } catch { /* ignore */ } }
  const syncPositionState = () => {
    const a = el.current
    if (!a || !navigator.mediaSession?.setPositionState || !isFinite(a.duration)) return
    try { navigator.mediaSession.setPositionState({ duration: a.duration, playbackRate: a.playbackRate, position: Math.min(a.currentTime, a.duration) }) } catch { /* ignore */ }
  }

  // save when leaving or hiding the page (switching apps, locking the phone)
  useEffect(() => {
    const hide = () => { if (document.visibilityState === 'hidden' && touched.current) save(true) }
    const leave = () => { if (touched.current) save(true) }
    document.addEventListener('visibilitychange', hide)
    window.addEventListener('pagehide', leave)
    return () => { document.removeEventListener('visibilitychange', hide); window.removeEventListener('pagehide', leave); leave() }
  }, [save])

  const onTimeUpdate = () => {
    const a = el.current!
    if (scrub == null) setTime(a.currentTime)
    lastPos.current = a.currentTime
    if (!a.seeking) heard.current.tick(a.currentTime, a.playbackRate)
    if (!a.paused) touched.current = true
    onTime?.(a.currentTime)
    if (!a.paused && Date.now() - lastSaved.current > SAVE_EVERY_MS) { save(); syncPositionState() }
  }
  const onError = () => {
    // a dropped connection (network switch, long lock): reload and continue from where it was
    const a = el.current
    if (!a) return
    if (retries.current >= 3) { setError('音频加载失败，请检查网络后点播放重试'); return }
    retries.current += 1
    resumeAfterReload.current = { t: lastPos.current, play: playing }
    setTimeout(() => { a.load() }, 800 * retries.current)
  }

  const toggle = () => {
    const a = el.current!
    setError(null); retries.current = 0
    if (a.paused) {
      if (a.error) { resumeAfterReload.current = { t: lastPos.current, play: true }; a.load(); return }
      touched.current = true
      a.play().catch(e => setError(`无法播放：${e.message || e}`))
    } else a.pause()
  }

  const shown = scrub ?? time
  const common = {
    ref: (n: HTMLMediaElement | null) => { el.current = n },
    src, preload: 'metadata' as const,
    onPlay: () => { heard.current.anchor(el.current?.currentTime ?? 0); setPlaying(true); playingCb.current?.(true); setSessionState('playing'); syncPositionState() },
    onPause: () => { setPlaying(false); playingCb.current?.(false); setSessionState('paused'); save(); syncPositionState() },
    onEnded: () => { setPlaying(false); playingCb.current?.(false); setSessionState('paused'); save(false, true); endedCb.current?.() },
    onTimeUpdate, onError, onRateChange: syncPositionState, onSeeked: syncPositionState,
    onSeeking: () => heard.current.anchor(el.current?.currentTime ?? 0),
    onDurationChange: () => { const d = el.current?.duration; if (d && isFinite(d)) { setDuration(d); knownDuration.current = d; durationCb.current?.(d) } },
  }
  return (
    <div className={`player ${kind}`}>
      {kind === 'video'
        ? <video {...common} playsInline className="player-video" onClick={toggle} />
        : <audio {...common} />}
      <div className="player-bar">
        <input className="player-seek" type="range" min={0} max={duration || 1} step={1} value={Math.min(shown, duration || shown)}
          aria-label="播放进度" aria-valuetext={`${fmtTime(shown)} / ${fmtTime(duration)}`}
          onChange={e => setScrub(Number(e.target.value))}
          onPointerUp={() => { if (scrub != null) { seek(scrub); setScrub(null) } }}
          onKeyUp={() => { if (scrub != null) { seek(scrub); setScrub(null) } }} />
        <div className="player-times num"><span>{fmtTime(shown)}</span><span>-{fmtTime(Math.max(0, duration - shown))}</span></div>
        <div className="player-controls">
          <button className="pbtn rate" onClick={() => setRate(RATES[(RATES.indexOf(rate) + 1) % RATES.length] ?? 1)} aria-label={`倍速 ${rate}x，点按切换`}>{rate}x</button>
          <button className="pbtn" onClick={() => seek((el.current?.currentTime ?? 0) - 15)} aria-label="后退 15 秒">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5V2L7 6l5 4V7a6 6 0 1 1-6 6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /><text x="12" y="16.5" textAnchor="middle" fontSize="7" fill="currentColor">15</text></svg>
          </button>
          <button className="pbtn play" onClick={toggle} aria-label={playing ? '暂停' : '播放'}>
            {playing
              ? <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1.2" fill="currentColor" /><rect x="14" y="5" width="4" height="14" rx="1.2" fill="currentColor" /></svg>
              : <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13a1 1 0 0 0 1.5.86l10.4-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5Z" fill="currentColor" /></svg>}
          </button>
          <button className="pbtn" onClick={() => seek((el.current?.currentTime ?? 0) + 30)} aria-label="前进 30 秒">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5V2l5 4-5 4V7a6 6 0 1 0 6 6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /><text x="12" y="16.5" textAnchor="middle" fontSize="7" fill="currentColor">30</text></svg>
          </button>
          <span className="pbtn ghost" aria-hidden="true" />
        </div>
        {error && <p className="error mt-2">{error}</p>}
      </div>
    </div>
  )
})
