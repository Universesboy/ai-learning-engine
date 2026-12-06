import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, BookSummary, CATEGORIES, DOMAINS, fmtDate, patch, post } from '../api'
import { useApi } from '../hooks'
import { Cover, ErrorBox, Icon, RepairBanner, Skeleton, StatusMeter, Toast } from '../components/ui'

function AiState({ b }: { b: BookSummary }) {
  const j = b.job
  if (j && (j.status === 'queued' || j.status === 'running')) return <span className="ai-state"><span className="dot st-cannot_apply_yet pulse" />
    {j.stage === 'knowledge' ? `正在整理 ${j.chapters_done} / ${j.chapters_total} 章` : `正在处理：${j.stage_label}`}</span>
  if (j?.status === 'waiting') return <span className="ai-state"><span className="dot st-shaky" />结构已识别，等你确认整理（约 ${(j.estimate_usd ?? 0).toFixed(2)}）</span>
  if (j?.status === 'failed') return <span className="ai-state error"><span className="dot st-needs_relearning" />处理中断，打开查看</span>
  if (b.needs_repair) return <span className="ai-state"><span className="dot st-shaky" />{b.needs_repair} 章需要修复</span>
  if (b.ai_status === 'done') return <span className="ai-state"><span className="dot st-mastered" />AI 已整理全部 {b.chapters} 章</span>
  if (b.ai_status === 'partial') return <span className="ai-state"><span className="dot st-cannot_apply_yet" />已整理 {b.chapters_mapped} / {b.chapters} 章</span>
  return <span className="ai-state"><span className="dot st-not_started" />尚未整理</span>
}

const UNSORTED = '未分类'
const sorted = (b: BookSummary) => !!b.category && (CATEGORIES as readonly string[]).includes(b.category)

/** 划线 N · 笔记 N · 疑问 N: what the learner has written in this book, if anything */
function recordLine(b: BookSummary) {
  const c = b.records
  const parts = c ? [c.highlights && `划线 ${c.highlights}`, c.notes && `笔记 ${c.notes}`, c.questions && `疑问 ${c.questions}`].filter(Boolean) : []
  return parts.length ? ' · ' + parts.join(' · ') : ''
}

function BookCard({ b, onAccept }: { b: BookSummary; onAccept: (b: BookSummary, cat: string) => void }) {
  const sug = !sorted(b) ? b.category_suggestion : null
  const nav = useNavigate()
  const r = b.reading
  return (
    <Link to={`/library/${b.id}`} className="panel book">
      <div className="book-top">
        <Cover id={b.id} title={b.title} />
        <div className="book-meta">
          <h3>{b.title}</h3>
          <span className="faint">{b.author || (b.kind === 'collection' ? '合集' : '作者未填写')}，{b.chapters} 章，导入于 {fmtDate(b.created_at)}</span>
          {sug && (
            <span className="suggest" onClick={e => e.preventDefault()}>
              <span className="faint" title={sug.reason}>AI 建议归入「{sug.category}」</span>
              <button className="btn small" onClick={() => onAccept(b, sug.category)}>确认</button>
            </span>
          )}
          <AiState b={b} />
        </div>
      </div>
      <div className="book-stats">
        <div><b className="num">{b.concepts}</b>知识点</div>
        <div><b className="num">{b.mastered}</b>已掌握</div>
        <div><b className="num">{b.due}</b>待复习</div>
      </div>
      <div>
        <StatusMeter counts={{ mastered: b.mastered }} total={b.concepts} />
        <p className="faint mt-2">
          {b.started ? `已测试 ${b.started} 个知识点，${b.weak} 个薄弱` : '还没有开始测试'}
        </p>
      </div>
      {b.format && (
        <div className="book-read">
          <span className="faint">{r ? (r.finished_at ? '已读完' : `读到 ${Math.round(r.progression * 100)}%`) : '还没有读'}{recordLine(b)}</span>
          {r && !r.finished_at && <span className="read-bar" aria-hidden="true"><i style={{ width: `${Math.round(r.progression * 100)}%` }} /></span>}
          <button className="btn small" onClick={e => { e.preventDefault(); e.stopPropagation(); nav(`/read/${b.id}`, { state: { back: true } }) }}>
            {r && !r.finished_at ? '继续阅读' : '读原文'}
          </button>
        </div>
      )}
    </Link>
  )
}

function Upload({ onDone }: { onDone: (id: number, dup: boolean, collection: boolean) => void }) {
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [domain, setDomain] = useState('general')
  const send = async (f?: File) => {
    if (!f) return
    if (!/\.(pdf|epub|md|markdown|txt)$/i.test(f.name)) { setErr('支持 PDF、EPUB，以及 Markdown 或纯文本笔记（.md / .txt）'); return }
    setErr(null); setBusy(`正在上传「${f.name}」……`)
    const fd = new FormData(); fd.append('file', f)
    try {
      const r = await api<{ book_id: number; duplicate: boolean; append_to?: number | null }>(
        `/books?domain=${domain}&title=${encodeURIComponent(f.name.replace(/\.(pdf|epub|md|markdown|txt)$/i, ''))}`, { method: 'POST', body: fd })
      onDone(r.append_to ?? r.book_id, r.duplicate, !!r.append_to)
    } catch (e: any) { setErr(e.message) } finally { setBusy(null) }
  }
  return (
    <div
      className={`panel drop${over ? ' over' : ''}`}
      onDragOver={e => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
      onDrop={e => { e.preventDefault(); setOver(false); send(e.dataTransfer.files[0]) }}
    >
      <h3>导入书籍</h3>
      <p className="faint">把 PDF、EPUB 或 Markdown 笔记拖到这里，或选择文件。Markdown 按一级标题（# ）分章。上传后在后台识别章节，整理知识点前会先告诉你预计花费。同一个文件不会重复导入。文件名以合集前缀开头的（例如「X文章研读」）会自动追加到那个合集。</p>
      <select className="select" value={domain} onChange={e => setDomain(e.target.value)} aria-label="领域">
        {DOMAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
      <button className="btn" disabled={!!busy} onClick={() => input.current?.click()}>{Icon.upload}<span>选择文件</span></button>
      <input ref={input} type="file" accept="application/pdf,.epub,application/epub+zip,.md,.markdown,.txt,text/markdown,text/plain" hidden onChange={e => send(e.target.files?.[0])} />
      {busy && <p className="faint">{busy}</p>}
      {err && <p className="error" style={{ fontSize: 13 }}>{err}</p>}
    </div>
  )
}

export default function Library() {
  const { data, error, reload } = useApi<BookSummary[]>('/library')
  const [toast, setToast] = useState<string | null>(null)
  const [filter, setFilter] = useState<string>(() => { try { return localStorage.getItem('library.filter') || '全部' } catch { return '全部' } })
  const [busy, setBusy] = useState(false)
  const nav = useNavigate()
  const active = data?.some(b => b.job && (b.job.status === 'queued' || b.job.status === 'running'))
  useEffect(() => {
    if (!active) return
    const t = setInterval(reload, 3000)
    return () => clearInterval(t)
  }, [active, reload])
  const pick = (f: string) => { setFilter(f); try { localStorage.setItem('library.filter', f) } catch { /* private mode */ } }
  const groups = useMemo(() => {
    const by = new Map<string, BookSummary[]>()
    for (const c of [...CATEGORIES, UNSORTED]) by.set(c, [])
    for (const b of data ?? []) by.get(sorted(b) ? b.category! : UNSORTED)!.push(b)
    return [...by.entries()].filter(([, bs]) => bs.length)
  }, [data])
  const pending = (data ?? []).filter(b => !sorted(b) && b.category_suggestion)
  const unsuggested = (data ?? []).filter(b => !sorted(b) && !b.category_suggestion).length
  const accept = async (b: BookSummary, category: string) => {
    try { await patch(`/books/${b.id}`, { category }); reload() } catch (e: any) { setToast(e.message) }
  }
  const acceptAll = async () => {
    setBusy(true)
    try { for (const b of pending) await patch(`/books/${b.id}`, { category: b.category_suggestion!.category }); reload() }
    catch (e: any) { setToast(e.message) } finally { setBusy(false) }
  }
  const suggestAll = async () => {
    setBusy(true)
    try { await post('/library/category-suggestions'); reload() } catch (e: any) { setToast(e.message) } finally { setBusy(false) }
  }
  if (error) return <ErrorBox message={error} retry={reload} />
  const current = groups.some(([c]) => c === filter) ? filter : '全部'  // a saved filter whose shelf is now empty
  const shown = current === '全部' ? groups : groups.filter(([c]) => c === current)
  return (
    <div className="fade-in">
      <div className="page-head">
        <div><h1>知识库</h1><p className="muted">按分类整理的书架：每本书一个知识档案，记录结构、知识点、掌握情况和复习需求。</p></div>
      </div>
      <RepairBanner onDone={reload} />
      {!data ? <div className="grid books"><Skeleton h={210} /><Skeleton h={210} /></div> : (
        <>
          <div className="shelf-filter" role="toolbar" aria-label="按分类筛选">
            {[['全部', data.length] as const, ...groups.map(([c, bs]) => [c, bs.length] as const)].map(([c, n]) => (
              <button key={c} className="chip" aria-pressed={current === c} onClick={() => pick(c)}>{c}<span className="faint">{n}</span></button>
            ))}
          </div>
          {(pending.length > 0 || unsuggested > 0) && (
            <div className="panel shelf-hint">
              {pending.length > 0
                ? <span>{pending.length} 本书有 AI 分类建议，可以在书卡上逐本确认，或者一次全部采用。</span>
                : <span>{unsuggested} 本书还没有分类。AI 可以根据书名、目录和开头给出建议（每本约 $0.001），你确认后才会生效。</span>}
              <span className="spacer" />
              {unsuggested > 0 && <button className="btn small" disabled={busy} onClick={suggestAll}>为未分类的书生成建议</button>}
              {pending.length > 0 && <button className="btn small primary" disabled={busy} onClick={acceptAll}>全部采用</button>}
            </div>
          )}
          {shown.map(([cat, bs]) => (
            <section key={cat} className="shelf">
              <h2 className="shelf-title">{cat}<span className="faint">{bs.length} 本</span></h2>
              <div className="grid books">
                {bs.map(b => <BookCard key={b.id} b={b} onAccept={accept} />)}
              </div>
            </section>
          ))}
          <div className="grid books mt-5">
            <Upload onDone={(id, dup, coll) => {
              if (dup) setToast('这本书已经在知识库里了')
              else if (coll) setToast('已追加到合集，新文章会作为新章节出现')
              nav(`/library/${id}`)
            }} />
          </div>
        </>
      )}
      <Toast text={toast} onClose={() => setToast(null)} />
    </div>
  )
}
