import { useEffect, useMemo, useState } from 'react'
import { insightApi } from '@panwatch/api'

export type IntradayPoint = {
  time: string
  price: number
  avg?: number | null
  volume?: number
  amount?: number | null
}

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
  /** 展开版：固定全天时间轴，并增加时间刻度、成交量柱、最新价圆点与涨跌配色 */
  detailed?: boolean
  /** 点击图表（例如打开个股概览的完整分时）；不传则保持纯展示 */
  onOpen?: () => void
}

const TZ = 'Asia/Shanghai'
const CACHE_PREFIX = 'panwatch:intraday:v1:'
const CACHE_LIMIT = 120
const LIVE_CACHE_TTL_MS = 25_000
export const LIVE_REFRESH_MS = 30_000

export type CacheEntry = {
  points: IntradayPoint[]
  prevClose: number | null
  displayDate: string
  fetchedAt: number
}

type CompactCacheEntry = {
  v: 1
  t: number
  d: string
  c: number | null
  p: Array<[string, number, number | null, number, number | null]>
}

export type LoadedSeries = {
  points: IntradayPoint[]
  prevClose: number | null
  displayDate: string
}

const memoryCache = new Map<string, CacheEntry>()
const inFlight = new Map<string, Promise<LoadedSeries>>()

export const todayStr = () => new Date().toLocaleDateString('sv-SE', { timeZone: TZ })
const clock = (value?: string | null) => {
  const digits = String(value || '').replace(/[^0-9]/g, '')
  return digits.length >= 4 ? `${digits.slice(0, 2)}:${digits.slice(2, 4)}` : (value || '')
}

const SHANGHAI_CLOCK = new Intl.DateTimeFormat('en-GB', {
  timeZone: TZ,
  hour: '2-digit',
  minute: '2-digit',
  weekday: 'short',
  hour12: false,
})

export function inPollingSession() {
  const parts = SHANGHAI_CLOCK.formatToParts(new Date())
  const get = (type: string) => parts.find(part => part.type === type)?.value || ''
  const weekday = get('weekday')
  if (weekday === 'Sat' || weekday === 'Sun') return false
  const minutes = Number(get('hour')) * 60 + Number(get('minute'))
  return (minutes >= 570 && minutes <= 690) || (minutes >= 780 && minutes <= 905)
}

/** 09:30–11:30 映射到 0–120，13:00–15:00 映射到 120–240。 */
function sessionSlot(value?: string | null): number | null {
  const digits = String(value || '').replace(/[^0-9]/g, '')
  if (digits.length < 4) return null
  const minutes = Number(digits.slice(0, 2)) * 60 + Number(digits.slice(2, 4))
  if (minutes < 570 || minutes > 900) return null
  if (minutes <= 690) return minutes - 570
  if (minutes >= 780) return 120 + Math.min(120, minutes - 780)
  return null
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

function withDayAverage(
  rows: Array<{ time: string; price: number; volume: number; amount?: number | null }>,
): IntradayPoint[] {
  let volume = 0
  let totalAmount = 0
  return rows.map(row => {
    const vol = Math.max(0, Number(row.volume) || 0)
    volume += vol
    const amount = row.amount != null && Number.isFinite(Number(row.amount))
      ? Number(row.amount)
      : row.price * vol * 100
    totalAmount += amount
    return {
      ...row,
      amount,
      avg: volume > 0 ? totalAmount / (volume * 100) : null,
    }
  })
}

function canUseStorage() {
  try {
    return typeof window !== 'undefined' && Boolean(window.localStorage)
  } catch {
    return false
  }
}

const cacheKey = (symbol: string, targetDate: string) => `${CACHE_PREFIX}${symbol}:${targetDate}`

export function readIntradayCache(symbol: string, targetDate: string): CacheEntry | null {
  const key = cacheKey(symbol, targetDate)
  const memory = memoryCache.get(key)
  if (memory) return memory
  if (!canUseStorage()) return null
  try {
    const raw = window.localStorage.getItem(key)
    if (!raw) return null
    const data = JSON.parse(raw) as Partial<CompactCacheEntry>
    if (data.v !== 1 || !Array.isArray(data.p) || data.p.length < 2) {
      window.localStorage.removeItem(key)
      return null
    }
    const points: IntradayPoint[] = []
    for (const item of data.p) {
      if (!Array.isArray(item) || item.length < 2) continue
      const price = Number(item[1])
      if (!Number.isFinite(price) || price <= 0) continue
      const avg = item[2] == null ? null : Number(item[2])
      const amount = item[4] == null ? null : Number(item[4])
      points.push({
        time: String(item[0]),
        price,
        avg: avg != null && Number.isFinite(avg) ? avg : null,
        volume: Number(item[3]) || 0,
        amount: amount != null && Number.isFinite(amount) ? amount : null,
      })
    }
    if (points.length < 2) {
      window.localStorage.removeItem(key)
      return null
    }
    const prevCloseValue = data.c == null ? null : Number(data.c)
    const entry: CacheEntry = {
      points,
      prevClose: prevCloseValue != null && Number.isFinite(prevCloseValue) ? prevCloseValue : null,
      displayDate: String(data.d || targetDate),
      fetchedAt: Number(data.t) || 0,
    }
    memoryCache.set(key, entry)
    return entry
  } catch {
    return null
  }
}

function pruneIntradayCache(keepKey: string, maxEntries = CACHE_LIMIT) {
  if (!canUseStorage()) return
  try {
    const keys: string[] = []
    for (let index = 0; index < window.localStorage.length; index += 1) {
      const key = window.localStorage.key(index)
      if (key?.startsWith(CACHE_PREFIX)) keys.push(key)
    }
    if (keys.length <= maxEntries) return
    const ranked = keys.map(key => {
      let fetchedAt = 0
      try {
        fetchedAt = Number(JSON.parse(window.localStorage.getItem(key) || '{}').t) || 0
      } catch {
        fetchedAt = 0
      }
      return { key, fetchedAt }
    }).sort((a, b) => a.fetchedAt - b.fetchedAt)
    for (const item of ranked.slice(0, ranked.length - maxEntries)) {
      if (item.key !== keepKey) {
        window.localStorage.removeItem(item.key)
        memoryCache.delete(item.key)
      }
    }
  } catch {
    // 本地缓存失败不影响图表展示
  }
}

export function writeIntradayCache(symbol: string, targetDate: string, entry: LoadedSeries) {
  const key = cacheKey(symbol, targetDate)
  const next: CacheEntry = { ...entry, fetchedAt: Date.now() }
  memoryCache.set(key, next)
  if (!canUseStorage()) return
  const payload: CompactCacheEntry = {
    v: 1,
    t: next.fetchedAt,
    d: next.displayDate,
    c: next.prevClose,
    p: next.points.map(point => [
      point.time,
      Number(point.price.toFixed(4)),
      point.avg == null ? null : Number(point.avg.toFixed(4)),
      Math.round(Number(point.volume) || 0),
      point.amount == null ? null : Number(Number(point.amount).toFixed(2)),
    ] as [string, number, number | null, number, number | null]),
  }
  try {
    window.localStorage.setItem(key, JSON.stringify(payload))
    pruneIntradayCache(key)
  } catch {
    try {
      pruneIntradayCache(key, Math.floor(CACHE_LIMIT / 2))
      window.localStorage.setItem(key, JSON.stringify(payload))
    } catch {
      // 隐私模式或配额不足时只保留内存缓存
    }
  }
}

export function cacheIsFresh(entry: CacheEntry, targetDate: string, today: string) {
  if (targetDate !== today) return true
  const now = Date.now()
  const closeCutoff = new Date(`${today}T15:05:00+08:00`).getTime()
  if (Number.isFinite(closeCutoff) && now >= closeCutoff) return entry.fetchedAt >= closeCutoff
  return now - entry.fetchedAt < LIVE_CACHE_TTL_MS
}

function normalizeMinuteRows(
  klines?: Array<{ date: string; close: number; volume?: number; amount?: number | null }>,
) {
  return (klines || [])
    .map(k => ({
      date: String(k.date || '').slice(0, 10),
      time: String(k.date || '').slice(11, 16),
      price: Number(k.close) || 0,
      volume: Number(k.volume) || 0,
      amount: k.amount != null && Number.isFinite(Number(k.amount)) ? Number(k.amount) : null,
    }))
    .filter(k => k.date && k.time && k.price > 0)
}

function previousDayClose(
  all: Array<{ date: string; time: string; price: number; volume: number }>,
  targetDate: string,
): number | null {
  const prevRows = all.filter(row => row.date < targetDate)
  const prevDay = prevRows.length ? prevRows[prevRows.length - 1].date : ''
  if (!prevDay) return null
  return all.filter(row => row.date === prevDay).slice(-1)[0]?.price ?? null
}

export function fetchLiveSeries(symbol: string): Promise<LoadedSeries> {
  const key = `${symbol}|live`
  const existing = inFlight.get(key)
  if (existing) return existing
  const task = (async (): Promise<LoadedSeries> => {
    const res = await insightApi.intraday<{
      prev_close?: number | null
      trade_date?: string | null
      points?: Array<{
        time: string
        price: number
        avg_price?: number | null
        volume?: number
        amount?: number | null
      }>
    }>(symbol, 'CN')
    const displayDate = typeof res.trade_date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(res.trade_date)
      ? res.trade_date
      : todayStr()
    const livePoints: IntradayPoint[] = (res.points || []).map(point => ({
      time: point.time,
      price: point.price,
      avg: point.avg_price ?? null,
      volume: point.volume ?? 0,
      amount: point.amount ?? null,
    }))
    if (livePoints.length >= 2) {
      return { points: livePoints, prevClose: res.prev_close ?? null, displayDate }
    }
    // 盘前/尚未开盘：回退到最近一个有数据的交易日，避免图表空着
    const fallback = await insightApi.minuteKlines<{
      klines?: Array<{ date: string; close: number; volume?: number; amount?: number | null }>
    }>(symbol, { market: 'CN', period: 'm1', count: 800 })
    const all = normalizeMinuteRows(fallback.klines)
    if (!all.length) return { points: [], prevClose: null, displayDate }
    const lastDay = Array.from(new Set(all.map(k => k.date))).sort().slice(-1)[0]
    return {
      points: withDayAverage(all.filter(k => k.date === lastDay)),
      prevClose: previousDayClose(all, lastDay),
      displayDate: lastDay,
    }
  })().finally(() => inFlight.delete(key))
  inFlight.set(key, task)
  return task
}

function fetchHistoricalSeries(symbol: string, targetDate: string): Promise<LoadedSeries> {
  const key = `${symbol}|hist|${targetDate}`
  const existing = inFlight.get(key)
  if (existing) return existing
  const task = (async (): Promise<LoadedSeries> => {
    const res = await insightApi.minuteKlines<{
      klines?: Array<{ date: string; close: number; volume?: number }>
    }>(symbol, { market: 'CN', period: 'm1', count: 800 })
    const all = normalizeMinuteRows(res.klines)
    return {
      points: withDayAverage(all.filter(k => k.date === targetDate)),
      prevClose: previousDayClose(all, targetDate),
      displayDate: targetDate,
    }
  })().finally(() => inFlight.delete(key))
  inFlight.set(key, task)
  return task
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
  onOpen,
}: Props) {
  const [today, setToday] = useState(() => todayStr())
  const targetDate = date || today
  const isLive = targetDate === today
  const isFuture = targetDate > today
  const [initialCache] = useState<CacheEntry | null>(() => (isFuture ? null : readIntradayCache(symbol, targetDate)))
  const [points, setPoints] = useState<IntradayPoint[]>(() => initialCache?.points || [])
  const [prevClose, setPrevClose] = useState<number | null>(() => initialCache?.prevClose ?? null)
  const [loading, setLoading] = useState(() => !initialCache)
  const [error, setError] = useState('')
  const [displayDate, setDisplayDate] = useState(() => initialCache?.displayDate || targetDate)

  // 页面跨日保持打开时，让盘前/盘后和实时分时的日期判定自动切到新交易日。
  useEffect(() => {
    const timer = window.setInterval(() => {
      const next = todayStr()
      setToday(previous => (previous === next ? previous : next))
    }, LIVE_REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    let cancelled = false
    let timer: number | null = null
    if (isFuture) {
      setPoints([])
      setPrevClose(null)
      setLoading(false)
      setError('')
      setDisplayDate(targetDate)
      return () => { cancelled = true }
    }
    const cached = readIntradayCache(symbol, targetDate)
    if (cached) {
      setPoints(cached.points)
      setPrevClose(cached.prevClose)
      setDisplayDate(cached.displayDate)
      setLoading(false)
    } else {
      setPoints([])
      setPrevClose(null)
      setLoading(true)
      setDisplayDate(targetDate)
    }
    const load = async () => {
      try {
        const data = isLive ? await fetchLiveSeries(symbol) : await fetchHistoricalSeries(symbol, targetDate)
        if (cancelled) return
        if (data.points.length < 2) {
          setError('该日分时暂不可用')
          return
        }
        setPrevClose(data.prevClose)
        setPoints(data.points)
        setDisplayDate(data.displayDate)
        setError('')
        writeIntradayCache(symbol, targetDate, data)
      } catch (err) {
        if (cancelled) return
        setError(err instanceof Error ? err.message : '分时读取失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    if (!cached || !cacheIsFresh(cached, targetDate, today)) void load()
    if (isLive) {
      timer = window.setInterval(() => {
        if (!document.hidden && inPollingSession()) void load()
      }, LIVE_REFRESH_MS)
    }
    return () => {
      cancelled = true
      if (timer) window.clearInterval(timer)
    }
  }, [symbol, targetDate, isLive, isFuture, today])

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
    const slots = detailed ? points.map(point => sessionSlot(point.time)) : null
    const useSessionAxis = Boolean(slots && slots.every(slot => slot != null))
    const x = (index: number) => {
      if (useSessionAxis && slots) {
        const slot = Math.max(0, Math.min(240, slots[index] as number))
        return padX + (slot / 240) * (W - padX * 2)
      }
      return padX + (index / Math.max(1, n - 1)) * (W - padX * 2)
    }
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
    const barWidth = useSessionAxis
      ? Math.max(0.45, ((W - padX * 2) / 241) * 0.85)
      : Math.max(0.7, ((W - padX * 2) / n) * 0.72)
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
      { x: padX, anchor: 'start', text: '09:30' },
      { x: W / 2, anchor: 'middle', text: '11:30/13:00' },
      { x: W - padX, anchor: 'end', text: '15:00' },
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

  const content = <div className={`cd-intraday ${compact ? 'is-compact' : ''} ${detailed ? 'is-detailed' : ''}`}>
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
  if (!onOpen) return content
  return <button
    type="button"
    className="cd-intraday-open"
    onClick={onOpen}
    title={`点击查看 ${symbol} 完整分时图`}
    aria-label={`查看 ${symbol} 完整分时图`}
  >{content}</button>
}
