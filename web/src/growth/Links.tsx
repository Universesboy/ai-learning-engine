import { FormEvent, useState } from 'react'
import { post } from '../api'
import { useSave } from './bits'
import { GrowthLink, Snapshot } from './model'
import { bookTitle } from '../title'

/** What a record can be tied to from these pages, and the words for each kind and each kind of tie. */
const KIND_ZH: Record<string, string> = {
  goal: '目标', skill: '能力', project: '项目', review: '阅读复盘', book: '来源', note: '笔记', annotation: '划线', concept: '知识点', task: '任务', result: '结果',
}
const TYPE_ZH: Record<string, string> = {
  related: '相关', supports: '支持', requires: '需要先会', practices: '用来练', evidence: '是它的证据', agrees: '观点一致', differs: '观点不同', extends: '是它的延伸',
}
const PICKABLE = ['goal', 'skill', 'project', 'review'] as const
type Pickable = typeof PICKABLE[number]

function options(data: Snapshot, kind: Pickable): [number, string][] {
  if (kind === 'goal') return data.goals.map(g => [g.id, g.title])
  if (kind === 'skill') return data.skills.map(s => [s.id, s.name])
  if (kind === 'project') return data.projects.map(p => [p.id, p.name])
  return data.reviews.map(r => [r.id, bookTitle(r.source_title)])
}

/** The ties of one record: each can be removed (the tie only, never the record on the other side), and a new one
 *  is made by picking a record. Every tie is made by hand here; nothing is linked automatically. */
export function LinkEditor({ kind, id, links, data, onChanged }: {
  kind: string; id: number; links: GrowthLink[]; data: Snapshot; onChanged: () => Promise<void>
}) {
  const [adding, setAdding] = useState(false)
  const [toKind, setToKind] = useState<Pickable>(kind === 'skill' ? 'goal' : 'skill')
  const [toId, setToId] = useState('')
  const [type, setType] = useState('related')
  const [note, setNote] = useState('')
  const { busy, error, run } = useSave()
  const taken = new Set(links.map(l => `${l.kind}:${l.ref_id}:${l.type}`))
  const choices = options(data, toKind).filter(([oid]) => !(toKind === kind && oid === id))
  const add = (e: FormEvent) => {
    e.preventDefault()
    if (!toId) return
    run(async () => {
      await post('/growth/links', { a_kind: kind, a_id: id, b_kind: toKind, b_id: Number(toId), type, note: note.trim() || null })
      await onChanged(); setToId(''); setNote(''); setAdding(false)
    })
  }
  const remove = (l: GrowthLink) => run(async () => { await post(`/growth/links/${l.id}/delete`); await onChanged() })
  return (
    <div className="g-links">
      <div className="row g-res-head">
        <b>关联</b>
        <button className="btn small ghost" onClick={() => setAdding(a => !a)}>{adding ? '收起' : '添加关联'}</button>
      </div>
      {links.length > 0 ? (
        <ul className="g-link-list">
          {links.map(l => (
            <li key={l.id}>
              <span className="g-tag">{KIND_ZH[l.kind] ?? l.kind} · {TYPE_ZH[l.type] ?? l.type}{l.direction === 'in' && l.type !== 'related' && '（对方指向这里）'}</span>
              <span className="g-list-main">{l.title ?? '（这条记录已经不在了）'}</span>
              {l.note && <span className="muted">{l.note}</span>}
              <button className="btn small ghost" disabled={busy} onClick={() => remove(l)} aria-label={`取消和「${l.title ?? l.kind}」的关联`}>取消关联</button>
            </li>
          ))}
        </ul>
      ) : !adding && <p className="faint">还没有关联。</p>}
      {error && <p className="error" role="alert">{error}</p>}
      {adding && (
        <form className="g-form" onSubmit={add}>
          <label className="field"><span>关联到</span>
            <select className="select" value={toKind} onChange={e => { setToKind(e.target.value as Pickable); setToId('') }}>
              {PICKABLE.map(k => <option key={k} value={k}>{KIND_ZH[k]}</option>)}
            </select>
          </label>
          <label className="field"><span>哪一条</span>
            <select className="select" value={toId} required onChange={e => setToId(e.target.value)}>
              <option value="">{choices.length ? '请选择' : `还没有${KIND_ZH[toKind]}`}</option>
              {choices.map(([oid, title]) => <option key={oid} value={oid} disabled={taken.has(`${toKind}:${oid}:${type}`)}>{title}</option>)}
            </select>
          </label>
          <label className="field"><span>关系</span>
            <select className="select" value={type} onChange={e => setType(e.target.value)}>
              {Object.keys(TYPE_ZH).map(t => <option key={t} value={t}>{TYPE_ZH[t]}</option>)}
            </select>
          </label>
          <label className="field"><span>依据</span>
            <input className="input" value={note} onChange={e => setNote(e.target.value)} placeholder="为什么这两条有关系（选填）" />
          </label>
          <div className="row g-form-actions">
            <button className="btn small primary" type="submit" disabled={busy || !toId}>{busy ? '正在保存……' : '关联'}</button>
            <button className="btn small ghost" type="button" disabled={busy} onClick={() => setAdding(false)}>取消</button>
          </div>
        </form>
      )}
    </div>
  )
}
