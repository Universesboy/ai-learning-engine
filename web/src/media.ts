// Podcasts and videos: shared types and helpers.
import { Concept } from './api'
import type { Question } from './components/QuestionCard'

export type SourceType = 'podcast' | 'video'
export const SOURCE_LABEL: Record<SourceType, string> = { podcast: '播客', video: '视频' }
export const sourceBase = (t: SourceType) => (t === 'video' ? '/videos' : '/podcasts')

/** Where a learning source lives in the app; episodes open at a second when one is given. */
export function sourceLink(sourceType: string | null | undefined, id: number, t?: number | null) {
  if (sourceType === 'podcast' || sourceType === 'video') return `${sourceBase(sourceType)}/${id}${t != null ? `?t=${Math.floor(t * 10) / 10}` : ''}`
  return `/library/${id}`
}

export function fmtTime(sec: number | null | undefined) {
  const s = Math.max(0, Math.floor(sec ?? 0))
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}` : `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
}

export function fmtDuration(sec: number | null | undefined) {
  if (!sec) return '—'
  const m = Math.round(sec / 60)
  return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m} 分钟`
}

export function fmtBytes(n: number) {
  return n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(1)} GB` : n >= 1024 ** 2 ? `${Math.round(n / 1024 ** 2)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`
}

/** Parses "12:34", "1:02:03" or "95" into seconds; null when it is not a time. */
export function parseTime(s: string): number | null {
  const parts = s.trim().split(':')
  if (!parts.length || parts.length > 3 || parts.some(p => !/^\d+(\.\d+)?$/.test(p))) return null
  return parts.reduce((acc, p) => acc * 60 + Number(p), 0)
}

export type Stance = 'agree' | 'disagree' | 'question' | 'idea' | 'action'
export const STANCES: [Stance, string][] = [['agree', '认同'], ['disagree', '不认同'], ['question', '疑问'], ['idea', '联想'], ['action', '要去做']]
export const stanceLabel = (s?: string | null) => STANCES.find(x => x[0] === s)?.[1] ?? ''

export interface Note {
  id: number; book_id: number | null; concept_id: number | null; source_title: string | null; t_start: number | null
  quote: string | null; body: string; stance: Stance | null; tags: string[]; origin: 'typed' | 'voice' | 'dictation'
  voice_key: string | null; version: number; created_at: string; updated_at: string; deleted_at: string | null
  source_type?: string | null; book_title?: string | null
}
export interface NoteVersion { version: number; action: string; body: string; stance: string | null; tags: string[]; reason: string | null; created_at: string }

export interface EpisodeSummary {
  id: number; title: string; series: string | null; tier: string | null; published_at: string | null
  duration_sec: number | null; transcript_status: 'ready' | 'pending' | 'importing' | null; media_note: string | null
  external_url: string | null; position_sec: number | null; completed_at: string | null; listened_at: string | null
  listened: number | null; concepts: number; concepts_started: number; chapters: number; chapters_mapped: number
  suggestion: CategorySuggestion | null
  topics: string[]; topic_suggestion: TopicSuggestion | null
}

/** 主题: several per episode, apart from 来源 (series). Counts per kind. */
export interface TopicCount { name: string; podcast: number; video: number }
export interface SourceCount { name: string | null; podcast: number; video: number }
export interface TopicSuggestion { topics: string[]; reason: string }
export interface TopicSuggestionRow { book_id: number; title: string; source_type: SourceType; source: string | null; current: string[]; topics: string[]; new: string[]; reason: string }
export interface TopicInfo {
  topics: TopicCount[]; untagged: { podcast: number; video: number }; sources: SourceCount[]
  to_sort: number; estimate_usd: number; batch: number
  suggestions: { count: number; topics: { name: string; count: number; new: boolean }[]; rows: TopicSuggestionRow[] }
}

/** 分类: the learner's own names; name null is the 未分类 row. Counts per kind. */
export interface Category { name: string | null; podcast: number; video: number }
export interface CategorySuggestion { category: string; new: boolean; reason: string }
export interface SuggestionRow extends CategorySuggestion { book_id: number; title: string; source_type: SourceType; current: string | null; error?: string }
export interface CategoryInfo { categories: Category[]; to_sort: number; estimate_usd: number; batch: number; suggestions: SuggestionRow[] }
export interface PlaylistSummary { id: number; name: string; count: number; duration_sec: number; done: number; updated_at: string }
export interface PlaylistItem {
  id: number; title: string; source_type: SourceType; series: string | null; published_at: string | null
  duration_sec: number | null; transcript_status: string | null; position_sec: number | null; completed_at: string | null; listened: number | null
}
/** id is a number for the learner's own lists, 'src:<来源>' for the automatic one of a 来源 */
export interface Playlist { id: number | string; name: string; items: PlaylistItem[]; source?: string; order?: SourceOrder }
export interface SourcePlaylistSummary { name: string; count: number; duration_sec: number; done: number; latest: string | null }
export type SourceOrder = 'new' | 'old'
const ORDER_KEY = 'source-playlist-order'
/** latest first unless the learner chose oldest first; the list page and 自动下一集 read the same choice */
export function sourceOrder(): SourceOrder { try { return localStorage.getItem(ORDER_KEY) === 'old' ? 'old' : 'new' } catch { return 'new' } }
export function setSourceOrder(o: SourceOrder) { try { localStorage.setItem(ORDER_KEY, o) } catch { /* private mode */ } }
export const sourceListId = (name: string) => `src:${name}`
export const sourceListApi = (name: string, order: SourceOrder) => `/playlists/source?name=${encodeURIComponent(name)}&order=${order}`
/** the page of a list, whichever kind */
export const playlistPage = (id: number | string) =>
  typeof id === 'string' && id.startsWith('src:') ? `/playlists/source/${encodeURIComponent(id.slice(4))}` : `/playlists/${id}`

export interface Cite { page: number; t: number | null }
export type EpisodeConcept = Concept & { cites: Cite[] }

export interface EpisodeChapter {
  id: number; ord: number; title: string; map_status: string | null; map_error: string | null; concepts: number
  mastered: number; started: number; weak: number; due: number; summary: string | null
  core_ideas: { text: string; pages: number[] }[]; t_start: number | null
}

export interface EpisodeDetail {
  episode: {
    id: number; title: string; source_type: SourceType; series: string | null; tier: string | null; published_at: string | null
    duration_sec: number | null; external_url: string | null; transcript_status: string | null; media_note: string | null
    media_mime: string | null; media_url: string | null; embed: { kind: 'youtube' | 'bilibili'; id: string } | null
    suggestion: CategorySuggestion | null; playlists: number[]
    topics: string[]; topic_suggestion: TopicSuggestion | null
  }
  transcribe: { available: boolean; estimate_usd: number | null; status: 'running' | 'done' | 'failed' | null; error: string | null } | null
  notes: Note[]
  cues: [number, number, string, string][]   // start, end, original text, simplified
  chapters: EpisodeChapter[]
  concepts: EpisodeConcept[]
  playback: { position_sec: number; duration_sec: number | null; completed_at: string | null; updated_at: string } | null
  listened: Listened | null
  estimate: { usd: number; chapters: number; map_usd: number; link_usd: number } | null
  job: { id: number; status: string } | null
  path: { id: number; name: string; chapter_id: number }[]
}

/** 听完就用上 (lengine/listened.py): null until 80% was really played */
export interface Listened {
  heard_at: string; heard_sec: number; written: boolean; can_ask: boolean; done: boolean
  questions: (Question & { concept_id: number; answered: boolean })[]
}

export interface SearchHit { book_id: number; page: number; t_start: number; title: string; source_type: SourceType; published_at: string | null; snippet: string }

export type Ep = EpisodeSummary & { kind: SourceType }

/** Podcasts and videos together, newest first; null while loading. */
export function mergeEpisodes(pods: EpisodeSummary[] | undefined, vids: EpisodeSummary[] | undefined): Ep[] | null {
  if (!pods || !vids) return null
  return [...pods.map(e => ({ ...e, kind: 'podcast' as const })), ...vids.map(e => ({ ...e, kind: 'video' as const }))]
    .sort((a, b) => (b.published_at ?? '').localeCompare(a.published_at ?? '') || b.id - a.id)
}

/** Started but not finished, most recently heard first. */
export const inProgress = (eps: Ep[]) => eps.filter(e => !e.completed_at && (e.position_sec ?? 0) > 5)
  .sort((a, b) => (b.listened_at ?? '').localeCompare(a.listened_at ?? ''))

/** A stable tile colour per category, from the book palette (--b1…--b6). */
export function seriesTone(s: string | null | undefined) {
  if (!s) return 'var(--m-none)'
  let h = 0
  for (const ch of s) h = (h * 31 + ch.charCodeAt(0)) >>> 0
  return `var(--b${(h % 6) + 1})`
}
