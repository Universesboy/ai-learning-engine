import { DIMS, DimScore, LEVEL_LABEL } from '../api'

/** Five mastery dimensions as bars: the solid part is the shown score (evidence x recall now), the faint
 *  part up to the evidence score is what has faded since the last review. */
export function DimBars({ dims }: { dims: Record<string, DimScore> }) {
  return (
    <div className="dim-bars">
      {DIMS.map(d => {
        const v = dims[d]
        const faded = v && v.n ? Math.max(0, v.score - v.shown) : 0
        return (
          <div key={d} className="dim-row" title={v?.n ? `证据 ${Math.round(v.score)} 分（${v.n} 次作答）${v.recall != null ? `，现在记住的概率 ${Math.round(v.recall * 100)}%` : ''}` : '还没有作答'}>
            <span className="dim-name">{LEVEL_LABEL[d]}</span>
            <span className="dim-track" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={v?.n ? Math.round(v.shown) : 0} aria-label={LEVEL_LABEL[d]}>
              <i className={`d-${d}`} style={{ width: `${v?.n ? v.shown : 0}%` }} />
              {faded > 0 && <i className="faded" style={{ width: `${faded}%` }} />}
            </span>
            <span className="num dim-val">{v?.n ? Math.round(v.shown) : '—'}</span>
          </div>
        )
      })}
    </div>
  )
}
