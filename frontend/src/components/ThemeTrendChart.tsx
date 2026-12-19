import { useEffect, useMemo, useRef, useState } from 'react'

export type TrendPoint = { date: string; score: number | null; zt: number | null; stage: string }
export type TrendSeries = { code: string; name: string; points: TrendPoint[] }
export type TrendHistory = { dates: string[]; series: Record<string, TrendSeries> }

const colors = ['#f43f5e', '#f59e0b', '#38bdf8', '#a78bfa', '#34d399', '#fb7185', '#22d3ee', '#f472b6', '#84cc16', '#eab308']
export const colorOf = (code: string) => {
  let hash = 0
  for (let i = 0; i < code.length; i += 1) hash = (hash * 31 + code.charCodeAt(i)) % 997
  return colors[hash % colors.length]
}

function smooth(points: Array<{ x: number; y: number }>): string {
  if (points.length === 0) return ''
  if (points.length === 1) return `M ${points[0].x} ${points[0].y}`
  let d = `M ${points[0].x} ${points[0].y}`
  for (let i = 0; i < points.length - 1; i += 1) {
    const p0 = points[i - 1] || points[i]
    const p1 = points[i]
    const p2 = points[i + 1]
    const p3 = points[i + 2] || p2
    const c1x = p1.x + (p2.x - p0.x) / 6
    const c1y = p1.y + (p2.y - p0.y) / 6
    const c2x = p2.x - (p3.x - p1.x) / 6
    const c2y = p2.y - (p3.y - p1.y) / 6
    d += ` C ${c1x.toFixed(2)} ${c1y.toFixed(2)}, ${c2x.toFixed(2)} ${c2y.toFixed(2)}, ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`
  }
  return d
}

type ChartPoint = { x: number; y: number; score: number | null }

function buildSegments(points: ChartPoint[]) {
  const paths: Array<Array<{ x: number; y: number }>> = []
  const bridges: Array<[ChartPoint, ChartPoint]> = []
  let current: Array<{ x: number; y: number }> = []
  let gap: ChartPoint[] = []
  let previous: ChartPoint | null = null
  for (const point of points) {
    if (point.score == null) {
      if (current.length) gap.push(point)
      continue
    }
    if (!current.length) {
      current = [point]
      gap = []
      previous = point
      continue
    }
    if (gap.length > 0) {
      paths.push(current)
      if (gap.length <= 2 && previous) bridges.push([previous, point])
      current = [point]
      gap = []
    } else {
      current.push(point)
    }
    previous = point
  }
  if (current.length) paths.push(current)
  return { paths, bridges }
}

export default function ThemeTrendChart({
  history,
  available = [],
  onAdd,
  onRemove,
  hiddenCodes = [],
  onToggleTopic,
  hideControls = false,
}: {
  history: TrendHistory
  available?: Array<{ code: string; name: string; score?: number | null }>
  onAdd?: (code: string) => void
  onRemove?: (code: string) => void
  hiddenCodes?: string[]
  onToggleTopic?: (code: string) => void
  hideControls?: boolean
}) {
  const series = useMemo(
    () => Object.values(history.series || {}).filter(item => item.points.some(p => p.score != null)),
    [history],
  )
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  const [hover, setHover] = useState<number | null>(null)
  const [isMobile, setIsMobile] = useState(false)
  const svgRef = useRef<SVGSVGElement>(null)

  useEffect(() => {
    const media = window.matchMedia('(max-width: 640px)')
    const apply = () => setIsMobile(media.matches)
    apply()
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [])

  const visible = series.filter(item => !hidden.has(item.code) && !hiddenCodes.includes(item.code))
  const dates = history.dates
  const count = dates.length

  const W = isMobile ? 360 : 760
  const H = isMobile ? 224 : 236
  const M = isMobile ? { left: 28, right: 8, top: 10, bottom: 26 } : { left: 38, right: 14, top: 14, bottom: 30 }
  const plotW = W - M.left - M.right
  const plotH = H - M.top - M.bottom
  const xOf = (index: number, c: number) => M.left + (c <= 1 ? plotW / 2 : (plotW * index) / (c - 1))
  const yOf = (score: number) => M.top + ((100 - score) / 100) * plotH

  if (!series.length || count < 2) return null

  const handleMove = (clientX: number) => {
    const svg = svgRef.current
    if (!svg) return
    const rect = svg.getBoundingClientRect()
    const scale = W / rect.width
    const x = (clientX - rect.left) * scale
    const ratio = (x - M.left) / plotW
    const index = Math.round(ratio * (count - 1))
    setHover(Math.max(0, Math.min(count - 1, index)))
  }

  const onKeyDown = (event: React.KeyboardEvent) => {
    const current = hover ?? count - 1
    if (event.key === 'ArrowLeft') { setHover(Math.max(0, current - 1)); event.preventDefault() }
    if (event.key === 'ArrowRight') { setHover(Math.min(count - 1, current + 1)); event.preventDefault() }
    if (event.key === 'Escape') setHover(null)
  }

  const hoverX = hover == null ? null : xOf(hover, count)
  const hoverLabel = hover == null ? '' : dates[hover]
  const tickIndexes = count <= 6 ? dates.map((_, i) => i) : isMobile ? [0, Math.floor((count - 1) / 2), count - 1] : [0, Math.floor((count - 1) / 3), Math.floor(((count - 1) * 2) / 3), count - 1]

  return (
    <section className="rounded-xl border border-border/60 bg-card/70 p-3" aria-label="题材强度变化曲线">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h3 className="text-[12.5px] font-semibold">题材强度 · 近{count}日变化</h3>
          <p className="mt-0.5 text-[10px] text-muted-foreground">0–100 分，虚线为 75 分主升线；缺失日以虚线连接；悬停或左右方向键查看每日</p>
        </div>
        {!hideControls && <div className="flex flex-wrap items-center gap-2 text-[10.5px] text-muted-foreground">
          <span className="hidden sm:inline">已选 {series.length}/8</span>
          {onAdd && available.length > 0 && (
            <select
              aria-label="添加题材曲线"
              value=""
              disabled={series.length >= 8}
              onChange={event => { if (event.target.value) onAdd(event.target.value) }}
              className="h-7 rounded-md border border-border/60 bg-transparent px-1.5 text-[11px] outline-none focus-visible:ring-2 focus-visible:ring-primary/60 disabled:opacity-50"
            >
              <option value="">＋ 添加题材曲线</option>
              {available.map(item => <option key={item.code} value={item.code}>{item.name}{item.score == null ? '' : ` · ${item.score.toFixed(0)}`}</option>)}
            </select>
          )}
          <span className="text-[10px] text-muted-foreground">数据来自每日 16:33 快照</span>
        </div>}
      </div>

      <div className="relative mt-2 overflow-x-auto">
        <svg
          ref={svgRef}
          viewBox={`0 0 ${W} ${H}`}
          className="h-auto w-full touch-pan-y focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
          role="img"
          aria-label={`题材强度近${count}日变化，最新日期 ${dates[count - 1]}`}
          tabIndex={0}
          onPointerMove={event => handleMove(event.clientX)}
          onPointerDown={event => handleMove(event.clientX)}
          onPointerLeave={event => { if (event.pointerType === 'mouse') setHover(null) }}
          onKeyDown={onKeyDown}
          onBlur={() => setHover(null)}
        >
          {[0, 25, 50, 75, 100].map(level => (
            <g key={level}>
              <line
                x1={M.left}
                x2={W - M.right}
                y1={yOf(level)}
                y2={yOf(level)}
                stroke={level === 75 ? 'hsl(var(--stock-up) / .45)' : 'hsl(var(--border) / .35)'}
                strokeDasharray={level === 75 ? '5 4' : undefined}
                vectorEffect="non-scaling-stroke"
              />
              <text x={M.left - 6} y={yOf(level) + 3} textAnchor="end" fontSize={isMobile ? 10 : 9} fill="hsl(var(--muted-foreground))">
                {level}
              </text>
            </g>
          ))}
          <text x={W - M.right} y={yOf(75) - 4} textAnchor="end" fontSize="8.5" fill="hsl(var(--stock-up) / .8)">主升线</text>

          {visible.map(item => {
            const color = colorOf(item.code)
            const raw = item.points.map((point, index) => ({
              x: xOf(index, count),
              y: point.score == null ? 0 : yOf(point.score),
              score: point.score,
            }))
            return (
              <g key={item.code} onClick={onToggleTopic ? () => onToggleTopic(item.code) : undefined} style={onToggleTopic ? { cursor: 'pointer' } : undefined}>
                {onToggleTopic && <title>点击隐藏 {item.name} 趋势线</title>}
                {buildSegments(raw).paths.map((segment, index) => (
                  <path key={index} d={smooth(segment)} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
                ))}
                {buildSegments(raw).bridges.map(([from, to], index) => (
                  <line key={`gap-${index}`} x1={from.x} y1={from.y} x2={to.x} y2={to.y} stroke={color} strokeWidth="1.6" strokeDasharray="4 3" opacity="0.75" vectorEffect="non-scaling-stroke" />
                ))}
                {raw.map((point, index) => point.score == null ? null : (
                  <circle key={index} cx={point.x} cy={point.y} r="2.4" fill="hsl(var(--card))" stroke={color} strokeWidth="1.6" vectorEffect="non-scaling-stroke" />
                ))}
              </g>
            )
          })}

          {tickIndexes.map(index => (
            <text key={dates[index]} x={xOf(index, count)} y={H - 8} textAnchor={index === 0 ? 'start' : index === count - 1 ? 'end' : 'middle'} fontSize={isMobile ? 10 : 9} fill="hsl(var(--muted-foreground))">
              {dates[index].slice(5)}
            </text>
          ))}

          {hover != null && (
            <g aria-hidden="true">
              <line x1={hoverX!} x2={hoverX!} y1={M.top} y2={M.top + plotH} stroke="hsl(var(--muted-foreground) / .5)" strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />
              {visible.map(item => {
                const point = item.points[hover]
                if (point?.score == null) return null
                const color = colorOf(item.code)
                return <circle key={item.code} cx={xOf(hover, count)} cy={yOf(point.score)} r="4" fill={color} stroke="hsl(var(--card))" strokeWidth="1.5" />
              })}
            </g>
          )}
        </svg>

        {hover != null && (
          <div
            className="pointer-events-none absolute top-1 z-10 min-w-[132px] rounded-md border border-border/60 bg-background/95 px-2 py-1.5 text-[10.5px] shadow-lg backdrop-blur"
            style={{ left: `clamp(4%, ${(xOf(hover, count) / W) * 100}%, 78%)` }}
          >
            <div className="mb-1 font-medium tabular-nums">{hoverLabel}</div>
            {visible.map(item => (
              <div key={item.code} className="flex items-center justify-between gap-3 tabular-nums">
                <span className="flex items-center gap-1.5 text-muted-foreground">
                  <i className="inline-block h-0.5 w-2.5" style={{ background: colorOf(item.code) }} />
                  {item.name}
                </span>
                <span className="text-foreground">
                  {item.points[hover]?.score == null ? '—' : item.points[hover].score.toFixed(1)}
                  <span className="ml-1 text-[9px] text-muted-foreground">/ 涨停 {item.points[hover]?.zt ?? '—'}</span>
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {!hideControls && <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[10.5px]">
        {series.map(item => {
          const color = colorOf(item.code)
          const active = !hidden.has(item.code)
          const latest = item.points[item.points.length - 1]
          const first = item.points.find(point => point.score != null)
          const delta = latest?.score != null && first?.score != null ? latest.score - first.score : null
          return (
            <span key={item.code} className={`inline-flex items-center rounded border border-border/40 ${active ? '' : 'opacity-40'}`}>
              <button
                type="button"
                aria-pressed={active}
                onClick={() => setHidden(prev => {
                  const next = new Set(prev)
                  if (next.has(item.code)) next.delete(item.code)
                  else next.add(item.code)
                  return next
                })}
                className="inline-flex items-center gap-1.5 rounded-l px-1 py-0.5 transition-opacity hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
              >
                <i className="inline-block h-0.5 w-3 rounded-full" style={{ background: color }} />
                <span className="text-muted-foreground">{item.name}</span>
                <b className="tabular-nums text-foreground">{latest?.score == null ? '—' : latest.score.toFixed(1)}</b>
                {delta != null && (
                  <span className={`tabular-nums ${delta >= 0 ? 'text-rose-300' : 'text-emerald-300'}`}>
                    {delta >= 0 ? '▲' : '▼'}{Math.abs(delta).toFixed(1)}
                  </span>
                )}
              </button>
              {onRemove && series.length > 1 && (
                <button
                  type="button"
                  aria-label={`移除 ${item.name} 曲线`}
                  onClick={() => onRemove(item.code)}
                  className="rounded-r px-1 py-0.5 text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
                >
                  ×
                </button>
              )}
            </span>
          )
        })}
      </div>}
    </section>
  )
}
