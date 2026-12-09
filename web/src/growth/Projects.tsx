import { FormEvent, useState } from 'react'
import { patch, post } from '../api'
import { Link } from 'react-router-dom'
import { EditForm, FieldSpec, History, ProgressBar, useSave } from './bits'
import { GoalStatus, Project, STATUS_ZH, TASK_ZH, Task, TaskStatus, day, daysLeft, today } from './model'
import type { TabProps } from './Roadmap'

const fields: FieldSpec[] = [
  { key: 'name', label: '项目名称', required: true },
  { key: 'status', label: '状态', type: 'select', options: (Object.keys(STATUS_ZH) as GoalStatus[]).map(s => [s, STATUS_ZH[s]]) },
  { key: 'start_on', label: '开始日期', type: 'date' },
  { key: 'due_on', label: '目标完成日期', type: 'date' },
  { key: 'objective', label: '目标和交付物', type: 'area' },
  { key: 'success_metrics', label: '成功指标', type: 'lines', hint: '每行一条，尽量可量化' },
]

/** One task: its state, and the deliverable that makes a finished task count towards progress. */
function TaskRow({ t, p }: { t: Task; p: TabProps }) {
  const [edit, setEdit] = useState(false)
  const { busy, error, run } = useSave()
  // done_on: the device's own date, so a task finished in the evening is not dated tomorrow (the server runs on UTC)
  const set = (status: TaskStatus) => run(async () => {
    await patch(`/growth/tasks/${t.id}`, status === 'done' ? { status, done_on: today() } : { status }); await p.reload()
  })
  const counted = t.status === 'done' && !!t.deliverable?.trim()
  return (
    <li className={`g-task s-${t.status}`}>
      <div className="g-task-main">
        <select className="select g-task-status" aria-label={`「${t.title}」的状态`} value={t.status} disabled={busy} onChange={e => set(e.target.value as TaskStatus)}>
          {(Object.keys(TASK_ZH) as TaskStatus[]).map(s => <option key={s} value={s}>{TASK_ZH[s]}</option>)}
        </select>
        <div className="g-task-text">
          <p>{t.title}</p>
          {t.source_ref?.startsWith('article:') && <p className="faint"><Link to={`/read/${t.source_ref.split(':')[1]}`} state={{ back: true }}>来自一篇文章的行动建议，打开文章</Link></p>}
          {t.deliverable ? <p className="faint">交付物：{t.deliverable}</p>
            : t.status === 'done' && <p className="g-warn">标了完成但没有交付物，不计入进度。</p>}
          {t.evidence && <p className="faint">完成证据：{t.evidence}</p>}
          {t.done_at && <p className="faint">{day(t.done_at)} 完成{counted && '，已计入进度'}</p>}
          {error && <p className="error" role="alert">{error}</p>}
        </div>
        <button className="btn small ghost" onClick={() => setEdit(e => !e)}>{edit ? '收起' : '编辑'}</button>
      </div>
      {edit && (
        <EditForm edit submit="保存" onCancel={() => setEdit(false)} initial={t as unknown as Record<string, unknown>}
          fields={[{ key: 'title', label: '任务', required: true, type: 'area' },
            { key: 'deliverable', label: '交付物', type: 'area', placeholder: '做出来的东西：文档链接、访谈记录、页面地址……' },
            { key: 'evidence', label: '完成证据', type: 'area', placeholder: '怎么知道它做完了' }]}
          onSave={async c => { await patch(`/growth/tasks/${t.id}`, c); await p.reload(); setEdit(false) }} />
      )}
    </li>
  )
}

function AddLine({ label, placeholder, onAdd }: { label: string; placeholder: string; onAdd: (text: string) => Promise<unknown> }) {
  const [text, setText] = useState('')
  const { busy, error, run } = useSave()
  const send = async (e: FormEvent) => {
    e.preventDefault()
    if (!text.trim()) return
    if (await run(() => onAdd(text.trim()))) setText('')
  }
  return (
    <form className="g-add" onSubmit={send}>
      <input className="input" aria-label={label} placeholder={placeholder} value={text} onChange={e => setText(e.target.value)} />
      <button className="btn small" type="submit" disabled={busy || !text.trim()}>{busy ? '保存中……' : label}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  )
}

function ProjectCard({ pr, p }: { pr: Project; p: TabProps }) {
  const [mode, setMode] = useState<'view' | 'edit' | 'result' | 'history'>('view')
  const { busy, error, run } = useSave()
  const left = daysLeft(pr.due_on)
  const g = pr.progress
  const flag = (what: 'archive' | 'delete', on: boolean, done: string) => run(async () => {
    await post(`/growth/project/${pr.id}/${what}`, { on })
    await p.reload(); p.toast(done)
  })
  return (
    <article className={`panel g-project${pr.archived_at ? ' archived' : ''}`}>
      <div className="g-card-head">
        <h2><span className={`g-status s-${pr.status}`}>{STATUS_ZH[pr.status]}</span> {pr.name}</h2>
        <span className="faint g-card-meta">{pr.archived_at ? '已归档' : pr.due_on ? (left! >= 0 ? `还有 ${left} 天 · ${day(pr.due_on)}` : `已过 ${-left!} 天 · ${day(pr.due_on)}`) : '没有设日期'}</span>
      </div>
      <div className="g-progress">
        <ProgressBar ratio={g.ratio} />
        <p className="faint">{g.tasks ? `进度 ${g.done}/${g.tasks}：只算标了完成并且有交付物的任务` + (g.done_without_deliverable ? `；另有 ${g.done_without_deliverable} 个完成但缺交付物` : '')
          : '还没有任务，所以没有进度。'}</p>
      </div>
      {mode === 'edit' ? (
        <EditForm edit fields={fields} initial={pr as unknown as Record<string, unknown>} submit="保存修改" onCancel={() => setMode('view')}
          onSave={async c => { await patch(`/growth/projects/${pr.id}`, c); await p.reload(); setMode('view'); p.toast('已保存') }} />
      ) : (
        <>
          {pr.objective && <p className="g-pre">{pr.objective}</p>}
          {pr.success_metrics.length > 0 && <div><b>成功指标</b><ul>{pr.success_metrics.map(m => <li key={m}>{m}</li>)}</ul></div>}
        </>
      )}
      <h3>任务</h3>
      {pr.tasks.length ? <ul className="g-tasks">{pr.tasks.map(t => <TaskRow key={t.id} t={t} p={p} />)}</ul> : <p className="faint">还没有任务。</p>}
      {!pr.archived_at && <AddLine label="加任务" placeholder="下一步要做的一件具体的事"
        onAdd={async title => { await post(`/growth/projects/${pr.id}/tasks`, { title }); await p.reload() }} />}
      <h3>结果</h3>
      {pr.results.length ? (
        <ul className="g-results">
          {pr.results.map(r => (
            <li key={r.id}><span className="faint">{day(r.recorded_on)}</span><b>{r.metric}</b>
              <span>{r.value ?? ''}{r.value !== null && r.value_text ? ' · ' : ''}{r.value_text ?? ''}</span>{r.note && <span className="muted">{r.note}</span>}</li>
          ))}
        </ul>
      ) : <p className="faint">还没有记录结果。结果是真实数据：访谈次数、转化率、收到的反馈。</p>}
      {mode === 'result' && (
        <EditForm submit="记录结果" onCancel={() => setMode('view')} initial={{ recorded_on: today() }}
          fields={[{ key: 'metric', label: '指标', required: true, placeholder: '例如：付费意愿访谈' },
            { key: 'value', label: '数值', placeholder: '数字；没有就留空' },
            { key: 'value_text', label: '文字结果', placeholder: '例如：5 人里 2 人愿意付费' },
            { key: 'note', label: '说明', type: 'area' }, { key: 'recorded_on', label: '日期', type: 'date' }]}
          onSave={async c => { await post(`/growth/projects/${pr.id}/results`, c); await p.reload(); setMode('view'); p.toast('结果已记录，记录后不能改写') }} />
      )}
      {mode === 'history' && <div className="g-card-body"><History entity="project" id={pr.id} /></div>}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="row g-actions">
        {!pr.archived_at && mode !== 'result' && <button className="btn small" onClick={() => setMode('result')}>记录结果</button>}
        {!pr.archived_at && mode !== 'edit' && <button className="btn small" onClick={() => setMode('edit')}>编辑项目</button>}
        <button className="btn small ghost" onClick={() => setMode(m => m === 'history' ? 'view' : 'history')}>{mode === 'history' ? '收起历史' : '修改历史'}</button>
        <button className="btn small ghost" disabled={busy} onClick={() => flag('archive', !pr.archived_at, pr.archived_at ? '已取消归档' : '已归档')}>{pr.archived_at ? '取消归档' : '归档'}</button>
        <button className="btn small ghost g-danger" disabled={busy}
          onClick={() => { if (window.confirm(`把「${pr.name}」移到回收站？它的任务、结果和关联的笔记都保留，可以恢复。`)) flag('delete', true, '已移到回收站') }}>删除</button>
      </div>
    </article>
  )
}

export function Projects(p: TabProps) {
  const [adding, setAdding] = useState(false)
  const active = p.data.projects.filter(x => x.status === 'active' && !x.archived_at).length
  return (
    <div>
      <div className="row g-toolbar">
        <button className="btn primary" onClick={() => setAdding(a => !a)}>{adding ? '收起' : '新建项目'}</button>
        <label className="g-check"><input type="checkbox" checked={p.archived} onChange={e => p.setArchived(e.target.checked)} />显示已归档</label>
      </div>
      {active > 1 && <p className="banner">现在有 {active} 个进行中的项目。建议同时只做 1 个实战项目。</p>}
      {adding && (
        <div className="panel g-new">
          <EditForm fields={fields} initial={{ status: 'active', start_on: today() }} submit="创建项目" onCancel={() => setAdding(false)}
            onSave={async c => { await post('/growth/projects', c); await p.reload(); setAdding(false); p.toast('项目已创建') }} />
        </div>
      )}
      {p.data.projects.length ? p.data.projects.map(pr => <ProjectCard key={pr.id} pr={pr} p={p} />)
        : <p className="empty">还没有项目。项目把学到的东西放到真实产品上去试：一个目标、几个任务、每个任务一个交付物。</p>}
    </div>
  )
}
