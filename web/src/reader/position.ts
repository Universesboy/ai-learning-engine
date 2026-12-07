import { useCallback, useEffect, useRef } from 'react'
import { api } from '../api'
import { Locator, Relocation, SavedPosition } from './types'

/** Where the reader is, saved to the server 1.5 s after it stops moving and once more when the page is hidden
 *  or closed (a beacon). A copy stays on this device too, so a position reached offline is not lost: the next
 *  open compares the two and keeps the newer one. */

export function deviceLabel(): string {
  const ua = navigator.userAgent
  if (/iPhone/.test(ua)) return 'iPhone'
  if (/iPad|Macintosh/.test(ua) && 'ontouchend' in document) return 'iPad'
  if (/Android/.test(ua)) return 'Android'
  if (/Macintosh/.test(ua)) return 'Mac'
  if (/Windows/.test(ua)) return 'Windows 电脑'
  return '另一台设备'
}

interface Pending { locator: Locator; progression: number; chapter_id: number | null; client_time: string; device: string }
const localKey = (bookId: number) => `read-pos:${bookId}`

export function readLocalPosition(bookId: number): Pending | null {
  try { const raw = localStorage.getItem(localKey(bookId)); return raw ? JSON.parse(raw) : null } catch { return null }
}

/** The position to open at: the newer of the server's and this device's copy. */
export function pickStart(bookId: number, server: SavedPosition | null): { locator: Locator; fromDevice: string | null; client_time: string | null } | null {
  const local = readLocalPosition(bookId)
  const st = server?.client_time || (server ? server.updated_at.replace(' ', 'T') + 'Z' : '')
  if (local && (!server || local.client_time > st)) return { locator: local.locator, fromDevice: null, client_time: local.client_time }
  if (server) return { locator: server.locator, fromDevice: server.device, client_time: st }
  return null
}

export function usePositionSaver(bookId: number) {
  const pending = useRef<Pending | null>(null)
  const timer = useRef<number>()
  const lastSent = useRef<string>('')
  const send = useCallback((beacon = false) => {
    const p = pending.current
    if (!p) return
    const body = JSON.stringify(p)
    if (body === lastSent.current) return
    lastSent.current = body
    pending.current = null
    if (beacon && navigator.sendBeacon) {
      navigator.sendBeacon(`/api/books/${bookId}/position`, new Blob([body], { type: 'application/json' }))
      return
    }
    api(`/books/${bookId}/position`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body })
      .catch(() => { lastSent.current = ''; pending.current = pending.current ?? p })  // retried with the next move
  }, [bookId])

  const save = useCallback((r: Relocation) => {
    const p: Pending = { locator: r.locator, progression: r.progression, chapter_id: r.chapterId,
      client_time: new Date().toISOString(), device: deviceLabel() }
    pending.current = p
    try { localStorage.setItem(localKey(bookId), JSON.stringify(p)) } catch { /* private mode */ }
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => send(false), 1500)
  }, [bookId, send])

  useEffect(() => {
    const flush = () => { window.clearTimeout(timer.current); send(true) }
    const onVis = () => { if (document.visibilityState === 'hidden') flush() }
    const onOnline = () => send(false)
    window.addEventListener('pagehide', flush)
    document.addEventListener('visibilitychange', onVis)
    window.addEventListener('online', onOnline)
    return () => {
      flush()
      window.removeEventListener('pagehide', flush)
      document.removeEventListener('visibilitychange', onVis)
      window.removeEventListener('online', onOnline)
    }
  }, [send])

  /** The time of the last position this device saved (to tell a newer one from another device). */
  const lastLocalTime = () => readLocalPosition(bookId)?.client_time ?? ''
  return { save, lastLocalTime }
}
