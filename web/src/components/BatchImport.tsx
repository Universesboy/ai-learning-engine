import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { DOMAINS } from '../api'
import { fmtBytes, sourceLink } from '../media'
import { addFiles } from '../uploader'
import { BOOK_RE, ImportItem, MAX_BOOK, MEDIA_FILE_RE, SUBTITLE_RE, addBooks, addLinks, cancel, clearFinished, extractLinks, retry, useImports } from '../importer'
import { Icon } from './ui'

const STATUS: Record<ImportItem['status'], string> = {
  queued: '排队中', uploading: '上传中', done: '完成', exists: '已经有了', failed: '失败', waiting: '等网络恢复',
}

/** Books and links being imported (audio / video files show in UploadQueue). */
export function ImportQueue() {
  const list = useImports()
  if (!list.length) return null
  const active = list.some(i => ['queued', 'uploading', 'waiting'].includes(i.status))
  const done = list.filter(i => ['done', 'exists'].includes(i.status)).length
  return (
    <section className="panel upload-queue" aria-live="polite">
      <div className="row">
        <h2 className="grow" style={{ fontSize: 15 }}>{active ? `正在导入（${done} / ${list.length}）` : `导入结束：${done} / ${list.length} 项成功`}</h2>
        {!active && <button className="btn small" onClick={clearFinished}>清除</button>}
      </div>
      {active && <p className="faint" style={{ margin: '2px 0 6px' }}>一项一项地导入，可以离开这一页继续用。</p>}
      {list.map(i => {
        const pct = i.kind === 'book' ? Math.min(100, Math.round((i.sent / Math.max(1, i.size)) * 100)) : 0
        const bar = ['done', 'exists'].includes(i.status) ? 100 : i.kind === 'book' ? pct : i.status === 'uploading' ? 50 : 0
        const label = i.kind === 'book' ? '书' : '链接'
        return (
          <div key={i.id} className={`uq-row st-${i.status}`}>
            <div className="uq-main">
              <b className="uq-name" title={i.name}>{i.name}</b>
              <span className="faint num">
                {label}{i.kind === 'book' ? ` · ${fmtBytes(i.size)}` : ''} · {i.kind === 'link' && i.status === 'uploading' ? '添加中' : STATUS[i.status]}
                {i.kind === 'book' && i.status === 'uploading' ? ` ${pct}%` : ''}{i.note ? ` · ${i.note}` : ''}
              </span>
              {i.error && <span className="error uq-err">{i.error}</span>}
              <div className="listen-bar uq-bar"><i style={{ width: `${bar}%` }} /></div>
            </div>
            <div className="uq-actions">
              {i.bookId && ['done', 'exists'].includes(i.status) && (
                <Link className="btn small" to={i.kind === 'book' ? `/library/${i.bookId}` : sourceLink('video', i.bookId, i.start)}>打开</Link>
              )}
              {['failed', 'waiting'].includes(i.status) && !(i.kind === 'book' && i.size > MAX_BOOK && i.error?.includes('100 MB')) && (
                <button className="btn small" onClick={() => retry(i.id)}>重试</button>
              )}
              {['queued', 'uploading', 'waiting'].includes(i.status) && (
                <button className="btn small ghost" onClick={() => cancel(i.id)} aria-label={`取消导入 ${i.name}`}>取消</button>
              )}
              {i.status === 'failed' && (
                <button className="btn small ghost" onClick={() => cancel(i.id)} aria-label={`移除 ${i.name}`}>移除</button>
              )}
            </div>
          </div>
        )
      })}
    </section>
  )
}

/** Splits chosen or dropped files: books go to the library, audio / video (with same-name subtitles) to 听看. */
export function importFiles(files: File[], domain: string): string[] {
  const books = files.filter(f => BOOK_RE.test(f.name))
  const media = files.filter(f => MEDIA_FILE_RE.test(f.name) || SUBTITLE_RE.test(f.name))
  const problems = files.filter(f => !books.includes(f) && !media.includes(f)).map(f => `${f.name}：不支持的文件类型`)
  if (books.length) problems.push(...addBooks(books, domain))
  if (media.length) problems.push(...addFiles(media, 'auto'))
  return problems
}

const ACCEPT = 'application/pdf,.pdf,.epub,application/epub+zip,.md,.markdown,.txt,text/markdown,text/plain,'
  + 'audio/*,video/*,.m4a,.mp3,.aac,.ogg,.opus,.wav,.mp4,.m4v,.webm,.mov,.vtt,.srt'

function Msg({ m }: { m: { info: string | null; error: string | null } }) {
  return <>
    {m.info && <p className="faint" role="status" style={{ margin: 0 }}>{m.info}</p>}
    {m.error && <p className="error" style={{ fontSize: 13, whiteSpace: 'pre-line', margin: 0 }}>{m.error}</p>}
  </>
}

/** 批量导入: several files at once (picker or drag and drop) plus several video links, each routed to its place. */
export function BatchImport() {
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const [domain, setDomain] = useState('general')
  const [links, setLinks] = useState('')
  // files and links keep their own messages, so adding links does not hide which files were skipped
  const [fileMsg, setFileMsg] = useState<{ info: string | null; error: string | null }>({ info: null, error: null })
  const [linkMsg, setLinkMsg] = useState<{ info: string | null; error: string | null }>({ info: null, error: null })

  const take = (fs: FileList | null | undefined) => {
    const files = Array.from(fs ?? [])
    if (!files.length) return
    const problems = importFiles(files, domain)
    setFileMsg({ info: problems.length < files.length ? '已开始导入，上面可以看到每一个文件的进度。' : null, error: problems.length ? problems.join('\n') : null })
  }
  const addLinkText = () => {
    const urls = extractLinks(links)
    if (!urls.length) { setLinkMsg({ info: null, error: '没有找到链接：每行贴一个 YouTube 或 B 站链接（App 里的分享文字也可以）' }); return }
    const n = addLinks(urls)
    setLinks('')
    setLinkMsg({ info: n ? `已加入 ${n} 条链接${n < urls.length ? `（${urls.length - n} 条已经在导入列表里）` : ''}。` : '这些链接已经在导入列表里了。', error: null })
  }
  return (
    <div
      className={`panel drop batch-import${over ? ' over' : ''}`}
      onDragOver={e => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
      onDrop={e => { e.preventDefault(); setOver(false); take(e.dataTransfer.files) }}
    >
      <h3>批量导入</h3>
      <p className="faint">一次可以选或拖进多个文件：PDF、EPUB、Markdown / TXT 进书库（Markdown 按一级标题分章），音频和视频进听看（同名 .vtt / .srt 字幕会自动配上）。
        书上传后在后台识别章节，整理知识点前会先告诉你预计花费。重复的文件不会再导入一次；文件名以合集前缀开头的（例如「X文章研读」）会追加到那个合集。</p>
      <div className="batch-row">
        <label className="faint" htmlFor="import-domain">书的领域</label>
        <select id="import-domain" className="select" value={domain} onChange={e => setDomain(e.target.value)}>
          {DOMAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <button className="btn" onClick={() => input.current?.click()}>{Icon.upload}<span>选择文件（可多选）</span></button>
      </div>
      <Msg m={fileMsg} />
      <input ref={input} type="file" multiple accept={ACCEPT} hidden onChange={e => { take(e.target.files); e.target.value = '' }} />
      <form className="batch-links" onSubmit={e => { e.preventDefault(); addLinkText() }}>
        <label className="faint" htmlFor="import-links">视频链接：每行一个 YouTube 或 B 站链接，一次可以贴很多条</label>
        <textarea id="import-links" className="input" rows={3} value={links} onChange={e => setLinks(e.target.value)}
          placeholder={'https://www.bilibili.com/video/BV…\nhttps://youtu.be/…'} />
        <button className="btn" disabled={!links.trim()}>添加链接</button>
      </form>
      <Msg m={linkMsg} />
    </div>
  )
}
