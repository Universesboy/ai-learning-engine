import { noteResponse, noteWaking, SNAPSHOT_HEADER } from './wake'

export class ApiError extends Error {
  /** waking: the Worker said the app is still starting (503 with Retry-After) */
  constructor(message: string, readonly status = 0, readonly waking = false) { super(message) }
}

export async function api<T = any>(path: string, opts: RequestInit = {}): Promise<T> {
  let r: Response
  // the learner's own zone: the server runs on UTC, and "today" in 今日复习 is the learner's day (lengine/clock.py)
  const headers = new Headers(opts.headers)
  headers.set('X-TZ-Offset', String(new Date().getTimezoneOffset()))
  try { r = await fetch('/api' + path, { ...opts, headers }) } catch (e: any) {
    if (e?.name === 'AbortError') throw e
    throw new ApiError('连不上服务器，检查一下网络再试')   // the browser's own words are "Failed to fetch"
  }
  const isGet = (opts.method ?? 'GET') === 'GET'
  if (r.ok && isGet) noteResponse(path, r.headers.get(SNAPSHOT_HEADER))
  // the Worker's "starting, try again" while the app wakes: the banner reloads this path once it is up
  const waking = r.status === 503 && !!r.headers.get('retry-after')
  if (waking && isGet) noteWaking(path)
  const text = await r.text()
  let data: any = null
  try { data = text ? JSON.parse(text) : null } catch { data = text }
  if (!r.ok) throw new ApiError((data && data.detail) || `请求失败（${r.status}）`, r.status, waking)
  return data as T
}
export const post = <T = any>(path: string, body?: unknown) =>
  api<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) })
export const patch = <T = any>(path: string, body: unknown) =>
  api<T>(path, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export type Status = 'not_started' | 'needs_relearning' | 'shaky' | 'cannot_apply_yet' | 'mastered'
export const STATUS_LABEL: Record<Status, string> = {
  not_started: '尚无测试', needs_relearning: '需要重学', shaky: '理解不牢', cannot_apply_yet: '还不会应用', mastered: '已掌握',
}
export const STATUS_ORDER: Status[] = ['mastered', 'cannot_apply_yet', 'shaky', 'needs_relearning', 'not_started']
export const ERR_LABEL: Record<string, string> = {
  none: '—', misconception: '概念误解', incomplete: '回答不完整', calculation: '计算错误', misread_question: '审题错误',
  cannot_transfer: '不会迁移应用', forgot_fact: '记忆遗忘', copied_text: '照搬原文',
}
export const LEVEL_LABEL: Record<string, string> = { understand: '理解', recall: '记忆', explain: '解释', reason: '推导', apply: '应用' }
export const DIMS = ['understand', 'recall', 'explain', 'reason', 'apply'] as const
export type Dim = typeof DIMS[number]
export interface DimScore { score: number; recall: number | null; shown: number; n: number }
export const CONFIDENCE: [number, string][] = [[1, '没把握'], [2, '有点把握'], [3, '很有把握']]
export const QTYPE_LABEL: Record<string, string> = {
  single_choice: '单选', true_false: '判断', fill_in: '填空', short_answer: '简答', application: '应用题', case_analysis: '案例分析',
}
export const DOMAINS: [string, string][] = [
  ['general', '通用'], ['psychology', '心理学'], ['investing', '投资'], ['economics', '经济学'], ['math_physics', '数学物理'],
  ['history', '历史'], ['programming', '编程'], ['language', '语言'],
]
export const domainLabel = (d?: string | null) => DOMAINS.find(x => x[0] === d)?.[1] ?? d ?? ''

// Same list as lengine/shelf.py CATEGORIES: one primary shelf per book.
export const CATEGORIES = ['投资', '经济', '心理', '成长', '历史', '人物传记', '商业管理', '科技与AI', '哲学思维', '其他'] as const
export interface CategorySuggestion { category: string; reason: string }

export interface BookSummary {
  id: number; title: string; author: string | null; category: string | null; domain: string; created_at: string
  kind?: 'book' | 'collection' | null; collection_prefix?: string | null; category_suggestion?: CategorySuggestion | null
  page_count: number | null; chapters: number; chapters_mapped: number; concepts: number; mastered: number; started: number
  weak: number; due: number; progress: number; ai_status: 'done' | 'partial' | 'not_started'; last_studied: string | null
  needs_repair: number; status?: string | null; job: JobBrief | null; source_type?: string | null
  format?: 'pdf' | 'epub' | 'md' | 'txt' | null
  reading?: { progression: number; updated_at: string; finished_at: string | null } | null
  records?: { highlights: number; notes: number; questions: number } | null
}
export type JobStatus = 'queued' | 'running' | 'waiting' | 'done' | 'partial' | 'failed'
export interface JobBrief {
  id: number; book_id: number; status: JobStatus; stage: string; stage_label: string; estimate_usd: number | null
  error: string | null; chapters_done: number; chapters_total: number
}
export interface JobStage {
  stage: string; label: string; status: 'pending' | 'running' | 'waiting' | 'done' | 'failed' | 'skipped'
  done: number | null; total: number | null; note: string | null; error: string | null
}
export interface JobChapter { id: number; title: string; kind: string; map_status: string; map_error: string | null; page_start: number; page_end: number }
export interface Job {
  id: number; book_id: number; kind?: 'ingest' | 'link' | 'translate'; status: JobStatus; stage: string; error: string | null; estimate_usd: number | null
  created_at: string; finished_at: string | null; progress: number; concepts: number; chapters_total: number; chapters_done: number
  chapters_failed: JobChapter[]; chapters: JobChapter[]; stages: JobStage[]
  report: { issues?: { level: 'info' | 'warn' | 'error'; text: string; items?: string[][] }[]; ocr_pages?: number; pages?: number }
}
export const JOB_ACTIVE: JobStatus[] = ['queued', 'running']
export const KIND_LABEL: Record<string, string> = { body: '正文', front: '前言', conclusion: '结语', appendix: '附录', skip: '致谢、索引等' }
export interface Concept {
  id: number; book_id: number; chapter_id: number; name: string; kind: string; form: string; pages: number[]
  summary: string; status: Status; mastery: number; can_apply: boolean; due: string | null; forgetting_risk: number | null
}

export function fmtDate(s?: string | null) {
  if (!s) return '—'
  const d = new Date(s.includes('T') ? s : s.replace(' ', 'T') + 'Z')
  return isNaN(+d) ? s : d.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}
export function fmtDateTime(s?: string | null) {
  if (!s) return '—'
  const d = new Date(s.includes('T') ? s : s.replace(' ', 'T') + 'Z')
  return isNaN(+d) ? s : d.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
export const pct = (x: number) => `${Math.round(x * 100)}%`
