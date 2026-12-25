import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { ErrorBox, Skeleton } from '../components/ui'
import { NoteComposer, NoteItem } from '../components/Notes'
import { useQueryText } from '../nav'
import { Note, STANCES, Stance } from '../media'

/** 我的想法: every note, newest first; search, filter by mark, export, deleted ones restorable. */
export default function NotesPage() {
  const [params, setParams] = useSearchParams()
  const [q, setQ] = useQueryText(params.get('q') ?? '', v => setParams(v ? { q: v } : {}, { replace: true }))
  const [stance, setStance] = useState<Stance | null>(null)
  const [deleted, setDeleted] = useState(false)
  const [items, setItems] = useState<Note[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [writing, setWriting] = useState(false)
  const [tick, setTick] = useState(0)
  const query = new URLSearchParams({ ...(q.trim() ? { q: q.trim() } : {}), ...(stance ? { stance } : {}) }).toString()
  useEffect(() => {
    let stale = false
    const t = setTimeout(() => {
      api<Note[]>(`/notes?${query}${deleted ? '&deleted=true' : ''}`)
        .then(r => { if (!stale) { setItems(r); setError(null) } }).catch(e => { if (!stale) setError(e.message) })
    }, q ? 250 : 0)
    return () => { stale = true; clearTimeout(t) }
  }, [query, deleted, tick, q])
  const reload = () => setTick(t => t + 1)

  if (error) return <ErrorBox message={error} retry={reload} />
  return (
    <div className="fade-in">
      <div className="page-head">
        <div>
          <h1>我的想法</h1>
          <p className="muted">边听边记下的原话都在这里，改过的留着历史，删掉的可以恢复。</p>
        </div>
        <div className="row">
          <a className="btn small" href={`/api/notes/export.md?${query}`} download="我的想法.md">导出 Markdown</a>
          <button className="btn primary small" onClick={() => setWriting(w => !w)}>＋ 随手记</button>
        </div>
      </div>
      {writing && <NoteComposer ctx={{ bookId: null, t: null, timeKnown: false, quote: null }} onClose={() => setWriting(false)} onSaved={() => { setWriting(false); reload() }} />}
      <div className="stack">
        <input className="input" type="search" value={q} onChange={e => setQ(e.target.value)} placeholder="搜想法、原话、标题、标签……" aria-label="搜索想法" />
        <div className="chips" role="group" aria-label="标记">
          <button className={`chip${!stance && !deleted ? ' on' : ''}`} onClick={() => { setStance(null); setDeleted(false) }}>全部</button>
          {STANCES.map(([k, l]) => <button key={k} className={`chip${stance === k ? ' on' : ''}`} onClick={() => { setStance(s => s === k ? null : k); setDeleted(false) }}>{l}</button>)}
          <button className={`chip${deleted ? ' on' : ''}`} onClick={() => setDeleted(d => !d)}>已删除</button>
        </div>
        {!items ? <Skeleton h={240} /> : items.length
          ? <div className="panel note-list">{items.map(n => <NoteItem key={n.id} n={n} onChange={reload} showSource />)}</div>
          : <div className="empty">{q || stance || deleted ? '没有符合条件的想法。' : <>还没有想法。打开一集播客或视频，边听边点「记一下」；也可以点右上角随手记。</>}</div>}
      </div>
    </div>
  )
}
