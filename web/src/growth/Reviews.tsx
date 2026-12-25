import { FormEvent, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, patch, post } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton } from '../components/ui'
import { EditForm, History, useSave } from './bits'
import '../reader.css'
import { AiPanel } from '../reader/AiPanel'
import { LinkEditor } from './Links'
import { Related, quoteHref } from './Related'
import { MyNote, ReviewDetail, ReviewRow, day, today } from './model'
import type { TabProps } from './Roadmap'
import { bookTitle } from '../title'

interface BookOption { id: number; title: string; author: string | null; source_type?: string | null }
const AI_TASK: Record<string, string> = { explain: '深度解读', summarize: '摘要', ask: '问答', analyze: '深度分析', critique: '批判性思考',
  extend: '延伸研究', apply: '联系我的实际', own_view: '帮我成观点', wrapup: '读完总结' }
const AI_STATUS: Record<string, string> = { running: '生成中', failed: '没生成成功', saved: '已保存', draft: '草稿' }

/** One of my notes or reflections. Editing saves a new version (the earlier words stay in the note's history);
 *  nothing but these buttons ever changes it. */
export function NoteItem({ n, onChanged, toast }: { n: MyNote; onChanged: () => Promise<void>; toast: (t: string) => void }) {
  const [edit, setEdit] = useState(false)
  const [body, setBody] = useState(n.body)
  const { busy, error, run } = useSave()
  const save = (e: FormEvent) => {
    e.preventDefault()
    if (!body.trim() || body === n.body) { setEdit(false); return }
    run(async () => { await patch(`/notes/${n.id}`, { body }); await onChanged(); setEdit(false); toast('已保存为新版本，旧版本保留') })
  }
  const remove = () => {
    if (!window.confirm('把这条移到回收站？可以在「回收站」里恢复。')) return
    run(async () => { await post(`/notes/${n.id}/delete`); await onChanged(); toast('已移到回收站') })
  }
  return (
    <li className="g-note">
      {n.title && <p className="g-note-title">{n.title}</p>}
      {edit ? (
        <form onSubmit={save}>
          <textarea className="textarea" value={body} onChange={e => setBody(e.target.value)} aria-label="修改内容" />
          {error && <p className="error" role="alert">{error}</p>}
          <div className="row g-form-actions">
            <button className="btn small primary" type="submit" disabled={busy}>{busy ? '正在保存……' : '保存'}</button>
            <button className="btn small ghost" type="button" disabled={busy} onClick={() => { setBody(n.body); setEdit(false) }}>取消</button>
          </div>
        </form>
      ) : (
        <>
          <p className="g-pre">{n.body}</p>
          {error && <p className="error" role="alert">{error}</p>}
          <p className="faint g-note-meta">{day(n.updated_at)}{n.version > 1 && ` · 第 ${n.version} 版`}
            <button className="btn small ghost" onClick={() => setEdit(true)}>修改</button>
            <button className="btn small ghost g-danger" disabled={busy} onClick={remove}>删除</button></p>
        </>
      )}
    </li>
  )
}

function AddNote({ reviewId, kind, label, placeholder, onAdded }: { reviewId: number; kind: 'note' | 'reflection'; label: string; placeholder: string; onAdded: () => Promise<void> }) {
  const key = `growth-draft:${reviewId}:${kind}`  // an unsaved draft survives a reload or a lost connection
  const [body, setBody] = useState(() => { try { return localStorage.getItem(key) ?? '' } catch { return '' } })
  const { busy, error, run } = useSave()
  useEffect(() => { try { body ? localStorage.setItem(key, body) : localStorage.removeItem(key) } catch { /* private mode */ } }, [key, body])
  const send = async (e: FormEvent) => {
    e.preventDefault()
    if (!body.trim()) return
    if (await run(async () => { await post(`/growth/reviews/${reviewId}/notes`, { body, kind }); await onAdded() })) setBody('')
  }
  return (
    <form className="g-form" onSubmit={send}>
      <textarea className="textarea" aria-label={label} placeholder={placeholder} value={body} onChange={e => setBody(e.target.value)} />
      {error && <p className="error" role="alert">{error}</p>}
      <div className="row g-form-actions">
        <button className="btn small primary" type="submit" disabled={busy || !body.trim()}>{busy ? '正在保存……' : label}</button>
        {body && !busy && <span className="faint">草稿已存在这台设备上</span>}
      </div>
    </form>
  )
}

function Detail({ id, back, p }: { id: number; back: () => void; p: TabProps }) {
  const { data: r, error, reload } = useApi<ReviewDetail>(`/growth/reviews/${id}`)
  const [mode, setMode] = useState<'view' | 'edit' | 'history'>('view')
  const { busy, error: flagErr, run } = useSave()
  if (error) return <div className="g-review"><button className="btn small ghost" onClick={back}>← 全部阅读复盘</button><ErrorBox message={error} retry={reload} /></div>
  if (!r) return <Skeleton h={320} />
  const changed = async () => { await reload(); await p.reload() }
  const other = r.ai.filter(a => a.task !== 'note_check')   // the reader's own AI runs on this source
  return (
    <div className="g-review">
      <button className="btn small ghost" onClick={back}>← 全部阅读复盘</button>
      <header className="g-review-head">
        <h2>{bookTitle(r.source_title)}</h2>
        <p className="faint">{[r.source?.author, r.domain, r.topic, r.read_on && `${day(r.read_on)} 读`, r.status === 'reading' ? '在读' : '读完'].filter(Boolean).join(' · ')}</p>
        <div className="row g-actions">
          <button className="btn small" onClick={() => setMode(m => m === 'edit' ? 'view' : 'edit')}>{mode === 'edit' ? '收起' : '编辑信息'}</button>
          <button className="btn small ghost" onClick={() => setMode(m => m === 'history' ? 'view' : 'history')}>修改历史</button>
          <button className="btn small ghost g-danger" disabled={busy} onClick={() => {
            if (window.confirm('把这篇阅读复盘移到回收站？原文、我的笔记和划线都保留。')) run(async () => { await post(`/growth/review/${r.id}/delete`, { on: true }); await p.reload(); back() })
          }}>删除</button>
        </div>
        {flagErr && <p className="error" role="alert">{flagErr}</p>}
        {mode === 'edit' && (
          <EditForm edit submit="保存" onCancel={() => setMode('view')} initial={r as unknown as Record<string, unknown>}
            fields={[{ key: 'read_on', label: '阅读日期', type: 'date' }, { key: 'domain', label: '领域', placeholder: '例如 Marketing' },
              { key: 'topic', label: '核心主题' }, { key: 'status', label: '状态', type: 'select', options: [['reading', '在读'], ['done', '读完']] }]}
            onSave={async c => { await patch(`/growth/reviews/${r.id}`, c); await changed(); setMode('view') }} />
        )}
        {mode === 'history' && <History entity="review" id={r.id} />}
      </header>

      <section className="panel g-part g-part-source">
        <div className="panel-head"><h3>原文</h3><span className="faint">来源内容，不会被改动</span></div>
        {r.source ? (
          <>
            <p>{r.source.title}{r.source.author && <span className="muted"> · {r.source.author}</span>}</p>
            <div className="row g-actions">
              <Link className="btn small" to={`/read/${r.source.id}`}>打开原文阅读、划线</Link>
              {r.source.external_url && /^https?:/i.test(r.source.external_url) && <a className="btn small ghost" href={r.source.external_url} target="_blank" rel="noopener noreferrer">原始链接</a>}
            </div>
            {r.highlights.length > 0 ? (
              <ul className="g-quotes">
                {r.highlights.map(h => (
                  <li key={h.id}><blockquote>{h.quote || '（没有摘录文字）'}</blockquote>
                    <span className="faint">{h.page ? `第 ${h.page} 页` : '没有记录位置'} · {day(h.created_at)}
                      {h.page && r.source ? <> · <Link to={quoteHref(r.source.id, h.page, h.quote)} state={{ back: true }}>在原文里打开</Link></> : null}</span></li>
                ))}
              </ul>
            ) : <p className="faint">还没有划线或摘录。在原文里选中文字就能划线、摘录、提问。</p>}
          </>
        ) : <p className="faint">原文已经不在书架上了。你的笔记和思考都还在。</p>}
      </section>

      <section className="panel g-part g-part-mine">
        <div className="panel-head"><h3>我的笔记</h3><span className="faint">只有你能改</span></div>
        {r.my_notes.length ? <ul className="g-notes">{r.my_notes.map(n => <NoteItem key={`${n.id}:${n.version}`} n={n} onChanged={changed} toast={p.toast} />)}</ul>
          : <p className="faint">还没有笔记。用自己的话写下这篇讲了什么。</p>}
        <AddNote reviewId={r.id} kind="note" label="记一条笔记" placeholder="用自己的话：核心观点、框架、例子" onAdded={changed} />
      </section>

      <section className="panel g-part g-part-mine">
        <div className="panel-head"><h3>我的思考</h3><span className="faint">只有你能改</span></div>
        {r.my_reflections.length ? <ul className="g-notes">{r.my_reflections.map(n => <NoteItem key={`${n.id}:${n.version}`} n={n} onChanged={changed} toast={p.toast} />)}</ul>
          : <p className="faint">还没有思考。同意什么、怀疑什么、和自己的产品有什么关系、打算怎么用。</p>}
        <AddNote reviewId={r.id} kind="reflection" label="记一条思考" placeholder="我的判断、疑问、和 Coach Chalk 等产品的联系" onAdded={changed} />
      </section>

      <section className="panel g-part g-part-ai">
        <div className="panel-head"><h3>AI 的输出</h3><span className="faint">单独保存，不会写进你的笔记</span></div>
        {r.source ? (
          <div className="ann-host arch-wrapup g-ai-host">
            <AiPanel bookId={r.source.id} selection={null} inline noteCheck onClearSelection={() => {}} onClose={() => {}} />
          </div>
        ) : <p className="faint">原文已经不在书架上了，没法对照。</p>}
        {other.length > 0 && (
          <ul className="g-list">
            {other.map(a => <li key={a.id}><span className="g-list-main">{AI_TASK[a.task] ?? a.task}</span>
              <span className="faint">{day(a.created_at)} · {a.saved_at ? '已保存' : AI_STATUS[a.status] ?? a.status} · 在原文的 AI 助手里看</span></li>)}
          </ul>
        )}
      </section>

      <section className="panel g-part">
        <LinkEditor kind="review" id={r.id} links={r.links} data={p.data} onChanged={changed} />
      </section>
      <Related key={r.id} reviewId={r.id} onChanged={changed} toast={p.toast} />
    </div>
  )
}

function NewReview({ onCreated, onCancel }: { onCreated: (id: number, msg: string) => Promise<void>; onCancel: () => void }) {
  const [from, setFrom] = useState<'article' | 'shelf'>('article')
  const { data: books, error } = useApi<BookOption[]>(from === 'shelf' ? '/library' : null)
  const common = [{ key: 'read_on', label: '阅读日期', type: 'date' as const }, { key: 'domain', label: '领域', placeholder: '例如 Marketing、Offer Creation' },
    { key: 'topic', label: '核心主题', placeholder: '这篇主要讲什么' }]
  const create = async (c: Record<string, unknown>) => {
    if (from === 'shelf') c.book_id = Number(c.book_id)
    const r = await post<{ id: number; source_created: boolean }>('/growth/reviews', c)
    await onCreated(r.id, from === 'article' && !r.source_created ? '这篇文章以前存过，已接到原来那一份上' : '阅读复盘已创建')
  }
  return (
    <div className="panel g-new">
      <div className="seg" role="tablist" aria-label="来源">
        <button className={`seg-item${from === 'article' ? ' on' : ''}`} role="tab" aria-selected={from === 'article'} onClick={() => setFrom('article')}>一篇新文章</button>
        <button className={`seg-item${from === 'shelf' ? ' on' : ''}`} role="tab" aria-selected={from === 'shelf'} onClick={() => setFrom('shelf')}>书架上已有的</button>
      </div>
      {from === 'article' ? (
        <EditForm key="article" submit="创建阅读复盘" onCancel={onCancel} initial={{ read_on: today() }} onSave={create}
          fields={[{ key: 'title', label: '标题', required: true }, { key: 'url', label: '链接', placeholder: 'https://…（同一个链接不会存两份）' },
            { key: 'author', label: '作者' }, { key: 'text', label: '原文或摘录', type: 'area', hint: '贴上读到的原文，之后可以在上面划线。它作为来源保存，不算你的笔记。' }, ...common]} />
      ) : error ? <p className="error">{error}</p> : !books ? <p className="faint mt-3">正在读取书架……</p> : (
        <EditForm key="shelf" submit="创建阅读复盘" onCancel={onCancel} initial={{ read_on: today(), book_id: books[0]?.id ?? '' }} onSave={create}
          fields={[{ key: 'book_id', label: '来源', type: 'select', options: books.map(b => [String(b.id), bookTitle(b.title) + (b.author ? ` · ${b.author}` : '')] as [string, string]) }, ...common]} />
      )}
    </div>
  )
}

export function Reviews({ p, open, setOpen }: { p: TabProps; open: number | null; setOpen: (id: number | null) => void }) {
  const [adding, setAdding] = useState(false)
  const [q, setQ] = useState('')
  const [domain, setDomain] = useState('')
  const [found, setFound] = useState<ReviewRow[] | null>(null)
  const [searchErr, setSearchErr] = useState<string | null>(null)
  useEffect(() => {  // the search also looks inside my notes, so it runs on the server
    if (!q.trim()) { setFound(null); setSearchErr(null); return }
    let live = true
    const t = setTimeout(() => api<ReviewRow[]>(`/growth/reviews?q=${encodeURIComponent(q.trim())}`)
      .then(r => { if (live) { setFound(r); setSearchErr(null) } }).catch(e => { if (live) setSearchErr(e.message) }), 250)
    return () => { live = false; clearTimeout(t) }
  }, [q, p.data.reviews])
  if (open !== null) return <Detail key={open} id={open} back={() => setOpen(null)} p={p} />
  const all = p.data.reviews
  const domains = [...new Set(all.map(r => r.domain).filter(Boolean))] as string[]
  const picked = domains.includes(domain) ? domain : ''  // a filter whose last review moved to another domain is dropped
  const rows = (found ?? all).filter(r => !picked || r.domain === picked)
  return (
    <div>
      <div className="row g-toolbar">
        <button className="btn primary" onClick={() => setAdding(a => !a)}>{adding ? '收起' : '新建阅读复盘'}</button>
        {all.length > 0 && <input className="input g-search" type="search" placeholder="搜标题、主题、我的笔记" aria-label="搜索阅读复盘" value={q} onChange={e => setQ(e.target.value)} />}
      </div>
      {adding && <NewReview onCancel={() => setAdding(false)} onCreated={async (id, msg) => { await p.reload(); setAdding(false); p.toast(msg); setOpen(id) }} />}
      {domains.length > 1 && (
        <div className="chips g-domains" role="group" aria-label="按领域筛选">
          <button className={`chip${!picked ? ' on' : ''}`} onClick={() => setDomain('')}>全部</button>
          {domains.map(d => <button key={d} className={`chip${picked === d ? ' on' : ''}`} onClick={() => setDomain(d)}>{d}</button>)}
        </div>
      )}
      {searchErr && <p className="error">{searchErr}</p>}
      {!all.length ? (
        <p className="empty">还没有阅读复盘。读完一篇文章或一章书，在这里记下：原文（来源）、我的笔记、我的思考。三者分开保存，AI 的分析也单独放，不会改你写的内容。</p>
      ) : !rows.length ? <p className="empty">没有符合条件的阅读复盘。</p> : (
        <ul className="g-review-list">
          {rows.map(r => (
            <li key={r.id}>
              <button className="panel g-review-row" onClick={() => setOpen(r.id)}>
                <span className="g-list-main">{bookTitle(r.source_title)}</span>
                <span className="faint">{[r.author, r.domain, r.read_on && day(r.read_on)].filter(Boolean).join(' · ')}</span>
                <span className="faint">{r.notes} 条我的笔记和思考 · {r.highlights} 条划线{r.status === 'reading' && ' · 在读'}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
