import { useEffect, useMemo, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import ProcessFlow, { FlowRule, type FlowStep } from './ProcessFlow'
import ThemeTrendChart, { colorOf, type TrendHistory } from './ThemeTrendChart'
import { ThemeBumpChart, ThemeHeatmap } from './ThemeAlternateCharts'

type Part = Record<string, number>
type Leader = {
  symbol: string
  name: string
  days: number
  first_seal: string
  change_pct: number
  amount: number
  is_zt: boolean
  tag?: string
  leader_score?: number
  leader_reasons?: string[]
}
type ThemeItem = {
  code: string
  name: string
  members: number
  score: number
  change_pct: number
  zt_today: number
  zt_prev: number
  max_days: number
  first_seal: string
  ladder: number
  breadth: number
  amount_share: number
  stage: string
  action: string
  accel: number
  tips: string[]
  risks: string[]
  leaders: Leader[]
  parts: Part
}
type Response = {
  trade_date: string
  prev_trade_date: string
  count: number
  updated_at?: string
  stages?: Record<string, number>
  items: ThemeItem[]
  error?: string
  rules?: Record<string, string>
  dates?: string[]
}


const stageTone: Record<string, string> = {
  主升: 'border-rose-500/40 bg-rose-500/12 text-rose-300',
  发酵: 'border-amber-500/40 bg-amber-500/12 text-amber-300',
  分歧: 'border-sky-500/40 bg-sky-500/12 text-sky-300',
  退潮: 'border-border/60 bg-muted/40 text-muted-foreground',
}

const scoreTone = (score: number) =>
  score >= 75 ? 'text-rose-300' : score >= 60 ? 'text-amber-300' : score >= 45 ? 'text-sky-300' : 'text-muted-foreground'

const fmt = (value?: number | null, digits = 1) =>
  value == null || Number.isNaN(Number(value)) ? '—' : Number(value).toFixed(digits)

const sealText = (value?: string) => {
  const digits = (value || '').replace(/:/g, '')
  return /^\d{6}$/.test(digits) ? `${digits.slice(0, 2)}:${digits.slice(2, 4)}` : value || '—'
}

const flowSteps: FlowStep[] = [
  {
    id: '1',
    name: '取数',
    hint: '题材成分 + 涨停池 + 日线',
    chips: ['本地日线', '涨停池', '题材映射'],
    body: (
      <>
        <FlowRule label="成分" value="题材映射表：每只票归属哪些题材" />
        <FlowRule label="涨停" value="今日涨停池 + 昨日涨停池（算加速/衰减）" />
        <FlowRule label="日线" value="近 20 日日线，用于宽度与平均涨幅" />
      </>
    ),
  },
  {
    id: '2',
    name: '涨停结构',
    hint: '家数与变化',
    chips: ['≥5 家入门', '≥8 家强'],
    body: (
      <>
        <FlowRule label="横向" value="当日涨停家数，和其他题材比" />
        <FlowRule label="纵向" value="今日 vs 昨日：+3 家以上算加速，-3 家以上算衰减" />
        <FlowRule label="记分" value="涨停家数 ×4，最高 32 分；加速 +6，衰减 −8" />
      </>
    ),
  },
  {
    id: '3',
    name: '梯队与龙头',
    hint: '高度与跟风',
    chips: ['三板定龙头', '梯队 ≥3'],
    body: (
      <>
        <FlowRule label="龙头高度" value="题材内最高连板数 ×5，最高 20 分" />
        <FlowRule label="梯队" value="除龙头外的涨停家数；龙头孤立 = 断层" />
        <FlowRule label="联动" value="龙头封板后 5–30 分钟是否有跟风股响应" />
      </>
    ),
  },
  {
    id: '4',
    name: '板块宽度',
    hint: '站上 MA20 的比例',
    chips: ['>55% 健康', '<30% 虚火'],
    body: (
      <>
        <FlowRule label="算法" value="题材内收盘价 > 20 日均线的股票占比" />
        <FlowRule label="记分" value="宽度 ×25，最高 20 分" />
        <FlowRule label="警戒" value="涨停 ≥8 但宽度 <30% → 判为分歧（虚火）" />
      </>
    ),
  },
  {
    id: '5',
    name: '资金与涨幅',
    hint: '集中度与溢价',
    chips: ['额占比 ≤15分', '拥挤预警'],
    body: (
      <>
        <FlowRule label="成交额占比" value="题材成交额 / 全市场成交额 ×150，最高 15 分" />
        <FlowRule label="平均涨幅" value="成分股当日涨幅均值 ×2.5，最高 15 分" />
        <FlowRule label="拥挤" value="额占比 ≥8% 且均涨 ≥6% → 提示兑现风险" />
      </>
    ),
  },
  {
    id: '6',
    name: '强度分与阶段',
    hint: '0–100 分档',
    chips: ['≥75 主升', '60–75 发酵', '45–60 分歧', '<45 退潮'],
    body: (
      <>
        <FlowRule label="总分" value="涨停结构 ≤32 + 龙头高度 ≤20 + 宽度 ≤20 + 资金 ≤15 + 涨幅 ≤15" />
        <FlowRule label="阶段" value="按总分落档，再用宽度/拥挤/梯队做风险修正" />
      </>
    ),
  },
  {
    id: '7',
    name: '策略输出',
    hint: '这个题材怎么用',
    chips: ['可打板 / 只做前排 / 仅龙头 / 不参与'],
    body: (
      <>
        <FlowRule label="主升" value="可打板：龙头回封 / 前排首板，优先梯队完整的题材" />
        <FlowRule label="发酵" value="只做前排：龙头或龙二，次日竞价确认后再上" />
        <FlowRule label="分歧" value="仅龙头、等竞价；不加仓、不接后排" />
        <FlowRule label="退潮" value="不参与，放观察；等涨停家数重新放大" />
      </>
    ),
  },
]

const filters = [
  { key: 'all', label: '全部' },
  { key: 'main', label: '主升' },
  { key: 'accel', label: '加速' },
  { key: 'risk', label: '有风险' },
] as const

type FilterKey = (typeof filters)[number]['key']

export default function ThemeStrength({ onPickTheme, onOpenStock, initialTheme }: { onPickTheme: (name: string) => void; onOpenStock?: (symbol: string, name: string) => void; initialTheme?: string }) {
  const [data, setData] = useState<Response | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState<FilterKey>('all')
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(initialTheme || '')
  const [reload, setReload] = useState(0)
  const [date, setDate] = useState('')
  const [dates, setDates] = useState<string[]>([])
  const [trendAll, setTrendAll] = useState<TrendHistory | null>(null)
  const [trendCodes, setTrendCodes] = useState<string[]>([])
  const [trendLoading, setTrendLoading] = useState(false)
  const [backfilling, setBackfilling] = useState(false)
  const [ai, setAi] = useState<{
    available: boolean
    day?: string
    at?: string
    summary?: string
    catalysts?: Array<{ theme: string; news: string; impact: string }>
    risks?: string[]
    focus?: string[]
    message_count?: number
  } | null>(null)
  const [aiLoading, setAiLoading] = useState(false)
  const [aiOpen, setAiOpen] = useState(true)
  const [chartView, setChartView] = useState<'line' | 'bump' | 'heat'>('line')
  const [hiddenCodes, setHiddenCodes] = useState<Set<string>>(new Set())

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    fetchAPI<Response>(`/screener/themes/strength?limit=60${date ? `&date=${encodeURIComponent(date)}` : ''}`)
      .then(res => {
        if (!alive) return
        setData(res)
        if (Array.isArray(res.dates)) setDates(res.dates)
        if (!date && res.trade_date) setDate(res.trade_date)
      })
      .catch(err => { if (alive) setError(err instanceof Error ? err.message : '加载失败') })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [reload, date])

  // 页面停留在题材强度时，每 5 分钟自动读取一次最新快照（16:33 后落库）
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) setReload(value => value + 1)
    }, 5 * 60 * 1000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    fetchAPI<{ available: boolean }>(`/screener/themes/strength/ai${date ? `?date=${encodeURIComponent(date)}` : ''}`)
      .then(res => setAi(res as never))
      .catch(() => undefined)
  }, [date, reload])

  async function generateAi() {
    setAiLoading(true)
    setError('')
    try {
      const res = await fetchAPI<{ available: boolean }>(`/screener/themes/strength/ai${date ? `?date=${encodeURIComponent(date)}` : ''}`, { method: 'POST', timeoutMs: 120000 })
      setAi(res as never)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'AI 分析失败')
    } finally {
      setAiLoading(false)
    }
  }

  useEffect(() => {
    if (!data?.trade_date) { setTrendAll(null); setTrendCodes([]); return }
    const codes = (data?.items || []).slice(0, 60).map(item => item.code).filter(Boolean)
    if (codes.length === 0) { setTrendAll(null); return }
    let alive = true
    setTrendLoading(true)
    fetchAPI<TrendHistory>(`/screener/themes/strength/history?days=10&codes=${codes.join(',')}`)
      .then(res => {
        if (!alive) return
        setTrendAll(res)
        const ordered = (data?.items || []).map(item => item.code).filter(code => res.series?.[code])
        const total = res.dates?.length || 0
        const coverage = (code: string) => (res.series?.[code]?.points || []).filter(p => p.score != null).length
        const complete = ordered.filter(code => coverage(code) >= Math.max(1, total - 1))
        const rest = ordered.filter(code => !complete.includes(code))
        setTrendCodes([...complete, ...rest].slice(0, 5))
      })
      .catch(() => { if (alive) { setTrendAll(null); setTrendCodes([]) } })
      .finally(() => { if (alive) setTrendLoading(false) })
    return () => { alive = false }
  }, [data?.trade_date])

  useEffect(() => {
    if (!initialTheme || !data) return
    setActive(initialTheme)
    const timer = window.setTimeout(() => {
      document.getElementById(`theme-row-${initialTheme}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }, 250)
    return () => window.clearTimeout(timer)
  }, [initialTheme, data?.trade_date])

  const backfill = async () => {
    setBackfilling(true)
    setError('')
    try {
      await fetchAPI('/screener/themes/strength/backfill?days=10', { method: 'POST' })
      setReload(value => value + 1)
    } catch (err) {
      setError(err instanceof Error ? err.message : '补算失败')
    } finally {
      setBackfilling(false)
    }
  }

  const items = data?.items || []
  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return items.filter(item => {
      if (needle && !item.name.toLowerCase().includes(needle) && !item.code.toLowerCase().includes(needle)) return false
      if (filter === 'main') return item.stage === '主升'
      if (filter === 'accel') return item.accel >= 3
      if (filter === 'risk') return (item.risks || []).length > 0
      return true
    })
  }, [items, filter, query])

  const stages = data?.stages || {}
  const chartHistory = useMemo<TrendHistory | null>(() => trendAll && trendCodes.length > 0 ? {
    dates: trendAll.dates,
    series: Object.fromEntries(
      trendCodes.map(code => [code, trendAll.series?.[code]] as const).filter(([, series]) => Boolean(series)),
    ),
  } : null, [trendAll, trendCodes])
  const toggleHidden = (code: string) => setHiddenCodes(prev => {
    const next = new Set(prev)
    if (next.has(code)) next.delete(code)
    else next.add(code)
    return next
  })

  return (
    <section className="space-y-3">
      <ProcessFlow title="题材强度判断流程" note="规则与阈值随榜单一起展示" steps={flowSteps} accentSteps={['6', '7']} />

      <section className="card p-3" aria-label="题材 AI 分析">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <div>
            <h3 className="text-[12.5px] font-semibold">题材 AI 分析</h3>
            <p className="mt-0.5 text-[10px] text-muted-foreground">结合当日题材强度与近 24 小时消息整理；每日 16:45 / 19:45 自动生成。</p>
          </div>
          <div className="flex items-center gap-2 text-[10px] text-muted-foreground">
            {ai?.at && <span>{ai.at} · 消息 {ai.message_count ?? 0} 条</span>}
            <button type="button" onClick={() => setAiOpen(value => !value)} className="rounded border border-border/60 px-2 py-0.5 text-[11px] hover:bg-muted/40">{aiOpen ? '收起' : '展开'}</button>
            <button type="button" disabled={aiLoading} onClick={() => void generateAi()} className="rounded border border-border/60 px-2 py-0.5 text-[11px] hover:bg-muted/40 disabled:opacity-50">
              {aiLoading ? '分析中…' : ai?.available ? '重新分析' : '生成 AI 分析'}
            </button>
          </div>
        </div>
        {aiOpen && (ai?.available ? <div className="mt-2 space-y-2 text-[11px]">
          {ai.summary && <p>{ai.summary}</p>}
          {(ai.catalysts || []).length > 0 && <div>
            <div className="text-muted-foreground">催化</div>
            <ul className="mt-1 space-y-1">
              {(ai.catalysts || []).map((item, index) => <li key={index}>
                <b>{item.theme}</b>：{item.news}<span className="text-muted-foreground"> {item.impact}</span>
              </li>)}
            </ul>
          </div>}
          {(ai.risks || []).length > 0 && <div>
            <div className="text-muted-foreground">风险</div>
            <p>{ai.risks!.join('；')}</p>
          </div>}
          {(ai.focus || []).length > 0 && <div>
            <span className="text-muted-foreground">重点观察：</span>{ai.focus!.join('、')}
          </div>}
        </div> : <p className="mt-2 text-[11px] text-muted-foreground">还没有生成当日分析，点击右上角按钮生成。</p>)}
      </section>

      {trendAll && trendCodes.length > 0 && !trendLoading && chartHistory && <>
        <div className="flex items-center gap-1 text-[11px]" role="tablist" aria-label="题材强度图表切换">
          {([['line', '趋势线'], ['bump', '排名变化'], ['heat', '热力图']] as const).map(([key, label]) => (
            <button key={key} type="button" role="tab" aria-selected={chartView === key} onClick={() => setChartView(key)} className={`rounded-md border px-2.5 py-1 transition-colors ${chartView === key ? 'border-primary/50 bg-primary/15 font-medium text-foreground' : 'border-border/60 text-muted-foreground hover:bg-accent/40'}`}>{label}</button>
          ))}
          <span className="ml-auto text-[10px] text-muted-foreground">已选 {trendCodes.length}/8</span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[10.5px]">
          {trendCodes.map(code => {
            const name = (data?.items || []).find(item => item.code === code)?.name || trendAll.series?.[code]?.name || code
            const latest = [...(trendAll.series?.[code]?.points || [])].reverse().find(point => point.score != null)?.score
            const isHidden = hiddenCodes.has(code)
            return <span key={code} className={`inline-flex items-center gap-1 rounded border border-border/50 px-1.5 py-0.5 transition-opacity ${isHidden ? 'opacity-40' : ''}`}>
              <button type="button" aria-pressed={!isHidden} title={isHidden ? '点击显示该题材趋势线' : '点击隐藏该题材趋势线'} onClick={() => toggleHidden(code)} className="inline-flex items-center gap-1 hover:text-foreground">
                <i className="inline-block h-0.5 w-3 rounded-full" style={{ background: colorOf(code) }} />
                <span>{name}</span>
                {latest != null && <b className="tabular-nums">{latest.toFixed(0)}</b>}
              </button>
              <button type="button" aria-label={`移除 ${name}`} disabled={trendCodes.length <= 1} onClick={() => setTrendCodes(prev => (prev.length <= 1 ? prev : prev.filter(item => item !== code)))} className="text-muted-foreground hover:text-foreground disabled:opacity-30">×</button>
            </span>
          })}
          <select aria-label="添加题材" value="" disabled={trendCodes.length >= 8} onChange={event => {
            const code = event.target.value
            if (!code || !trendAll.series?.[code]) return
            setHiddenCodes(prev => { if (!prev.has(code)) return prev; const next = new Set(prev); next.delete(code); return next })
            setTrendCodes(prev => (prev.length >= 8 || prev.includes(code) ? prev : [...prev, code]))
          }} className="h-6 rounded border border-border/60 bg-transparent px-1 text-[10.5px] outline-none disabled:opacity-40">
            <option value="">+ 添加题材</option>
            {(data?.items || [])
              .filter(item => !trendCodes.includes(item.code) && (trendAll.series?.[item.code]?.points || []).some(point => point.score != null))
              .map(item => <option key={item.code} value={item.code}>{item.name} · {item.score.toFixed(0)}</option>)}
          </select>
        </div>
        {chartView === 'line' && <ThemeTrendChart history={chartHistory} hideControls hiddenCodes={Array.from(hiddenCodes)} onToggleTopic={toggleHidden} />}
        {chartView === 'bump' && <ThemeBumpChart history={chartHistory} />}
        {chartView === 'heat' && <ThemeHeatmap history={chartHistory} />}
      </>}

      <div className="rounded-xl border border-border/60 bg-card/70">
        <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border/50 px-3 py-2.5">
          <div className="min-w-0">
            <h2 className="text-[14px] font-semibold leading-none">题材强度</h2>
            <p className="mt-1 text-[10.5px] leading-none text-muted-foreground">
              涨停结构 · 龙头高度 · 宽度 · 资金 · 涨幅，合成为 0–100 分并给出阶段策略
            </p>
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-2 text-[10.5px] text-muted-foreground">
            <label className="inline-flex items-center gap-1">
              <span>日期</span>
              <select
                aria-label="选择题材强度日期"
                value={dates.includes(date) ? date : (dates[0] || '')}
                onChange={event => { setActive(''); setDate(event.target.value) }}
                className="h-7 rounded-md border border-border/60 bg-transparent px-1.5 text-[11px] outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
              >
                {(dates.length ? dates : data?.trade_date ? [data.trade_date] : []).map(day => (
                  <option key={day} value={day}>{day}</option>
                ))}
              </select>
            </label>
            <span className="hidden text-muted-foreground sm:inline">16:33 定时计算</span>
            <button
              type="button"
              disabled={backfilling}
              className="rounded-md border border-border/60 px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 disabled:opacity-50"
              onClick={() => void backfill()}
            >
              {backfilling ? '补算中…' : '补算近10日'}
            </button>
            <button
              type="button"
              className="rounded-md border border-border/60 px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
              onClick={() => setReload(value => value + 1)}
            >
              刷新
            </button>
          </div>
        </header>

        <div className="flex flex-wrap items-center gap-2 border-b border-border/40 px-3 py-2">
          {(['主升', '发酵', '分歧', '退潮'] as const).map(stage => (
            <span key={stage} className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10.5px] ${stageTone[stage]}`}>
              {stage} <b className="tabular-nums">{stages[stage] ?? 0}</b>
            </span>
          ))}
          <span className="mx-1 hidden h-3 w-px bg-border sm:block" />
          <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="题材筛选">
            {filters.map(item => (
              <button
                key={item.key}
                type="button"
                role="tab"
                aria-selected={filter === item.key}
                className={`rounded px-2 py-0.5 text-[11px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 ${
                  filter === item.key ? 'bg-primary/15 font-medium text-primary' : 'text-muted-foreground hover:text-foreground'
                }`}
                onClick={() => setFilter(item.key)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <input
            value={query}
            onChange={event => setQuery(event.target.value)}
            placeholder="搜题材"
            aria-label="搜索题材"
            className="ml-auto h-7 w-28 rounded-md border border-border/60 bg-transparent px-2 text-[11px] outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
          />
        </div>

        {loading && <div className="py-16 text-center text-[12px] text-muted-foreground">正在计算题材强度…</div>}
        {!loading && error && <div className="py-16 text-center text-[12px] text-amber-400">{error}</div>}
        {!loading && !error && data?.error && (
          <div className="flex flex-col items-center gap-3 py-14 text-center text-[12px] text-muted-foreground">
            <span className="text-amber-400">{data.error}</span>
            <button
              type="button"
              disabled={backfilling}
              onClick={() => void backfill()}
              className="rounded-md bg-primary px-3 py-1.5 text-[11.5px] font-medium text-primary-foreground disabled:opacity-50"
            >
              {backfilling ? '补算中…' : '现在补算近10日'}
            </button>
          </div>
        )}
        {!loading && !error && !data?.error && shown.length === 0 && (
          <div className="py-16 text-center text-[12px] text-muted-foreground">没有符合条件的题材</div>
        )}

        {!loading && shown.length > 0 && (
          <>
            <div className="hidden grid-cols-[32px_minmax(0,1fr)_76px_84px_64px_64px_64px_110px] items-center gap-2 border-b border-border/40 px-3 py-1.5 text-[10px] text-muted-foreground md:grid">
              <span>#</span>
              <span>题材 / 成分</span>
              <span className="text-right">强度</span>
              <span className="text-right">涨停（今/昨）</span>
              <span className="text-right">最高板</span>
              <span className="text-right">宽度</span>
              <span className="text-right">额占比</span>
              <span>阶段 / 策略</span>
            </div>

            <ul className="divide-y divide-border/40">
              {shown.map((item, index) => {
                const expanded = active === item.name
                return (
                  <li key={item.code} id={`theme-row-${item.name}`}>
                    <button
                      type="button"
                      aria-expanded={expanded}
                      onClick={() => setActive(expanded ? '' : item.name)}
                      className="grid w-full grid-cols-[24px_minmax(0,1fr)_auto] items-center gap-2 px-3 py-2.5 text-left transition-colors hover:bg-muted/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 md:grid-cols-[32px_minmax(0,1fr)_76px_84px_64px_64px_64px_110px]"
                    >
                      <span className={`text-[11px] tabular-nums ${index < 3 ? 'font-semibold text-foreground' : 'text-muted-foreground'}`}>
                        {index + 1}
                      </span>
                      <span className="min-w-0">
                        <span className="flex items-center gap-2">
                          <span className="truncate text-[12.5px] font-medium">{item.name}</span>
                          <span className={`rounded border px-1 py-0.5 text-[10px] leading-none md:hidden ${stageTone[item.stage]}`}>{item.stage}</span>
                        </span>
                        <span className="mt-0.5 block truncate text-[10px] text-muted-foreground" title="首封：当日该题材涨停成分中最早的首次封板时间；越早代表抢筹和发酵越快。涨停池未取到首封字段时显示 —">
                          {item.members} 只成分 · 均涨 {fmt(item.change_pct)}% · 首封 {sealText(item.first_seal)}
                        </span>
                        <span className="mt-1 flex items-center gap-2 text-[10px] text-muted-foreground md:hidden">
                          <span>涨停 {item.zt_today}</span>
                          <span>高度 {item.max_days}</span>
                          <span>宽度 {fmt(item.breadth)}%</span>
                        </span>
                      </span>
                      <span className={`text-right text-[13px] font-semibold tabular-nums ${scoreTone(item.score)}`}>
                        {fmt(item.score, 0)}
                      </span>
                      <span className="hidden text-right text-[11px] tabular-nums md:block">
                        {item.zt_today}
                        <span className="text-muted-foreground"> / {item.zt_prev}</span>
                        {item.accel >= 3 && <span className="ml-1 text-rose-300">↑{item.accel}</span>}
                        {item.accel <= -3 && <span className="ml-1 text-emerald-300">↓{Math.abs(item.accel)}</span>}
                      </span>
                      <span className="hidden text-right text-[11px] tabular-nums md:block">{item.max_days} 板</span>
                      <span className="hidden text-right text-[11px] tabular-nums md:block">{fmt(item.breadth)}%</span>
                      <span className="hidden text-right text-[11px] tabular-nums md:block">{fmt(item.amount_share, 2)}%</span>
                      <span className="hidden md:block">
                        <span className={`inline-flex rounded border px-1.5 py-0.5 text-[10px] leading-none ${stageTone[item.stage]}`}>{item.stage}</span>
                        <span className="mt-1 block truncate text-[10px] text-muted-foreground">{item.action.split('：')[0]}</span>
                      </span>
                    </button>

                    {expanded && (
                      <div className="grid gap-3 border-t border-border/40 bg-background/30 px-3 py-3 md:grid-cols-[minmax(0,1fr)_260px]">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className={`rounded border px-1.5 py-0.5 text-[10.5px] ${stageTone[item.stage]}`}>{item.stage}</span>
                            <span className="text-[12px] font-medium">{item.action}</span>
                          </div>
                          <div className="mt-2 grid grid-cols-5 gap-1.5">
                            {Object.entries(item.parts).map(([label, value]) => {
                              const max = label === '涨停结构' ? 32 : label === '龙头高度' || label === '板块宽度' ? 20 : 15
                              return (
                                <div key={label} className="rounded-md border border-border/50 bg-card/60 px-1.5 py-1.5">
                                  <div className="text-[9.5px] leading-none text-muted-foreground">{label}</div>
                                  <div className="mt-1 text-[11px] tabular-nums">
                                    {fmt(value, 1)}<span className="text-[9px] text-muted-foreground">/{max}</span>
                                  </div>
                                  <div className="mt-1 h-1 overflow-hidden rounded-full bg-muted">
                                    <div className="h-full rounded-full bg-primary/70" style={{ width: `${Math.min(100, (value / max) * 100)}%` }} />
                                  </div>
                                </div>
                              )
                            })}
                          </div>
                          <ul className="mt-2 space-y-1 text-[11px] text-muted-foreground">
                            {item.tips.map(tip => <li key={tip}>· {tip}</li>)}
                          </ul>
                          {item.risks.length > 0 && (
                            <ul className="mt-1 space-y-1 text-[11px] text-amber-300/90">
                              {item.risks.map(risk => <li key={risk}>⚠ {risk}</li>)}
                            </ul>
                          )}
                        </div>
                        <div className="flex flex-col gap-2">
                          <dl className="grid grid-cols-2 gap-x-3 gap-y-1 rounded-md border border-border/50 bg-card/60 px-2 py-2 text-[10.5px] tabular-nums">
                            <div><dt className="text-muted-foreground">今日涨停</dt><dd>{item.zt_today} 家</dd></div>
                            <div><dt className="text-muted-foreground">昨日涨停</dt><dd>{item.zt_prev} 家</dd></div>
                            <div><dt className="text-muted-foreground">梯队</dt><dd>{item.ladder} 家</dd></div>
                            <div><dt className="text-muted-foreground" title="当日该题材涨停成分中最早的首次封板时间；未取到涨停池首封时为 —">首封</dt><dd>{sealText(item.first_seal)}</dd></div>
                            <div><dt className="text-muted-foreground">均涨</dt><dd>{fmt(item.change_pct)}%</dd></div>
                            <div><dt className="text-muted-foreground">额占比</dt><dd>{fmt(item.amount_share, 2)}%</dd></div>
                          </dl>
                          <button
                            type="button"
                            className="rounded-md bg-primary px-2 py-1.5 text-[11.5px] font-medium text-primary-foreground transition-opacity hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
                            onClick={() => onPickTheme(item.name)}
                          >
                            用这个题材去选股
                          </button>
                          <p className="text-[10px] leading-relaxed text-muted-foreground">
                            点上方题材名可收起；换题材时右侧候选池会跟着切换同题材口径。
                          </p>
                        </div>
                        <div className="md:col-span-2">
                          <div className="mb-1.5 flex items-center justify-between gap-2">
                            <h4 className="text-[11.5px] font-medium">龙头 / 前排（{item.leaders?.length ?? 0}）</h4>
                            <span className="text-[10px] text-muted-foreground">按连板高度、首封时间排序，最多 10 只</span>
                          </div>
                          {item.leaders?.length ? (
                            <div className="grid grid-cols-2 gap-1 md:grid-cols-5">
                              {item.leaders.map(leader => (
                                <button
                                  key={leader.symbol}
                                  type="button"
                                  onClick={() => onOpenStock?.(leader.symbol, leader.name)}
                                  title={[onOpenStock ? `打开 ${leader.name} 个股详情` : leader.name, ...(leader.leader_reasons || [])].join(' · ')}
                                  className={`rounded-md border bg-card/60 px-2 py-1.5 text-left transition-colors hover:border-primary/40 hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 ${leader.tag === '龙头' ? 'border-rose-500/45' : 'border-border/50'}`}
                                >
                                  <span className="flex items-center justify-between gap-1">
                                    <span className="truncate text-[11px] font-medium">{leader.name}</span>
                                    <span className={`shrink-0 rounded px-1 py-0.5 text-[9.5px] leading-none ${
                                      leader.tag === '龙头'
                                        ? 'bg-rose-500/25 font-semibold text-rose-200'
                                        : leader.tag === '龙二' || leader.tag === '龙三'
                                          ? 'bg-amber-500/15 text-amber-300'
                                          : leader.is_zt
                                            ? 'bg-muted/50 text-muted-foreground'
                                            : 'border border-border/50 text-muted-foreground'
                                    }`}>
                                      {leader.tag || (leader.is_zt ? `${leader.days || 1}板` : '前排')}
                                      {leader.is_zt && <span className="ml-1 opacity-80">{leader.days || 1}板</span>}
                                    </span>
                                  </span>
                                  <span className="mt-0.5 flex items-center justify-between text-[9.5px] tabular-nums text-muted-foreground">
                                    <span>{leader.symbol}</span>
                                    <span className={leader.change_pct > 0 ? 'text-stock-up' : leader.change_pct < 0 ? 'text-stock-down' : ''}>
                                      {leader.change_pct > 0 ? '+' : ''}{fmt(leader.change_pct, 2)}%
                                    </span>
                                  </span>
                                  <span className="mt-0.5 flex items-center justify-between text-[9.5px] text-muted-foreground">
                                    <span>{leader.first_seal ? `首封 ${sealText(leader.first_seal)}` : '未涨停'}</span>
                                    <span>{leader.amount ? `${fmt(leader.amount, 2)} 亿` : ''}</span>
                                  </span>
                                  {leader.leader_score != null && (
                                    <span className="mt-0.5 flex items-center justify-between text-[9.5px]">
                                      <span className="text-muted-foreground">龙头分</span>
                                      <b className={leader.leader_score >= 75 ? 'text-rose-300' : leader.leader_score >= 55 ? 'text-amber-300' : 'text-muted-foreground'}>
                                        {leader.leader_score.toFixed(0)}
                                      </b>
                                    </span>
                                  )}
                                </button>
                              ))}
                            </div>
                          ) : (
                            <p className="text-[10.5px] text-muted-foreground">该题材暂无可展示的龙头或前排个股。</p>
                          )}
                        </div>
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
            <p className="border-t border-border/40 px-3 py-2 text-[10px] text-muted-foreground">
              强度分只描述题材，不构成买卖建议；黄色⚠为风险提示。数据来自本地日线与涨停池，刷新有 2 分钟缓存。
            </p>
          </>
        )}
      </div>
    </section>
  )
}
