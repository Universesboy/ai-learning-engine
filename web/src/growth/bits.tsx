import { FormEvent, ReactNode, useEffect, useState } from 'react'
import { api } from '../api'
import { Change, FIELD_ZH, day } from './model'

/** true while the browser reports no connection (saving waits for it to come back). */
export function useOnline() {
  const [online, setOnline] = useState(() => navigator.onLine)
  useEffect(() => {
    const on = () => setOnline(true), off = () => setOnline(false)
    window.addEventListener('online', on); window.addEventListener('offline', off)
    return () => { window.removeEventListener('online', on); window.removeEventListener('offline', off) }
  }, [])
  return online
}

/** One save at a time, with its state: busy while it runs, the server's own words when it is refused. The request
 *  is always tried (a local server answers without a network); a failure while offline says so. */
export function useSave() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const run = async (fn: () => Promise<unknown>): Promise<boolean> => {
    if (busy) return false
    setBusy(true); setError(null)
    try { await fn(); return true } catch (e: any) {
      setError(navigator.onLine ? e.message : '网络断了，没有保存。内容还在这里，联网后再试')
      return false
    } finally { setBusy(false) }
  }
  return { busy, error, run, clear: () => setError(null) }
}

export interface FieldSpec {
  key: string; label: string; type?: 'text' | 'area' | 'date' | 'select' | 'number' | 'lines'
  options?: [string, string][]; required?: boolean; hint?: string; placeholder?: string
}
type Values = Record<string, string>

/** A small form: the fields given, a save button with its state, cancel. `lines` is one item per line (a list).
 *  For an edit, only the fields that changed are sent, so an untouched field is never rewritten. */
export function EditForm({ fields, initial, submit, onSave, onCancel, edit }: {
  fields: FieldSpec[]; initial?: Record<string, unknown>; submit: string; edit?: boolean
  onSave: (changes: Record<string, unknown>) => Promise<unknown>; onCancel?: () => void
}) {
  const start = (): Values => Object.fromEntries(fields.map(f => {
    const v = initial?.[f.key]
    return [f.key, Array.isArray(v) ? v.join('\n') : v == null ? '' : String(v)]
  }))
  const [v, setV] = useState<Values>(start)
  const { busy, error, run } = useSave()
  const set = (k: string, val: string) => setV(x => ({ ...x, [k]: val }))
  const send = async (e: FormEvent) => {
    e.preventDefault()
    const first = start()
    const out: Record<string, unknown> = {}
    for (const f of fields) {
      if (edit && v[f.key] === first[f.key]) continue
      const raw = v[f.key].trim()
      out[f.key] = f.type === 'lines' ? raw.split('\n').map(s => s.trim()).filter(Boolean)
        : f.type === 'number' ? (raw === '' ? 0 : Number(raw)) : raw === '' ? null : raw
    }
    if (edit && !Object.keys(out).length) { onCancel?.(); return }
    await run(() => onSave(out))
  }
  return (
    <form className="g-form" onSubmit={send}>
      {fields.map(f => (
        <label key={f.key} className="field">
          <span>{f.label}{f.required && <b className="g-req" aria-hidden="true"> *</b>}</span>
          {f.type === 'area' || f.type === 'lines'
            ? <textarea className="textarea" value={v[f.key]} required={f.required} placeholder={f.placeholder} onChange={e => set(f.key, e.target.value)} />
            : f.type === 'select'
              ? <select className="select" value={v[f.key]} onChange={e => set(f.key, e.target.value)}>{f.options!.map(([val, text]) => <option key={val} value={val}>{text}</option>)}</select>
              : <input className="input" type={f.type === 'date' ? 'date' : f.type === 'number' ? 'number' : 'text'} value={v[f.key]}
                  required={f.required} placeholder={f.placeholder} onChange={e => set(f.key, e.target.value)} />}
          {f.hint && <span className="faint">{f.hint}</span>}
        </label>
      ))}
      {error && <p className="error g-form-err" role="alert">{error}</p>}
      <div className="row g-form-actions">
        <button className="btn primary" type="submit" disabled={busy}>{busy ? '正在保存……' : submit}</button>
        {onCancel && <button className="btn ghost" type="button" disabled={busy} onClick={onCancel}>取消</button>}
      </div>
    </form>
  )
}

/** The seven mastery steps as a row of marks; an unassessed skill shows empty marks and says so (never level 0). */
export function LevelBar({ level, names }: { level: number | null; names: string[] }) {
  return (
    <span className="g-level" role="img" aria-label={level ? `${names[level - 1]}，第 ${level} 级，共 7 级` : '未评估'}>
      {names.map((n, i) => <i key={n} className={level && i < level ? 'on' : ''} />)}
    </span>
  )
}

/** Progress as a bar only when there is something to measure. */
export function ProgressBar({ ratio }: { ratio: number | null }) {
  if (ratio === null) return null
  return <div className="g-bar" aria-hidden="true"><i style={{ width: `${Math.round(ratio * 100)}%` }} /></div>
}

const ACTION_ZH: Record<string, string> = { create: '创建', update: '修改', archive: '归档', unarchive: '取消归档', delete: '删除', restore: '恢复' }

/** The change log of one record, loaded when opened. */
export function History({ entity, id }: { entity: string; id: number }) {
  const [rows, setRows] = useState<Change[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => { api<Change[]>(`/growth/${entity}/${id}/history`).then(setRows).catch(e => setErr(e.message)) }, [entity, id])
  if (err) return <p className="error">{err}</p>
  if (!rows) return <p className="faint">正在读取修改历史……</p>
  if (!rows.length) return <p className="faint">还没有修改记录。</p>
  return (
    <ol className="g-history">
      {rows.map((c, i) => (
        <li key={i}>
          <span className="faint">{day(c.created_at)}</span>
          <span>{ACTION_ZH[c.action] ?? c.action}{c.field && `「${FIELD_ZH[c.field] ?? c.field}」`}
            {c.action === 'update' && <>：<s className="faint">{c.old || '（空）'}</s> → {c.new || '（空）'}</>}</span>
        </li>
      ))}
    </ol>
  )
}

export function Section({ title, hint, action, children }: { title: string; hint?: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="g-section">
      <div className="panel-head"><div><h2>{title}</h2>{hint && <p className="faint">{hint}</p>}</div>{action}</div>
      {children}
    </section>
  )
}
