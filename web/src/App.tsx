import { lazy, Suspense } from 'react'
import { NavLink, Route, Routes } from 'react-router-dom'
import { BrandMark, Icon, Skeleton } from './components/ui'
import { ThemePref, useTheme } from './hooks'
import Overview from './pages/Overview'
import Library from './pages/Library'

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

const NAV = [
  { to: '/', label: '总览', icon: Icon.overview, end: true },
  { to: '/library', label: '知识库', icon: Icon.library },
  { to: '/podcasts', label: '播客', icon: Icon.podcast },
  { to: '/videos', label: '视频', icon: Icon.video, optional: true },
  { to: '/notes', label: '我的想法', icon: Icon.notes, optional: true },
  { to: '/review', label: '复习', icon: Icon.review },
  { to: '/graph', label: '知识图谱', icon: Icon.graph },
  { to: '/cross-book', label: '跨书学习', icon: Icon.cross, optional: true },
  { to: '/insights', label: '学习洞察', icon: Icon.insights },
  { to: '/growth', label: '个人成长', icon: Icon.growth },
]

function ThemeSwitch() {
  const [theme, setTheme] = useTheme()
  const opts: [ThemePref, string][] = [['system', '自动'], ['light', '浅色'], ['dark', '深色']]
  return (
    <div className="theme-switch" role="group" aria-label="主题">
      {opts.map(([v, l]) => <button key={v} aria-pressed={theme === v} onClick={() => setTheme(v)}>{l}</button>)}
    </div>
  )
}

export default function App() {
  return (
    <div className="shell">
      <nav className="side" aria-label="主导航">
        <div className="brand"><BrandMark />AI Learning Engine</div>
        {NAV.map(n => (
          <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => `nav-link${isActive ? ' active' : ''}${n.optional ? ' optional' : ''}`}>
            {n.icon}<span>{n.label}</span>
          </NavLink>
        ))}
        <div className="side-foot"><ThemeSwitch /></div>
      </nav>
      <main className="main">
        <Suspense fallback={<Skeleton h={320} />}>
          <Routes>
            <Route path="/" element={<Overview />} />
            <Route path="/library" element={<Library />} />
            <Route path="/library/:id" element={<BookDetail />} />
            <Route path="/podcasts" element={<MediaList type="podcast" />} />
            <Route path="/podcasts/:id" element={<Episode type="podcast" />} />
            <Route path="/videos" element={<MediaList type="video" />} />
            <Route path="/videos/:id" element={<Episode type="video" />} />
            <Route path="/notes" element={<NotesPage />} />
            <Route path="/playlists" element={<Playlists />} />
            <Route path="/playlists/:id" element={<Playlists />} />
            <Route path="/concept/:id" element={<ConceptPage />} />
            <Route path="/review" element={<Review />} />
            <Route path="/graph" element={<GraphPage />} />
            <Route path="/cross-book" element={<CrossBook />} />
            <Route path="/insights" element={<Insights />} />
            <Route path="/growth" element={<Growth />} />
            <Route path="*" element={<div className="empty">没有这个页面。<NavLink to="/" style={{ color: 'var(--iris)' }}>回到总览</NavLink></div>} />
          </Routes>
        </Suspense>
      </main>
    </div>
  )
}
