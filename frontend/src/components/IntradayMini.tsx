import { useEffect, useMemo, useRef, useState } from 'react'
import { insightApi } from '@panwatch/api'

type Point = { time: string; price: number; avg?: number | null }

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
}

const TZ = 'Asia/Shanghai'
const todayStr = () => new Date().toLocaleDateString('sv-SE', { timeZone: TZ })
const clock = (value?: string | null) => {
  const digits = String(value || '').replace(/[^0-9]/g, '')
  return digits.length >= 4 ? `${digits.slice(0, 2)}:${digits.slice(2, 4)}` : (value || '')
}

function limitPct(symbol: string) {
  if (['300', '301', '688', '689'].some(prefix => symbol.startsWith(prefix))) return 19.7
  if (['4', '8'].some(prefix => symbol.startsWith(prefix))) return 29.7
  return 9.7
}

function patternOf(points: Point[], prevClose: number | null, symbol: string) {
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

export default function IntradayMini({ symbol, date, auctionPrice, auctionPct, sealTime, pct, showPattern, compact }: Props) {
  const [points, setPoints] = useState<Point[]>([])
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
    if (isFuture) { setPoints([]); setPrevClose(null); setLoading(false); setError(''); return () => { alive.current = false } }
    let timer: number | null = null
    const load = async () => {
      try {
        if (isLive) {
          const res = await insightApi.intraday<{ prev_close?: number | null; points?: Array<{ time: string; price: number; avg_price?: number | null }> }>(symbol, 'CN')
          if (!alive.current) return
          const livePoints = (res.points || []).map(p => ({ time: p.time, price: p.price, avg: p.avg_price ?? null }))
          if (livePoints.length >= 2) {
            setPrevClose(res.prev_close ?? null)
            setPoints(livePoints)
            setDisplayDate(today)
            setError('')
            return
          }
          // 盘前/尚未开盘：回退到最近一个有数据的交易日，避免图表空着
          const fallback = await insightApi.minuteKlines<{ klines?: Array<{ date: string; close: number }> }>(symbol, { market: 'CN', period: 'm1', count: 800 })
          if (!alive.current) return
          const all = (fallback.klines || []).map(k => ({ date: String(k.date || '').slice(0, 10), time: String(k.date || '').slice(11, 16), price: k.close }))
          const days = Array.from(new Set(all.map(k => k.date))).sort()
          const lastDay = days[days.length - 1] || today
          const rows = all.filter(k => k.date === lastDay).map(k => ({ time: k.time, price: k.price }))
          const prevRows = all.filter(k => k.date < lastDay)
          const prevDay = prevRows.length ? prevRows[prevRows.length - 1].date : ''
          const prevCloseValue = prevDay ? (all.filter(k => k.date === prevDay).slice(-1)[0]?.price ?? null) : null
          setPrevClose(prevCloseValue)
          setPoints(rows)
          setDisplayDate(lastDay)
          setError(rows.length ? '' : '该日分时暂不可用')
        } else {
          const res = await insightApi.minuteKlines<{ klines?: Array<{ date: string; close: number }> }>(symbol, { market: 'CN', period: 'm1', count: 800 })
          if (!alive.current) return
          const all = (res.klines || []).map(k => ({ date: String(k.date || '').slice(0, 10), time: String(k.date || '').slice(11, 16), price: k.close }))
          const rows = all.filter(k => k.date === targetDate).map(k => ({ time: k.time, price: k.price }))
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
        const now = new Date()
        const minutes = now.getHours() * 60 + now.getMinutes()
        if (!document.hidden && minutes >= 555 && minutes <= 905) void load()
      }, 30000)
    }
    return () => { alive.current = false; if (timer) window.clearInterval(timer) }
  }, [symbol, targetDate, isLive, isFuture])

  const chart = useMemo(() => {
    if (points.length < 2) return null
    const prices = points.map(point => point.price)
    const extras = [prevClose, auctionPrice].filter((value): value is number => value != null && Number.isFinite(value))
    const min = Math.min(...prices, ...extras)
    const max = Math.max(...prices, ...extras)
    const span = Math.max(0.01, max - min)
    const W = 260, H = 64, top = 5, bottom = 5
    const x = (index: number) => 4 + (index / Math.max(1, points.length - 1)) * (W - 8)
    const y = (price: number) => top + ((max - price) / span) * (H - top - bottom)
    const line = points.map((point, index) => `${index ? 'L' : 'M'} ${x(index).toFixed(1)} ${y(point.price).toFixed(1)}`).join(' ')
    const avgPoints = points.filter(point => point.avg != null)
    const avgLine = avgPoints.length > 1
      ? avgPoints.map((point, index) => `${index ? 'L' : 'M'} ${x(points.indexOf(point)).toFixed(1)} ${y(point.avg as number).toFixed(1)}`).join(' ')
      : ''
    const sealClock = clock(sealTime)
    const sealIndex = sealClock ? points.findIndex(point => point.time >= sealClock) : -1
    return {
      W, H, line, avgLine,
      auctionY: auctionPrice != null ? y(auctionPrice) : null,
      prevY: prevClose != null ? y(prevClose) : null,
      sealX: sealIndex >= 0 ? x(sealIndex) : null,
      sealY: sealIndex >= 0 ? y(points[sealIndex].price) : null,
      sealClock,
    }
  }, [points, prevClose, auctionPrice, sealTime])

  const latest = points[points.length - 1]
  const livePct = latest && prevClose ? (latest.price / prevClose - 1) * 100 : (pct ?? null)
  const pattern = showPattern ? patternOf(points, prevClose, symbol) : ''

  if (isFuture) return <div className="cd-intraday-placeholder">观察日 {targetDate.slice(5)} 开盘后显示分时</div>
  if (loading) return <div className="cd-intraday-placeholder">分时加载中…</div>
  if (!chart) return <div className="cd-intraday-placeholder">{error || '暂无分时数据'}</div>

  return <div className={`cd-intraday ${compact ? 'is-compact' : ''}`}>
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
      {chart.prevY != null && <line x1="4" x2={chart.W - 4} y1={chart.prevY} y2={chart.prevY} stroke="hsl(var(--muted-foreground))" strokeDasharray="3 3" opacity=".45" />}
      {chart.auctionY != null && <line x1="4" x2={chart.W - 4} y1={chart.auctionY} y2={chart.auctionY} stroke="#f59e0b" strokeDasharray="4 3" opacity=".7" />}
      {chart.sealX != null && <line x1={chart.sealX} x2={chart.sealX} y1="3" y2={chart.H - 3} stroke="#e5484d" strokeDasharray="2 2" opacity=".65" />}
      {chart.avgLine && <path d={chart.avgLine} fill="none" stroke="#f59e0b" strokeWidth="1" opacity=".7" />}
      <path d={chart.line} fill="none" stroke="hsl(var(--primary))" strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" />
      {chart.sealX != null && chart.sealY != null && <circle cx={chart.sealX} cy={chart.sealY} r="2.6" fill="#e5484d" />}
    </svg>
  </div>
}
