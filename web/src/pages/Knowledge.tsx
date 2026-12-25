import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { ErrorBox, Skeleton } from '../components/ui'
import { ConceptChips, ConceptHit, RecordCard, Record_, archiveHref } from '../components/Records'
import { AnnKind, COLORS, KIND_LABEL } from '../reader/annotations'
import { useQueryText } from '../nav'
import { bookTitle } from '../title'

/**
 * 阅读记录: every highlight, comment, thought, question and favourite from the books and the 个人成长 documents,
 * in one place. Search by words or by a question in plain language; every result shows where it came from.
 */

interface Sources {
  sources: { book_id: number | null; doc_path: string | null; title: string; n: number; last: string }[]
  tags: { tag: string; n: number }[]
  kinds: Partial<Record<AnnKind, number>>
  open_questions: number
  total: number
}
interface Result { items: Record_[]; concepts: ConceptHit[]; semantic: boolean }

const KINDS: AnnKind[] = ['highlight', 'comment', 'thought', 'question', 'favorite']

export default function KnowledgePage() {
  const [params, setParams] = useSearchParams()
  const kind = params.get('kind') as AnnKind | 'open' | null
  const color = params.get('color')
  const tag = params.get('tag')
  const src = params.get('src')   // "b:3" or "d:resources/x.md"
  const [sources, setSources] = useState<Sources | null>(null)
  const [res, setRes] = useState<Result | null>(null)
  const [busy, setBusy] = useState(false)
  const [deeper, setDeeper] = useState(false)   // the word hits are shown, the ones close in meaning are on their way
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)

  // a filter chip toggles: tapping the one that is on turns it off
  const set = (k: string, v: string | null, toggle = true) => setParams(p => {
    const n = new URLSearchParams(p)
    if (v == null || (toggle && n.get(k) === v)) n.delete(k); else n.set(k, v)
    return n
  }, { replace: true })
  // the query typed stays in the address, so going back to this page keeps it
  const [q, setQ] = useQueryText(params.get('q') ?? '', v => set('q', v || null, false), 600)

  useEffect(() => { api<Sources>('/knowledge/sources').then(setSources).catch(e => setError(e.message)) }, [tick])

  const query = useMemo(() => {
    const p = new URLSearchParams()
    if (q.trim()) p.set('q', q.trim())
    if (kind === 'open') p.set('open_questions', 'true'); else if (kind) p.set('kind', kind)
    if (color) p.set('color', color)
    if (tag) p.set('tag', tag)
    if (src?.startsWith('b:')) p.set('book_id', src.slice(2))
    if (src?.startsWith('d:')) p.set('doc_path', src.slice(2))
    return p.toString()
  }, [q, kind, color, tag, src])

  useEffect(() => {
    let stale = false
    setBusy(true)
    setDeeper(false)
    const t = window.setTimeout(async () => {
      const ask = async (extra: string) => {
        try {
          const r = await api<Result>(`/knowledge/search?${query}${extra}`)
          if (!stale) { setRes(r); setError(null) }
        } catch (e: any) { if (!stale) setError(e.message) }
      }
      // the words answer at once; meaning needs a model that takes about 20 s to load after the app wakes
      await ask('&semantic=false')
      if (stale) return
      setBusy(false)
      if (!q.trim()) return
      setDeeper(true)
      await ask('')
      if (!stale) setDeeper(false)
    }, q.trim() ? 350 : 0)
    return () => { stale = true; window.clearTimeout(t) }
  }, [query, tick, q])

  if (error && !res) return <ErrorBox message={error} retry={() => setTick(t => t + 1)} />
  const words = res?.items.filter(a => a.match !== 'meaning') ?? []
  const meaning = res?.items.filter(a => a.match === 'meaning') ?? []
  const filtered = !!(q.trim() || kind || color || tag || src)
  const srcNow = sources?.sources.find(s => (s.book_id != null ? `b:${s.book_id}` : `d:${s.doc_path}`) === src)
  return (
    <div className="fade-in">
      <div className="page-head">
        <div>
          <h1>阅读记录</h1>
          <p className="muted">所有书和个人成长文档里的划线、批注、想法、疑问和收藏。可以搜词，也可以直接问一句「我在哪儿写过……」。</p>
        </div>
        <div className="row">
          <a className="btn small" href="/api/annotations/export.md" download="阅读记录.md">导出 Markdown</a>
          <a className="btn small ghost" href="/api/annotations/export.json" download="阅读记录.json">导出 JSON</a>
        </div>
      </div>
      <div className="stack">
        <input className="input" type="search" value={q} onChange={e => setQ(e.target.value)}
          placeholder="搜词，或问一句：我在哪儿写过第一性原理？" aria-label="搜索阅读记录" />
        <div className="chips" role="group" aria-label="类型">
          <button className={`chip${!kind ? ' on' : ''}`} onClick={() => set('kind', null)}>全部{sources ? ` ${sources.total}` : ''}</button>
          {KINDS.filter(k => sources?.kinds[k]).map(k => (
            <button key={k} className={`chip${kind === k ? ' on' : ''}`} onClick={() => set('kind', k)}>{KIND_LABEL[k]} {sources?.kinds[k]}</button>
          ))}
          {!!sources?.open_questions && <button className={`chip${kind === 'open' ? ' on' : ''}`} onClick={() => set('kind', 'open')}>待解决的疑问 {sources.open_questions}</button>}
          <span className="rec-colors" role="group" aria-label="颜色">
            {COLORS.map(c => <button key={c.id} className={`rec-dot${color === c.id ? ' on' : ''}`} style={{ background: c.css }}
              aria-label={`${c.label}色`} aria-pressed={color === c.id} title={`只看${c.label}色`} onClick={() => set('color', c.id)} />)}
          </span>
        </div>
        {sources && sources.sources.length > 1 && (
          <div className="row rec-filter">
            <select className="input" value={src ?? ''} onChange={e => set('src', e.target.value || null, false)} aria-label="来自哪本书或文档">
              <option value="">所有书和文档（{sources.sources.length}）</option>
              {sources.sources.map(s => {
                const v = s.book_id != null ? `b:${s.book_id}` : `d:${s.doc_path}`
                return <option key={v} value={v}>{s.doc_path ? '文档 · ' : ''}{bookTitle(s.title)}（{s.n}）</option>
              })}
            </select>
            {srcNow && <Link className="btn small" to={archiveHref(srcNow)}>看这本的阅读档案</Link>}
          </div>
        )}
        {!!sources?.tags.length && (
          <div className="chips" role="group" aria-label="标签">
            {sources.tags.slice(0, 30).map(t => <button key={t.tag} className={`chip${tag === t.tag ? ' on' : ''}`} onClick={() => set('tag', t.tag)}>#{t.tag} {t.n}</button>)}
          </div>
        )}
        {error && <p className="err" role="alert">{error}</p>}
        {!res ? <Skeleton h={240} /> : (
          <>
            {!!res.concepts.length && <ConceptChips items={res.concepts} title="书里讲到的相关知识点：" />}
            {q.trim() && <p className="faint" role="status">{busy ? '正在找……' : `找到 ${words.length} 条含这些字的记录${deeper ? '，还在找意思相近的……' : res.semantic ? `，${meaning.length} 条意思相近` : '（意思相近的搜索暂时不可用）'}`}</p>}
            {words.length > 0 && <div className="rec-list">{words.map(a => <RecordCard key={a.id} a={a} />)}</div>}
            {meaning.length > 0 && <>
              <h2 className="rec-h2">意思相近的记录</h2>
              <div className="rec-list">{meaning.map(a => <RecordCard key={a.id} a={a} />)}</div>
            </>}
            {!res.items.length && !busy && !deeper && <div className="empty">{filtered ? '没有符合条件的记录。' : <>还没有阅读记录。打开一本书，<Link to="/library" style={{ color: 'var(--accent)' }}>从知识库开始</Link>，选中一段文字就能划线、写批注。</>}</div>}
          </>
        )}
      </div>
    </div>
  )
}
