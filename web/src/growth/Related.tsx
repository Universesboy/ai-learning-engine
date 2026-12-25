import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, post } from '../api'
import { ErrorBox } from '../components/ui'
import { useSave } from './bits'
import { bookTitle } from '../title'

interface Unit { kind: 'note' | 'annotation'; id: number; label: string; text: string; page: number | null; book_id: number | null }
interface Item { review_id: number; source_title: string; score: number; mine: Unit; theirs: Unit }
interface Found { available: boolean; mine: number; others: number; min_score: number; items: Item[] }

/** Where a highlight sits in its source: the reader at that page with the quote searched for. */
export function quoteHref(bookId: number, page: number | null, quote: string | null): string {
  const p = new URLSearchParams()
  const q = (quote ?? '').replace(/\s+/g, ' ').trim().slice(0, 24)
  if (page) { p.set('page', String(page)); if (q) p.set('q', q) }
  return `/read/${bookId}${p.toString() ? `?${p}` : ''}`
}

function Side({ title, u }: { title: string; u: Unit }) {
  return (
    <div className="g-rel-side">
      <span className="faint">{title} · {u.label}{u.page ? ` · 第 ${u.page} 页` : ''}</span>
      <blockquote>{u.text}</blockquote>
      {u.kind === 'annotation' && u.book_id != null && u.page ? <Link className="g-rel-open" to={quoteHref(u.book_id, u.page, u.text)} state={{ back: true }}>在原文里打开</Link> : null}
    </div>
  )
}

/** 跨文章关联: other readings with a note or highlight close to one of this reading's. Looked up only when asked
 *  (the local model takes a moment); each one shows both texts, and nothing is linked until it is accepted. */
export function Related({ reviewId, onChanged, toast }: { reviewId: number; onChanged: () => Promise<void>; toast: (m: string) => void }) {
  const [found, setFound] = useState<Found | null>(null)
  const [loadErr, setLoadErr] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const { busy, error, run } = useSave()
  const look = async () => {
    setLoading(true); setLoadErr(null)
    try { setFound(await api<Found>(`/growth/reviews/${reviewId}/related`)) } catch (e: any) { setLoadErr(e.message) } finally { setLoading(false) }
  }
  const decide = (it: Item, action: 'accept' | 'dismiss') => run(async () => {
    await post(`/growth/reviews/${reviewId}/related`, { other_id: it.review_id, action,
      mine: { kind: it.mine.kind, id: it.mine.id }, theirs: { kind: it.theirs.kind, id: it.theirs.id } })
    setFound(f => f && { ...f, items: f.items.filter(x => x.review_id !== it.review_id) })
    if (action === 'accept') { await onChanged(); toast('已关联，依据写在关联里') }
  })
  return (
    <section className="panel g-part g-part-ai">
      <div className="panel-head"><h3>内容相近的阅读</h3><span className="faint">按文字相似度找，不是 AI 的结论；采纳才关联</span></div>
      {loadErr && <ErrorBox message={loadErr} retry={look} />}
      {!found && !loadErr && <p className="faint">拿这篇的笔记、思考和划线，和其他阅读复盘里的逐条比较。第一次查找可能要等十几秒。</p>}
      {found && !found.available && <p className="faint">现在用不了：本地的相似度模型没有加载成功。稍后再试，手动关联不受影响。</p>}
      {found?.available && found.items.length === 0 && (
        <p className="faint">{found.mine === 0 ? '这篇还没有笔记、思考或划线，没有东西可以比较。'
          : found.others === 0 ? '其他阅读复盘里还没有可以比较的笔记或划线。'
          : '没有找到足够相近的内容（已经关联或忽略过的不再出现）。'}</p>
      )}
      {found?.items.map(it => (
        <div key={it.review_id} className="g-rel">
          <div className="row g-rel-head">
            <Link className="g-list-main" to={`/growth?tab=reviews&review=${it.review_id}`}>{bookTitle(it.source_title)}</Link>
            <span className="faint">相似度 {it.score.toFixed(2)}（{found.min_score} 以上才显示）</span>
          </div>
          <div className="g-rel-pair">
            <Side title="这一篇" u={it.mine} />
            <Side title="那一篇" u={it.theirs} />
          </div>
          <div className="row g-form-actions">
            <button className="btn small primary" disabled={busy} onClick={() => decide(it, 'accept')}>采纳，关联这两篇</button>
            <button className="btn small ghost" disabled={busy} onClick={() => decide(it, 'dismiss')}>忽略，不再提示</button>
          </div>
        </div>
      ))}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="row g-form-actions">
        <button className="btn small" disabled={loading} onClick={look}>{loading ? '正在比较……' : found ? '重新查找' : '查找内容相近的阅读'}</button>
      </div>
    </section>
  )
}
