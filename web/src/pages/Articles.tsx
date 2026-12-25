import { FormEvent, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, patch, post, fmtDate, fmtDateTime } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton, Toast } from '../components/ui'
import { TASK_ZH } from '../growth/model'
import '../articles.css'
import { MoreRows, useQueryText, useRows } from '../nav'
import { SortOption, SortSelect, byText, byValue, useSort, useSorted } from '../sort'

type Status = 'pending' | 'unread' | 'reading' | 'read' | 'practiced'
interface Article {
  id: number; title: string; author: string | null; url: string | null; created_at: string
  kinds: string[]; lenses: string[]; published_on: string | null; collected_on: string | null
  conclusion: string | null; actions: string | null; source_check: string | null
  status: Status; status_label: string; read_at: string | null
  falsify: string | null; due_on: string | null; outcome: string | null; deleted_at?: string | null
  match?: string | null
  notion_url: string | null; origin_changed_at: string | null
  action_items: ActionItem[]
  records: { highlights: number; notes: number; questions: number } | null
  reading: { progression: number; finished_at: string | null } | null
}
const SORTS: SortOption<Article>[] = [
  { key: 'default', label: '默认（没读完的在前）' },
  { key: 'collected-new', label: '收录日期：新到旧', cmp: byValue(a => a.collected_on ?? a.created_at.slice(0, 10), 'desc') },
  { key: 'collected-old', label: '收录日期：旧到新', cmp: byValue(a => a.collected_on ?? a.created_at.slice(0, 10), 'asc') },
  { key: 'published-new', label: '发布日期：新到旧', cmp: byValue(a => a.published_on, 'desc') },
  { key: 'published-old', label: '发布日期：旧到新', cmp: byValue(a => a.published_on, 'asc') },
  { key: 'title', label: '标题：A 到 Z（中文按拼音）', cmp: byText(a => a.title) },
  { key: 'author', label: '作者：A 到 Z（中文按拼音）', cmp: byText(a => a.author) },
  { key: 'progress', label: '读到哪：多到少', cmp: byValue(a => a.reading?.progression || null, 'desc') },
]
interface ActionItem { key: string; text: string; task: { id: number; project_id: number; project: string; status: 'todo' | 'doing' | 'done' } | null }

/** The article's next steps, one by one. 变成任务 files one under a 个人成长 project: only on this click. */
function Actions({ a, onChanged, toast }: { a: Article; onChanged: () => void; toast: (t: string) => void }) {
  const [pick, setPick] = useState<string | null>(null)
  const [projects, setProjects] = useState<{ id: number; name: string }[] | null>(null)
  const [project, setProject] = useState('')
  const [busy, setBusy] = useState(false)
  const open = async (key: string) => {
    setPick(key)
    if (projects) return
    try {
      const d = await api<{ projects: { id: number; name: string }[] }>('/growth/data')
      setProjects(d.projects); if (d.projects[0]) setProject(String(d.projects[0].id))
    } catch (e: any) { toast(e.message); setPick(null) }
  }
  const make = async (key: string) => {
    setBusy(true)
    try { await post(`/articles/${a.id}/tasks`, { key, project_id: Number(project) }); setPick(null); onChanged(); toast('已变成任务，在个人成长的项目里能看到') }
    catch (e: any) { toast(e.message) } finally { setBusy(false) }
  }
  return (
    <div className="art-more"><b>行动建议</b>
      <ol className="art-actions">{a.action_items.map(it => (
        <li key={it.key}>
          <span>{it.text}</span>
          {it.task ? <Link className="art-task" to="/growth?tab=projects">已是任务 · {it.task.project}（{TASK_ZH[it.task.status]}）</Link>
            : pick !== it.key ? <button className="btn small ghost art-task" onClick={() => open(it.key)}>变成任务</button>
            : !projects ? <span className="faint" role="status">正在读取项目……</span>
            : projects.length === 0 ? <span className="faint">还没有项目。先到 <Link to="/growth?tab=projects">个人成长</Link> 建一个。</span>
            : (
              <span className="art-task-pick">
                <select value={project} onChange={e => setProject(e.target.value)} aria-label="放进哪个项目">{projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
                <button className="btn small primary" disabled={busy} onClick={() => make(it.key)}>放进这个项目</button>
                <button className="btn small ghost" onClick={() => setPick(null)}>取消</button>
              </span>
            )}
        </li>
      ))}</ol>
    </div>
  )
}

interface Listing {
  items: Article[]
  facets: { kinds: string[]; authors: string[]; status: Record<Status, number>; total: number; removed: number; due: number }
  status_labels: Record<Status, string>
  sync?: SyncState
}
interface SyncState { configured: boolean; running: boolean; last: { finished_at: string; added: number; filled: number; changed: number; skipped: number; error: string | null } | null }
interface ImportRow { title: string; author: string | null; url: string | null; chars: number; state: 'new' | 'exists' | 'invalid' | 'duplicate'; notes: string[] }
interface ImportReport { dry_run: boolean; total: number; new: number; exists: number; invalid: number; duplicate: number; items: ImportRow[] }

const STATE_ZH: Record<ImportRow['state'], string> = { new: '会新增', exists: '已经有了', invalid: '读不出来', duplicate: '重复' }
const ORDER: Status[] = ['unread', 'reading', 'read', 'practiced', 'pending']

function ArticleCard({ a, labels, onChanged, toast }: { a: Article; labels: Record<Status, string>; onChanged: () => void; toast: (t: string) => void }) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const set = async (status: Status) => {
    setBusy(true)
    try { await patch(`/articles/${a.id}`, { status }); onChanged() } catch (e: any) { toast(e.message) } finally { setBusy(false) }
  }
  const remove = async (on: boolean) => {
    setBusy(true)
    try { await post(`/articles/${a.id}/delete`, { on }); onChanged(); toast(on ? '已移出列表，正文、划线和笔记都还在，可以在页面底部放回来' : '已放回列表') }
    catch (e: any) { toast(e.message) } finally { setBusy(false) }
  }
  const r = a.records
  const marks = r ? [r.highlights && `${r.highlights} 处划线`, r.notes && `${r.notes} 条笔记`, r.questions && `${r.questions} 个疑问`].filter(Boolean).join(' · ') : ''
  const progress = a.reading && !a.reading.finished_at && a.reading.progression > 0.01 ? `读到 ${Math.round(a.reading.progression * 100)}%` : ''
  return (
    <article className={`panel art s-${a.status}`}>
      <div className="art-head">
        <Link className="art-title" to={`/read/${a.id}`} state={{ back: true }}>{a.title}</Link>
        <span className={`art-status s-${a.status}`}>{labels[a.status]}</span>
      </div>
      <p className="faint art-by">
        {a.author || '作者未填写'}
        {a.published_on && ` · 发布于 ${a.published_on}`}
        {a.collected_on ? ` · 收录于 ${a.collected_on}` : ` · 添加于 ${fmtDate(a.created_at)}`}
        {a.source_check && a.source_check !== '已读原文' && <span className="art-warn" title="这篇分析没有读到完整原文，结论要打折扣"> · {a.source_check}</span>}
      </p>
      {a.kinds.length > 0 && <p className="art-kinds">{a.kinds.map(k => <span key={k} className="art-kind">{k}</span>)}</p>}
      {a.origin_changed_at && (
        <p className="art-match">Notion 里这篇的正文改过了，这里还是原来的版本。
          {a.notion_url && <> <a href={a.notion_url} target="_blank" rel="noreferrer">在 Notion 打开</a></>}
          <button className="btn small ghost" disabled={busy} onClick={async () => { setBusy(true); try { await post(`/articles/${a.id}/seen-change`); onChanged() } catch (e: any) { toast(e.message) } finally { setBusy(false) } }}>知道了</button>
        </p>
      )}
      {a.match && <p className="art-match">正文里找到：{a.match}</p>}
      {a.conclusion && <p className={open ? 'art-sum' : 'art-sum clamp'}>{a.conclusion}</p>}
      {open && a.action_items.length > 0 && <Actions a={a} onChanged={onChanged} toast={toast} />}
      {open && a.falsify && <div className="art-more"><b>什么情况说明它错了</b><p>{a.falsify}{a.due_on && `（到期日 ${a.due_on}）`}{a.outcome && ` · 结果：${a.outcome}`}</p></div>}
      {open && a.lenses.length > 0 && <p className="faint">分析视角：{a.lenses.join('、')}</p>}
      {open && !a.deleted_at && <p><button className="btn small ghost art-remove" disabled={busy} onClick={() => remove(true)}>移出列表</button></p>}
      <div className="art-foot">
        <span className="faint">{[progress, marks].filter(Boolean).join(' · ')}</span>
        <span className="spacer" />
        {a.deleted_at && <button className="btn small" disabled={busy} onClick={() => remove(false)}>放回列表</button>}
        {!a.deleted_at && <button className="btn small ghost" aria-expanded={open} onClick={() => setOpen(o => !o)}>{open ? '收起' : '展开'}</button>}
        {a.url && <a className="btn small ghost" href={a.url} target="_blank" rel="noreferrer">原文</a>}
        <select className="art-select" value={a.status} disabled={busy} onChange={e => set(e.target.value as Status)} aria-label={`「${a.title}」的阅读状态`}>
          {ORDER.map(s => <option key={s} value={s}>{labels[s]}</option>)}
        </select>
        <Link className="btn small primary" to={`/read/${a.id}`} state={{ back: true }}>{a.reading ? '继续读' : '阅读'}</Link>
      </div>
    </article>
  )
}

/** Paste one article, or pick a file (a Notion export zip, .md, .txt, .json). A file is previewed first; nothing is
 *  imported until 确认导入 is pressed, and no model is called. */
function AddArticles({ onDone, toast }: { onDone: () => void; toast: (t: string) => void }) {
  const [mode, setMode] = useState<'none' | 'paste'>('none')
  const [f, setF] = useState({ title: '', url: '', author: '', text: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [file, setFile] = useState<File | null>(null)
  const [report, setReport] = useState<ImportReport | null>(null)
  const input = useRef<HTMLInputElement>(null)

  const send = async (picked: File, dry: boolean) => {
    setBusy(true); setError(null)
    try {
      const body = new FormData()
      body.append('file', picked)
      const r = await api<ImportReport>(`/articles/import?dry_run=${dry}`, { method: 'POST', body })
      if (dry) { setFile(picked); setReport(r) }
      else { setFile(null); setReport(null); onDone(); toast(`导入了 ${r.new} 篇，${r.exists} 篇之前就有`) }
    } catch (e: any) { setError(e.message) } finally { setBusy(false); if (input.current) input.current.value = '' }
  }
  const paste = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      const r = await post<Article & { created: boolean }>('/articles', { title: f.title, url: f.url.trim() || null, author: f.author.trim() || null, text: f.text })
      setF({ title: '', url: '', author: '', text: '' }); setMode('none'); onDone()
      toast(r.created ? '已添加，可以开始读了' : r.deleted_at ? '这篇之前添加过，后来从列表里移除了，所以这里看不到' : '这篇之前就有，没有重复添加')
    } catch (e: any) { setError(e.message) } finally { setBusy(false) }
  }
  return (
    <section className="panel art-add" id="add">
      <div className="art-add-head">
        <b>添加文章</b>
        <span className="spacer" />
        <button className="btn small" onClick={() => setMode(m => m === 'paste' ? 'none' : 'paste')}>粘贴一篇</button>
        <button className="btn small" disabled={busy} onClick={() => input.current?.click()}>从文件导入</button>
        <input ref={input} type="file" hidden accept=".zip,.md,.markdown,.txt,.json" onChange={e => { const p = e.target.files?.[0]; if (p) send(p, true) }} />
      </div>
      <p className="faint">文件可以是 Notion 导出的 zip（数据库 →「···」→ 导出 → Markdown 和 CSV）、单篇 .md / .txt。先给你看会导入什么，确认后才写入；同一篇不会导入两次，也不会调用 AI。</p>
      {error && <p className="error" role="alert">{error}</p>}
      {busy && <p className="faint" role="status">正在处理……</p>}
      {mode === 'paste' && (
        <form className="art-form" onSubmit={paste}>
          <label>标题<input required value={f.title} onChange={e => setF({ ...f, title: e.target.value })} /></label>
          <label>原文链接（可以不填）<input type="url" inputMode="url" placeholder="https://" value={f.url} onChange={e => setF({ ...f, url: e.target.value })} /></label>
          <label>作者（可以不填）<input value={f.author} onChange={e => setF({ ...f, author: e.target.value })} /></label>
          <label>正文（支持 Markdown）<textarea rows={8} value={f.text} onChange={e => setF({ ...f, text: e.target.value })} /></label>
          <div className="row"><button className="btn primary" disabled={busy || !f.title.trim()}>添加</button><button type="button" className="btn ghost" onClick={() => setMode('none')}>取消</button></div>
        </form>
      )}
      {report && file && (
        <div className="art-preview">
          <p><b>{file.name}</b>：共 {report.total} 篇，<b>会新增 {report.new} 篇</b>，{report.exists} 篇已经有了
            {report.duplicate > 0 && `，${report.duplicate} 篇在文件里重复`}{report.invalid > 0 && `，${report.invalid} 篇读不出来`}。</p>
          <div className="art-preview-list">
            <table>
              <thead><tr><th>标题</th><th>作者</th><th>正文</th><th>结果</th></tr></thead>
              <tbody>{report.items.map((r, i) => (
                <tr key={i} className={`st-${r.state}`}>
                  <td>{r.title || '（没有标题）'}{r.notes.length > 0 && <span className="faint">　{r.notes.join('；')}</span>}</td>
                  <td>{r.author ?? ''}</td><td className="num">{r.chars ? `${r.chars} 字` : '无'}</td><td>{STATE_ZH[r.state]}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          <div className="row">
            <button className="btn primary" disabled={busy || report.new + report.exists === 0} onClick={() => send(file, false)}>{report.new ? `确认导入 ${report.new} 篇` : report.exists ? '没有新文章，只补上空着的属性' : '没有可导入的'}</button>
            <button className="btn ghost" onClick={() => { setReport(null); setFile(null) }}>取消</button>
          </div>
        </div>
      )}
    </section>
  )
}

interface DueItem { id: number; title: string; falsify: string | null; due_on: string; conclusion: string | null }
const localDay = () => new Date().toLocaleDateString('sv')   // YYYY-MM-DD where the reader is

/** Predictions whose day has come: say how it turned out (and why, as a note of your own on the article). */
function DueList({ onChanged, toast }: { onChanged: () => void; toast: (t: string) => void }) {
  const { data, reload } = useApi<{ items: DueItem[] }>(`/articles/due?today=${localDay()}`)
  const [why, setWhy] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState(false)
  if (!data?.items.length) return null
  const settle = async (a: DueItem, outcome: string) => {
    setBusy(true)
    try {
      await patch(`/articles/${a.id}`, { outcome })
      const note = (why[a.id] ?? '').trim()
      let saved = true
      if (note) await post('/notes', { body: `预测结果：${outcome}。${note}`, book_id: a.id }).catch(() => { saved = false })
      toast(saved ? `记下了：${outcome}` : `结果记下了（${outcome}），但那句说明没存上，可以到文章里补一条笔记`)
      reload(); onChanged()
    } catch (e: any) { toast(e.message) } finally { setBusy(false) }
  }
  return (
    <section className="panel art-due" aria-label="该验证的预测">
      <b>该验证了：{data.items.length} 篇文章的预测到期了</b>
      {data.items.map(a => (
        <div key={a.id} className="art-due-item">
          <Link className="art-title" to={`/read/${a.id}`} state={{ back: true }}>{a.title}</Link>
          <p className="faint">到期日 {a.due_on}</p>
          {a.falsify && <p className="art-sum">当时写的判断标准：{a.falsify}</p>}
          <input value={why[a.id] ?? ''} onChange={e => setWhy({ ...why, [a.id]: e.target.value })} placeholder="一句话说明（可以不填，会记成这篇文章的笔记）" aria-label={`「${a.title}」的结果说明`} />
          <div className="row" role="group" aria-label={`「${a.title}」的预测结果`}>
            {['应验', '证伪', '到期未决'].map(o => <button key={o} className="btn small" disabled={busy} onClick={() => settle(a, o)}>{o}</button>)}
          </div>
        </div>
      ))}
    </section>
  )
}

/** Notion → here. Runs by itself when this page is opened and the last sync is some hours old; 立即同步 runs it now. */
function SyncLine({ sync, onChanged, toast }: { sync: SyncState; onChanged: () => void; toast: (t: string) => void }) {
  const [running, setRunning] = useState(sync.running)
  useEffect(() => { setRunning(sync.running) }, [sync.running])
  useEffect(() => {                       // while a sync runs, look again every few seconds, then reload the list
    if (!running) return
    const t = window.setInterval(async () => {
      try { const s = await api<SyncState>('/articles/sync'); if (!s.running) { setRunning(false); onChanged() } } catch { /* next tick */ }
    }, 4000)
    return () => window.clearInterval(t)
  }, [running, onChanged])
  if (!sync.configured) return null
  const now = async () => {
    try { await post('/articles/sync'); setRunning(true) } catch (e: any) { toast(e.message) }
  }
  const l = sync.last
  return (
    <p className="faint art-sync" role="status">
      {running ? '正在从 Notion 同步……'
        : !l ? 'Notion 同步：还没有同步过'
        : l.error ? <span className="art-warn">Notion 同步没成功：{l.error}</span>
        : `Notion 同步：上次 ${fmtDateTime(l.finished_at)}，新增 ${l.added} 篇${l.filled ? `，补全 ${l.filled} 篇的属性` : ''}${l.changed ? `，${l.changed} 篇在 Notion 改过正文` : ''}${l.skipped ? `，${l.skipped} 页没读成` : ''}`}
      {!running && <button className="btn small ghost" onClick={now}>立即同步</button>}
    </p>
  )
}

const NONE: Article[] = []

/** One person is written many ways ("Addy Osmani (@addyosmani)", "Addy Osmani（……工程师）"): the filter goes by the
 *  name in front of the brackets or the handle. */
const authorName = (a: string) => a.split(/[（(；;｜|]|\s@|，|, /)[0].trim() || a.trim()

export default function Articles() {
  // the filters live in the address, so coming back from an article keeps them
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? '', kind = params.get('kind') ?? '', author = params.get('author') ?? ''
  const asked = params.get('status') as Status | null
  const status: '' | Status = asked && ORDER.includes(asked) ? asked : ''
  const put = (ch: Record<string, string>) => setParams(p => { const n = new URLSearchParams(p); for (const [k, v] of Object.entries(ch)) if (v) n.set(k, v); else n.delete(k); return n }, { replace: true })
  const [typed, setTyped] = useQueryText(q, v => put({ q: v }))
  const [adding, setAdding] = useState(false)
  const [toast, setToast] = useState<string | null>(null)
  const [removed, setRemoved] = useState(false)
  const clear = () => { setTyped(''); put({ q: '', kind: '', author: '', status: '' }) }
  const query = useMemo(() => {
    const p = new URLSearchParams()
    if (q) p.set('q', q)
    if (kind) p.set('kind', kind)
    if (status) p.set('status', status)
    if (removed) p.set('deleted', 'true')
    p.set('today', localDay())
    return p.toString()
  }, [q, kind, status, removed])
  const { data, error, reload } = useApi<Listing>(`/articles?${query}`, { keep: true })
  // the list from before stays on screen while a new search loads
  const last = useRef<Listing | null>(null)
  if (data) last.current = data
  const d = data ?? last.current
  const sort = useSort('articles.sort', SORTS)
  const byAuthor = useMemo(() => (d?.items ?? NONE).filter(a => !author || authorName(a.author ?? '') === author), [d, author])
  const items = useSorted(byAuthor, sort.option)
  const authors = useMemo(() => Array.from(new Set((d?.facets.authors ?? []).map(authorName))), [d])
  const rows = useRows(items.length, 25)
  if (error && !d) return <ErrorBox message={error} retry={reload} />
  const filtered = !!(q || kind || author || status)
  return (
    <div className="fade-in articles">
      <div className="page-head">
        <div><h1>{removed ? '移出列表的文章' : '文章'}</h1><p className="muted">{removed ? '这些文章不在列表里了，正文、划线和笔记都还在，随时可以放回去。' : '一篇一条记录：像读书一样阅读、划线、写笔记、问 AI，读完标成已读。'}</p></div>
        {d && !removed && <button className="btn" aria-expanded={adding} onClick={() => setAdding(o => !o)}>{adding ? '收起' : '＋ 添加文章'}</button>}
      </div>
      {error && d && <p className="error" role="alert">没能刷新列表：{error} <button className="btn small" onClick={reload}>重试</button></p>}
      {!d ? <Skeleton h={160} /> : (
        <>
          {/* stays mounted: closing it must not throw away a half-written article */}
          <div hidden={removed || !adding}><AddArticles onDone={reload} toast={setToast} /></div>
          {!removed && d.facets.due > 0 && <DueList key={d.facets.due} onChanged={reload} toast={setToast} />}
          {!removed && d.sync && <SyncLine sync={d.sync} onChanged={reload} toast={setToast} />}
          <div className="art-tools">
            <input className="art-search" type="search" value={typed} onChange={e => setTyped(e.target.value)} placeholder="搜标题、作者、结论和正文" aria-label="搜索文章" />
            <div className="chips" role="toolbar" aria-label="按阅读状态筛选">
              <button className={`chip${status === '' ? ' on' : ''}`} onClick={() => put({ status: '' })}>全部 {d.facets.total}</button>
              {ORDER.filter(s => d.facets.status[s] > 0).map(s => (
                <button key={s} className={`chip${status === s ? ' on' : ''}`} onClick={() => put({ status: status === s ? '' : s })}>{d.status_labels[s]} {d.facets.status[s]}</button>
              ))}
            </div>
            <div className="art-selects">
              {d.facets.kinds.length > 0 && (
                <select value={kind} onChange={e => put({ kind: e.target.value })} aria-label="按类型筛选">
                  <option value="">所有类型</option>{d.facets.kinds.map(k => <option key={k}>{k}</option>)}
                </select>
              )}
              {authors.length > 1 && (
                <select value={author} onChange={e => put({ author: e.target.value })} aria-label="按作者筛选">
                  <option value="">所有作者</option>{authors.map(k => <option key={k}>{k}</option>)}
                </select>
              )}
              {d.items.length > 1 && <SortSelect options={SORTS} value={sort.option.key} onChange={sort.pick} />}
              {filtered && <button className="btn small ghost" onClick={clear}>清除筛选</button>}
            </div>
          </div>
          {items.length === 0 && (
            <div className="empty">{filtered ? '没有符合条件的文章。' : removed ? '没有移出列表的文章。' : '还没有文章。可以粘贴一篇，或者把 Notion 导出的文章库一次导进来。'}</div>
          )}
          {filtered && items.length > 0 && <p className="faint art-count">找到 {items.length} 篇</p>}
          <div className="art-list">
            {items.slice(0, rows.count).map(a => <ArticleCard key={a.id} a={a} labels={d.status_labels} onChanged={reload} toast={setToast} />)}
          </div>
          <MoreRows rows={rows} total={items.length} unit="篇" />
          {(d.facets.removed > 0 || removed) && (
            <p className="art-removed"><button className="btn small ghost" onClick={() => { clear(); setRemoved(r => !r) }}>{removed ? '回到文章列表' : `看移出列表的 ${d.facets.removed} 篇`}</button></p>
          )}
        </>
      )}
      <Toast text={toast} onClose={() => setToast(null)} />
    </div>
  )
}
