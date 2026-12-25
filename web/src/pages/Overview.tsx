import { lazy, Suspense } from 'react'
import { Link } from 'react-router-dom'
import { BookSummary, ERR_LABEL, LEVEL_LABEL, Status, fmtDate, fmtDateTime, pct } from '../api'
import { useApi } from '../hooks'
import { SourceType, fmtDuration, fmtTime, sourceLink } from '../media'
import { EpTile } from '../components/MediaBits'
import { nextAction } from '../growth/next'
import type { Snapshot } from '../growth/model'
import { Cover, Dot, Icon, ErrorBox, Legend, Pill, RepairBanner, Skeleton, StaleNotice, StatusMeter } from '../components/ui'
import type { FieldData } from '../components/MasteryField'
import { bookTitle } from '../title'

const MasteryField = lazy(() => import('../components/MasteryField').then(m => ({ default: m.MasteryField })))
const TrendChart = lazy(() => import('../components/TrendChart').then(m => ({ default: m.TrendChart })))

interface OverviewData {
  kpis: { due_today: number; books: number; books_learning: number; concepts: number; mastered: number; mastery_rate: number
    with_evidence: number; attempts: number; mastered_change: number | null }
  status_counts: Partial<Record<Status, number>>
  due: { id: number; name: string; book: string; due: string; forgetting_risk: number | null; status: Status }[]
  weak: { id: number; name: string; book: string; status: Status; mastery: number; can_apply: boolean }[]
  recent: { id: number; created_at: string; score: number; error_type: string; level: string; concept_id: number; concept: string; book: string }[]
  learning: BookSummary[]
  books: BookSummary[]
  trend: { day: string; mastered: number; evidence: number; attempts: number; avg_score: number | null }[]
  usage: { usd: number; calls: number }
  needs_repair: number
  feed?: Feed
}

interface FeedEpisode { id: number; title: string; series: string | null; kind: SourceType; duration_sec: number | null; published_at: string | null; created_at: string; position_sec: number | null; listened?: number | null }
interface Feed {
  listening: FeedEpisode[]; fresh: FeedEpisode[]
  reading: { id: number; title: string; kind: string | null; progression: number; updated_at: string } | null
  unread_count: number; unread: { id: number; title: string; author: string | null; conclusion: string | null; created_at: string }[]
}
const NO_FEED: Feed = { listening: [], fresh: [], reading: null, unread_count: 0, unread: [] }

const readLink = (id: number) => `/read/${id}`

function headline(k: OverviewData['kpis'], feed: Feed) {
  if (k.due_today) return `今天有 ${k.due_today} 个知识点需要复习`
  if (feed.listening.length || feed.reading) return '接着上次的地方继续'
  if (!k.books && !feed.fresh.length && !feed.unread_count) return '先导入第一本书'
  return '今天想学点什么'
}

/** The next task of 个人成长, by the same fixed rules as its own page. Loads after the page; shows nothing on failure. */
function GrowthCard() {
  const { data } = useApi<Snapshot>('/growth/data', { keep: true })
  const next = data && nextAction(data)
  if (!next || !data.projects.length) return null
  return (
    <Link className="queue-card q-grow" to={`/growth?tab=${next.tab}`}>
      <span className="queue-icon">{Icon.growth}</span>
      <span className="queue-label">成长的下一步</span>
      <b className="clamp2">{next.title}</b>
      <span className="faint clamp2">{next.reason}</span>
    </Link>
  )
}

export default function Overview() {
  const { data, error, reload } = useApi<OverviewData>('/overview', { keep: true })
  const practised = !!data && data.kpis.attempts > 0
  const field = useApi<FieldData>(practised ? '/field' : null)   // 400 KB, and all grey until something was answered
  const dueArticles = useApi<{ items: { id: number }[] }>(`/articles/due?today=${new Date().toLocaleDateString('sv')}`)

  if (error && !data) return <ErrorBox message={error} retry={reload} />
  if (!data) return <div className="stack"><Skeleton h={150} /><Skeleton h={320} /></div>
  const k = data.kpis
  const feed = data.feed ?? NO_FEED   // an edge snapshot saved before this field existed has none
  const now = feed.listening[0]
  const book = data.learning[0]

  return (
    <div className="fade-in">
      <StaleNotice message={error} retry={reload} />
      <RepairBanner onDone={() => { reload(); field.reload() }} />
      {!!dueArticles.data?.items.length && <Link className="today-due" to="/articles">有 {dueArticles.data.items.length} 篇文章的预测到期了，该验证了 →</Link>}

      <section className="today-hero">
        <p className="today-date">{new Date().toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' })}</p>
        <h1 className="today-title">{headline(k, feed)}</h1>
        <div className="today-queue">
          {k.due_today > 0 && (
            <Link className="queue-card q-review hot" to="/review">
              <span className="queue-icon">{Icon.review}</span>
              <span className="queue-label">复习</span>
              <b className="num">{k.due_today} 个到期</b>
              <span className="faint">按遗忘曲线排好了，约 10 分钟</span>
            </Link>
          )}
          {now
            ? <Link className={`queue-card q-listen${k.due_today ? ' calm' : ''}`} to={sourceLink(now.kind, now.id)}>
                <span className="queue-icon">{Icon.media}</span>
                <span className="queue-label">{now.kind === 'video' ? '继续看' : '继续听'}</span>
                <b className="clamp2">{now.title}</b>
                <span className="faint num">听到 {fmtTime(now.position_sec)}{now.duration_sec ? `，共 ${fmtDuration(now.duration_sec)}` : ''}</span>
                {now.listened != null && <span className="resume-bar"><i style={{ width: `${Math.round(now.listened * 100)}%` }} /></span>}
              </Link>
            : <Link className="queue-card" to="/media">
                <span className="queue-icon">{Icon.media}</span>
                <span className="queue-label">听看</span>
                <b>挑一集来听</b><span className="faint">边听边记想法</span>
              </Link>}
          {feed.reading
            ? <Link className="queue-card" to={readLink(feed.reading.id)} state={{ back: true }}>
                <span className="queue-icon">{feed.reading.kind === 'article' ? Icon.article : Icon.library}</span>
                <span className="queue-label">继续读</span>
                <b className="clamp2">{bookTitle(feed.reading.title)}</b>
                <span className="faint">{feed.reading.progression >= .01 ? `读到 ${pct(feed.reading.progression)}` : '刚开头'}，{fmtDate(feed.reading.updated_at)}</span>
              </Link>
            : <Link className="queue-card" to="/library">
                <span className="queue-icon">{Icon.library}</span>
                <span className="queue-label">读书</span>
                <b>{k.books ? '选一本书开始' : '导入第一本书'}</b><span className="faint">边读边划线，读完进复习</span>
              </Link>}
          {book && <Link className="queue-card" to={sourceLink(book.source_type, book.id)}>
            <span className="queue-icon">{Icon.insights}</span>
            <span className="queue-label">继续学</span>
            <b className="clamp2">{bookTitle(book.title)}</b>
            <span className="faint">{book.mastered} / {book.concepts} 已掌握</span>
          </Link>}
          <GrowthCard />
        </div>
        {practised && <div className="figures strip">
          <div className="figure"><b className="num">{k.mastered}<span className="faint"> / {k.concepts}</span></b><span className="faint">已掌握</span></div>
          <div className="figure"><b className="num">{pct(k.mastery_rate)}</b><span className="faint">
            掌握率{k.mastered_change != null && k.mastered_change !== 0 ? `，近 7 天 ${k.mastered_change > 0 ? '+' : ''}${k.mastered_change}` : ''}</span></div>
          <div className="figure"><b className="num">{k.with_evidence}</b><span className="faint">测过的知识点</span></div>
          <div className="figure"><b className="num">{k.books}</b><span className="faint">本书，{k.books_learning} 本在学</span></div>
        </div>}
      </section>

      {(feed.fresh.length > 0 || feed.unread.length > 0) && (
        <div className="grid today-new">
          {feed.fresh.length > 0 && (
            <section className="panel">
              <div className="panel-head"><h2>新到的节目</h2><Link to="/media">全部</Link></div>
              <div className="list">
                {feed.fresh.map(e => (
                  <Link key={e.id} className="list-item new-item" to={sourceLink(e.kind, e.id)}>
                    <EpTile e={e} size={38} />
                    <span className="name"><b>{e.title}</b><span className="faint">{[e.series, e.duration_sec ? fmtDuration(e.duration_sec) : null, e.published_at?.slice(5)].filter(Boolean).join(' · ')}</span></span>
                  </Link>
                ))}
              </div>
            </section>
          )}
          {feed.unread.length > 0 && (
            <section className="panel">
              <div className="panel-head"><h2>没读的文章</h2><Link to="/articles?status=unread">全部 {feed.unread_count} 篇</Link></div>
              <div className="list">
                {feed.unread.map(a => (
                  <Link key={a.id} className="list-item new-item" to={readLink(a.id)} state={{ back: true }}>
                    <span className="name"><b>{a.title}</b>{a.conclusion && <span className="faint">{a.conclusion}</span>}</span>
                  </Link>
                ))}
              </div>
            </section>
          )}
        </div>
      )}

      {practised && <div className="grid grid-overview">
        <div className="stack">
          <section className="panel">
            <div className="panel-head">
              <div>
                <h2>知识掌握地图</h2>
                <p className="faint mt-1">每个点是一个知识点，按书和章节排列。复习过的知识点会随遗忘逐渐变淡。点击进入学习。</p>
              </div>
            </div>
            <StatusMeter counts={data.status_counts} total={k.concepts} />
            <div style={{ margin: '12px 0' }}><Legend /></div>
            {field.data ? <Suspense fallback={<Skeleton h={260} />}><MasteryField data={field.data} /></Suspense> : <Skeleton h={260} />}
          </section>

          {k.attempts > 0 && <section className="panel">
            <div className="panel-head"><h2>掌握趋势</h2></div>
            {data.trend.length >= 2
              ? <Suspense fallback={<Skeleton h={220} />}><TrendChart points={data.trend} /></Suspense>
              : <div className="empty">趋势需要至少两天的答题记录。已有 1 天，明天再做一次练习就能看到变化。</div>}
          </section>}

          {data.recent.length > 0 && <section className="panel">
            <div className="panel-head"><h2>最近答题</h2></div>
              <div className="list">
                {data.recent.map(r => (
                  <Link key={r.id} className="list-item" to={`/concept/${r.concept_id}`}>
                    <span className="num" style={{ width: 44, fontWeight: 650, color: r.score >= 0.7 ? 'var(--m-mastered)' : 'var(--m-relearn)' }}>{pct(r.score)}</span>
                    <span className="name">{r.concept}<span className="faint">　{LEVEL_LABEL[r.level] ?? r.level}题{r.error_type && r.error_type !== 'none' ? `，${ERR_LABEL[r.error_type] ?? r.error_type}` : ''}</span></span>
                    <span className="faint">{fmtDateTime(r.created_at)}</span>
                  </Link>
                ))}
              </div>
          </section>}
        </div>

        <div className="stack">
          {data.due.length > 0 && <section className="panel">
            <div className="panel-head"><h2>今日复习</h2><Link to="/review">全部</Link></div>
              <div className="list">
                {data.due.map(d => (
                  <Link key={d.id} className="list-item" to={`/concept/${d.id}`}>
                    <Dot status={d.status} /><span className="name">{d.name}</span>
                    <span className="faint">{d.forgetting_risk != null ? `遗忘风险 ${pct(d.forgetting_risk)}` : fmtDate(d.due)}</span>
                  </Link>
                ))}
              </div>
          </section>}

          {data.weak.length > 0 && <section className="panel">
            <div className="panel-head"><h2>薄弱知识点</h2></div>
              <div className="list">
                {data.weak.map(w => (
                  <Link key={w.id} className="list-item" to={`/concept/${w.id}`}>
                    <span className="name">{w.name}</span><Pill status={w.status} />
                  </Link>
                ))}
              </div>
          </section>}

          <section className="panel">
            <div className="panel-head"><h2>{data.learning.length ? '正在学习' : '我的书'}</h2><Link to="/library">知识库</Link></div>
            {(data.learning.length ? data.learning : data.books).map(b => (
              <Link key={b.id} to={sourceLink(b.source_type, b.id)} className="list-item">
                <Cover id={b.id} title={b.title} />
                <span className="name" style={{ whiteSpace: 'normal' }}>
                  <b>{bookTitle(b.title)}</b>
                  <span className="faint" style={{ display: 'block' }}>{b.mastered} / {b.concepts} 已掌握，{b.last_studied ? `最近学习 ${fmtDate(b.last_studied)}` : '还没有开始测试'}</span>
                </span>
              </Link>
            ))}
            {!data.books.length && <div className="empty">知识库是空的。<Link to="/library" style={{ color: 'var(--accent)' }}>导入第一本书</Link></div>}
          </section>
        </div>
      </div>}
      {data.usage.calls > 0 && <p className="faint today-usage num">AI 累计用了 ${data.usage.usd.toFixed(2)}（{data.usage.calls} 次调用，按 Claude 官方价格估算）</p>}
    </div>
  )
}
