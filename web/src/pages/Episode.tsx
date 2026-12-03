import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { post } from '../api'
import { useApi } from '../hooks'
import { Dot, ErrorBox, Skeleton } from '../components/ui'
import { JobPanel } from '../components/JobPanel'
import { MediaPlayer, PlayerHandle } from '../components/MediaPlayer'
import { EpisodeDetail, SourceType, SOURCE_LABEL, fmtDuration, fmtTime, sourceBase } from '../media'

/** index of the cue playing at t (cues are sorted by start) */
function cueAt(cues: EpisodeDetail['cues'], t: number) {
  let lo = 0, hi = cues.length - 1, ans = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (cues[mid][0] <= t + 0.05) { ans = mid; lo = mid + 1 } else hi = mid - 1
  }
  return ans
}

/** Height covered by the sticky player at the top of the page (0 when it scrolls away, as for video on phones). */
function stickyOffset() {
  const el = document.querySelector<HTMLElement>('.player-sticky')
  return el && getComputedStyle(el).position === 'sticky' ? el.getBoundingClientRect().height : 0
}

function Transcript({ cues, current, simplified, onPick, force }: { cues: EpisodeDetail['cues']; current: number; simplified: boolean; onPick: (t: number) => void; force: number }) {
  const box = useRef<HTMLDivElement>(null)
  const userScroll = useRef(0)
  const last = useRef(-1)
  const forced = useRef(force)
  useEffect(() => {
    const b = box.current
    const prev = last.current
    last.current = current
    // a jump, or the first line once the page opens mid-episode (resume, a citation link)
    const isForced = forced.current !== force || (prev < 0 && current > 0)
    forced.current = force
    if (!b || current < 0 || (!isForced && Date.now() - userScroll.current < 6000)) return
    const node = b.querySelector<HTMLElement>(`[data-i="${current}"]`)
    if (!node) return
    if (b.scrollHeight > b.clientHeight + 1) {   // wide screens: the transcript scrolls in its own box
      b.scrollTo({ top: node.offsetTop - b.clientHeight / 3, behavior: 'smooth' })
      return
    }
    // phones: the transcript is part of the page; follow only while the reader is looking at it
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
          <span className="cue-t num">{fmtTime(c[0])}</span><span className="cue-text">{simplified ? c[3] : c[2]}</span>
        </button>
      ))}
    </div>
  )
}

function Learn({ d, reload, jump }: { d: EpisodeDetail; reload: () => void; jump: (t: number) => void }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const ep = d.episode
  if (ep.transcript_status !== 'ready') {
    return (
      <section className="panel">
        <h2>学习</h2>
        <p className="muted" style={{ marginTop: 8 }}><b>待转录。</b>这一集还没有可用的中文字幕，可以正常收听，生成知识点、出题和复习要等字幕补上后再开始。</p>
      </section>
    )
  }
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

export default function Episode({ type }: { type: SourceType }) {
  const { id } = useParams()
  const [params] = useSearchParams()
  const { data: d, error, reload } = useApi<EpisodeDetail>(`/media/${id}`)
  const player = useRef<PlayerHandle>(null)
  const [current, setCurrent] = useState(-1)   // index of the cue playing; changes a few times a minute, not 4x a second
  const [follow, setFollow] = useState(0)   // bumped by a jump: the transcript scrolls to the new line once
  const [simplified, setSimplified] = useState(() => { try { return localStorage.getItem('cue-script') !== 'orig' } catch { return true } })
  useEffect(() => { try { localStorage.setItem('cue-script', simplified ? 'simp' : 'orig') } catch { /* private mode */ } }, [simplified])
  const tParam = params.get('t')
  const startAt = useMemo(() => {
    if (!d) return null
    if (tParam != null && !isNaN(Number(tParam))) return Number(tParam)
    const pb = d.playback
    // resume unless the saved place is the very end (a finished episode replayed and paused mid-way resumes too)
    const end = pb?.duration_sec ?? d.episode.duration_sec ?? Infinity
    if (pb && pb.position_sec > 5 && pb.position_sec < end - 15) return pb.position_sec
    return null
  }, [d?.episode.id, tParam]) // eslint-disable-line react-hooks/exhaustive-deps
  // a citation link while already on this page (?t= changes) seeks without reloading
  useEffect(() => { if (d && tParam != null) player.current?.seek(Number(tParam), false) }, [tParam]) // eslint-disable-line

  if (error) return <ErrorBox message={error} retry={reload} />
  if (!d) return <Skeleton h={420} />
  const ep = d.episode
  const jump = (t: number) => {
    player.current?.seek(t, true)
    setFollow(f => f + 1)
    // wide screens: back up to the player; phones keep the sticky player in view and scroll to the line instead
    if (window.matchMedia('(min-width: 761px)').matches) window.scrollTo({ top: 0, behavior: 'smooth' })
  }
  const traditional = d.cues.some(c => c[2] !== c[3])
  return (
    <div className="fade-in episode">
      <p className="faint crumbs"><Link to={sourceBase(type)}>{SOURCE_LABEL[type]}</Link>{ep.series && <>，{ep.series}</>}</p>
      <h1 className="ep-title">{ep.title}</h1>
      <p className="faint ep-meta">
        {ep.published_at && <span className="num">{ep.published_at}</span>}
        {ep.tier && <span className="tier">{ep.tier}</span>}
        <span>{fmtDuration(ep.duration_sec)}</span>
        {ep.external_url && <a href={ep.external_url} target="_blank" rel="noreferrer">原帖</a>}
      </p>
      {ep.media_note && <p className="faint warn-note">{ep.media_note}</p>}
      <div className="player-sticky">
        {ep.media_url
          ? <MediaPlayer key={ep.id} ref={player} episodeId={ep.id} src={ep.media_url} kind={type === 'video' ? 'video' : 'audio'} title={ep.title}
              artist={ep.series || SOURCE_LABEL[type]} startAt={startAt} durationHint={ep.duration_sec} onTime={t => setCurrent(cueAt(d.cues, t))} />
          : <div className="empty">这一集没有登记媒体文件。</div>}
      </div>
      <div className="ep-grid">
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
            ? <Transcript cues={d.cues} current={current} simplified={simplified} force={follow} onPick={t => player.current?.seek(t, true)} />
            : <p className="muted" style={{ marginTop: 10 }}>待转录：这一集还没有字幕。</p>}
        </section>
        <Learn d={d} reload={reload} jump={jump} />
      </div>
    </div>
  )
}
