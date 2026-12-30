import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { post } from '../api'
import { Heard, announceHeard } from '../heard'
import type { PlayerHandle } from './MediaPlayer'

interface Props {
  episodeId: number
  embed: { kind: 'youtube' | 'bilibili'; id: string }
  startAt: number | null
  onTime?: (t: number) => void
  /** YouTube reports the end (state 0); a Bilibili embed tells nothing, so a playlist waits for a tap there */
  onEnded?: () => void
  /** the next episode of a playlist starts by itself (the browser may still ask for a tap) */
  autoPlay?: boolean
  onPlayingChange?: (playing: boolean) => void
  onDuration?: (sec: number) => void
}

const YT = 'https://www.youtube.com'

/**
 * A YouTube or Bilibili video played in the site's own embedded player.
 *
 * YouTube: with enablejsapi=1 the player reports its state by postMessage once the page sends
 * {"event":"listening"}; commands (seekTo, pauseVideo, playVideo) go the same way. This is the protocol
 * YouTube's own iframe_api script uses (https://developers.google.com/youtube/iframe_api_reference), without
 * loading that script. The current second feeds notes, the transcript and the saved position.
 *
 * Bilibili's embed (player.bilibili.com/player.html) has no public API for reading the time, so a note asks
 * for the time by hand, and jumping reloads the player at ?t=.
 */
export const EmbedPlayer = forwardRef<PlayerHandle, Props>(function EmbedPlayer({ episodeId, embed, startAt, onTime, onEnded, autoPlay, onPlayingChange, onDuration }, ref) {
  const endedCb = useRef(onEnded)
  endedCb.current = onEnded
  const timeCb = useRef(onTime)
  timeCb.current = onTime
  const playingCb = useRef(onPlayingChange)
  playingCb.current = onPlayingChange
  const durationCb = useRef(onDuration)
  durationCb.current = onDuration
  const frame = useRef<HTMLIFrameElement>(null)
  const time = useRef(startAt ?? 0)
  const playing = useRef(false)
  const heard = useRef(new Heard())   // what was really played, for 听完就用上 (YouTube only: Bilibili tells nothing)
  const rate = useRef(1)
  const length = useRef<number | null>(null)
  const lastSaved = useRef(0)
  const [biliStart, setBiliStart] = useState(startAt ?? 0)
  const [biliAuto, setBiliAuto] = useState(!!autoPlay)
  const yt = embed.kind === 'youtube'

  const send = (func: string, args: unknown[] = []) =>
    frame.current?.contentWindow?.postMessage(JSON.stringify({ event: 'command', func, args, id: 1, channel: 'widget' }), YT)

  useEffect(() => {
    if (!yt) return
    const save = (beacon = false) => {
      const data = { position: time.current, duration: length.current, heard: heard.current.report() }
      const body = JSON.stringify(data)
      lastSaved.current = Date.now()
      if (beacon && navigator.sendBeacon) navigator.sendBeacon(`/api/media/${episodeId}/progress`, new Blob([body], { type: 'application/json' }))
      else post(`/media/${episodeId}/progress`, data).then(r => announceHeard(episodeId, r)).catch(() => {})
    }
    const onMsg = (e: MessageEvent) => {
      if (e.origin !== YT || e.source !== frame.current?.contentWindow) return
      let d: any
      try { d = typeof e.data === 'string' ? JSON.parse(e.data) : e.data } catch { return }
      const info = d?.info
      if (d?.event === 'infoDelivery' && info) {
        if (typeof info.currentTime === 'number') {
          if (playing.current) heard.current.tick(info.currentTime, rate.current)
          else heard.current.anchor(info.currentTime)
          time.current = info.currentTime; timeCb.current?.(info.currentTime)
        }
        if (typeof info.playbackRate === 'number') rate.current = info.playbackRate
        if (typeof info.duration === 'number' && info.duration > 0) { length.current = info.duration; durationCb.current?.(info.duration) }
        if (typeof info.playerState === 'number') {
          const was = playing.current
          playing.current = info.playerState === 1
          if (was !== playing.current) playingCb.current?.(playing.current)
          if (was && !playing.current) save()
          if (was && info.playerState === 0) endedCb.current?.()
        }
        if (playing.current && Date.now() - lastSaved.current > 10_000) save()
      }
    }
    window.addEventListener('message', onMsg)
    const hide = () => { if (document.visibilityState === 'hidden' && time.current > 0) save(true) }
    document.addEventListener('visibilitychange', hide)
    return () => { window.removeEventListener('message', onMsg); document.removeEventListener('visibilitychange', hide); if (time.current > 0) save(true) }
  }, [yt, episodeId]) // eslint-disable-line react-hooks/exhaustive-deps

  const listen = () => {
    // ask for state updates; repeated a few times because the player may not be ready at onLoad
    let n = 0
    const tick = () => {
      frame.current?.contentWindow?.postMessage(JSON.stringify({ event: 'listening', id: 1, channel: 'widget' }), YT)
      if (++n < 5) setTimeout(tick, 600)
    }
    tick()
  }

  useImperativeHandle(ref, () => ({
    seek: (t: number, play = false) => {
      time.current = t
      if (yt) { send('seekTo', [t, true]); if (play) send('playVideo') }
      else { setBiliStart(Math.floor(t)); setBiliAuto(play) }
    },
    time: () => time.current,
    timeKnown: yt,
    playing: () => playing.current,
    pause: () => { if (yt) send('pauseVideo') },
    resume: () => { if (yt) send('playVideo') },
  }), [yt]) // eslint-disable-line react-hooks/exhaustive-deps

  const [bv, page] = embed.id.split('?p=')
  const src = yt
    ? `${YT}/embed/${encodeURIComponent(embed.id)}?enablejsapi=1&playsinline=1&rel=0&origin=${encodeURIComponent(location.origin)}${startAt ? `&start=${Math.floor(startAt)}` : ''}${autoPlay ? '&autoplay=1' : ''}`
    : `https://player.bilibili.com/player.html?bvid=${encodeURIComponent(bv)}&page=${page || 1}&t=${biliStart}&autoplay=${biliAuto ? 1 : 0}&high_quality=1&danmaku=0`
  // only the frame: it lives in the app-wide player layer, which follows the video box on the page (NowPlaying.tsx)
  return (
    <iframe key={yt ? 'yt' : `bili-${biliStart}`} ref={frame} src={src} title="视频播放器" onLoad={yt ? listen : undefined}
      allow="autoplay; encrypted-media; picture-in-picture; fullscreen" allowFullScreen
      referrerPolicy="strict-origin-when-cross-origin" sandbox="allow-scripts allow-same-origin allow-presentation allow-popups" />
  )
})
