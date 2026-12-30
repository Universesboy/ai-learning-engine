import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { patch, post } from '../api'
import { useApi, useMedia } from '../hooks'
import { useTitle } from '../nav'
import { Dot, ErrorBox, Skeleton } from '../components/ui'
import { JobPanel } from '../components/JobPanel'
import type { PlayerHandle } from '../components/MediaPlayer'
import { Track, useNowPlaying } from '../components/NowPlaying'
import { TopicPicker } from '../components/Topics'
import { CategoryPicker, NextUp, PlaylistMenu, playlistLink, useNextUp } from '../components/Organize'
import { ComposerHandle, NoteComposer, NoteContext, NoteItem } from '../components/Notes'
import { EpisodeDetail, SourceType, SOURCE_LABEL, fmtDuration, fmtTime } from '../media'
import { useVoiceMode } from '../voice'
import { ListenedCard } from '../components/Listened'
import { HEARD_EVENT } from '../heard'

/** index of the cue playing at t (cues are sorted by start) */
function cueAt(cues: EpisodeDetail['cues'], t: number) {
  let lo = 0, hi = cues.length - 1, ans = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (cues[mid][0] <= t + 0.05) { ans = mid; lo = mid + 1 } else hi = mid - 1
  }
  return ans
}

/** Height the sticky player block covers at the top of the page once stuck: the whole block when the player stays
 *  (audio, a pinned video), only the 记一下 bar when the video scrolls away above it (negative sticky top). */
function stickyOffset() {
  const el = document.querySelector<HTMLElement>('.player-sticky')
  if (!el) return 0
  const cs = getComputedStyle(el)
  return cs.position === 'sticky' ? Math.max(0, el.offsetHeight + Math.min(0, parseFloat(cs.top) || 0)) : 0
}

/** Brings a video that scrolled away above the 记一下 bar back into view; returns whether it scrolled. */
function revealPlayer(el: HTMLElement | null) {
  if (!el) return false
  const top = el.getBoundingClientRect().top
  if (top >= -1 && top <= window.innerHeight * 0.6) return false   // in view (pinned, audio, or near the top)
  // side by side the title block is drawn under the video (CSS order), so the video itself is the top to go back to
  const prev = el.closest('.episode.beside') ? null : el.previousElementSibling
  const before = prev?.getBoundingClientRect().bottom ?? top
  window.scrollTo({ top: Math.max(0, before + window.scrollY - 8), behavior: 'smooth' })
  return true
}

function Transcript({ cues, current, simplified, onPick, force, marks, holdWindow }: { cues: EpisodeDetail['cues']; current: number; simplified: boolean; onPick: (t: number) => void; force: number; marks: Set<number>; holdWindow: { current: number } }) {
  const box = useRef<HTMLDivElement>(null)
  const userScroll = useRef(0)
  const last = useRef(-1)
  const forced = useRef(force)
  const hidden = useRef(false)
  useEffect(() => {
    const b = box.current
    // hidden (another tab on phones): keep the jump, and catch up with the playing line once it shows again
    if (b && b.offsetParent === null) { hidden.current = true; last.current = current; return }
    const prev = last.current
    last.current = current
    // a jump, the first line once the page opens mid-episode (resume, a citation link), or shown again
    const isForced = forced.current !== force || (prev < 0 && current > 0) || hidden.current
    hidden.current = false
    forced.current = force
    if (!b || current < 0 || (!isForced && Date.now() - userScroll.current < 6000)) return
    const node = b.querySelector<HTMLElement>(`[data-i="${current}"]`)
    if (!node) return
    if (b.scrollHeight > b.clientHeight + 1) {   // wide screens: the transcript scrolls in its own box
      b.scrollTo({ top: node.offsetTop - b.clientHeight / 3, behavior: 'smooth' })
      return
    }
    if (b.closest('.episode.beside')) return   // beside the video: a short transcript fits its panel, nothing to scroll
    // phones: the transcript is part of the page; follow only while the reader is looking at it, and not while the
    // page is on its way back up to the video (a jump from a note or the 学习 tab)
    if (Date.now() - holdWindow.current < 1500) return
    const top = stickyOffset()
    if (!isForced) {
      const r = b.querySelector<HTMLElement>(`[data-i="${prev}"]`)?.getBoundingClientRect()
      if (!r || r.bottom < top || r.top > window.innerHeight) return
    }
    window.scrollTo({ top: node.getBoundingClientRect().top + window.scrollY - top - 12, behavior: 'smooth' })
  }, [current, force])
  return (
    <div className="transcript" ref={box} onWheel={() => { userScroll.current = Date.now() }} onTouchMove={() => { userScroll.current = Date.now() }}>
      {cues.map((c, i) => (
        <button key={i} data-i={i} className={`cue${i === current ? ' on' : ''}`} onClick={() => { userScroll.current = 0; onPick(c[0]) }}>
          <span className="cue-t num">{fmtTime(c[0])}</span><span className="cue-text">{simplified ? c[3] : c[2]}</span>{marks.has(i) && <span className="cue-note" title="这里记过想法">✎</span>}
        </button>
      ))}
    </div>
  )
}

/** An episode without subtitles: upload a .vtt/.srt, or let AI make them (cost shown first). */
function Subtitles({ d, reload }: { d: EpisodeDetail; reload: () => void }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const file = useRef<HTMLInputElement>(null)
  const tr = d.transcribe
  const running = tr?.status === 'running'
  useEffect(() => {
    if (!running) return
    const t = setInterval(reload, 8000)
    return () => clearInterval(t)
  }, [running, reload])
  const upload = async (f: File) => {
    setBusy(true); setErr(null)
    const fd = new FormData(); fd.append('file', f)
    try {
      const r = await fetch(`/api/media/${d.episode.id}/subtitles`, { method: 'POST', body: fd })
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `上传失败（${r.status}）`)
      reload()
    } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  const generate = async () => {
    setBusy(true); setErr(null)
    try { await post(`/media/${d.episode.id}/transcribe`); reload() } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  return (
    <section className="panel stack">
      <h2>学习</h2>
      <p className="muted"><b>还没有字幕。</b>现在就能听、能记想法；有了字幕才能搜索原话、生成知识点、出题和复习。</p>
      {running ? <p className="muted"><span className="pulse-dot" />AI 正在听这一集并生成字幕，一小时的音频大约要几分钟，可以先离开。</p> : (
        <div className="row wrap">
          {tr?.available && (
            <button className="btn primary" disabled={busy} onClick={generate}>
              AI 生成字幕{tr.estimate_usd != null && <span className="btn-note">约 ${tr.estimate_usd < 0.01 ? tr.estimate_usd.toFixed(3) : tr.estimate_usd.toFixed(2)}</span>}
            </button>
          )}
          <input ref={file} type="file" accept=".vtt,.srt,text/vtt" hidden onChange={e => { const f = e.target.files?.[0]; if (f) upload(f); e.target.value = '' }} />
          <button className="btn" disabled={busy} onClick={() => file.current?.click()}>上传字幕文件（.vtt / .srt）</button>
        </div>
      )}
      {tr?.status === 'failed' && <p className="error">上次生成失败：{tr.error}</p>}
      {tr && !tr.available && !running && d.episode.media_url && <p className="faint">AI 生成字幕只在线上版本可用。</p>}
      {err && <p className="error">{err}</p>}
    </section>
  )
}

function Learn({ d, reload, jump }: { d: EpisodeDetail; reload: () => void; jump: (t: number) => void }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const ep = d.episode
  if (ep.transcript_status !== 'ready') return <Subtitles d={d} reload={reload} />
  const start = async () => {
    setBusy(true); setErr(null)
    try { await post(`/media/${ep.id}/learn`); reload() } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  const mapped = d.chapters.filter(c => c.map_status === 'done').length
  const running = d.job && ['queued', 'running'].includes(d.job.status)
  const byChapter = new Map<number, typeof d.concepts>()
  for (const c of d.concepts) byChapter.set(c.chapter_id, [...(byChapter.get(c.chapter_id) ?? []), c])
  return (
    <section className="panel stack">
      <div className="row">
        <h2 className="grow">学习</h2>
        {d.estimate && !running && (
          <button className="btn primary" disabled={busy} onClick={start}>
            {busy ? '正在开始……' : mapped ? `继续生成其余 ${d.estimate.chapters} 段` : '开始学习'}
            <span className="btn-note">约 ${d.estimate.usd.toFixed(2)}</span>
          </button>
        )}
      </div>
      {!d.concepts.length && !running && (
        <p className="muted">「开始学习」会让 AI 读这一集的字幕（分成 {d.chapters.length} 段，每段约 20 分钟），整理出知识点、例子和容易混淆的地方。
          之后可以听讲解、做练习，知识点会进入复习队列。每个知识点都标着它在音频里的时间，点一下就跳回去听原话。</p>
      )}
      {err && <p className="error">{err}</p>}
      {d.job && <JobPanel bookId={ep.id} onChange={reload} />}
      {d.chapters.map(ch => {
        const cs = byChapter.get(ch.id) ?? []
        return (
          <div key={ch.id} className="ep-chapter">
            <div className="row">
              <button className="time-chip" onClick={() => jump(ch.t_start ?? 0)} aria-label={`从 ${fmtTime(ch.t_start)} 开始播放`}>▶ {fmtTime(ch.t_start)}</button>
              <h3 className="grow">{ch.title.replace(/（.*）$/, '')}</h3>
              <span className="faint">{ch.map_status === 'done' ? `${ch.concepts} 个知识点${ch.mastered ? `，已掌握 ${ch.mastered}` : ''}`
                : ch.map_status === 'running' ? '整理中…' : ch.map_status === 'failed' ? '整理失败' : ch.map_status === 'pending' ? '排队中' : '未整理'}</span>
            </div>
            {ch.summary && <p className="muted ep-summary">{ch.summary}</p>}
            {cs.length > 0 && (
              <div className="ep-concepts">
                {cs.map(c => (
                  <div key={c.id} className="ep-concept">
                    <Link to={`/concept/${c.id}`} className="ep-concept-name"><Dot status={c.status} />{c.name}</Link>
                    <span className="cites">
                      {c.cites.filter(x => x.t != null).slice(0, 3).map(x => (
                        <button key={x.page} className="time-chip" onClick={() => jump(x.t!)} aria-label={`跳到 ${fmtTime(x.t)} 听原话`}>{fmtTime(x.t)}</button>
                      ))}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )
      })}
    </section>
  )
}

function EditTitle({ id, title, onDone }: { id: number; title: string; onDone: () => void }) {
  const [v, setV] = useState(title)
  const [err, setErr] = useState<string | null>(null)
  return (
    <form className="row edit-title" onSubmit={async e => { e.preventDefault(); try { await patch(`/media/${id}`, { title: v }); onDone() } catch (x: any) { setErr(x.message) } }}>
      <input className="input grow" value={v} onChange={e => setV(e.target.value)} aria-label="标题" autoFocus />
      <button className="btn primary small" disabled={!v.trim()}>保存</button>
      <button type="button" className="btn small ghost" onClick={onDone}>取消</button>
      {err && <p className="error">{err}</p>}
    </form>
  )
}

const PAUSE_KEY = 'note-pause'
/** 固定视频: a video scrolls with the page unless the reader pins it (remembered on this device). */
const PIN_KEY = 'player-pinned'
/** 宽屏: on a wide screen a video sits beside a panel (字幕 / 想法 / 学习) unless the reader picks the wide layout,
 *  where it takes the whole width and the panels go under it (remembered on this device) */
const LAYOUT_KEY = 'ep-layout'
const DESK = '(min-width: 1180px)'
type Tab = 'script' | 'notes' | 'learn'

export default function Episode({ type }: { type: SourceType }) {
  const { id } = useParams()
  const [params, setParams] = useSearchParams()
  const { data: d, error, reload } = useApi<EpisodeDetail>(`/media/${id}`)
  useTitle(d?.episode.title)
  // the player is app-wide (it keeps playing after you leave this page); this page drives it while it plays this episode
  const np = useNowPlaying()
  const mine = !!d && np.track?.episodeId === d.episode.id
  const mineRef = useRef(mine)
  mineRef.current = mine
  const handle = np.handle
  const player = useMemo(() => ({ get current(): PlayerHandle | null { return mineRef.current ? handle.current : null } }), [handle])
  const location = useLocation()
  const [current, setCurrent] = useState(-1)   // index of the cue playing; changes a few times a minute, not 4x a second
  const [follow, setFollow] = useState(0)   // bumped by a jump: the transcript scrolls to the new line once
  const [simplified, setSimplified] = useState(() => { try { return localStorage.getItem('cue-script') !== 'orig' } catch { return true } })
  const [composer, setComposer] = useState<NoteContext | null>(null)
  const [composerVoice, setComposerVoice] = useState(false)
  const composerRef = useRef<ComposerHandle>(null)
  const [tabPick, setTab] = useState<Tab | null>(null)   // phones show one of 字幕 / 想法 / 学习 at a time
  const voiceMode = useVoiceMode()
  const [editing, setEditing] = useState(false)
  const [pauseOnNote, setPauseOnNote] = useState(() => { try { return localStorage.getItem(PAUSE_KEY) !== 'no' } catch { return true } })
  const resumeAfter = useRef(false)
  const up = useNextUp(params.get('list'), d?.episode.id)
  // read once per episode, then dropped from the address: a reload or going back must not start playing again
  const autoPlay = useMemo(() => params.get('autoplay') === '1', [id]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (params.get('autoplay') == null) return
    const p = new URLSearchParams(params); p.delete('autoplay'); setParams(p, { replace: true })
  }, [id]) // eslint-disable-line react-hooks/exhaustive-deps
  const nav = useNavigate()
  const [autoNext, setAutoNext] = useState(() => { try { return localStorage.getItem('auto-next') !== 'no' } catch { return true } })
  const [pinned, setPinned] = useState(() => { try { return localStorage.getItem(PIN_KEY) === 'yes' } catch { return false } })
  const [wide, setWide] = useState(() => { try { return localStorage.getItem(LAYOUT_KEY) === 'wide' } catch { return false } })
  const desk = useMedia(DESK)
  const toggleWide = () => { const next = !wide; setWide(next); try { localStorage.setItem(LAYOUT_KEY, next ? 'wide' : 'side') } catch { /* private mode: this visit only */ } }
  const stage = useRef<HTMLDivElement>(null)
  const holdWindow = useRef(0)   // when jump() scrolled up to the video: the subtitles must not pull the page back down
  // the distance from the block's top to the 记一下 bar: an unpinned video sticks at minus that, so it scrolls away
  // with the page and only the bar (subtitles/想法 tabs, 记一下) stays on screen
  useEffect(() => {
    const el = stage.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const set = () => {
      const bar = el.querySelector<HTMLElement>(':scope > .note-bar')
      el.style.setProperty('--bar-top', bar ? `${Math.min(0, Math.round(el.getBoundingClientRect().top - bar.getBoundingClientRect().top))}px` : '0px')
    }
    set()
    const watch = new ResizeObserver(set)
    watch.observe(el)
    return () => watch.disconnect()
  }, [!!d, !!composer]) // eslint-disable-line react-hooks/exhaustive-deps
  const togglePin = () => { const next = !pinned; setPinned(next); try { localStorage.setItem(PIN_KEY, next ? 'yes' : 'no') } catch { /* private mode: this visit only */ } }
  useEffect(() => { try { localStorage.setItem('auto-next', autoNext ? 'yes' : 'no') } catch { /* private mode */ } }, [autoNext])
  // not while a thought is being written: moving on would close the box
  const onEnded = () => { if (up?.next && autoNext && !composer) nav(playlistLink(up.list.id, up.next, true)) }
  useEffect(() => { try { localStorage.setItem('cue-script', simplified ? 'simp' : 'orig') } catch { /* private mode */ } }, [simplified])
  useEffect(() => { try { localStorage.setItem(PAUSE_KEY, pauseOnNote ? 'yes' : 'no') } catch { /* private mode */ } }, [pauseOnNote])
  const tParam = params.get('t')
  const chosen = (location.state as { find?: number } | null)?.find
  const find = useRef(chosen)      // a search hit was chosen, maybe the same ?t= again: seek again (kept when other replaces drop the state)
  if (chosen != null && chosen > (find.current ?? 0)) find.current = chosen      // going back to an older entry is not choosing
  const startAt = useMemo(() => {
    if (!d) return null
    if (tParam != null && !isNaN(Number(tParam))) return Number(tParam)
    const pb = d.playback
    // resume unless the saved place is the very end (a finished episode replayed and paused mid-way resumes too)
    const end = pb?.duration_sec ?? d.episode.duration_sec ?? Infinity
    if (pb && pb.position_sec > 5 && pb.position_sec < end - 15) return pb.position_sec
    return null
  }, [d?.episode.id, tParam]) // eslint-disable-line react-hooks/exhaustive-deps

  const trackFor = (play: boolean): Track | null => {
    if (!d) return null
    const ep = d.episode
    const media: Track['media'] | null = ep.embed ? { kind: 'embed', embed: ep.embed }
      : ep.media_url ? { kind: type === 'video' ? 'video' : 'audio', src: ep.media_url, durationHint: ep.duration_sec } : null
    if (!media) return null
    const back = new URLSearchParams(location.search); back.delete('t'); back.delete('autoplay')
    return { episodeId: ep.id, link: `${location.pathname}${back.toString() ? `?${back}` : ''}`, title: ep.title, artist: ep.series || SOURCE_LABEL[type],
      media, startAt, autoPlay: play }
  }
  // open this episode in the player, unless it is there already (back from the mini player) or another one is playing:
  // looking at an episode must not stop what you are listening to. A playlist's next episode or a ?t= link does switch.
  // Runs again when the mini player is closed (this page then gets its own player) and when ?t= changes on this page.
  const justLoaded = useRef<number | null>(null)   // the rerun after this effect's own load must not seek again
  useEffect(() => {
    if (!d) return
    if (np.track?.episodeId === d.episode.id) {
      if (justLoaded.current === d.episode.id) { justLoaded.current = null; return }
      // already in the player: a citation link seeks, a playlist link starts it
      if (tParam != null) { np.handle.current?.seek(Number(tParam), autoPlay); revealPlayer(stage.current) }
      else if (autoPlay) np.handle.current?.resume()
      return
    }
    const other = np.track
    // Bilibili's embed never says whether it plays: count it as playing, so it is not cut off
    const busy = !!other && (np.playing || (other.media.kind === 'embed' && other.media.embed.kind === 'bilibili'))
    if (busy && !autoPlay && tParam == null) return
    const t = trackFor(autoPlay || tParam != null)
    // only a load into an empty player flips !!np.track and so runs this effect again
    if (t) { justLoaded.current = other ? null : d.episode.id; np.load(t) }
  }, [d?.episode.id, tParam, find.current, !!np.track]) // eslint-disable-line react-hooks/exhaustive-deps
  // the player's save said this episode has now been heard: fetch what comes next
  useEffect(() => {
    const on = (e: Event) => { if ((e as CustomEvent<number>).detail === d?.episode.id && !d?.listened) reload() }
    window.addEventListener(HEARD_EVENT, on)
    return () => window.removeEventListener(HEARD_EVENT, on)
  }, [d?.episode.id, !!d?.listened, reload])
  // stays while it is being worked on, though the server already calls it done
  const cardFor = useRef<number | null>(null)
  if (d?.listened && !d.listened.done) cardFor.current = d.episode.id
  const card = !!d?.listened && cardFor.current === d.episode.id
  // it is over and nothing follows: bring the card up, the transcript has scrolled the page away from it
  const over = useRef(false)
  const showCard = () => { if (over.current) document.querySelector('.episode .listened')?.scrollIntoView({ block: 'center', behavior: 'smooth' }) }
  useEffect(() => { if (card) showCard() }, [card])   // the last save may bring the card after the end
  useEffect(() => { if (np.playing) over.current = false }, [np.playing])   // playing again
  useEffect(() => { over.current = false }, [id])
  const cuesRef = useRef(d?.cues ?? [])
  cuesRef.current = d?.cues ?? []
  const endedRef = useRef<() => void>(() => {})
  endedRef.current = () => {
    onEnded()
    over.current = !(up?.next && autoNext) && !composer
    showCard()
  }
  useEffect(() => {
    if (!d) return
    return np.listen(d.episode.id, { onTime: t => setCurrent(cueAt(cuesRef.current, t)), onEnded: () => endedRef.current() })
  }, [d?.episode.id]) // eslint-disable-line react-hooks/exhaustive-deps
  // the boxes the player goes into, as state: whenever React replaces or drops them the player follows
  const [slot, setSlot] = useState<HTMLDivElement | null>(null)
  const [frame, setFrame] = useState<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    if (!d || !mine || (!slot && !frame)) return
    return np.attach(d.episode.id, slot, frame)
  }, [d?.episode.id, mine, slot, frame]) // eslint-disable-line react-hooks/exhaustive-deps

  const openNote = useCallback((speak = false) => {
    if (!d) return
    if (composer && composer.bookId === d.episode.id) { if (speak) composerRef.current?.startVoice(); else composerRef.current?.focus(); return }
    const p = player.current
    const known = p?.timeKnown ?? false
    const t = p && (known || p.time() > 0) ? p.time() : null
    const i = t != null && d.cues.length ? cueAt(d.cues, t) : -1
    resumeAfter.current = false
    if (p?.playing() && pauseOnNote) { p.pause(); resumeAfter.current = true }
    // rendered now and focused inside this tap: iPhone shows the keyboard only for a focus made during the tap
    flushSync(() => { setComposer({ bookId: d.episode.id, t, timeKnown: known, quote: i >= 0 ? d.cues[i][3] : null }); setComposerVoice(speak) })
    if (speak) composerRef.current?.startVoice(); else composerRef.current?.focus()
  }, [d, pauseOnNote, composer])
  // while writing on a phone the keyboard covers part of the screen: the sticky block is kept within what is visible
  // (visualViewport), and scrolls inside itself, so 保存 can always be reached
  // (iOS may also pan the visible area down to the box: --vvtop keeps the block at the top of what is visible)
  useEffect(() => {
    const vv = window.visualViewport
    if (!composer || !vv) return
    const root = document.documentElement
    let frame = 0, h = -1, top = -1
    const apply = () => {   // once a frame, and only when the numbers change (each write restyles the page)
      frame = 0
      const nh = Math.round(vv.height), nt = Math.max(0, Math.round(vv.offsetTop))
      if (nh !== h) { h = nh; root.style.setProperty('--vvh', `${nh}px`) }
      if (nt !== top) { top = nt; root.style.setProperty('--vvtop', `${nt}px`) }
    }
    const set = () => { if (!frame) frame = requestAnimationFrame(apply) }
    apply(); vv.addEventListener('resize', set); vv.addEventListener('scroll', set)
    return () => { cancelAnimationFrame(frame); vv.removeEventListener('resize', set); vv.removeEventListener('scroll', set); root.style.removeProperty('--vvh'); root.style.removeProperty('--vvtop') }
  }, [!!composer]) // eslint-disable-line react-hooks/exhaustive-deps
  // another episode (auto-next, a link) starts with the box closed: a note must not go to the previous one
  useEffect(() => { setComposer(null); resumeAfter.current = false }, [id])
  const closeNote = (saved: boolean) => {
    setComposer(null)
    if (saved) reload()
    if (resumeAfter.current) { resumeAfter.current = false; player.current?.resume() }
  }
  // N: 记一下 (not while typing somewhere)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement
      if (e.key.toLowerCase() !== 'n' || e.metaKey || e.ctrlKey || e.altKey || el.closest('input, textarea, select, [contenteditable]')) return
      e.preventDefault(); openNote()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [openNote])
  // side by side (video left, panel right) on a wide screen; kept while a thought is being written, so a resize does
  // not move (and so empty) the box
  const sideNow = desk && !wide && !!d && (!!d.episode.embed || (type === 'video' && !!d.episode.media_url))
  const sideRef = useRef(sideNow)
  if (!composer) sideRef.current = sideNow
  const side = sideRef.current
  const marks = useMemo(() => new Set((d?.notes ?? []).filter(n => n.t_start != null && d!.cues.length).map(n => cueAt(d!.cues, n.t_start!))), [d])

  // the data still on screen may be the previous episode's (a failed move to the next one): never show it under this address
  if (error && (!d || String(d.episode.id) !== id)) return <ErrorBox message={error} retry={reload} />
  if (!d) return <Skeleton h={420} />
  const ep = d.episode
  const jump = (t: number) => {
    player.current?.seek(t, true)
    setFollow(f => f + 1)
    // a video that scrolled away above the 记一下 bar comes back into view (a pinned or audio player is already there);
    // the subtitles then follow inside their own box only. A tap on a subtitle line keeps the reader at that line.
    if (revealPlayer(stage.current)) holdWindow.current = Date.now()
  }
  const isVideo = !!ep.embed || (type === 'video' && !!ep.media_url)
  // carries on in YouTube (on a phone its app, which has its own small window) from the second you are at; iOS gives a
  // Home Screen web app no picture-in-picture (WebKit bug 303885), so leaving the app stops a video here
  const toYouTube = (e: React.MouseEvent<HTMLAnchorElement>) => {
    if (ep.embed?.kind !== 'youtube') return
    const t = Math.floor(player.current?.time() ?? 0)
    const path = `www.youtube.com/watch?v=${encodeURIComponent(ep.embed.id)}${t > 0 ? `&t=${t}s` : ''}`
    e.currentTarget.href = `https://${path}`
    player.current?.pause()
    // iPhone/iPad: a link opened from a Home Screen app lands in an in-app browser that may not hand it to the YouTube
    // app, so ask for the app by its scheme; if nothing took over (app not installed) open the web page instead
    if (/iPhone|iPad|iPod/.test(navigator.userAgent) && !e.metaKey && !e.ctrlKey && e.button === 0) {
      e.preventDefault()
      const web = `https://${path}`
      window.location.href = `youtube://${path}`
      setTimeout(() => { if (document.visibilityState === 'visible') window.open(web, '_blank', 'noopener') }, 1500)
    }
  }
  const traditional = d.cues.some(c => c[2] !== c[3])
  const tab: Tab = tabPick ?? (d.cues.length ? 'script' : 'notes')
  const goTab = (t: Tab) => {
    setTab(t)
    if (t === 'script') setFollow(f => f + 1)   // back on the subtitles: show the line playing now
    if (side) return   // the panel beside the video scrolls on its own
    // the new tab starts right under the sticky player, not wherever the old one was scrolled to
    const g = document.querySelector<HTMLElement>('.ep-grid')
    const top = g ? g.getBoundingClientRect().top - stickyOffset() - 8 : 0
    if (top < 0) window.scrollBy({ top })
  }
  const showNotes = () => {
    if (side || window.matchMedia('(max-width: 760px)').matches) { goTab('notes'); return }
    const el = document.querySelector<HTMLElement>('.ep-notes')
    if (el) window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - stickyOffset() - 8, behavior: 'smooth' })
  }
  const head = (
    <div className="ep-head">
      <p className="faint crumbs"><Link to={`/media?type=${type}`}>{SOURCE_LABEL[type]}</Link>{ep.series && <>，{ep.series}</>}</p>
      {editing ? <EditTitle id={ep.id} title={ep.title} onDone={() => { setEditing(false); reload() }} />
        : <h1 className="ep-title">{ep.title} <button className="link-btn edit-btn" onClick={() => setEditing(true)}>改标题</button></h1>}
      <p className="faint ep-meta">
        {ep.published_at && <span className="num">{ep.published_at}</span>}
        {ep.tier && <span className="tier">{ep.tier}</span>}
        {ep.duration_sec ? <span>{fmtDuration(ep.duration_sec)}</span> : null}
        {ep.external_url && (ep.embed?.kind === 'youtube'
          ? <a href={ep.external_url} target="_blank" rel="noreferrer" onClick={toYouTube}>到 YouTube 接着看</a>
          : <a href={ep.external_url} target="_blank" rel="noreferrer">{ep.embed ? '在 B 站打开' : '原帖'}</a>)}
      </p>
      <div className="row ep-organize">
        <TopicPicker id={ep.id} value={ep.topics} suggestion={ep.topic_suggestion} onChanged={reload} />
        <span className="ep-source faint">来源 <CategoryPicker id={ep.id} value={ep.series} suggestion={null} onChanged={reload} noun="来源" /></span>
        <PlaylistMenu bookId={ep.id} inLists={ep.playlists} onChanged={reload} />
      </div>
      {ep.media_note && <p className="faint warn-note">{ep.media_note}</p>}
    </div>
  )
  const composerBox = composer && <NoteComposer ref={composerRef} ctx={composer} speak={composerVoice} voiceMode={voiceMode} onSaved={() => closeNote(true)} onClose={() => closeNote(false)} />
  const tabs: [Tab, string][] = [['script', '字幕'], ['notes', d.notes.length ? `想法 ${d.notes.length}` : '想法'], ['learn', '学习']]
  return (
    <div className={`fade-in episode${isVideo ? ' is-video' : ''}${side ? ' beside' : ''}`}>
      {error && <ErrorBox message={error} retry={reload} />}
      <div className="ep-main">
      {head}
      <div ref={stage} className={`player-sticky${isVideo ? ' video' : ''}${isVideo && pinned && !side ? ' pinned' : ''}${composer && !side ? ' writing' : ''}`}>
        {!ep.embed && !ep.media_url
          ? <div className="empty">这一集没有登记媒体文件。</div>
          : !mine && np.track
          ? (
            <div className="player np-switch">
              <p className="muted grow">正在播放：<b>{np.track.title}</b><br />下方小窗继续播放它；点右边换成这一集。</p>
              <button className="btn primary" onClick={() => { const t = trackFor(true); if (t) np.load(t) }}>▶ 播放这一集</button>
            </div>
          )
          : !mine
          ? <div className="np-slot" />
          : ep.embed
          ? (
            <div className="player video embed">
              <div ref={setFrame} className="embed-box" />
              {ep.embed.kind === 'youtube' && ep.external_url && (
                <p className="yt-handoff">
                  <span className="faint">退出 App 后视频会停（苹果不给主屏幕 App 小窗）</span>
                  <a className="btn small" href={ep.external_url} target="_blank" rel="noreferrer" onClick={toYouTube}>到 YouTube App 接着看 ↗</a>
                </p>
              )}
              {ep.embed.kind === 'bilibili' && <p className="faint mt-2">B 站的嵌入播放器不告诉网页当前播放到哪，记想法时请填一下时间（暂停后看播放器上的时间）。</p>}
            </div>
          )
          : <div ref={setSlot} className="np-slot" />}
        {composer && !side
          ? composerBox
          : (
            <div className="note-bar">
              <div className="theme-switch ep-tabs" role="group" aria-label="下面显示">
                {tabs.map(([k, l]) => <button key={k} aria-pressed={tab === k} onClick={() => goTab(k)}>{l}</button>)}
              </div>
              {d.notes.length > 0 && <button className="link-btn note-count" onClick={showNotes}>已记 {d.notes.length} 条</button>}
              <span className="spacer" />
              {isVideo && desk && <button className="btn note-layout" onClick={toggleWide} aria-pressed={!side} disabled={!!composer}
                title={side ? '视频占满宽度，字幕和想法放到下面' : '再点一下：视频放左边，字幕和想法放右边'}>⤢ 宽屏</button>}
              {isVideo && !side && <button className={`btn note-pin${pinned ? ' on' : ''}`} onClick={togglePin} aria-pressed={pinned} aria-label="固定视频"
                title={pinned ? '视频固定在上方，往下翻也能看到；再点一下取消' : '往下翻时让视频（缩小）留在上方'}>📌<span className="note-pin-label">固定视频</span></button>}
              {voiceMode && voiceMode !== 'none' && <button className="btn note-mic" onClick={() => openNote(true)} aria-label="说一段想法">🎙</button>}
              <button className="btn primary note-btn" onClick={() => openNote()} aria-keyshortcuts="N" aria-label="记一下">✎ 记<span className="note-btn-more">一下</span><kbd className="kbd-hint">N</kbd></button>
            </div>
          )}
      </div>
      {d.listened && card && <ListenedCard key={ep.id} id={ep.id} type={type} initial={d.listened} onNote={reload} />}
      {up && <NextUp up={up} autoNext={autoNext} setAutoNext={setAutoNext} />}
      </div>
      <div className="ep-grid" data-tab={tab}>
        {side && (
          <div className="side-head">
            {composerBox}
            <div className="theme-switch side-tabs" role="group" aria-label="右边显示">
              {tabs.map(([k, l]) => <button key={k} aria-pressed={tab === k} onClick={() => goTab(k)}>{l}</button>)}
            </div>
          </div>
        )}
        <section className="panel ep-script">
          <div className="row">
            <h2 className="grow">字幕</h2>
            {traditional && (
              <div className="theme-switch" role="group" aria-label="字幕文字">
                <button aria-pressed={simplified} onClick={() => setSimplified(true)}>简体</button>
                <button aria-pressed={!simplified} onClick={() => setSimplified(false)}>原文</button>
              </div>
            )}
          </div>
          {d.cues.length
            ? <Transcript cues={d.cues} current={current} simplified={simplified} force={follow} marks={marks} holdWindow={holdWindow} onPick={t => player.current?.seek(t, true)} />
            : <p className="muted mt-3">还没有字幕。</p>}
        </section>
        <div className="stack">
          <section className="panel ep-notes">
            <div className="row">
              <h2 className="grow">我的想法{d.notes.length ? <span className="faint">　{d.notes.length} 条</span> : null}</h2>
              <label className="faint pause-pref"><input type="checkbox" checked={pauseOnNote} onChange={e => setPauseOnNote(e.target.checked)} /> 记的时候暂停</label>
            </div>
            {d.notes.length
              ? <div className="note-list">{d.notes.map(n => <NoteItem key={n.id} n={n} onJump={jump} onChange={reload} />)}</div>
              : <p className="muted mt-2">边听边点播放器下面的「记一下」（电脑上按 N），会自动记下当时的时间和那句原话，打字或点 🎙 直接说都行。</p>}
          </section>
          <div className="ep-learn"><Learn d={d} reload={reload} jump={jump} /></div>
        </div>
      </div>
    </div>
  )
}
