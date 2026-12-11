import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { post } from '../api'
import { SourceType, fmtBytes, sourceLink } from '../media'
import { addLinks, extractLinks } from '../importer'
import { UploadItem, addFiles, cancel, clearFinished, onEpisodeAdded, retry, useUploads } from '../uploader'

const STATUS: Record<UploadItem['status'], string> = {
  queued: '排队中', uploading: '上传中', registering: '登记中', subtitles: '导入字幕', done: '完成', exists: '已在列表里',
  failed: '失败', waiting: '等网络恢复',
}

/** The upload queue (stays visible while anything is going on; works across pages). */
export function UploadQueue() {
  const list = useUploads()
  if (!list.length) return null
  const active = list.some(i => !['done', 'exists', 'failed'].includes(i.status))
  return (
    <section className="panel upload-queue" aria-live="polite">
      <div className="row">
        <h2 className="grow" style={{ fontSize: 15 }}>{active ? '正在上传' : '上传完成'}</h2>
        {!active && <button className="btn small" onClick={clearFinished}>清除</button>}
      </div>
      {active && <p className="faint" style={{ margin: '2px 0 6px' }}>可以离开这一页继续用；锁屏或断网后回到这里会从断点接着传。</p>}
      {list.map(i => {
        const pct = Math.min(100, Math.round((i.sent / Math.max(1, i.size)) * 100))
        return (
          <div key={i.id} className={`uq-row st-${i.status}`}>
            <div className="uq-main">
              <b className="uq-name">{i.name}</b>
              <span className="faint num">{fmtBytes(i.size)}{i.subtitle ? ' · 带字幕' : ''} · {STATUS[i.status]}{i.status === 'uploading' ? ` ${pct}%` : ''}</span>
              {i.error && <span className="error uq-err">{i.error}</span>}
              <div className="listen-bar uq-bar"><i style={{ width: `${['done', 'exists', 'registering', 'subtitles'].includes(i.status) ? 100 : pct}%` }} /></div>
            </div>
            <div className="uq-actions">
              {i.bookId && ['done', 'exists'].includes(i.status) && <Link className="btn small" to={sourceLink(i.sourceType, i.bookId)}>去听</Link>}
              {['failed', 'waiting'].includes(i.status) && <button className="btn small" onClick={() => retry(i.id)}>重试</button>}
              {!['done', 'exists', 'registering', 'subtitles'].includes(i.status) && (
                <button className="btn small ghost" onClick={() => cancel(i.id)} aria-label={`取消上传 ${i.name}`}>取消</button>
              )}
            </div>
          </div>
        )
      })}
    </section>
  )
}

/** 添加: upload files or paste a YouTube / Bilibili link (videos and 全部). In 全部, video files become videos
 * (the uploader goes by the file's type) and audio files podcasts. */
export function AddMedia({ type, onAdded }: { type: SourceType | 'all'; onAdded: () => void }) {
  const [open, setOpen] = useState(false)
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [info, setInfo] = useState<string | null>(null)
  const file = useRef<HTMLInputElement>(null)
  const nav = useNavigate()
  useEffect(() => { onEpisodeAdded(onAdded); return () => onEpisodeAdded(null) }, [onAdded])

  const pick = (fs: FileList | null) => {
    if (!fs?.length) return
    const problems = addFiles(Array.from(fs), type === 'all' ? 'auto' : type)
    setMsg(problems.length ? problems.join('\n') : null)
    if (!problems.length) setOpen(false)
  }
  const coarse = typeof matchMedia !== 'undefined' && matchMedia('(pointer: coarse)').matches
  const addLink = async () => {
    if (busy) return
    const urls = extractLinks(url)
    if (urls.length > 1) {   // several links: they go through the import queue, one at a time, each with its own result
      addLinks(urls); setUrl(''); setMsg(null); setOpen(false)
      return
    }
    setBusy(true); setMsg(null); setInfo(null)
    try {
      const r = await post<{ book_id: number | null; status: string; start: number | null }>('/media/link', { url })
      if (r.book_id == null) {   // an X post: the server downloads it in the background
        setUrl(''); setInfo(r.status === 'article' ? '这条帖子的视频存不下来，已经存成文章（在知识库的文章里）'
          : 'X 视频在后台下载，下好后会出现在列表里（长视频要几分钟）')
        return
      }
      setUrl(''); setOpen(false); onAdded()
      nav(sourceLink('video', r.book_id, r.start))
    } catch (e: any) { setMsg(e.message) } finally { setBusy(false) }
  }
  return (
    <>
      <button className="btn primary small" onClick={() => setOpen(o => !o)} aria-expanded={open}>＋ 添加</button>
      <input ref={file} type="file" multiple hidden
        accept={type === 'video' ? 'video/*,.mp4,.m4v,.webm,.mov,.vtt,.srt' : type === 'podcast' ? 'audio/*,.m4a,.mp3,.aac,.ogg,.opus,.wav,.mp4,.vtt,.srt'
          : 'audio/*,video/*,.m4a,.mp3,.aac,.ogg,.opus,.wav,.mp4,.m4v,.webm,.mov,.vtt,.srt'}
        onChange={e => { pick(e.target.files); e.target.value = '' }} />
      {open && (
        <div className="panel add-media fade-in" role="dialog" aria-label="添加">
          {type !== 'podcast' && (
            <form className="stack" onSubmit={e => { e.preventDefault(); if (url.trim()) addLink() }}>
              <label className="faint" htmlFor="video-url">贴 YouTube、B 站或 X（推特）视频链接（App 里的分享文字也可以直接贴；一次贴多条就每行一个）</label>
              <div className="row">
                <textarea id="video-url" className="input grow link-box" rows={2} value={url} onChange={e => setUrl(e.target.value)} inputMode="url"
                  placeholder="https://www.bilibili.com/video/BV… 或 https://youtu.be/…" autoFocus
                  onKeyDown={e => {   // one link on one line: Enter adds it on a computer; phones have no Shift+Enter, so there Return starts a new line
                    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229 && !coarse && !url.includes('\n') && extractLinks(url).length <= 1) {
                      e.preventDefault(); if (url.trim()) addLink()
                    }
                  }} />
                <button className="btn primary" disabled={busy || !url.trim()}>{busy ? '添加中…' : '添加'}</button>
              </div>
            </form>
          )}
          <div className="add-drop">
            <button className="btn" onClick={() => file.current?.click()}>选择{type === 'video' ? '视频' : type === 'podcast' ? '音频' : '音频或视频'}文件</button>
            <p className="faint">可以一次选多个。同名的 .vtt / .srt 字幕一起选会自动配上；没有字幕的，上传后可以在那一集里让 AI 生成。
              标题从文件名来（文件名里的日期会成为发布日期），之后可以改。</p>
          </div>
          {info && <p className="faint">{info}</p>}
          {msg && <p className="error" style={{ whiteSpace: 'pre-line' }}>{msg}</p>}
        </div>
      )}
    </>
  )
}
