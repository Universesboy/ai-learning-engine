import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { onAwake } from '../wake'
import { api, patch, post } from '../api'
import { SourceType, TopicCount, TopicInfo, TopicSuggestion, TopicSuggestionRow, sourceLink } from '../media'

export const UNTAGGED = '__untagged__'
export const NO_SOURCE = '__nosource__'
const TOP = 12
const put = <T = any>(path: string, body: unknown) =>
  api<T>(path, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

/** Topics, sources, AI proposals: loaded once by the list page and shared by the bar, the source menu and bulk edit. */
export function useTopicInfo(kind: SourceType | 'all', everything: boolean) {
  const type = kind === 'all' ? null : kind
  const [info, setInfo] = useState<TopicInfo | null>(null)
  const path = `/media/topics?${type ? `type=${type}&` : ''}everything=${everything}`
  const load = useCallback(() => {
    api<TopicInfo>(path).then(setInfo).catch(() => { /* list still works */ })
  }, [path])
  useEffect(() => { load() }, [load])
  useEffect(() => onAwake(path, load), [path, load])   // shown from a snapshot while the app woke up
  return { info, reload: load }
}

const countOf = (kind: SourceType | 'all', c: { podcast: number; video: number }) => kind === 'all' ? c.podcast + c.video : c[kind]

/**
 * 主题 for the list page: chips with counts (the active kind only) and a 整理主题 panel: AI 整理 (estimate first,
 * batches with progress, review and accept), the learner's topics (create, rename, merge, delete, order), and
 * 来源 that are really topics.
 */
export function TopicBar({ kind, info, value, onChange, onChanged }: {
  kind: SourceType | 'all'; info: TopicInfo | null; value: string; onChange: (v: string) => void; onChanged: () => void
}) {
  const [open, setOpen] = useState(false)
  const [more, setMore] = useState(false)
  useEffect(() => {
    // the filtered topic was renamed, merged or deleted: show everything rather than an empty list
    if (info && value !== '全部' && value !== UNTAGGED && !info.topics.some(t => t.name === value)) onChange('全部')
  }, [info]) // eslint-disable-line react-hooks/exhaustive-deps
  if (!info) return null
  const all = info.topics.filter(t => countOf(kind, t) > 0)
  // many topics: the biggest ones (and the one filtered on) first, the rest behind 更多; order stays the learner's
  const top = new Set([...all].sort((a, b) => countOf(kind, b) - countOf(kind, a)).slice(0, TOP).map(t => t.name))
  const shown = more || all.length <= TOP + 2 ? all : all.filter(t => top.has(t.name) || t.name === value)
  const hidden = all.length - shown.length
  const none = countOf(kind, info.untagged)
  const pending = info.suggestions.count
  return (
    <div className="cat-bar">
      <div className="chips" role="group" aria-label="主题">
        <button className={`chip${value === '全部' ? ' on' : ''}`} onClick={() => onChange('全部')}>全部主题</button>
        {shown.map(t => <button key={t.name} className={`chip${value === t.name ? ' on' : ''}`} onClick={() => onChange(t.name)}>
          {t.name} <span className="num faint">{countOf(kind, t)}</span></button>)}
        {hidden > 0 && <button className="chip" onClick={() => setMore(true)}>更多 {hidden} 个主题…</button>}
        {more && all.length > TOP + 2 && <button className="chip" onClick={() => setMore(false)}>收起</button>}
        {none > 0 && <button className={`chip cat-unsorted${value === UNTAGGED ? ' on' : ''}`} onClick={() => onChange(UNTAGGED)}>
          未分主题 <span className="num faint">{none}</span></button>}
        <button className={`chip cat-manage${open ? ' on' : ''}`} onClick={() => setOpen(o => !o)} aria-expanded={open}>
          整理主题{pending ? <span className="cat-badge">{pending > 999 ? '999+' : pending}</span> : null}
        </button>
      </div>
      {open && <TopicPanel kind={kind} info={info} onChanged={onChanged} onFilter={onChange} />}
    </div>
  )
}

function TopicPanel({ kind, info, onChanged, onFilter }: {
  kind: SourceType | 'all'; info: TopicInfo; onChanged: () => void; onFilter: (v: string) => void
}) {
  const [name, setName] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const run = async (f: () => Promise<unknown>, ok?: string) => {
    setBusy(true); setMsg(null)
    try { await f(); if (ok) setMsg(ok); onChanged(); return true } catch (e: any) { setMsg(e.message); return false } finally { setBusy(false) }
  }
  const sources = info.sources.filter((s): s is typeof s & { name: string } => s.name !== null)
  return (
    <div className="panel cat-panel">
      <AiTopics kind={kind} info={info} onChanged={onChanged} />
      <h3 className="cat-h">我的主题</h3>
      <form className="row cat-new" onSubmit={e => { e.preventDefault(); if (name.trim()) run(() => post('/media/topics', { name }), `已添加「${name.trim()}」`).then(ok => { if (ok) setName('') }) }}>
        <input value={name} onChange={e => setName(e.target.value)} placeholder="新主题，比如：AI产业" maxLength={20} aria-label="新主题名" />
        <button className="btn small" disabled={busy || !name.trim()}>添加</button>
      </form>
      {info.topics.length === 0 ? <p className="faint">还没有主题。可以自己加，也可以让 AI 先整理一遍。在列表里点「选择」可以一次给很多集加主题。</p> : (
        <ul className="cat-list">
          {info.topics.map((t, i) => <TopicRow key={t.name} t={t} kind={kind} first={i === 0} last={i === info.topics.length - 1} busy={busy}
            onRun={run} onFilter={onFilter} order={info.topics.map(x => x.name)} />)}
        </ul>
      )}
      {msg && <p className="faint cat-msg" role="status">{msg}</p>}
      {sources.length > 0 && (
        <details className="topic-sources">
          <summary className="faint">来源（{sources.length} 个）：哪些其实是主题？</summary>
          <p className="faint">来源说的是节目从哪来（马斯克访谈、核心会员会议），在列表上方的「全部来源」里筛。以前按「分类」整理过的名字如果其实是主题，可以改成主题：这些集会加上这个主题，来源清空。</p>
          <ul className="cat-list">
            {sources.map(s => (
              <li key={s.name} className="cat-row">
                <span className="grow cat-name">{s.name}</span>
                <span className="faint num">{s.podcast + s.video} 集</span>
                <button className="link-btn" disabled={busy} onClick={() => {
                  if (window.confirm(`把来源「${s.name}」改成主题？这 ${s.podcast + s.video} 集会加上主题「${s.name}」，来源清空。`))
                    run(() => post('/media/topics/from-source', { name: s.name }), `「${s.name}」已改成主题`)
                }}>改成主题</button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}

function TopicRow({ t, kind, first, last, busy, onRun, onFilter, order }: {
  t: TopicCount; kind: SourceType | 'all'; first: boolean; last: boolean; busy: boolean
  onRun: (f: () => Promise<unknown>, ok?: string) => Promise<boolean>; onFilter: (v: string) => void; order: string[]
}) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState(t.name)
  const [ask, setAsk] = useState<string | null>(null)
  const other = kind === 'podcast' ? t.video : kind === 'video' ? t.podcast : 0
  const move = (d: -1 | 1) => {
    const i = order.indexOf(t.name); const n = [...order]; [n[i], n[i + d]] = [n[i + d], n[i]]
    onRun(() => post('/media/topics/order', { names: n }))
  }
  const rename = async (merge = false) => {
    try {
      await patch('/media/topics', { old: t.name, new: val, merge }); setEditing(false); setAsk(null)
      await onRun(async () => {}, merge ? `已把「${t.name}」合并进「${val.trim()}」` : `已改名为「${val.trim()}」`)
    } catch (e: any) {
      if (String(e.message).includes('合并')) setAsk(e.message)
      else await onRun(() => Promise.reject(e))
    }
  }
  return (
    <li className="cat-row">
      {editing ? (
        <form className="row grow" onSubmit={e => { e.preventDefault(); rename() }}>
          <input value={val} onChange={e => { setVal(e.target.value); setAsk(null) }} maxLength={20} autoFocus aria-label="新名字" />
          <button className="btn small" disabled={busy || !val.trim() || val.trim() === t.name}>改名</button>
          <button type="button" className="btn small ghost" onClick={() => { setEditing(false); setVal(t.name); setAsk(null) }}>取消</button>
        </form>
      ) : (
        <>
          <button className="link-btn grow cat-name" onClick={() => onFilter(t.name)}>{t.name}</button>
          <span className="faint num">{countOf(kind, t)} 集{other ? `（另有 ${other} 个${kind === 'podcast' ? '视频' : '播客'}）` : ''}</span>
          <span className="cat-actions">
            <button className="icon-btn" disabled={busy || first} onClick={() => move(-1)} aria-label="上移">↑</button>
            <button className="icon-btn" disabled={busy || last} onClick={() => move(1)} aria-label="下移">↓</button>
            <button className="link-btn" onClick={() => setEditing(true)}>改名/合并</button>
            <button className="link-btn danger" disabled={busy} onClick={() => {
              const n = t.podcast + t.video
              if (!n || window.confirm(`删除主题「${t.name}」？${n} 集会去掉这个主题，节目本身不会删。`))
                onRun(() => post('/media/topics/delete', { name: t.name }), `已删除「${t.name}」`)
            }}>删除</button>
          </span>
        </>
      )}
      {ask && <div className="cat-ask"><span>{ask}</span><button className="btn small" onClick={() => rename(true)}>合并</button></div>}
    </li>
  )
}

/** AI 整理主题: estimate → confirm → batches (progress; a failed batch can be retried) → review → accept. */
function AiTopics({ kind, info, onChanged }: { kind: SourceType | 'all'; info: TopicInfo; onChanged: () => void }) {
  const type = kind === 'all' ? null : kind
  const [state, setState] = useState<'idle' | 'running'>('idle')
  const [done, setDone] = useState(0)
  const [err, setErr] = useState<string | null>(null)
  const [everything, setEverything] = useState(false)
  const [todo, setTodo] = useState({ n: info.to_sort, usd: info.estimate_usd })
  const stop = useRef(false)
  const total = useRef(0)
  // when this run started: what the model skips in it is not sent again, also after 再点一次继续
  const since = useRef<string | null>(null)
  useEffect(() => {
    if (!everything) { setTodo({ n: info.to_sort, usd: info.estimate_usd }); return }
    api<TopicInfo>(`/media/topics?${type ? `type=${type}&` : ''}everything=true`).then(r => setTodo({ n: r.to_sort, usd: r.estimate_usd })).catch(() => {})
  }, [everything, info.to_sort, info.estimate_usd, type])
  const start = async () => {
    if (!window.confirm(`让 AI 给 ${todo.n} 集提主题建议，预计约 $${todo.usd.toFixed(3)}。建议要你接受后才生效。开始吗？`)) return
    stop.current = false; setErr(null); setDone(0); total.current = todo.n; setState('running')
    let left = Infinity
    try {
      for (let guard = 0; guard < 400 && !stop.current; guard++) {
        type Batch = { suggestions: { error?: string }[]; remaining: number; since: string }
        const r: Batch = await post<Batch>('/media/topics/suggest', { type, everything, since: since.current })
        since.current = r.since
        setDone(d => d + r.suggestions.filter(s => !s.error).length)
        if (guard % 4 === 3) onChanged()
        // skips are remembered and not sent again, so the queue shrinks every batch; stop if it ever does not
        if (!r.remaining || !r.suggestions.length || r.remaining >= left) break
        left = r.remaining
      }
      since.current = null
      setEverything(false)
    } catch (e: any) { setErr(`${e.message}。已生成的建议都保留了，可以再点一次继续。`) } finally { setState('idle'); onChanged() }
  }
  return (
    <div className="cat-ai">
      <div className="row cat-ai-head">
        <div className="grow">
          <h3 className="cat-h">AI 整理主题</h3>
          <p className="faint">{state === 'running'
            ? `正在整理…已给出 ${done} / ${total.current} 集的建议`
            : todo.n
              ? `${todo.n} 集${everything ? '（包括已有主题的）' : '还没有主题'}。AI 看标题、来源和字幕开头，每集给 1–3 个主题，优先用你已有的主题。你接受后才生效。预计约 $${todo.usd.toFixed(3)}。`
              : everything ? '每一集都已经有建议了。' : '没有待整理的。新加的节目没有主题时会出现在这里。'}</p>
          {state === 'idle' && <label className="pl-auto faint"><input type="checkbox" checked={everything} onChange={e => setEverything(e.target.checked)} /> 已有主题的也重新整理</label>}
        </div>
        {state === 'running'
          ? <button className="btn small ghost" onClick={() => { stop.current = true }}>停止</button>
          : todo.n > 0 && <button className="btn small" onClick={start}>开始整理（约 ${todo.usd.toFixed(3)}）</button>}
      </div>
      {err && <p className="err-text">{err}</p>}
      {info.suggestions.count > 0 && <Review info={info} type={type} onChanged={onChanged} />}
    </div>
  )
}

/** Proposals: every proposed topic with its count (rename or drop it across all proposals), then the rows. */
function Review({ info, type, onChanged }: { info: TopicInfo; type: SourceType | null; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [val, setVal] = useState('')
  const act = async (f: () => Promise<unknown>, ok?: string) => {
    setBusy(true); setMsg(null)
    try { await f(); if (ok) setMsg(ok); return true } catch (e: any) { setMsg(e.message); return false } finally { setBusy(false); onChanged() }
  }
  const s = info.suggestions
  const fresh = s.topics.filter(t => t.new)
  return (
    <div className="cat-sugg">
      <div className="row">
        <b className="grow">{s.count} 集有建议{fresh.length ? `，会新建 ${fresh.length} 个主题` : ''}</b>
        <button className="btn small" disabled={busy} onClick={() => act(async () => {
          const r = await post<{ accepted: number }>('/media/topics/accept', { type }); setMsg(`已接受 ${r.accepted} 集`)
        })}>全部接受</button>
      </div>
      <p className="faint">先看一眼 AI 用到的主题：点名字可以改名（所有建议跟着改，改成已有主题就是合并），点 × 从所有建议里去掉。</p>
      <div className="topic-sum">
        {s.topics.map(t => editing === t.name ? (
          <form key={t.name} className="row topic-sum-edit" onSubmit={e => {
            e.preventDefault(); if (val.trim()) act(() => post('/media/topics/suggested', { old: t.name, new: val }), `建议里的「${t.name}」改成了「${val.trim()}」`).then(ok => { if (ok) setEditing(null) })
          }}>
            <input value={val} onChange={e => setVal(e.target.value)} maxLength={20} autoFocus aria-label="改成" />
            <button className="btn small" disabled={busy || !val.trim()}>改</button>
            <button type="button" className="link-btn" onClick={() => setEditing(null)}>取消</button>
          </form>
        ) : (
          <span key={t.name} className={`topic-chip${t.new ? ' is-new' : ''}`}>
            <button className="link-btn" disabled={busy} onClick={() => { setEditing(t.name); setVal(t.name) }} title="改名或合并">{t.name}</button>
            <span className="num faint">{t.count}</span>{t.new && <span className="cat-newtag">新</span>}
            <button className="topic-x" disabled={busy} aria-label={`从所有建议里去掉「${t.name}」`}
              onClick={() => act(() => post('/media/topics/suggested', { old: t.name, new: null }), `已从建议里去掉「${t.name}」`)}>×</button>
          </span>
        ))}
      </div>
      {msg && <p className="faint" role="status">{msg}</p>}
      <ul className="cat-sugg-list">
        {s.rows.map(r => <ReviewRow key={r.book_id} r={r} busy={busy} act={act} />)}
      </ul>
      {s.count > s.rows.length && <p className="faint">只列出最近的 {s.rows.length} 集，其余 {s.count - s.rows.length} 集的建议也在，「全部接受」会一起接受。</p>}
    </div>
  )
}

function ReviewRow({ r, busy, act }: { r: TopicSuggestionRow; busy: boolean; act: (f: () => Promise<unknown>) => Promise<boolean> }) {
  return (
    <li className="cat-sugg-row">
      <div className="grow">
        <Link to={sourceLink(r.source_type, r.book_id)} className="cat-sugg-title">{r.title}</Link>
        <p className="faint">
          {r.source && <span className="topic-src">{r.source}</span>}
          {r.current.length > 0 && <span>已有：{r.current.join('、')}　</span>}
          {r.topics.filter(t => !r.current.includes(t)).map(t => <b key={t} className="cat-to topic-inline">{t}{r.new.includes(t) && <span className="cat-newtag">新</span>}</b>)}
          　{r.reason}
        </p>
      </div>
      <span className="cat-actions">
        <button className="btn small ghost" disabled={busy} onClick={() => act(() => post('/media/topics/accept', { ids: [r.book_id] }))}>接受</button>
        <button className="link-btn" disabled={busy} onClick={() => act(() => post('/media/topics/dismiss', { ids: [r.book_id] }))}>不要</button>
      </span>
    </li>
  )
}

/** The names to offer when typing a topic. */
function TopicOptions({ id, names }: { id: string; names: string[] }) {
  return <datalist id={id}>{names.map(n => <option key={n} value={n} />)}</datalist>
}

/** 主题 on the episode page: chips to remove, a box to add (existing names offered), the AI's proposal. */
export function TopicPicker({ id, value, suggestion, onChanged }: {
  id: number; value: string[]; suggestion: TopicSuggestion | null; onChanged: () => void
}) {
  const [names, setNames] = useState<string[]>([])
  const [text, setText] = useState('')
  const [adding, setAdding] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => { api<TopicInfo>('/media/topics').then(r => setNames(r.topics.map(t => t.name))).catch(() => {}) }, [value])
  const save = async (next: string[]) => {
    setErr(null)
    try { await put(`/media/${id}/topics`, { names: next }); setText(''); setAdding(false); onChanged() } catch (e: any) { setErr(e.message) }
  }
  const has = (n: string) => value.some(v => v.toLowerCase() === n.trim().toLowerCase())
  const offered = (suggestion?.topics ?? []).filter(t => !has(t))
  return (
    <span className="topic-picker" aria-label="主题">
      {value.map(t => (
        <span key={t} className="topic-chip">
          <Link to={`/media?topic=${encodeURIComponent(t)}`}>{t}</Link>
          <button className="topic-x" onClick={() => save(value.filter(v => v !== t))} aria-label={`去掉主题「${t}」`}>×</button>
        </span>
      ))}
      {adding ? (
        <form className="row" onSubmit={e => { e.preventDefault(); if (text.trim() && !has(text)) save([...value, text]); else setAdding(false) }}>
          <input value={text} onChange={e => setText(e.target.value)} list={`topics-${id}`} placeholder="主题" maxLength={20} autoFocus aria-label="加主题" />
          <TopicOptions id={`topics-${id}`} names={names.filter(n => !has(n))} />
          <button className="btn small" disabled={!text.trim()}>加</button>
          <button type="button" className="link-btn" onClick={() => { setAdding(false); setText('') }}>取消</button>
        </form>
      ) : <button className="link-btn" onClick={() => setAdding(true)}>＋ 主题</button>}
      {offered.length > 0 && !adding && <>
        {offered.map(t => <button key={t} className="chip cat-suggest" title={suggestion?.reason} onClick={() => save([...value, t])}>AI 建议：{t}</button>)}
        {offered.length > 1 && <button className="link-btn" onClick={() => save([...value, ...offered])}>都加上</button>}
      </>}
      {err && <span className="err-text">{err}</span>}
    </span>
  )
}

/** 选择 mode on the list: add or remove topics on every selected episode at once. */
export function BulkTopics({ ids, info, selectedTopics, onDone, onClear }: {
  ids: number[]; info: TopicInfo | null; selectedTopics: string[]; onDone: (msg: string) => void; onClear: () => void
}) {
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const go = async (body: { add?: string[]; remove?: string[] }, ok: (r: { added: number; removed: number }) => string) => {
    setBusy(true); setErr(null)
    try { const r = await post<{ added: number; removed: number }>('/media/topics/tag', { ids, ...body }); setText(''); onDone(ok(r)) }
    catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  const pending = ids.length && info ? info.suggestions.count : 0
  return (
    <div className="panel bulk-bar" role="region" aria-label="批量改主题">
      <b className="bulk-count">已选 {ids.length} 集</b>
      <form className="row bulk-add" onSubmit={e => { e.preventDefault(); if (text.trim()) go({ add: [text] }, r => `已给 ${ids.length} 集加上「${text.trim()}」（新增 ${r.added}）`) }}>
        <input value={text} onChange={e => setText(e.target.value)} list="bulk-topics" placeholder="加主题：选已有的或输入新的" maxLength={20} aria-label="要加的主题" disabled={!ids.length} />
        <TopicOptions id="bulk-topics" names={info?.topics.map(t => t.name) ?? []} />
        <button className="btn small" disabled={busy || !ids.length || !text.trim()}>加上</button>
      </form>
      {selectedTopics.length > 0 && (
        <select className="select small" value="" disabled={busy || !ids.length} aria-label="去掉主题"
          onChange={e => { const n = e.target.value; if (n) go({ remove: [n] }, r => `已从 ${r.removed} 集去掉「${n}」`) }}>
          <option value="">去掉主题…</option>
          {selectedTopics.map(n => <option key={n} value={n}>{n}</option>)}
        </select>
      )}
      {pending > 0 && <button className="btn small ghost" disabled={busy || !ids.length} onClick={async () => {
        setBusy(true); setErr(null)
        try { const r = await post<{ accepted: number }>('/media/topics/accept', { ids }); onDone(`已接受 ${r.accepted} 集的 AI 建议`) }
        catch (e: any) { setErr(e.message) } finally { setBusy(false) }
      }}>接受这些集的 AI 建议</button>}
      <button className="link-btn" onClick={onClear}>完成</button>
      {err && <p className="err-text">{err}</p>}
    </div>
  )
}
