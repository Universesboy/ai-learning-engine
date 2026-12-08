import { useState } from 'react'
import { patch, post } from '../api'
import { useApi } from '../hooks'
import { LevelBar, ProgressBar, useSave } from './bits'
import { FOCUS_ZH, SkillGap, Snapshot, day, daysLeft } from './model'

interface ImportPlan { new: { goals: number; skills: number; projects: number; assessments: number; tasks: number; resources: number }; not_converted: string[] }
interface Next { title: string; reason: string; tab: string; cta: string }

/** The one thing to do next, picked by fixed rules from the records (in this order), with the reason shown. */
export function nextAction(s: Snapshot): Next | null {
  const active = s.projects.filter(p => p.status === 'active' && !p.archived_at)
  for (const p of active) {
    if (p.progress.done_without_deliverable) return {
      title: `给「${p.name}」里已完成的任务补上交付物`, tab: 'projects', cta: '去补交付物',
      reason: `有 ${p.progress.done_without_deliverable} 个任务标了完成但没有交付物，它们不计入进度。`,
    }
  }
  for (const p of active) {
    const t = p.tasks.find(x => x.status === 'doing') ?? p.tasks.find(x => x.status === 'todo')
    if (t) {
      const left = daysLeft(p.due_on)
      return {
        title: t.title, tab: 'projects', cta: t.status === 'doing' ? '继续这个任务' : '开始这个任务',
        reason: `项目「${p.name}」${t.status === 'doing' ? '正在做的任务' : '的下一个任务'}，已完成 ${p.progress.done}/${p.progress.tasks}`
          + (left === null ? '。' : left >= 0 ? `，离目标日期还有 ${left} 天。` : `，已超过目标日期 ${-left} 天。`),
      }
    }
  }
  const unproven = s.skills.find(k => k.focus === 'active' && !k.archived_at && (!k.level || k.evidence_type === 'self'))
  if (unproven) return {
    title: `给「${unproven.name}」做一次有证据的评估`, tab: 'skills', cta: '去评估',
    reason: unproven.level ? '这项活跃能力的等级目前只有自评，没有主动回忆、练习或项目证据。' : '这项活跃能力还没有评估过。',
  }
  if (!s.goals.length) return { title: '写下第一个目标', tab: 'roadmap', cta: '新建目标', reason: '还没有目标，能力和项目没有可对照的方向。' }
  if (!s.reviews.length) return { title: '记下第一篇阅读复盘', tab: 'reviews', cta: '新建阅读复盘', reason: '还没有阅读复盘，读过的内容没有和能力、项目连起来。' }
  return null
}

function ImportOffer({ onDone }: { onDone: (msg: string) => void }) {
  const { data, error, reload } = useApi<ImportPlan>('/growth/import-md')
  const { busy, error: saveErr, run } = useSave()
  const [open, setOpen] = useState(false)
  if (error) return <div className="empty"><p className="error">读取旧文档失败：{error}</p><button className="btn small mt-3" onClick={reload}>重试</button></div>
  if (!data) return null
  const n = data.new
  if (!(n.goals + n.skills + n.projects + n.resources)) return null
  const apply = () => run(async () => {
    const r = await post<{ created: ImportPlan['new'] }>('/growth/import-md')
    await reload()
    onDone(`已导入 ${r.created.goals} 个目标、${r.created.skills} 项能力、${r.created.projects} 个项目、${r.created.resources} 条学习资源`)
  })
  return (
    <div className="banner g-import">
      <p><b>旧文档里有还没导入的内容：</b>{n.goals} 个目标、{n.skills} 项能力（{n.assessments} 条自评）、{n.projects} 个项目（{n.tasks} 个任务）、{n.resources} 条学习资源。
        导入只新建记录，原文档不改，重复导入不会重复。{open && <span className="faint"> 不转换的部分：{data.not_converted.join('、')}，继续在「原始文档」里看。</span>}</p>
      {saveErr && <p className="error" role="alert">{saveErr}</p>}
      <button className="btn ghost small" onClick={() => setOpen(o => !o)}>{open ? '收起' : '细节'}</button>
      <button className="btn primary small" disabled={busy} onClick={apply}>{busy ? '正在导入……' : '导入'}</button>
    </div>
  )
}

/** 能力缺口: per skill in focus, what the records lack and what to study next. Counted from the records by fixed
 *  rules, so it says "没有记录" where nothing was written down; it never guesses a level. */
function Gaps({ gaps, tiers, go, onChanged }: { gaps: SkillGap[]; tiers: Snapshot['tiers']; go: (tab: string) => void; onChanged: (msg: string) => void }) {
  const { busy, error, run } = useSave()
  const start = (g: SkillGap) => run(async () => { await patch(`/growth/resources/${g.next_resource!.id}`, { status: 'doing' }); onChanged('已标为在学') })
  return (
    <section className="panel g-gaps">
      <div className="panel-head"><h2>能力缺口和下一步学什么</h2><span className="faint">按记录用固定规则算的，不是 AI 的判断</span></div>
      <ul className="g-list">
        {gaps.map(g => {
          const r = g.next_resource
          const url = r?.links[0]?.url
          return (
            <li key={g.skill_id}>
              <span className="g-tag">{FOCUS_ZH[g.focus]}</span>
              <span className="g-list-main">{g.name}</span>
              {g.gaps.length ? <span className="muted">记录里还缺：{g.gaps.map(x => x.text).join('；')}。</span>
                : <span className="faint">按现有规则没有发现缺口：有带证据的评估、必读已读完、有关联的阅读和项目。</span>}
              {r ? (
                <span className="g-gap-next">
                  <span>{r.status === 'doing' ? '正在学' : '下一步学'}：<b>{r.title}</b><span className="faint">（{tiers[r.tier]}{r.author ? ` · ${r.author}` : ''}{r.format ? ` · ${r.format}` : ''}）</span></span>
                  <span className="row g-actions">
                    {url && /^https?:/i.test(url) && <a className="btn small ghost" href={url} target="_blank" rel="noopener noreferrer">打开链接</a>}
                    {r.status === 'todo' && <button className="btn small" disabled={busy} onClick={() => start(g)}>标为在学</button>}
                    <button className="btn small ghost" onClick={() => go('skills')}>去能力页</button>
                  </span>
                </span>
              ) : <span className="faint">{g.resources.total ? `列出的 ${g.resources.total} 条资源都学完了。` : '这项能力还没有列学习资源，可以在能力页添加。'}</span>}
            </li>
          )
        })}
      </ul>
      {error && <p className="error" role="alert">{error}</p>}
    </section>
  )
}

export function Overview({ data, go, onImported }: { data: Snapshot; go: (tab: string) => void; onImported: (msg: string) => void }) {
  const next = nextAction(data)
  // 显示已归档 may be on from another tab: the overview is about current work only
  const goals = data.goals.filter(g => g.status !== 'done' && !g.parent_id && !g.archived_at)
  const focus = data.skills.filter(k => (k.focus === 'active' || k.focus === 'next') && !k.archived_at).sort((a, b) => Number(a.focus === 'next') - Number(b.focus === 'next'))
  const projects = data.projects.filter(p => p.status === 'active' && !p.archived_at)
  const empty = !data.goals.length && !data.skills.length && !data.projects.length && !data.reviews.length
  return (
    <div className="g-overview">
      <ImportOffer onDone={onImported} />
      {empty && (
        <div className="empty growth-empty">
          <p><b>这里还没有记录。</b>从一个目标开始：写下未来 30–90 天最想做成的一件事，再加上它需要的能力和一个实战项目。这里只显示你记下的内容，不会有示例数据。</p>
          <div className="row"><button className="btn primary" onClick={() => go('roadmap')}>新建目标</button></div>
        </div>
      )}
      {next && (
        <section className="g-next">
          <p className="g-next-label">现在最该做的一件事</p>
          <h2>{next.title}</h2>
          <p className="g-next-reason">为什么是它：{next.reason}</p>
          <button className="btn" onClick={() => go(next.tab)}>{next.cta}</button>
        </section>
      )}
      {data.gaps.length > 0 && <Gaps gaps={data.gaps} tiers={data.tiers} go={go} onChanged={onImported} />}
      {!empty && (
        <div className="g-cols">
          <section className="panel">
            <div className="panel-head"><h2>目标</h2><button className="btn ghost small" onClick={() => go('roadmap')}>全部目标</button></div>
            {goals.length ? (
              <ul className="g-list">
                {goals.slice(0, 4).map(g => {
                  const left = daysLeft(g.due_on)
                  return (
                    <li key={g.id}>
                      <span className="g-tag">{data.horizons[g.horizon].split('（')[0]}</span>
                      <span className="g-list-main">{g.title}</span>
                      <span className="faint">{g.due_on ? (left! >= 0 ? `还有 ${left} 天（${day(g.due_on)}）` : `已过 ${-left!} 天`) : '没有设日期'}</span>
                    </li>
                  )
                })}
              </ul>
            ) : <p className="faint">没有进行中的目标。</p>}
          </section>
          <section className="panel">
            <div className="panel-head"><h2>当前重点能力</h2><button className="btn ghost small" onClick={() => go('skills')}>全部能力</button></div>
            {focus.length ? (
              <ul className="g-list">
                {focus.map(k => (
                  <li key={k.id}>
                    <span className="g-tag">{FOCUS_ZH[k.focus!]}</span>
                    <span className="g-list-main">{k.name}</span>
                    <span className="g-level-row"><LevelBar level={k.level} names={data.levels} />
                      <span className="faint">{k.level ? `${k.level_name} · ${data.evidence[k.evidence_type!] ?? k.evidence_type}` : '未评估'}</span></span>
                  </li>
                ))}
              </ul>
            ) : <p className="faint">还没有标为「活跃」或「下一个」的能力。同时最多 2 个活跃领域。</p>}
          </section>
          <section className="panel">
            <div className="panel-head"><h2>进行中的项目</h2><button className="btn ghost small" onClick={() => go('projects')}>全部项目</button></div>
            {projects.length ? (
              <ul className="g-list">
                {projects.map(p => (
                  <li key={p.id}>
                    <span className="g-list-main">{p.name}</span>
                    <span className="faint">{p.progress.tasks
                      ? `完成 ${p.progress.done}/${p.progress.tasks} 个任务（有交付物才算）` : '还没有任务，所以没有进度'}
                      {p.due_on && ` · 目标日期 ${day(p.due_on)}`}</span>
                    <ProgressBar ratio={p.progress.ratio} />
                  </li>
                ))}
              </ul>
            ) : <p className="faint">没有进行中的项目。</p>}
          </section>
          <section className="panel">
            <div className="panel-head"><h2>最近的阅读复盘</h2><button className="btn ghost small" onClick={() => go('reviews')}>全部复盘</button></div>
            {data.reviews.length ? (
              <ul className="g-list">
                {data.reviews.slice(0, 4).map(r => (
                  <li key={r.id}>
                    <span className="g-list-main">{r.source_title}</span>
                    <span className="faint">{[r.domain, r.read_on && day(r.read_on), `${r.notes} 条我的笔记`].filter(Boolean).join(' · ')}</span>
                  </li>
                ))}
              </ul>
            ) : <p className="faint">还没有阅读复盘。读完一篇文章或一章书后，在「阅读复盘」里记下自己的笔记和思考。</p>}
          </section>
        </div>
      )}
    </div>
  )
}
