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

type Op =
  | { op: 'create'; client_id: string; body: Record<string, any> }
  | { op: 'patch'; ref: number | string; body: AnnPatch }
  | { op: 'delete'; ref: number | string }
  | { op: 'restore'; ref: number | string }

const QKEY = 'rd-ann-queue'
const readQ = (): Op[] => { try { return JSON.parse(localStorage.getItem(QKEY) || '[]') } catch { return [] } }
const writeQ = (q: Op[]) => { try { localStorage.setItem(QKEY, JSON.stringify(q)) } catch { /* private mode */ } }
const newId = () => `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`

export type SaveState = 'saved' | 'saving' | 'offline'

export function useAnnotations(src: { bookId?: number; docPath?: string }) {
  const [items, setItems] = useState<Annotation[]>([])
  const [state, setState] = useState<SaveState>('saved')
  const [error, setError] = useState<string | null>(null)
  const ids = useRef(new Map<string, number>())    // client_id → server id, for queued patches
  const flushing = useRef(false)
  const inflight = useRef<string | null>(null)       // the create being sent now: too late to fold changes into it
  const key = src.bookId != null ? `b${src.bookId}` : `d${src.docPath}`

  const load = useCallback(async () => {
    const list = await api<Annotation[]>(src.bookId != null ? `/books/${src.bookId}/annotations` : `/annotations?doc_path=${encodeURIComponent(src.docPath!)}`)
    // records still waiting in the queue are shown on top of what the server has
    const q = readQ()
    const waiting = q.filter((o): o is Extract<Op, { op: 'create' }> => o.op === 'create')
      .filter(o => (src.bookId != null ? o.body.book_id === src.bookId : o.body.doc_path === src.docPath))
      .map(o => ({ ...fromBody(o.body, o.client_id), pending: true }))
    setItems([...list, ...waiting.filter(w => !list.some(l => l.client_id === w.client_id))])
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  const flush = useCallback(async () => {
    if (flushing.current) return
    flushing.current = true
    try {
      let q = readQ()
      if (q.length) setState('saving')
      while (q.length) {
        const o = q[0]
        try {
          if (o.op === 'create') {
            inflight.current = o.client_id
            const saved = await api<Annotation>('/annotations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...o.body, client_id: o.client_id }) })
            ids.current.set(o.client_id, saved.id as number)
            setItems(xs => xs.map(x => (x.id === o.client_id ? { ...saved, client_id: o.client_id } : x)))
          } else {
            const id = typeof o.ref === 'string' ? ids.current.get(o.ref) : o.ref
            if (id == null) { q = q.slice(1); writeQ(q); continue }   // its create was refused: nothing to change
            const url = o.op === 'patch' ? `/annotations/${id}` : `/annotations/${id}/${o.op}`
            const saved = await api<Annotation>(url, o.op === 'patch'
              ? { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(o.body) }
              : { method: 'POST' })
            if (o.op !== 'delete') setItems(xs => xs.map(x => (x.id === saved.id ? { ...saved, client_id: x.client_id } : x)))
          }
        } catch (e) {
          if (e instanceof ApiError) {  // the server said no (bad input): drop it, say why, keep the rest going
            setError(e.message)
            if (o.op === 'create') setItems(xs => xs.filter(x => x.id !== o.client_id))
          } else { setState('offline'); return }       // network: keep it queued, try again later
        } finally { inflight.current = null }
        q = readQ().slice(1)
        writeQ(q)
      }
      setState('saved')
    } finally { flushing.current = false }
  }, [])

  useEffect(() => {
    load().catch(() => setState('offline')).then(() => flush())
    const t = window.setInterval(() => { if (readQ().length) flush() }, 20000)
    const on = () => flush()
    window.addEventListener('online', on)
    return () => { window.clearInterval(t); window.removeEventListener('online', on) }
  }, [load, flush])

  const enqueue = (o: Op) => { writeQ([...readQ(), o]); flush() }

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
    // a change to a record still waiting in the queue is folded into its create
    const q = readQ()
    const c = q.find(o => o.op === 'create' && o.client_id === ref && inflight.current !== ref) as Extract<Op, { op: 'create' }> | undefined
    if (c) { Object.assign(c.body, p); if (p.text !== undefined) c.body.text = p.text; writeQ(q); flush(); return }
    enqueue({ op: 'patch', ref, body: p })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const remove = useCallback((ref: number | string) => {
    setItems(xs => xs.filter(x => !is(x, ref)))
    const q = readQ()
    if (q.some(o => o.op === 'create' && o.client_id === ref) && inflight.current !== ref) { writeQ(q.filter(o => !(o.op === 'create' && o.client_id === ref) && !('ref' in o && o.ref === ref))); return }
    enqueue({ op: 'delete', ref })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /** Undo a delete (the record comes back as it was; the server only ever soft-deletes). */
  const restore = useCallback((a: Annotation) => {
    if (typeof a.id === 'string' && !ids.current.has(a.id)) return false
    setItems(xs => [...xs, a])
    enqueue({ op: 'restore', ref: a.id })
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
