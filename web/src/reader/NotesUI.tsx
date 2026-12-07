import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { AnnColor, AnnKind, Annotation, COLORS, KIND_LABEL, SaveState } from './annotations'

/**
 * The reader's note-taking surfaces: the bar that appears on a selection (or on a tapped record), the sheet
 * where a 批注 / 想法 / 疑问 is written (saved as you type), and the 本书记录 panel.
 */

const SAVE_LABEL: Record<SaveState, string> = { saved: '已保存', saving: '保存中…', offline: '离线：已存在本机，联网后自动同步' }

export function SaveBadge({ state }: { state: SaveState }) {
  return <span className={`rd-save ${state}`} role="status">{SAVE_LABEL[state]}</span>
}

export interface BarProps {
  rect: DOMRect
  docked: boolean                     // phones: a bar above the bottom edge, clear of the system's own menu
  current?: Annotation | null          // a tapped record: change its colour, open, delete
  onColor: (c: AnnColor) => void
  onKind: (k: AnnKind) => void
  onCopy: () => void
  onDelete?: () => void
  onOpen?: () => void
  onAskAi?: () => void                 // 问 AI about the selected passage
}

export function SelectionBar(p: BarProps) {
  const ref = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)
  useEffect(() => {
    if (p.docked) { setPos(null); return }
    const el = ref.current
    const w = el?.offsetWidth ?? 320, h = el?.offsetHeight ?? 44
    const left = Math.max(8, Math.min(window.innerWidth - w - 8, p.rect.left + p.rect.width / 2 - w / 2))
    const above = p.rect.top - h - 10
    const top = above > 56 ? above : p.rect.bottom + 10
    setPos({ left, top: Math.max(56, Math.min(window.innerHeight - h - 8, top)) })   // a selection scrolled off: keep the bar on screen
  }, [p.rect, p.docked])
  const cur = p.current
  return (
    <div ref={ref} className={`rd-selbar${p.docked ? ' docked' : ''}`} role="toolbar" aria-label={cur ? '这条记录' : '划线和记录'}
      style={pos ? { left: pos.left, top: pos.top } : p.docked ? undefined : { visibility: 'hidden' }}
      onPointerDown={e => e.preventDefault() /* keep the selection */}>
      <div className="rd-selbar-colors">
        {COLORS.map(c => (
          <button key={c.id} className={`rd-dot${cur?.color === c.id ? ' on' : ''}`} style={{ background: c.css }}
            aria-label={`${c.label}色划线`} title={`${c.label}色划线`} onClick={() => p.onColor(c.id)} />
        ))}
      </div>
      <span className="rd-selbar-sep" />
      {cur ? <>
        <button onClick={p.onOpen}>{cur.note?.body ? '查看记录' : '写批注'}</button>
        {p.onAskAi && <button onClick={p.onAskAi}>问 AI</button>}
        <button onClick={p.onCopy}>复制</button>
        <button className="danger" onClick={p.onDelete}>删除</button>
      </> : <>
        <button onClick={() => p.onKind('comment')}>批注</button>
        <button onClick={() => p.onKind('thought')}>想法</button>
        <button onClick={() => p.onKind('question')}>疑问</button>
        <button onClick={() => p.onKind('favorite')} aria-label="收藏这段">收藏</button>
        {p.onAskAi && <button onClick={p.onAskAi}>问 AI</button>}
        <button onClick={p.onCopy}>复制</button>
      </>}
    </div>
  )
}

export interface Draft { kind: AnnKind; quote: string }

/** Writing a 批注 / 想法 / 疑问. A draft becomes a record with its first words; after that every pause saves. */
export function NoteSheet({ ann, draft, state, onText, onKind, onColor, onTags, onResolve, onDelete, onJump, onClose }: {
  ann: Annotation | null; draft: Draft | null; state: SaveState
  onText: (t: string) => void; onKind: (k: AnnKind) => void; onColor: (c: AnnColor) => void; onTags: (t: string[]) => void
  onResolve: (r: boolean) => void; onDelete: () => void; onJump?: () => void; onClose: () => void
}) {
  const kind = ann?.kind ?? draft?.kind ?? 'comment'
  const quote = ann?.quote ?? draft?.quote ?? ''
  const [text, setText] = useState(ann?.note?.body ?? '')
  const [tags, setTags] = useState((ann?.tags ?? []).join(' '))
  const timer = useRef<number>()
  const latest = useRef({ text, dirty: false })
  const save = useRef(onText)   // the newest: a draft becomes a record while the sheet is open
  save.current = onText
  const area = useRef<HTMLTextAreaElement>(null)
  useEffect(() => { area.current?.focus() }, [])
  const saveTags = useRef(onTags)
  saveTags.current = onTags
  const annNow = useRef(ann)   // a draft becomes a record while the sheet is open: the newest, for flush
  annNow.current = ann
  const tagsNow = useRef({ value: tags, saved: tags })
  tagsNow.current.value = tags
  const flush = () => {
    window.clearTimeout(timer.current)
    if (latest.current.dirty) { latest.current.dirty = false; save.current(latest.current.text) }
    const t = tagsNow.current
    if (annNow.current && t.value !== t.saved) { t.saved = t.value; saveTags.current(t.value.split(/[\s,，]+/).filter(Boolean)) }
  }
  // leaving (closing, a reload) saves what was typed
  useEffect(() => {
    const out = () => flush()
    window.addEventListener('pagehide', out)
    return () => { window.removeEventListener('pagehide', out); flush() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const change = (t: string) => {
    setText(t)
    latest.current = { text: t, dirty: true }
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(flush, 700)
  }
  // a 想法 on no passage stays a 想法: the other kinds are about a passage
  const kinds: AnnKind[] = quote ? ['comment', 'thought', 'question', 'highlight', 'favorite'] : Array.from(new Set<AnnKind>(['thought', kind]))
  return (
    <div className="rd-sheet" role="dialog" aria-label={KIND_LABEL[kind]} onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); flush(); onClose() } }}>
      <div className="rd-sheet-head">
        <div className="rd-seg small" role="group" aria-label="记录类型">
          {kinds.map(k => <button key={k} aria-pressed={k === kind} disabled={!ann && k !== kind && !text.trim() && (k === 'highlight' || k === 'favorite')}
            onClick={() => onKind(k)}>{KIND_LABEL[k]}</button>)}
        </div>
        <button className="rd-icon" onClick={onClose} aria-label="关闭">×</button>
      </div>
      {quote && <blockquote className={`rd-sheet-quote c-${ann?.color ?? 'none'}`}>{quote.length > 280 ? quote.slice(0, 280) + '…' : quote}</blockquote>}
      <textarea ref={area} className="rd-sheet-text" value={text} onChange={e => change(e.target.value)} onBlur={flush}
        placeholder={kind === 'question' ? '哪里不懂？写下你的疑问' : kind === 'thought' ? '你想到了什么？' : '写下你的批注'} rows={5} />
      <div className="rd-sheet-row">
        <input className="rd-input" value={tags} placeholder="标签，用空格分开" aria-label="标签"
          onChange={e => setTags(e.target.value)} onBlur={flush} />
      </div>
      <div className="rd-sheet-row">
        <div className="rd-selbar-colors">
          {COLORS.map(c => <button key={c.id} className={`rd-dot small${ann?.color === c.id ? ' on' : ''}`} style={{ background: c.css }}
            aria-label={`${c.label}色`} disabled={!ann} onClick={() => onColor(c.id)} />)}
        </div>
        {kind === 'question' && ann && <label className="rd-check-inline"><input type="checkbox" checked={!!ann.resolved_at} onChange={e => onResolve(e.target.checked)} /> 已解决</label>}
        <span className="rd-grow" />
        {ann ? <SaveBadge state={state} /> : <span className="faint">{text.trim() ? '保存中…' : '写下第一句就会保存'}</span>}
      </div>
      <div className="rd-sheet-row end">
        {onJump && <button className="rd-btn" onClick={onJump}>回到原文</button>}
        {ann && <button className="rd-btn danger" onClick={onDelete}>删除</button>}
        <button className="rd-btn primary" onClick={() => { flush(); onClose() }}>完成</button>
      </div>
    </div>
  )
}

type Filter = 'all' | AnnKind | 'open'

export function NotesPanel({ items, showPage, inline, state, error, missing, exportUrl, archiveUrl, onClearError, onOpen, onJump, onAddThought, onClose }: {
  items: Annotation[]; showPage: boolean; inline?: boolean; state: SaveState; error: string | null; missing: Set<Annotation['id']>; exportUrl: string
  archiveUrl?: string   // the 阅读档案 page of this book or document
  onClearError: () => void; onOpen: (a: Annotation) => void; onJump: (a: Annotation) => void; onAddThought: () => void; onClose: () => void
}) {
  const [filter, setFilter] = useState<Filter>('all')
  const [q, setQ] = useState('')
  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const a of items) c[a.kind] = (c[a.kind] ?? 0) + 1
    c.open = items.filter(a => a.kind === 'question' && !a.resolved_at).length
    return c
  }, [items])
  const shown = items.filter(a => (filter === 'all' || (filter === 'open' ? a.kind === 'question' && !a.resolved_at : a.kind === filter))
    && (!q.trim() || (a.quote + ' ' + (a.note?.body ?? '') + ' ' + a.tags.join(' ')).toLowerCase().includes(q.trim().toLowerCase())))
  const chips: [Filter, string][] = [['all', `全部 ${items.length}`], ...(['highlight', 'comment', 'thought', 'question', 'favorite'] as AnnKind[])
    .filter(k => counts[k]).map(k => [k, `${KIND_LABEL[k]} ${counts[k]}`] as [Filter, string]), ...(counts.open ? [['open', `待解决 ${counts.open}`] as [Filter, string]] : [])]
  return (
    <aside className={`rd-panel rd-notes${inline ? ' inline' : ''}`} aria-label={inline ? '本文记录' : '本书记录'}>
      <div className="rd-panel-head"><b>{inline ? '本文记录' : '本书记录'}</b><SaveBadge state={state} />
        <button className="rd-icon" onClick={onClose} aria-label="关闭记录">×</button></div>
      <div className="rd-notes-tools">
        <input className="rd-input" type="search" value={q} onChange={e => setQ(e.target.value)} placeholder="在记录里找" aria-label="在记录里找" />
        <div className="rd-chips">{chips.map(([f, l]) => <button key={f} aria-pressed={filter === f} onClick={() => setFilter(f)}>{l}</button>)}</div>
      </div>
      {error && <p className="rd-err" role="alert">{error} <button onClick={onClearError}>知道了</button></p>}
      <div className="rd-panel-body">
        {!items.length && <p className="rd-empty">选中一段原文，就能划线、写批注、记想法或疑问。所有记录自动保存，也能导出。</p>}
        {shown.map(a => (
          <article key={a.id} className={`rd-ann c-${a.color ?? 'none'}${a.pending ? ' pending' : ''}`}>
            <header>
              <span className={`rd-kind k-${a.kind}`}>{KIND_LABEL[a.kind]}{a.kind === 'question' && a.resolved_at ? ' · 已解决' : ''}</span>
              {showPage && a.page ? <span className="faint">p.{a.page}</span> : null}
              {a.pending && <span className="faint" title="还没同步到云端">未同步</span>}
              {(a.status === 'orphaned' || missing.has(a.id)) && <span className="rd-orphan" title="原文变了，在这一页找不到这段话；记录本身完好">原文位置未找到</span>}
            </header>
            {a.quote && <button className="rd-ann-quote" onClick={() => onJump(a)} title="回到原文">{a.quote.length > 160 ? a.quote.slice(0, 160) + '…' : a.quote}</button>}
            {a.note?.body && <p className="rd-ann-note">{a.note.body}</p>}
            {a.tags.length > 0 && <p className="rd-ann-tags">{a.tags.map(t => <span key={t}>#{t}</span>)}</p>}
            <footer><button onClick={() => onOpen(a)}>{a.note?.body ? '编辑' : '写批注'}</button>{a.quote && <button onClick={() => onJump(a)}>回到原文</button>}</footer>
          </article>
        ))}
      </div>
      <div className="rd-notes-foot">
        <button className="rd-btn" onClick={onAddThought}>写一条想法</button>
        {archiveUrl && <Link className="rd-btn" to={archiveUrl}>阅读档案</Link>}
        <a className="rd-btn" href={exportUrl} download>导出 Markdown</a>
      </div>
    </aside>
  )
}
