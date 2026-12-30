import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, DIMS, LEVEL_LABEL, post, pct } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton } from '../components/ui'
import { Graded, Question, QuestionCard } from '../components/QuestionCard'
import { Listened, SourceType, fmtTime, sourceLink } from '../media'
import { ListenedCard } from '../components/Listened'
import { Record_, recordHref } from '../components/Records'
import { KIND_LABEL as ANN_LABEL } from '../reader/annotations'
import '../records.css'
import { bookTitle } from '../title'

interface Item {
  concept_id: number; name: string; book: string; dim: string; action: string; why: string
  retrievability: number; due_dims: string[]; mastery: number; dims: Record<string, number>
}
interface RecordDue { id: number; kind: string; quote: string; text: string; source_title: string | null; new: boolean }
interface Today { limit: number; done: number; remaining: number; queue: Item[]; records: RecordDue[]; records_per_day: number; listened?: { id: number; title: string; source_type: SourceType; listened: Listened }[] }
interface RecordItem { record: Record_; reviews: number; views: { id: number; created_at: string; text: string }[]; new: boolean }
interface Next {
  done: boolean; reason?: 'limit' | 'empty'; item?: Item; question?: Question | null; record?: RecordItem
  relearn?: { summary: string | null; passage: string | null; page: number | null; source_type?: string; book_id?: number; t?: number | null }
}

/** warm: a round over these concepts, never practised before, instead of what is due. */
function Flow({ onExit, warm }: { onExit: () => void; warm?: number[] }) {
  const [cur, setCur] = useState<Next | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [graded, setGraded] = useState<Graded | null>(null)
  const [flagged, setFlagged] = useState<number | null>(null)   // id: the question was called faulty, too easy or unhelpful before it was answered
  const [skip, setSkip] = useState<number[]>([])
  const [skipRec, setSkipRec] = useState<number[]>([])
  const [count, setCount] = useState(0)
  const next = async (skipNow: number[] = skip, skipRecNow: number[] = skipRec) => {
    setBusy(true); setErr(null); setGraded(null); setFlagged(null)
    try { setCur(await post<Next>('/review/next', { skip: skipNow, skip_records: skipRecNow, warm })) } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  useEffect(() => { next([]) }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  if (!cur && !err) return <Skeleton h={220} />
  if (err) return <section className="panel"><p className="error">{err}</p><div className="row mt-3"><button className="btn" onClick={() => next()}>重试</button><button className="btn ghost" onClick={onExit}>返回</button></div></section>
  if (!cur || cur.done) return (
    <section className="panel review-done fade-in">
      <h2>{cur?.reason === 'limit' ? '今天的题量做满了' : warm ? '热身做完了' : '今天要复习的都做完了'}</h2>
      <p className="muted mt-2">这一轮做了 {count} 题。{warm ? '做过的知识点明天会回到这里，接着测下一个维度。' : '明天到期的知识点会自动回到这里。'}</p>
      <button className="btn primary mt-3" onClick={onExit}>返回复习列表</button>
    </section>
  )
  if (cur.record) return (
    <RecordCard key={cur.record.record.id} r={cur.record} n={count + 1} onDone={() => { setCount(count + 1); next() }}
      onSkip={() => { const s = [...skipRec, cur.record!.record.id]; setSkipRec(s); next(skip, s) }} onExit={onExit} />
  )
  const it = cur.item!
  return (
    <div className="stack fade-in" key={cur.question?.id ?? it.concept_id}>
      <section className="panel review-head">
        <div className="row">
          <div className="grow">
            <p className="faint">{bookTitle(it.book)}</p>
            <h2><Link to={`/concept/${it.concept_id}`}>{it.name}</Link></h2>
          </div>
          <span className="faint">本轮第 {graded ? count : count + 1} 题</span>
        </div>
        <p className="mt-2"><span className={`dim-tag d-${it.dim}`}>{LEVEL_LABEL[it.dim]}</span>{it.why}</p>
      </section>
      {cur.relearn && (
        <section className="panel relearn">
          <h3>{warm ? '先看一眼要点' : '先回顾一下'}</h3>
          {cur.relearn.summary && <p className="mt-2">{cur.relearn.summary}</p>}
          {cur.relearn.passage && <p className="passage mt-2">{cur.relearn.passage}{cur.relearn.t != null && cur.relearn.book_id
            ? <Link className="time-chip" style={{ marginLeft: 6 }} to={sourceLink(cur.relearn.source_type, cur.relearn.book_id, cur.relearn.t)}>▶ {fmtTime(cur.relearn.t)} 听原话</Link>
            : <span className="faint">（原文 p.{cur.relearn.page}）</span>}</p>}
          <p className="faint mt-2">想完整重学，可以去<Link to={`/concept/${it.concept_id}`}>知识点页面</Link>听讲解。</p>
        </section>
      )}
      {cur.question ? <QuestionCard q={cur.question} onGraded={g => { setGraded(g); setCount(count + 1) }} onFlagged={(on, answered) => { if (!answered) setFlagged(on ? cur.question!.id : null) }} /> : <p className="error">这个知识点没能出题。</p>}
      <div className="row">
        {graded || !cur.question
          ? <button className="btn primary" disabled={busy} onClick={() => {   // one that got no question is left out: asking again would pay again
              const s = cur.question ? skip : [...skip, it.concept_id]; setSkip(s); next(s) }}>{busy ? '正在准备下一题……' : '下一题'}</button>
          : flagged === cur.question.id ? <button className="btn primary" disabled={busy} onClick={() => next()}>{busy ? '正在换题……' : '换一道题'}</button>
          : <button className="btn ghost" disabled={busy} onClick={() => { const s = [...skip, it.concept_id]; setSkip(s); next(s) }}>跳过这个知识点</button>}
        <button className="btn ghost" onClick={onExit}>结束这一轮</button>
      </div>
    </div>
  )
}

// the same words saved twice are one review; words changed after a failed save are a new view
function hash(s: string): string {
  let h = 0
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0
  return (h >>> 0).toString(36)
}

const RATINGS: [string, string][] = [['again', '忘了在说什么'], ['hard', '有点模糊'], ['good', '记得'], ['easy', '很熟']]

// 回顾 one of the learner's own records: no AI. How well they remember it sets when it comes back; what they write
// about it now is kept as a new 想法 beside the old one.
function RecordCard({ r, n, onDone, onSkip, onExit }: { r: RecordItem; n: number; onDone: () => void; onSkip: () => void; onExit: () => void }) {
  const a = r.record
  const [rating, setRating] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [solved, setSolved] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [after, setAfter] = useState<number | null>(null)
  const [cid] = useState(() => `${a.id}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`)   // a retried save is one review
  const save = async () => {
    if (!rating) return
    setBusy(true); setErr(null)
    try {
      const out = await post<{ days: number }>(`/review/record/${a.id}`, { rating, reflection: text, resolved: solved, client_id: `${cid}-${hash(text.trim())}` })
      setAfter(out.days)
    } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  const body = a.note?.body
  return (
    <div className="stack fade-in" key={a.id}>
      <section className="panel review-head">
        <div className="row">
          <div className="grow">
            <p className="faint">回顾你的{ANN_LABEL[a.kind as keyof typeof ANN_LABEL] ?? '记录'} · {bookTitle(a.source_title)}{a.page ? ` · 第 ${a.page} 页` : ''}</p>
            <h2>{r.new ? '这是你之前记下的' : `第 ${r.reviews + 1} 次回顾`}</h2>
          </div>
          <span className="faint">本轮第 {n} 题</span>
        </div>
      </section>
      <section className="panel recall-card">
        {a.quote && <blockquote className="rec-quote">{a.quote}</blockquote>}
        {body && <p className="mt-2">{a.quote ? '你当时写：' : ''}{body}</p>}
        {r.views.length > 0 && (
          <div className="mt-2">
            <p className="faint">后来回顾时你写过：</p>
            <ul className="recall-views">{r.views.map(v => <li key={v.id}><span className="faint">{v.created_at.slice(0, 10)}</span> {v.text}</li>)}</ul>
          </div>
        )}
        <p className="mt-2"><Link to={recordHref(a)} state={{ back: true }} style={{ color: "var(--accent)" }}>回到原文看上下文 →</Link></p>
      </section>
      {after == null ? (
        <section className="panel">
          <p>现在再看，你还记得它在讲什么吗？</p>
          <div className="row wrap mt-2" role="radiogroup" aria-label="记得的程度">
            {RATINGS.map(([k, label]) => <button key={k} role="radio" aria-checked={rating === k} className={`btn${rating === k ? ' primary' : ''}`} onClick={() => setRating(k)}>{label}</button>)}
          </div>
          <label className="stack mt-3">
            <span className="faint">现在怎么看？（选填，会存成一条新的想法，原来写的不会改）</span>
            <textarea className="textarea" rows={3} style={{ fontSize: 16 }} value={text} onChange={e => setText(e.target.value)} placeholder="比如：现在同意 / 不同意了，因为……；最近在哪里用上了……" />
          </label>
          {a.kind === 'question' && !a.resolved_at && (
            <label className="row mt-2"><input type="checkbox" checked={solved} onChange={e => setSolved(e.target.checked)} /> 这个疑问已经解决了</label>
          )}
          {err && <p className="error mt-2">{err}</p>}
          <div className="row mt-3">
            <button className="btn primary" disabled={!rating || busy} onClick={save}>{busy ? '正在保存……' : '保存'}</button>
            <button className="btn ghost" disabled={busy} onClick={onSkip}>今天先跳过</button>
            <button className="btn ghost" onClick={onExit}>结束这一轮</button>
          </div>
        </section>
      ) : (
        <section className="panel">
          <p>已记下。{after <= 1 ? '明天' : `大约 ${after} 天后`}它会再回到这里。{text.trim() ? '你写的新看法已经存成一条想法。' : ''}</p>
          <div className="row mt-3"><button className="btn primary" onClick={onDone}>下一题</button><button className="btn ghost" onClick={onExit}>结束这一轮</button></div>
        </section>
      )}
    </div>
  )
}

interface Fresh { concept_id: number; name: string; book: string }

/** Nothing is due: a few concepts never practised, so the page can always be used. */
function WarmUp({ onStart }: { onStart: (ids: number[]) => void }) {
  const [items, setItems] = useState<Fresh[] | null>(null)
  const [offered, setOffered] = useState<number[]>([])
  const [busy, setBusy] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const load = async (skip: number[]) => {
    setBusy(true); setErr(null)
    try {
      let got = await api<Fresh[]>(`/review/warmup?skip=${skip.join(',')}`)
      if (!got.length && skip.length) { skip = []; got = await api<Fresh[]>('/review/warmup') }   // all offered once: from the top
      setItems(got); setOffered([...skip, ...got.map(i => i.concept_id)])
    } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  useEffect(() => { load([]) }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  if (err && !items) return <ErrorBox message={err} retry={() => load([])} />
  if (!items) return <Skeleton h={240} />
  if (!items.length) return (
    <div className="empty">现在没有要复习的知识点。做过练习的知识点第二天接着测下一个维度，之后按遗忘曲线回到这里，分数掉到 60 分以下也会回来。
      <div className="row wrap mt-3" style={{ justifyContent: 'center' }}>
        <Link className="btn" to="/library">去知识库学新的</Link>
        <Link className="btn" to="/media">去听看</Link>
      </div>
    </div>
  )
  return (
    <section className="panel">
      <h2>先热个身：{items.length} 个还没练过的知识点</h2>
      <p className="muted mt-2">每个先看一眼要点，再答一道理解题。做过的明天接着测下一个维度，之后按遗忘曲线自动回到这里。</p>
      <div className={`list mt-3${busy ? ' busy' : ''}`} aria-busy={busy}>
        {items.map(i => (
          <Link key={i.concept_id} className="list-item" to={`/concept/${i.concept_id}`}>
            <span className="name" style={{ whiteSpace: 'normal' }}><b>{i.name}</b><span className="faint" style={{ display: 'block' }}>{bookTitle(i.book)}</span></span>
          </Link>
        ))}
      </div>
      {err && <p className="error mt-2" role="alert">{err}</p>}
      <div className="row mt-3">
        <button className="btn primary" disabled={busy} onClick={() => onStart(items.map(i => i.concept_id))}>开始热身</button>
        <button className="btn ghost" disabled={busy} onClick={() => load(offered)}>换一批</button>
      </div>
    </section>
  )
}

export default function Review() {
  const { data, error, reload } = useApi<Today>('/review/today')
  const [running, setRunning] = useState(false)
  const [warm, setWarm] = useState<number[] | undefined>()
  if (error) return <ErrorBox message={error} retry={reload} />
  if (!data) return <Skeleton h={240} />
  const due = data.queue.length > 0 || data.records.length > 0
  return (
    <div className="fade-in">
      <div className="page-head">
        <div>
          <h1>今日复习</h1>
          <p className="muted">每个知识点按理解、记忆、解释、推导、应用五个维度分别记分和安排复习。系统先练最前面的短板：不理解先重学，记不住练回忆，讲不清练解释，推不出练推导，不会用练案例，都稳定了就抽查。</p>
        </div>
      </div>
      {running ? <Flow warm={warm} onExit={async () => { await reload(); setRunning(false); setWarm(undefined) }} /> : (
        <div className="stack">
          <section className="panel review-today">
            <div className="row">
              <p className="grow"><b className="num today-n">{data.queue.length}</b> 个知识点待复习{data.records.length > 0 && <>，另有 <b className="num">{data.records.length}</b> 条你的划线和想法要回顾</>}，今天已做 <b className="num">{data.done}</b> / {data.limit} 题</p>
              {(due || !data.remaining) && <button className="btn primary" disabled={!data.remaining} onClick={() => setRunning(true)}>
                {data.remaining ? '开始今日复习' : '今天的题量已满'}</button>}
            </div>
            <div className="meter mt-3"><i style={{ width: pct(Math.min(1, data.done / data.limit)) }} /></div>
            <p className="faint mt-2">出题和判分用 Claude Haiku，每题约 $0.002；已经出过但还没做的题会先用掉。</p>
          </section>
          {data.listened?.map(e => <ListenedCard key={e.id} id={e.id} type={e.source_type} title={e.title} initial={e.listened} />)}
          {data.records.length > 0 && (
            <section className="panel">
              <h3>回顾你的记录</h3>
              <p className="faint">划线、批注、想法、疑问和收藏，记下一天后开始按遗忘曲线回来，每天最多 {data.records_per_day} 条，穿插在题目之间。不用 AI，不花钱。</p>
              <ul className="recall-list mt-2">{data.records.map(r => (
                <li key={r.id}><span className="faint">{ANN_LABEL[r.kind as keyof typeof ANN_LABEL] ?? r.kind} · {bookTitle(r.source_title)}</span> {r.text || r.quote}{(r.text || r.quote).length >= 80 ? '…' : ''}</li>
              ))}</ul>
            </section>
          )}
          {data.queue.length ? (
            <section className="panel">
              <div className="table-wrap">
                <table className="data review-table">
                  <thead><tr><th>知识点</th><th>这次练</th><th>五个维度</th><th className="num">记住概率</th></tr></thead>
                  <tbody>{data.queue.map(i => (
                    <tr key={i.concept_id}>
                      <td><Link to={`/concept/${i.concept_id}`}>{i.name}</Link><div className="faint">{bookTitle(i.book)}</div></td>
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
          ) : !due && data.remaining > 0 && <WarmUp onStart={ids => { setWarm(ids); setRunning(true) }} />}
        </div>
      )}
    </div>
  )
}
