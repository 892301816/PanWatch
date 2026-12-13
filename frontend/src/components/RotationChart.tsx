import { useEffect, useRef } from 'react'
import {
  ColorType,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type LineData,
  type SeriesMarker,
  type Time,
} from 'lightweight-charts'

export type RotationChartSeries = {
  name: string
  values: Array<number | null>
  color: string
  lineWidth?: number
}

export type RotationChartMarker = {
  date: string
  label: string
  tone: 'buy' | 'sell'
}

export type RotationTimeRange = { from: string; to: string } | null
export type RotationHover = { date: string; source: string } | null

const TONE = { buy: '#ef4444', sell: '#10b981' }

function nearestDate(dates: string[], target: string): string {
  if (!dates.length) return target
  let best = dates[0]
  let bestDistance = Infinity
  const targetTime = new Date(target).getTime()
  for (const date of dates) {
    const distance = Math.abs(new Date(date).getTime() - targetTime)
    if (distance < bestDistance) {
      bestDistance = distance
      best = date
    }
  }
  return best
}

export default function RotationChart({
  source,
  dates,
  series,
  height = 220,
  markers = [],
  range,
  onRange,
  hover,
  onHover,
  resetToken,
  onReset,
  yFormat = (value: number) => value.toFixed(1),
}: {
  source: string
  dates: string[]
  series: RotationChartSeries[]
  height?: number
  markers?: RotationChartMarker[]
  range: RotationTimeRange
  onRange: (next: RotationTimeRange) => void
  hover: RotationHover
  onHover: (next: RotationHover) => void
  resetToken: number
  onReset?: () => void
  yFormat?: (value: number) => string
}) {
  const host = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const seriesRef = useRef<ISeriesApi<'Line'>[]>([])
  const applyingRange = useRef(false)
  const applyingHover = useRef(false)
  const rangeRef = useRef(range)
  const hoverRef = useRef(hover)
  rangeRef.current = range
  hoverRef.current = hover

  useEffect(() => {
    const container = host.current
    if (!container || !dates.length) return
    const styles = getComputedStyle(document.documentElement)
    const backgroundVar = styles.getPropertyValue('--background').trim()
    const background = backgroundVar ? `hsl(${backgroundVar})` : '#0f172a'
    let chart: IChartApi
    try {
      chart = createChart(container, {
        width: container.clientWidth,
        height,
        layout: {
          background: { type: ColorType.Solid, color: background },
          textColor: '#94a3b8',
          attributionLogo: false,
        },
        grid: {
          vertLines: { color: 'rgba(148,163,184,.10)' },
          horzLines: { color: 'rgba(148,163,184,.10)' },
        },
        rightPriceScale: { borderVisible: false, minimumWidth: 58, scaleMargins: { top: 0.12, bottom: 0.12 } },
        timeScale: { borderVisible: false, rightOffset: 3, timeVisible: false },
        localization: { locale: 'zh-CN' },
        handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
        handleScale: { mouseWheel: true, pinch: true, axisPressedMouseMove: true },
      })
    } catch {
      return
    }
    chartRef.current = chart

    const created = series.map((item, index) => {
      const line = chart.addLineSeries({
        color: item.color,
        lineWidth: (item.lineWidth || 2) as 1 | 2 | 3 | 4,
        priceLineVisible: false,
        lastValueVisible: index === 0,
        crosshairMarkerVisible: true,
        priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
        title: item.name,
      })
      const data: LineData[] = []
      dates.forEach((date, i) => {
        const value = item.values[i]
        if (value != null && Number.isFinite(value)) data.push({ time: date as Time, value: Number(value) })
      })
      line.setData(data)
      return line
    })
    seriesRef.current = created

    const markerData: SeriesMarker<Time>[] = markers
      .filter(marker => dates.includes(marker.date))
      .map(marker => ({
        time: marker.date as Time,
        position: (marker.tone === 'buy' ? 'belowBar' : 'aboveBar') as 'belowBar' | 'aboveBar',
        color: TONE[marker.tone],
        shape: 'circle' as const,
        text: marker.label,
      }))
      .sort((a, b) => String(a.time).localeCompare(String(b.time)))
    if (markerData.length && created[0]) created[0].setMarkers(markerData)

    chart.timeScale().fitContent()

    const onVisibleRange = (next: { from: Time; to: Time } | null) => {
      if (!next || applyingRange.current) return
      const from = String(next.from)
      const to = String(next.to)
      if (rangeRef.current && rangeRef.current.from === from && rangeRef.current.to === to) return
      onRange({ from, to })
    }
    chart.timeScale().subscribeVisibleTimeRangeChange(onVisibleRange)

    const onCrosshair = (param: { time?: Time; point?: { x: number; y: number } }) => {
      if (applyingHover.current) return
      if (!param.time) {
        if (hoverRef.current) onHover(null)
        return
      }
      const date = String(param.time)
      if (hoverRef.current?.date === date) return
      onHover({ date, source })
    }
    chart.subscribeCrosshairMove(onCrosshair)

    const observer = new ResizeObserver(() => {
      if (!host.current) return
      chart.applyOptions({ width: host.current.clientWidth, height })
    })
    observer.observe(container)

    const resetView = () => {
      onReset?.()
    }
    container.addEventListener('dblclick', resetView)

    return () => {
      observer.disconnect()
      container.removeEventListener('dblclick', resetView)
      chart.timeScale().unsubscribeVisibleTimeRangeChange(onVisibleRange)
      chart.unsubscribeCrosshairMove(onCrosshair)
      chart.remove()
      chartRef.current = null
      seriesRef.current = []
    }
  }, [dates, series, height, markers, source]) // 数据或高度变化时重建

  // 同步可视窗口
  useEffect(() => {
    const chart = chartRef.current
    if (!chart || !range || !dates.length) return
    const current = chart.timeScale().getVisibleRange()
    if (current && String(current.from) === range.from && String(current.to) === range.to) return
    applyingRange.current = true
    try {
      chart.timeScale().setVisibleRange({ from: range.from as Time, to: range.to as Time })
    } catch {
      /* 区间不在当前数据范围内时忽略 */
    } finally {
      applyingRange.current = false
    }
  }, [range, dates])

  // 同步十字线
  useEffect(() => {
    const chart = chartRef.current
    const first = seriesRef.current[0]
    if (!chart || !first) return
    if (!hover) {
      chart.clearCrosshairPosition()
      return
    }
    if (hover.source === source) return
    const date = nearestDate(dates, hover.date)
    const index = dates.indexOf(date)
    const value = series[0]?.values[index]
    if (value == null || !Number.isFinite(value)) return
    applyingHover.current = true
    chart.setCrosshairPosition(Number(value), date as Time, first)
    applyingHover.current = false
  }, [hover, dates, series, source])

  // 重置
  useEffect(() => {
    if (resetToken > 0) chartRef.current?.timeScale().fitContent()
  }, [resetToken])

  return (
    <div>
      <div ref={host} className="w-full" style={{ height }} />
      <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[10.5px] text-muted-foreground">
        {series.map(item => {
          const last = [...item.values].reverse().find(value => value != null)
          return (
            <span key={item.name} className="inline-flex items-center gap-1.5">
              <i className="inline-block h-0.5 w-3 rounded" style={{ background: item.color }} />
              {item.name}
              <b className="tabular-nums text-foreground">{last == null ? '—' : yFormat(Number(last))}</b>
            </span>
          )
        })}
        {markers.length > 0 && (
          <span className="inline-flex items-center gap-3">
            <span className="inline-flex items-center gap-1"><i className="inline-block h-2 w-2 rounded-full" style={{ background: TONE.buy }} />切到 A</span>
            <span className="inline-flex items-center gap-1"><i className="inline-block h-2 w-2 rounded-full" style={{ background: TONE.sell }} />切到 B</span>
          </span>
        )}
      </div>
    </div>
  )
}
