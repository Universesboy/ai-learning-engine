import { FormEvent, useState } from 'react'
import { patch, post } from '../api'
import { useApi } from '../hooks'
import { EditForm, FieldSpec, History, LevelBar, useSave } from './bits'
import { Markdown } from '../components/Markdown'
import { LinkEditor } from './Links'
import { FOCUS_ORDER, FOCUS_ZH, Focus, Resource, Skill, SkillDetail, Snapshot, TASK_ZH, TIERS, TaskStatus, day, today } from './model'
import type { TabProps } from './Roadmap'
import '../reader.css'
import { AiPanel } from '../reader/AiPanel'

const FOCUS_OPTIONS: [string, string][] = [['', '不设'], ...(Object.keys(FOCUS_ZH) as Focus[]).map(f => [f, FOCUS_ZH[f]] as [string, string])]

const fields = (skills: Skill[], self?: number): FieldSpec[] => [
  { key: 'name', label: '能力名称', required: true },
  { key: 'focus', label: '关注度', type: 'select', options: FOCUS_OPTIONS, hint: '同时最多 2 个活跃领域' },
  { key: 'parent_id', label: '属于哪项能力', type: 'select',
    options: [['', '顶层能力'], ...skills.filter(s => !s.parent_id && s.id !== self).map(s => [String(s.id), s.name] as [string, string])] },
  { key: 'definition', label: '定义', type: 'area', placeholder: '这项能力具体指什么' },
  { key: 'knowledge', label: '知识点', type: 'lines', hint: '每行一个' },
]

/** One new assessment. Levels above 能判断例子 need evidence beyond a self-assessment, and 用过一次 or higher
 *  must point at a real task or result; the server checks the same rules and its refusal is shown as is. */
function AssessForm({ skill, data, onDone, onCancel }: { skill: Skill; data: Snapshot; onDone: () => Promise<void>; onCancel: () => void }) {
  const [level, setLevel] = useState(skill.level ?? 1)
  const [etype, setEtype] = useState('self')
  const [record, setRecord] = useState('')
  const [note, setNote] = useState('')
  const [on, setOn] = useState(today())
  const { busy, error, run } = useSave()
  const records = data.projects.flatMap(p => [
    ...p.tasks.filter(t => t.status === 'done').map(t => [`task:${t.id}`, `${p.name} · 任务：${t.title}`] as [string, string]),
    ...p.results.map(r => [`result:${r.id}`, `${p.name} · 结果：${r.metric} ${r.value ?? r.value_text ?? ''}`] as [string, string]),
  ])
  const allowed = Object.keys(data.evidence).filter(e => (level < 4 || e !== 'self') && (level < 5 || ['project', 'exercise', 'feedback'].includes(e)))
  const type = allowed.includes(etype) ? etype : allowed[0]
  const practice = ['project', 'exercise', 'feedback'].includes(type)  // of the type shown, not the one last picked
  const send = (e: FormEvent) => {
    e.preventDefault()
    const [kind, id] = record ? record.split(':') : [null, null]
    run(async () => {
      await post(`/growth/skills/${skill.id}/assess`, {
        level, evidence_type: type, note: note.trim() || null, assessed_on: on || null,
        evidence_kind: practice && kind ? kind : null, evidence_id: practice && id ? Number(id) : null,
      })
      await onDone()
    })
  }
  return (
    <form className="g-form" onSubmit={send}>
      <label className="field"><span>等级</span>
        <select className="select" value={level} onChange={e => setLevel(Number(e.target.value))}>
          {data.levels.map((n, i) => <option key={n} value={i + 1}>{i + 1}. {n}（{data.levels_zh[i]}）</option>)}
        </select>
      </label>
      <label className="field"><span>证据类型</span>
        <select className="select" value={type} onChange={e => setEtype(e.target.value)}>
          {allowed.map(e => <option key={e} value={e}>{data.evidence[e]}</option>)}
        </select>
        {level >= 5 ? <span className="faint">这个等级要有实践证据，并指向一条真实记录。</span>
          : level >= 4 && <span className="faint">这个等级不能只靠自评。</span>}
      </label>
      {practice && (
        <label className="field"><span>证据记录{level >= 5 && <b className="g-req" aria-hidden="true"> *</b>}</span>
          <select className="select" value={record} required={level >= 5} onChange={e => setRecord(e.target.value)}>
            <option value="">{records.length ? '选择一条已完成的任务或项目结果' : '还没有已完成的任务或项目结果'}</option>
            {records.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
          </select>
        </label>
      )}
      <label className="field"><span>说明</span>
        <textarea className="textarea" value={note} onChange={e => setNote(e.target.value)} placeholder="依据是什么：测了什么、做了什么、谁给的反馈" />
      </label>
      <label className="field"><span>评估日期</span><input className="input" type="date" value={on} onChange={e => setOn(e.target.value)} /></label>
      {error && <p className="error g-form-err" role="alert">{error}</p>}
      <div className="row g-form-actions">
        <button className="btn primary" type="submit" disabled={busy}>{busy ? '正在保存……' : '记录评估'}</button>
        <button className="btn ghost" type="button" disabled={busy} onClick={onCancel}>取消</button>
      </div>
      <p className="faint">评估只会新增，不会改写以前的记录。</p>
    </form>
  )
}

const resourceFields = (data: Snapshot): FieldSpec[] => [
  { key: 'title', label: '标题', required: true, placeholder: '书名、文章名，或一个要做的练习' },
  { key: 'tier', label: '分类', type: 'select', options: TIERS.map(t => [t, data.tiers[t]] as [string, string]) },
  { key: 'author', label: '作者' },
  { key: 'format', label: '形式', placeholder: '书、文章、工具……' },
  { key: 'url', label: '链接', placeholder: 'https://' },
  { key: 'body', label: '说明', type: 'area', placeholder: '为什么值得学，学完要做什么' },
]

/** One learning resource: its progress is the learner's own (a select), its description is shown as written. */
function ResourceRow({ r, p }: { r: Resource; p: TabProps }) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const { busy, error, run } = useSave()
  const set = (status: string) => run(async () => { await patch(`/growth/resources/${r.id}`, { status }); await p.reload() })
  const extra = r.links.filter(l => !r.body?.includes(l.url))  // links already written into the description are not repeated
  const flag = (what: 'archive' | 'delete', on: boolean, done: string) => run(async () => {
    await post(`/growth/resource/${r.id}/${what}`, { on }); await p.reload(); p.toast(done)
  })
  return (
    <li className={`g-res s-${r.status}${r.archived_at ? ' archived' : ''}`}>
      <div className="g-res-main">
        <select className="select g-task-status" aria-label={`「${r.title}」的进度`} value={r.status} disabled={busy || !!r.archived_at} onChange={e => set(e.target.value)}>
          {(Object.keys(TASK_ZH) as TaskStatus[]).map(k => <option key={k} value={k}>{TASK_ZH[k]}</option>)}
        </select>
        <button className="g-res-title" aria-expanded={open} onClick={() => setOpen(o => !o)}>
          <span>{r.title}</span>
          {(r.author || r.format) && <span className="faint">{[r.author, r.format].filter(Boolean).join(' · ')}</span>}
        </button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {open && !editing && (
        <div className="g-res-body">
          {r.body && <Markdown text={r.body} />}
          {extra.length > 0 && <p className="g-res-links">{extra.map(l => <a key={l.url} href={l.url} target="_blank" rel="noreferrer noopener">{l.title}</a>)}</p>}
          <div className="row g-actions">
            {!r.archived_at && <button className="btn small" onClick={() => setEditing(true)}>编辑</button>}
            <button className="btn small ghost" disabled={busy} onClick={() => flag('archive', !r.archived_at, r.archived_at ? '已取消归档' : '已归档')}>{r.archived_at ? '取消归档' : '归档'}</button>
            <button className="btn small ghost g-danger" disabled={busy}
              onClick={() => { if (window.confirm(`把「${r.title}」移到回收站？可以恢复。`)) flag('delete', true, '已移到回收站') }}>删除</button>
          </div>
        </div>
      )}
      {editing && (
        <EditForm edit fields={resourceFields(p.data).filter(f => f.key !== 'url')} initial={{ ...r }} submit="保存修改" onCancel={() => setEditing(false)}
          onSave={async c => { await patch(`/growth/resources/${r.id}`, c); await p.reload(); setEditing(false); p.toast('已保存') }} />
      )}
    </li>
  )
}

/** The resources filed under one skill (or under none), grouped the way the old lists were: 必读 first. */
function Resources({ skillId, p }: { skillId: number | null; p: TabProps }) {
  const [adding, setAdding] = useState(false)
  const mine = p.data.resources.filter(r => r.skill_id === skillId)
  const done = mine.filter(r => r.status === 'done').length
  return (
    <div>
      <div className="row g-res-head">
        <b>学习资源</b>
        {mine.length > 0 && <span className="faint">{done} / {mine.length} 已完成</span>}
        <button className="btn small ghost" onClick={() => setAdding(a => !a)}>{adding ? '收起' : '添加'}</button>
      </div>
      {adding && (
        <EditForm fields={resourceFields(p.data)} initial={{ tier: 'essential' }} submit="添加资源" onCancel={() => setAdding(false)}
          onSave={async c => {
            const { url, ...rest } = c as Record<string, unknown>
            await post('/growth/resources', { ...rest, skill_id: skillId, links: url ? [{ title: '', url }] : [] })
            await p.reload(); setAdding(false); p.toast('资源已添加')
          }} />
      )}
      {!mine.length && !adding && <p className="faint">还没有资源。</p>}
      {TIERS.map(t => {
        const group = mine.filter(r => r.tier === t)
        if (!group.length) return null
        return <div key={t}><p className="g-tag g-res-tier">{p.data.tiers[t]}</p><ul className="g-resources">{group.map(r => <ResourceRow key={r.id} r={r} p={p} />)}</ul></div>
      })}
    </div>
  )
}

function Detail({ id, data }: { id: number; data: Snapshot }) {
  const { data: s, error, reload: again } = useApi<SkillDetail>(`/growth/skills/${id}`)
  const reload = async () => { await again() }
  if (error) return <p className="error">{error} <button className="btn small ghost" onClick={reload}>重试</button></p>
  if (!s) return <p className="faint">正在读取评估记录……</p>
  return (
    <>
      {s.definition && <p>{s.definition}</p>}
      {s.knowledge.length > 0 && <div><b>知识点</b><ul>{s.knowledge.map(k => <li key={k}>{k}</li>)}</ul></div>}
      <div><b>评估记录</b>
        {s.assessments.length ? (
          <ol className="g-history">
            {s.assessments.map(a => (
              <li key={a.id}>
                <span className="faint">{day(a.assessed_on)}</span>
                <span><LevelBar level={a.level} names={data.levels} /> {a.name}（{a.zh}）· {a.evidence_label}{a.source === 'import' && ' · 从旧文档导入'}
                  {a.note && <span className="muted">：{a.note}</span>}</span>
              </li>
            ))}
          </ol>
        ) : <p className="faint">还没有评估。没有评估就没有等级，不会显示成最低级。</p>}
      </div>
      <LinkEditor kind="skill" id={s.id} links={s.links} data={data} onChanged={reload} />
    </>
  )
}

function SkillCard({ s, p }: { s: Skill; p: TabProps }) {
  const subs = p.data.skills.filter(x => x.parent_id === s.id)  // any depth: each card shows its own children
  const [open, setOpen] = useState(false)
  const [mode, setMode] = useState<'view' | 'edit' | 'assess' | 'history'>('view')
  const [seen, setSeen] = useState(0)  // re-reads the detail after a new assessment
  const { busy, error, run } = useSave()
  const flag = (what: 'archive' | 'delete', on: boolean, done: string) => run(async () => {
    await post(`/growth/skill/${s.id}/${what}`, { on })
    await p.reload(); p.toast(done)
  })
  return (
    <article className={`panel g-card${s.archived_at ? ' archived' : ''}`}>
      <div className="g-card-head">
        <button className="g-card-title" aria-expanded={open} onClick={() => setOpen(o => !o)}><span>{s.name}</span></button>
        <span className="g-level-row">
          <LevelBar level={s.level} names={p.data.levels} />
          <span className="faint">{s.level ? `${s.level_name} · ${p.data.evidence[s.evidence_type!] ?? s.evidence_type} · ${day(s.assessed_on)}` : '未评估'}</span>
        </span>
      </div>
      {open && mode === 'view' && (
        <div className="g-card-body">
          <Detail key={seen} id={s.id} data={p.data} />
          <Resources skillId={s.id} p={p} />
          {!s.archived_at && <div className="ann-host arch-wrapup g-ai-host">
            <AiPanel docPath={`skill:${s.id}`} selection={null} inline assess onClearSelection={() => {}} onClose={() => {}}
              onChanged={async () => { await p.reload(); setSeen(n => n + 1) }} />
          </div>}
          {error && <p className="error" role="alert">{error}</p>}
          <div className="row g-actions">
            {!s.archived_at && <button className="btn small primary" onClick={() => setMode('assess')}>记录评估</button>}
            {!s.archived_at && <button className="btn small" onClick={() => setMode('edit')}>编辑</button>}
            <button className="btn small ghost" onClick={() => setMode('history')}>修改历史</button>
            <button className="btn small ghost" disabled={busy} onClick={() => flag('archive', !s.archived_at, s.archived_at ? '已取消归档' : '已归档')}>{s.archived_at ? '取消归档' : '归档'}</button>
            <button className="btn small ghost g-danger" disabled={busy}
              onClick={() => { if (window.confirm(`把「${s.name}」移到回收站？它的评估记录和关联都保留，可以恢复。`)) flag('delete', true, '已移到回收站') }}>删除</button>
          </div>
        </div>
      )}
      {mode === 'assess' && (
        <AssessForm skill={s} data={p.data} onCancel={() => setMode('view')}
          onDone={async () => { await p.reload(); setSeen(n => n + 1); setMode('view'); setOpen(true); p.toast('评估已记录') }} />
      )}
      {mode === 'edit' && (
        <EditForm edit fields={fields(p.data.skills, s.id)} initial={{ ...s, focus: s.focus ?? '', parent_id: s.parent_id ?? '' }} submit="保存修改" onCancel={() => setMode('view')}
          onSave={async c => {
            if ('parent_id' in c) c.parent_id = c.parent_id === null ? null : Number(c.parent_id)
            await patch(`/growth/skills/${s.id}`, c); await p.reload(); setSeen(n => n + 1); setMode('view'); p.toast('已保存')
          }} />
      )}
      {mode === 'history' && <div className="g-card-body"><History entity="skill" id={s.id} /><button className="btn small ghost" onClick={() => setMode('view')}>收起</button></div>}
      {subs.length > 0 && <div className="g-children">{subs.map(c => <SkillCard key={c.id} s={c} p={p} />)}</div>}
    </article>
  )
}

export function Skills(p: TabProps) {
  const [adding, setAdding] = useState(false)
  const { skills, levels, levels_zh } = p.data
  const top = skills.filter(s => !s.parent_id || !skills.some(x => x.id === s.parent_id))
  const active = skills.filter(s => s.focus === 'active' && !s.archived_at).length
  return (
    <div>
      <div className="row g-toolbar">
        <button className="btn primary" onClick={() => setAdding(a => !a)}>{adding ? '收起' : '新建能力'}</button>
        <label className="g-check"><input type="checkbox" checked={p.archived} onChange={e => p.setArchived(e.target.checked)} />显示已归档</label>
      </div>
      {active > 2 && <p className="banner">现在有 {active} 项活跃能力。并行太多会让每项都停在入门，建议只留 2 项。</p>}
      {adding && (
        <div className="panel g-new">
          <EditForm fields={fields(skills)} initial={{ focus: 'candidate', parent_id: '' }} submit="创建能力" onCancel={() => setAdding(false)}
            onSave={async c => {
              c.parent_id = c.parent_id ? Number(c.parent_id) : null
              await post('/growth/skills', c); await p.reload(); setAdding(false); p.toast('能力已创建，还没有等级，评估后才有')
            }} />
        </div>
      )}
      <details className="g-legend">
        <summary>7 个掌握度等级是什么意思</summary>
        <ol>{levels.map((n, i) => <li key={n}><LevelBar level={i + 1} names={levels} /> <b>{n}</b>：{levels_zh[i]}</li>)}</ol>
        <p className="faint">读过不等于会。等级只在有证据时上升：能讲清及以上不接受纯自评，用过一次及以上要指向真实的任务或结果。</p>
      </details>
      {!skills.length && <p className="empty">还没有能力。新建一项，或在「总览」里从旧文档导入。</p>}
      {FOCUS_ORDER.map(f => {
        const group = top.filter(s => (s.focus ?? null) === f)
        if (!group.length) return null
        return (
          <section key={f ?? 'none'} className="g-section">
            <h2>{f ? FOCUS_ZH[f] : '没有设关注度'}</h2>
            {group.map(s => <SkillCard key={s.id} s={s} p={p} />)}
          </section>
        )
      })}
      {p.data.resources.some(r => r.skill_id === null) && (
        <section className="g-section">
          <h2>没有归到能力下的资源</h2>
          <div className="panel g-card"><Resources skillId={null} p={p} /></div>
        </section>
      )}
    </div>
  )
}
