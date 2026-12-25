import { Snapshot, daysLeft } from './model'

export interface Next { title: string; reason: string; tab: string; cta: string }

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
