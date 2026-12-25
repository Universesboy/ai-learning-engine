import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, fmtDateTime, patch, post } from '../api'
import { Note, NoteVersion, STANCES, Stance, fmtTime, parseTime, sourceLink, stanceLabel } from '../media'
import { VoiceMode, useVoice } from '../voice'
import { bookTitle } from '../title'

const parseTags = (s: string) => Array.from(new Set(s.split(/[\s,，、#]+/).map(t => t.trim()).filter(Boolean))).slice(0, 12)

export interface NoteContext { bookId: number | null; t: number | null; timeKnown: boolean; quote: string | null }

/**
 * 记一下: one thought, typed or spoken. The second and the subtitle line playing are filled in when the
 * composer opens (the server fills the line too if it is missing). A draft survives closing the box by accident.
 */
export interface ComposerHandle { focus(): void; startVoice(): void }

export const NoteComposer = forwardRef<ComposerHandle, { ctx: NoteContext; onSaved: (n: Note) => void; onClose: () => void; voiceMode?: VoiceMode | null; speak?: boolean }>(
  function NoteComposer({ ctx, onSaved, onClose, voiceMode, speak }, ref) {
  const draftKey = `note-draft:${ctx.bookId ?? 'free'}`
  const [body, setBody] = useState(() => { try { return localStorage.getItem(draftKey) ?? '' } catch { return '' } })
  const [stance, setStance] = useState<Stance | null>(null)
  const [tags, setTags] = useState('')
  const [showTags, setShowTags] = useState(false)
  const [quoteOpen, setQuoteOpen] = useState(false)
  const [time, setTime] = useState(ctx.t != null ? fmtTime(ctx.t) : '')
  const [origin, setOrigin] = useState<Note['origin']>('typed')
  const [voiceKey, setVoiceKey] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const box = useRef<HTMLTextAreaElement>(null)
  const voice = useVoice(r => {
    if (r.text) { setBody(b => (b && !/\s$/.test(b) ? b + ' ' : b) + r.text); setOrigin('voice') }
    if (r.key) setVoiceKey(r.key)
  }, voiceMode)
  // called by the opener inside the tap itself: iPhone shows the keyboard, and Safari lets recording start, only then
  useImperativeHandle(ref, () => ({ focus: () => box.current?.focus({ preventScroll: true }), startVoice: () => {
    if (voice.mode !== 'server' && voice.mode !== 'browser') box.current?.focus({ preventScroll: true })
    else if (voice.state === 'idle') voice.start()
  } }))
  // recording could not start (no permission…): fall back to typing
  useEffect(() => { if (voice.error && document.activeElement === document.body) box.current?.focus({ preventScroll: true }) }, [voice.error])
  useEffect(() => { try { body ? localStorage.setItem(draftKey, body) : localStorage.removeItem(draftKey) } catch { /* private mode */ } }, [body, draftKey])
  const panel = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // On an episode the box opens inside the sticky player block, so it is already in view; elsewhere bring it in.
    // (iPhone shows the keyboard only for a focus made during the tap: the 记一下 button focuses the box itself.)
    const el = panel.current
    if (el && !el.closest('.player-sticky')) {
      const top = el.getBoundingClientRect().top
      if (top < 0 || top > window.innerHeight * 0.6) window.scrollTo({ top: top + window.scrollY - 8, behavior: 'smooth' })
    }
    if (!speak) box.current?.focus({ preventScroll: true })
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const save = async () => {
    if (!body.trim() || busy) return
    const t = time.trim() ? parseTime(time) : null
    if (time.trim() && t == null) { setErr('时间格式是 12:34 或 1:02:03'); return }
    setBusy(true); setErr(null)
    try {
      const n = await post<Note>('/notes', { body, book_id: ctx.bookId, t_start: ctx.bookId ? t : null,
        // a corrected time gets the line playing at that time (the server looks it up), not the one at opening
        quote: ctx.t != null && time.trim() === fmtTime(ctx.t) ? ctx.quote : null,
        stance, tags: parseTags(tags), origin, voice_key: voiceKey })
      try { localStorage.removeItem(draftKey) } catch { /* ignore */ }
      onSaved(n)
    } catch (e: any) { setErr(e.message) } finally { setBusy(false) }
  }
  const rec = voice.state === 'recording'
  return (
    <div ref={panel} className="note-composer panel fade-in" role="dialog" aria-label="记一下" onKeyDown={e => {
        if (e.key !== 'Escape' || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return   // 229: Safari ending an IME composition
        if (voice.state === 'recording') voice.stop(); else onClose()
      }}>
      <div className="row nc-head">
        {ctx.bookId != null && (
          <label className="nc-time">
            <span className="faint">时间</span>
            <input className="input num" value={time} onChange={e => setTime(e.target.value)} inputMode="numeric"
              placeholder={ctx.timeKnown ? '' : '如 12:34'} aria-label="想法对应的播放时间" />
          </label>
        )}
        <span className="grow" />
        <button className="btn small ghost" onClick={onClose}>收起</button>
      </div>
      {ctx.quote && (
        // a long subtitle line would push the text box under the keyboard: two lines, tap to see all
        <blockquote className={`nc-quote nc-quote-clamp${quoteOpen ? ' open' : ''}`} onClick={() => setQuoteOpen(o => !o)} title={quoteOpen ? undefined : '点一下看全文'}>{ctx.quote}</blockquote>
      )}
      <textarea ref={box} className="input nc-body" rows={4} value={body} onChange={e => { setBody(e.target.value); if (origin === 'typed' && e.nativeEvent instanceof InputEvent && (e.nativeEvent as InputEvent).inputType === 'insertFromDictation') setOrigin('dictation') }}
        placeholder="我的想法：同意什么、不同意什么、想到了什么……" aria-label="想法"
        onKeyDown={e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229) { e.preventDefault(); save() } }} />
      {voice.interim && <p className="faint">{voice.interim}</p>}
      <div className="chips nc-stance" role="group" aria-label="标记">
        {STANCES.map(([k, l]) => <button key={k} type="button" className={`chip${stance === k ? ' on' : ''}`} aria-pressed={stance === k} onClick={() => setStance(s => s === k ? null : k)}>{l}</button>)}
        {!showTags && !tags && <button type="button" className="chip ghost-chip" onClick={() => setShowTags(true)}>＋标签</button>}
      </div>
      {showTags || tags
        ? <input className="input nc-tags" value={tags} onChange={e => setTags(e.target.value)} placeholder="标签（空格分开，可不填）" aria-label="标签" autoFocus={showTags && !tags} />
        : null}
      <div className="row nc-actions">
        {voice.mode && voice.mode !== 'none' && (
          <button type="button" className={`btn mic${rec ? ' rec' : ''}`} disabled={voice.state === 'transcribing'}
            onClick={() => rec ? voice.stop() : voice.start()} aria-label={rec ? '停止录音并转成文字' : '说出想法'}>
            {rec ? <><span className="rec-dot" />停止 {fmtTime(voice.seconds)}</> : voice.state === 'transcribing' ? '识别中…' : '🎙 说一段'}
          </button>
        )}
        <span className="grow faint nc-hint">{voice.mode === 'none' ? '想用说的：点键盘上的麦克风（iPhone），或按 Win+H（Windows）。' : rec ? '说完点停止，文字会接在后面，可以再改。' : ''}</span>
        <button className="btn primary" disabled={busy || !body.trim() || rec} onClick={save}>{busy ? '保存中…' : '保存'}</button>
      </div>
      {(err || voice.error) && <p className="error">{err || voice.error}</p>}
    </div>
  )
})

/** One saved note: its words, where it came from, edit with a reason, history, delete / restore. */
export function NoteItem({ n, onJump, onChange, showSource }: { n: Note; onJump?: (t: number) => void; onChange: () => void; showSource?: boolean }) {
  const [editing, setEditing] = useState(false)
  const [body, setBody] = useState(n.body)
  const [reason, setReason] = useState('')
  const [history, setHistory] = useState<NoteVersion[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const act = async (f: () => Promise<unknown>) => { setErr(null); try { await f(); onChange() } catch (e: any) { setErr(e.message) } }
  const source = n.book_id != null && showSource
  return (
    <article className={`note-item${n.deleted_at ? ' deleted' : ''}`}>
      <div className="note-meta">
        {n.t_start != null && (onJump
          ? <button className="time-chip" onClick={() => onJump(n.t_start!)} aria-label={`跳到 ${fmtTime(n.t_start)}`}>▶ {fmtTime(n.t_start)}</button>
          : n.book_id != null && <Link className="time-chip" to={sourceLink(n.source_type, n.book_id, n.t_start)}>▶ {fmtTime(n.t_start)}</Link>)}
        {n.stance && <span className={`stance s-${n.stance}`}>{stanceLabel(n.stance)}</span>}
        {source && <Link className="note-src" to={sourceLink(n.source_type, n.book_id!)}>{bookTitle(n.book_title ?? n.source_title)}</Link>}
        {!source && showSource && n.source_title && <span className="faint">{bookTitle(n.source_title)}（已删除）</span>}
        <span className="faint num">{fmtDateTime(n.created_at)}{n.version > 1 && !n.deleted_at ? ' · 改过' : ''}{n.origin === 'voice' ? ' · 语音' : ''}</span>
      </div>
      {n.quote && <blockquote className="nc-quote">{n.quote}</blockquote>}
      {editing ? (
        <div className="stack" style={{ gap: 8 }}>
          <textarea className="input" rows={3} value={body} onChange={e => setBody(e.target.value)} aria-label="修改想法" />
          <input className="input" value={reason} onChange={e => setReason(e.target.value)} placeholder="为什么改（可不填，会留在历史里）" />
          <div className="row">
            <button className="btn primary small" disabled={!body.trim()} onClick={() => act(async () => { await patch(`/notes/${n.id}`, { body, reason: reason || null }); setEditing(false) })}>保存修改</button>
            <button className="btn small ghost" onClick={() => { setEditing(false); setBody(n.body) }}>取消</button>
          </div>
        </div>
      ) : <p className="note-body">{n.body}</p>}
      {n.tags.length > 0 && <p className="note-tags faint">{n.tags.map(t => `#${t}`).join(' ')}</p>}
      {n.voice_key && <audio className="note-voice" controls preload="none" src={`/media/${n.voice_key}`} />}
      {!editing && (
        <div className="note-actions">
          {n.deleted_at ? <button className="link-btn" onClick={() => act(() => post(`/notes/${n.id}/restore`))}>恢复</button> : <>
            <button className="link-btn" onClick={() => setEditing(true)}>修改</button>
            <button className="link-btn" onClick={() => act(() => post(`/notes/${n.id}/delete`))}>删除</button>
          </>}
          {n.version > 1 && <button className="link-btn" onClick={async () => setHistory(history ? null : (await api<{ versions: NoteVersion[] }>(`/notes/${n.id}`)).versions)}>{history ? '收起历史' : '历史'}</button>}
        </div>
      )}
      {history && (
        <ol className="note-history">
          {history.map(v => <li key={v.version}><span className="faint num">v{v.version} · {({ create: '原话', edit: '修改', delete: '删除', restore: '恢复' } as Record<string, string>)[v.action] ?? v.action} · {fmtDateTime(v.created_at)}{v.reason ? ` · ${v.reason}` : ''}</span><br />{v.body}</li>)}
        </ol>
      )}
      {err && <p className="error">{err}</p>}
    </article>
  )
}
