import { useMemo, useState } from 'react'

interface IntradayPoint {
  time: string
  price: number
  avg_price: number | null
  volume: number
  amount: number
}

export interface IntradayResponse {
  symbol: string
  market: string
  prev_close: number | null
  count: number
  points: IntradayPoint[]
  display_date?: string | null
}

const WIDTH = 600
const HEIGHT = 216
const PRICE_TOP = 10
const PRICE_BOTTOM = 160
const VOLUME_TOP = 172
const UP = '#fb5c70'
const DOWN = '#2ab889'
const AVERAGE = '#e9ac49'

function minuteOf(time: string) {
  const match = /^(\d{2}):?(\d{2})(?::?\d{2})?$/.exec(time.trim())
  return match ? Number(match[1]) * 60 + Number(match[2]) : NaN
}

function timeLabel(time: string) {
  return Number.isFinite(minuteOf(time)) ? time.trim().replace(/^(\d{2}):?(\d{2}).*$/, '$1:$2') : time
}

function displayPrice(value: number, digits = 2) {
  return value.toFixed(digits)
}

function percentage(value: number) {
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
}

function linePath(points: Array<{ x: number; y: number | null }>) {
  let open = false
  return points.map(({ x, y }) => {
    if (y === null) {
      open = false
      return ''
    }
    const segment = `${open ? 'L' : 'M'}${x.toFixed(2)},${y.toFixed(2)}`
    open = true
    return segment
  }).join(' ')
}

function chartData(data: IntradayResponse) {
  const points = data.points
    .map(point => ({ ...point, minute: minuteOf(point.time) }))
    .filter(point => Number.isFinite(point.minute) && Number.isFinite(point.price) && point.price > 0)
    .sort((a, b) => a.minute - b.minute)
  if (!points.length) return null

  const prev = data.prev_close != null && Number.isFinite(data.prev_close) && data.prev_close > 0 ? data.prev_close : null
  const prices = points.flatMap(point => point.avg_price != null && point.avg_price > 0 ? [point.price, point.avg_price] : [point.price])
  const center = prev ?? (Math.max(...prices) + Math.min(...prices)) / 2
  const span = Math.max(center * 0.003, ...prices.map(price => Math.abs(price - center))) * 1.08
  const priceY = (price: number) => PRICE_TOP + (PRICE_BOTTOM - PRICE_TOP) * (center + span - price) / (span * 2)
  const maxVolume = Math.max(1, ...points.map(point => point.volume))
  const cn = data.market === 'CN' && points.every(point => point.minute >= 570 && point.minute <= 900)
  const first = cn ? 570 : points[0].minute
  const last = cn ? 900 : points[points.length - 1].minute
  // A股午休折叠，上午收盘和下午开盘各保留一个位置。
  const sessionMinute = (minute: number) => cn && minute >= 780 ? minute - 89 : minute
  const minutes = Math.max(1, sessionMinute(last) - first)
  const timeX = (minute: number) => 2 + (WIDTH - 4) * (sessionMinute(minute) - first) / minutes
  const chartPoints = points.map(point => ({
    ...point,
    x: timeX(point.minute),
    y: priceY(point.price),
    averageY: point.avg_price != null && point.avg_price > 0 ? priceY(point.avg_price) : null,
    volumeHeight: Math.max(0, point.volume) / maxVolume * (HEIGHT - VOLUME_TOP),
  }))
  const timeTicks = cn
    ? [{ x: timeX(570), label: '09:30' }, { x: timeX(630), label: '10:30' }, { x: timeX(690), label: '午休' }, { x: timeX(840), label: '14:00' }, { x: timeX(900), label: '15:00' }]
    : [...new Set([0, Math.floor(points.length / 2), points.length - 1])].map(index => ({ x: chartPoints[index].x, label: timeLabel(points[index].time) }))
  const levels = [center + span, center + span / 2, center, center - span / 2, center - span]
  return {
    points: chartPoints, prev, center, levels, priceY, timeTicks,
    barWidth: Math.max(3, Math.min(8, WIDTH / minutes * 1.1)),
    digits: span < 0.02 ? 3 : 2,
    pricePath: linePath(chartPoints),
    averagePath: linePath(chartPoints.map(point => ({ x: point.x, y: point.averageY }))),
    maxVolume,
  }
}

export default function StockIntradayChart({ data, formatAmount }: { data: IntradayResponse; formatAmount: (value: number) => string }) {
  const chart = useMemo(() => chartData(data), [data])
  const [selectedTime, setSelectedTime] = useState<string | null>(null)
  if (!chart) return <p className="py-12 text-center text-sm text-muted-foreground">暂无有效分时数据</p>

  const { points, prev, center, levels, priceY, timeTicks, barWidth, digits, pricePath, averagePath } = chart
  const selectedIndex = points.findIndex(point => point.time === selectedTime)
  const activeIndex = selectedIndex < 0 ? points.length - 1 : selectedIndex
  const current = points[activeIndex]
  const change = prev == null ? null : (current.price / prev - 1) * 100
  const lineColor = prev == null ? 'hsl(var(--primary))' : points[points.length - 1].price < prev ? DOWN : UP
  const values = [
    ['价格', displayPrice(current.price, digits)],
    ['涨跌幅', change == null ? '—' : percentage(change)],
    ['均价', current.averageY == null ? '—' : displayPrice(current.avg_price!, digits)],
    ['分钟量', `${formatAmount(current.volume)} 手`],
    ['分钟额', `${formatAmount(current.amount)} 元`],
  ]
  const selectAt = (ratio: number) => {
    const position = ratio * WIDTH
    const closest = points.reduce((nearest, point) => Math.abs(point.x - position) < Math.abs(nearest.x - position) ? point : nearest)
    setSelectedTime(closest.time)
  }

  return <div className="flex flex-1 flex-col gap-3" aria-label="分时行情">
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-xs">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-muted-foreground">
        <span className="inline-flex items-center gap-1.5"><span className="h-0.5 w-3" style={{ background: lineColor }} />价格</span>
        <span className="inline-flex items-center gap-1.5"><span className="w-3 border-t border-dashed" style={{ borderColor: AVERAGE }} />均价</span>
        {prev != null && <span>昨收 <span className="tabular-nums">{displayPrice(prev, digits)}</span></span>}
        {data.display_date && <span>数据日 <span className="tabular-nums">{data.display_date}</span></span>}
      </div>
      <time className="whitespace-nowrap font-medium tabular-nums">{selectedIndex < 0 ? '最新 ' : ''}{timeLabel(current.time)}</time>
    </div>
    <dl className="grid grid-cols-2 gap-x-3 gap-y-1 px-0.5 text-[11px] tabular-nums sm:flex sm:flex-wrap sm:gap-x-4 sm:gap-y-1.5 sm:text-xs">
      {values.map(([label, value]) => <div className="flex items-baseline gap-1.5 whitespace-nowrap" key={label}>
        <dt className="text-muted-foreground">{label}</dt>
        <dd className="font-medium" style={label === '涨跌幅' && change ? { color: change < 0 ? DOWN : UP } : undefined}>{value}</dd>
      </div>)}
    </dl>
    <div className={`grid min-w-0 flex-1 gap-x-1.5 ${prev == null ? 'grid-cols-[auto_minmax(0,1fr)]' : 'grid-cols-[auto_minmax(0,1fr)_auto]'}`}>
      <div aria-hidden="true" className="relative min-w-[2.1rem] text-right text-[10px] tabular-nums text-muted-foreground">
        {levels.map(level => <span key={level} className="absolute right-0 -translate-y-1/2 whitespace-nowrap" style={{ top: `${priceY(level) / HEIGHT * 100}%` }}>{displayPrice(level, digits)}</span>)}
        <span className="absolute right-0 -translate-y-1/2 whitespace-nowrap text-[9px] leading-none" style={{ top: `${VOLUME_TOP / HEIGHT * 100}%` }}>成交量</span>
      </div>
      <div className="relative h-[200px] w-full rounded-sm bg-accent/5 sm:h-[228px]">
        <svg
          className="absolute inset-0 h-full w-full touch-pan-y rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          preserveAspectRatio="none"
          role="slider"
          tabIndex={0}
          aria-label="分时读数，使用左右方向键浏览"
          aria-valuemin={0}
          aria-valuemax={points.length - 1}
          aria-valuenow={activeIndex}
          aria-valuetext={`${timeLabel(current.time)}，${values.map(([label, value]) => `${label} ${value}`).join('，')}`}
          onPointerDown={event => {
            const rect = event.currentTarget.getBoundingClientRect()
            selectAt((event.clientX - rect.left) / rect.width)
          }}
          onPointerMove={event => {
            if (event.pointerType !== 'mouse' && event.buttons === 0) return
            const rect = event.currentTarget.getBoundingClientRect()
            selectAt((event.clientX - rect.left) / rect.width)
          }}
          onPointerLeave={event => { if (event.pointerType === 'mouse') setSelectedTime(null) }}
          onKeyDown={event => {
            const next = { ArrowLeft: activeIndex - 1, ArrowDown: activeIndex - 1, ArrowRight: activeIndex + 1, ArrowUp: activeIndex + 1, Home: 0, End: points.length - 1, Escape: points.length - 1 }[event.key]
            if (next == null) return
            event.preventDefault()
            setSelectedTime(event.key === 'Escape' ? null : points[Math.max(0, Math.min(points.length - 1, next))].time)
          }}
        >
          <g aria-hidden="true">
            {levels.map(level => <line key={level} x2={WIDTH} y1={priceY(level)} y2={priceY(level)} stroke={prev != null && level === center ? 'hsl(var(--muted-foreground) / .55)' : 'hsl(var(--border) / .45)'} strokeDasharray={prev != null && level === center ? '4 4' : undefined} vectorEffect="non-scaling-stroke" />)}
            {timeTicks.map(tick => <line key={tick.x} x1={tick.x} x2={tick.x} y1={PRICE_TOP} y2={HEIGHT} stroke="hsl(var(--border) / .35)" vectorEffect="non-scaling-stroke" />)}
            <line y1={VOLUME_TOP - 3} y2={VOLUME_TOP - 3} x2={WIDTH} stroke="hsl(var(--border) / .5)" vectorEffect="non-scaling-stroke" />
            {points.map((point, index) => <rect key={`${point.time}-${index}`} x={point.x - barWidth / 2} width={barWidth} y={HEIGHT - point.volumeHeight} height={Math.max(1.5, point.volumeHeight)} fill={point.price < (points[index - 1]?.price ?? prev ?? point.price) ? DOWN : UP} opacity={index === selectedIndex ? .95 : .6} />)}
            <path d={averagePath} stroke={AVERAGE} strokeWidth={1.3} strokeDasharray="5 3" fill="none" vectorEffect="non-scaling-stroke" />
            <path d={pricePath} stroke={lineColor} strokeWidth={1.7} strokeLinejoin="round" fill="none" vectorEffect="non-scaling-stroke" />
            {selectedIndex >= 0 && <line x1={current.x} x2={current.x} y1={PRICE_TOP} y2={HEIGHT} stroke="hsl(var(--muted-foreground))" strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />}
            {selectedIndex >= 0 && <line x2={WIDTH} y1={current.y} y2={current.y} stroke="hsl(var(--muted-foreground) / .65)" strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />}
            <line x1={current.x} x2={current.x} y1={current.y} y2={current.y} stroke={lineColor} strokeWidth="5" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
          </g>
        </svg>
      </div>
      {prev != null && <div aria-hidden="true" className="relative min-w-[2.75rem] text-[10px] tabular-nums text-muted-foreground">
        {levels.map(level => <span key={level} className="absolute left-0 -translate-y-1/2 whitespace-nowrap" style={{ top: `${priceY(level) / HEIGHT * 100}%` }}>{percentage((level / prev - 1) * 100)}</span>)}
      </div>}
      <div aria-hidden="true" className="relative col-start-2 mt-1 h-4 text-[10px] tabular-nums text-muted-foreground">
        {timeTicks.map((tick, index) => <span key={tick.x} className={`absolute whitespace-nowrap ${timeTicks.length === 5 && index % 2 ? 'hidden min-[480px]:inline' : ''} ${tick.x < 5 ? '' : tick.x > WIDTH - 5 ? '-translate-x-full' : '-translate-x-1/2'}`} style={{ left: `${tick.x / WIDTH * 100}%` }}>{tick.label}</span>)}
      </div>
    </div>
  </div>
}
