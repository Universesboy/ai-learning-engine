import { Fragment, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api, ApiError } from '../api'
import { SourceType, fmtDuration, fmtTime, sourceLink } from '../media'
import { AnnKind, KIND_LABEL } from '../reader/annotations'
import { isSearchKey, registerSearch } from '../search'
import { bookTitle } from '../title'
import { AWAKE_EVENT } from '../wake'
import WakeBanner from './WakeBanner'
import { recordHref } from './Records'
import { Icon } from './ui'

/**
 * 全站搜索: one box over books, articles, episodes, concepts, own notes, and what is said inside them. Ctrl/⌘ K, the
 * search button on every page, or 更多 on a phone. Names answer first; places in the texts follow under them.
 */

/** q: the query in the spelling that finds these (simplified or as typed), for the link to the list */
interface Group<T> { items: T[]; total: number; q?: string }
interface Names {
  books: Group<{ id: number; title: string; author: string | null }>
  articles: Group<{ id: number; title: string; author: string | null }>
  episodes: Group<{ id: number; title: string; series: string | null; source_type: SourceType; published_at: string | null; duration_sec: number | null }>
  concepts: Group<{ id: number; name: string; summary: string | null; book_title: string }>
  records: Group<{ id: number; book_id: number | null; doc_path: string | null; source_title: string | null; kind: AnnKind; quote: string; page: number | null; text: string | null }>
  notes: Group<{ id: number; book_id: number | null; source_type: SourceType | 'book' | 'article' | null; book_title: string | null; source_title: string | null; t_start: number | null; body: string; quote: string | null }>
}
interface Texts {
  moments: { book_id: number; title: string; source_type: SourceType; snippet: string; t_start: number }[]
  passages: { book_id: number; title: string; source_type: string | null; snippet: string; page: number; hit: string; format: string | null }[]
}
interface Hit { id: string; to: string; icon: JSX.Element; title: string; sub?: string; time?: string; reader?: boolean; again?: boolean }
interface Section { key: string; label: string; hits: Hit[]; all?: { to: string; label: string } }
interface Page { to: string; label: string; icon: JSX.Element }

/** An answer and the query it is for; an older one stays on screen until the new one is here. */
interface Answer<T> { q: string; data: T }

function useAnswer<T>(path: string, q: string, wait: number, tick: number) {
  const [got, setGot] = useState<Answer<T> | null>(null)
  const [error, setError] = useState<{ q: string; message: string; waking: boolean } | null>(null)
  useEffect(() => {
    if (!q) { setGot(null); setError(null); return }
    const stop = new AbortController()
    const t = window.setTimeout(() => {
      api<T>(`${path}?q=${encodeURIComponent(q)}`, { signal: stop.signal })
        .then(data => { if (!stop.signal.aborted) { setGot({ q, data }); setError(null) } })
        .catch(e => { if (!stop.signal.aborted) setError({ q, message: e.message, waking: e instanceof ApiError && e.waking }) })
    }, wait)
    return () => { stop.abort(); window.clearTimeout(t) }
  }, [path, q, wait, tick])
  return { got, error, busy: !!q && got?.q !== q && error?.q !== q }
}

/** The words of the query, marked in a line of text. */
function Marked({ text, words }: { text: string; words: string[] }) {
  const parts = useMemo(() => {
    if (!words.length) return [text]
    const any = words.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
    return text.split(new RegExp(`(${any})`, 'gi'))
  }, [text, words])
  return <>{parts.map((p, i) => (i % 2 ? <mark key={i}>{p}</mark> : <Fragment key={i}>{p}</Fragment>))}</>
}

const join = (...parts: (string | null | undefined | false)[]) => parts.filter(Boolean).join(' · ')

function sections(q: string, pages: Page[], names: Names | undefined, texts: Texts | undefined): Section[] {
  const e = (g: Group<unknown>) => encodeURIComponent(g.q || q)
  const out: Section[] = []
  const add = (key: string, label: string, hits: Hit[], all?: Section['all']) => { if (hits.length) out.push({ key, label, hits, all }) }
  add('pages', '页面', pages.filter(p => !q || p.label.toLowerCase().includes(q.toLowerCase()))
    .map(p => ({ id: `p${p.to}`, to: p.to, icon: p.icon, title: p.label })))
  if (names) {
    const more = <T,>(g: Group<T>, to: string, unit: string) => g.total > g.items.length ? { to, label: `全部 ${g.total >= 200 ? '200+' : g.total} ${unit}` } : undefined
    add('books', '书', names.books.items.map(b => ({ id: `b${b.id}`, to: `/library/${b.id}`, icon: Icon.library, title: bookTitle(b.title), sub: b.author ?? undefined })))
    add('concepts', '知识点', names.concepts.items.map(c => ({ id: `c${c.id}`, to: `/concept/${c.id}`, icon: Icon.graph, title: c.name, sub: join(bookTitle(c.book_title), c.summary) })))
    add('articles', '文章', names.articles.items.map(a => ({ id: `a${a.id}`, to: `/read/${a.id}`, reader: true, icon: Icon.article, title: a.title, sub: a.author ?? undefined })),
      more(names.articles, `/articles?q=${e(names.articles)}`, '篇'))
    add('episodes', '节目', names.episodes.items.map(x => ({ id: `e${x.id}`, to: sourceLink(x.source_type, x.id), icon: x.source_type === 'video' ? Icon.video : Icon.podcast,
      title: x.title, sub: join(x.series, x.published_at, x.duration_sec ? fmtDuration(x.duration_sec) : null) })), more(names.episodes, `/media?q=${e(names.episodes)}`, '集'))
    add('notes', '我的想法', names.notes.items.map(n => ({ id: `n${n.id}`, icon: Icon.notes, title: n.body,
      to: n.book_id != null && n.t_start != null ? sourceLink(n.source_type, n.book_id, n.t_start) : `/notes?q=${e(names.notes)}`, again: n.t_start != null,
      sub: bookTitle(n.book_title ?? n.source_title) || undefined })), more(names.notes, `/notes?q=${e(names.notes)}`, '条'))
    add('records', '阅读记录', names.records.items.map(r => ({ id: `r${r.id}`, to: recordHref(r), reader: !r.doc_path, icon: Icon.records, title: r.text || r.quote,
      sub: join(KIND_LABEL[r.kind], bookTitle(r.source_title), r.text && r.quote) })), more(names.records, `/knowledge?q=${e(names.records)}`, '条'))
  }
  if (texts) {
    add('moments', '节目里说到', texts.moments.map(m => ({ id: `m${m.book_id}-${m.t_start}`, again: true, to: sourceLink(m.source_type, m.book_id, m.t_start), icon: Icon.media, title: m.title, sub: m.snippet, time: fmtTime(m.t_start) })))
    add('passages', '书和文章里写到', texts.passages.map(p => ({ id: `t${p.book_id}-${p.page}`, reader: !!p.format, icon: p.source_type === 'article' ? Icon.article : Icon.library, title: bookTitle(p.title), sub: p.snippet,
      to: p.format ? `/read/${p.book_id}?page=${p.page}${p.hit ? `&q=${encodeURIComponent(p.hit)}` : ''}` : `/library/${p.book_id}` })))
  }
  return out
}

export default function SearchPalette({ pages }: { pages: Page[] }) {
  const nav = useNavigate()
  const { pathname } = useLocation()
  const uid = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const [text, setText] = useState('')
  const [open, setOpen] = useState(false)
  const [at, setAt] = useState<string | null>(null)   // the chosen row by id: rows that arrive later do not move it
  const [tick, setTick] = useState(0)
  const q = open ? text.trim().replace(/\s+/g, ' ').slice(0, 100) : ''
  const names = useAnswer<Names>('/search', q, 120, tick)
  // a word of one or two characters is looked for by reading every passage: wait for a real pause in the typing
  const texts = useAnswer<Texts>('/search/text', [...q].length >= 2 ? q : '', q.split(' ').some(w => [...w].length < 3) ? 450 : 300, tick)

  const show = useCallback(() => {
    if (!dialog.current?.open) dialog.current?.showModal()
    setOpen(true)
    input.current?.focus()
    input.current?.select()      // the last search is still there: type over it, or go on with it
  }, [])
  const close = () => dialog.current?.close()

  useEffect(() => registerSearch(show), [show])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (isSearchKey(e)) { e.preventDefault(); show() } }
    const awake = () => setTick(t => t + 1)
    window.addEventListener('keydown', onKey)
    window.addEventListener(AWAKE_EVENT, awake)
    return () => { window.removeEventListener('keydown', onKey); window.removeEventListener(AWAKE_EVENT, awake) }
  }, [show])

  const words = useMemo(() => q.split(' ').filter(Boolean), [q])
  // rows of one query only: the last one's stay up until the first answer to this one, then all of them go
  const of = names.got?.q === q || texts.got?.q === q ? q : names.got?.q
  const old = !!q && of !== q
  const shown = useMemo(() => sections(q, pages, q && names.got?.q === of ? names.got?.data : undefined, q && texts.got?.q === of ? texts.got?.data : undefined),
    [q, of, pages, names.got, texts.got])
  const hits = shown.flatMap(s => s.hits)
  const current = hits.find(h => h.id === at) ?? hits[0]
  useEffect(() => { setAt(null); list.current?.scrollTo(0, 0) }, [q])

  const stateFor = (h: Hit) => (h.reader ? { back: true, find: Date.now() } : h.again ? { find: Date.now() } : undefined)
  const go = (h: Hit) => { close(); nav(h.to, { state: stateFor(h) }) }
  const move = (by: number) => {
    if (!hits.length) return
    const next = hits[(hits.indexOf(current) + by + hits.length) % hits.length]
    setAt(next.id)
    document.getElementById(`${uid}${next.id}`)?.scrollIntoView({ block: 'nearest' })
  }
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!isSearchKey(e.nativeEvent)) e.stopPropagation()       // not to the page behind (the reader turns pages with the arrows)
    if (e.nativeEvent.isComposing || e.keyCode === 229) return // Enter and arrows belong to the Chinese input method
    if (e.key === 'ArrowDown') { e.preventDefault(); move(1) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1) }
    else if (e.key === 'Enter' && e.target === input.current) { e.preventDefault(); if (current && (!old || current.id.startsWith('p/'))) go(current) }   // not a row of the query before
  }
  const error = names.error ?? texts.error
  const busy = names.busy || texts.busy

  return (
    <dialog ref={dialog} className="search-box" aria-label="搜索全部内容" onKeyDown={onKeyDown} onClose={() => setOpen(false)}
      onClick={e => { if (e.target === dialog.current) close() }}>
      <div className="sb-body">
        <div className="sb-head">
          {Icon.search}
          <input ref={input} type="search" value={text} onChange={e => setText(e.target.value)} placeholder="搜书、文章、节目、字幕、知识点、笔记" enterKeyHint="go"
            role="combobox" aria-expanded={hits.length > 0} aria-controls={`${uid}list`} aria-activedescendant={current ? `${uid}${current.id}` : undefined} aria-autocomplete="list"
            aria-label="搜索全部内容" autoComplete="off" autoCorrect="off" spellCheck={false} />
          <button className="btn small ghost" onClick={close}>关闭</button>
        </div>
        <div ref={list} className="sb-list">
          <div id={`${uid}list`} role="listbox" aria-label="搜索结果" className={old && names.got ? 'sb-old' : undefined}>
            {shown.map(s => (
              <div key={s.key} role="group" aria-labelledby={`${uid}${s.key}`}>
                <div className="sb-group"><span id={`${uid}${s.key}`}>{q || s.key !== 'pages' ? s.label : '去哪里'}</span>
                  {s.all && <Link to={s.all.to} onClick={close}>{s.all.label}</Link>}</div>
                {s.hits.map(h => (
                  <Link key={h.id} id={`${uid}${h.id}`} role="option" aria-selected={h === current} tabIndex={-1} className="sb-hit" to={h.to} state={stateFor(h)}
                    onMouseMove={() => { if (h !== current) setAt(h.id) }}
                    onClick={e => { if (!(e.metaKey || e.ctrlKey || e.shiftKey)) close() }}>
                    <span className="sb-icon">{h.icon}</span>
                    <span className="sb-text"><b><Marked text={h.title} words={words} /></b>{h.sub && <span className="faint"><Marked text={h.sub} words={words} /></span>}</span>
                    {h.time && <span className="time-chip">{h.time}</span>}
                  </Link>
                ))}
              </div>
            ))}
          </div>
          {error?.waking && pathname.startsWith('/read/') && <WakeBanner />}   {/* the reader has none of its own, and it is what notices the app is up */}
          <p className="sb-status faint" role="status">
            {error ? (error.waking ? '服务器正在唤醒，好了会自动接着搜。' : <>{error.message} <button className="btn small ghost" onClick={() => setTick(t => t + 1)}>再试一次</button></>)
              : busy ? (names.busy ? '正在找……' : '正在正文和字幕里找……')
              : q && !hits.length ? `没有找到「${q}」。换个短一点的词试试。`
              : q && [...q].length < 2 ? '再多打一个字，就能搜到正文和字幕里的内容。' : ''}
          </p>
        </div>
      </div>
    </dialog>
  )
}
