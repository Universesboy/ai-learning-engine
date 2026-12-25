import { FormEvent, useState } from 'react'
import { post } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton } from '../components/ui'
import { useSave } from './bits'
import { EntryCard, useDraft, useEntries } from './Journal'
import { day } from './model'
import type { TabProps } from './Roadmap'
import { bookTitle } from '../title'

interface Evidence {
  start: string; end: string; notes: number; reflections: number; journal: number
  reviews: { id: number; source_title: string; status: string }[]
  tasks: { id: number; title: string; deliverable: string | null; project: string }[]
  results: { id: number; metric: string; value: number | null; value_text: string | null; project: string }[]
  assessments: { id: number; skill: string; level_name: string; evidence_label: string }[]
}

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const parse = (s: string) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d) }
/** The Monday of the week a day falls in, in the device's own time. */
export function monday(d = new Date()): string {
  const x = new Date(d.getFullYear(), d.getMonth(), d.getDate())
  x.setDate(x.getDate() - ((x.getDay() + 6) % 7))
  return iso(x)
}
const shift = (start: string, days: number) => { const d = parse(start); d.setDate(d.getDate() + days); return iso(d) }

/** What the records show for the week. Only counts and titles of real rows; an empty week says so. */
function EvidenceBlock({ start }: { start: string }) {
  const { data: ev, error, reload } = useApi<Evidence>(`/growth/week?start=${start}&tz=${-parse(start).getTimezoneOffset()}`)
  if (error) return <ErrorBox message={error} retry={reload} />
  if (!ev) return <Skeleton h={120} />
  const nothing = !ev.reviews.length && !ev.tasks.length && !ev.results.length && !ev.assessments.length && !ev.notes && !ev.reflections && !ev.journal
  return (
    <section className="panel g-part g-part-source">
      <div className="panel-head"><h3>这一周的记录</h3><span className="faint">从你的记录里数出来的，不是 AI 写的</span></div>
      {nothing ? <p className="faint">这一周没有记录：没有阅读复盘、完成的任务、项目结果或能力评估。</p> : (
        <ul className="g-list">
          <li><span className="g-list-main">阅读：{ev.reviews.length} 篇</span>
            <span className="faint">{ev.reviews.map(r => bookTitle(r.source_title)).join('、') || '没有'} · 写了 {ev.notes} 条笔记、{ev.reflections} 条思考、{ev.journal} 条日志</span></li>
          <li><span className="g-list-main">完成的任务：{ev.tasks.length} 个</span>
            {ev.tasks.map(t => <span key={t.id} className="faint">{t.project} · {t.title}{t.deliverable ? `（交付物：${t.deliverable}）` : '（没有交付物，不计入进度）'}</span>)}</li>
          <li><span className="g-list-main">项目结果：{ev.results.length} 条</span>
            {ev.results.map(r => <span key={r.id} className="faint">{r.project} · {r.metric} {r.value ?? ''}{r.value !== null && r.value_text ? ' · ' : ''}{r.value_text ?? ''}</span>)}</li>
          <li><span className="g-list-main">能力评估：{ev.assessments.length} 次</span>
            {ev.assessments.map(a => <span key={a.id} className="faint">{a.skill} → {a.level_name}（{a.evidence_label}）</span>)}</li>
        </ul>
      )}
    </section>
  )
}

const PROMPT = '这周真正理解了什么；用上了什么；项目有什么结果；卡在哪；下周最该做的 1 到 3 件事'

/** The box for one week's review. Rendered with key={start}, so each week reads and keeps its own draft. */
function WeekForm({ start, again, onSaved }: { start: string; again: boolean; onSaved: () => Promise<void> }) {
  const [body, setBody] = useDraft(`growth-draft:weekly:${start}`)
  const { busy, error: saveErr, run } = useSave()
  const send = async (e: FormEvent) => {
    e.preventDefault()
    if (!body.trim()) return
    if (await run(async () => { await post('/growth/journal', { body, kind: 'weekly', title: start }); await onSaved() })) setBody('')
  }
  return (
    <form className="g-form" onSubmit={send}>
      <textarea className="textarea" aria-label="写这一周的回顾" placeholder={PROMPT} value={body} onChange={e => setBody(e.target.value)} />
      {saveErr && <p className="error g-form-err" role="alert">{saveErr}</p>}
      <div className="row g-form-actions">
        <button className="btn small primary" type="submit" disabled={busy || !body.trim()}>{busy ? '正在保存……' : again ? '再记一条' : '保存回顾'}</button>
        {body && !busy && <span className="faint">草稿已存在这台设备上</span>}
      </div>
    </form>
  )
}

/** 周复盘: the week's evidence from the records, then the learner's own review of it. */
export function Weekly({ p }: { p: TabProps }) {
  const thisWeek = monday()
  const [start, setStart] = useState(thisWeek)
  const { rows, error, reload } = useEntries('weekly')
  const mine = (rows ?? []).filter(e => e.title === start)
  const weeks = [...new Set((rows ?? []).map(e => e.title).filter(Boolean))] as string[]
  return (
    <div className="g-review">
      <div className="row g-week-nav">
        <button className="btn small" onClick={() => setStart(s => shift(s, -7))} aria-label="上一周">← 上周</button>
        <b>{day(start)} – {day(shift(start, 6))}{start === thisWeek && '（本周）'}</b>
        <button className="btn small" disabled={start >= thisWeek} onClick={() => setStart(s => shift(s, 7))} aria-label="下一周">下周 →</button>
      </div>
      <EvidenceBlock key={start} start={start} />
      <section className="panel g-part g-part-mine">
        <div className="panel-head"><h3>我的回顾</h3><span className="faint">只有你能改</span></div>
        {error ? <ErrorBox message={error} retry={reload} /> : !rows ? <Skeleton h={80} />
          : mine.length ? mine.map(e => <EntryCard key={`${e.id}:${e.version}`} e={e} p={p} onChanged={reload} hideTitle />)
          : <p className="faint">这一周还没有写回顾。</p>}
        <WeekForm key={start} start={start} again={mine.length > 0} onSaved={async () => { await reload(); p.toast('周复盘已保存') }} />
      </section>
      {weeks.filter(w => w !== start).length > 0 && (
        <div className="chips" role="group" aria-label="写过回顾的周">
          <span className="faint">写过回顾的周：</span>
          {weeks.filter(w => w !== start).map(w => <button key={w} className="chip" onClick={() => setStart(w)}>{day(w)} 那周</button>)}
        </div>
      )}
    </div>
  )
}
