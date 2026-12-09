import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, ApiError } from '../api'
import { today } from '../growth/model'

/**
 * AI 助手 beside the text: five ways to think about a passage (and free questions), answered only from the text,
 * the learner's library and their own records, every point typed and its sources clickable. Results are drafts
 * until 保存; the learner's own records are never changed. A day's spend is capped; going over asks first.
 */

export type AiTask = 'explain' | 'critique' | 'extend' | 'apply' | 'own_view' | 'ask' | 'wrapup' | 'note_check' | 'assess'
export const AI_TASKS: [AiTask, string, string][] = [
  ['explain', '深度解读', '这段在说什么、关键概念、作者的推理'],
  ['critique', '批判性思考', '论证强不强、隐含前提、反例'],
  ['extend', '延伸研究', '你书库里别的书怎么说（不联网）'],
  ['apply', '联系我的实际', '和你的记录、成长目标有没有关系'],
  ['own_view', '帮我成观点', '梳理、找矛盾、反问，不替你下结论'],
]
const TYPE_LABEL: Record<string, string> = { fact: '原文事实', author: '作者观点', inference: '推论', hypothesis: '假设', question: '反问' }

export interface AiSource { id: string; title?: string; page?: number | null; chapter?: string | null; book_id?: number | null; doc_path?: string | null; annotation_id?: number; selected?: boolean; text: string }
export interface AiAction { text: string; when: string; cites: string[] }
/** A level the AI proposes for a skill. It is written nowhere until the learner accepts it. */
export interface AiProposal {
  suggestion_id: number; level: number; asked: number; current: number | null; level_name: string; level_zh: string
  evidence_type: string; evidence_label: string; cites: string[]; reason: string
}
export interface AiPoint { text: string; type: string; cites: string[]; quote: string; verified: boolean }
export interface AiOutput {
  id: number; task: AiTask; label: string; status: 'running' | 'draft' | 'saved' | 'failed'; quote: string | null; question: string | null
  result: { summary: string; points: AiPoint[]; gaps: string; actions?: AiAction[]; proposal?: AiProposal | null; stats: { points: number; verified: number } } | null
  error: string | null; citations: { sources?: AiSource[] }; cost_usd: number | null; model: string | null; created_at: string; reused?: boolean
  book_id: number | null; doc_path: string | null; anchor: Record<string, any> | null
  suggestion?: { id: number; status: 'pending' | 'accepted' | 'dismissed'; level: number | null } | null
}
export interface AiSelection { quote: string; page: number | null; anchor?: Record<string, any> }

/** The two runs that are about a whole text and have a page of their own: one button, no passage, their own results. */
const SINGLE = {
  wrapup: { title: '读完总结 · 行动计划', label: '读完总结', button: '生成读完总结', none: '还没有生成过读完总结。',
    hint: '把你在这里的划线、批注、想法和疑问整理成一份总结：你抓住了哪些要点、自己的想法怎么变化、和作者哪里不同，再给 2–5 条带出处的行动建议。每条建议可以「记成想法」。' },
  note_check: { title: '对照原文看我的笔记', label: '对照原文看我的笔记', button: '让 AI 对照原文看我的笔记', none: '还没有对照过。',
    hint: '把你写的笔记和思考，和原文里最接近的段落放在一起比：哪些抓住了、原文说了而你没记的、和原文不一样的地方。每条都标出处；AI 只看到节选（笔记超过 12 条时只看最近 12 条），不打分、不评等级，也不会改你的笔记。' },
  assess: { title: 'AI 提议等级', label: 'AI 提议等级', button: '让 AI 根据我的记录提议等级', none: '还没有让 AI 提议过。',
    hint: 'AI 只看关联到这项能力的记录：阅读复盘里你写的笔记、项目结果、完成并写了交付物的任务。它不看你的自评，也不会自己改等级：提议要你点「采纳」才记成一次评估，你可以改成自己认为的等级。没有记录时不会猜。记录多的时候最多看 12 条，项目记录优先。' },
} as const

export function AiPanel({ bookId, docPath, selection, inline, wrapup, noteCheck, assess, onChanged, onClearSelection, onOpenSource, onClose }: {
  bookId?: number; docPath?: string; selection: AiSelection | null; inline?: boolean
  wrapup?: boolean   // 读完总结 only (the archive page): one button, no passage, its own results
  noteCheck?: boolean   // 对照原文看我的笔记 only (a reading review)
  assess?: boolean      // AI 提议等级 only (a skill: docPath is "skill:<id>")
  onChanged?: () => void   // an accepted proposal changed the skill
  onClearSelection: () => void
  onOpenSource?: (s: AiSource, quote: string | null) => boolean   // true: handled in place (a page of this book); else a link is followed
  onClose: () => void
}) {
  const [items, setItems] = useState<AiOutput[] | null>(null)
  const [budget, setBudget] = useState<{ cap: number; spent: number } | null>(null)
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [over, setOver] = useState<{ body: Record<string, any>; message: string } | null>(null)
  const tz = new Date().getTimezoneOffset()
  const only = wrapup ? 'wrapup' : noteCheck ? 'note_check' : assess ? 'assess' : null
  const single = only && SINGLE[only]
  const where = bookId != null ? `book_id=${bookId}` : `doc_path=${encodeURIComponent(docPath ?? '')}`

  // another book or document: start from its own list; answers to requests made for the old one are dropped
  const here = useRef(where)
  here.current = where
  const same = useCallback((i: AiOutput) => bookId != null ? i.book_id === bookId : i.doc_path === docPath, [bookId, docPath])
  useEffect(() => { setItems(null); setOver(null); setError(null) }, [where])
  const load = useCallback(() => {
    api<AiOutput[]>(`/ai?${where}`)
      // a run started before this answer came back is kept (the list may have been read before it was saved)
      .then(r => { if (here.current === where) setItems(cur => [...(cur ?? []).filter(i => same(i) && !r.some(x => x.id === i.id)), ...r].sort((a, b) => b.id - a.id)) })
      .catch(e => { if (here.current === where) setError(e.message) })
    api<{ cap: number; spent: number }>(`/ai/budget?tz_offset=${tz}`).then(setBudget).catch(() => {})
  }, [where, tz, same])
  useEffect(load, [load])

  // runs in progress: ask again until they finish (the server keeps going if the phone drops the connection)
  const running = items?.filter(i => i.status === 'running').map(i => i.id).join(',') ?? ''
  useEffect(() => {
    if (!running) return
    const t = window.setInterval(async () => {
      const ids = running.split(',').map(Number)
      const fresh = await Promise.all(ids.map(id => api<AiOutput>(`/ai/${id}`).catch(() => null)))
      setItems(cur => cur?.map(i => fresh.find(f => f?.id === i.id) ?? i) ?? cur)
      if (fresh.some(f => f && f.status !== 'running')) api<{ cap: number; spent: number }>(`/ai/budget?tz_offset=${tz}`).then(setBudget).catch(() => {})
    }, 1500)
    return () => window.clearInterval(t)
  }, [running, tz])

  const run = async (body: Record<string, any>) => {
    setBusy(true); setError(null); setOver(null)
    const w = where
    try {
      const out = await api<AiOutput>('/ai/run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, tz_offset: tz }) })
      if (here.current !== w) return
      setItems(cur => [out, ...(cur ?? []).filter(i => i.id !== out.id)])
      if (body.task === 'ask') setQuestion('')
    } catch (e: any) {
      if (here.current !== w) return
      if (e instanceof ApiError && e.status === 402) setOver({ body, message: e.message })
      else setError(e.message)
    } finally { setBusy(false) }
  }
  const ask = (task: AiTask) => {
    const q = question.trim()
    if (task === 'wrapup' || task === 'note_check' || task === 'assess') { run({ task, book_id: bookId ?? null, doc_path: docPath ?? null }); return }
    if (task === 'ask' && !q) return
    if (!selection?.quote && !q) { setError('先在原文里选中一段，再点「问 AI」；或者直接写下问题。'); return }
    run({ task, book_id: bookId ?? null, doc_path: docPath ?? null, quote: selection?.quote ?? '', question: task === 'ask' ? q : (q || ''),
      page: selection?.page ?? null, anchor: selection?.anchor ?? null })
  }
  const shownItems = only ? items?.filter(i => i.task === only) : items
  const act = async (o: AiOutput, what: 'save' | 'unsave' | 'delete') => {
    try {
      const path = what === 'delete' ? `/ai/${o.id}/delete` : `/ai/${o.id}/save${what === 'unsave' ? '?saved=false' : ''}`
      const r = await api<AiOutput>(path, { method: 'POST' })
      setItems(cur => what === 'delete' ? cur?.filter(i => i.id !== o.id) ?? cur : cur?.map(i => i.id === o.id ? r : i) ?? cur)
    } catch (e: any) { setError(e.message) }
  }
  const decide = async (o: AiOutput, action: 'accept' | 'dismiss', level?: number): Promise<void> => {
    setError(null)
    try {
      await api(`/growth/suggestions/${o.result?.proposal?.suggestion_id}/decide`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, level, today: today() }) })
      const r = await api<AiOutput>(`/ai/${o.id}`)
      setItems(cur => cur?.map(i => i.id === o.id ? r : i) ?? cur)
      if (action === 'accept') onChanged?.()
    } catch (e: any) { setError(e.message) }
  }

  return (
    <aside className={`rd-panel rd-ai${inline ? ' inline' : ''}${single ? ' wrapup' : ''}`} aria-label={single ? single.label : 'AI 助手'}>
      <div className="rd-panel-head"><b>{single ? single.title : 'AI 助手'}</b>
        {budget && <span className="faint" title="每天的上限，超过要你确认">今天 ${budget.spent.toFixed(3)} / ${budget.cap.toFixed(2)}</span>}
        {!single && <button className="rd-icon" onClick={onClose} aria-label="关闭 AI 助手">×</button>}</div>
      <div className="rd-ai-ask">
        {single && only ? <>
          <p className="faint">{single.hint}</p>
          <div className="rd-ai-tasks"><button className="rd-btn primary" disabled={busy} onClick={() => ask(only)}>{single.button}</button></div>
        </> : <>
        {selection?.quote
          ? <blockquote className="rd-ai-sel">{selection.quote.length > 160 ? selection.quote.slice(0, 160) + '…' : selection.quote}
              <button className="rd-icon small" onClick={onClearSelection} aria-label="不针对这段">×</button></blockquote>
          : <p className="faint">在原文里选中一段，点「问 AI」，再选下面一种；也可以直接提问。</p>}
        <div className="rd-ai-tasks">
          {AI_TASKS.map(([k, label, hint]) => <button key={k} className="rd-btn" disabled={busy} title={hint} onClick={() => ask(k)}>{label}</button>)}
        </div>
        <div className="rd-ai-q">
          <textarea className="rd-input" rows={2} value={question} onChange={e => setQuestion(e.target.value)} placeholder="或者问一个具体的问题"
            onKeyDown={e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) ask('ask') }} aria-label="向 AI 提问" />
          <button className="rd-btn primary" disabled={busy || !question.trim()} onClick={() => ask('ask')}>提问</button>
        </div>
        <p className="faint small">不联网：只依据原文、你书库里的书和你自己的记录，每条都标出处。结果是草稿，点「保存」才进阅读档案。</p>
        </>}
        {over && <div className="rd-ai-over" role="alert"><p>{over.message}</p>
          <button className="rd-btn" onClick={() => setOver(null)}>算了</button>
          <button className="rd-btn primary" onClick={() => run({ ...over.body, confirm: true })}>仍然继续</button></div>}
        {busy && <p className="faint small" role="status">正在找原文和你的记录……（第一次打开时要多等一会儿）</p>}
        {error && <p className="rd-err" role="alert">{error} <button onClick={() => setError(null)}>知道了</button></p>}
      </div>
      <div className="rd-panel-body">
        {shownItems && !shownItems.length && <p className="rd-empty">{single ? single.none : '还没有用过 AI 助手。'}</p>}
        {shownItems?.map(o => <AiCard key={o.id} o={o} onOpenSource={onOpenSource} onAct={act} onDecide={decide}
          onRetry={() => run({ task: o.task, book_id: bookId ?? null, doc_path: docPath ?? null, quote: o.quote ?? '', question: o.question ?? '',
            page: o.citations.sources?.find(s => s.selected)?.page ?? null, anchor: o.anchor ?? null })} />)}
      </div>
    </aside>
  )
}

function sourceHref(s: AiSource): string {
  if (s.doc_path) return `/growth?file=${encodeURIComponent(s.doc_path)}`
  if (s.annotation_id && !s.book_id) return '/knowledge'
  const p = new URLSearchParams()
  if (s.page) p.set('page', String(s.page))
  return `/read/${s.book_id}${p.toString() ? `?${p}` : ''}`
}

const SOURCE_KIND: Record<string, string> = { S: '原文', B: '书库', M: '你的记录', G: '成长笔记' }

function AiCard({ o, onOpenSource, onAct, onDecide, onRetry }: {
  o: AiOutput; onDecide: (o: AiOutput, action: 'accept' | 'dismiss', level?: number) => Promise<void>; onOpenSource?: (s: AiSource, quote: string | null) => boolean; onAct: (o: AiOutput, what: 'save' | 'unsave' | 'delete') => void; onRetry: () => void
}) {
  const sources = new Map((o.citations.sources ?? []).map(s => [s.id, s]))
  const [open, setOpen] = useState<string | null>(null)
  // open = "<point index>:<source id>", so the source is shown around that point's checked quote
  const [openPoint, openId] = open ? [Number(open.split(':')[0]), open.split(':')[1]] : [-1, '']
  const shown = open ? sources.get(openId) : null
  const shownQuote = open && !open.startsWith('a') ? o.result?.points[openPoint]?.quote ?? '' : ''
  return (
    <article className={`rd-ai-card s-${o.status}`}>
      <header>
        <b>{o.label}</b>
        {o.quote && <span className="faint rd-ai-q1">「{o.quote.slice(0, 24)}{o.quote.length > 24 ? '…' : ''}」</span>}
        {o.question && <span className="faint rd-ai-q1">问：{o.question.slice(0, 30)}</span>}
      </header>
      {o.status === 'running' && <p className="faint" role="status">正在生成……（约 10–30 秒，可以先继续读）</p>}
      {o.status === 'failed' && <p className="rd-err">{o.error} <button onClick={onRetry}>重试</button></p>}
      {o.result && <>
        {o.result.summary && <p className="rd-ai-sum">{o.result.summary}</p>}
        <ol className="rd-ai-points">
          {o.result.points.map((p, i) => (
            <li key={i} className={`t-${p.type}`}>
              <span className={`rd-ai-type t-${p.type}`}>{TYPE_LABEL[p.type] ?? p.type}</span>
              {!p.verified && <span className="rd-ai-weak" title="AI 给的引文在原文里找不到，这条只能当参考">证据不足</span>}
              <span>{p.text}</span>
              {p.cites.map(c => {
                const s = sources.get(c)
                const k = `${i}:${c}`
                return <button key={c} className="rd-ai-cite" aria-pressed={open === k} onClick={() => setOpen(o2 => o2 === k ? null : k)}
                  title={s ? `${SOURCE_KIND[c[0]]}：${s.title ?? ''}${s.page ? ` 第 ${s.page} 页` : ''}` : c}>{c}{s?.page ? ` · p.${s.page}` : ''}</button>
              })}
            </li>
          ))}
        </ol>
        {shown && !open?.startsWith('a') && (
          <div className="rd-ai-src">
            <p className="faint">{SOURCE_KIND[shown.id[0]]} · {shown.title}{shown.chapter ? ` · ${shown.chapter}` : ''}{shown.page ? ` · 第 ${shown.page} 页` : ''}</p>
            <SourceText text={shown.text} quote={shownQuote} />
            {(shown.book_id || shown.doc_path) ? <SourceLink s={shown} onOpen={s => onOpenSource?.(s, o.quote) ?? false} /> : null}
          </div>
        )}
        {!!o.result.actions?.length && <>
          <h4 className="rd-ai-h">行动建议</h4>
          <ol className="rd-ai-points rd-ai-actions">
            {o.result.actions.map((a, i) => <ActionItem key={i} o={o} a={a} i={i} cite={c => {
              const s = sources.get(c); const k = `a${i}:${c}`
              return <button key={c} className="rd-ai-cite" aria-pressed={open === k} onClick={() => setOpen(o2 => o2 === k ? null : k)}
                title={s ? `${SOURCE_KIND[c[0]]}：${s.title ?? ''}${s.page ? ` 第 ${s.page} 页` : ''}` : c}>{c}{s?.page ? ` · p.${s.page}` : ''}</button>
            }} />)}
          </ol>
        </>}
        {shown && open?.startsWith('a') && (
          <div className="rd-ai-src">
            <p className="faint">{SOURCE_KIND[shown.id[0]]} · {shown.title}{shown.page ? ` · 第 ${shown.page} 页` : ''}</p>
            <SourceText text={shown.text} quote="" />
            {(shown.book_id || shown.doc_path) ? <SourceLink s={shown} onOpen={s => onOpenSource?.(s, null) ?? false} /> : null}
          </div>
        )}
        {o.task === 'assess' && <Proposal o={o} onDecide={onDecide} />}
        {o.result.gaps && <p className="faint rd-ai-gaps">资料里没有覆盖：{o.result.gaps}</p>}
      </>}
      <footer>
        <span className="faint">{o.cost_usd != null ? `$${o.cost_usd.toFixed(4)}` : ''}{o.result ? ` · ${o.result.stats.verified}/${o.result.stats.points} 条有核对过的出处` : ''}</span>
        <span className="rd-grow" />
        {(o.status === 'draft' || o.status === 'saved') && (o.status === 'saved'
          ? <button className="rd-btn" onClick={() => onAct(o, 'unsave')}>已保存 ✓</button>
          : <button className="rd-btn primary" onClick={() => onAct(o, 'save')}>保存</button>)}
        {o.status !== 'running' && <button className="rd-btn danger" onClick={() => onAct(o, 'delete')}>删除</button>}
      </footer>
    </article>
  )
}

const LEVEL_ZH = ['没接触过', '在学', '能判断例子', '能讲清', '用过一次', '能教别人', '熟练掌握']

/** The proposed level and the learner's answer. Nothing about the skill changes until 采纳 is pressed. */
function Proposal({ o, onDecide }: { o: AiOutput; onDecide: (o: AiOutput, action: 'accept' | 'dismiss', level?: number) => Promise<void> }) {
  const p = o.result?.proposal
  const [level, setLevel] = useState(p?.level ?? 1)
  const [busy, setBusy] = useState(false)
  const answer = async (action: 'accept' | 'dismiss') => { setBusy(true); try { await onDecide(o, action, action === 'accept' ? level : undefined) } finally { setBusy(false) } }
  if (!p) return <p className="rd-ai-proposal faint">AI 没有提议等级：现有记录还不足以支持一个等级。</p>
  const st = o.suggestion?.status ?? 'pending'
  const top = ['project', 'exercise', 'feedback'].includes(p.evidence_type) ? 7 : 4   // the same limit the server holds a manual assessment to
  return (
    <div className="rd-ai-proposal">
      <p><b>AI 提议：第 {p.level} 级 {p.level_zh}</b><span className="faint">（{p.level_name}）· 依据类型：{p.evidence_label} · {p.current ? `现在记录的是第 ${p.current} 级` : '现在还没有评估'}</span></p>
      {p.asked > p.level && <p className="faint">AI 原本想提第 {p.asked} 级，但引用的记录里没有项目、练习或真实反馈，按评估规则只能到第 {p.level} 级。</p>}
      {p.reason && <p>{p.reason}</p>}
      {st === 'pending' ? (
        <div className="rd-ai-decide">
          <label className="faint">我认为是 <select className="rd-input" value={level} onChange={e => setLevel(Number(e.target.value))} aria-label="我认为的等级">
            {LEVEL_ZH.slice(0, top).map((zh, i) => <option key={i} value={i + 1}>第 {i + 1} 级 {zh}</option>)}</select></label>
          <button className="rd-btn primary" disabled={busy} onClick={() => answer('accept')}>采纳，记成一次评估</button>
          <button className="rd-btn" disabled={busy} onClick={() => answer('dismiss')}>不采纳</button>
          {top < 7 && <span className="faint">第 5 级以上要有项目记录作依据，这次引用的记录里没有。</span>}
        </div>
      ) : <p className="faint">{st === 'accepted' ? `你已采纳，记成了第 ${o.suggestion?.level ?? p.level} 级的一次评估。` : '你没有采纳，等级没有变。'}</p>}
    </div>
  )
}

function SourceLink({ s, onOpen }: { s: AiSource; onOpen: (s: AiSource) => boolean }) {
  return <Link className="rd-btn small" to={sourceHref(s)} state={{ back: true }} onClick={e => { if (onOpen(s)) e.preventDefault() }}>
    {s.doc_path ? '打开文档' : '去原文这一页'}</Link>
}

// about 300 characters of a source, around the point's checked quote (marked) when it has one
function SourceText({ text, quote }: { text: string; quote: string }) {
  const m = findQuote(text, quote)
  if (!m) return <p>{text.length > 300 ? text.slice(0, 300) + '…' : text}</p>
  const [at, end] = m
  const from = Math.max(0, at - 120), to = Math.min(text.length, end + 120)
  return <p>{from > 0 && '…'}{text.slice(from, at)}<mark>{text.slice(at, end)}</mark>{text.slice(end, to)}{to < text.length && '…'}</p>
}

// where the quote is in the text, matched the way the server checks it (relations.quote_in): whitespace and
// soft hyphens ignored, case ignored, quote marks and end punctuation trimmed
function findQuote(text: string, quote: string): [number, number] | null {
  const skip = (ch: string) => /\s|\u00ad/.test(ch)
  const q = quote.split('').filter(ch => !skip(ch)).join('').toLowerCase().replace(/^[…。.,，"'“”]+|[…。.,，"'“”]+$/g, '')
  if (q.length < 2) return null
  const pos: number[] = []
  let flat = ''
  for (let i = 0; i < text.length; i++) if (!skip(text[i])) { pos.push(i); flat += text[i].toLowerCase() }
  const k = flat.indexOf(q)
  return k < 0 ? null : [pos[k], pos[k + q.length - 1] + 1]
}

// a next step from 读完总结: the learner keeps it as their own 想法 only by pressing the button
function ActionItem({ o, a, i, cite }: { o: AiOutput; a: AiAction; i: number; cite: (c: string) => JSX.Element }) {
  const [kept, setKept] = useState<'no' | 'saving' | 'yes'>('no')
  const [err, setErr] = useState<string | null>(null)
  const keep = async () => {
    setKept('saving'); setErr(null)
    try {
      const text = a.when ? `${a.text}（${a.when}）` : a.text
      let r = await api<{ id: number; deleted_at?: string | null; note: { body: string } | null }>('/annotations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
        kind: 'thought', anchor: {}, quote: '', book_id: o.book_id, doc_path: o.doc_path, tags: ['行动计划'],
        text, client_id: `ai-${o.id}-action-${i}` }) })   // pressed twice: one record
      if (r.deleted_at) r = await api(`/annotations/${r.id}/restore`, { method: 'POST' })   // kept before, deleted since: back again
      if (!r.note) await api(`/annotations/${r.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }) })   // its words deleted on 我的想法
      setKept('yes')
    } catch (e: any) { setKept('no'); setErr(e.message) }
  }
  return (
    <li>
      <span>{a.text}</span>{a.when && <span className="faint"> · {a.when}</span>}
      {a.cites.map(cite)}
      {kept === 'yes'
        ? <span className="faint small"> 已记成想法 ✓</span>
        : <button className="rd-btn small" disabled={kept === 'saving'} onClick={keep}>记成想法</button>}
      {err && <span className="rd-err small"> {err}</span>}
    </li>
  )
}
