import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { NowPlayingProvider } from './components/NowPlaying'
import { Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom'
import { BrandMark, Icon, Skeleton } from './components/ui'
import { ThemePref, useTheme } from './hooks'
import Overview from './pages/Overview'
import Library from './pages/Library'
import WakeBanner from './components/WakeBanner'
import { ScrollManager, usePageTitle } from './nav'
import SearchPalette from './components/SearchPalette'
import { SEARCH_KEY, openSearch } from './search'

const BookDetail = lazy(() => import('./pages/BookDetail'))
const ConceptPage = lazy(() => import('./pages/ConceptPage'))
const Review = lazy(() => import('./pages/Review'))
const GraphPage = lazy(() => import('./pages/Graph'))
const CrossBook = lazy(() => import('./pages/CrossBook'))
const Insights = lazy(() => import('./pages/Insights'))
const Growth = lazy(() => import('./pages/Growth'))
const MediaList = lazy(() => import('./pages/MediaList'))
const Episode = lazy(() => import('./pages/Episode'))
const NotesPage = lazy(() => import('./pages/Notes'))
const Playlists = lazy(() => import('./pages/Playlists'))
const Reader = lazy(() => import('./pages/Reader'))
const KnowledgePage = lazy(() => import('./pages/Knowledge'))
const ArchivePage = lazy(() => import('./pages/Archive'))
const Articles = lazy(() => import('./pages/Articles'))

interface NavItem { to: string; label: string; icon: JSX.Element; end?: boolean; match?: string[] }
const NAV: { group: string; items: NavItem[] }[] = [
  { group: '学习', items: [
    { to: '/', label: '今天', icon: Icon.overview, end: true },
    { to: '/library', label: '知识库', icon: Icon.library, match: ['/concept'] },
    { to: '/media', label: '听看', icon: Icon.media, match: ['/podcasts', '/videos', '/playlists'] },
    { to: '/review', label: '复习', icon: Icon.review },
  ] },
  { group: '思考', items: [
    { to: '/articles', label: '文章', icon: Icon.article },
    { to: '/knowledge', label: '阅读记录', icon: Icon.records, match: ['/archive'] },
    { to: '/notes', label: '我的想法', icon: Icon.notes },
    { to: '/graph', label: '知识图谱', icon: Icon.graph },
    { to: '/cross-book', label: '跨书学习', icon: Icon.cross },
  ] },
  { group: '成长', items: [
    { to: '/insights', label: '学习洞察', icon: Icon.insights },
    { to: '/growth', label: '个人成长', icon: Icon.growth },
  ] },
]
const PRIMARY = NAV[0].items
const SECONDARY = NAV.slice(1).flatMap(g => g.items)

function isOn(n: NavItem, path: string) {
  if (n.end) return path === n.to
  return [n.to, ...(n.match ?? [])].some(p => path === p || path.startsWith(p + '/'))
}

function ThemeSwitch() {
  const [theme, setTheme] = useTheme()
  const opts: [ThemePref, string][] = [['system', '自动'], ['light', '浅色'], ['dark', '深色']]
  return (
    <div className="theme-switch" role="group" aria-label="主题">
      {opts.map(([v, l]) => <button key={v} aria-pressed={theme === v} onClick={() => setTheme(v)}>{l}</button>)}
    </div>
  )
}

/** Phone: four main places plus 更多, a sheet with everything else (Apple HIG: at most five tabs). */
function TabBar() {
  const { pathname } = useLocation()
  const [open, setOpen] = useState(false)
  const moreBtn = useRef<HTMLButtonElement>(null)
  useEffect(() => setOpen(false), [pathname])
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { setOpen(false); moreBtn.current?.focus() } }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])
  const moreOn = SECONDARY.some(n => isOn(n, pathname))
  return (
    <>
      <nav className="tabbar" aria-label="主导航">
        {PRIMARY.map(n => (
          <NavLink key={n.to} to={n.to} className={`tab-link${isOn(n, pathname) ? ' active' : ''}`}>{n.icon}<span>{n.label}</span></NavLink>
        ))}
        <button ref={moreBtn} className={`tab-link${moreOn || open ? ' active' : ''}`} aria-expanded={open} onClick={() => setOpen(o => !o)}>{Icon.more}<span>更多</span></button>
      </nav>
      {open && (
        <div className="sheet-wrap" onClick={() => setOpen(false)}>
          <div className="sheet" role="dialog" aria-label="更多" onClick={e => e.stopPropagation()}>
            <div className="sheet-grip" />
            <button className="nav-link sheet-search" onClick={() => { setOpen(false); openSearch() }}>{Icon.search}<span>搜索全部内容</span></button>
            {NAV.slice(1).map(g => (
              <div key={g.group} className="sheet-group">
                <p className="nav-group">{g.group}</p>
                {g.items.map(n => <NavLink key={n.to} to={n.to} onClick={() => setOpen(false)} className={`nav-link${isOn(n, pathname) ? ' active' : ''}`}>{n.icon}<span>{n.label}</span></NavLink>)}
              </div>
            ))}
            <div className="sheet-group"><p className="nav-group">外观</p><ThemeSwitch /></div>
          </div>
        </div>
      )}
    </>
  )
}

/** The old 播客 and 视频 list pages are one page now; their links keep working. Episode links are unchanged. */
function OldListRedirect({ type }: { type: 'podcast' | 'video' }) {
  return <Navigate replace to={`/media?type=${type}`} />
}

/** The desktop side bar. On a short window it scrolls, so the entry for the page you are on is brought into view. */
function Side({ pathname }: { pathname: string }) {
  const ref = useRef<HTMLElement>(null)
  useEffect(() => { ref.current?.querySelector('.nav-link.active')?.scrollIntoView({ block: 'nearest' }) }, [pathname])
  return (
    <nav ref={ref} className="side" aria-label="主导航">
      <div className="brand"><BrandMark /><span>明辨</span></div>
      <button className="side-search" onClick={openSearch} title={`搜索（${SEARCH_KEY}）`}>{Icon.search}<span>搜索</span><kbd>{SEARCH_KEY}</kbd></button>
      {NAV.map(g => (
        <div key={g.group} className="nav-section">
          <p className="nav-group">{g.group}</p>
          {g.items.map(n => (
            <NavLink key={n.to} to={n.to} title={n.label} className={`nav-link${isOn(n, pathname) ? ' active' : ''}`}>{n.icon}<span>{n.label}</span></NavLink>
          ))}
        </div>
      ))}
      <div className="side-foot"><ThemeSwitch /></div>
    </nav>
  )
}

/** The player outlives every page (NowPlaying.tsx): a podcast or video goes on in the mini player while you browse. */
export default function App() {
  return <NowPlayingProvider><ScrollManager /><Pages /><SearchPalette pages={NAV.flatMap(g => g.items)} /></NowPlayingProvider>
}

/** A search hit in the book that is already open starts the reader again at that place (state.find). */
function ReaderPage() {
  const { state, pathname } = useLocation()
  return <Reader key={`${pathname}#${(state as { find?: number } | null)?.find ?? ''}`} />
}

function Pages() {
  const { pathname } = useLocation()
  // pages about one thing (a book, an episode, a concept) then put its own name there once it has loaded
  usePageTitle(pathname.startsWith('/playlists') ? '播放列表' : pathname.startsWith('/archive') ? '阅读档案'
    : pathname === '/' ? null : NAV.flatMap(g => g.items).find(n => isOn(n, pathname))?.label)
  // the reader takes the whole screen: no sidebar, no tab bar
  if (pathname.startsWith('/read/')) return (
    <Suspense fallback={<div className="rd-boot" />}>
      <Routes><Route path="/read/:id" element={<ReaderPage />} /></Routes>
    </Suspense>
  )
  return (
    <div className="shell">
      <Side pathname={pathname} />
      <TabBar />
      <main className="main">
        <button className="page-search" onClick={openSearch} aria-label="搜索全部内容">{Icon.search}</button>
        <WakeBanner />
        <Suspense fallback={<Skeleton h={320} />}>
          <Routes>
            <Route path="/" element={<Overview />} />
            <Route path="/library" element={<Library />} />
            <Route path="/library/:id" element={<BookDetail />} />
            <Route path="/media" element={<MediaList />} />
            <Route path="/podcasts" element={<OldListRedirect type="podcast" />} />
            <Route path="/podcasts/:id" element={<Episode type="podcast" />} />
            <Route path="/videos" element={<OldListRedirect type="video" />} />
            <Route path="/videos/:id" element={<Episode type="video" />} />
            <Route path="/notes" element={<NotesPage />} />
            <Route path="/knowledge" element={<KnowledgePage />} />
            <Route path="/archive" element={<ArchivePage />} />
            <Route path="/articles" element={<Articles />} />
            <Route path="/playlists" element={<Playlists />} />
            <Route path="/playlists/:id" element={<Playlists />} />
            <Route path="/playlists/source/:source" element={<Playlists />} />
            <Route path="/concept/:id" element={<ConceptPage />} />
            <Route path="/review" element={<Review />} />
            <Route path="/graph" element={<GraphPage />} />
            <Route path="/cross-book" element={<CrossBook />} />
            <Route path="/insights" element={<Insights />} />
            <Route path="/growth" element={<Growth />} />
            <Route path="*" element={<div className="empty">没有这个页面。<NavLink to="/" style={{ color: 'var(--accent)' }}>回到今天</NavLink></div>} />
          </Routes>
        </Suspense>
      </main>
    </div>
  )
}
