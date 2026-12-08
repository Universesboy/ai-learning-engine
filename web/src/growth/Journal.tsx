import { FormEvent, useEffect, useState } from 'react'
import { api, post } from '../api'
import { ErrorBox, Skeleton } from '../components/ui'
import { useSave } from './bits'
import { LinkEditor } from './Links'
import { GrowthLink, MyNote } from './model'
import { NoteItem } from './Reviews'
import type { TabProps } from './Roadmap'

export interface Entry extends MyNote { tags: string[]; links: GrowthLink[] }

/** Entries of one kind, re-read after every change; `q` is searched on the server (body, title and tags). */
export function useEntries(kind: 'journal' | 'weekly', q = '') {
  const [rows, setRows] = useState<Entry[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [n, setN] = useState(0)
  useEffect(() => {
    let live = true
    const t = setTimeout(() => api<Entry[]>(`/growth/journal?kind=${kind}&q=${encodeURIComponent(q.trim())}`)
      .then(r => { if (live) { setRows(r); setError(null) } }).catch(e => { if (live) setError(e.message) }), q ? 250 : 0)
    return () => { live = false; clearTimeout(t) }
  }, [kind, q, n])
  return { rows, error, reload: async () => setN(x => x + 1) }
}

/** A draft kept on this device until it is saved, so a lost connection or a reload does not lose it. */
export function useDraft(key: string) {
  const [text, setText] = useState(() => { try { return localStorage.getItem(key) ?? '' } catch { return '' } })
  useEffect(() => { try { text ? localStorage.setItem(key, text) : localStorage.removeItem(key) } catch { /* private mode */ } }, [key, text])
  return [text, setText] as const
}

export function EntryCard({ e, p, onChanged, hideTitle }: { e: Entry; p: TabProps; onChanged: () => Promise<void>; hideTitle?: boolean }) {
  const [links, setLinks] = useState(false)
  return (
    <div className="panel g-entry">
      <ul className="g-notes"><NoteItem n={hideTitle ? { ...e, title: null } : e} onChanged={onChanged} toast={p.toast} /></ul>
      {e.tags.length > 0 && <p className="g-entry-tags">{e.tags.map(t => <span key={t} className="chip">{t}</span>)}</p>}
      <div className="g-entry-links">
        {links ? <LinkEditor kind="note" id={e.id} links={e.links} data={p.data} onChanged={onChanged} />
          : <button className="btn small ghost" onClick={() => setLinks(true)}>{e.links.length ? `关联 ${e.links.length} 条：${e.links.map(l => l.title).filter(Boolean).join('、')}` : '关联到目标、能力或项目'}</button>}
      </div>
    </div>
  )
}

/** 成长日志: judgements, decisions, failures and methods in the learner's own words, newest first. */
export function Journal({ p }: { p: TabProps }) {
  const [q, setQ] = useState('')
  const { rows, error, reload } = useEntries('journal', q)
  const [title, setTitle] = useState('')
  const [tags, setTags] = useState('')
  const [body, setBody] = useDraft('growth-draft:journal')
  const { busy, error: saveErr, run } = useSave()
  const send = async (e: FormEvent) => {
    e.preventDefault()
    if (!body.trim()) return
    const ok = await run(async () => {
      await post('/growth/journal', { body, title: title.trim() || null, tags: tags.split(/[,，、\s]+/).filter(Boolean) })
      await reload()
    })
    if (ok) { setBody(''); setTitle(''); setTags(''); p.toast('已记下') }
  }
  return (
    <div>
      <form className="panel g-new g-form g-journal-form" onSubmit={send}>
        <label className="field"><span>写一条</span>
          <textarea className="textarea" value={body} onChange={e => setBody(e.target.value)} placeholder="一个判断、一次决策和理由、一次失败学到的、一个自己的方法" />
        </label>
        <div className="g-journal-meta">
          <input className="input" value={title} onChange={e => setTitle(e.target.value)} placeholder="标题（选填）" aria-label="标题" />
          <input className="input" value={tags} onChange={e => setTags(e.target.value)} placeholder="标签，用逗号隔开（选填）" aria-label="标签" />
        </div>
        {saveErr && <p className="error g-form-err" role="alert">{saveErr}</p>}
        <div className="row g-form-actions">
          <button className="btn primary" type="submit" disabled={busy || !body.trim()}>{busy ? '正在保存……' : '记下'}</button>
          {body && !busy && <span className="faint">草稿已存在这台设备上</span>}
        </div>
      </form>
      {(q || (rows?.length ?? 0) > 3) && (
        <div className="row g-toolbar"><input className="input g-search" type="search" placeholder="搜内容、标题、标签" aria-label="搜索日志" value={q} onChange={e => setQ(e.target.value)} /></div>
      )}
      {error ? <ErrorBox message={error} retry={reload} /> : !rows ? <Skeleton h={160} />
        : !rows.length ? <p className="empty">{q ? '没有找到。' : '还没有日志。这里只放你自己写的话，修改会留下旧版本。'}</p>
        : rows.map(e => <EntryCard key={`${e.id}:${e.version}`} e={e} p={p} onChanged={reload} />)}
    </div>
  )
}
