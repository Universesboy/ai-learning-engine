import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../api'

/**
 * 阅读记录 on the device side. Every change is shown at once, written to a queue in localStorage, then sent;
 * a send that fails (offline, server restarting) stays queued and is retried on reconnect and every 20 s, and
 * after a reload. A create carries a client_id so a retried create never makes a second record.
 */

export type AnnKind = 'highlight' | 'comment' | 'thought' | 'favorite' | 'question'
export type AnnColor = 'yellow' | 'green' | 'blue' | 'pink' | 'purple'
export const COLORS: { id: AnnColor; label: string; css: string }[] = [
  { id: 'yellow', label: '黄', css: '#f5d94a' },
  { id: 'green', label: '绿', css: '#8fd18b' },
  { id: 'blue', label: '蓝', css: '#8cc4f2' },
  { id: 'pink', label: '粉', css: '#f4a3bd' },
  { id: 'purple', label: '紫', css: '#c4a8ee' },
]
export const KIND_LABEL: Record<AnnKind, string> = { highlight: '划线', comment: '批注', thought: '想法', favorite: '收藏', question: '疑问' }

export interface Annotation {
  id: number | string            // a string (the client_id) until the server has it
  client_id?: string | null
  book_id: number | null
  doc_path: string | null
  source_title?: string
  kind: AnnKind
  color: AnnColor | null
  anchor: Record<string, any>
  quote: string
  page: number | null
  chapter_id: number | null
  note: { id: number; body: string; version: number; updated_at: string } | null
  tags: string[]
  status: 'active' | 'orphaned'
  resolved_at: string | null
  version: number
  created_at: string
  pending?: boolean
}

export interface NewAnnotation {
  kind: AnnKind; anchor: Record<string, any>; quote: string; color?: AnnColor | null; text?: string
  tags?: string[]; page?: number | null; chapter_id?: number | null
}
export interface AnnPatch { color?: AnnColor; kind?: AnnKind; tags?: string[]; text?: string; resolved?: boolean; status?: 'active' | 'orphaned' }

type Op = { seq?: string } & (
  | { op: 'create'; client_id: string; body: Record<string, any> }
  | { op: 'patch'; ref: number | string; body: AnnPatch }
  | { op: 'delete'; ref: number | string }
  | { op: 'restore'; ref: number | string })

const QKEY = 'rd-ann-queue'
const readQ = (): Op[] => { try { return JSON.parse(localStorage.getItem(QKEY) || '[]') } catch { return [] } }
const writeQ = (q: Op[]) => { try { localStorage.setItem(QKEY, JSON.stringify(q)) } catch { /* private mode */ } }
const newId = () => `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
/** Takes one sent op off the queue by its seq (the queue is shared by every tab: never by position), and points
 *  ops waiting on a record that just got its server id at that id, so they survive a reload. */
const IKEY = 'rd-ann-ids'
/** client_id → server id, shared by every tab (any tab may be the one that sends a create) and kept over reloads,
 *  so an edit queued under a record's client_id always finds its record. */
const readIds = (): Record<string, number> => { try { return JSON.parse(localStorage.getItem(IKEY) || '{}') } catch { return {} } }
const remember = (client_id: string, id: number) => {
  const m = readIds()
  m[client_id] = id
  const keys = Object.keys(m)
  for (const k of keys.slice(0, Math.max(0, keys.length - 500))) delete m[k]   // the newest 500 are plenty
  try { localStorage.setItem(IKEY, JSON.stringify(m)) } catch { /* private mode */ }
}
/** Takes one sent op off the queue by its seq (the queue is shared by every tab: never by position). */
const done = (seq: string | undefined) => writeQ(readQ().filter(o => o.seq !== seq))
/** One tab at a time sends the queue (Web Locks where there are, else this tab's own guard). */
const locked = (f: () => Promise<void>) => ((navigator as any).locks?.request ? (navigator as any).locks.request('rd-ann-queue', f) : f())
/** Answers worth waiting out: the sign-in ran out (401/403 from Cloudflare Access), timeouts, rate limits, and
 *  5xx while the cloud app wakes. Any other 4xx means this change itself can never be saved. */
const transient = (e: unknown) => !(e instanceof ApiError) || e.status === 0 || e.status >= 500 || [401, 403, 408, 425, 429].includes(e.status)

export type SaveState = 'saved' | 'saving' | 'offline'

export function useAnnotations(src: { bookId?: number; docPath?: string }) {
  const [items, setItems] = useState<Annotation[]>([])
  const [state, setState] = useState<SaveState>('saved')
  const [error, setError] = useState<string | null>(null)
  const flushing = useRef(false)
  const key = src.bookId != null ? `b${src.bookId}` : `d${src.docPath}`

  const load = useCallback(async () => {
    const list = await api<Annotation[]>(src.bookId != null ? `/books/${src.bookId}/annotations` : `/annotations?doc_path=${encodeURIComponent(src.docPath!)}`)
    // records still waiting in the queue are shown on top of what the server has
    const q = readQ()
    const waiting = q.filter((o): o is Extract<Op, { op: 'create' }> => o.op === 'create')
      .filter(o => (src.bookId != null ? o.body.book_id === src.bookId : o.body.doc_path === src.docPath))
      .map(o => ({ ...fromBody(o.body, o.client_id), pending: true }))
    // and with the changes still waiting to be sent, so a reload shows what the learner last did
    let all: Annotation[] = [...list, ...waiting.filter(w => !list.some(l => l.client_id === w.client_id))]
    const ids = readIds()
    const hit = (x: Annotation, ref: number | string) => is(x, ref) || (typeof ref === 'string' && ids[ref] === x.id)
    for (const o of q) {
      if (o.op === 'patch') all = all.map(x => (hit(x, o.ref) ? applyPatch(x, o.body) : x))
      else if (o.op === 'delete') all = all.filter(x => !hit(x, o.ref))
    }
    setItems(all)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  // Every change is its own op, in order: a create, then its edits under its client_id, which are sent to the
  // server id the create got. Nothing is ever folded into a queued create (another tab may be sending it).
  const flush = useCallback(async () => {
    if (flushing.current) return
    flushing.current = true
    try { await locked(async () => {
      let q = readQ()
      if (q.length) setState('saving')
      while (q.length) {
        const o = q[0]
        try {
          if (o.op === 'create') {
            const saved = await api<Annotation>('/annotations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...o.body, client_id: o.client_id }) })
            remember(o.client_id, saved.id as number)
            setItems(xs => xs.map(x => (x.id === o.client_id ? { ...saved, client_id: o.client_id } : x)))
          } else {
            let id = typeof o.ref === 'string' ? readIds()[o.ref] : o.ref
            if (id == null && typeof o.ref === 'string') {
              // sent by a tab that could not note the id: ask the server what became of it
              const found = await api<Annotation[]>(`/annotations?client_id=${encodeURIComponent(o.ref)}`)
              if (found[0]) { id = found[0].id as number; remember(o.ref, id) }
            }
            // still none: its create was refused (and its edits with it) — nothing left to change
            if (id != null) {
              const url = o.op === 'patch' ? `/annotations/${id}` : `/annotations/${id}/${o.op}`
              const saved = await api<Annotation>(url, o.op === 'patch'
                ? { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(o.body) }
                : { method: 'POST' })
              if (o.op !== 'delete') setItems(xs => xs.map(x => (x.id === saved.id || x.id === o.ref ? { ...saved, client_id: x.client_id } : x)))
            }
          }
        } catch (e) {
          if (!transient(e)) {   // this change can't be saved: say why, go on
            setError((e as Error).message)
            if (o.op === 'create') {
              setItems(xs => xs.filter(x => x.id !== o.client_id))
              writeQ(readQ().filter(x => !('ref' in x && x.ref === o.client_id)))   // its later edits go with it
            }
          } else {
            setState('offline')
            if (e instanceof ApiError && (e.status === 401 || e.status === 403)) setError('登录过期了：刷新页面重新登录后，这些记录会自动保存（已存在本机）')
            return
          }
        }
        done(o.seq)
        q = readQ()
      }
      setState('saved')
    }) } finally { flushing.current = false }
  }, [])

  useEffect(() => {
    load().catch(() => setState('offline')).then(() => flush())
    const t = window.setInterval(() => { if (readQ().length) flush() }, 20000)
    const on = () => flush()
    window.addEventListener('online', on)
    return () => { window.clearInterval(t); window.removeEventListener('online', on) }
  }, [load, flush])

  const enqueue = (o: Op) => { writeQ([...readQ(), { ...o, seq: newId() }]); flush() }

  const create = useCallback((a: NewAnnotation): Annotation => {
    const client_id = newId()
    const body = { ...a, color: a.color ?? (a.kind === 'highlight' ? 'yellow' : null),
      ...(src.bookId != null ? { book_id: src.bookId } : { doc_path: src.docPath }) }
    const local = { ...fromBody(body, client_id), pending: true }
    setItems(xs => [...xs, local])
    enqueue({ op: 'create', client_id, body })
    return local
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  const update = useCallback((ref: number | string, p: AnnPatch) => {
    setItems(xs => xs.map(x => (is(x, ref) ? applyPatch(x, p) : x)))
    enqueue({ op: 'patch', ref, body: p })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const remove = useCallback((ref: number | string) => {
    setItems(xs => xs.filter(x => !is(x, ref)))
    enqueue({ op: 'delete', ref })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /** Undo a delete (the record comes back as it was; the server only ever soft-deletes). */
  const restore = useCallback((a: Annotation) => {
    // a record that never reached the server and is no longer queued has nothing to restore: make it again
    if (typeof a.id === 'string' && readIds()[a.id] == null && !readQ().some(o => o.op === 'create' && o.client_id === a.id)) return false
    setItems(xs => [...xs, a])
    enqueue({ op: 'restore', ref: typeof a.id === 'number' ? a.id : a.client_id ?? a.id })
    return true
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return { items, state, error, clearError: () => setError(null), create, update, remove, restore, reload: load }
}

const is = (x: Annotation, ref: number | string) => x.id === ref || x.client_id === ref

function fromBody(b: Record<string, any>, client_id: string): Annotation {
  return {
    id: client_id, client_id, book_id: b.book_id ?? null, doc_path: b.doc_path ?? null, kind: b.kind, color: b.color ?? null,
    anchor: b.anchor ?? {}, quote: b.quote ?? '', page: b.page ?? null, chapter_id: b.chapter_id ?? null,
    note: b.text ? { id: 0, body: b.text, version: 1, updated_at: '' } : null, tags: b.tags ?? [], status: 'active',
    resolved_at: null, version: 1, created_at: new Date().toISOString(),
  }
}

function applyPatch(a: Annotation, p: AnnPatch): Annotation {
  const n = { ...a }
  if (p.color) n.color = p.color
  if (p.kind) n.kind = p.kind
  if (p.tags) n.tags = p.tags
  if (p.resolved !== undefined) n.resolved_at = p.resolved ? new Date().toISOString() : null
  if (p.status) n.status = p.status
  if (p.text !== undefined) n.note = p.text.trim() ? { ...(a.note ?? { id: 0, version: 0, updated_at: '' }), body: p.text } : null
  return n
}
