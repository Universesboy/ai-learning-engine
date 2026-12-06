import { useCallback, useEffect, useRef, useState } from 'react'
import { boxOf, describe } from './anchor'
import { AnnColor, AnnKind, Annotation, useAnnotations } from './annotations'
import { clearPaint, hitTest, locate, paint, Painted } from './highlights'
import { Draft, NoteSheet, NotesPanel, SelectionBar } from './NotesUI'
import { AiPanel, AiSelection } from './AiPanel'
import { Selected } from './types'
import '../reader.css'

/**
 * The reader's highlights and notes on one Markdown document outside the reader (个人成长's growth notes): the
 * same records, the same bar, sheet and list, saved under the document's path instead of a book.
 */
export function DocAnnotator({ docPath, root, onToast }: {
  docPath: string
  root: React.RefObject<HTMLElement>        // the rendered document
  onToast: (text: string) => void
}) {
  const ann = useAnnotations({ docPath })
  const [sel, setSel] = useState<Selected | null>(null)
  const [tapped, setTapped] = useState<{ id: Annotation['id']; rect: DOMRect } | null>(null)
  const [sheet, setSheet] = useState<{ key: number; ref: Annotation['id'] | null; draft: (Draft & { sel: Selected }) | null } | null>(null)
  const [listOpen, setListOpen] = useState(false)
  const [aiOpen, setAiOpen] = useState(false)
  const [aiSel, setAiSel] = useState<AiSelection | null>(null)
  // the sheet being written: kept after it closes, so that words typed just before closing are still saved to it
  const sheetRef = useRef(sheet)
  if (sheet) sheetRef.current = sheet
  const sheetOpen = useRef<number | null>(null)
  sheetOpen.current = sheet?.key ?? null
  const painted = useRef<Painted[]>([])
  const quietUntil = useRef(0)
  const [missing, setMissing] = useState<Set<Annotation['id']>>(() => new Set())
  const findAnn = (ref: Annotation['id'] | null | undefined) => (ref == null ? null : ann.items.find(x => x.id === ref || x.client_id === ref) ?? null)

  // selecting
  useEffect(() => {
    let t = 0, down = false
    const check = () => {
      const s = window.getSelection(), el = root.current
      if (!s || s.isCollapsed || !s.rangeCount) { setSel(null); return }
      const r = s.getRangeAt(0)
      if (!el || !el.contains(r.commonAncestorContainer)) return
      const d = describe(r, el), rect = boxOf(r)
      if (!d || !rect) return
      setTapped(null)
      setSel({ anchor: { view: 'doc', ...d }, quote: d.quote.exact, page: null, rect })
    }
    const later = (ms: number) => { window.clearTimeout(t); t = window.setTimeout(check, ms) }
    const onSel = () => { if (!down) later(300) }
    const onDown = () => { down = true }
    const onUp = () => { down = false; later(30) }
    const onScroll = () => {
      if (Date.now() < quietUntil.current) return    // our own scroll to a record
      setTapped(null); if (window.getSelection()?.isCollapsed === false) later(120)
    }
    document.addEventListener('selectionchange', onSel)
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('pointerup', onUp)
    document.addEventListener('pointercancel', onUp)
    window.addEventListener('scroll', onScroll, true)
    return () => {
      window.clearTimeout(t)
      document.removeEventListener('selectionchange', onSel)
      document.removeEventListener('pointerdown', onDown)
      document.removeEventListener('pointerup', onUp)
      document.removeEventListener('pointercancel', onUp)
      window.removeEventListener('scroll', onScroll, true)
    }
  }, [root])

  // drawing
  const activeId = tapped?.id ?? sheet?.ref ?? null
  const repaint = useCallback(() => {
    const el = root.current
    if (!el || !el.textContent?.trim()) { painted.current = []; clearPaint(); return }
    painted.current = locate(ann.items, new Map([[0, el]]), 'doc')
    paint(painted.current, ann.items, activeId)
    const got = new Set(painted.current.map(p => p.id))
    const miss = new Set(ann.items.filter(a => a.quote && !got.has(a.id)).map(a => a.id))
    setMissing(old => (old.size === miss.size && Array.from(miss).every(x => old.has(x)) ? old : miss))
  }, [ann.items, activeId, root])
  const repaintRef = useRef(repaint)
  repaintRef.current = repaint
  useEffect(() => { repaint() }, [repaint])
  useEffect(() => {
    const el = root.current
    if (!el) return
    let t = 0
    const mo = new MutationObserver(() => { window.clearTimeout(t); t = window.setTimeout(() => repaintRef.current(), 120) })
    mo.observe(el, { childList: true, subtree: true, characterData: true })
    return () => { mo.disconnect(); window.clearTimeout(t); clearPaint() }
  }, [root])

  // a click on drawn text opens that record (capture: before the document's own link handling)
  useEffect(() => {
    const el = root.current
    if (!el) return
    const onClick = (e: MouseEvent) => {
      if (!window.getSelection()?.isCollapsed) return
      const h = hitTest(painted.current, e.clientX, e.clientY)
      if (h) { e.stopPropagation(); e.preventDefault(); setSel(null); setTapped({ id: h.id, rect: boxOf(h.range) ?? new DOMRect(e.clientX, e.clientY, 0, 0) }) }
      else setTapped(null)
    }
    el.addEventListener('click', onClick, true)
    return () => el.removeEventListener('click', onClick, true)
  }, [root])

  const clearSel = () => { window.getSelection()?.removeAllRanges(); setSel(null) }
  const fields = (s: Selected) => ({ anchor: s.anchor, quote: s.quote, page: null })
  const onColor = (c: AnnColor) => {
    const cur = findAnn(tapped?.id)
    if (cur) { ann.update(cur.id, { color: c }); setTapped(null); return }
    if (sel) { ann.create({ kind: 'highlight', color: c, ...fields(sel) }); clearSel() }
  }
  const onKind = (k: AnnKind) => {
    if (!sel) return
    if (k === 'favorite') { ann.create({ kind: 'favorite', ...fields(sel) }); onToast('已收藏这段'); clearSel(); return }
    if (k === 'question') { const a = ann.create({ kind: 'question', color: 'purple', ...fields(sel) }); setSheet({ key: Date.now(), ref: a.id, draft: null }); clearSel(); return }
    setSheet({ key: Date.now(), ref: null, draft: { kind: k, quote: sel.quote, sel } }); clearSel()
  }
  const del = (ref: Annotation['id']) => {
    const a = findAnn(ref)
    ann.remove(ref); setTapped(null); setSheet(null)
    if (a) onToast('已删除这条记录')
  }
  const sheetText = (text: string) => {
    const s = sheetRef.current
    if (!s) return
    if (s.ref != null) { ann.update(s.ref, { text }); return }
    if (s.draft && text.trim()) { const a = ann.create({ kind: s.draft.kind, text, ...fields(s.draft.sel) }); const next = { ...s, ref: a.id, draft: null }; sheetRef.current = next; if (sheetOpen.current === s.key) setSheet(next) }
  }
  const jump = (a: Annotation) => {
    const p = painted.current.find(x => x.id === a.id)
    const r = p?.range.getBoundingClientRect()
    if (!p || !r) { onToast('原文里找不到这段了（文档改过），记录本身还在'); return }
    // show the record once the scroll has stopped (scrollend where there is, else when the position settles)
    quietUntil.current = Infinity
    let last = NaN, prev = NaN, settled = false
    const show = () => {
      if (settled) return
      settled = true
      window.removeEventListener('scrollend', show)
      quietUntil.current = Date.now() + 400   // the last scroll events of the glide are ours too
      setTapped({ id: a.id, rect: p.range.getBoundingClientRect() })
    }
    window.addEventListener('scrollend', show)
    const poll = (n: number) => window.setTimeout(() => {
      const y = window.scrollY
      if ((y === last && n > 1 && y === prev) || n > 40) show(); else { prev = last; last = y; poll(n + 1) }
    }, 80)
    window.scrollBy({ top: r.top - window.innerHeight / 3, behavior: 'smooth' })
    poll(0)
  }
  const docked = window.matchMedia?.('(pointer: coarse)').matches || window.innerWidth < 700
  const tappedAnn = findAnn(tapped?.id)
  const sheetAnn = findAnn(sheet?.ref)

  return (
    <div className="ann-host">
      <div className="ann-doc-bar">
        <button className="btn ghost small" aria-expanded={listOpen} onClick={() => setListOpen(o => !o)}>
          本文记录{ann.items.length ? ` ${ann.items.length}` : ''}
        </button>
        <button className="btn ghost small" aria-expanded={aiOpen} onClick={() => setAiOpen(o => !o)}>AI 助手</button>
        <span className="faint">选中文字即可划线、批注、记想法或疑问，或问 AI</span>
      </div>
      {aiOpen && <AiPanel docPath={docPath} selection={aiSel} inline onClearSelection={() => setAiSel(null)} onClose={() => setAiOpen(false)} />}
      {listOpen && (
        <NotesPanel items={ann.items} showPage={false} state={ann.state} error={ann.error} missing={missing} inline
          exportUrl={`/api/annotations/export.md?doc_path=${encodeURIComponent(docPath)}`} archiveUrl={`/archive?doc=${encodeURIComponent(docPath)}`} onClearError={ann.clearError}
          onOpen={a => setSheet({ key: Date.now(), ref: a.id, draft: null })} onJump={jump}
          onAddThought={() => setSheet({ key: Date.now(), ref: null, draft: { kind: 'thought', quote: '', sel: { anchor: { view: 'doc' }, quote: '', page: null, rect: new DOMRect() } } })}
          onClose={() => setListOpen(false)} />
      )}
      {(sel || tappedAnn) && !sheet && (
        <SelectionBar rect={tappedAnn ? tapped!.rect : sel!.rect} docked={docked} current={tappedAnn}
          onColor={onColor} onKind={onKind}
          onAskAi={() => {
            const q = tappedAnn?.quote ?? sel?.quote ?? ''
            setAiSel({ quote: q, page: null, anchor: tappedAnn?.anchor ?? sel?.anchor }); if (sel) clearSel(); setTapped(null); setAiOpen(true)
            window.setTimeout(() => root.current?.parentElement?.querySelector('.rd-ai')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
          }}
          onCopy={() => { navigator.clipboard?.writeText(tappedAnn?.quote ?? sel?.quote ?? '').then(() => onToast('已复制')); if (sel) clearSel(); setTapped(null) }}
          onDelete={tappedAnn ? () => del(tappedAnn.id) : undefined}
          onOpen={tappedAnn ? () => { setSheet({ key: Date.now(), ref: tappedAnn.id, draft: null }); setTapped(null) } : undefined} />
      )}
      {sheet && <>
        <div className="rd-scrim sheet" onClick={() => setSheet(null)} />
        <NoteSheet key={sheet.key} ann={sheetAnn} draft={sheet.draft} state={ann.state} onText={sheetText}
          onKind={k => { if (sheetAnn) ann.update(sheetAnn.id, { kind: k }); else if (sheet.draft) setSheet({ ...sheet, draft: { ...sheet.draft, kind: k } }) }}
          onColor={c => sheetAnn && ann.update(sheetAnn.id, { color: c })} onTags={t => sheetAnn && ann.update(sheetAnn.id, { tags: t })}
          onResolve={r => sheetAnn && ann.update(sheetAnn.id, { resolved: r })} onDelete={() => sheetAnn && del(sheetAnn.id)}
          onClose={() => setSheet(null)} />
      </>}
    </div>
  )
}
