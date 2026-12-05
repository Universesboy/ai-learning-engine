import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, NavLink } from 'react-router-dom'
import { api } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton, Toast } from '../components/ui'
import { AddMedia, UploadQueue } from '../components/AddMedia'
import { EpisodeSummary, SearchHit, SourceType, SOURCE_LABEL, fmtDuration, fmtTime, sourceBase, sourceLink } from '../media'

type Listen = 'all' | 'new' | 'listening' | 'done' | 'pending'
const LISTEN: [Listen, string][] = [['all', '全部'], ['new', '未听'], ['listening', '在听'], ['done', '听完'], ['pending', '待转录']]

function listenState(e: EpisodeSummary): Listen {
  if (e.completed_at) return 'done'
  if ((e.position_sec ?? 0) > 5) return 'listening'
  return 'new'
}

function Row({ e, type }: { e: EpisodeSummary; type: SourceType }) {
  const st = listenState(e)
  return (
    <Link to={sourceLink(type, e.id)} className="ep-row">
      <div className="ep-row-main">
        <h3 className="ep-row-title">{e.title}</h3>
        <p className="faint ep-row-meta">
          <span className="num">{e.published_at}</span>{e.tier && <span className={`tier${e.tier === '核心会员' ? ' core' : ''}`}>{e.tier}</span>}
          <span>{fmtDuration(e.duration_sec)}</span>
          {e.transcript_status !== 'ready' && <span className="tag-pending">待转录</span>}
          {e.concepts > 0 && <span>{e.concepts} 个知识点{e.concepts_started ? `，练过 ${e.concepts_started}` : ''}</span>}
        </p>
      </div>
      <div className="ep-row-side">
        <div className="listen-bar" aria-label={st === 'done' ? '已听完' : st === 'listening' ? `听到 ${fmtTime(e.position_sec)}` : '未听'}>
          <i style={{ width: `${Math.round((e.listened ?? 0) * 100)}%` }} />
        </div>
        <span className="faint num">{st === 'done' ? '听完' : st === 'listening' ? fmtTime(e.position_sec) : ''}</span>
      </div>
    </Link>
  )
}

function Search({ type }: { type: SourceType }) {
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<SearchHit[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    if (q.trim().length < 2) { setHits(null); return }
    let stale = false   // an answer to an earlier query must not overwrite a newer one
    const timer = window.setTimeout(() => {
      api<SearchHit[]>(`/media/search?type=${type}&q=${encodeURIComponent(q.trim())}`)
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

export default function MediaList({ type }: { type: SourceType }) {
  const { data, error, reload } = useApi<{ episodes: EpisodeSummary[]; series: string[] }>(`/media?type=${type}`)
  const [series, setSeries] = useState('全部')
  const [tier, setTier] = useState('全部')
  const [listen, setListen] = useState<Listen>('all')
  const [toast, setToast] = useState<string | null>(null)
  const [importing, setImporting] = useState(false)
  const file = useRef<HTMLInputElement>(null)
  useEffect(() => { setSeries('全部'); setTier('全部'); setListen('all') }, [type])

  const eps = data?.episodes ?? []
  const seriesList = useMemo(() => ['全部', ...Array.from(new Set(eps.map(e => e.series).filter(Boolean) as string[]))], [eps])
  const tiers = useMemo(() => ['全部', ...Array.from(new Set(eps.map(e => e.tier).filter(Boolean) as string[]))], [eps])
  const shown = eps.filter(e => (series === '全部' || e.series === series) && (tier === '全部' || e.tier === tier)
    && (listen === 'all' || (listen === 'pending' ? e.transcript_status !== 'ready' : listenState(e) === listen)))
  const resume = eps.filter(e => listenState(e) === 'listening').sort((a, b) => (b.listened_at ?? '').localeCompare(a.listened_at ?? ''))[0]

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
      <div className="page-head">
        <div>
          <div className="seg" role="tablist">
            {(['podcast', 'video'] as SourceType[]).map(t => <NavLink key={t} to={sourceBase(t)} className={({ isActive }) => `seg-item${isActive ? ' on' : ''}`}>{SOURCE_LABEL[t]}</NavLink>)}
            <NavLink to="/notes" className="seg-item">我的想法</NavLink>
          </div>
          <h1 style={{ marginTop: 12 }}>{SOURCE_LABEL[type]}</h1>
          <p className="muted">{type === 'podcast' ? '边听边看字幕，听完像学书一样整理知识点、做题、进复习。' : '视频和播客用同一套学习流程。'}
            {data && <span className="faint">　共 {eps.length} 集，{eps.filter(e => e.transcript_status === 'ready').length} 集有字幕</span>}</p>
        </div>
        <div className="row">
          <input ref={file} type="file" accept=".zip" hidden onChange={e => { const f = e.target.files?.[0]; if (f) importBundle(f); e.target.value = '' }} />
          <button className="btn small ghost" disabled={importing} onClick={() => file.current?.click()} title="scripts/import_podcasts.py --bundle 生成的导入包（批量导入目录和字幕）">{importing ? '导入中……' : '导入包'}</button>
          <AddMedia type={type} onAdded={reload} />
        </div>
      </div>
      <UploadQueue type={type} />
      {!data ? <Skeleton h={300} /> : (
        <div className="stack">
          <Search type={type} />
          {resume && (
            <Link to={sourceLink(type, resume.id)} className="panel resume">
              <span className="faint">继续收听</span>
              <b>{resume.title}</b>
              <span className="faint num">听到 {fmtTime(resume.position_sec)} / {fmtTime(resume.duration_sec)}</span>
            </Link>
          )}
          <div className="filters">
            {seriesList.length > 2 && <div className="chips" role="group" aria-label="系列">{seriesList.map(s => <button key={s} className={`chip${s === series ? ' on' : ''}`} onClick={() => setSeries(s)}>{s}</button>)}</div>}
            <div className="chips" role="group" aria-label="档位和进度">
              {tiers.length > 2 && tiers.map(t => <button key={t} className={`chip${t === tier ? ' on' : ''}`} onClick={() => setTier(t)}>{t === '全部' ? '全部档位' : t}</button>)}
              {LISTEN.map(([k, l]) => <button key={k} className={`chip${k === listen ? ' on' : ''}`} onClick={() => setListen(k)}>{l}</button>)}
            </div>
          </div>
          {shown.length
            ? <div className="panel ep-list">{shown.map(e => <Row key={e.id} e={e} type={type} />)}</div>
            : <div className="empty">{eps.length ? '没有符合筛选条件的一集。' : type === 'video'
              ? <>还没有视频。点右上角「添加」，贴一个 YouTube 或 B 站链接，或者上传视频文件。</>
              : <>还没有播客。点右上角「添加」，直接选鲁学的音频文件（可以一次选多个，带同名字幕更好）。</>}</div>}
        </div>
      )}
      <Toast text={toast} onClose={() => setToast(null)} />
    </div>
  )
}
