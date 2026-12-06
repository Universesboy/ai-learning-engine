import { useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useApi } from '../hooks'
import { Markdown } from '../components/Markdown'
import { ErrorBox, Icon, Skeleton, Toast } from '../components/ui'
import { DocAnnotator } from '../reader/DocAnnotator'

interface GrowthFile { path: string; title: string; section: string; size: number; mtime: number }
interface GrowthSection { key: string; label: string; files: GrowthFile[] }
interface GrowthTree { sections: GrowthSection[]; count: number; updated: number | null }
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

function Importer({ onDone, primary }: { onDone: (msg: string) => void; primary?: boolean }) {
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
        {Icon.upload}<span>{busy ? '正在导入……' : '导入更新'}</span>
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

export default function Growth() {
  const { data, error, reload } = useApi<GrowthTree>('/growth')
  const [params, setParams] = useSearchParams()
  const [toast, setToast] = useState<string | null>(null)
  const [imports, setImports] = useState(0)  // remounts the open note, even when re-imported within the same second
  const imported = (msg: string) => { setToast(msg); setImports(n => n + 1); reload() }

  if (error) return <ErrorBox message={error} retry={reload} />
  if (!data) return <Skeleton h={320} />

  const head = (
    <div className="page-head">
      <div>
        <h1>个人成长</h1>
        <p className="muted">Growth Map、能力掌握度、实战项目和复盘。内容在 Claude 的「自我成长」项目里维护，这里查看，也可以选中文字划线、批注、记想法（记录单独保存，不改原文）。</p>
      </div>
      <div className="row">
        <Link className="btn small" to="/knowledge" title="书和成长文档里的所有划线、批注、想法，一起搜">我的阅读记录</Link>
        {data.count > 0 && <Importer onDone={imported} />}
      </div>
    </div>
  )

  if (data.count === 0) return (
    <div className="fade-in">
      {head}
      <div className="empty growth-empty">
        <p>还没有导入成长记录。把「自我成长」项目里的 <b>growth</b> 文件夹打包成 zip，或选中其中的 .md 文件，导入后这里会显示你的 Growth Map、能力、项目、资源、复盘、日志和知识关联。</p>
        <Importer onDone={imported} primary />
      </div>
      <Toast text={toast} onClose={() => setToast(null)} />
    </div>
  )

  const requested = params.get('file')
  const byPath = data.sections.find(s => s.files.some(f => f.path === requested))
  const tab = data.sections.find(s => s.key === params.get('tab')) ?? byPath ?? data.sections.find(s => s.files.length) ?? data.sections[0]
  const file = tab.files.find(f => f.path === requested) ?? tab.files[0]
  const go = (key: string, path?: string) => {
    const next = new URLSearchParams({ tab: key })
    if (path) next.set('file', path)
    setParams(next)
  }
  const open = (path: string) => {
    const s = data.sections.find(x => x.files.some(f => f.path === path))
    if (s) { go(s.key, path); window.scrollTo({ top: 0 }) } else setToast(`还没有导入 ${path}`)
  }

  return (
    <div className="fade-in">
      {head}
      <div className="tabs growth-tabs" role="tablist" aria-label="成长记录分组">
        {data.sections.map(s => (
          <button key={s.key} role="tab" className="tab" aria-selected={s.key === tab.key} onClick={() => go(s.key)}>
            {s.label}{s.files.length > 1 && <span className="growth-count">{s.files.length}</span>}
          </button>
        ))}
      </div>
      {tab.files.length > 1 && (
        <div className="growth-files" role="group" aria-label={`${tab.label}文件`}>
          {tab.files.map(f => (
            <button key={f.path} className="chip" aria-pressed={f.path === file?.path} onClick={() => go(tab.key, f.path)} title={f.path}>{f.title}</button>
          ))}
        </div>
      )}
      {file ? <Doc key={`${file.path}:${imports}`} path={file.path} onOpen={open} onMissing={h => setToast(`这里只能打开 .md 笔记：${h}`)} onToast={setToast} /> : (
        <div className="empty">「{tab.label}」还没有文件。下次导入 growth 文件夹时会一起出现。</div>
      )}
      {data.updated && <p className="faint growth-foot">共 {data.count} 个文件，最近更新 {fmtTime(data.updated)}</p>}
      <Toast text={toast} onClose={() => setToast(null)} />
    </div>
  )
}
