import { useState } from 'react'
import { patch, post } from '../api'
import { EditForm, FieldSpec, History, useSave } from './bits'
import { Goal, GoalStatus, HORIZONS, STATUS_ZH, Snapshot, day, daysLeft } from './model'

export interface TabProps { data: Snapshot; reload: () => Promise<void>; toast: (t: string) => void; archived: boolean; setArchived: (on: boolean) => void }

const STATUS_OPTIONS = (Object.keys(STATUS_ZH) as GoalStatus[]).map(s => [s, STATUS_ZH[s]] as [string, string])

const fields = (horizons: Snapshot['horizons'], child: boolean): FieldSpec[] => [
  { key: 'title', label: '目标', required: true, placeholder: '一句话，能判断做没做到' },
  ...(child ? [] : [{ key: 'horizon', label: '期限', type: 'select', options: HORIZONS.map(h => [h, horizons[h]] as [string, string]) } as FieldSpec]),
  { key: 'status', label: '状态', type: 'select', options: STATUS_OPTIONS },
  { key: 'priority', label: '优先级', type: 'number', hint: '数字越大越靠前，默认 0' },
  { key: 'start_on', label: '开始日期', type: 'date' },
  { key: 'due_on', label: '目标完成日期', type: 'date' },
  { key: 'why', label: '为什么重要', type: 'area' },
  { key: 'done_criteria', label: '完成标准', type: 'area', hint: '怎样算完成，每行一条' },
  { key: 'description', label: '补充说明', type: 'area' },
]

function GoalCard({ g, subs, p }: { g: Goal; subs: Goal[]; p: TabProps }) {
  const [mode, setMode] = useState<'view' | 'edit' | 'child' | 'history'>('view')
  const [open, setOpen] = useState(false)
  const { busy, error, run } = useSave()
  const left = daysLeft(g.due_on)
  const flag = (what: 'archive' | 'delete', on: boolean, done: string) => run(async () => {
    await post(`/growth/goal/${g.id}/${what}`, { on })
    await p.reload(); p.toast(done)
  })
  const remove = () => {
    if (window.confirm(`把「${g.title}」移到回收站？它的子目标、关联和历史都保留，可以恢复。`)) flag('delete', true, '已移到回收站')
  }
  return (
    <article className={`panel g-card${g.archived_at ? ' archived' : ''}`}>
      <div className="g-card-head">
        <button className="g-card-title" aria-expanded={open} onClick={() => setOpen(o => !o)}>
          <span className={`g-status s-${g.status}`}>{STATUS_ZH[g.status]}</span>
          <span>{g.title}</span>
        </button>
        <span className="faint g-card-meta">
          {g.archived_at ? '已归档' : g.due_on ? (g.status === 'done' ? day(g.due_on) : left! >= 0 ? `还有 ${left} 天 · ${day(g.due_on)}` : `已过 ${-left!} 天 · ${day(g.due_on)}`) : '没有设日期'}
          {g.priority !== 0 && ` · 优先级 ${g.priority}`}
        </span>
      </div>
      {open && mode === 'view' && (
        <div className="g-card-body">
          {g.why && <p><b>为什么重要：</b>{g.why}</p>}
          {g.done_criteria && <div><b>完成标准：</b><ul>{g.done_criteria.split('\n').filter(Boolean).map((c, i) => <li key={i}>{c}</li>)}</ul></div>}
          {g.description && !g.description.startsWith(g.title) && <p className="muted">{g.description}</p>}
          {g.links.length > 0 && <p className="faint">关联：{g.links.map(l => l.title ?? `${l.kind} ${l.ref_id}`).join('、')}</p>}
          {error && <p className="error" role="alert">{error}</p>}
          <div className="row g-actions">
            {!g.archived_at && <button className="btn small" onClick={() => setMode('edit')}>编辑</button>}
            {!g.archived_at && !g.parent_id && <button className="btn small" onClick={() => setMode('child')}>加子目标</button>}
            <button className="btn small ghost" onClick={() => setMode('history')}>修改历史</button>
            <button className="btn small ghost" disabled={busy} onClick={() => flag('archive', !g.archived_at, g.archived_at ? '已取消归档' : '已归档')}>{g.archived_at ? '取消归档' : '归档'}</button>
            <button className="btn small ghost g-danger" disabled={busy} onClick={remove}>删除</button>
          </div>
        </div>
      )}
      {mode === 'edit' && (
        <EditForm edit fields={fields(p.data.horizons, !!g.parent_id)} initial={g as unknown as Record<string, unknown>} submit="保存修改" onCancel={() => setMode('view')}
          onSave={async c => { await patch(`/growth/goals/${g.id}`, c); await p.reload(); setMode('view'); p.toast('已保存，修改已记入历史') }} />
      )}
      {mode === 'child' && (
        <EditForm fields={fields(p.data.horizons, true)} initial={{ status: 'planned', priority: 0 }} submit="添加子目标" onCancel={() => setMode('view')}
          onSave={async c => { await post('/growth/goals', { ...c, horizon: g.horizon, parent_id: g.id }); await p.reload(); setMode('view'); setOpen(true) }} />
      )}
      {mode === 'history' && <div className="g-card-body"><History entity="goal" id={g.id} /><button className="btn small ghost" onClick={() => setMode('view')}>收起</button></div>}
      {subs.length > 0 && <div className="g-children">{subs.map(c => <GoalCard key={c.id} g={c} subs={[]} p={p} />)}</div>}
    </article>
  )
}

export function Roadmap(p: TabProps) {
  const [adding, setAdding] = useState(false)
  const { goals, horizons } = p.data
  const kids = (id: number) => goals.filter(g => g.parent_id === id)
  return (
    <div>
      <div className="row g-toolbar">
        <button className="btn primary" onClick={() => setAdding(a => !a)}>{adding ? '收起' : '新建目标'}</button>
        <label className="g-check"><input type="checkbox" checked={p.archived} onChange={e => p.setArchived(e.target.checked)} />显示已归档</label>
      </div>
      {adding && (
        <div className="panel g-new">
          <EditForm fields={fields(horizons, false)} initial={{ horizon: 'short', status: 'active', priority: 0 }} submit="创建目标" onCancel={() => setAdding(false)}
            onSave={async c => { await post('/growth/goals', c); await p.reload(); setAdding(false); p.toast('目标已创建') }} />
        </div>
      )}
      {HORIZONS.map(h => {
        const top = goals.filter(g => g.horizon === h && (!g.parent_id || !goals.some(x => x.id === g.parent_id)))
        return (
          <section key={h} className="g-section">
            <h2>{horizons[h]}</h2>
            {top.length ? top.map(g => <GoalCard key={g.id} g={g} subs={kids(g.id)} p={p} />)
              : <p className="empty">这个期限还没有目标。</p>}
          </section>
        )
      })}
    </div>
  )
}
