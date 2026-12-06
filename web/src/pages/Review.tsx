import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { DIMS, LEVEL_LABEL, post, pct } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton } from '../components/ui'
import { Graded, Question, QuestionCard } from '../components/QuestionCard'
import { fmtTime, sourceLink } from '../media'

interface Item {
  concept_id: number; name: string; book: string; dim: string; action: string; why: string
  retrievability: number; due_dims: string[]; mastery: number; dims: Record<string, number>
}
interface Today { limit: number; done: number; remaining: number; queue: Item[] }
interface Next {
  done: boolean; reason?: 'limit' | 'empty'; item?: Item; question?: Question | null
  relearn?: { summary: string | null; passage: string | null; page: number | null; source_type?: string; book_id?: number; t?: number | null }
}

function Flow({ onExit }: { onExit: () => void }) {
  const [cur, setCur] = useState<Next | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [graded, setGraded] = useState<Graded | null>(null)
  const [skip, setSkip] = useState<number[]>([])
  const [count, setCount] = useState(0)
  const next = async (skipNow: number[] = skip) => {
    setBusy(true); setErr(null); setGraded(null)
    try { setCur(await post<Next>('/review/next', { skip: skipNow })) } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  useEffect(() => { next([]) }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  if (!cur && !err) return <Skeleton h={220} />
  if (err) return <section className="panel"><p className="error">{err}</p><div className="row mt-3"><button className="btn" onClick={() => next()}>重试</button><button className="btn ghost" onClick={onExit}>返回</button></div></section>
  if (!cur || cur.done) return (
    <section className="panel review-done fade-in">
      <h2>{cur?.reason === 'limit' ? '今天的 20 题做完了' : '今天要复习的都做完了'}</h2>
      <p className="muted mt-2">这一轮做了 {count} 题。明天到期的知识点会自动回到这里。</p>
      <button className="btn primary mt-3" onClick={onExit}>返回复习列表</button>
    </section>
  )
  const it = cur.item!
  return (
    <div className="stack fade-in" key={cur.question?.id ?? it.concept_id}>
      <section className="panel review-head">
        <div className="row">
          <div className="grow">
            <p className="faint">{it.book}</p>
            <h2><Link to={`/concept/${it.concept_id}`}>{it.name}</Link></h2>
          </div>
          <span className="faint">本轮第 {graded ? count : count + 1} 题</span>
        </div>
        <p className="mt-2"><span className={`dim-tag d-${it.dim}`}>{LEVEL_LABEL[it.dim]}</span>{it.why}</p>
      </section>
      {cur.relearn && (
        <section className="panel relearn">
          <h3>先回顾一下</h3>
          {cur.relearn.summary && <p className="mt-2">{cur.relearn.summary}</p>}
          {cur.relearn.passage && <p className="passage mt-2">{cur.relearn.passage}{cur.relearn.t != null && cur.relearn.book_id
            ? <Link className="time-chip" style={{ marginLeft: 6 }} to={sourceLink(cur.relearn.source_type, cur.relearn.book_id, cur.relearn.t)}>▶ {fmtTime(cur.relearn.t)} 听原话</Link>
            : <span className="faint">（原文 p.{cur.relearn.page}）</span>}</p>}
          <p className="faint mt-2">想完整重学，可以去<Link to={`/concept/${it.concept_id}`}>知识点页面</Link>听讲解。</p>
        </section>
      )}
      {cur.question ? <QuestionCard q={cur.question} onGraded={g => { setGraded(g); setCount(count + 1) }} /> : <p className="error">这个知识点没能出题。</p>}
      <div className="row">
        {graded || !cur.question
          ? <button className="btn primary" disabled={busy} onClick={() => next()}>{busy ? '正在准备下一题……' : '下一题'}</button>
          : <button className="btn ghost" disabled={busy} onClick={() => { const s = [...skip, it.concept_id]; setSkip(s); next(s) }}>跳过这个知识点</button>}
        <button className="btn ghost" onClick={onExit}>结束这一轮</button>
      </div>
    </div>
  )
}

export default function Review() {
  const { data, error, reload } = useApi<Today>('/review/today')
  const [running, setRunning] = useState(false)
  if (error) return <ErrorBox message={error} retry={reload} />
  if (!data) return <Skeleton h={240} />
  return (
    <div className="fade-in">
      <div className="page-head">
        <div>
          <h1>今日复习</h1>
          <p className="muted">每个知识点按理解、记忆、解释、推导、应用五个维度分别记分和安排复习。系统先练最前面的短板：不理解先重学，记不住练回忆，讲不清练解释，推不出练推导，不会用练案例，都稳定了就抽查。</p>
        </div>
      </div>
      {running ? <Flow onExit={() => { setRunning(false); reload() }} /> : (
        <div className="stack">
          <section className="panel review-today">
            <div className="row">
              <p className="grow"><b className="num today-n">{data.queue.length}</b> 个知识点待复习，今天已做 <b className="num">{data.done}</b> / {data.limit} 题</p>
              <button className="btn primary" disabled={!data.queue.length || !data.remaining} onClick={() => setRunning(true)}>
                {!data.remaining ? '今天的题量已满' : data.queue.length ? '开始今日复习' : '没有要复习的'}</button>
            </div>
            <div className="meter mt-3"><i style={{ width: pct(Math.min(1, data.done / data.limit)) }} /></div>
            <p className="faint mt-2">出题和判分用 Claude Haiku，每题约 $0.002；已经出过但还没做的题会先用掉。</p>
          </section>
          {data.queue.length ? (
            <section className="panel">
              <div className="table-wrap">
                <table className="data review-table">
                  <thead><tr><th>知识点</th><th>这次练</th><th>五个维度</th><th className="num">记住概率</th></tr></thead>
                  <tbody>{data.queue.map(i => (
                    <tr key={i.concept_id}>
                      <td><Link to={`/concept/${i.concept_id}`}>{i.name}</Link><div className="faint">{i.book}</div></td>
                      <td><span className={`dim-tag d-${i.dim}`}>{LEVEL_LABEL[i.dim]}</span><div className="faint">{i.why}</div></td>
                      <td><span className="mini-dims" aria-label="五个维度的分数">{DIMS.map(d => (
                        <i key={d} className={`d-${d}`} title={`${LEVEL_LABEL[d]} ${Math.round(i.dims[d])}`} style={{ height: `${Math.max(6, i.dims[d])}%`, opacity: i.dims[d] ? 1 : 0.25 }} />
                      ))}</span></td>
                      <td className="num" style={{ color: i.retrievability < 0.8 ? 'var(--m-relearn)' : 'var(--m-shaky)' }}>{pct(i.retrievability)}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            </section>
          ) : (
            <div className="empty">现在没有要复习的知识点。做过练习的知识点会按遗忘曲线自动回到这里，分数掉到 60 分以下也会回来。
              <div className="row wrap mt-3" style={{ justifyContent: 'center' }}>
                <Link className="btn" to="/library">去知识库学新的</Link>
                <Link className="btn" to="/media">去听看</Link>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
