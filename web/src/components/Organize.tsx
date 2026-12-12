import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, patch, post } from '../api'
import {
  Category, CategoryInfo, Playlist, PlaylistSummary, SourceType, SuggestionRow, fmtDuration, playlistPage, sourceLink,
  sourceListApi, sourceOrder,
} from '../media'

export const UNSORTED = '__unsorted__'
const label = (n: string | null) => n ?? '未分类'

/**
 * 分类 for the list page: chips with counts (the active kind only), and a 整理 panel to create, rename,
 * merge and delete categories and to run AI 整理分类 (estimate first, batches with progress, nothing filed
 * until accepted).
 */
export function CategoryBar({ type: kind, value, onChange, onChanged }: {
  type: SourceType | 'all'; value: string; onChange: (v: string) => void; onChanged: () => void
}) {
  // 全部 (podcasts and videos together): counts, AI sorting and suggestions cover both kinds
  const type: SourceType | null = kind === 'all' ? null : kind
  const n = (c: Category) => kind === 'all' ? c.podcast + c.video : c[kind]
  const [info, setInfo] = useState<CategoryInfo | null>(null)
  const [open, setOpen] = useState(false)
  const [everything, setEverything] = useState(false)
  const load = async () => {
    try {
      const r = await api<CategoryInfo>(`/media/categories?${type ? `type=${type}&` : ''}everything=${everything}`)
      setInfo(r)
      // the filtered category was renamed, merged or deleted: show everything rather than an empty list
      if (value !== '全部' && value !== UNSORTED && !r.categories.some(c => c.name === value)) onChange('全部')
    } catch { /* list still works */ }
  }
  useEffect(() => { load() }, [type, everything]) // eslint-disable-line react-hooks/exhaustive-deps
  const changed = () => { load(); onChanged() }
  if (!info) return null
  const cats = info.categories.filter(c => n(c) > 0 || (c.name !== null && open))
  const total = info.categories.reduce((s, c) => s + n(c), 0)
  const pending = info.suggestions.length
  return (
    <div className="cat-bar">
      <div className="chips" role="group" aria-label="分类">
        <button className={`chip${value === '全部' ? ' on' : ''}`} onClick={() => onChange('全部')}>全部 <span className="num faint">{total}</span></button>
        {cats.filter(c => n(c) > 0).map(c => {
          const v = c.name ?? UNSORTED
          return <button key={v} className={`chip${value === v ? ' on' : ''}${c.name === null ? ' cat-unsorted' : ''}`} onClick={() => onChange(v)}>
            {label(c.name)} <span className="num faint">{n(c)}</span></button>
        })}
        <button className={`chip cat-manage${open ? ' on' : ''}`} onClick={() => setOpen(o => !o)} aria-expanded={open}>
          整理分类{pending ? <span className="cat-badge">{pending}</span> : null}
        </button>
      </div>
      {open && <CategoryPanel type={type} info={info} onChanged={changed} onFilter={onChange} everything={everything} setEverything={setEverything} />}
    </div>
  )
}

function CategoryPanel({ type, info, onChanged, onFilter, everything, setEverything }: {
  type: SourceType | null; info: CategoryInfo; onChanged: () => void; onFilter: (v: string) => void
  everything: boolean; setEverything: (v: boolean) => void
}) {
  const [name, setName] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const run = async (f: () => Promise<unknown>, ok?: string) => {
    setBusy(true); setMsg(null)
    try { await f(); if (ok) setMsg(ok); onChanged() } catch (e: any) { setMsg(e.message) } finally { setBusy(false) }
  }
  const named = info.categories.filter((c): c is Category & { name: string } => c.name !== null)
  return (
    <div className="panel cat-panel">
      <AiSort type={type} info={info} onChanged={onChanged} everything={everything} setEverything={setEverything} />
      <h3 className="cat-h">我的分类</h3>
      <form className="row cat-new" onSubmit={e => { e.preventDefault(); if (name.trim()) run(() => post('/media/categories', { name }), `已添加「${name.trim()}」`).then(() => setName('')) }}>
        <input value={name} onChange={e => setName(e.target.value)} placeholder="新分类，比如：美股投资" maxLength={20} aria-label="新分类名" />
        <button className="btn small" disabled={busy || !name.trim()}>添加</button>
      </form>
      {named.length === 0 ? <p className="faint">还没有分类。可以自己加，也可以让 AI 先整理一遍。</p> : (
        <ul className="cat-list">
          {named.map((c, i) => <CategoryRow key={c.name} c={c} type={type} first={i === 0} last={i === named.length - 1} busy={busy}
            onRun={run} onFilter={onFilter} order={named.map(x => x.name)} />)}
        </ul>
      )}
      {msg && <p className="faint cat-msg" role="status">{msg}</p>}
    </div>
  )
}

function CategoryRow({ c, type, first, last, busy, onRun, onFilter, order }: {
  c: Category & { name: string }; type: SourceType | null; first: boolean; last: boolean; busy: boolean
  onRun: (f: () => Promise<unknown>, ok?: string) => Promise<void>; onFilter: (v: string) => void; order: string[]
}) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState(c.name)
  const [ask, setAsk] = useState<string | null>(null)
  const other = type === 'podcast' ? c.video : type === 'video' ? c.podcast : 0
  const count = type ? c[type] : c.podcast + c.video
  const move = (d: -1 | 1) => {
    const i = order.indexOf(c.name); const n = [...order]; [n[i], n[i + d]] = [n[i + d], n[i]]
    onRun(() => post('/media/categories/order', { names: n }))
  }
  const rename = async (merge = false) => {
    try {
      await patch('/media/categories', { old: c.name, new: val, merge }); setEditing(false); setAsk(null)
      await onRun(async () => {}, merge ? `已把「${c.name}」合并进「${val.trim()}」` : `已改名为「${val.trim()}」`)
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
          <button className="btn small" disabled={busy || !val.trim() || val.trim() === c.name}>改名</button>
          <button type="button" className="btn small ghost" onClick={() => { setEditing(false); setVal(c.name); setAsk(null) }}>取消</button>
        </form>
      ) : (
        <>
          <button className="link-btn grow cat-name" onClick={() => onFilter(c.name)}>{c.name}</button>
          <span className="faint num">{count} 集{other ? `（另有 ${other} 个${type === 'podcast' ? '视频' : '播客'}）` : ''}</span>
          <span className="cat-actions">
            <button className="icon-btn" disabled={busy || first} onClick={() => move(-1)} aria-label="上移">↑</button>
            <button className="icon-btn" disabled={busy || last} onClick={() => move(1)} aria-label="下移">↓</button>
            <button className="link-btn" onClick={() => setEditing(true)}>改名/合并</button>
            <button className="link-btn danger" disabled={busy} onClick={() => {
              const n = c.podcast + c.video
              if (!n || window.confirm(`删除「${c.name}」？里面的 ${n} 集会变成未分类，不会删掉节目。`))
                onRun(() => post('/media/categories/delete', { name: c.name }), `已删除「${c.name}」`)
            }}>删除</button>
          </span>
        </>
      )}
      {ask && <div className="cat-ask"><span>{ask}</span><button className="btn small" onClick={() => rename(true)}>合并</button></div>}
    </li>
  )
}

/** AI 整理分类: estimate → confirm → batches (progress, a failed batch can be retried) → review. */
function AiSort({ type, info, onChanged, everything, setEverything }: {
  type: SourceType | null; info: CategoryInfo; onChanged: () => void; everything: boolean; setEverything: (v: boolean) => void
}) {
  const [state, setState] = useState<'idle' | 'running'>('idle')
  const [done, setDone] = useState(0)
  const [err, setErr] = useState<string | null>(null)
  const stop = useRef(false)
  const total = useRef(0)
  const start = async () => {
    stop.current = false; setErr(null); setDone(0); total.current = info.to_sort; setState('running')
    try {
      for (let guard = 0; guard < 200 && !stop.current; guard++) {
        const r = await post<{ suggestions: SuggestionRow[]; remaining: number }>('/media/categories/suggest', { type, everything })
        setDone(d => d + r.suggestions.filter(s => !s.error).length)
        onChanged()
        // episodes the model skipped stay unsorted; stop instead of asking about them again and again
        if (!r.remaining || r.suggestions.every(s => s.error)) break
      }
    } catch (e: any) { setErr(`${e.message}。已生成的建议都保留了，可以再点一次继续。`) } finally { setState('idle'); onChanged() }
  }
  const rows = info.suggestions.filter(s => !type || s.source_type === type)
  return (
    <div className="cat-ai">
      <div className="row cat-ai-head">
        <div className="grow">
          <h3 className="cat-h">AI 整理分类</h3>
          <p className="faint">{state === 'running'
            ? `正在整理…已给出 ${done} / ${total.current} 集的建议`
            : info.to_sort
              ? `${info.to_sort} 集${everything ? '（包括已分类的）' : '还没分类（含默认的「会员播客」）'}。AI 只看标题和字幕开头，按你的分类给建议，你确认后才生效。预计约 $${info.estimate_usd.toFixed(3)}。`
              : everything ? '每一集都已经有建议了。' : '没有待整理的。新传的节目没分类时会出现在这里。'}</p>
          {state === 'idle' && <label className="pl-auto faint"><input type="checkbox" checked={everything} onChange={e => setEverything(e.target.checked)} /> 已分类的也重新整理（比如按标题自动归到「核心会员会议」的）</label>}
        </div>
        {state === 'running'
          ? <button className="btn small ghost" onClick={() => { stop.current = true }}>停止</button>
          : info.to_sort > 0 && <button className="btn small" onClick={start}>开始整理（约 ${info.estimate_usd.toFixed(3)}）</button>}
      </div>
      {err && <p className="err-text">{err}</p>}
      {rows.length > 0 && <Suggestions rows={rows} type={type} onChanged={onChanged} />}
    </div>
  )
}

function Suggestions({ rows, type, onChanged }: { rows: SuggestionRow[]; type: SourceType | null; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const act = async (f: () => Promise<unknown>) => { setBusy(true); try { await f() } finally { setBusy(false); onChanged() } }
  const fresh = Array.from(new Set(rows.filter(r => r.new).map(r => r.category)))
  return (
    <div className="cat-sugg">
      <div className="row">
        <b className="grow">{rows.length} 条建议{fresh.length ? `，会新建：${fresh.join('、')}` : ''}</b>
        <button className="btn small" disabled={busy} onClick={() => act(() => post('/media/categories/accept', { type }))}>全部接受</button>
      </div>
      <ul className="cat-sugg-list">
        {rows.map(r => (
          <li key={r.book_id} className="cat-sugg-row">
            <div className="grow">
              <Link to={sourceLink(r.source_type, r.book_id)} className="cat-sugg-title">{r.title}</Link>
              <p className="faint">{r.current ? `${r.current} → ` : ''}<b className="cat-to">{r.category}</b>{r.new && <span className="cat-newtag">新</span>}　{r.reason}</p>
            </div>
            <span className="cat-actions">
              <button className="btn small ghost" disabled={busy} onClick={() => act(() => post('/media/categories/accept', { ids: [r.book_id] }))}>接受</button>
              <button className="link-btn" disabled={busy} onClick={() => act(() => post('/media/categories/dismiss', { ids: [r.book_id] }))}>不要</button>
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** 分类 on the episode page: pick one, type a new one, or accept the AI's suggestion. */
export function CategoryPicker({ id, value, suggestion, onChanged, noun = '分类' }: {
  id: number; value: string | null; suggestion: { category: string; new: boolean; reason: string } | null; onChanged: () => void; noun?: string
}) {
  const [cats, setCats] = useState<Category[] | null>(null)
  const [adding, setAdding] = useState(false)
  const [text, setText] = useState('')
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => { api<CategoryInfo>('/media/categories').then(r => setCats(r.categories)).catch(() => setCats([])) }, [value])
  const set = async (name: string | null) => {
    setErr(null)
    try { await patch(`/media/${id}`, { series: name }); setAdding(false); setText(''); onChanged() } catch (e: any) { setErr(e.message) }
  }
  const names = (cats ?? []).map(c => c.name).filter((n): n is string => !!n)
  return (
    <span className="cat-picker">
      {adding ? (
        <form className="row" onSubmit={e => { e.preventDefault(); if (text.trim()) set(text) }}>
          <input value={text} onChange={e => setText(e.target.value)} placeholder={`新${noun}`} maxLength={20} autoFocus aria-label={`新${noun}名`} />
          <button className="btn small">好</button>
          <button type="button" className="link-btn" onClick={() => setAdding(false)}>取消</button>
        </form>
      ) : (
        <select value={value ?? ''} aria-label={noun} onChange={e => e.target.value === '__new__' ? setAdding(true) : set(e.target.value || null)}>
          <option value="">{noun === '来源' ? '未标来源' : '未分类'}</option>
          {names.map(n => <option key={n} value={n}>{n}</option>)}
          {value && !names.includes(value) && <option value={value}>{value}</option>}
          <option value="__new__">＋ 新{noun}…</option>
        </select>
      )}
      {suggestion && suggestion.category !== value && !adding && (
        <button className="chip cat-suggest" title={suggestion.reason} onClick={() => set(suggestion.category)}>
          AI 建议：{suggestion.category}{suggestion.new ? '（新）' : ''}
        </button>
      )}
      {err && <span className="err-text">{err}</span>}
    </span>
  )
}

/** 加入播放列表: a small menu of the learner's lists, with a new one at the end. */
export function PlaylistMenu({ bookId, inLists, onChanged }: { bookId: number; inLists: number[]; onChanged: () => void }) {
  const [open, setOpen] = useState(false)
  const [lists, setLists] = useState<PlaylistSummary[] | null>(null)
  const [name, setName] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    api<PlaylistSummary[]>('/playlists').then(setLists).catch(e => setMsg(e.message))
    const close = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [open])
  const toggle = async (p: PlaylistSummary) => {
    try {
      if (inLists.includes(p.id)) { await post(`/playlists/${p.id}/items/remove`, { book_id: bookId }); setMsg(`已从「${p.name}」移除`) }
      else { await post(`/playlists/${p.id}/items`, { book_id: bookId }); setMsg(`已加入「${p.name}」`) }
      onChanged()
    } catch (e: any) { setMsg(e.message); return }
    api<PlaylistSummary[]>('/playlists').then(setLists).catch(() => { /* counts refresh next time */ })
  }
  const create = async () => {
    try { await post<Playlist>('/playlists', { name, book_ids: [bookId] }); setMsg(`已新建「${name.trim()}」并加入`); setName(''); onChanged(); setLists(await api('/playlists')) }
    catch (e: any) { setMsg(e.message) }
  }
  return (
    <div className="pl-menu" ref={box}>
      <button className="link-btn" onClick={() => { setOpen(o => !o); setMsg(null) }} aria-expanded={open}>
        ＋ 播放列表{inLists.length ? `（${inLists.length}）` : ''}
      </button>
      {open && (
        <div className="pl-pop panel" role="dialog" aria-label="加入播放列表">
          {!lists ? <p className="faint">加载中…</p> : lists.length === 0 ? <p className="faint">还没有播放列表，新建一个：</p> : (
            <ul>
              {lists.map(p => (
                <li key={p.id}><label className="pl-check">
                  <input type="checkbox" checked={inLists.includes(p.id)} onChange={() => toggle(p)} />
                  <span className="grow">{p.name}</span><span className="faint num">{p.count}</span>
                </label></li>
              ))}
            </ul>
          )}
          <form className="row" onSubmit={e => { e.preventDefault(); if (name.trim()) create() }}>
            <input value={name} onChange={e => setName(e.target.value)} placeholder="新播放列表" maxLength={40} aria-label="新播放列表名" />
            <button className="btn small" disabled={!name.trim()}>新建</button>
          </form>
          {msg && <p className="faint" role="status">{msg}</p>}
          <Link to="/playlists" className="faint">管理播放列表 →</Link>
        </div>
      )}
    </div>
  )
}

/** Playing from a playlist (?list=): where this episode sits, and the next one. */
export function useNextUp(listId: string | null, bookId: number | undefined) {
  const [list, setList] = useState<Playlist | null>(null)
  useEffect(() => {
    if (!listId) { setList(null); return }
    const path = listId.startsWith('src:') ? sourceListApi(listId.slice(4), sourceOrder()) : `/playlists/${listId}`
    api<Playlist>(path).then(setList).catch(() => setList(null))
  }, [listId])
  if (!list || bookId == null) return null
  const i = list.items.findIndex(x => x.id === bookId)
  if (i < 0) return null
  return { list, index: i, next: list.items[i + 1] ?? null, prev: list.items[i - 1] ?? null }
}

export function playlistLink(listId: number | string, item: { id: number; source_type: string }, autoplay = false) {
  return `${sourceLink(item.source_type, item.id)}${sourceLink(item.source_type, item.id).includes('?') ? '&' : '?'}list=${encodeURIComponent(String(listId))}${autoplay ? '&autoplay=1' : ''}`
}

export function NextUp({ up, autoNext, setAutoNext }: {
  up: NonNullable<ReturnType<typeof useNextUp>>; autoNext: boolean; setAutoNext: (v: boolean) => void
}) {
  const nav = useNavigate()
  return (
    <div className="panel pl-nextup">
      <div className="grow">
        <span className="faint">播放列表 <Link to={playlistPage(up.list.id)}>{up.list.name}</Link>　第 {up.index + 1} / {up.list.items.length} 集</span>
        {up.next ? <p className="pl-next-title">下一集：{up.next.title} <span className="faint">{fmtDuration(up.next.duration_sec)}</span></p>
          : <p className="faint">这是列表里的最后一集。</p>}
      </div>
      <label className="pl-auto faint"><input type="checkbox" checked={autoNext} onChange={e => setAutoNext(e.target.checked)} /> 播完自动下一集</label>
      {up.prev && <button className="btn small ghost" onClick={() => nav(playlistLink(up.list.id, up.prev!, true))}>上一集</button>}
      {up.next && <button className="btn small" onClick={() => nav(playlistLink(up.list.id, up.next!, true))}>下一集</button>}
    </div>
  )
}
