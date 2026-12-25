import { bookTitle } from '../title'
import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, fmtDate } from '../api'
import { ErrorBox, Skeleton } from '../components/ui'
import { ConceptChips, ConceptHit, RecordCard, Record_ } from '../components/Records'
import { AnnKind, KIND_LABEL } from '../reader/annotations'
import { AiOutput } from '../reader/AiPanel'
import { AiPanel } from '../reader/AiPanel'
import '../reader.css'

const TYPE_LABEL: Record<string, string> = { fact: '原文事实', author: '作者观点', inference: '推论', hypothesis: '假设', question: '反问' }

/**
 * 阅读档案: one page per book or 个人成长 document. How far the reading got, every record grouped by chapter,
 * the questions still open, the tags used, and what it connects to elsewhere (records in other books that say
 * something close, knowledge points from any book).
 */

interface ArchiveData {
  book_id: number | null; doc_path: string | null
  source: { id?: number; title: string; author?: string | null; format?: string | null; doc_path?: string }
  reading: { progression: number; updated_at: string; finished_at: string | null; device: string | null } | null
  records: Record_[]
  chapters: { chapter_id: number | null; title: string | null; ids: number[] }[]
  stats: { kinds: Partial<Record<AnnKind, number>>; total: number; open_questions: number; first: string | null; last: string | null }
  tags: [string, number][]
  related: Record_[]
  concepts: ConceptHit[]
  semantic: boolean
  ai: AiOutput[]
}

const KINDS: AnnKind[] = ['highlight', 'comment', 'thought', 'question', 'favorite']

export default function ArchivePage() {
  const [params] = useSearchParams()
  const book = params.get('book'), doc = params.get('doc')
  const [d, setD] = useState<ArchiveData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)
  const [only, setOnly] = useState<AnnKind | 'open' | null>(null)
  const key = book ? `book_id=${encodeURIComponent(book)}` : doc ? `doc_path=${encodeURIComponent(doc)}` : ''
  useEffect(() => {
    if (!key) return
    let stale = false
    setD(null)
    api<ArchiveData>(`/archive?${key}`).then(r => { if (!stale) { setD(r); setError(null) } }).catch(e => { if (!stale) setError(e.message) })
    return () => { stale = true }
  }, [key, tick])

  if (!key) return <div className="empty">没有指明是哪本书或哪篇文档。<Link to="/knowledge" style={{ color: 'var(--accent)' }}>看全部阅读记录</Link></div>
  if (error) return <ErrorBox message={error} retry={() => setTick(t => t + 1)} />
  if (!d) return <Skeleton h={320} />
  const byId = new Map(d.records.map(a => [a.id, a]))
  const shows = (a: Record_) => !only || (only === 'open' ? a.kind === 'question' && !a.resolved_at : a.kind === only)
  const nearOf = (a: Record_) => (a.near != null ? byId.get(a.near) : undefined)
  const openHref = d.book_id != null ? `/read/${d.book_id}` : `/growth?file=${encodeURIComponent(d.doc_path ?? '')}`
  const exportHref = `/api/annotations/export.md?${key}`
  const r = d.reading
  // saved AI analyses show even before the first record
  const aiSaved = d.ai.length > 0 && (
      <div className="panel">
        <h3>AI 分析（你保存的）</h3>
        <div className="rec-list">{d.ai.map(o => (
          <article key={o.id} className="rec arch-ai">
            <header className="rec-head"><span className="rec-kind">{o.label}</span><span className="spacer" /><span className="faint">{o.created_at.slice(0, 10)}</span></header>
            {o.quote && <blockquote className="rec-quote">{o.quote.length > 120 ? o.quote.slice(0, 120) + '…' : o.quote}</blockquote>}
            {o.question && <p className="faint">问：{o.question}</p>}
            {o.result?.summary && <p className="rec-note"><b>{o.result.summary}</b></p>}
            <ul className="arch-ai-points">{o.result?.points.map((p, i) => (
              <li key={i}><span className="faint">[{TYPE_LABEL[p.type] ?? p.type}{p.verified ? '' : ' · 证据不足'}]</span> {p.text}</li>
            ))}</ul>
          </article>
        ))}</div>
      </div>
    )
  return (
    <div className="fade-in">
      <div className="page-head">
        <div>
          <p className="faint"><Link to="/knowledge">阅读记录</Link> / 阅读档案</p>
          <h1>{bookTitle(d.source.title)}</h1>
          <p className="muted">
            {d.doc_path ? '个人成长文档' : d.source.author || '作者未填写'}
            {r ? ` · ${r.finished_at ? `${fmtDate(r.finished_at)} 读完` : `读到 ${Math.round(r.progression * 100)}%`}，最近一次 ${fmtDate(r.updated_at)}${r.device ? `（${r.device}）` : ''}` : d.book_id != null ? ' · 还没有开始读' : ''}
          </p>
        </div>
        <div className="row">
          <Link className="btn primary small" to={openHref} state={{ back: true }}>{d.doc_path ? '打开文档' : r && !r.finished_at ? '继续阅读' : '阅读原文'}</Link>
          <a className="btn small" href={exportHref} download>导出 Markdown</a>
        </div>
      </div>

      <div className="figures wide">
        <div className="figure"><b className="num">{d.stats.total}</b><span className="faint">条记录</span></div>
        {KINDS.filter(k => d.stats.kinds[k]).map(k => <div key={k} className="figure"><b className="num">{d.stats.kinds[k]}</b><span className="faint">{KIND_LABEL[k]}</span></div>)}
        <div className="figure"><b className="num">{d.stats.open_questions}</b><span className="faint">疑问待解决</span></div>
      </div>
      {d.stats.first && <p className="faint mt-2">第一条记于 {fmtDate(d.stats.first)}，最近一条 {fmtDate(d.stats.last!)}。</p>}

      {!d.stats.total ? (
        <>
          <div className="empty mt-2">这里还没有记录。<Link to={openHref} state={{ back: true }} style={{ color: 'var(--accent)' }}>{d.doc_path ? '打开文档' : '打开原文'}</Link>，选中一段文字就能划线、写批注、记疑问。</div>
          {aiSaved && <div className="mt-2" style={{ maxWidth: 720 }}>{aiSaved}</div>}
        </>
      ) : (
        <div className="arch-grid">
          <section className="stack" aria-label="按章节的记录">
            <div className="chips" role="group" aria-label="只看">
              <button className={`chip${!only ? ' on' : ''}`} onClick={() => setOnly(null)}>全部</button>
              {KINDS.filter(k => d.stats.kinds[k]).map(k => <button key={k} className={`chip${only === k ? ' on' : ''}`} onClick={() => setOnly(o => o === k ? null : k)}>{KIND_LABEL[k]}</button>)}
              {!!d.stats.open_questions && <button className={`chip${only === 'open' ? ' on' : ''}`} onClick={() => setOnly(o => o === 'open' ? null : 'open')}>待解决的疑问</button>}
            </div>
            {d.chapters.map(g => {
              const items = g.ids.map(i => byId.get(i)!).filter(a => a && shows(a))
              if (!items.length) return null
              return (
                <div key={g.chapter_id ?? 'none'} className="arch-ch">
                  <h2 className="rec-h2">{g.title ?? (d.doc_path ? '本文' : '其他位置')}<span className="faint"> · {items.length} 条</span></h2>
                  <div className="rec-list">{items.map(a => <RecordCard key={a.id} a={a} showSource={false} />)}</div>
                </div>
              )
            })}
          </section>
          <aside className="stack arch-side" aria-label="联系">
            <div className="ann-host arch-wrapup">
              <AiPanel bookId={d.book_id ?? undefined} docPath={d.doc_path ?? undefined} selection={null} inline wrapup
                onClearSelection={() => {}} onClose={() => {}} />
            </div>
            {d.tags.length > 0 && (
              <div className="panel">
                <h3>标签</h3>
                <div className="chips">{d.tags.map(([t, n]) => <Link key={t} className="chip" to={`/knowledge?tag=${encodeURIComponent(t)}`}>#{t} {n}</Link>)}</div>
              </div>
            )}
            {d.concepts.length > 0 && (
              <div className="panel"><ConceptChips items={d.concepts} title="和这些记录相关的知识点（所有书）：" /></div>
            )}
            {aiSaved}
            <div className="panel">
              <h3>别处的相近记录</h3>
              {!d.semantic ? <p className="faint">意思相近的查找暂时不可用。</p>
                : !d.related.length ? <p className="faint">其他书和文档里还没有意思相近的记录。</p>
                : <div className="rec-list">{d.related.map(a => <RecordCard key={a.id} a={a}
                    note={nearOf(a) ? `接近本书的「${(nearOf(a)!.quote || nearOf(a)!.note?.body || '').slice(0, 14)}…」` : undefined} />)}</div>}
            </div>
          </aside>
        </div>
      )}
    </div>
  )
}
