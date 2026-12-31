import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { Link } from 'react-router-dom'
import { Activity, BarChart3, ChevronRight, LineChart } from 'lucide-react'
import {
  homeApi,
  type HomeMarketPulseResponse,
  type HomePulseEtfFlow,
  type HomePulseMainFlow,
  type HomePulseMovers,
} from '@panwatch/api'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'
import { inPollingSession } from './IntradayMini'

const TONE_UP = '#ff5d6f'
const TONE_DOWN = '#2fd09a'
const SH_COLOR = '#6b86ff'
const SZ_COLOR = '#f0b84a'

function fmtSignedYi(value?: number | null) {
  if (value == null || !Number.isFinite(Number(value))) return '--'
  const n = Number(value)
  return `${n > 0 ? '+' : ''}${n.toFixed(2)} 亿`
}

function fmtAxisYi(value: number) {
  if (!Number.isFinite(value)) return '--'
  if (Math.abs(value) < 10) return `${value > 0 ? '+' : ''}${value.toFixed(1)}亿`
  return `${value > 0 ? '+' : ''}${value.toFixed(0)}亿`
}

function fmtPct(value?: number | null) {
  if (value == null || !Number.isFinite(Number(value))) return '--'
  const n = Number(value)
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}

function toneClass(value?: number | null) {
  if (value == null) return 'text-muted-foreground'
  return value > 0 ? 'text-stock-up' : value < 0 ? 'text-stock-down' : 'text-muted-foreground'
}

function sessionSlot(clock: string): number | null {
  const digits = String(clock || '').replace(/[^0-9]/g, '')
  if (digits.length < 4) return null
  const minutes = Number(digits.slice(0, 2)) * 60 + Number(digits.slice(2, 4))
  if (minutes < 570 || minutes > 900) return null
  if (minutes <= 690) return minutes - 570
  if (minutes >= 780) return 120 + Math.min(120, minutes - 780)
  return 120
}

function FlowChart({ points }: { points: Array<{ time: string; sh: number | null; sz: number | null }> }) {
  const [hover, setHover] = useState<number | null>(null)
  const plot = points
    .map(point => ({ ...point, slot: sessionSlot(point.time) }))
    .filter((point): point is { time: string; sh: number | null; sz: number | null; slot: number } => point.slot != null)
  if (plot.length < 2) return <p className="pulse-chart-placeholder">暂无主力资金分时</p>

  const W = 420
  const H = 176
  const padL = 42
  const padR = 10
  const padT = 10
  const padB = 24
  const values = plot.flatMap(point => [point.sh, point.sz]).filter((value): value is number => value != null)
  const low = Math.min(0, ...values)
  const high = Math.max(0, ...values)
  const span = Math.max(0.01, high - low)
  const top = high + span * 0.08
  const bottom = low - span * 0.08
  const x = (slot: number) => padL + (Math.max(0, Math.min(240, slot)) / 240) * (W - padL - padR)
  const y = (value: number) => padT + ((top - value) / (top - bottom)) * (H - padT - padB)
  const path = (key: 'sh' | 'sz') => {
    let open = false
    return plot.map(point => {
      const value = point[key]
      if (value == null) {
        open = false
        return ''
      }
      const segment = `${open ? 'L' : 'M'} ${x(point.slot).toFixed(1)} ${y(value).toFixed(1)}`
      open = true
      return segment
    }).filter(Boolean).join(' ')
  }
  const latest = plot[plot.length - 1]
  const shown = hover != null ? plot[Math.min(plot.length - 1, Math.max(0, hover))] : latest
  const showGrid = [top, (top + bottom) / 2, bottom]

  const onMove = (event: ReactPointerEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    if (!rect.width) return
    const targetX = ((event.clientX - rect.left) / rect.width) * W
    let nearest = 0
    let best = Infinity
    plot.forEach((point, index) => {
      const distance = Math.abs(x(point.slot) - targetX)
      if (distance < best) {
        best = distance
        nearest = index
      }
    })
    setHover(nearest)
  }

  return <div className="pulse-chart-block">
    <div className="pulse-legend">
      <span><i style={{ background: SH_COLOR }} />上证 <b style={{ color: toneValue(shown.sh) }}>{fmtSignedYi(shown.sh)}</b></span>
      <span><i style={{ background: SZ_COLOR }} />深证 <b style={{ color: toneValue(shown.sz) }}>{fmtSignedYi(shown.sz)}</b></span>
      <time>{hover != null ? shown.time : ''}</time>
    </div>
    <svg
      className="pulse-chart-svg"
      viewBox={`0 0 ${W} ${H}`}
      preserveAspectRatio="none"
      role="img"
      aria-label="上证与深证主力资金分时净流入"
      onPointerMove={onMove}
      onPointerLeave={() => setHover(null)}
    >
      {showGrid.map((value, index) => (
        <line
          key={`${index}-${value}`}
          x1={padL}
          x2={W - padR}
          y1={y(value)}
          y2={y(value)}
          stroke="hsl(var(--border) / .6)"
          strokeDasharray={value === 0 ? '3 3' : undefined}
          vectorEffect="non-scaling-stroke"
        />
      ))}
      {[top, 0, bottom].map((value, index) => (
        <text key={`label-${index}`} x={2} y={y(value) + 3} fontSize="10" fill="hsl(var(--muted-foreground))">
          {fmtAxisYi(value)}
        </text>
      ))}
      <line
        x1={padL}
        x2={W - padR}
        y1={y(0)}
        y2={y(0)}
        stroke="hsl(var(--muted-foreground) / .35)"
        vectorEffect="non-scaling-stroke"
      />
      <path d={path('sh')} fill="none" stroke={SH_COLOR} strokeWidth="1.8" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
      <path d={path('sz')} fill="none" stroke={SZ_COLOR} strokeWidth="1.8" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
      {hover != null && (
        <line
          x1={x(plot[hover].slot)}
          x2={x(plot[hover].slot)}
          y1={padT}
          y2={H - padB}
          stroke="hsl(var(--foreground) / .35)"
          strokeDasharray="3 3"
          vectorEffect="non-scaling-stroke"
        />
      )}
      {[
        { key: '09:30' as const, slot: 0, anchor: 'start' as const },
        { key: '11:30/13:00' as const, slot: 120, anchor: 'middle' as const },
        { key: '15:00' as const, slot: 240, anchor: 'end' as const },
      ].map(item => (
        <text
          key={item.key}
          x={x(item.slot)}
          y={H - 5}
          textAnchor={item.anchor}
          fontSize="10"
          fill="hsl(var(--muted-foreground))"
        >
          {item.key}
        </text>
      ))}
    </svg>
  </div>
}

function toneValue(value?: number | null) {
  if (value == null) return 'hsl(var(--muted-foreground))'
  return value > 0 ? TONE_UP : value < 0 ? TONE_DOWN : 'hsl(var(--muted-foreground))'
}

function EtfBars({ flow }: { flow: HomePulseEtfFlow }) {
  const series = flow.series || []
  if (series.length < 2) return <p className="pulse-chart-placeholder">暂无宽基 ETF 历史序列</p>
  const W = 420
  const H = 154
  const padL = 42
  const padR = 8
  const padT = 10
  const padB = 22
  const maxAbs = Math.max(1, ...series.map(point => Math.abs(point.net_inflow_yi))) * 1.1
  const half = (H - padT - padB) / 2
  const zeroY = padT + half
  const step = (W - padL - padR) / series.length
  const barWidth = Math.max(1.8, step * 0.64)
  const y = (value: number) => zeroY - (value / maxAbs) * half
  const labels = [
    { index: 0, anchor: 'start' as const },
    { index: Math.floor((series.length - 1) / 2), anchor: 'middle' as const },
    { index: series.length - 1, anchor: 'end' as const },
  ]

  return <div className="pulse-chart-block">
    <svg className="pulse-chart-svg pulse-etf-svg" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label="近60日宽基ETF申购净流入柱状图">
      {[maxAbs, 0, -maxAbs].map(value => (
        <line
          key={value}
          x1={padL}
          x2={W - padR}
          y1={y(value)}
          y2={y(value)}
          stroke="hsl(var(--border) / .6)"
          strokeDasharray={value === 0 ? '3 3' : undefined}
          vectorEffect="non-scaling-stroke"
        />
      ))}
      {[maxAbs, 0, -maxAbs].map(value => (
        <text key={`label-${value}`} x={2} y={y(value) + 3} fontSize="10" fill="hsl(var(--muted-foreground))">
          {fmtAxisYi(value)}
        </text>
      ))}
      {series.map((point, index) => {
        const x = padL + index * step + (step - barWidth) / 2
        const valueY = y(point.net_inflow_yi)
        const top = Math.min(valueY, zeroY)
        const height = Math.max(1, Math.abs(valueY - zeroY))
        return <rect
          key={point.date}
          x={x}
          y={top}
          width={barWidth}
          height={height}
          fill={point.net_inflow_yi >= 0 ? TONE_UP : TONE_DOWN}
          opacity="0.88"
        >
          <title>{point.date} {fmtSignedYi(point.net_inflow_yi)}</title>
        </rect>
      })}
      {labels.map(item => (
        <text
          key={`date-${item.index}`}
          x={padL + item.index * step + step / 2}
          y={H - 5}
          textAnchor={item.anchor}
          fontSize="10"
          fill="hsl(var(--muted-foreground))"
        >
          {series[item.index].date.slice(5)}
        </text>
      ))}
    </svg>
  </div>
}

function MoversCard({
  movers,
  failed,
  onSelectStock,
}: {
  movers?: HomePulseMovers
  failed: boolean
  onSelectStock: (row: { symbol: string; name: string }) => void
}) {
  const [tab, setTab] = useState<'limit_up' | 'limit_down' | 'broken'>('limit_up')
  const tabs: Array<{ key: 'limit_up' | 'limit_down' | 'broken'; label: string }> = [
    { key: 'limit_up', label: '涨停' },
    { key: 'limit_down', label: '跌停' },
    { key: 'broken', label: '炸板' },
  ]
  const rows = movers ? movers[tab] || [] : []
  return <article className="card pulse-card pulse-movers-card" aria-label="个股异动">
    <header className="pulse-card-head">
      <h2><Activity className="h-3.5 w-3.5" aria-hidden="true" />个股异动</h2>
      <Link className="pulse-card-link" to="/screener?view=intraday">盘中异动 <ChevronRight className="h-3 w-3" aria-hidden="true" /></Link>
    </header>
    {!movers ? (
      <p className="pulse-placeholder">{failed ? '暂不可用' : '正在读取…'}</p>
    ) : !movers.available ? (
      <p className="pulse-placeholder">{movers.warnings?.[0] || '暂无个股异动数据'}</p>
    ) : <>
      <div className="pulse-tabs" role="tablist" aria-label="个股异动类型">
        {tabs.map(item => (
          <button
            key={item.key}
            type="button"
            role="tab"
            aria-selected={tab === item.key}
            className={`pulse-tab ${tab === item.key ? 'is-active' : ''} ${item.key === 'limit_down' ? 'is-down' : item.key === 'broken' ? 'is-broken' : ''}`}
            onClick={() => setTab(item.key)}
          >
            {item.label} <b>{movers.counts?.[item.key] ?? 0}</b>
          </button>
        ))}
        <span className="pulse-card-date">{movers.trade_date?.slice(5)}</span>
      </div>
      <div className="pulse-movers-list" role="tabpanel" aria-label={`${tabs.find(item => item.key === tab)?.label}股票`}>
        {rows.map(row => (
          <button
            type="button"
            key={row.symbol}
            className="pulse-mover-row"
            onClick={() => onSelectStock(row)}
            title={`查看 ${row.name} 个股概览`}
          >
            <span className="pulse-mover-id">
              <strong>{row.name}</strong>
              <small>{row.symbol}</small>
            </span>
            <span className="pulse-mover-tags">
              <span className={`pulse-tag ${tab === 'limit_down' ? 'is-down' : tab === 'broken' ? 'is-broken' : 'is-up'}`}>{row.tag}</span>
              <span className="pulse-board">{row.board}</span>
              {row.industry && <span className="pulse-industry" title={row.industry}>{row.industry}</span>}
            </span>
            <span className={`pulse-mover-pct ${toneClass(row.change_pct)}`}>{fmtPct(row.change_pct)}</span>
          </button>
        ))}
        {!rows.length && <p className="pulse-placeholder">暂无{tab === 'limit_up' ? '涨停' : tab === 'limit_down' ? '跌停' : '炸板'}股票</p>}
      </div>
      {movers.warnings?.length ? <p className="pulse-note">{movers.warnings[0]}</p> : null}
    </>}
  </article>
}

export default function HomeMarketPulse() {
  const [data, setData] = useState<HomeMarketPulseResponse | null>(null)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState<{ symbol: string; name: string } | null>(null)
  const latestRef = useRef<HomeMarketPulseResponse | null>(null)
  const lastLoad = useRef(0)
  const alive = useRef(true)
  latestRef.current = data

  const load = useCallback(async () => {
    try {
      const result = await homeApi.marketPulse()
      if (!alive.current) return
      setData(result)
      setFailed(false)
    } catch {
      if (alive.current && !latestRef.current) setFailed(true)
    } finally {
      lastLoad.current = Date.now()
    }
  }, [])

  useEffect(() => {
    alive.current = true
    void load()
    return () => {
      alive.current = false
    }
  }, [load])

  useEffect(() => {
    const ready = Boolean(data?.etf_flow?.available)
    const timer = window.setInterval(() => {
      if (document.hidden) return
      if (!ready || inPollingSession() || Date.now() - lastLoad.current >= 5 * 60 * 1000) {
        void load()
      }
    }, ready ? 30_000 : 10_000)
    return () => {
      window.clearInterval(timer)
    }
    // data?.etf_flow?.available only controls how eagerly a warming cache is retried.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load, data?.etf_flow?.available])

  const movers = data?.movers
  const mainFlow: HomePulseMainFlow | undefined = data?.main_flow
  const etfFlow: HomePulseEtfFlow | undefined = data?.etf_flow
  const mainValue = mainFlow?.main_net_inflow ?? null
  const etfValue = etfFlow?.latest_net_inflow_yi ?? null
  const etfChange = etfFlow?.change_vs_previous_yi ?? null
  const mainDiverging = mainValue != null && mainFlow?.sh_main_net_inflow != null && mainFlow?.sz_main_net_inflow != null
    && (mainFlow.sh_main_net_inflow >= 0) !== (mainFlow.sz_main_net_inflow >= 0)

  return <section className="dashboard-pulse" aria-label="市场异动与资金">
    <MoversCard movers={movers} failed={failed} onSelectStock={setSelected} />

    <article className="card pulse-card pulse-flow-card" aria-label="实时主力资金">
      <header className="pulse-card-head">
        <h2><LineChart className="h-3.5 w-3.5" aria-hidden="true" />实时主力资金</h2>
        <span className="pulse-card-date">{mainFlow?.trade_date || ''}</span>
      </header>
      {mainFlow ? (
        mainFlow.available ? <>
          <div className="pulse-summary-row">
            <div>
              <span>主力净流入</span>
              <strong className={toneClass(mainValue)}>{fmtSignedYi(mainValue)}</strong>
              {mainDiverging && <small>上证 {fmtSignedYi(mainFlow.sh_main_net_inflow)} · 深证 {fmtSignedYi(mainFlow.sz_main_net_inflow)}</small>}
            </div>
            <div>
              <span>宽基ETF申赎</span>
              <strong className={toneClass(etfValue)}>{etfFlow?.available ? fmtSignedYi(etfValue) : '--'}</strong>
              <small>{etfFlow?.available ? `${etfFlow.latest_date?.slice(5) || ''} · T+1` : '数据准备中'}</small>
            </div>
          </div>
          <FlowChart points={mainFlow.series || []} />
          <p className="pulse-note pulse-flow-note">
            主力净流入（亿）· 东财口径　·　交易时段每 30 秒刷新
            {mainFlow.trade_date && mainFlow.trade_date !== new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' }) ? '　·　数据日 ' + mainFlow.trade_date.slice(5) : ''}
          </p>
        </> : <p className="pulse-placeholder">{mainFlow.warnings?.[0] || '主力资金分时暂不可用'}</p>
      ) : <p className="pulse-placeholder">{failed ? '暂不可用' : '正在读取…'}</p>}
    </article>

    <article className="card pulse-card pulse-etf-card" aria-label="宽基ETF申购净流入">
      <header className="pulse-card-head">
        <h2><BarChart3 className="h-3.5 w-3.5" aria-hidden="true" />宽基ETF申购净流入</h2>
        <span className="pulse-card-date">T+1 估算</span>
      </header>
      {etfFlow ? (
        etfFlow.available ? <>
          <div className="pulse-summary-row">
            <div>
              <span>最新 · {etfFlow.latest_date || '--'}</span>
              <strong className={toneClass(etfValue)}>{fmtSignedYi(etfValue)}</strong>
              <small>较前日 <b className={toneClass(etfChange)}>{fmtSignedYi(etfChange)}</b></small>
            </div>
            <div>
              <span>近60日</span>
              <strong className={toneClass(etfFlow.sum_60d_yi)}>{fmtSignedYi(etfFlow.sum_60d_yi)}</strong>
              <small>{etfFlow.etf_count ? `${etfFlow.etf_count} 只宽基 ETF` : ''}</small>
            </div>
          </div>
          <EtfBars flow={etfFlow} />
          <p className="pulse-note" title={etfFlow.note || ''}>按交易所份额变动 × 收盘价估算 · T+1 更新 · {etfFlow.latest_date?.slice(5) || '最新日'} 数据</p>
        </> : <p className="pulse-placeholder">{etfFlow.status === 'loading' ? '宽基 ETF 数据准备中…' : etfFlow.error || '暂无宽基 ETF 数据'}</p>
      ) : <p className="pulse-placeholder">{failed ? '暂不可用' : '正在读取…'}</p>}
    </article>

    {selected && <StockInsightModal
      open
      onOpenChange={open => { if (!open) setSelected(null) }}
      symbol={selected.symbol}
      market="CN"
      stockName={selected.name}
    />}
  </section>
}
