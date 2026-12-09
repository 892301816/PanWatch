import { useEffect, useRef, useState } from 'react'
import type { SentimentHistoryPoint, SentimentResponse } from '@panwatch/api'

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
const EMPTY_POINTS: SentimentHistoryPoint[] = []

export default function SentimentTrend({ history = EMPTY_POINTS, current }: { history?: SentimentHistoryPoint[]; current: SentimentResponse }) {
  const bounds = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(560)
  const [selectedDate, selectDate] = useState<string | null>(null)
  const points = current.score != null && current.stage
    ? [...history.filter(point => point.trade_date < current.trade_date), {
        trade_date: current.trade_date, score: current.score, stage: current.stage,
        zt_count: current.zt_count, dt_count: current.dt_count, max_height: current.max_height,
        zhaban_rate: current.zhaban_rate, premium: current.prev_zt_premium,
      }].slice(-20)
    : history
  const hasPoints = points.length > 0
  useEffect(() => {
    const element = bounds.current
    if (!element || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(entries => {
      const nextWidth = Math.floor(entries[0].contentRect.width)
      if (nextWidth > 0) setWidth(nextWidth)
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [hasPoints])
  if (!hasPoints) return null

  const height = 102
  const pad = 8
  const step = (width - pad * 2) / Math.max(1, points.length - 1)
  const y = (score: number) => pad + (1 - Math.max(0, Math.min(100, score)) / 100) * (height - pad * 2)
  const x = (index: number) => points.length === 1 ? width / 2 : pad + index * step
  const line = points.map((point, index) => `${index ? 'L' : 'M'}${x(index).toFixed(1)},${y(point.score).toFixed(1)}`).join(' ')
  const last = points.length - 1
  const chosen = points.findIndex(point => point.trade_date === selectedDate)
  const activeIndex = chosen < 0 ? last : chosen
  const active = points[activeIndex]
  const selectIndex = (index: number) => selectDate(points[Math.max(0, Math.min(last, index))].trade_date)

  return (
    <div className="mt-2 min-w-0" ref={bounds}>
      <svg
        viewBox={`0 0 ${width} ${height}`} className="block h-[102px] w-full touch-pan-y rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        role="slider" tabIndex={0} aria-label="近 20 日情绪温度趋势，使用左右方向键查看"
        aria-valuemin={0} aria-valuemax={last} aria-valuenow={activeIndex}
        aria-valuetext={`${active.trade_date} · ${active.stage} · ${active.score} 分`}
        onPointerDown={event => {
          // 鼠标点击只选日期，不抢焦点：否则 role=slider 会画出焦点框
          if (event.pointerType === 'mouse') event.preventDefault()
          selectIndex(Math.round((event.clientX - event.currentTarget.getBoundingClientRect().left - pad) / step))
        }}
        onPointerMove={event => {
          if (event.pointerType !== 'mouse' && event.buttons === 0) return
          selectIndex(Math.round((event.clientX - event.currentTarget.getBoundingClientRect().left - pad) / step))
        }}
        onPointerLeave={event => { if (event.pointerType === 'mouse') selectDate(null) }}
        onKeyDown={event => {
          const next = { ArrowLeft: activeIndex - 1, ArrowDown: activeIndex - 1, ArrowRight: activeIndex + 1, ArrowUp: activeIndex + 1, Home: 0, End: last, Escape: last }[event.key]
          if (next == null) return
          event.preventDefault()
          selectIndex(next)
        }}
      >
        <g aria-hidden="true">
          {[80, 50, 20].map(tick => <line key={tick} x1={pad} x2={width - pad} y1={y(tick)} y2={y(tick)} stroke="currentColor" opacity={tick === 50 ? 0.18 : 0.1} strokeDasharray="3 4" />)}
          <path d={line} fill="none" stroke="currentColor" strokeWidth="1.4" opacity="0.45" />
          <line x1={x(activeIndex)} x2={x(activeIndex)} y1={pad} y2={height - pad} stroke="currentColor" opacity="0.3" />
          {points.map((point, index) => (
            <circle key={point.trade_date} data-date={point.trade_date} data-stage={point.stage}
              cx={x(index)} cy={y(point.score)} r={activeIndex === index ? 5 : 3}
              fill={colorOf(point.stage)} stroke="hsl(var(--foreground) / .75)" strokeWidth={activeIndex === index ? 1.2 : 0.6} />
          ))}
        </g>
      </svg>
      <div className={`flex px-2 text-[10px] tabular-nums text-muted-foreground ${last ? 'justify-between' : 'justify-center'}`}>
        <time dateTime={points[0].trade_date}>{points[0].trade_date.slice(5)}</time>
        {last > 0 && <time dateTime={points[last].trade_date}>{points[last].trade_date.slice(5)}</time>}
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] tabular-nums text-muted-foreground">
        <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
          <span className="h-2 w-2 rounded-full" style={{ backgroundColor: colorOf(active.stage) }} />
          {active.trade_date} · {active.stage} · {active.score} 分
        </span>
        <span>涨停 {active.zt_count ?? '—'} · 跌停 {active.dt_count ?? '—'}</span>
        <span>炸板 {active.zhaban_rate == null ? '—' : `${active.zhaban_rate}%`}</span>
        <span>溢价 {active.premium == null ? '—' : `${active.premium > 0 ? '+' : ''}${active.premium}%`}</span>
        <span>最高 {active.max_height ?? '—'} 板</span>
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
        {['高潮', '发酵', '分歧', '修复', '退潮', '冰点'].map(stage => (
          <span key={stage} className="inline-flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: colorOf(stage) }} />
            {stage}
          </span>
        ))}
      </div>
    </div>
  )
}
