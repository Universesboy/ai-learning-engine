// Batch import of books and video links (audio / video files go through uploader.ts).
//
// Books are sent one at a time to POST /api/books (the server saves the file and starts a background job that
// finds the chapters; organising knowledge points still waits for the learner to accept the estimate). Links
// are added one at a time with POST /api/media/link. Like uploader.ts the queue lives outside React, so leaving
// the page does not stop it, and every item has its own state, error and retry.
import { useSyncExternalStore } from 'react'
import { post } from './api'

export const BOOK_RE = /\.(pdf|epub|md|markdown|txt)$/i
export const MEDIA_FILE_RE = /\.(m4a|mp3|aac|ogg|opus|wav|mp4|m4v|webm|mov)$/i
export const SUBTITLE_RE = /\.(vtt|srt)$/i
/** Online every request passes the Cloudflare Worker, whose request body is capped at 100 MB (form overhead
 * included). The app running on this computer has no such cap. */
export const MAX_BOOK = 99 * 1024 * 1024
const LOCAL = typeof location !== 'undefined' && ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)
export const tooBig = (size: number) => !LOCAL && size > MAX_BOOK

export type ImportStatus = 'queued' | 'uploading' | 'done' | 'exists' | 'failed' | 'waiting'
interface Base { id: string; status: ImportStatus; error?: string; bookId?: number; note?: string; cancelled?: boolean }
export interface BookItem extends Base { kind: 'book'; file: File; name: string; size: number; sent: number; domain: string; xhr?: XMLHttpRequest }
export interface LinkItem extends Base { kind: 'link'; url: string; name: string; start?: number | null }
export type ImportItem = BookItem | LinkItem

let items: ImportItem[] = []
let running = false
const listeners = new Set<() => void>()
const added = new Set<(kind: ImportItem['kind']) => void>()
const emit = () => { items = [...items]; listeners.forEach(l => l()) }
const set = (it: ImportItem, patch: Partial<Omit<BookItem, 'kind'> & Omit<LinkItem, 'kind'>>) => { Object.assign(it, patch); emit() }
const newId = () => Math.random().toString(36).slice(2)
const ACTIVE: ImportStatus[] = ['queued', 'uploading', 'waiting']

export function useImports() {
  return useSyncExternalStore(l => { listeners.add(l); return () => { listeners.delete(l) } }, () => items)
}
/** cb runs after each book or link is added, so an open list can refresh. Returns the unsubscribe. */
export function onImported(cb: (kind: ImportItem['kind']) => void) { added.add(cb); return () => { added.delete(cb) } }

export const bookTitle = (name: string) => name.replace(BOOK_RE, '')

/** Queues book files; returns one line per file that cannot be imported. */
export function addBooks(files: File[], domain: string): string[] {
  const problems: string[] = []
  for (const f of files) {
    if (!BOOK_RE.test(f.name)) { problems.push(`${f.name}：不支持的文件类型`); continue }
    if (!f.size) { problems.push(`${f.name}：是空文件`); continue }
    const same = items.filter(i => i.kind === 'book' && (i.file === f || (i.name === f.name && i.size === f.size)))
    if (same.some(i => ACTIVE.includes(i.status))) continue
    const failed = same.find(i => i.status === 'failed') as BookItem | undefined
    if (failed && !tooBig(f.size)) { Object.assign(failed, { file: f, domain, status: 'queued', error: undefined, sent: 0 }); continue }
    if (failed) { problems.push(`${f.name}：文件超过 100 MB，网页一次传不了`); continue }
    const it: BookItem = { kind: 'book', id: newId(), file: f, name: f.name, size: f.size, sent: 0, domain, status: 'queued' }
    if (tooBig(f.size)) Object.assign(it, { status: 'failed', error: '文件超过 100 MB，网页一次传不了；可以先压缩 PDF 或拆成几册再导入' })
    items.push(it)
  }
  emit()
  void run()
  return problems
}

/** Every http(s) link in the text: one per line, or several in share text. Exact repeats count once. */
export function extractLinks(text: string): string[] {
  const found = text.match(/https?:\/\/[^\s<>"'，。、；！？【】「」（）]+/g) ?? []
  return [...new Set(found.map(u => u.replace(/[.,;:!?)\]]+$/, '')))]
}

export function addLinks(urls: string[]): number {
  let n = 0
  for (const url of urls) {
    const old = items.find(i => i.kind === 'link' && i.url === url)
    if (old && old.status !== 'failed') continue
    if (old) { Object.assign(old, { status: 'queued', error: undefined }); n++; continue }
    items.push({ kind: 'link', id: newId(), url, name: url, status: 'queued' })
    n++
  }
  emit()
  void run()
  return n
}

export function retry(id: string) {
  const it = items.find(i => i.id === id)
  if (!it || !['failed', 'waiting'].includes(it.status)) return
  if (it.kind === 'book' && tooBig(it.size)) return
  set(it, { status: 'queued', error: undefined, sent: 0 })
  void run()
}

export function cancel(id: string) {
  const it = items.find(i => i.id === id)
  if (!it) return
  it.cancelled = true
  if (it.kind === 'book') it.xhr?.abort()
  items = items.filter(i => i !== it)
  emit()
}

export function clearFinished() {
  items = items.filter(i => ACTIVE.includes(i.status) || i.status === 'failed')
  emit()
}

class Cancelled extends Error {}
class Offline extends Error {}

function sendBook(it: BookItem): Promise<{ book_id: number; duplicate: boolean; append_to?: number | null }> {
  return new Promise((resolve, reject) => {
    const fd = new FormData()
    fd.append('file', it.file)
    const x = new XMLHttpRequest()
    it.xhr = x
    x.open('POST', `/api/books?domain=${encodeURIComponent(it.domain)}&title=${encodeURIComponent(bookTitle(it.name))}`)
    // a connection that died silently (lock screen) must not hold up the whole queue: give up when no bytes have
    // moved for 3 minutes while sending, or no answer came 5 minutes after the last byte. A slow but moving
    // upload is never cut off.
    let timer: ReturnType<typeof setTimeout> | undefined
    const watch = (ms: number) => { clearTimeout(timer); timer = setTimeout(() => { stalled = true; x.abort() }, ms) }
    let stalled = false
    watch(3 * 60_000)
    x.upload.onprogress = e => { set(it, { sent: Math.min(it.size, e.loaded) }); watch(e.lengthComputable && e.loaded >= e.total ? 5 * 60_000 : 3 * 60_000) }
    x.onloadend = () => clearTimeout(timer)
    x.onload = () => {
      let j: any = null
      try { j = JSON.parse(x.responseText) } catch { /* not JSON, e.g. an HTML error page */ }
      if (x.status >= 200 && x.status < 300 && j?.book_id) resolve(j)
      else reject(new Error(j?.detail || (x.status === 413 ? '文件太大，服务器没有接收' : `上传失败（${x.status}）`)))
    }
    x.onerror = () => reject(navigator.onLine ? new Error('网络中断') : new Offline())
    x.onabort = () => {
      if (!stalled) return reject(new Cancelled())
      if (it.sent >= it.size) added.forEach(cb => cb('book'))   // all sent: the server may have it, refresh the list
      reject(new Error(it.sent >= it.size ? '文件已传完但服务器没有回应；先刷新书架看看，没有再点重试' : '上传停住了，可以点重试'))
    }
    x.send(fd)
  })
}

async function importBook(it: BookItem) {
  set(it, { status: 'uploading', sent: 0 })
  const r = await sendBook(it)
  added.forEach(cb => cb('book'))   // even when cancelled meanwhile: the server has it, so the list should show it
  if (it.cancelled) return
  const id = r.append_to ?? r.book_id
  set(it, { status: r.duplicate ? 'exists' : 'done', bookId: id, sent: it.size,
    note: r.duplicate ? '这本书已经在知识库里了' : r.append_to ? '已追加到合集' : '正在后台识别章节' })
}

async function importLink(it: LinkItem) {
  set(it, { status: 'uploading' })
  const r = await post<{ book_id: number | null; status: string; start: number | null }>('/media/link', { url: it.url })
  added.forEach(cb => cb('link'))
  if (it.cancelled) return
  // an X post is downloaded on the server in the background: it shows up in 听看 when it is in (no id yet)
  set(it, { status: r.status === 'exists' || r.status === 'article' ? 'exists' : 'done', bookId: r.book_id ?? undefined, start: r.start,
    note: r.status === 'exists' ? '这个视频已经在列表里了' : r.status === 'article' ? '这条帖子的视频存不下来，已存成文章'
      : r.status === 'queued' ? '在后台下载，下好后出现在听看' : undefined })
}

async function run() {
  if (running) return
  running = true
  try {
    for (let it = items.find(i => i.status === 'queued'); it; it = items.find(i => i.status === 'queued')) {
      try {
        if (it.kind === 'book') await importBook(it)
        else await importLink(it)
      } catch (e: any) {
        if (e instanceof Cancelled || it.cancelled) continue
        const offline = e instanceof Offline || !navigator.onLine
        set(it, { status: offline ? 'waiting' : 'failed', error: offline ? '网络断了，恢复后会自动继续' : e.message || String(e) })
      }
    }
  } finally {
    running = false
  }
}

const resume = () => {
  if (!navigator.onLine || !items.some(i => i.status === 'waiting')) return
  items.forEach(i => { if (i.status === 'waiting') { i.status = 'queued'; i.error = undefined } })
  emit()
  void run()
}
if (typeof window !== 'undefined') {
  window.addEventListener('online', resume)
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') resume() })
  // queued files live only in this page's memory: closing it loses them
  window.addEventListener('beforeunload', e => { if (items.some(i => ACTIVE.includes(i.status))) { e.preventDefault(); e.returnValue = '' } })
}
