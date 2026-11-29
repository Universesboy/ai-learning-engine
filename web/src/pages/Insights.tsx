import { lazy, Suspense, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { DIMS, LEVEL_LABEL, STATUS_LABEL, Status, patch } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Legend, Skeleton, StatusMeter } from '../components/ui'

const LineSeries = lazy(() => import('../components/LineSeries').then(m => ({ default: m.LineSeries })))

type DimAvg = Record<string, { avg: number | null; concepts: number }>
interface Pair { a: number; b: number; a_name: string; b_name: string; a_book: string; b_book: string; why: string; evidence: string }
interface Profile {
  common_errors: { type: string; label: string; count: number }[]
  confusable_pairs: Pair[]
  preferred_style: { style: string | null; label: string | null; source: 'user' | 'auto' | null; rate?: number; sessions?: number; needed?: number }
  style_stats: Record<string, { sessions: number; understood: number; label: string }>
  styles: Record<string, string>
  dimensions: DimAvg; weakest_dim: string | null; note: string
}
interface Action { kind: string; title: string; why: string; link: string; dim?: string; targets?: { id: number; name: string }[] }
interface InsightsData {
  overview: { concepts: number; practised: number; attempts: number; status_counts: Partial<Record<Status, number>>; mastered: number; dimensions: DimAvg }
  retention: { total: number; needed: number; ready: boolean; min_bucket: number; points: { label: string; n: number; rate: number | null }[] }
  weakness: {
    errors: { type: string; label: string; count: number }[]
    concepts: { id: number; name: string; book: string; status: Status; mastery: number; weakest_dim: string | null }[]
  }
  cross_book: {
    total: number; cross_book: number; book_pairs: { a: string; b: string; n: number }[]
    studied: { type: string; label: string; a: string; a_book: string; a_id: number; b: string; b_book: string; b_id: number }[]
  }
  trend: { ready: boolean; needed_weeks: number; points: ({ week: string } & Record<string, number | null>)[] }
  actions: Action[]
  profile: Profile
}

function NotYet({ children }: { children: React.ReactNode }) {
  return <div className="not-yet">{children}</div>
}

function DimLevels({ dims }: { dims: DimAvg }) {
  return (
    <div className="dim-bars">
      {DIMS.map(d => {
        const v = dims[d]
        return (
          <div key={d} className="dim-row" title={v.avg == null ? '还没有作答' : `${v.concepts} 个知识点的平均水平`}>
            <span className="dim-name">{LEVEL_LABEL[d]}</span>
            <span className="dim-track" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={v.avg ?? 0} aria-label={LEVEL_LABEL[d]}>
              <i className={`d-${d}`} style={{ width: `${v.avg ?? 0}%` }} />
            </span>
            <span className="num dim-val">{v.avg == null ? '—' : Math.round(v.avg)}</span>
          </div>
        )
      })}
    </div>
  )
}

function Actions({ actions }: { actions: Action[] }) {
  return (
    <ol className="actions">
      {actions.map((a, i) => (
        <li key={i} className={a.dim ? `d-${a.dim}` : undefined}>
          <div className="grow">
            <h3>{a.title}</h3>
            <p className="muted">{a.why}</p>
            {a.targets && a.targets.length > 1 && (
              <p className="faint">先练：{a.targets.map((t, k) => <span key={t.id}>{k > 0 && '、'}<Link to={`/concept/${t.id}?practice=${a.dim}`}>{t.name}</Link></span>)}</p>
            )}
          </div>
          <Link className={`btn${i === 0 ? ' primary' : ''} small`} to={a.link}>{i === 0 ? '现在去做' : '去做'}</Link>
        </li>
      ))}
    </ol>
  )
}

function ProfilePanel({ p, onSaved }: { p: Profile; onSaved: (p: Profile) => void }) {
  const [note, setNote] = useState(p.note)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const save = async (body: object) => {
    setBusy(true); setErr(null)
    try { onSaved(await patch<Profile>('/profile', body)) } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  const ps = p.preferred_style
  const stats = Object.entries(p.style_stats)
  return (
    <section className="panel">
      <div className="panel-head"><h2>学习画像</h2><span className="faint">讲解时 AI 老师会参考这些</span></div>
      <div className="profile-grid">
        <div>
          <h3>偏好的讲法</h3>
          <p className="faint">
            {ps.source === 'user' ? '你自己选的。' : ps.source === 'auto'
              ? `按记录推断：用这种讲法的 ${ps.sessions} 次讲解里，${Math.round((ps.rate ?? 0) * 100)}% 你最终答对了老师的追问。`
              : `同一种讲法至少要用过 3 次才能判断，还差 ${ps.needed} 次讲解。`}
          </p>
          <select className="select" style={{ marginTop: 8 }} disabled={busy} value={ps.source === 'user' ? ps.style ?? '' : ''}
            onChange={e => save({ preferred_style: e.target.value })} aria-label="偏好的讲法">
            <option value="">{ps.source === 'auto' ? `按记录：${ps.label}` : '让 AI 根据记录判断'}</option>
            {Object.entries(p.styles).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          {stats.length > 0 && (
            <p className="faint" style={{ marginTop: 8 }}>{stats.map(([k, s]) => `${s.label} ${s.understood}/${s.sessions}`).join('，')}</p>
          )}
          <h3 style={{ marginTop: 18 }}>常见错误</h3>
          {p.common_errors.length ? (
            <div className="list">{p.common_errors.map(e => (
              <div key={e.type} className="list-item"><span className="name">{e.label}</span><span className="num faint">{e.count} 次</span></div>
            ))}</div>
          ) : <p className="faint">还没有答错的记录。</p>}
        </div>
        <div>
          <h3>容易混淆的概念</h3>
          <p className="faint">知识关联判定为相似、而且你答错过其中一个或两个都不牢的组合。判断不对可以隐藏。</p>
          {p.confusable_pairs.length ? (
            <div className="list" style={{ marginTop: 6 }}>{p.confusable_pairs.map(x => (
              <div key={`${x.a}-${x.b}`} className="list-item pair">
                <span className="name"><Link to={`/concept/${x.a}`}>{x.a_name}</Link> 和 <Link to={`/concept/${x.b}`}>{x.b_name}</Link>
                  <span className="faint">{x.evidence}{x.a_book !== x.b_book ? `，跨书：${x.a_book} / ${x.b_book}` : ''}</span></span>
                <button className="btn ghost small" disabled={busy} onClick={() => save({ hide_pair: [x.a, x.b] })}>隐藏</button>
              </div>
            ))}</div>
          ) : <p className="faint" style={{ marginTop: 6 }}>目前没有证据显示你把哪两个概念弄混。</p>}
          <h3 style={{ marginTop: 18 }}>给老师的备注</h3>
          <textarea className="textarea" value={note} maxLength={500} onChange={e => setNote(e.target.value)}
            placeholder="比如：我是做投资的，例子尽量用市场里的；数学推导慢一点。" />
          <div className="row" style={{ marginTop: 8 }}>
            <button className="btn small" disabled={busy || note === p.note} onClick={() => save({ note })}>保存备注</button>
            {err && <span className="error">{err}</span>}
          </div>
        </div>
      </div>
    </section>
  )
}

export default function Insights() {
  const { data, error, reload } = useApi<InsightsData>('/insights')
  const [profile, setProfile] = useState<Profile | null>(null)
  const retention = useMemo(() => data && {
    categories: data.retention.points.map(p => p.label),
    series: [{ name: '答对的比例', color: '--iris', data: data.retention.points.map(p => (p.rate == null ? null : p.rate * 100)) }],
  }, [data])
  const trend = useMemo(() => data && {
    categories: data.trend.points.map(p => p.week.slice(5)),
    series: DIMS.map((d, i) => ({ name: LEVEL_LABEL[d], color: ['--b1', '--b5', '--b3', '--b6', '--b2'][i], data: data.trend.points.map(p => p[d] as number | null) })),
  }, [data])

  if (error) return <ErrorBox message={error} retry={reload} />
  if (!data || !retention || !trend) return <div className="stack"><Skeleton h={160} /><Skeleton h={300} /></div>
  const o = data.overview, w = data.weakness, x = data.cross_book
  const p = profile ?? data.profile
  const sparse = data.retention.points.filter(pt => pt.n > 0 && pt.rate == null)

  return (
    <div className="fade-in">
      <div className="page-head">
        <div style={{ maxWidth: 720 }}>
          <h1>学习洞察</h1>
          <p className="muted">这里的每个数字都来自你的答题记录，不算阅读页数和时长。数据不够的部分会写明还差多少，不画估出来的曲线。</p>
        </div>
      </div>

      <div className="stack">
        <section className="panel">
          <div className="panel-head"><h2>下一步做什么</h2><span className="faint">按对你的帮助排序</span></div>
          <Actions actions={data.actions} />
        </section>

        <div className="grid insights-2">
          <section className="panel">
            <div className="panel-head"><h2>掌握概况</h2><span className="faint">{o.attempts} 次答题</span></div>
            <p><b className="num big-n">{o.mastered}</b> 个已掌握，<b className="num">{o.practised}</b> / {o.concepts} 个知识点做过练习</p>
            <div style={{ marginTop: 12 }}><StatusMeter counts={o.status_counts} total={o.practised} /></div>
            <div style={{ marginTop: 10 }}><Legend /></div>
            <h3 style={{ marginTop: 20 }}>五个维度的平均水平</h3>
            <p className="faint">只算做过这个维度的知识点。</p>
            <DimLevels dims={o.dimensions} />
          </section>

          <section className="panel">
            <div className="panel-head"><h2>记忆保持</h2><span className="faint">隔多久再答还能答对</span></div>
            {data.retention.ready ? (
              <>
                <Suspense fallback={<Skeleton h={240} />}>
                  <LineSeries categories={retention.categories} series={retention.series} max={100} unit="%" label="按距上次作答的天数，答对的比例" />
                </Suspense>
                <p className="faint" style={{ marginTop: 6 }}>
                  同一知识点同一维度，距上次作答的间隔分组，得分 70% 以上算答对。共 {data.retention.total} 次重复作答。
                  {sparse.length > 0 && ` ${sparse.map(s => `${s.label}只有 ${s.n} 次`).join('，')}，每组满 ${data.retention.min_bucket} 次才画出来。`}
                </p>
              </>
            ) : (
              <NotYet>
                <b>还需要 {data.retention.needed} 次答题才能计算。</b>
                <span>记忆保持率要看同一个知识点隔一段时间后再答的结果，现在有 {data.retention.total} 次这样的重复作答。坚持每天复习，曲线会自己长出来。</span>
              </NotYet>
            )}
          </section>
        </div>

        <section className="panel">
          <div className="panel-head"><h2>五个维度的长期变化</h2><span className="faint">每周末的平均水平</span></div>
          {data.trend.ready ? (
            <Suspense fallback={<Skeleton h={260} />}>
              <LineSeries categories={trend.categories} series={trend.series} max={100} label="五个维度每周平均水平的变化" height={260} />
            </Suspense>
          ) : (
            <NotYet>
              <b>还需要 {data.trend.needed_weeks} 周的答题记录才能画出变化。</b>
              <span>现在有 {data.trend.points.length} 周。每周末按当时为止的作答算一次五个维度的平均水平。</span>
            </NotYet>
          )}
        </section>

        <div className="grid insights-2">
          <section className="panel">
            <div className="panel-head"><h2>薄弱点</h2></div>
            {w.concepts.length ? (
              <div className="table-wrap">
                <table className="data">
                  <thead><tr><th>知识点</th><th>状态</th><th>最弱的维度</th></tr></thead>
                  <tbody>{w.concepts.map(c => (
                    <tr key={c.id}>
                      <td><Link to={`/concept/${c.id}`}>{c.name}</Link><div className="faint">{c.book}</div></td>
                      <td className="faint">{STATUS_LABEL[c.status]}</td>
                      <td>{c.weakest_dim ? <Link className={`dim-tag d-${c.weakest_dim}`} to={`/concept/${c.id}?practice=${c.weakest_dim}`}>{LEVEL_LABEL[c.weakest_dim]}</Link> : '—'}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            ) : <p className="faint">{o.practised ? '做过练习的知识点都已掌握。' : '做过练习以后，这里会列出最需要加强的知识点。'}</p>}
          </section>

          <section className="panel">
            <div className="panel-head"><h2>跨书关联</h2><Link to="/graph">知识图谱</Link></div>
            <p><b className="num big-n">{x.cross_book}</b> 条跨书关联，全库共 {x.total} 条（每条都核对过双方原文）</p>
            {x.book_pairs.length > 0 && (
              <div className="list" style={{ marginTop: 10 }}>{x.book_pairs.map(bp => (
                <div key={bp.a + bp.b} className="list-item"><span className="name">《{bp.a}》和《{bp.b}》</span><span className="num faint">{bp.n}</span></div>
              ))}</div>
            )}
            <h3 style={{ marginTop: 16 }}>和你学过的知识点有关</h3>
            {x.studied.length ? (
              <div className="list">{x.studied.map((s, i) => (
                <div key={i} className="list-item studied">
                  <span className="name"><Link to={`/concept/${s.a_id}`}>{s.a}</Link><span className="faint">《{s.a_book}》</span>
                    <span className="rel-word">{s.label}</span>
                    <Link to={`/concept/${s.b_id}`}>{s.b}</Link><span className="faint">《{s.b_book}》</span></span>
                </div>
              ))}</div>
            ) : <p className="faint">你练过的知识点还没有跨书关联。</p>}
          </section>
        </div>

        <ProfilePanel p={p} onSaved={setProfile} />
      </div>
    </div>
  )
}
