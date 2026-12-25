import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton, StaleNotice, Toast } from '../components/ui'
import { AddMedia, UploadQueue } from '../components/AddMedia'
import { ImportQueue } from '../components/BatchImport'
import { onImported } from '../importer'
import { MoreRows, useQueryText, useRows } from '../nav'
import { SortOption, SortSelect, byText, byValue, useSort, useSorted } from '../sort'
import { Ep, EpisodeSummary, SearchHit, SourceType, fmtDuration, fmtTime, inProgress, mergeEpisodes, sourceLink } from '../media'
import { EpTile, ResumeCard, Ring } from '../components/MediaBits'
import { BulkTopics, NO_SOURCE, TopicBar, UNTAGGED, useTopicInfo } from '../components/Topics'

type Listen = 'all' | 'new' | 'listening' | 'done' | 'pending'
const LISTEN: [Listen, string][] = [['all', '全部'], ['new', '未听'], ['listening', '在听'], ['done', '听完'], ['pending', '待转录']]

function listenState(e: EpisodeSummary): Listen {
  if (e.completed_at) return 'done'
  if ((e.position_sec ?? 0) > 5) return 'listening'
  return 'new'
}

function Row({ e, showType, selecting, picked, onPick }: { e: Ep; showType: boolean; selecting: boolean; picked: boolean; onPick: (id: number) => void }) {
  const st = listenState(e)
  const body = <>
      {selecting && <input type="checkbox" className="ep-pick" checked={picked} onChange={() => onPick(e.id)} aria-label={`选择「${e.title}」`} />}
      <EpTile e={e} />
      <div className="ep-row-main">
        <h3 className="ep-row-title">{e.title}</h3>
        <p className="faint ep-row-meta">
          {e.series && <span>{e.series}</span>}
          {e.topics.map(t => <span key={t} className="ep-topic">#{t}</span>)}
          {!e.topics.length && e.topic_suggestion && <span className="ep-topic is-ai" title="AI 建议，还没接受">AI：{e.topic_suggestion.topics.join('、')}</span>}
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
  </>
  return selecting
    ? <label className={`ep-row st-${st} is-picking${picked ? ' picked' : ''}`}>{body}</label>
    : <Link to={sourceLink(e.kind, e.id)} className={`ep-row st-${st}`}>{body}</Link>
}

const SORTS: SortOption<Ep>[] = [
  { key: 'default', label: '发布日期：新到旧' },
  { key: 'published-old', label: '发布日期：旧到新', cmp: byValue(e => e.published_at, 'asc') },
  { key: 'listened', label: '最近听过的在前', cmp: byValue(e => e.listened_at, 'desc') },
  { key: 'title', label: '标题：A 到 Z（中文按拼音）', cmp: byText(e => e.title) },
  { key: 'long', label: '时长：长到短', cmp: byValue(e => e.duration_sec, 'desc') },
  { key: 'short', label: '时长：短到长', cmp: byValue(e => e.duration_sec, 'asc') },
]
/** Month headings only make sense while the list runs by publish date. */
const BY_MONTH = new Set(['default', 'published-old'])
const monthOf = (d: string | null) => d ? `${d.slice(0, 4)} 年 ${Number(d.slice(5, 7))} 月` : '日期未知'

/** Episodes by name (every word somewhere in the title, source or topics), then moments in the subtitles. */
function Search({ type, eps }: { type: SourceType | null; eps: Ep[] }) {
  const [params, setParams] = useSearchParams()
  // the query stays in the address, so coming back from a result keeps the results
  const [q, setQ] = useQueryText(params.get('q') ?? '', v => setParams(p => { const n = new URLSearchParams(p); if (v) n.set('q', v); else n.delete('q'); return n }, { replace: true }), 400)
  const [all, setAll] = useState(false)
  const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const named = words.length ? eps.filter(e => { const t = `${e.title} ${e.series ?? ''} ${e.topics.join(' ')}`.toLowerCase(); return words.every(w => t.includes(w)) }) : []
  useEffect(() => setAll(false), [q])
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
      <input className="input" type="search" value={q} onChange={e => setQ(e.target.value)} placeholder="搜标题和字幕：人名、机构、事件……" aria-label="搜索标题和字幕" />
      {err && <p className="error">{err}</p>}
      {named.length > 0 && (
        <div className="panel search-hits fade-in">
          <p className="faint hits-head">标题 · {named.length} 集</p>
          {(all ? named.slice(0, 100) : named.slice(0, 4)).map(e => (
            <Link key={e.id} to={sourceLink(e.kind, e.id)} className="hit"><EpTile e={e} size={34} />
              <span className="hit-body"><b>{e.title}</b><span className="faint">{[e.series, e.published_at, fmtDuration(e.duration_sec)].filter(Boolean).join(' · ')}</span></span>
            </Link>
          ))}
          {!all && named.length > 4 && <button className="btn small ghost" onClick={() => setAll(true)}>{named.length > 100 ? '显示前 100 集' : `显示全部 ${named.length} 集`}</button>}
        </div>
      )}
      {hits && (
        <div className="panel search-hits fade-in">
          <p className="faint hits-head">字幕里提到</p>
          {hits.length ? hits.map((h, i) => (
            <Link key={i} to={sourceLink(h.source_type, h.book_id, h.t_start)} className="hit">
              <span className="time-chip">{fmtTime(h.t_start)}</span>
              <span className="hit-body"><b>{h.title}</b><span className="faint">{h.snippet}</span></span>
            </Link>
          )) : <p className="faint">字幕里没有「{q.trim()}」。</p>}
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
  const pods = useApi<{ episodes: EpisodeSummary[]; series: string[] }>('/media?type=podcast', { keep: true })
  const vids = useApi<{ episodes: EpisodeSummary[]; series: string[] }>('/media?type=video', { keep: true })
  const error = pods.error || vids.error
  const { reload: reloadPods } = pods, { reload: reloadVids } = vids
  const reload = useCallback(() => { reloadPods(); reloadVids() }, [reloadPods, reloadVids])
  useEffect(() => onImported(kind => { if (kind === 'link') reload() }), [reload])
  const data = useMemo(() => {
    const merged = mergeEpisodes(pods.data?.episodes, vids.data?.episodes)
    return merged ? { episodes: merged.filter(e => kind === 'all' || e.kind === kind) } : null
  }, [pods.data, vids.data, kind])
  // every filter lives in the address: coming back from an episode, or reloading, keeps them
  const put = (k: string, v: string, none: string) => setParams(p => { const n = new URLSearchParams(p); if (v === none) n.delete(k); else n.set(k, v); return n }, { replace: true })
  const topic = params.get('topic') || '全部', setTopic = (v: string) => put('topic', v, '全部')
  const askedSource = params.get('source') || '全部', setSource = (v: string) => put('source', v, '全部')
  const askedTier = params.get('tier') || '全部', setTier = (v: string) => put('tier', v, '全部')
  const asked = params.get('listen')
  const listen: Listen = LISTEN.find(([k]) => k === asked)?.[0] ?? 'all', setListen = (v: Listen) => put('listen', v, 'all')
  const [toast, setToast] = useState<string | null>(null)
  const [importing, setImporting] = useState(false)
  const [selecting, setSelecting] = useState(false)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const file = useRef<HTMLInputElement>(null)
  const topicInfo = useTopicInfo(kind, false)
  const { reload: reloadTopics } = topicInfo
  const refresh = useCallback(() => { reload(); reloadTopics() }, [reload, reloadTopics])
  useEffect(() => setPicked(new Set()), [kind])

  const eps = useMemo(() => data?.episodes ?? [], [data])
  const tiers = useMemo(() => ['全部', ...Array.from(new Set(eps.map(e => e.tier).filter(Boolean) as string[]))], [eps])
  const sources = useMemo(() => {
    const m = new Map<string | null, number>()
    for (const e of eps) m.set(e.series, (m.get(e.series) ?? 0) + 1)
    return Array.from(m.entries()).sort((a, b) => b[1] - a[1])
  }, [eps])
  // a source or tier in the address that no longer exists (renamed, removed) counts as no filter
  const source = sources.some(([n]) => (n ?? NO_SOURCE) === askedSource) ? askedSource : '全部'
  const tier = tiers.includes(askedTier) ? askedTier : '全部'
  const sort = useSort('media.sort', SORTS)
  const ordered = useSorted(eps, sort.option)
  const shown = useMemo(() => ordered.filter(e => (topic === '全部' || (topic === UNTAGGED ? !e.topics.length : e.topics.includes(topic)))
    && (source === '全部' || (source === NO_SOURCE ? !e.series : e.series === source)) && (tier === '全部' || e.tier === tier)
    && (listen === 'all' || (listen === 'pending' ? e.transcript_status !== 'ready' : listenState(e) === listen))), [ordered, topic, source, tier, listen])
  const resuming = inProgress(eps).slice(0, 4)
  const pick = useCallback((id: number) => setPicked(p => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n }), [])
  const pickedIds = eps.filter(e => picked.has(e.id)).map(e => e.id)
  const pickedTopics = Array.from(new Set(eps.filter(e => picked.has(e.id)).flatMap(e => e.topics)))
  const allPicked = shown.length > 0 && shown.every(e => picked.has(e.id))
  // only the first rows are drawn (1,600 at once made the phone page 200,000 px long); the rest follow on scrolling
  const rows = useRows(shown.length)
  const groups: [string, Ep[]][] = []
  const byMonth = BY_MONTH.has(sort.option.key)
  const inMonth = useMemo(() => {
    const n = new Map<string, number>()
    for (const e of shown) { const m = monthOf(e.published_at); n.set(m, (n.get(m) ?? 0) + 1) }
    return n
  }, [shown])
  for (const e of shown.slice(0, rows.count)) { const m = byMonth ? monthOf(e.published_at) : ''; const last = groups[groups.length - 1]; if (last?.[0] === m) last[1].push(e); else groups.push([m, [e]]) }

  const importBundle = async (f: File) => {
    const fd = new FormData(); fd.append('file', f)
    setImporting(true)
    try {
      const r = await fetch('/api/media/import', { method: 'POST', body: fd })
      const j = await r.json()
      if (!r.ok) throw new Error(j.detail || `导入失败（${r.status}）`)
      setToast(`导入完成：新增 ${j.imported} 集，补上字幕 ${j.transcript_added} 集，更新信息 ${j.updated} 集，跳过 ${j.skipped} 集${j.failed.length ? `，失败 ${j.failed.length} 集` : ''}`)
      refresh()
    } catch (e: any) { setToast(e.message) } finally { setImporting(false) }
  }

  if (error && !data) return <ErrorBox message={error} retry={reload} />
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
          <AddMedia type={kind} onAdded={refresh} />
        </div>
      </div>
      <div className="seg kinds" role="group" aria-label="类型">
        {KINDS.map(([k, l]) => <button key={k} className={`seg-item${k === kind ? ' on' : ''}`} aria-pressed={k === kind} onClick={() => setParams(p => {   // the other kind has its own topics and sources: only the search goes along
          const n = new URLSearchParams(); if (k !== 'all') n.set('type', k); const q = p.get('q'); if (q) n.set('q', q); return n }, { replace: true })}>{l}</button>)}
      </div>
      <StaleNotice message={error} retry={reload} />
      <UploadQueue />
      <ImportQueue />
      {!data ? <Skeleton h={300} /> : (
        <div className="stack">
          <Search type={kind === 'all' ? null : kind} eps={eps} />
          {resuming.length > 0 && (
            <section>
              <h2 className="section-title">继续收听</h2>
              <div className="resume-shelf">{resuming.map(e => <ResumeCard key={e.id} e={e} />)}</div>
            </section>
          )}
          <div className="filters">
            <TopicBar kind={kind} info={topicInfo.info} value={topic} onChange={setTopic} onChanged={refresh} />
            <div className="filter-selects">
              {sources.length > 1 && <select className="select small" value={source} onChange={e => setSource(e.target.value)} aria-label="来源">
                <option value="全部">全部来源</option>
                {sources.map(([n, c]) => <option key={n ?? NO_SOURCE} value={n ?? NO_SOURCE}>{n ?? '未标来源'}（{c}）</option>)}
              </select>}
              <select className="select small" value={listen} onChange={e => setListen(e.target.value as Listen)} aria-label="收听进度">
                {LISTEN.map(([k, l]) => <option key={k} value={k}>{k === 'all' ? '全部进度' : l}</option>)}
              </select>
              {tiers.length > 2 && <select className="select small" value={tier} onChange={e => setTier(e.target.value)} aria-label="档位">
                {tiers.map(t => <option key={t} value={t}>{t === '全部' ? '全部档位' : t}</option>)}
              </select>}
              <SortSelect className="in-filters" options={SORTS} value={sort.option.key} onChange={sort.pick} />
              <span className="faint">{shown.length} 集</span>
              {shown.length > 0 && (selecting
                ? <button className="btn small ghost" onClick={() => setPicked(p => allPicked ? new Set() : new Set([...p, ...shown.map(e => e.id)]))}>{allPicked ? '全不选' : `全选这 ${shown.length} 集`}</button>
                : <button className="btn small ghost" onClick={() => setSelecting(true)}>选择</button>)}
            </div>
          </div>
          {selecting && <BulkTopics ids={pickedIds} info={topicInfo.info} selectedTopics={pickedTopics}
            onDone={m => { setToast(m); refresh() }} onClear={() => { setSelecting(false); setPicked(new Set()) }} />}
          {shown.length
            ? <>{groups.map(([m, list]) => (
              <section key={m} className="ep-group">
                {m && <h3 className="ep-group-title">{m}<span className="faint">{inMonth.get(m)} 集</span></h3>}
                <div className="ep-list">{list.map(e => <Row key={e.id} e={e} showType={kind === 'all'} selecting={selecting} picked={picked.has(e.id)} onPick={pick} />)}</div>
              </section>
            ))}<MoreRows rows={rows} total={shown.length} unit="集" /></>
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
