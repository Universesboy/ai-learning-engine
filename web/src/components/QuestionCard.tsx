import { useState } from 'react'
import { CONFIDENCE, DimScore, ERR_LABEL, LEVEL_LABEL, QTYPE_LABEL, STATUS_LABEL, Status, post, pct } from '../api'
import { Markdown } from './Markdown'
import '../question.css'

export interface Question { id: number; qtype: string; level: string; dim: string; difficulty: number | null; prompt: string; choices: string[] | null; pages: number[] }
export interface Graded {
  score: number; error_type: string; feedback: string; next_review: string; dim: string; counted: boolean
  status: { status: Status; mastery: number; dims: Record<string, DimScore> }
}

const DIFF = ['', '基础', '进阶', '挑战']
const bold = (s: string) => s.split(/\*\*(.+?)\*\*/g).map((p, i) => i % 2 ? <b key={i}>{p}</b> : p)

type FeedbackKind = 'too_easy' | 'wrong' | 'unhelpful'
const FEEDBACK: [FeedbackKind, string][] = [['too_easy', '太简单'], ['wrong', '题目有问题'], ['unhelpful', '没帮助']]
const SAID: Record<FeedbackKind, [string, string]> = {   // [already answered, not answered yet]
  too_easy: ['记下了，这个维度的下一题会更难。', '记下了，会换一道更难的。'],
  wrong: ['记下了，这道题不计入掌握度，也不会再出现。', '记下了，这道题不会再出现。'],
  unhelpful: ['记下了，下一题会换个角度。', '记下了，会换个角度重新出题。'],
}

/** One question: answer, say how sure you are, get graded. The dimension it tests is named on top. */
export function QuestionCard({ q, onGraded, onFlagged }: { q: Question; onGraded: (g: Graded) => void; onFlagged?: (on: boolean, answered: boolean) => void }) {
  const [resp, setResp] = useState('')
  const [conf, setConf] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState<Graded | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [said, setSaid] = useState<FeedbackKind | null>(null)
  const [saying, setSaying] = useState(false)
  const say = async (kind: FeedbackKind) => {
    const next = said === kind ? null : kind
    setSaying(true); setErr(null)
    try {
      const out = await post<{ status: Graded['status'] }>(`/questions/${q.id}/feedback`, { kind: next })
      setSaid(next)
      if (res) setRes({ ...res, status: out.status })
      onFlagged?.(next !== null, !!res)
    } catch (e: any) { setErr(e.message) } finally { setSaying(false) }
  }
  const submit = async () => {
    if (!resp.trim()) return
    setBusy(true); setErr(null)
    try {
      const g = await post<Graded>(`/questions/${q.id}/answer`, { response: resp, confidence: conf })
      setRes(g); onGraded(g)
    } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  const choices = q.choices && q.choices.length ? q.choices : q.qtype === 'true_false' ? ['对', '错'] : null
  const dim = q.dim ?? q.level
  const after = res?.status.dims?.[res.dim]
  return (
    <div className="panel q-card">
      <p className="faint"><span className={`dim-tag d-${dim}`}>{LEVEL_LABEL[dim] ?? dim}</span>
        {QTYPE_LABEL[q.qtype] ?? q.qtype}{q.difficulty ? `，${DIFF[q.difficulty]}` : ''}</p>
      <p style={{ marginTop: 6, fontWeight: 550 }}>{bold(q.prompt)}</p>
      {choices ? choices.map(c => (
        <label key={c} className="opt"><input type="radio" name={`q${q.id}`} disabled={!!res}
          value={q.qtype === 'true_false' ? (c === '对' ? 'true' : 'false') : c} onChange={e => setResp(e.target.value)} />{c}</label>
      )) : (
        <textarea className="textarea" style={{ marginTop: 10, minHeight: q.qtype === 'fill_in' ? 44 : 110 }} disabled={!!res}
          value={resp} onChange={e => setResp(e.target.value)}
          placeholder={dim === 'explain' ? '假设对方没读过这本书，用你自己的话和例子讲给他听' : dim === 'recall' ? '不看书，凭记忆写' : '用你自己的话回答'} />
      )}
      {!res && (
        <>
          <div className="row conf mt-3" role="radiogroup" aria-label="你有多大把握">
            <span className="faint">把握：</span>
            {CONFIDENCE.map(([v, label]) => (
              <button key={v} className="chip" role="radio" aria-checked={conf === v} aria-pressed={conf === v} onClick={() => setConf(conf === v ? null : v)}>{label}</button>
            ))}
          </div>
          <div className="row mt-3">
            <button className="btn primary small" disabled={busy || saying || !!said || !resp.trim()} onClick={submit}>{busy ? '判分中……' : '提交回答'}</button>
          </div>
        </>
      )}
      {res && (
        <div className="feedback fade-in">
          <p><b className="num" style={{ color: res.score >= 0.7 ? 'var(--m-mastered)' : 'var(--m-relearn)' }}>{pct(res.score)}</b>
            {res.error_type !== 'none' && <span className="muted">　错因：{ERR_LABEL[res.error_type] ?? res.error_type}</span>}</p>
          <div className="mt-2"><Markdown text={res.feedback} /></div>
          <p className="faint mt-2">
            {LEVEL_LABEL[res.dim]}现在 {after?.n ? `${Math.round(after.shown)} 分` : '还没有成绩'}，整体状态：{STATUS_LABEL[res.status.status]}。
            {said === 'wrong' ? '这道题不计入，复习时间按其他答题重新算过。' : res.counted ? `${LEVEL_LABEL[res.dim]}下次复习 ${res.next_review.slice(0, 10)}。` : '今天已经复习过这个维度，这次只计入分数，不重复安排复习。'}
          </p>
        </div>
      )}
      {err && <p className="error" role="alert">{err}</p>}
      <div className="q-say" role="group" aria-label="这道题怎么样（选填）">
        <span className="faint">这道题：</span>
        {FEEDBACK.map(([k, label]) => (
          <button key={k} className="chip" aria-pressed={said === k} disabled={saying || busy} onClick={() => say(k)}>{label}</button>
        ))}
        {said && <span className="faint" role="status">{SAID[said][res ? 0 : 1]}再点一次可以撤回。</span>}
      </div>
    </div>
  )
}
