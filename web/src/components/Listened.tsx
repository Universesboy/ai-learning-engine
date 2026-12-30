import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { post } from '../api'
import { Listened, SourceType, sourceLink } from '../media'
import { QuestionCard } from './QuestionCard'
import { bookTitle } from '../title'

/**
 * 听完就用上: once an episode was really played to 80%, one sentence, then up to three questions on what was heard.
 * On the episode's page and in 今日复习 (there with the title). It keeps its own state once open, so a reload of the page
 * around it does not take away a question being answered.
 */
export function ListenedCard({ id, type, title, initial, onNote }: { id: number; type: SourceType; title?: string; initial: Listened; onNote?: () => void }) {
  const [v, setV] = useState(initial)
  const [open] = useState(() => initial.questions.filter(q => !q.answered))   // left from last time
  const [asked, setAsked] = useState(open)
  const [at, setAt] = useState(0)
  const [ready, setReady] = useState(false)   // the question on screen was answered or put aside
  const draft = `listened-draft:${id}`
  const [text, setText] = useState(() => { try { return localStorage.getItem(draft) ?? '' } catch { return '' } })
  const [busy, setBusy] = useState<'write' | 'ask' | 'dismiss' | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [gone, setGone] = useState(false)
  const box = useRef<HTMLElement>(null)
  const type_ = (s: string) => { setText(s); try { s ? localStorage.setItem(draft, s) : localStorage.removeItem(draft) } catch { /* private mode */ } }

  // written or asked meanwhile, on another device or in another tab: go on from there
  useEffect(() => {
    if (busy || (!v.written && text.trim()) || (initial.written === v.written && initial.questions.length <= v.questions.length) || (v.written && !initial.written)) return
    setV(initial); setAsked(initial.questions.filter(q => !q.answered)); setAt(0); setReady(false)
  }, [initial]) // eslint-disable-line react-hooks/exhaustive-deps

  const ask = async () => {
    setBusy('ask'); setErr(null)
    try {
      const next = await post<Listened>(`/media/${id}/listened/questions`)
      setV(next); setAsked(next.questions.filter(q => !q.answered)); setAt(0); setReady(false)
    } catch (e: any) { setErr(e.message) } finally { setBusy(null) }
  }
  const write = async () => {
    if (!text.trim() || busy) return
    setBusy('write'); setErr(null)
    let next: Listened
    try { next = await post<Listened>(`/media/${id}/takeaway`, { text }) } catch (e: any) { setErr(e.message); setBusy(null); return }
    type_(''); setV(next); setBusy(null); onNote?.()
    if (next.can_ask) await ask()
  }
  const dismiss = async () => {
    setBusy('dismiss'); setErr(null)
    try { await post(`/media/${id}/listened/dismiss`); setGone(true) } catch (e: any) { setErr(e.message) } finally { setBusy(null) }
  }
  if (gone) return null
  const q = asked[at]
  const finished = v.written && (!v.can_ask || (asked.length > 0 ? at >= asked.length : v.questions.length > 0))
  const leave = <button className="btn ghost" disabled={!!busy} onClick={dismiss}>这集不用了</button>
  return (
    <section ref={box} className="panel listened" aria-label="听完就用上">
      {title && <p className="faint">刚听完 · <Link to={sourceLink(type, id)}>{bookTitle(title)}</Link></p>}
      <h2>{finished ? '这一集收好了' : !v.written ? '听完了，最值得记的一点是什么？' : q ? `第 ${at + 1} / ${asked.length} 题` : '再答几道题'}</h2>
      {!v.written && (
        <>
          <p className="muted mt-2">用自己的话写一句，会存进这一集的想法。{v.can_ask ? '写完从你听过的部分出最多 3 道题，答过的会回到今日复习。' : '这一集没有字幕，写完就好，不出题。'}</p>
          <textarea className="textarea mt-3" rows={2} value={text} onChange={e => type_(e.target.value)} aria-label="最值得记的一点" placeholder="比如：先想清楚什么情况下会亏，再想能赚多少" />
          <div className="row wrap mt-3">
            <button className="btn primary" disabled={!text.trim() || !!busy} onClick={write}>{busy === 'write' ? '正在保存……' : v.can_ask ? '存下，开始答题' : '存下'}</button>
            {leave}
          </div>
        </>
      )}
      {v.written && !finished && !q && (
        <>
          <p className="muted mt-2" role="status">{busy === 'ask' ? <><span className="pulse-dot" />你写的已经存好。正在从你听过的部分出题，大约十几秒……</> : '你写的已经存好，题目还没出。'}</p>
          {busy !== 'ask' && <div className="row wrap mt-3"><button className="btn primary" disabled={!!busy} onClick={ask}>出题</button>{leave}</div>}
        </>
      )}
      {q && (
        <>
          <QuestionCard key={q.id} q={q} onGraded={() => setReady(true)} onFlagged={(on, answered) => { if (!answered) setReady(on) }} />
          <div className="row wrap mt-3">
            {ready ? <button className="btn primary" onClick={() => { setAt(at + 1); setReady(false); box.current?.scrollIntoView({ block: 'nearest' }) }}>{at + 1 < asked.length ? '下一题' : '完成'}</button> : leave}
          </div>
        </>
      )}
      {finished && <p className="muted mt-2" role="status">{v.can_ask ? '答过的明天起会回到今日复习，接着测下一个维度。' : '那句话在这一集的「想法」里。'}</p>}
      {err && <p className="error mt-2" role="alert">{err}</p>}
    </section>
  )
}
