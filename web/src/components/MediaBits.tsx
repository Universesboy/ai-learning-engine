import { Link } from 'react-router-dom'
import { Icon } from './ui'
import { Ep, SOURCE_LABEL, fmtTime, seriesTone, sourceLink } from '../media'

/** Square tile standing in for cover art: the category's first two characters on its colour. */
export function EpTile({ e, size = 48 }: { e: Pick<Ep, 'series' | 'kind'>; size?: number }) {
  const label = (e.series ?? SOURCE_LABEL[e.kind]).replace(/^(会员|核心会员)/, '').slice(0, 2) || SOURCE_LABEL[e.kind]
  return (
    <span className="ep-tile" style={{ ['--tone' as string]: seriesTone(e.series), width: size, height: size }} aria-hidden="true">
      <span>{label}</span>{e.kind === 'video' && <i className="ep-tile-kind">{Icon.video}</i>}
    </span>
  )
}

/** Ring showing how much of an episode has been heard. */
export function Ring({ value, size = 34 }: { value: number | null; size?: number }) {
  const r = (size - 4) / 2, c = 2 * Math.PI * r, v = Math.max(0, Math.min(1, value ?? 0))
  return (
    <svg className="ring" width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
      <circle cx={size / 2} cy={size / 2} r={r} className="ring-track" />
      {v > 0 && <circle cx={size / 2} cy={size / 2} r={r} className="ring-fill" strokeDasharray={`${c * v} ${c}`} transform={`rotate(-90 ${size / 2} ${size / 2})`} />}
      <path d={`M${size / 2 - 3} ${size / 2 - 5} l7 5 -7 5z`} className="ring-play" />
    </svg>
  )
}

/** A card for the 继续收听 shelf. */
export function ResumeCard({ e }: { e: Ep }) {
  const left = Math.max(0, (e.duration_sec ?? 0) - (e.position_sec ?? 0))
  return (
    <Link to={sourceLink(e.kind, e.id)} className="resume-card">
      <EpTile e={e} size={56} />
      <span className="resume-text">
        <b>{e.title}</b>
        <span className="faint num">{!e.duration_sec ? `听到 ${fmtTime(e.position_sec)}` : left <= 0 ? '快听完了' : left < 60 ? '不到 1 分钟' : `还剩 ${Math.round(left / 60)} 分钟`}</span>
        <span className="resume-bar"><i style={{ width: `${Math.round((e.listened ?? 0) * 100)}%` }} /></span>
      </span>
    </Link>
  )
}
