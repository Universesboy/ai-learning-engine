/** 个人成长 as data: the shapes /api/growth/data returns and the words the pages use for them. */

export type Horizon = 'short' | 'mid' | 'long'
export type GoalStatus = 'planned' | 'active' | 'paused' | 'done'
export type Focus = 'active' | 'next' | 'candidate' | 'paused'
export type TaskStatus = 'todo' | 'doing' | 'done'

export interface GrowthLink { id: number; type: string; direction: 'in' | 'out'; kind: string; ref_id: number; title: string | null; note: string | null }

export interface Goal {
  id: number; parent_id: number | null; horizon: Horizon; title: string; description: string | null; why: string | null
  done_criteria: string | null; status: GoalStatus; priority: number; start_on: string | null; due_on: string | null
  archived_at: string | null; updated_at: string; links: GrowthLink[]
}

export interface Skill {
  id: number; parent_id: number | null; name: string; definition: string | null; knowledge: string[]; focus: Focus | null
  sort: number; archived_at: string | null
  /** the latest assessment; absent until the skill has been assessed once */
  level: number | null; level_name?: string; evidence_type: string | null; assessed_on: string | null; level_source: string | null
}

export interface Assessment {
  id: number; level: number; name: string; zh: string; evidence_type: string; evidence_label: string
  evidence_kind: string | null; evidence_id: number | null; note: string | null; source: string; assessed_on: string
}
export interface SkillDetail extends Omit<Skill, 'level'> { assessments: Assessment[]; level: Assessment | null; links: GrowthLink[] }

export interface Task {
  id: number; project_id: number; title: string; status: TaskStatus; deliverable: string | null; evidence: string | null
  sort: number; done_at: string | null; source_ref?: string | null
}
export interface Result { id: number; metric: string; value: number | null; value_text: string | null; note: string | null; recorded_on: string }
export interface Progress { tasks: number; done: number; done_without_deliverable: number; ratio: number | null }
export interface Project {
  id: number; name: string; objective: string | null; success_metrics: string[]; status: GoalStatus
  start_on: string | null; due_on: string | null; archived_at: string | null
  tasks: Task[]; results: Result[]; progress: Progress; links: GrowthLink[]
}

export interface ReviewRow {
  id: number; book_id: number | null; source_title: string; read_on: string | null; domain: string | null; topic: string | null
  status: 'reading' | 'done'; author: string | null; external_url: string | null; source_type: string | null
  notes: number; highlights: number; created_at: string
}
export interface MyNote { id: number; kind: string; title: string | null; body: string; version: number; created_at: string; updated_at: string }
export interface ReviewDetail extends Omit<ReviewRow, 'notes' | 'highlights'> {
  source: { id: number; title: string; author: string | null; external_url: string | null; source_type: string | null; format: string | null } | null
  my_notes: MyNote[]; my_reflections: MyNote[]
  highlights: { id: number; kind: string; quote: string | null; page: number | null; created_at: string }[]
  ai: { id: number; task: string; status: string; created_at: string; saved_at: string | null }[]
  links: GrowthLink[]
}

export type Tier = 'essential' | 'deep' | 'practical' | 'case' | 'reference'
/** A book, article, tool or exercise worth doing for a skill. `body` is kept as it was written in the old list. */
export interface Resource {
  id: number; skill_id: number | null; title: string; author: string | null; format: string | null; tier: Tier
  body: string | null; links: { title: string; url: string }[]; status: TaskStatus; book_id: number | null
  book_title: string | null; sort: number; archived_at: string | null
}

/** What the records do not show yet for a skill in focus, and the next resource to study (fixed rules, no AI). */
export interface SkillGap {
  skill_id: number; name: string; focus: Focus; level: number | null; gaps: { code: string; text: string }[]
  resources: { total: number; done: number }; readings: number; projects: number
  next_resource: Pick<Resource, 'id' | 'title' | 'author' | 'format' | 'tier' | 'status' | 'links'> | null
}

export interface Snapshot {
  goals: Goal[]; skills: Skill[]; projects: Project[]; reviews: ReviewRow[]; resources: Resource[]; gaps: SkillGap[]; tiers: Record<Tier, string>
  levels: string[]; levels_zh: string[]; evidence: Record<string, string>; horizons: Record<Horizon, string>
}

export interface Change { action: string; field: string | null; old: string | null; new: string | null; created_at: string }

export const HORIZONS: Horizon[] = ['short', 'mid', 'long']
export const STATUS_ZH: Record<GoalStatus, string> = { planned: '计划中', active: '进行中', paused: '暂停', done: '已完成' }
export const FOCUS_ZH: Record<Focus, string> = { active: '活跃', next: '下一个', candidate: '候选', paused: '暂缓' }
export const FOCUS_ORDER: (Focus | null)[] = ['active', 'next', 'candidate', 'paused', null]
export const TASK_ZH: Record<TaskStatus, string> = { todo: '未开始', doing: '进行中', done: '已完成' }
export const TIERS: Tier[] = ['essential', 'deep', 'practical', 'case', 'reference']
export const FIELD_ZH: Record<string, string> = {
  title: '标题', description: '描述', why: '为什么重要', done_criteria: '完成标准', status: '状态', priority: '优先级',
  start_on: '开始日期', due_on: '目标日期', parent_id: '上级', horizon: '期限', archived_at: '归档', deleted_at: '删除',
  name: '名称', definition: '定义', focus: '关注度', knowledge: '知识点', objective: '目标', success_metrics: '成功指标',
  deliverable: '交付物', evidence: '完成证据', sort: '顺序', read_on: '阅读日期', domain: '领域', topic: '主题',
  author: '作者', format: '形式', tier: '分类', body: '说明', links: '链接', skill_id: '所属能力', book_id: '来源',
}

/** yyyy-mm-dd as "3月1日" (this year) or "2027年3月1日". */
export function day(d: string | null | undefined): string {
  if (!d) return ''
  const [y, m, dd] = d.slice(0, 10).split('-').map(Number)
  if (!y || !m || !dd) return d
  return (y === new Date().getFullYear() ? '' : `${y}年`) + `${m}月${dd}日`
}

/** Whole days from today to a date (negative when it has passed); null without a date. */
export function daysLeft(d: string | null | undefined): number | null {
  if (!d) return null
  const [y, m, dd] = d.slice(0, 10).split('-').map(Number)
  const t = new Date(); t.setHours(0, 0, 0, 0)
  return Math.round((new Date(y, m - 1, dd).getTime() - t.getTime()) / 86400000)
}

export const today = () => {
  const t = new Date()
  return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`
}
