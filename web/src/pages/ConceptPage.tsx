import { useEffect, useState } from 'react'
import { PageLinks } from '../reader/PageLinks'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { DimScore, LEVEL_LABEL, Status, fmtDateTime, post, pct } from '../api'
import { useApi } from '../hooks'
import { useTitle } from '../nav'
import { ErrorBox, Pill, Skeleton } from '../components/ui'
import { Markdown } from '../components/Markdown'
import { RelationCard, Relation } from '../components/Relations'
import { Question, QuestionCard } from '../components/QuestionCard'
import { DimBars } from '../components/DimBars'
import { fmtTime, sourceLink } from '../media'
import { bookTitle } from '../title'

interface ConceptData {
  id: number; book_id: number; chapter_id: number; name: string; summary: string; kind: string; form: string
  pages: string; examples: string; confusions: string; formulas: string; book_title: string; chapter_title: string
  source_type?: string | null; cites?: { page: number; t: number | null }[]
  progress: { mastery: number; can_apply: boolean; status: Status; dims: Record<string, DimScore>; next: { dim: string; action: string; why: string } | null }
  artifacts: { id: number; kind: string }[]
  requires: { id: number; name: string }[]; required_by: { id: number; name: string }[]
  attempts: { created_at: string; score: number; error_type: string; level: string; prompt: string }[]
  relations: Relation[]
}
interface Turn {
  role: 'teacher' | 'me'; text: string; question?: string
  error?: { what: string; why: string } | null; related?: { name: string; id: number | null }[]
}
interface Prereq { id: number; name: string; source: 'chapter' | 'link'; status: Status; gap: boolean }
interface LessonInfo { gaps: Prereq[]; style_label: string | null; related_weak: { id: number; name: string; weakest: string }[] }

const KIND: Record<string, string> = { memory: '需要记住的事实', concept: '需要理解的概念', procedure: '需要会做的步骤', design: '需要会分析运用' }
const TOOL: Record<string, string> = { explain: '讲解', interactive_sim: '交互演示', walkthrough: '分步演示', manim: '动画', diagram: '关系图', timeline: '时间线', code_trace: '代码追踪', case_study: '案例分析', flashcards: '记忆卡片', story: '故事化' }
const parse = (s: string) => { try { return JSON.parse(s) ?? [] } catch { return [] } }

export default function ConceptPage() {
  const { id } = useParams()
  const [params] = useSearchParams()
  const { data: c, error, reload } = useApi<ConceptData>(`/concepts/${id}`)
  useTitle(c?.name)
  const [session, setSession] = useState<number | null>(null)
  const [turns, setTurns] = useState<Turn[]>([])
  const [tools, setTools] = useState<string[]>([])
  const [info, setInfo] = useState<LessonInfo | null>(null)
  const [lessonDone, setLessonDone] = useState(false)
  const [msg, setMsg] = useState('')
  const [questions, setQuestions] = useState<Question[] | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [visuals, setVisuals] = useState<{ id: number; kind: string }[]>([])

  useEffect(() => { setSession(null); setTurns([]); setInfo(null); setLessonDone(false); setQuestions(null); setErr(null) }, [id])
  useEffect(() => { if (c) setVisuals(c.artifacts) }, [c])

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label); setErr(null)
    try { await fn() } catch (e: any) { setErr(e.message) } finally { setBusy(null) }
  }
  const startLesson = () => run('lesson', async () => {
    const r = await post<any>(`/concepts/${id}/lesson`)
    setSession(r.session_id); setTools(r.tools); setLessonDone(false); setInfo({ gaps: r.gaps ?? [], style_label: r.style_label, related_weak: r.related_weak ?? [] })
    setTurns([{ role: 'teacher', text: r.explanation, question: r.check_question }])
  })
  const reply = () => run('reply', async () => {
    const text = msg.trim(); if (!text || !session) return
    setMsg(''); setTurns(t => [...t, { role: 'me', text }])
    const r = await post<any>(`/sessions/${session}/reply`, { message: text })
    setTurns(t => [...t, { role: 'teacher', text: r.reply, question: r.next_question ?? undefined, error: r.understood ? null : r.error, related: r.related_weak }])
    if (r.step === 'practice') setLessonDone(true)
  })
  const practiceDim = params.get('practice')
  const loadQuiz = (dims?: string) => run('quiz', async () => {
    setQuestions(await post<Question[]>(`/concepts/${id}/questions${dims ? `?dims=${dims}` : ''}`))
  })
  const [flagged, setFlagged] = useState<number[]>([])   // called too easy, faulty or unhelpful before they were answered
  const replace = (q: Question) => run('replace', async () => {
    const got = await post<Question[]>(`/concepts/${id}/questions?dims=${q.dim}`)
    if (!got.length) throw new Error('这次没能换出新题，请再试一次。')
    setQuestions(qs => qs && qs.map(x => x.id === q.id ? got[0] : x))
  })
  const makeVisual = (kind: string) => run(kind, async () => {
    const r = await post<any>(`/concepts/${id}/visual?kind=${kind}`)
    setVisuals(v => [{ id: r.artifact_id, kind }, ...v])
  })
  useEffect(() => { if (practiceDim && c && !questions) loadQuiz(practiceDim in LEVEL_LABEL ? practiceDim : undefined) }, [c]) // eslint-disable-line

  if (error) return <ErrorBox message={error} retry={reload} />
  if (!c) return <Skeleton h={400} />
  const pages: number[] = parse(c.pages), examples: string[] = parse(c.examples), confusions: string[] = parse(c.confusions)

  return (
    <div className="fade-in">
      <p className="faint mb-4">
        <Link to={sourceLink(c.source_type, c.book_id)}>{bookTitle(c.book_title)}</Link>，{c.chapter_title}
      </p>
      <div className="page-head">
        <div style={{ maxWidth: 760 }}>
          <div className="row"><h1>{c.name}</h1><Pill status={c.progress.status} /></div>
          <p className="muted mt-3">{c.summary}</p>
          {c.cites
            ? <p className="faint row" style={{ marginTop: 6, gap: 6 }}>听原话：{c.cites.filter(x => x.t != null).map(x => (
                <Link key={x.page} className="time-chip" to={sourceLink(c.source_type, c.book_id, x.t)}>▶ {fmtTime(x.t)}</Link>))}　{KIND[c.kind] ?? c.kind}</p>
            : <p className="faint mt-2">原文页码 <PageLinks bookId={c.book_id} pages={pages} />，{KIND[c.kind] ?? c.kind}</p>}
        </div>
      </div>

      <div className="learn">
        <div className="stack">
          <div className="row">
            <button className="btn primary" disabled={!!busy} onClick={startLesson}>{busy === 'lesson' ? '老师正在备课……' : session ? '重新讲解' : '开始讲解'}</button>
            <button className="btn" disabled={!!busy} onClick={() => loadQuiz()}>{busy === 'quiz' ? '正在出题……' : '五维练习'}</button>
            <button className="btn" disabled={!!busy} onClick={() => makeVisual('interactive_sim')}>{busy === 'interactive_sim' ? '生成中，约 30 秒……' : '生成交互演示'}</button>
          </div>
          {err && <p className="error">{err}</p>}

          {turns.length > 0 && (
            <section className="panel">
              {tools.length > 0 && <p className="faint mb-3">推荐的学习方式：{tools.map(t => TOOL[t] ?? t).join('，')}{info?.style_label && `。这次用${info.style_label}来讲`}</p>}
              {info && info.gaps.length > 0 && (
                <p className="tutor-note gap mb-3">
                  <b>先补前置知识。</b>老师会先简单讲一下{info.gaps.map((g, k) => <span key={g.id}>{k > 0 && '、'}<Link to={`/concept/${g.id}`}>{g.name}</Link></span>)}，
                  因为{info.gaps.length > 1 ? '它们' : '它'}是这个知识点的基础，而你{info.gaps.every(g => g.status === 'not_started') ? '还没学过' : '还没掌握牢'}。
                </p>
              )}
              <div className="chat">
                {turns.map((t, i) => (
                  <div key={i} className={`msg${t.role === 'me' ? ' me' : ''}`}>
                    <Markdown text={t.text} />
                    {t.error?.what && (
                      <div className="tutor-note wrong">
                        <b>哪里不对：</b>{t.error.what}{t.error.why && <><br /><b>可能的原因：</b>{t.error.why}</>}
                        {t.related && t.related.length > 0 && <><br /><b>和你的薄弱点有关：</b>{t.related.map((r, k) => <span key={r.name}>{k > 0 && '、'}{r.id ? <Link to={`/concept/${r.id}`}>{r.name}</Link> : r.name}</span>)}</>}
                      </div>
                    )}
                    {t.question && <span className="q"><Markdown text={t.question} /></span>}
                  </div>
                ))}
              </div>
              {lessonDone && (
                <div className="lesson-done">
                  <p><b>这一课讲完了。</b>接下来用五维练习检验一下，五个维度都到 80 分才算掌握。</p>
                  <div className="row mt-2">
                    <button className="btn primary small" disabled={!!busy} onClick={() => loadQuiz()}>{busy === 'quiz' ? '正在出题……' : '做五维练习'}</button>
                    {c.required_by.slice(0, 2).map(r => <Link key={r.id} className="btn small" to={`/concept/${r.id}`}>下一个：{r.name}</Link>)}
                  </div>
                </div>
              )}
              <div className="mt-3">
                <textarea className="textarea" value={msg} onChange={e => setMsg(e.target.value)} placeholder={lessonDone ? '还有疑问可以继续问老师。' : '写下你的回答或追问。试着用自己的话解释，而不是复述原文。'}
                  onKeyDown={e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) reply() }} />
                <div className="row mt-2"><button className="btn primary small" disabled={!!busy || !msg.trim()} onClick={reply}>{busy === 'reply' ? '老师在看你的回答……' : '发送'}</button><span className="faint">Ctrl + Enter 发送</span></div>
              </div>
            </section>
          )}

          {questions && (
            <section className="stack">
              <h2>{practiceDim && practiceDim in LEVEL_LABEL ? `${LEVEL_LABEL[practiceDim]}练习` : '练习'}</h2>
              {questions.length ? questions.map(q => (
                <div key={q.id}>
                  <QuestionCard q={q} onGraded={reload} onFlagged={(on, answered) => {
                    if (answered) reload()
                    else setFlagged(f => on ? [...f, q.id] : f.filter(x => x !== q.id)) }} />
                  {flagged.includes(q.id) && <button className="btn primary small mt-2" disabled={!!busy} onClick={() => replace(q)}>{busy === 'replace' ? '正在换题……' : '换一道题'}</button>}
                </div>
              )) : <div className="empty">没有生成题目，请重试。</div>}
            </section>
          )}

          {visuals.map(v => v.kind === 'manim'
            ? <video key={v.id} controls src={`/api/artifacts/${v.id}`} style={{ width: '100%' }} />
            : <iframe key={v.id} className="visual" src={`/api/artifacts/${v.id}`} title={`${c.name} 交互演示`} />)}

          {!turns.length && !questions && !visuals.length && (
            <div className="empty">建议顺序：先听讲解并回答老师的问题，再做练习。练习按理解、记忆、解释、推导、应用各出一题，五个维度都到 80 分才算掌握。</div>
          )}
        </div>

        <aside className="stack">
          <section className="panel">
            <h3>掌握情况</h3>
            <p className="mt-2"><b className="num" style={{ fontSize: 22 }}>{c.progress.status === 'not_started' ? '—' : pct(c.progress.mastery)}</b>
              <span className="faint">　五维平均，没做过的维度算 0</span></p>
            <DimBars dims={c.progress.dims} />
            {c.progress.next && <p className="faint mt-2">下一步：{c.progress.next.why}</p>}
            {c.attempts.length > 0 && (
              <div className="list mt-3">
                {c.attempts.slice(0, 8).map((a, i) => (
                  <div key={i} className="list-item">
                    <span className="num" style={{ width: 40, fontWeight: 650, color: a.score >= 0.7 ? 'var(--m-mastered)' : 'var(--m-relearn)' }}>{pct(a.score)}</span>
                    <span className="name faint">{LEVEL_LABEL[a.level]}题</span><span className="faint">{fmtDateTime(a.created_at)}</span>
                  </div>
                ))}
              </div>
            )}
          </section>
          {(c.requires.length > 0 || c.required_by.length > 0) && (
            <section className="panel">
              {c.requires.length > 0 && <><h3>先要理解</h3><div className="list">{c.requires.map(r => <Link key={r.id} className="list-item" to={`/concept/${r.id}`}><span className="name">{r.name}</span></Link>)}</div></>}
              {c.required_by.length > 0 && <><h3 style={{ marginTop: c.requires.length ? 14 : 0 }}>学会后可以学</h3><div className="list">{c.required_by.map(r => <Link key={r.id} className="list-item" to={`/concept/${r.id}`}><span className="name">{r.name}</span></Link>)}</div></>}
            </section>
          )}
          {c.relations?.length > 0 && (
            <section className="panel">
              <h3>知识关联</h3>
              <p className="faint">AI 读过双方原文判断的关系，两处引用都核对过。</p>
              {c.relations.slice(0, 8).map(r => <RelationCard key={r.id} r={r} self={c.id} />)}
              {c.relations.length > 8 && <Link className="faint" to="/graph">还有 {c.relations.length - 8} 条，在知识图谱里查看</Link>}
            </section>
          )}
          {examples.length > 0 && <section className="panel"><h3>书中的例子</h3><ul className="soon-list">{examples.map((e, i) => <li key={i}>{e}</li>)}</ul></section>}
          {confusions.length > 0 && <section className="panel"><h3>容易混淆</h3><ul className="soon-list">{confusions.map((e, i) => <li key={i}>{e}</li>)}</ul></section>}
        </aside>
      </div>
    </div>
  )
}
