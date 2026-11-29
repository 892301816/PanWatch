import { useState } from 'react'
import type { SentimentHistoryPoint } from '@panwatch/api'

const STAGE_COLORS: Record<string, string> = {
  高潮: '#dc2626',
  发酵: '#ea580c',
  分歧: '#7c3aed',
  高低切换: '#7c3aed',
  修复: '#2563eb',
  震荡: '#64748b',
  退潮初期: '#059669',
  退潮: '#059669',
  冰点: '#475569',
}

const colorOf = (stage: string) => STAGE_COLORS[stage] || '#64748b'

export default function SentimentTrend({ points }: { points: SentimentHistoryPoint[] }) {
  const [active, setActive] = useState<number | null>(null)
  if (!points.length) return null

  const width = 560
  const height = 96
  const padTop = 10
  const padBottom = 18
  const step = width / Math.max(1, points.length - 1)
  const usable = height - padTop - padBottom
  const y = (score: number) => padTop + (1 - Math.max(0, Math.min(100, score)) / 100) * usable
  const x = (index: number) => index * step
  const line = points
    .map((point, index) => `${index ? 'L' : 'M'}${x(index).toFixed(1)},${y(point.score).toFixed(1)}`)
    .join(' ')
  const hovered = active !== null ? points[active] : null

  return (
    <div className="mt-2">
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full max-w-2xl" role="img" aria-label="近 20 日情绪温度趋势">
        <line x1="0" x2={width} y1={y(50)} y2={y(50)} stroke="currentColor" opacity="0.15" strokeDasharray="3 3" />
        <line x1="0" x2={width} y1={y(80)} y2={y(80)} stroke="currentColor" opacity="0.08" strokeDasharray="2 4" />
        <path d={line} fill="none" stroke="currentColor" strokeWidth="1.4" opacity="0.45" />
        {hovered && active !== null && (
          <line x1={x(active)} x2={x(active)} y1={padTop - 6} y2={height - padBottom} stroke="currentColor" opacity="0.4" />
        )}
        {points.map((point, index) => (
          <g key={point.trade_date}>
            <circle
              cx={x(index)}
              cy={y(point.score)}
              r={active === index ? 4.5 : 2.6}
              fill={colorOf(point.stage)}
              stroke="white"
              strokeWidth={active === index ? 1.2 : 0.6}
            />
            <rect
              x={x(index) - step / 2}
              y={0}
              width={step}
              height={height}
              fill="transparent"
              onMouseEnter={() => setActive(index)}
              onMouseLeave={() => setActive(null)}
              style={{ cursor: 'pointer' }}
            />
          </g>
        ))}
        <text x={0} y={height - 4} fontSize="9" fill="currentColor" opacity="0.6">{points[0].trade_date.slice(5)}</text>
        <text x={width} y={height - 4} fontSize="9" fill="currentColor" opacity="0.6" textAnchor="end">
          {points[points.length - 1].trade_date.slice(5)}
        </text>
      </svg>
      <div className="flex min-h-4 flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
        {hovered ? (
          <span className="tabular-nums text-foreground">
            {hovered.trade_date} · {hovered.stage} · {hovered.score} 分 · 涨停 {hovered.zt_count} · 跌停 {hovered.dt_count} ·
            炸板 {hovered.zhaban_rate}% · 溢价 {hovered.premium == null ? '--' : `${hovered.premium > 0 ? '+' : ''}${hovered.premium}%`} ·
            最高 {hovered.max_height} 板
          </span>
        ) : (
          <>
            <span>悬停查看某一天</span>
            <span>近 {points.length} 日 {points[0].score} → {points[points.length - 1].score} 分</span>
          </>
        )}
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
        {Object.entries(STAGE_COLORS)
          .filter(([stage]) => ['高潮', '发酵', '分歧', '修复', '退潮', '冰点'].includes(stage))
          .map(([stage, color]) => (
            <span key={stage} className="inline-flex items-center gap-1">
              <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: color }} />
              {stage}
            </span>
          ))}
      </div>
    </div>
  )
}
