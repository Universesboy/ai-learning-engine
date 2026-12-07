import { useRef, useState } from 'react'
import { api } from '../api'
import { useApi } from '../hooks'
import { Markdown } from '../components/Markdown'
import { ErrorBox, Icon, Skeleton } from '../components/ui'
import { DocAnnotator } from '../reader/DocAnnotator'

/** 原始文档: the Markdown files of the Claude「自我成长」project, read as they are (highlights and notes on them are
 *  kept apart and never change the files). Also used for the 周复盘 and 日志 documents until those become records. */

interface GrowthFile { path: string; title: string; section: string; size: number; mtime: number }
interface GrowthSection { key: string; label: string; files: GrowthFile[] }
export interface GrowthTree { sections: GrowthSection[]; count: number; updated: number | null }
interface GrowthDoc { path: string; title: string; section: string; text: string; mtime: number }

const fmtTime = (t: number) => new Date(t * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })

/** A relative link inside a note ("resources/marketing.md", "../growth-map.md#x") as a path in the growth folder. */
function resolveLink(from: string, href: string): string | null {
  if (/^[a-z][a-z0-9+.-]*:|^\/\/|^#/i.test(href)) return null
  let target = href.split('#')[0].split('?')[0]
  try { target = decodeURIComponent(target) } catch { /* a stray % stays as written */ }
  const parts = target.startsWith('/') ? [] : from.split('/').slice(0, -1)
  for (const p of target.split('/')) {
    if (p === '..') parts.pop()
    else if (p && p !== '.') parts.push(p)
  }
  return parts.join('/')
}

const isNote = (f: File) => {
  const parts = (f.webkitRelativePath || f.name).split('/')
  return /\.md$/i.test(f.name) && !parts.some(p => p.startsWith('.'))
}

export function Importer({ onDone, primary }: { onDone: (msg: string) => void; primary?: boolean }) {
  const files = useRef<HTMLInputElement>(null)
  const folder = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const send = async (list: FileList | null, wholeFolder = false) => {
    // a picked folder may hold images or editor files next to the notes: send only the notes
    const picked = Array.from(list ?? []).filter(f => !wholeFolder || isNote(f))
    if (!picked.length) { if (list?.length) setErr('这个文件夹里没有 .md 文件'); return }
    const fd = new FormData()
    // a picked folder carries each file's relative path, so projects/a.md keeps its folder
    for (const f of picked) fd.append('files', f, f.webkitRelativePath || f.name)
    setBusy(true); setErr(null)
    try {
      const r = await api<{ saved: string[]; skipped: number }>('/growth/import', { method: 'POST', body: fd })
      const left = r.skipped + (list?.length ?? 0) - picked.length
      onDone(`已导入 ${r.saved.length} 个文件` + (left ? `，跳过 ${left} 个（非 .md 或隐藏文件）` : ''))
    } catch (e: any) { setErr(e.message) } finally {
      setBusy(false)
      if (files.current) files.current.value = ''
      if (folder.current) folder.current.value = ''
    }
  }
  return (
    <div className="growth-import">
      <button className={`btn${primary ? ' primary' : ''}`} disabled={busy} onClick={() => files.current?.click()}>
        {Icon.upload}<span>{busy ? '正在导入……' : '导入文档'}</span>
      </button>
      <button className="btn ghost small growth-folder" disabled={busy} onClick={() => folder.current?.click()}>选择整个文件夹</button>
      <input ref={files} type="file" multiple accept=".md,.zip,text/markdown,application/zip" hidden onChange={e => send(e.target.files)} />
      <input ref={folder} type="file" multiple hidden onChange={e => send(e.target.files, true)}
        {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} />
      {err && <p className="error growth-err">{err}</p>}
    </div>
  )
}

function Doc({ path, onOpen, onMissing, onToast }: { path: string; onOpen: (p: string) => void; onMissing: (href: string) => void; onToast: (t: string) => void }) {
  const { data, error, loading, reload } = useApi<GrowthDoc>(`/growth/file?path=${encodeURIComponent(path)}`)
  const body = useRef<HTMLDivElement>(null)
  if (error) return <ErrorBox message={error} retry={reload} />
  if (!data || loading) return <Skeleton h={320} />
  const click = (e: React.MouseEvent) => {
    const a = (e.target as HTMLElement).closest('a')
    const href = a?.getAttribute('href')
    if (!href) return
    const target = resolveLink(data.path, href)
    if (/^https?:/i.test(href)) { e.preventDefault(); window.open(href, '_blank', 'noopener') }
    else if (target && /\.md$/i.test(target)) { e.preventDefault(); onOpen(target) }
    else if (target !== null && !href.startsWith('/')) { e.preventDefault(); onMissing(href) }  // a relative link to a folder or a non-note file; /app routes navigate as usual
  }
  return (
    <article className="panel growth-doc" onClick={click}>
      <p className="faint growth-meta">{data.path} · 更新于 {fmtTime(data.mtime)}</p>
      <DocAnnotator docPath={data.path} root={body} onToast={onToast} />
      <div ref={body}><Markdown text={data.text} /></div>
    </article>
  )
}

/** The documents of the given sections (all of them when `only` is absent), one open at a time. */
export function Docs({ tree, only, file, onFile, onToast, onImported, imports, emptyText }: {
  tree: GrowthTree; only?: string[]; file: string | null; onFile: (path: string) => void
  onToast: (t: string) => void; onImported: (msg: string) => void; imports: number; emptyText: string
}) {
  const sections = tree.sections.filter(s => s.files.length && (!only || only.includes(s.key)))
  const files = sections.flatMap(s => s.files)
  const current = files.find(f => f.path === file) ?? files[0]
  const open = (path: string) => {
    // a link may lead to a document outside this tab: the page opens it in 原始文档
    if (tree.sections.some(s => s.files.some(f => f.path === path))) { onFile(path); window.scrollTo({ top: 0 }) }
    else onToast(`还没有导入 ${path}`)
  }
  if (!files.length) return (
    <div className="empty growth-empty">
      <p>{emptyText}</p>
      {!only && <Importer onDone={onImported} primary />}
    </div>
  )
  return (
    <div>
      {files.length > 1 && (
        <div className="growth-files" role="group" aria-label="文档">
          {sections.map(s => s.files.map(f => (
            <button key={f.path} className="chip" aria-pressed={f.path === current.path} onClick={() => onFile(f.path)} title={f.path}>
              {sections.length > 1 && <span className="faint">{s.label} · </span>}{f.title}
            </button>
          )))}
        </div>
      )}
      <Doc key={`${current.path}:${imports}`} path={current.path} onOpen={open} onMissing={h => onToast(`这里只能打开 .md 笔记：${h}`)} onToast={onToast} />
      {!only && (
        <div className="row g-docs-foot">
          <Importer onDone={onImported} />
          {tree.updated && <span className="faint">共 {tree.count} 个文件，最近更新 {fmtTime(tree.updated)}</span>}
        </div>
      )}
    </div>
  )
}
