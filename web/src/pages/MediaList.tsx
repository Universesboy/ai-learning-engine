import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton, Toast } from '../components/ui'
import { AddMedia, UploadQueue } from '../components/AddMedia'
import { ImportQueue } from '../components/BatchImport'
import { onImported } from '../importer'
import { Ep, EpisodeSummary, SearchHit, SourceType, fmtDuration, fmtTime, inProgress, mergeEpisodes, sourceLink } from '../media'
import { EpTile, ResumeCard, Ring } from '../components/MediaBits'
import { CategoryBar, UNSORTED } from '../components/Organize'

type Listen = 'all' | 'new' | 'listening' | 'done' | 'pending'
const LISTEN: [Listen, string][] = [['all', '全部'], ['new', '未听'], ['listening', '在听'], ['done', '听完'], ['pending', '待转录']]

function listenState(e: EpisodeSummary): Listen {
  if (e.completed_at) return 'done'
  if ((e.position_sec ?? 0) > 5) return 'listening'
  return 'new'
}

function Row({ e, showType }: { e: Ep; showType: boolean }) {
  const st = listenState(e)
  return (
    <Link to={sourceLink(e.kind, e.id)} className={`ep-row st-${st}`}>
      <EpTile e={e} />
      <div className="ep-row-main">
        <h3 className="ep-row-title">{e.title}</h3>
        <p className="faint ep-row-meta">
          {e.series && <span>{e.series}</span>}
          {showType && e.kind === 'video' && <span className="kind">视频</span>}
          <span className="num">{e.published_at?.slice(5)}</span>
          <span>{fmtDuration(e.duration_sec)}</span>
          {e.tier === '核心会员' && <span className="tier core">核心</span>}
          {e.transcript_status !== 'ready' && <span className="tag-pending">待转录</span>}
          {e.concepts > 0 && <span>{e.concepts} 个知识点</span>}
        </p>
      </div>
      <div className="ep-row-side" aria-label={st === 'done' ? '已听完' : st === 'listening' ? `听到 ${fmtTime(e.position_sec)}` : '未听'}>
        {st === 'done' ? <span className="done-mark">听完</span> : <Ring value={e.listened} />}
      </div>
    </Link>
  )
}

const monthOf = (d: string | null) => d ? `${d.slice(0, 4)} 年 ${Number(d.slice(5, 7))} 月` : '日期未知'

function Search({ type }: { type: SourceType | null }) {
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<SearchHit[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    if (q.trim().length < 2) { setHits(null); return }
    let stale = false   // an answer to an earlier query must not overwrite a newer one
    const timer = window.setTimeout(() => {
      api<SearchHit[]>(`/media/search?${type ? `type=${type}&` : ''}q=${encodeURIComponent(q.trim())}`)
        .then(h => { if (!stale) { setHits(h); setErr(null) } }).catch(e => { if (!stale) setErr(e.message) })
    }, 300)
    return () => { stale = true; window.clearTimeout(timer) }
  }, [q, type])
  return (
    <div className="ep-search">
      <input className="input" type="search" value={q} onChange={e => setQ(e.target.value)} placeholder="搜字幕：人名、机构、事件……" aria-label="搜索字幕" />
      {err && <p className="error">{err}</p>}
      {hits && (
        <div className="panel search-hits fade-in">
          {hits.length ? hits.map((h, i) => (
            <Link key={i} to={sourceLink(h.source_type, h.book_id, h.t_start)} className="hit">
              <span className="time-chip">{fmtTime(h.t_start)}</span>
              <span className="hit-body"><b>{h.title}</b><span className="faint">{h.snippet}</span></span>
            </Link>
          )) : <p className="faint">没有找到「{q.trim()}」。</p>}
        </div>
      )}
    </div>
  )
}

type Kind = 'all' | SourceType
const KINDS: [Kind, string][] = [['all', '全部'], ['podcast', '播客'], ['video', '视频']]

/** 听看: podcasts and videos in one list, filtered by kind, category and listening state. */
export default function MediaList() {
  const [params, setParams] = useSearchParams()
  const kind: Kind = params.get('type') === 'podcast' || params.get('type') === 'video' ? params.get('type') as SourceType : 'all'
  const pods = useApi<{ episodes: EpisodeSummary[]; series: string[] }>('/media?type=podcast')
  const vids = useApi<{ episodes: EpisodeSummary[]; series: string[] }>('/media?type=video')
  const error = pods.error || vids.error
  const { reload: reloadPods } = pods, { reload: reloadVids } = vids
  const reload = useCallback(() => { reloadPods(); reloadVids() }, [reloadPods, reloadVids])
  useEffect(() => onImported(kind => { if (kind === 'link') reload() }), [reload])
  const data = useMemo(() => {
    const merged = mergeEpisodes(pods.data?.episodes, vids.data?.episodes)
    return merged ? { episodes: merged.filter(e => kind === 'all' || e.kind === kind) } : null
  }, [pods.data, vids.data, kind])
  const [series, setSeries] = useState('全部')
  const [tier, setTier] = useState('全部')
  const [listen, setListen] = useState<Listen>('all')
  const [toast, setToast] = useState<string | null>(null)
  const [importing, setImporting] = useState(false)
  const file = useRef<HTMLInputElement>(null)
  useEffect(() => { setSeries('全部'); setTier('全部'); setListen('all') }, [kind])

  const eps = useMemo(() => data?.episodes ?? [], [data])
  const tiers = useMemo(() => ['全部', ...Array.from(new Set(eps.map(e => e.tier).filter(Boolean) as string[]))], [eps])
  const shown = eps.filter(e => (series === '全部' || (series === UNSORTED ? !e.series : e.series === series)) && (tier === '全部' || e.tier === tier)
    && (listen === 'all' || (listen === 'pending' ? e.transcript_status !== 'ready' : listenState(e) === listen)))
  const resuming = inProgress(eps).slice(0, 4)
  const groups: [string, Ep[]][] = []
  for (const e of shown) { const m = monthOf(e.published_at); const last = groups[groups.length - 1]; if (last?.[0] === m) last[1].push(e); else groups.push([m, [e]]) }

  const importBundle = async (f: File) => {
    const fd = new FormData(); fd.append('file', f)
    setImporting(true)
    try {
      const r = await fetch('/api/media/import', { method: 'POST', body: fd })
      const j = await r.json()
      if (!r.ok) throw new Error(j.detail || `导入失败（${r.status}）`)
      setToast(`导入完成：新增 ${j.imported} 集，补上字幕 ${j.transcript_added} 集，更新信息 ${j.updated} 集，跳过 ${j.skipped} 集${j.failed.length ? `，失败 ${j.failed.length} 集` : ''}`)
      reload()
    } catch (e: any) { setToast(e.message) } finally { setImporting(false) }
  }

  if (error) return <ErrorBox message={error} retry={reload} />
  return (
    <div className="fade-in">
      <div className="page-head media-head">
        <div>
          <h1>听看</h1>
          <p className="muted head-intro">播客和视频都在这里。边听边看字幕、随手记想法，听完像学书一样整理知识点、进复习。
            {data && <span className="faint">　共 {eps.length} 集，{eps.filter(e => e.transcript_status === 'ready').length} 集有字幕</span>}</p>
        </div>
        <div className="row">
          <input ref={file} type="file" accept=".zip" hidden onChange={e => { const f = e.target.files?.[0]; if (f) importBundle(f); e.target.value = '' }} />
          <button className="btn small ghost" disabled={importing} onClick={() => file.current?.click()} title="scripts/import_podcasts.py --bundle 生成的导入包（批量导入目录和字幕）">{importing ? '导入中……' : '导入包'}</button>
          <Link className="btn small" to="/playlists">播放列表</Link>
          <AddMedia type={kind} onAdded={reload} />
        </div>
      </div>
      <div className="seg kinds" role="group" aria-label="类型">
        {KINDS.map(([k, l]) => <button key={k} className={`seg-item${k === kind ? ' on' : ''}`} aria-pressed={k === kind} onClick={() => setParams(k === 'all' ? {} : { type: k }, { replace: true })}>{l}</button>)}
      </div>
      <UploadQueue />
      <ImportQueue />
      {!data ? <Skeleton h={300} /> : (
        <div className="stack">
          <Search type={kind === 'all' ? null : kind} />
          {resuming.length > 0 && (
            <section>
              <h2 className="section-title">继续收听</h2>
              <div className="resume-shelf">{resuming.map(e => <ResumeCard key={e.id} e={e} />)}</div>
            </section>
          )}
          <div className="filters">
            <CategoryBar type={kind} value={series} onChange={setSeries} onChanged={reload} />
            <div className="filter-selects">
              <select className="select small" value={listen} onChange={e => setListen(e.target.value as Listen)} aria-label="收听进度">
                {LISTEN.map(([k, l]) => <option key={k} value={k}>{k === 'all' ? '全部进度' : l}</option>)}
              </select>
              {tiers.length > 2 && <select className="select small" value={tier} onChange={e => setTier(e.target.value)} aria-label="档位">
                {tiers.map(t => <option key={t} value={t}>{t === '全部' ? '全部档位' : t}</option>)}
              </select>}
              <span className="faint">{shown.length} 集</span>
            </div>
          </div>
          {shown.length
            ? groups.map(([m, list]) => (
              <section key={m} className="ep-group">
                <h3 className="ep-group-title">{m}<span className="faint">{list.length} 集</span></h3>
                <div className="ep-list">{list.map(e => <Row key={e.id} e={e} showType={kind === 'all'} />)}</div>
              </section>
            ))
            : <div className="empty">{eps.length ? '没有符合筛选条件的一集。' : kind === 'all'
              ? <>这里还是空的。点右上角「添加」：选音频或视频文件（可以一次选多个），或者贴一个 YouTube、B 站链接。</>
              : kind === 'video'
              ? <>还没有视频。点右上角「添加」，贴一个 YouTube 或 B 站链接，或者上传视频文件。</>
              : <>还没有播客。点右上角「添加」，直接选鲁学的音频文件（可以一次选多个，带同名字幕更好）。</>}</div>}
        </div>
      )}
      <Toast text={toast} onClose={() => setToast(null)} />
    </div>
  )
}
