import { useEffect, useMemo, useRef, useState } from 'react'
import { insightApi } from '@panwatch/api'

type IntradayPoint = { time: string; price: number; avg?: number | null; volume?: number }

type Props = {
  symbol: string
  /** 观察日 YYYY-MM-DD；等于今天时走实时分时，否则读分钟线历史 */
  date?: string
  auctionPrice?: number | null
  auctionPct?: number | null
  sealTime?: string | null
  pct?: number | null
  showPattern?: boolean
  compact?: boolean
  /** 展开版：增加分时时间刻度、成交量柱、最新价圆点与涨跌配色 */
  detailed?: boolean
}

const TZ = 'Asia/Shanghai'
const todayStr = () => new Date().toLocaleDateString('sv-SE', { timeZone: TZ })
const clock = (value?: string | null) => {
  const digits = String(value || '').replace(/[^0-9]/g, '')
  return digits.length >= 4 ? `${digits.slice(0, 2)}:${digits.slice(2, 4)}` : (value || '')
}
const timeLabel = (value?: string | null) => clock(value).slice(0, 5)

const SHANGHAI_CLOCK = new Intl.DateTimeFormat('en-GB', {
  timeZone: TZ,
  hour: '2-digit',
  minute: '2-digit',
  weekday: 'short',
  hour12: false,
})

function inPollingSession() {
  const parts = SHANGHAI_CLOCK.formatToParts(new Date())
  const get = (type: string) => parts.find(part => part.type === type)?.value || ''
  const weekday = get('weekday')
  if (weekday === 'Sat' || weekday === 'Sun') return false
  const minutes = Number(get('hour')) * 60 + Number(get('minute'))
  return (minutes >= 570 && minutes <= 690) || (minutes >= 780 && minutes <= 905)
}

function limitPct(symbol: string) {
  if (['300', '301', '688', '689'].some(prefix => symbol.startsWith(prefix))) return 19.7
  if (['4', '8'].some(prefix => symbol.startsWith(prefix))) return 29.7
  return 9.7
}

function patternOf(points: IntradayPoint[], prevClose: number | null, symbol: string) {
  if (points.length < 2 || !prevClose || prevClose <= 0) return ''
  const limit = limitPct(symbol)
  const first = points[0].price
  const last = points[points.length - 1].price
  const high = Math.max(...points.map(point => point.price))
  const avg = points[points.length - 1].avg ?? null
  const pct = (last / prevClose - 1) * 100
  const openPct = (first / prevClose - 1) * 100
  const highPct = (high / prevClose - 1) * 100
  if (pct >= limit) return '封板'
  if (highPct >= limit && pct < limit - 0.7) return '炸板'
  if (pct > 0 && openPct < 0) return '低开翻红'
  if (pct < 0 && openPct > 0) return '高开走弱'
  if (highPct - pct >= 2.2) return '冲高回落'
  if (pct > 0 && avg != null && last >= avg) return '震荡走强'
  if (pct < 0 && avg != null && last < avg) return '弱势震荡'
  return '横盘震荡'
}

function withDayAverage(rows: Array<{ time: string; price: number; volume: number }>): IntradayPoint[] {
  let volume = 0
  let amount = 0
  return rows.map(row => {
    const vol = Math.max(0, Number(row.volume) || 0)
    volume += vol
    amount += row.price * vol
    return { ...row, avg: volume > 0 ? amount / volume : null }
  })
}

export default function IntradayMini({
  symbol,
  date,
  auctionPrice,
  auctionPct,
  sealTime,
  pct,
  showPattern,
  compact,
  detailed,
}: Props) {
  const [points, setPoints] = useState<IntradayPoint[]>([])
  const [prevClose, setPrevClose] = useState<number | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [displayDate, setDisplayDate] = useState(date || todayStr())
  const alive = useRef(true)
  const today = todayStr()
  const targetDate = date || today
  const isLive = targetDate === today
  const isFuture = targetDate > today

  useEffect(() => {
    alive.current = true
    if (isFuture) {
      setPoints([])
      setPrevClose(null)
      setLoading(false)
      setError('')
      return () => { alive.current = false }
    }
    let timer: number | null = null
    const load = async () => {
      try {
        if (isLive) {
          const res = await insightApi.intraday<{
            prev_close?: number | null
            points?: Array<{ time: string; price: number; avg_price?: number | null; volume?: number }>
          }>(symbol, 'CN')
          if (!alive.current) return
          const livePoints: IntradayPoint[] = (res.points || []).map(p => ({
            time: p.time,
            price: p.price,
            avg: p.avg_price ?? null,
            volume: p.volume ?? 0,
          }))
          if (livePoints.length >= 2) {
            setPrevClose(res.prev_close ?? null)
            setPoints(livePoints)
            setDisplayDate(today)
            setError('')
            return
          }
          // 盘前/尚未开盘：回退到最近一个有数据的交易日，避免图表空着
          const fallback = await insightApi.minuteKlines<{
            klines?: Array<{ date: string; close: number; volume?: number }>
          }>(symbol, { market: 'CN', period: 'm1', count: 800 })
          if (!alive.current) return
          const all = (fallback.klines || [])
            .map(k => ({
              date: String(k.date || '').slice(0, 10),
              time: String(k.date || '').slice(11, 16),
              price: Number(k.close) || 0,
              volume: Number(k.volume) || 0,
            }))
            .filter(k => k.date && k.time && k.price > 0)
          const days = Array.from(new Set(all.map(k => k.date))).sort()
          const lastDay = days[days.length - 1] || today
          const rows = withDayAverage(all.filter(k => k.date === lastDay))
          const prevRows = all.filter(k => k.date < lastDay)
          const prevDay = prevRows.length ? prevRows[prevRows.length - 1].date : ''
          const prevCloseValue = prevDay ? (all.filter(k => k.date === prevDay).slice(-1)[0]?.price ?? null) : null
          setPrevClose(prevCloseValue)
          setPoints(rows)
          setDisplayDate(lastDay)
          setError(rows.length ? '' : '该日分时暂不可用')
        } else {
          const res = await insightApi.minuteKlines<{
            klines?: Array<{ date: string; close: number; volume?: number }>
          }>(symbol, { market: 'CN', period: 'm1', count: 800 })
          if (!alive.current) return
          const all = (res.klines || [])
            .map(k => ({
              date: String(k.date || '').slice(0, 10),
              time: String(k.date || '').slice(11, 16),
              price: Number(k.close) || 0,
              volume: Number(k.volume) || 0,
            }))
            .filter(k => k.date && k.time && k.price > 0)
          const rows = withDayAverage(all.filter(k => k.date === targetDate))
          const prevRows = all.filter(k => k.date < targetDate)
          const prevDay = prevRows.length ? prevRows[prevRows.length - 1].date : ''
          const prevCloseValue = prevDay ? (all.filter(k => k.date === prevDay).slice(-1)[0]?.price ?? null) : null
          setPrevClose(prevCloseValue)
          setPoints(rows)
          setDisplayDate(targetDate)
          setError(rows.length ? '' : '该日分时暂不可用')
        }
      } catch (err) {
        if (!alive.current) return
        setPoints([])
        setError(err instanceof Error ? err.message : '分时读取失败')
      } finally {
        if (alive.current) setLoading(false)
      }
    }
    setLoading(true)
    void load()
    if (isLive) {
      timer = window.setInterval(() => {
        if (!document.hidden && inPollingSession()) void load()
      }, 30000)
    }
    return () => {
      alive.current = false
      if (timer) window.clearInterval(timer)
    }
  }, [symbol, targetDate, isLive, isFuture])

  const latest = points[points.length - 1]
  const livePct = latest && prevClose ? (latest.price / prevClose - 1) * 100 : (pct ?? null)
  const pattern = showPattern ? patternOf(points, prevClose, symbol) : ''
  const upward = latest && prevClose
    ? latest.price >= prevClose
    : (points.length > 1 ? points[points.length - 1].price >= points[0].price : true)
  const toneColor = detailed ? (upward ? '#E53935' : '#43A047') : 'hsl(var(--primary))'

  const chart = useMemo(() => {
    if (points.length < 2) return null
    const n = points.length
    const W = detailed ? 300 : 260
    const H = detailed ? 104 : 64
    const padX = 4
    const top = detailed ? 4 : 5
    const priceBottom = detailed ? 67 : H - 5
    const priceSpan = priceBottom - top
    const prices = points.map(point => point.price)
    const extras = [
      prevClose,
      auctionPrice,
      ...points.map(point => point.avg),
    ].filter((value): value is number => value != null && Number.isFinite(value))
    const min = Math.min(...prices, ...extras)
    const max = Math.max(...prices, ...extras)
    const span = Math.max(0.01, max - min)
    const x = (index: number) => padX + (index / Math.max(1, n - 1)) * (W - padX * 2)
    const y = (price: number) => top + ((max - price) / span) * priceSpan
    const coords = points.map((point, index) => [x(index), y(point.price)] as const)
    const line = coords.map(([px, py], index) => `${index ? 'L' : 'M'} ${px.toFixed(1)} ${py.toFixed(1)}`).join(' ')
    const area = `${line} L ${coords[coords.length - 1][0].toFixed(1)} ${priceBottom} L ${coords[0][0].toFixed(1)} ${priceBottom} Z`
    const avgPoints = points
      .map((point, index) => ({ x: x(index), avg: point.avg }))
      .filter((item): item is { x: number; avg: number } => item.avg != null && Number.isFinite(item.avg))
    const avgLine = avgPoints.length > 1
      ? avgPoints.map((item, index) => `${index ? 'L' : 'M'} ${item.x.toFixed(1)} ${y(item.avg).toFixed(1)}`).join(' ')
      : ''
    const sealClock = clock(sealTime)
    const sealIndex = sealClock ? points.findIndex(point => clock(point.time) >= sealClock) : -1
    const volTop = 73
    const volBottom = 91
    const volSpan = volBottom - volTop
    const hasVolume = detailed && points.some(point => Number(point.volume) > 0)
    const maxVol = Math.max(1, ...points.map(point => Number(point.volume) || 0))
    const barWidth = Math.max(0.7, ((W - padX * 2) / n) * 0.72)
    const volumeBars = hasVolume
      ? points.map((point, index) => {
        const value = Math.max(0, Number(point.volume) || 0)
        const prevPrice = index > 0 ? points[index - 1].price : point.price
        const height = Math.max(0.5, (value / maxVol) * volSpan)
        return {
          x: x(index) - barWidth / 2,
          y: volBottom - height,
          width: barWidth,
          height,
          fill: point.price >= prevPrice ? '#E53935' : '#43A047',
          opacity: 0.58,
        }
      })
      : []
    const axisLabels: Array<{ x: number; anchor: 'start' | 'middle' | 'end'; text: string }> = detailed ? [
      { x: padX, anchor: 'start', text: timeLabel(points[0].time) },
      ...(n >= 5 ? [{ x: W / 2, anchor: 'middle' as const, text: timeLabel(points[Math.floor((n - 1) / 2)].time) }] : []),
      { x: W - padX, anchor: 'end', text: timeLabel(points[n - 1].time) },
    ] : []
    return {
      W, H, line, area, avgLine,
      prevY: prevClose != null ? y(prevClose) : null,
      auctionY: auctionPrice != null ? y(auctionPrice) : null,
      sealX: sealIndex >= 0 ? x(sealIndex) : null,
      sealY: sealIndex >= 0 ? y(points[sealIndex].price) : null,
      sealClock,
      volumeBars,
      axisLabels,
      lastX: x(n - 1),
      lastY: y(points[n - 1].price),
    }
  }, [points, prevClose, auctionPrice, sealTime, detailed])

  if (isFuture) return <div className="cd-intraday-placeholder">观察日 {targetDate.slice(5)} 开盘后显示分时</div>
  if (loading) return <div className="cd-intraday-placeholder">分时加载中…</div>
  if (!chart) return <div className="cd-intraday-placeholder">{error || '暂无分时数据'}</div>

  return <div className={`cd-intraday ${compact ? 'is-compact' : ''} ${detailed ? 'is-detailed' : ''}`}>
    <div className="cd-intraday-badges">
      {displayDate !== today && <span>{displayDate.slice(5)}</span>}
      {(auctionPrice != null || auctionPct != null) && <span className="cd-badge-auction">
        竞价{auctionPrice != null ? ` ${auctionPrice.toFixed(2)}` : ''}{auctionPct != null ? ` ${auctionPct > 0 ? '+' : ''}${auctionPct.toFixed(2)}%` : ''}
      </span>}
      {chart.sealX != null && chart.sealClock && <span className="cd-badge-seal">封板 {chart.sealClock}</span>}
      {livePct != null && <span className={livePct >= 0 ? 'text-stock-up' : 'text-stock-down'}>{livePct > 0 ? '+' : ''}{livePct.toFixed(2)}%</span>}
      {pattern && <span className="cd-badge-pattern">{pattern}</span>}
    </div>
    <svg viewBox={`0 0 ${chart.W} ${chart.H}`} className="cd-intraday-svg" role="img" aria-label={`${symbol} 分时走势${pattern ? `，${pattern}` : ''}`}>
      {detailed && <path d={chart.area} fill={toneColor} opacity="0.09" />}
      {detailed && chart.volumeBars.map((bar, index) => (
        <rect key={index} x={bar.x} y={bar.y} width={bar.width} height={bar.height} fill={bar.fill} opacity={bar.opacity} />
      ))}
      {chart.prevY != null && <line x1="4" x2={chart.W - 4} y1={chart.prevY} y2={chart.prevY} stroke="hsl(var(--muted-foreground))" strokeDasharray="3 3" opacity=".45" />}
      {chart.auctionY != null && <line x1="4" x2={chart.W - 4} y1={chart.auctionY} y2={chart.auctionY} stroke="#f59e0b" strokeDasharray="4 3" opacity=".7" />}
      {chart.sealX != null && <line x1={chart.sealX} x2={chart.sealX} y1="3" y2={chart.H - 3} stroke="#e5484d" strokeDasharray="2 2" opacity=".65" />}
      {chart.avgLine && <path d={chart.avgLine} fill="none" stroke="#f59e0b" strokeWidth="1" opacity=".7" />}
      <path d={chart.line} fill="none" stroke={toneColor} strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" />
      {chart.sealX != null && chart.sealY != null && <circle cx={chart.sealX} cy={chart.sealY} r="2.6" fill="#e5484d" />}
      {detailed && latest && <circle cx={chart.lastX} cy={chart.lastY} r="2.3" fill={toneColor} />}
      {detailed && chart.axisLabels.map(label => (
        <text key={`${label.anchor}-${label.text}`} x={label.x} y={chart.H - 2} textAnchor={label.anchor} fontSize="7.5" fill="hsl(var(--muted-foreground))">
          {label.text}
        </text>
      ))}
    </svg>
  </div>
}
