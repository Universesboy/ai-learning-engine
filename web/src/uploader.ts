// Uploading podcast / video files from the browser.
//
// Online the Worker writes them into R2 with multipart upload, locally the app writes them to its data folder;
// both answer the same /api/upload/* paths. Files are sent in parts (20 MB; a Worker request is capped at
// 100 MB), one part at a time so an iPhone never holds more than one part in memory. Each finished part is
// remembered in localStorage, so after a lock screen, a dropped network or a closed app, choosing the same
// file again continues from the last finished part. Subtitles (.vtt/.srt) chosen together with an audio file
// of the same name are attached to that episode.
//
// The queue lives outside React, so leaving the page does not stop an upload.
import { useSyncExternalStore } from 'react'
import { api, post } from './api'
import type { SourceType } from './media'

export type UploadStatus = 'queued' | 'uploading' | 'registering' | 'subtitles' | 'done' | 'exists' | 'failed' | 'waiting'
export interface UploadItem {
  id: string; name: string; size: number; sourceType: SourceType; status: UploadStatus
  sent: number; error?: string; bookId?: number; subtitle?: File; file: File
  cancelled?: boolean; xhr?: XMLHttpRequest
}
interface Saved { key: string; uploadId: string; partSize: number; parts: { partNumber: number; etag: string }[]; completed?: boolean }

const MEDIA_RE = /\.(m4a|mp3|aac|ogg|opus|wav|mp4|m4v|webm|mov)$/i
const SUB_RE = /\.(vtt|srt)$/i
const VIDEO_RE = /\.(mp4|m4v|webm|mov)$/i
const stem = (n: string) => n.replace(/\.[^.]+$/, '').replace(/\.(zh|zh-hans|zh-hant|zh-cn|zh-tw|chs|cht)$/i, '').toLowerCase()

let items: UploadItem[] = []
let running = false
const listeners = new Set<() => void>()
const emit = () => { items = [...items]; listeners.forEach(l => l()) }
const set = (it: UploadItem, patch: Partial<UploadItem>) => { Object.assign(it, patch); emit() }
let onEpisode: (() => void) | null = null

export function useUploads() {
  return useSyncExternalStore(l => { listeners.add(l); return () => { listeners.delete(l) } }, () => items)
}
/** called after each episode is created, so an open list refreshes */
export function onEpisodeAdded(cb: (() => void) | null) { onEpisode = cb }

export function clearFinished() {
  items = items.filter(i => !['done', 'exists'].includes(i.status))
  emit()
}

const saveKey = (f: File) => `upl:${f.name}:${f.size}:${f.lastModified}`
function loadSaved(f: File): Saved | null { try { return JSON.parse(localStorage.getItem(saveKey(f)) || 'null') } catch { return null } }
function storeSaved(f: File, s: Saved | null) { try { s ? localStorage.setItem(saveKey(f), JSON.stringify(s)) : localStorage.removeItem(saveKey(f)) } catch { /* private mode */ } }

/** Files chosen in the picker: media files are queued, subtitles ride along with the media file of the same name. */
/** In 全部 the kind comes from the file: .m4v/.webm/.mov are video whatever the browser reports (it often
 * reports nothing for them); .mp4 is video only when the browser says so (audio-only .mp4 exists). */
function kindOf(f: File, sourceType: SourceType | 'auto'): SourceType {
  if (sourceType === 'video') return 'video'
  if (sourceType === 'auto' && /\.(m4v|webm|mov)$/i.test(f.name)) return 'video'
  return VIDEO_RE.test(f.name) && f.type.startsWith('video') ? 'video' : 'podcast'
}

export function addFiles(files: File[], sourceType: SourceType | 'auto'): string[] {
  const subs = files.filter(f => SUB_RE.test(f.name))
  const media = files.filter(f => MEDIA_RE.test(f.name))
  const problems: string[] = files.filter(f => !SUB_RE.test(f.name) && !MEDIA_RE.test(f.name)).map(f => `${f.name}：不支持的文件类型`)
  const used = new Set<File>()
  for (const f of media) {
    if (items.some(i => i.file === f || (i.name === f.name && i.size === f.size && !['failed', 'done', 'exists'].includes(i.status)))) continue
    // exact name first; a looser prefix match only when nothing matches exactly (ep1 must not take ep10's)
    const free = subs.filter(s => !used.has(s))
    const sub = free.find(s => stem(s.name) === stem(f.name))
      ?? free.find(s => /^[.\-_ ]/.test(stem(s.name).slice(stem(f.name).length)) && stem(s.name).startsWith(stem(f.name))
        && !media.some(m => m !== f && stem(m.name).length > stem(f.name).length && stem(s.name).startsWith(stem(m.name))))
    if (sub) used.add(sub)
    items.push({ id: Math.random().toString(36).slice(2), name: f.name, size: f.size, file: f, subtitle: sub,
      sourceType: kindOf(f, sourceType),
      status: 'queued', sent: loadSaved(f)?.parts.length ? (loadSaved(f)!.parts.length * loadSaved(f)!.partSize) : 0 })
  }
  for (const s of subs) if (!used.has(s)) problems.push(`${s.name}：没有同名的音频一起选，字幕可以在那一集的页面里单独上传`)
  emit()
  void run()
  return problems
}

export function retry(id: string) {
  const it = items.find(i => i.id === id)
  if (it && ['failed', 'waiting'].includes(it.status)) { set(it, { status: 'queued', error: undefined }); void run() }
}

export async function cancel(id: string) {
  const it = items.find(i => i.id === id)
  if (!it) return
  it.cancelled = true
  it.xhr?.abort()
  const s = loadSaved(it.file)
  if (s) { storeSaved(it.file, null); post('/upload/abort', { key: s.key, uploadId: s.uploadId }).catch(() => {}) }
  items = items.filter(i => i !== it)
  emit()
}

/** Duration from the file's own metadata (fast: the browser reads only the header). */
function probeDuration(f: File): Promise<number | null> {
  return new Promise(resolve => {
    const url = URL.createObjectURL(f)
    const el = document.createElement(VIDEO_RE.test(f.name) ? 'video' : 'audio')
    const done = (v: number | null) => { URL.revokeObjectURL(url); el.removeAttribute('src'); resolve(v) }
    const timer = setTimeout(() => done(null), 10_000)
    el.preload = 'metadata'
    el.onloadedmetadata = () => { clearTimeout(timer); done(isFinite(el.duration) ? el.duration : null) }
    el.onerror = () => { clearTimeout(timer); done(null) }
    el.src = url
  })
}

function putPart(it: UploadItem, url: string, blob: Blob, onProgress: (n: number) => void): Promise<{ partNumber: number; etag: string }> {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest()
    it.xhr = x
    x.open('PUT', url)
    x.timeout = 10 * 60_000
    x.upload.onprogress = e => onProgress(e.loaded)
    x.onload = () => {
      let j: any = null
      try { j = JSON.parse(x.responseText) } catch { /* not JSON */ }
      if (x.status >= 200 && x.status < 300 && j?.etag) resolve({ partNumber: j.partNumber, etag: j.etag })
      else reject(Object.assign(new Error(j?.detail || `分片上传失败（${x.status}）`), { status: x.status }))
    }
    x.onerror = () => reject(new Error('网络中断'))
    x.onabort = () => reject(new Cancelled())
    x.ontimeout = () => reject(new Error('上传超时'))
    x.send(blob)
  })
}

class Cancelled extends Error { constructor() { super('已取消') } }
class StaleSession extends Error {}
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms))

async function uploadOne(it: UploadItem, fresh = false) {
  const f = it.file
  const check = () => { if (it.cancelled) throw new Cancelled() }
  set(it, { status: 'uploading', error: undefined })
  const found = await api<{ episode: { id: number } | null }>(`/media/uploaded/find?name=${encodeURIComponent(f.name)}&size=${f.size}`)
  if (found.episode) { storeSaved(f, null); set(it, { status: 'exists', bookId: found.episode.id }); return }
  const duration = await probeDuration(f)
  let s = fresh ? null : loadSaved(f)
  check()
  if (!s) {
    const c = await post<{ key: string; uploadId: string; partSize: number }>('/upload/create', { name: f.name, size: f.size, type: f.type || null })
    if (it.cancelled) { post('/upload/abort', { key: c.key, uploadId: c.uploadId }).catch(() => {}); throw new Cancelled() }
    s = { ...c, parts: [] }
    storeSaved(f, s)
  }
  if (!s.completed) {
    const total = Math.max(1, Math.ceil(f.size / s.partSize))
    for (let n = s.parts.length + 1; n <= total; n++) {
      const blob = f.slice((n - 1) * s.partSize, Math.min(f.size, n * s.partSize))
      const base = (n - 1) * s.partSize
      for (let attempt = 0; ; attempt++) {
        check()
        try {
          const p = await putPart(it, `/api/upload/part?key=${encodeURIComponent(s.key)}&uploadId=${encodeURIComponent(s.uploadId)}&part=${n}`,
            blob, loaded => set(it, { sent: base + loaded }))
          check()
          s.parts.push(p)
          storeSaved(f, s)
          break
        } catch (e: any) {
          if (e instanceof Cancelled) throw e
          // the server no longer knows this upload (expired or aborted): start it again from the beginning
          if (e.status === 404) throw new StaleSession()
          if (attempt >= 4) throw e
          await sleep(1500 * 2 ** attempt)   // a lock screen or a network switch: wait and try the part again
        }
      }
    }
    check()
    try { await post('/upload/complete', { key: s.key, uploadId: s.uploadId, parts: s.parts }) } catch (e: any) {
      if (/没有这个上传|not found/i.test(e.message || '')) throw new StaleSession()
      throw e
    }
    s.completed = true
    storeSaved(f, s)   // a failure after this point only needs the registration below again
  }
  check()
  set(it, { status: 'registering', sent: f.size })
  const reg = await post<{ status: string; book_id: number }>('/media/uploaded', {
    source_type: it.sourceType, key: s.key, name: f.name, size: f.size, mime: f.type || null, duration })
  storeSaved(f, null)
  set(it, { bookId: reg.book_id })
  if (it.subtitle) {
    set(it, { status: 'subtitles' })
    const fd = new FormData(); fd.append('file', it.subtitle)
    const r = await fetch(`/api/media/${reg.book_id}/subtitles`, { method: 'POST', body: fd })
    if (!r.ok) { const j = await r.json().catch(() => ({})); set(it, { status: 'done', error: `字幕没导入：${j.detail || r.status}` }); onEpisode?.(); return }
  }
  set(it, { status: reg.status === 'exists' ? 'exists' : 'done' })
  onEpisode?.()
}

async function run() {
  if (running) return
  running = true
  let lock: any = null
  try { lock = await (navigator as any).wakeLock?.request('screen') } catch { /* not supported or denied */ }
  try {
    for (let it = items.find(i => i.status === 'queued'); it; it = items.find(i => i.status === 'queued')) {
      try {
        try { await uploadOne(it) } catch (e) {
          if (!(e instanceof StaleSession)) throw e
          const old = loadSaved(it.file)
          if (old) post('/upload/abort', { key: old.key, uploadId: old.uploadId }).catch(() => {})
          storeSaved(it.file, null)
          set(it, { sent: 0 })
          await uploadOne(it, true)
        }
      } catch (e: any) {
        if (e instanceof Cancelled || it.cancelled) continue
        set(it, { status: navigator.onLine ? 'failed' : 'waiting', error: e instanceof StaleSession ? '上传会话失效，请重试' : e.message || String(e) })
      }
    }
  } finally {
    running = false
    lock?.release?.().catch?.(() => {})
  }
}

// back online or back in the app: continue the ones that stopped for the network
const resume = () => { if (items.some(i => i.status === 'waiting')) { items.forEach(i => { if (i.status === 'waiting') i.status = 'queued' }); emit(); void run() } }
if (typeof window !== 'undefined') {
  window.addEventListener('online', resume)
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') resume() })
  window.addEventListener('beforeunload', e => { if (running) { e.preventDefault(); e.returnValue = '' } })
}
