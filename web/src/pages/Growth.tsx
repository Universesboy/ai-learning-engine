import { useCallback, useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton, Toast } from '../components/ui'
import { useOnline } from '../growth/bits'
import { Docs, GrowthTree } from '../growth/Docs'
import { Snapshot } from '../growth/model'
import { Overview } from '../growth/Overview'
import { Projects } from '../growth/Projects'
import { Reviews } from '../growth/Reviews'
import { Roadmap } from '../growth/Roadmap'
import { Skills } from '../growth/Skills'
import '../growth/growth.css'

/** The tab a document belongs on (the server files sections without regard to capitals). */
const docTab = (path: string) => { const p = path.toLowerCase(); return p.startsWith('reviews/') ? 'weekly' : p === 'journal.md' ? 'journal' : 'docs' }

const TABS: [string, string][] = [
  ['overview', '总览'], ['roadmap', '目标'], ['skills', '能力'], ['reviews', '阅读复盘'], ['projects', '项目'],
  ['weekly', '周复盘'], ['journal', '日志'], ['docs', '原始文档'],
]

/** Where a link made for the old page (tabs were document groups) lands now. */
function oldLink(tab: string | null, file: string | null): { tab: string; file?: string } | null {
  if (file && !['weekly', 'journal', 'docs'].includes(tab ?? ''))
    return { tab: docTab(file), file }
  if (tab === 'capabilities') return { tab: 'skills' }
  if (tab === 'resources' || tab === 'integration' || tab === 'other') return { tab: 'docs' }
  return null
}

export default function Growth() {
  const [params, setParams] = useSearchParams()
  const [archived, setArchived] = useState(false)
  const { data, error, reload } = useApi<Snapshot>(`/growth/data${archived ? '?archived=true' : ''}`)
  const tree = useApi<GrowthTree>('/growth')
  const [toast, setToast] = useState<string | null>(null)
  const [imports, setImports] = useState(0)  // remounts the open document, even when re-imported within the same second
  const online = useOnline()
  const closeToast = useCallback(() => setToast(null), [])

  const rawTab = params.get('tab'), file = params.get('file')
  const moved = oldLink(rawTab, file)
  useEffect(() => {
    if (!moved) return
    const next = new URLSearchParams({ tab: moved.tab })
    if (moved.file) next.set('file', moved.file)
    setParams(next, { replace: true })
  }, [moved?.tab, moved?.file])  // eslint-disable-line react-hooks/exhaustive-deps

  const tab = TABS.some(t => t[0] === rawTab) ? rawTab! : 'overview'
  const go = (key: string, extra?: Record<string, string>) => { setParams(new URLSearchParams({ tab: key, ...extra })); window.scrollTo({ top: 0 }) }
  const review = Number(params.get('review')) || null
  const docsImported = (msg: string) => { setToast(msg); setImports(n => n + 1); tree.reload() }
  const openDoc = (path: string) => go(docTab(path), { file: path })

  const tabProps = data && { data, reload, toast: setToast, archived, setArchived }
  const docs = (only: string[] | undefined, emptyText: string) => tree.error ? <ErrorBox message={tree.error} retry={tree.reload} />
    : !tree.data ? <Skeleton h={320} />
      : <Docs tree={tree.data} only={only} file={file} onFile={openDoc} onToast={setToast} onImported={docsImported} imports={imports} emptyText={emptyText} />

  return (
    <div className="fade-in growth">
      <div className="page-head">
        <div>
          <h1>个人成长</h1>
          <p className="muted">目标、能力、阅读和实战项目连在一起：读了什么，练了什么，证据是什么。</p>
        </div>
        <Link className="btn small" to="/knowledge" title="书和成长文档里的所有划线、批注、想法，一起搜">我的阅读记录</Link>
      </div>
      {!online && <p className="banner" role="status">现在没有网络。可以继续看已经打开的内容；保存会在联网后才能进行，没保存的草稿留在这台设备上。</p>}
      <div className="tabs growth-tabs" role="tablist" aria-label="个人成长">
        {TABS.map(([key, label]) => (
          <button key={key} role="tab" className="tab" aria-selected={key === tab} onClick={() => go(key)}>{label}</button>
        ))}
      </div>
      {tab === 'docs' ? docs(undefined, '还没有导入文档。把 Claude「自我成长」项目里的 growth 文件夹打包成 zip，或选中其中的 .md 文件导入。')
        : tab === 'weekly' ? <>
          <p className="faint g-tab-note">周复盘的记录和提醒在后面的阶段加入。这里是已有的周复盘文档。</p>
          {docs(['reviews'], '还没有周复盘文档。')}
        </>
        : tab === 'journal' ? <>
          <p className="faint g-tab-note">成长日志的逐条记录在后面的阶段加入。这里是已有的日志文档。</p>
          {docs(['journal'], '还没有日志文档。')}
        </>
        : error && !data ? <ErrorBox message={error} retry={reload} />
        : !tabProps ? <div className="g-skeletons"><Skeleton h={140} /><Skeleton h={220} /></div>
        : <>
          {error && <p className="banner" role="alert">刷新失败：{error}。下面是上一次读到的内容。<button className="btn small" onClick={reload}>重试</button></p>}
          {tab === 'overview' && <Overview data={tabProps.data} go={go} onImported={async msg => { await reload(); setToast(msg) }} />}
          {tab === 'roadmap' && <Roadmap {...tabProps} />}
          {tab === 'skills' && <Skills {...tabProps} />}
          {tab === 'projects' && <Projects {...tabProps} />}
          {tab === 'reviews' && <Reviews p={tabProps} open={review} setOpen={id => go('reviews', id ? { review: String(id) } : undefined)} />}
        </>}
      <Toast text={toast} onClose={closeToast} />
    </div>
  )
}
