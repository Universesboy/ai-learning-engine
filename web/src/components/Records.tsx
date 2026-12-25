import '../records.css'
import { Link } from 'react-router-dom'
import { Annotation, COLORS, KIND_LABEL } from '../reader/annotations'
import { bookTitle } from '../title'

/** A reading record outside the reader (我的知识库, 阅读档案): what was marked, what the learner wrote, and where. */

export type Record_ = Annotation & { id: number; match?: 'words' | 'meaning'; score?: number; near?: number; deleted_at?: string | null }

export interface ConceptHit { id: number; name: string; summary: string | null; book_id: number; book_title: string; score: number }

/** The place a record came from, opened where it is: the reader at its page (the quote highlighted), or the
 *  个人成长 document. */
export function recordHref(a: Pick<Record_, 'book_id' | 'doc_path' | 'quote' | 'page'>): string {
  if (a.doc_path) return `/growth?file=${encodeURIComponent(a.doc_path)}`
  const q = a.quote.replace(/\s+/g, ' ').trim().slice(0, 24)
  const p = new URLSearchParams()
  if (a.page) { p.set('page', String(a.page)); if (q) p.set('q', q) }
  return `/read/${a.book_id}${p.toString() ? `?${p}` : ''}`
}

export function archiveHref(a: Pick<Record_, 'book_id' | 'doc_path'>): string {
  return a.doc_path ? `/archive?doc=${encodeURIComponent(a.doc_path)}` : `/archive?book=${a.book_id}`
}

const colorCss = (c: string | null) => COLORS.find(x => x.id === c)?.css

export function RecordCard({ a, showSource = true, note }: { a: Record_; showSource?: boolean; note?: string }) {
  const css = colorCss(a.color)
  return (
    <article className="rec" style={css ? { borderLeftColor: css } : undefined}>
      <header className="rec-head">
        <span className={`rec-kind k-${a.kind}`}>{KIND_LABEL[a.kind]}{a.kind === 'question' && a.resolved_at ? ' · 已解决' : ''}</span>
        {showSource && <Link className="rec-src" to={archiveHref(a)} title="这本书/这篇文档的阅读档案">{bookTitle(a.source_title) || '未命名'}</Link>}
        {a.page ? <span className="faint">第 {a.page} 页</span> : null}
        {a.match === 'meaning' && <span className="rec-match" title="没有出现你搜的词，但意思相近">意思相近</span>}
        {note && <span className="faint">{note}</span>}
        <span className="spacer" />
        <span className="faint">{a.created_at?.slice(0, 10)}</span>
      </header>
      {a.quote && <blockquote className="rec-quote">{a.quote.length > 240 ? a.quote.slice(0, 240) + '…' : a.quote}</blockquote>}
      {a.note?.body && <p className="rec-note">{a.note.body}</p>}
      <footer className="rec-foot">
        {a.tags.map(t => <span key={t} className="rec-tag">#{t}</span>)}
        {a.status === 'orphaned' && <span className="faint" title="原文变了，找不到这段话；记录本身完好">原文位置未找到</span>}
        <span className="spacer" />
        <Link className="btn small ghost" to={recordHref(a)} state={{ back: true }}>{a.doc_path ? '打开文档' : '回到原文'}</Link>
      </footer>
    </article>
  )
}

export function ConceptChips({ items, title }: { items: ConceptHit[]; title: string }) {
  if (!items.length) return null
  return (
    <div className="rec-concepts">
      <span className="faint">{title}</span>
      {items.map(c => <Link key={c.id} className="chip" to={`/concept/${c.id}`} title={c.summary ?? ''}>{c.name}<span className="faint"> · {bookTitle(c.book_title)}</span></Link>)}
    </div>
  )
}
