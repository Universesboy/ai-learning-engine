import { useState } from 'react'
import { SortOption, SortSelect } from '../sort'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { patch, post } from '../api'
import { useApi } from '../hooks'
import { ErrorBox, Skeleton, Toast } from '../components/ui'
import { playlistLink } from '../components/Organize'
import {
  Playlist, PlaylistItem, PlaylistSummary, SOURCE_LABEL, SourceOrder, SourcePlaylistSummary, fmtDuration, fmtTime,
  setSourceOrder, sourceListApi, sourceListId, sourceOrder,
} from '../media'

/** 播放列表: the learner's own ordered lists of podcast and video episodes. */
export default function Playlists() {
  const { id, source } = useParams()
  return source ? <SourcePlaylistPage name={source} /> : id && /^\d+$/.test(id) ? <PlaylistPage id={Number(id)} /> : <PlaylistIndex />
}

function PlaylistIndex() {
  const { data, error, reload } = useApi<PlaylistSummary[]>('/playlists')
  const sources = useApi<SourcePlaylistSummary[]>('/playlists/sources')
  const [name, setName] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const nav = useNavigate()
  if (error) return <ErrorBox message={error} retry={reload} />
  const create = async () => {
    try { const p = await post<Playlist>('/playlists', { name }); nav(`/playlists/${p.id}`) } catch (e: any) { setMsg(e.message) }
  }
  return (
    <div className="fade-in">
      <div className="page-head">
        <div>
          <p className="faint crumbs"><Link to="/media">听看</Link></p>
          <h1>播放列表</h1>
          <p className="muted">按你想听的顺序把播客和视频排在一起，从列表里播放时会自动接下一集。</p>
        </div>
      </div>
      <form className="row pl-new" onSubmit={e => { e.preventDefault(); if (name.trim()) create() }}>
        <input value={name} onChange={e => setName(e.target.value)} placeholder="新播放列表，比如：美股投资系列" maxLength={40} aria-label="新播放列表名" />
        <button className="btn" disabled={!name.trim()}>新建</button>
      </form>
      {!data ? <Skeleton h={200} /> : data.length === 0
        ? <div className="empty">还没有播放列表。新建一个，再到单集页点「＋ 播放列表」把节目加进来。</div>
        : <div className="panel ep-list">{data.map(p => (
          <Link key={p.id} to={`/playlists/${p.id}`} className="ep-row">
            <div className="ep-row-main">
              <h3 className="ep-row-title">{p.name}</h3>
              <p className="faint ep-row-meta"><span>{p.count} 集</span><span>{fmtDuration(p.duration_sec)}</span>{p.done > 0 && <span>听完 {p.done}</span>}</p>
            </div>
          </Link>
        ))}</div>}
      <h2 className="pl-group">按来源 <span className="faint pl-group-note">每个来源自动一个列表，新导入的会自己进来</span></h2>
      {sources.error ? <ErrorBox message={sources.error} retry={sources.reload} />
        : !sources.data ? <Skeleton h={160} /> : sources.data.length === 0
          ? <div className="empty">还没有设了来源的节目。在单集页或「整理」里给节目选来源后，这里会自动出现对应的列表。</div>
          : <div className="panel ep-list">{sources.data.map(s => (
            <Link key={s.name} to={`/playlists/source/${encodeURIComponent(s.name)}`} className="ep-row">
              <div className="ep-row-main">
                <h3 className="ep-row-title">{s.name}</h3>
                <p className="faint ep-row-meta"><span>{s.count} 集</span><span>{fmtDuration(s.duration_sec)}</span>{s.done > 0 && <span>听完 {s.done}</span>}</p>
              </div>
            </Link>
          ))}</div>}
      <Toast text={msg} onClose={() => setMsg(null)} />
    </div>
  )
}

const ORDERS: SortOption<PlaylistItem>[] = [{ key: 'new', label: '最新在前' }, { key: 'old', label: '最早在前' }]

/** The automatic list of one 来源: every episode with that 来源, by date. Change an episode's 来源 to move it. */
function SourcePlaylistPage({ name }: { name: string }) {
  const [order, setOrder] = useState<SourceOrder>(sourceOrder)
  const { data, error, reload } = useApi<Playlist>(sourceListApi(name, order))
  if (error) return <ErrorBox message={error} retry={reload} />
  const pick = (k: string) => { const o: SourceOrder = k === 'old' ? 'old' : 'new'; setSourceOrder(o); setOrder(o) }
  const items = data?.items ?? []
  const listId = sourceListId(data?.name ?? name)
  const total = items.reduce((s, x) => s + (x.duration_sec ?? 0), 0)
  const firstUnheard = items.find(x => !x.completed_at) ?? items[0]
  return (
    <div className="fade-in">
      <p className="faint crumbs"><Link to="/playlists">播放列表</Link></p>
      <h1 className="ep-title">{data?.name ?? name}</h1>
      <p className="muted pl-auto-note">按来源自动生成：来源是「{data?.name ?? name}」的节目都在这里，想移出就改那一集的来源。</p>
      {!data ? <Skeleton h={300} /> : <>
        <div className="row pl-head">
          <span className="faint grow">{items.length} 集，共 {fmtDuration(total)}{items.some(x => x.completed_at) ? `，听完 ${items.filter(x => x.completed_at).length}` : ''}</span>
          <SortSelect options={ORDERS} value={order} onChange={pick} />
          {firstUnheard && <Link className="btn" to={playlistLink(listId, firstUnheard, true)}>{firstUnheard === items[0] && !items[0].position_sec ? '从头播放' : '接着播放'}</Link>}
        </div>
        {items.length === 0
          ? <div className="empty">这个来源现在没有节目了。</div>
          : <ol className="panel pl-items">
            {items.map((x, i) => (
              <li key={x.id} className="pl-item">
                <span className="num faint pl-ord">{i + 1}</span>
                <Link to={playlistLink(listId, x)} className="grow pl-item-main">
                  <b className="pl-item-title">{x.title}</b>
                  <span className="faint ep-row-meta">
                    <span>{SOURCE_LABEL[x.source_type]}</span>{x.published_at && <span>{x.published_at.slice(0, 10)}</span>}<span>{fmtDuration(x.duration_sec)}</span>
                    {x.completed_at ? <span>听完</span> : (x.position_sec ?? 0) > 5 ? <span>听到 {fmtTime(x.position_sec)}</span> : null}
                  </span>
                </Link>
              </li>
            ))}
          </ol>}
      </>}
    </div>
  )
}

function PlaylistPage({ id }: { id: number }) {
  const { data, error, reload, setData } = useApi<Playlist>(`/playlists/${id}`)
  const [editing, setEditing] = useState(false)
  const [name, setName] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const [drag, setDrag] = useState<number | null>(null)
  const nav = useNavigate()
  if (error) return <ErrorBox message={error} retry={reload} />
  if (!data) return <Skeleton h={300} />
  const items = data.items
  const save = async (order: PlaylistItem[]) => {
    setData({ ...data, items: order })   // move at once; the server answer confirms it
    try { setData(await post<Playlist>(`/playlists/${id}/order`, { book_ids: order.map(x => x.id) })) } catch (e: any) { setMsg(e.message); reload() }
  }
  const move = (i: number, j: number) => {
    if (j < 0 || j >= items.length || i === j) return
    const n = [...items]; const [x] = n.splice(i, 1); n.splice(j, 0, x); save(n)
  }
  const remove = async (x: PlaylistItem) => {
    try { setData(await post<Playlist>(`/playlists/${id}/items/remove`, { book_id: x.id })); setMsg(`已移除「${x.title}」`) } catch (e: any) { setMsg(e.message) }
  }
  const total = items.reduce((s, x) => s + (x.duration_sec ?? 0), 0)
  const firstUnheard = items.find(x => !x.completed_at) ?? items[0]
  return (
    <div className="fade-in">
      <p className="faint crumbs"><Link to="/playlists">播放列表</Link></p>
      {editing ? (
        <form className="row" onSubmit={async e => {
          e.preventDefault()
          try { setData(await patch<Playlist>(`/playlists/${id}`, { name })); setEditing(false) } catch (er: any) { setMsg(er.message) }
        }}>
          <input value={name} onChange={e => setName(e.target.value)} maxLength={40} autoFocus aria-label="播放列表名" />
          <button className="btn small" disabled={!name.trim()}>保存</button>
          <button type="button" className="btn small ghost" onClick={() => setEditing(false)}>取消</button>
        </form>
      ) : <h1 className="ep-title">{data.name} <button className="link-btn edit-btn" onClick={() => { setName(data.name); setEditing(true) }}>改名</button></h1>}
      <div className="row pl-head">
        <span className="faint grow">{items.length} 集，共 {fmtDuration(total)}{items.some(x => x.completed_at) ? `，听完 ${items.filter(x => x.completed_at).length}` : ''}</span>
        {firstUnheard && <Link className="btn" to={playlistLink(id, firstUnheard, true)}>{firstUnheard === items[0] && !items[0].position_sec ? '从头播放' : '接着播放'}</Link>}
        <button className="link-btn danger" onClick={async () => {
          if (!window.confirm(`删除播放列表「${data.name}」？里面的节目不会被删除。`)) return
          try { await post(`/playlists/${id}/delete`); nav('/playlists') } catch (e: any) { setMsg(e.message) }
        }}>删除列表</button>
      </div>
      {items.length === 0
        ? <div className="empty">列表是空的。到播客或视频的单集页点「＋ 播放列表」把节目加进来。</div>
        : <ol className="panel pl-items">
          {items.map((x, i) => (
            <li key={x.id} className={`pl-item${drag === i ? ' dragging' : ''}`} draggable
              onDragStart={e => { setDrag(i); e.dataTransfer.effectAllowed = 'move' }}
              onDragOver={e => { e.preventDefault() }}
              onDrop={e => { e.preventDefault(); if (drag != null) move(drag, i); setDrag(null) }}
              onDragEnd={() => setDrag(null)}>
              <span className="pl-grip faint" aria-hidden>⋮⋮</span>
              <span className="num faint pl-ord">{i + 1}</span>
              <Link to={playlistLink(id, x)} className="grow pl-item-main">
                <b className="pl-item-title">{x.title}</b>
                <span className="faint ep-row-meta">
                  <span>{SOURCE_LABEL[x.source_type]}</span>{x.series && <span>{x.series}</span>}<span>{fmtDuration(x.duration_sec)}</span>
                  {x.completed_at ? <span>听完</span> : (x.position_sec ?? 0) > 5 ? <span>听到 {fmtTime(x.position_sec)}</span> : null}
                </span>
              </Link>
              <span className="cat-actions">
                <button className="icon-btn" disabled={i === 0} onClick={() => move(i, i - 1)} aria-label="上移">↑</button>
                <button className="icon-btn" disabled={i === items.length - 1} onClick={() => move(i, i + 1)} aria-label="下移">↓</button>
                <button className="link-btn" onClick={() => remove(x)}>移除</button>
              </span>
            </li>
          ))}
        </ol>}
      <Toast text={msg} onClose={() => setMsg(null)} />
    </div>
  )
}
