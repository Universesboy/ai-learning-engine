import { createContext, ReactNode, useCallback, useContext, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useLocation, useNavigate } from 'react-router-dom'
import { MediaPlayer, PlayerHandle } from './MediaPlayer'
import { EmbedPlayer } from './EmbedPlayer'

/**
 * One player for the whole app, so an episode keeps playing when you leave its page (YouTube-style mini player).
 *
 * - Audio and uploaded video: the <audio>/<video> element is created once per episode and moved with appendChild
 *   between the episode page (its slot in the sticky block) and the mini player. A media element moved within the
 *   document keeps playing (it is only paused when it stays out of the document), so nothing restarts or re-buffers.
 * - YouTube / Bilibili: moving an iframe reloads it, and Safari has no state-keeping move (Element.moveBefore,
 *   WebKit bug 281223). So the iframe never moves: it sits in a fixed layer that follows a box on the page
 *   (the episode's video box, or the mini player's thumbnail box).
 * - Lock screen / Control Center controls (Media Session) live with the player, so they stay while you browse.
 *
 * iOS does not offer picture-in-picture to a Home Screen web app (WebKit bug 303885), so outside the app only sound
 * goes on: audio keeps playing in the background, a video pauses when the app is left.
 */

export type TrackMedia =
  | { kind: 'audio' | 'video'; src: string; durationHint: number | null }
  | { kind: 'embed'; embed: { kind: 'youtube' | 'bilibili'; id: string } }

export interface Track {
  episodeId: number
  /** the episode page to go back to */
  link: string
  title: string
  artist: string
  media: TrackMedia
  startAt: number | null
  autoPlay: boolean
}

interface Listener { onTime?: (t: number) => void; onEnded?: () => void }

interface NowPlaying {
  track: Track | null
  playing: boolean
  /** the player of `track`; null until it has mounted */
  handle: { readonly current: PlayerHandle | null }
  load: (t: Track) => void
  close: () => void
  /** an episode page shows the player: `slot` takes the audio/video element, `frame` is the box an embedded player covers */
  attach: (episodeId: number, slot: HTMLElement | null, frame: HTMLElement | null) => () => void
  /** time and end of `episodeId`, while it is the one playing */
  listen: (episodeId: number, l: Listener) => () => void
}

const Ctx = createContext<NowPlaying | null>(null)

export function useNowPlaying() {
  const c = useContext(Ctx)
  if (!c) throw new Error('useNowPlaying outside NowPlayingProvider')
  return c
}

type Attached = { episodeId: number; slot: HTMLElement | null; frame: HTMLElement | null }

/** Keeps `layer` (position: fixed) over `target`, clipped to the sticky block it sits in. Runs for a moment after
 *  anything that can move the page (scroll, resize, a tap, a layout change), then rests. */
function useFollow(layer: HTMLElement | null, target: HTMLElement | null) {
  useLayoutEffect(() => {
    if (!layer) return
    if (!target) { layer.style.visibility = 'hidden'; return }
    let raf = 0, until = 0, last = ''
    const place = () => {
      const r = target.getBoundingClientRect()
      const box = target.closest<HTMLElement>('.player-sticky')?.getBoundingClientRect()
      const clipTop = box ? Math.max(0, box.top - r.top) : 0
      const clipBottom = box ? Math.max(0, r.bottom - box.bottom) : 0
      const css = `${r.left},${r.top},${r.width},${r.height},${clipTop},${clipBottom}`
      if (css === last) return
      last = css
      const s = layer.style
      s.visibility = r.width > 0 && r.height > 0 ? 'visible' : 'hidden'
      s.transform = `translate(${r.left}px, ${r.top}px)`
      s.width = `${r.width}px`
      s.height = `${r.height}px`
      s.clipPath = clipTop || clipBottom ? `inset(${clipTop}px 0 ${clipBottom}px 0)` : ''
    }
    const loop = () => { place(); raf = performance.now() < until ? requestAnimationFrame(loop) : 0 }
    const kick = () => { until = performance.now() + 900; if (!raf) raf = requestAnimationFrame(loop) }
    place(); kick()
    const opts = { capture: true, passive: true } as const
    const events = ['scroll', 'resize', 'pointerdown', 'pointerup', 'click', 'keydown', 'transitionend', 'animationend'] as const
    for (const e of events) (e === 'resize' ? window : document).addEventListener(e, kick, opts)
    const vv = window.visualViewport
    vv?.addEventListener('resize', kick); vv?.addEventListener('scroll', kick)
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(kick) : null
    ro?.observe(target); ro?.observe(document.body)
    return () => {
      cancelAnimationFrame(raf)
      for (const e of events) (e === 'resize' ? window : document).removeEventListener(e, kick, opts)
      vv?.removeEventListener('resize', kick); vv?.removeEventListener('scroll', kick)
      ro?.disconnect()
    }
  }, [layer, target])
}

const PlayIcon = () => <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13a1 1 0 0 0 1.5.86l10.4-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5Z" fill="currentColor" /></svg>
const PauseIcon = () => <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1.2" fill="currentColor" /><rect x="14" y="5" width="4" height="14" rx="1.2" fill="currentColor" /></svg>

export function NowPlayingProvider({ children }: { children: ReactNode }) {
  const [track, setTrack] = useState<Track | null>(null)
  const [nonce, setNonce] = useState(0)   // a new load of the same episode starts a fresh player
  const [playing, setPlaying] = useState(false)
  const [attached, setAttached] = useState<Attached | null>(null)
  const handle = useRef<PlayerHandle | null>(null)
  const durationRef = useRef(0)   // for the mini player's progress line
  const listeners = useRef(new Map<number, Listener>())
  const trackRef = useRef(track)
  trackRef.current = track
  const [host] = useState(() => { const d = document.createElement('div'); d.className = 'np-host'; return d })
  const park = useRef<HTMLDivElement>(null)
  const [miniBox, setMiniBox] = useState<HTMLDivElement | null>(null)
  const [layer, setLayer] = useState<HTMLDivElement | null>(null)
  const bar = useRef<HTMLSpanElement>(null)
  const nav = useNavigate()
  const { pathname } = useLocation()

  const load = useCallback((t: Track) => {
    handle.current = null
    durationRef.current = t.media.kind === 'embed' ? 0 : t.media.durationHint ?? 0
    setPlaying(false)
    setTrack(t)
    setNonce(n => n + 1)
  }, [])
  const close = useCallback(() => { handle.current?.pause(); handle.current = null; setPlaying(false); setTrack(null) }, [])
  const attach = useCallback((episodeId: number, slot: HTMLElement | null, frame: HTMLElement | null) => {
    setAttached({ episodeId, slot, frame })
    return () => {
      // move the element out before React takes the page (and the slot) away, so it never leaves the document
      if (slot && host.parentNode === slot && park.current) park.current.appendChild(host)
      setAttached(a => (a && a.episodeId === episodeId && a.slot === slot && a.frame === frame ? null : a))
    }
  }, [host])
  const listen = useCallback((episodeId: number, l: Listener) => {
    listeners.current.set(episodeId, l)
    return () => { if (listeners.current.get(episodeId) === l) listeners.current.delete(episodeId) }
  }, [])

  const here = !!track && attached?.episodeId === track.episodeId
  const embed = track?.media.kind === 'embed'
  const onReader = pathname.startsWith('/read/')

  // where the audio/video element lives: the episode page's slot, else the mini player
  useLayoutEffect(() => {
    if (!track || embed) return
    const target = here && attached?.slot ? attached.slot : miniBox ?? park.current
    if (target && host.parentNode !== target) target.appendChild(host)
  }, [track, embed, here, attached, miniBox, host])

  // an embedded player stays where it is and its layer follows the box it should cover
  useFollow(embed ? layer : null, embed ? (here ? attached?.frame ?? null : miniBox) : null)

  const onTime = useCallback((t: number) => {
    const tr = trackRef.current
    if (!tr) return
    listeners.current.get(tr.episodeId)?.onTime?.(t)
    if (bar.current && durationRef.current) bar.current.style.width = `${Math.min(100, (t / durationRef.current) * 100)}%`
  }, [])
  const onEnded = useCallback(() => { const tr = trackRef.current; if (tr) listeners.current.get(tr.episodeId)?.onEnded?.() }, [])
  const onDuration = useCallback((d: number) => { durationRef.current = d }, [])

  const value = useMemo<NowPlaying>(() => ({ track, playing, handle, load, close, attach, listen }), [track, playing, load, close, attach, listen])

  const media = track?.media
  const player = !track || !media ? null
    : media.kind === 'embed'
      ? <EmbedPlayer key={`${track.episodeId}-${nonce}`} ref={handle} episodeId={track.episodeId} embed={media.embed} startAt={track.startAt}
          autoPlay={track.autoPlay} onTime={onTime} onEnded={onEnded} onPlayingChange={setPlaying} onDuration={onDuration} />
      : <MediaPlayer key={`${track.episodeId}-${nonce}`} ref={handle} episodeId={track.episodeId} src={media.src} kind={media.kind}
          title={track.title} artist={track.artist} startAt={track.startAt} durationHint={media.durationHint} autoPlay={track.autoPlay}
          onTime={onTime} onEnded={onEnded} onPlayingChange={setPlaying} onDuration={onDuration} />

  const open = () => { if (track) nav(track.link) }
  const toggle = () => { const p = handle.current; if (!p) return; if (p.playing()) p.pause(); else p.resume() }
  return (
    <Ctx.Provider value={value}>
      {children}
      <div ref={park} className="np-park" aria-hidden="true" />
      {media?.kind !== 'embed' && player && createPortal(player, host)}
      {media?.kind === 'embed' && <div ref={setLayer} className={`np-layer${here ? ' here' : ' mini'}${onReader ? ' away' : ''}`}>{player}</div>}
      {/* stays mounted on the episode's own page (hidden), so the element moves straight from here to the page */}
      {track && (
        <div className={`np-mini ${media?.kind ?? ''}${onReader || here ? ' away' : ''}`} role="region" aria-label="正在播放" aria-hidden={here || undefined}>
          <span className="np-mini-progress" aria-hidden="true"><span ref={bar} /></span>
          <div ref={setMiniBox} className="np-mini-media" onClick={media?.kind === 'audio' ? open : undefined}>
            {media?.kind === 'audio' && <span className="np-mini-badge" aria-hidden="true">{track.artist.slice(0, 2)}</span>}
          </div>
          <button className="np-mini-text" onClick={open} aria-label={`回到正在播放的这一集：${track.title}`}>
            <b>{track.title}</b><span>{track.artist}</span>
          </button>
          {!(media?.kind === 'embed' && media.embed.kind === 'bilibili') &&   /* Bilibili's embed takes no commands */
            <button className="pbtn np-mini-btn" onClick={toggle} aria-label={playing ? '暂停' : '播放'}>{playing ? <PauseIcon /> : <PlayIcon />}</button>}
          <button className="pbtn np-mini-btn" onClick={close} aria-label="关闭播放">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>
          </button>
        </div>
      )}
    </Ctx.Provider>
  )
}
