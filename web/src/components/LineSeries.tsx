import { useEffect, useRef } from 'react'
import { cssVar, useIsDark } from '../hooks'

const loadEcharts = () => import('./echartsLine').then(m => m.default)

export interface Series { name: string; data: (number | null)[]; color: string }

/** A small line chart in the dashboard's style. Missing points stay gaps; nothing is interpolated. */
export function LineSeries({ categories, series, max, unit = '', label, height = 240 }: {
  categories: string[]; series: Series[]; max?: number; unit?: string; label: string; height?: number
}) {
  const el = useRef<HTMLDivElement>(null)
  const dark = useIsDark()
  useEffect(() => {
    let chart: any, ro: ResizeObserver | undefined, disposed = false
    ;(async () => {
      const echarts = await loadEcharts()
      if (disposed || !el.current) return
      chart = echarts.init(el.current, undefined, { renderer: 'svg' })
      const ink3 = cssVar('--ink-3'), line = cssVar('--line'), font = cssVar('--font')
      chart.setOption({
        animationDuration: 500, textStyle: { fontFamily: font },
        grid: { left: 8, right: 16, top: series.length > 1 ? 30 : 12, bottom: 4, containLabel: true },
        legend: series.length > 1 ? { top: 0, left: 0, icon: 'circle', itemWidth: 8, textStyle: { color: ink3, fontSize: 12 } } : undefined,
        tooltip: {
          trigger: 'axis', backgroundColor: cssVar('--bg-raised'), borderColor: line, textStyle: { color: cssVar('--ink'), fontSize: 12 },
          valueFormatter: (v: number | null) => (v == null ? '数据不足' : `${Math.round(v)}${unit}`),
        },
        xAxis: { type: 'category', data: categories, axisLine: { lineStyle: { color: line } }, axisTick: { show: false }, axisLabel: { color: ink3, interval: 0, hideOverlap: true } },
        yAxis: { type: 'value', min: 0, max, splitLine: { lineStyle: { color: line } }, axisLabel: { color: ink3, formatter: `{value}${unit}` } },
        series: series.map(s => ({
          name: s.name, type: 'line', data: s.data, connectNulls: false, smooth: 0.25, symbol: 'circle', symbolSize: 6,
          lineStyle: { width: 2.2, color: cssVar(s.color) }, itemStyle: { color: cssVar(s.color) },
        })),
      })
      ro = new ResizeObserver(() => chart.resize())
      ro.observe(el.current)
    })()
    return () => { disposed = true; ro?.disconnect(); chart?.dispose() }
  }, [categories, series, max, unit, dark])
  return <div ref={el} style={{ height }} role="img" aria-label={label} />
}
