import { useEffect, useState } from 'react'
import { colorOf, type TrendHistory } from './ThemeTrendChart'

function useMobile() {
  const [mobile, setMobile] = useState(false)
  useEffect(() => {
    const media = window.matchMedia('(max-width: 640px)')
    const apply = () => setMobile(media.matches)
    apply()
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [])
  return mobile
}

function seriesList(history: TrendHistory) {
  return Object.values(history.series || {}).filter(item => item.points.some(point => point.score != null))
}

export function ThemeBumpChart({ history }: { history: TrendHistory }) {
  const mobile = useMobile()
  const dates = history.dates
  const series = seriesList(history)
  const W = mobile ? 360 : 720
  const H = Math.max(mobile ? 220 : 236, 72 + series.length * (mobile ? 30 : 34))
  const M = mobile ? { left: 34, right: 88, top: 14, bottom: 24 } : { left: 48, right: 130, top: 16, bottom: 24 }
  const plotW = W - M.left - M.right
  const plotH = H - M.top - M.bottom
  const count = dates.length
  const xOf = (index: number) => M.left + (count <= 1 ? plotW / 2 : (plotW * index) / (count - 1))
  const yOf = (rank: number) => M.top + ((rank - 0.5) / Math.max(1, series.length)) * plotH

  // 每日按强度排序得到名次
  const ranks: Record<string, Array<number | null>> = {}
  series.forEach(item => { ranks[item.code] = dates.map(() => null) })
  dates.forEach((_, dayIndex) => {
    const scored = series
      .map(item => ({ code: item.code, score: item.points[dayIndex]?.score }))
      .filter((item): item is { code: string; score: number } => item.score != null)
      .sort((a, b) => b.score - a.score)
    scored.forEach((item, rankIndex) => { ranks[item.code][dayIndex] = rankIndex + 1 })
  })

  const tickIndexes = count <= 5 ? dates.map((_, index) => index) : mobile ? [0, Math.floor((count - 1) / 2), count - 1] : [0, Math.floor((count - 1) / 3), Math.floor(((count - 1) * 2) / 3), count - 1]

  return <section className="rounded-xl border border-border/60 bg-card/70 p-3" aria-label="题材强度排名变化图">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <div>
        <h3 className="text-[12.5px] font-semibold">题材强度 · 排名变化</h3>
        <p className="mt-0.5 text-[10px] text-muted-foreground">纵轴为所选题材每日强度名次（1 在最上）；线越平稳、越靠上越强。</p>
      </div>
      <span className="text-[10px] text-muted-foreground">数据来自每日 16:33 快照</span>
    </div>
    <div className="mt-2 overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={`${series.length} 个题材近 ${count} 日排名变化`}>
        {series.map((item, index) => (
          <text key={`rank-${item.code}`} x={M.left - 8} y={yOf(index + 1) + 3} textAnchor="end" fontSize={mobile ? 9 : 10} fill="hsl(var(--muted-foreground))">{index + 1}</text>
        ))}
        {tickIndexes.map(dayIndex => (
          <text key={dates[dayIndex]} x={xOf(dayIndex)} y={H - 7} textAnchor={dayIndex === 0 ? 'start' : dayIndex === count - 1 ? 'end' : 'middle'} fontSize={mobile ? 9 : 9} fill="hsl(var(--muted-foreground))">{dates[dayIndex].slice(5)}</text>
        ))}
        {series.map(item => {
          const color = colorOf(item.code)
          const values = ranks[item.code]
          let path = ''
          const points: Array<{ x: number; y: number; index: number }> = []
          const bridges: Array<[{ x: number; y: number }, { x: number; y: number }]> = []
          let previousValid: { x: number; y: number; index: number } | null = null
          values.forEach((rank, dayIndex) => {
            if (rank == null) return
            const point = { x: xOf(dayIndex), y: yOf(rank), index: dayIndex }
            if (previousValid && dayIndex - previousValid.index > 1 && dayIndex - previousValid.index <= 3) {
              bridges.push([previousValid, point])
            }
            previousValid = point
            points.push(point)
            path += `${path ? ' L' : 'M'} ${point.x.toFixed(1)} ${point.y.toFixed(1)}`
          })
          const last = points[points.length - 1]
          return <g key={item.code}>
            {path && <path d={path} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />}
            {bridges.map(([from, to], index) => <line key={`bridge-${index}`} x1={from.x} y1={from.y} x2={to.x} y2={to.y} stroke={color} strokeWidth="1.5" strokeDasharray="4 3" opacity="0.65" />)}
            {points.map(point => <circle key={point.index} cx={point.x} cy={point.y} r="3" fill="hsl(var(--card))" stroke={color} strokeWidth="1.6" />)}
            {last && <text x={last.x + 7} y={last.y + 3} fontSize={mobile ? 8.5 : 10} fill={color}>{item.name.length > 8 ? `${item.name.slice(0, 8)}…` : item.name}</text>}
          </g>
        })}
      </svg>
    </div>
  </section>
}

export function ThemeHeatmap({ history }: { history: TrendHistory }) {
  const dates = history.dates
  const series = seriesList(history)
  return <section className="rounded-xl border border-border/60 bg-card/70 p-3" aria-label="题材强度热力图">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <div>
        <h3 className="text-[12.5px] font-semibold">题材强度 · 热力图</h3>
        <p className="mt-0.5 text-[10px] text-muted-foreground">行是题材、列是日期，颜色从蓝到红表示当日强度升高；空格表示当日无快照。</p>
      </div>
      <span className="text-[10px] text-muted-foreground">0–100 分</span>
    </div>
    <div className="mt-2 overflow-x-auto">
      <table className="w-full table-fixed border-separate border-spacing-0.5 text-[9.5px]">
        <thead>
          <tr>
            <th className="w-[68px] text-left font-medium text-muted-foreground">题材</th>
            {dates.map(date => <th key={date} className="text-center text-[8px] font-normal tabular-nums text-muted-foreground">{date.slice(5)}</th>)}
          </tr>
        </thead>
        <tbody>
          {series.map(item => <tr key={item.code}>
            <th className="truncate text-left font-medium" title={item.name}>{item.name}</th>
            {dates.map((date, dayIndex) => {
              const score = item.points[dayIndex]?.score
              const background = score == null
                ? 'hsl(var(--muted) / .35)'
                : score < 45 ? 'rgba(59, 130, 246, .20)'
                  : score < 60 ? 'rgba(20, 184, 166, .32)'
                    : score < 75 ? 'rgba(245, 158, 11, .44)'
                      : score < 85 ? 'rgba(249, 115, 22, .62)'
                        : 'rgba(244, 63, 94, .78)'
              return <td key={`${item.code}-${date}`} className="rounded text-center align-middle tabular-nums" title={`${item.name} ${date}：${score == null ? '无数据' : `${score.toFixed(1)} 分`}`} style={{ height: 24, background, color: score != null && score >= 70 ? '#fff' : undefined }}>
                {score == null ? '·' : score.toFixed(0)}
              </td>
            })}
          </tr>)}
        </tbody>
      </table>
    </div>
    <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[9px] text-muted-foreground">
      <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm" style={{ background: 'rgba(59,130,246,.35)' }} />&lt;45</span>
      <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm" style={{ background: 'rgba(20,184,166,.5)' }} />45–60</span>
      <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm" style={{ background: 'rgba(245,158,11,.7)' }} />60–75</span>
      <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm" style={{ background: 'rgba(249,115,22,.85)' }} />75–85</span>
      <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm" style={{ background: 'rgba(244,63,94,.9)' }} />85+</span>
      <span>越红越强，越蓝越弱；· 表示当日无快照</span>
    </div>
  </section>
}
