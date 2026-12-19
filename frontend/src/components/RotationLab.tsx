import { useEffect, useMemo, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import RotationChart, { type RotationHover, type RotationTimeRange } from './RotationChart'

type SeriesResponse = {
  symbol_a: string
  symbol_b: string
  dates: string[]
  a: number[]
  b: number[]
  ratio: number[]
  ma: Record<string, Array<number | null>>
  error?: string
}

type RotationResult = {
  symbol_a?: string
  symbol_b?: string
  saved_at?: string
  label: string
  dates: string[]
  equity: number[]
  hold_a: number[]
  hold_b: number[]
  switches: Array<{ date: string; from: 'A' | 'B'; to: 'A' | 'B' }>
  metrics: {
    total_return: number
    annualized_return: number
    max_drawdown: number
    switch_count: number
    hold_a_return: number
    hold_b_return: number
    years: number
  }
  start: string
  end: string
  error?: string
}

type RotationRequest = {
  symbol_a: string
  symbol_b: string
  method: 'ratio_ma' | 'momentum'
  lookback: number
  rebalance: number
  start: string
  end: string
  cost_rate: number
  days: number
}

type RotationLastResponse = {
  result: RotationResult | null
  request: Partial<RotationRequest> | null
  saved_at: string
}

const SYMBOL_GROUPS = [
  {
    label: '宽基',
    items: [
      { code: '510300', name: '沪深300ETF 510300' },
      { code: '510500', name: '中证500ETF 510500' },
      { code: '512100', name: '中证1000ETF 512100' },
      { code: '588000', name: '科创50ETF 588000' },
      { code: '159915', name: '创业板ETF 159915' },
      { code: '159949', name: '创业板50ETF 159949' },
    ],
  },
  {
    label: '红利 / 价值',
    items: [
      { code: '510880', name: '红利ETF 510880' },
      { code: '515080', name: '中证红利ETF 515080' },
      { code: '512890', name: '红利低波ETF 512890' },
      { code: '515100', name: '红利低波100ETF 515100' },
    ],
  },
  {
    label: '行业主题',
    items: [
      { code: '512480', name: '半导体ETF 512480' },
      { code: '159995', name: '芯片ETF 159995' },
      { code: '512690', name: '酒ETF 512690' },
      { code: '512660', name: '军工ETF 512660' },
      { code: '515030', name: '新能源车ETF 515030' },
      { code: '515790', name: '光伏ETF 515790' },
      { code: '512170', name: '医疗ETF 512170' },
      { code: '512800', name: '银行ETF 512800' },
      { code: '512200', name: '房地产ETF 512200' },
      { code: '159928', name: '消费ETF 159928' },
      { code: '512980', name: '传媒ETF 512980' },
      { code: '515050', name: '5G通信ETF 515050' },
    ],
  },
  {
    label: '债券 / 黄金 / 海外',
    items: [
      { code: '511260', name: '十年国债ETF 511260' },
      { code: '518880', name: '黄金ETF 518880' },
      { code: '513100', name: '纳指ETF 513100' },
      { code: '513500', name: '标普500ETF 513500' },
    ],
  },
]

const SYMBOLS = SYMBOL_GROUPS.flatMap(group => group.items)

const COLORS = { a: '#f59e0b', b: '#38bdf8', ratio: '#a78bfa', ma20: '#f43f5e', ma60: '#34d399', strategy: '#f43f5e', holdA: '#f59e0b', holdB: '#38bdf8' }

const nameOf = (code: string) => SYMBOLS.find(item => item.code === code)?.name || code
const pct = (value?: number | null) => (value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`)

export default function RotationLab() {
  const [symbolA, setSymbolA] = useState('510880')
  const [symbolB, setSymbolB] = useState('159915')
  const [series, setSeries] = useState<SeriesResponse | null>(null)
  const [result, setResult] = useState<RotationResult | null>(null)
  const [method, setMethod] = useState<'ratio_ma' | 'momentum'>('ratio_ma')
  const [lookback, setLookback] = useState(60)
  const [rebalance, setRebalance] = useState(5)
  const [start, setStart] = useState('2024-01-02')
  const [end, setEnd] = useState(() => new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' }))
  const [loading, setLoading] = useState(false)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [hover, setHover] = useState<RotationHover>(null)
  const [range, setRange] = useState<RotationTimeRange>(null)
  const [resetToken, setResetToken] = useState(0)
  const [savedAt, setSavedAt] = useState('')
  const [savedRequest, setSavedRequest] = useState<RotationRequest | null>(null)

  useEffect(() => {
    let alive = true
    fetchAPI<RotationLastResponse>('/strategy/rotation/last', { cache: 'no-store' })
      .then(res => {
        if (!alive || !res.result || res.result.error) return
        const req = res.request || {}
        if (req.symbol_a) setSymbolA(req.symbol_a)
        if (req.symbol_b) setSymbolB(req.symbol_b)
        if (req.method === 'ratio_ma' || req.method === 'momentum') setMethod(req.method)
        if (typeof req.lookback === 'number') setLookback(req.lookback)
        if (typeof req.rebalance === 'number') setRebalance(req.rebalance)
        const startValue = req.start || res.result!.start || ''
        const endValue = req.end || res.result!.end || ''
        if (startValue) setStart(startValue)
        if (endValue) setEnd(endValue)
        setSavedRequest({
          symbol_a: req.symbol_a || res.result!.symbol_a || symbolA,
          symbol_b: req.symbol_b || res.result!.symbol_b || symbolB,
          method: req.method || 'ratio_ma',
          lookback: req.lookback ?? 60,
          rebalance: req.rebalance ?? 5,
          start: startValue,
          end: endValue,
          cost_rate: req.cost_rate ?? 0.0002,
          days: req.days ?? 1400,
        })
        setResult(res.result)
        setSavedAt(res.saved_at || res.result.saved_at || '')
      })
      .catch(() => {})
    return () => { alive = false }
  }, [])

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    fetchAPI<SeriesResponse>(`/strategy/rotation/series?symbol_a=${symbolA}&symbol_b=${symbolB}&days=1400`)
      .then(res => { if (alive) setSeries(res) })
      .catch(err => { if (alive) setError(err instanceof Error ? err.message : '读取行情失败') })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [symbolA, symbolB])

  const run = async () => {
    setRunning(true)
    setError('')
    const payload: RotationRequest = { symbol_a: symbolA, symbol_b: symbolB, method, lookback, rebalance, start, end, cost_rate: 0.0002, days: 1400 }
    try {
      const res = await fetchAPI<RotationResult>('/strategy/rotation/backtest', {
        method: 'POST',
        body: JSON.stringify(payload),
      })
      setResult(res)
      if (res.error) {
        setError(res.error)
      } else {
        setSavedRequest(payload)
        setSavedAt(res.saved_at || new Date().toISOString())
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '回测失败')
    } finally {
      setRunning(false)
    }
  }

  const dirty = !!savedRequest && (
    savedRequest.symbol_a !== symbolA || savedRequest.symbol_b !== symbolB ||
    savedRequest.method !== method || savedRequest.lookback !== lookback ||
    savedRequest.rebalance !== rebalance || savedRequest.start !== start || savedRequest.end !== end
  )
  const resultSymbolA = savedRequest?.symbol_a || symbolA
  const resultSymbolB = savedRequest?.symbol_b || symbolB

  const priceSeries = useMemo(() => series ? [
    { name: `A · ${nameOf(symbolA)}`, values: series.a, color: COLORS.a },
    { name: `B · ${nameOf(symbolB)}`, values: series.b, color: COLORS.b },
  ] : [], [series, symbolA, symbolB])

  const ratioSeries = useMemo(() => series ? [
    { name: 'A/B 比值', values: series.ratio, color: COLORS.ratio },
    ...(series.ma?.['20'] ? [{ name: 'MA20', values: series.ma['20'], color: COLORS.ma20 }] : []),
    ...(series.ma?.['60'] ? [{ name: 'MA60', values: series.ma['60'], color: COLORS.ma60 }] : []),
  ] : [], [series])

  const switchMarkers = useMemo(() => (dirty ? [] : (result?.switches || []).map(item => ({
    date: item.date,
    label: item.to === 'A' ? '→A' : '→B',
    tone: item.to === 'A' ? 'buy' as const : 'sell' as const,
  }))), [result, dirty])

  const equitySeries = useMemo(() => result ? [
    { name: '轮动净值', values: result.equity.map(value => value * 100), color: COLORS.strategy },
    { name: `持有 ${nameOf(resultSymbolA)}`, values: result.hold_a.map(value => value * 100), color: COLORS.holdA },
    { name: `持有 ${nameOf(resultSymbolB)}`, values: result.hold_b.map(value => value * 100), color: COLORS.holdB },
  ] : [], [result, resultSymbolA, resultSymbolB])

  const currentSignal = useMemo(() => {
    if (!series?.dates.length) return null
    const n = series.dates.length
    const last = n - 1
    const window = Math.max(2, Math.min(lookback, n))
    const ma = series.ratio.slice(n - window).reduce((sum, value) => sum + value, 0) / window
    const retA = series.a[last] / series.a[last - window] - 1
    const retB = series.b[last] / series.b[last - window] - 1
    const ratio = series.ratio[last]
    const signal = method === 'ratio_ma' ? (ratio >= ma ? 'A' : 'B') : (retA >= retB ? 'A' : 'B')
    return { signal, ratio, ma, retA, retB, date: series.dates[last] }
  }, [series, method, lookback])

  const holding = result && result.switches.length >= 0
    ? (result.switches.length ? result.switches[result.switches.length - 1].to : 'A')
    : null

  return (
    <div className="space-y-3">
      <section className="card p-3">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <h2 className="text-sm font-semibold">红利 / 创业板 相对强弱与轮动</h2>
            <p className="mt-0.5 text-[11px] text-muted-foreground">同区间归一化价格、A/B 比值曲线与比值均线；回测按信号在两只 ETF 之间切换。</p>
          </div>
          <div className="ml-auto flex flex-wrap items-end gap-2 text-[11px]">
            <label className="flex flex-col gap-1"><span className="text-muted-foreground">标的 A</span>
              <select className="h-8 rounded-md border border-border/60 bg-background px-2" value={symbolA} onChange={e => setSymbolA(e.target.value)}>
                {SYMBOL_GROUPS.map(group => (
                  <optgroup key={group.label} label={group.label}>
                    {group.items.map(item => <option key={item.code} value={item.code}>{item.name}</option>)}
                  </optgroup>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1"><span className="text-muted-foreground">标的 B</span>
              <select className="h-8 rounded-md border border-border/60 bg-background px-2" value={symbolB} onChange={e => setSymbolB(e.target.value)}>
                {SYMBOL_GROUPS.map(group => (
                  <optgroup key={group.label} label={group.label}>
                    {group.items.map(item => <option key={item.code} value={item.code}>{item.name}</option>)}
                  </optgroup>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1"><span className="text-muted-foreground">开始</span>
              <input type="date" className="h-8 rounded-md border border-border/60 bg-background px-2" value={start} onChange={e => setStart(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1"><span className="text-muted-foreground">结束</span>
              <input type="date" className="h-8 rounded-md border border-border/60 bg-background px-2" value={end} onChange={e => setEnd(e.target.value)} />
            </label>
          </div>
        </div>
        {error && <p role="alert" className="mt-2 text-[11px] text-amber-400">{error}</p>}
      </section>

      <section className="card p-3">
        <h3 className="text-[12px] font-semibold">三张图的关系与信号逻辑</h3>
        <div className="mt-2 grid gap-3 md:grid-cols-2">
          <div>
            <h4 className="text-[11px] font-medium text-foreground">它们怎么串起来</h4>
            <ol className="mt-1 list-decimal space-y-1 pl-4 text-[11px] text-muted-foreground">
              <li><b className="text-foreground">价格图</b>：A、B 归一化到 100，用来比较谁强。</li>
              <li><b className="text-foreground">比值图</b>：由上面两条价格相除得到 A/B 比值，再看它和均线的关系。</li>
              <li><b className="text-foreground">换仓点</b>：信号从 A 变 B（或反过来）的日期，就是买卖点，竖虚线+箭头标记。</li>
              <li><b className="text-foreground">回测净值</b>：按这些换仓点持有对应 ETF 得到的净值，和一直持有 A / B 对比。</li>
            </ol>
            <p className="mt-1 text-[10.5px] text-muted-foreground">三张图共享缩放窗口和十字线：在任意一张图上滚轮缩放/拖动/悬停，另外两张会同步。</p>
          </div>
          <div>
            <h4 className="text-[11px] font-medium text-foreground">两种信号怎么算</h4>
            <div className="mt-1 space-y-1.5 text-[11px] text-muted-foreground">
              <p><b className="text-foreground">① 比值均线交叉</b>：<code className="rounded bg-muted/40 px-1">比值 = A价 / B价</code>。比值 ≥ 它的 {method === 'ratio_ma' ? lookback : 60} 日均线 → 持有 A；低于均线 → 持有 B。只有穿越均线才换仓。</p>
              <p><b className="text-foreground">② 相对动量</b>：每 {rebalance} 个交易日比较一次，A、B 过去 {lookback} 日涨幅谁大就持有谁；调仓间隔没到就保持不动。</p>
              <p>两种信号都按<b className="text-foreground">前一交易日收盘</b>产生，次日收盘执行，每次切换计 2bp 成本。</p>
            </div>
            {currentSignal && (
              <div className="mt-2 rounded-md border border-border/50 bg-muted/10 px-2 py-1.5 text-[11px]">
                <div className="text-muted-foreground">最新一天（{currentSignal.date}）</div>
                <div className="mt-0.5">
                  信号：<b className={currentSignal.signal === 'A' ? 'text-amber-300' : 'text-sky-300'}>
                    {currentSignal.signal === 'A' ? `持有 A（${nameOf(symbolA)}）` : `持有 B（${nameOf(symbolB)}）`}
                  </b>
                </div>
                <div className="mt-0.5 text-muted-foreground">
                  {method === 'ratio_ma'
                    ? `比值 ${currentSignal.ratio.toFixed(3)} vs ${lookback} 日均线 ${currentSignal.ma.toFixed(3)}`
                    : `A ${(currentSignal.retA * 100).toFixed(2)}% vs B ${(currentSignal.retB * 100).toFixed(2)}%（${lookback} 日）`}
                </div>
              </div>
            )}
          </div>
        </div>
      </section>

      <section className="card p-2">
        <div className="flex flex-wrap items-center gap-2 text-[10.5px] text-muted-foreground">
          <span>操作同 K 线工作台：双指缩放、单指左右拖动、滚轮缩放、双击图表重置。{hover ? ` 当前十字线：${hover.date}` : ''}</span>
          <button type="button" className="ml-auto rounded border border-border/60 px-2 py-0.5 hover:bg-muted/40" onClick={() => setResetToken(value => value + 1)}>重置全部图表</button>
        </div>
      </section>

      <section className="card p-3">
        <header className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="text-[12.5px] font-semibold">归一化价格（起点 = 100）</h3>
          <span className="text-[10px] text-muted-foreground">{loading ? '读取中…' : series?.dates.length ? `${series.dates[0]} → ${series.dates[series.dates.length - 1]}` : ''}</span>
        </header>
        <RotationChart source="price" dates={series?.dates || []} series={priceSeries} height={210} markers={switchMarkers} range={range} onRange={setRange} hover={hover} onHover={setHover} resetToken={resetToken} onReset={() => setResetToken(value => value + 1)} />
      </section>

      <section className="card p-3">
        <header className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
          <h3 className="text-[12.5px] font-semibold">A/B 比值曲线</h3>
          <span className="text-[10px] text-muted-foreground">比值在均线上方 = A 相对更强；下方 = B 相对更强</span>
        </header>
        <RotationChart source="ratio" dates={series?.dates || []} series={ratioSeries} height={200} yFormat={value => value.toFixed(2)} markers={switchMarkers} range={range} onRange={setRange} hover={hover} onHover={setHover} resetToken={resetToken} onReset={() => setResetToken(value => value + 1)} />
      </section>

      <section className="card p-3">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <h3 className="text-[12.5px] font-semibold">轮动回测</h3>
            <p className="mt-0.5 text-[10.5px] text-muted-foreground">信号用前一交易日收盘，按次日收盘收益近似；每次切换计 2bp 成本。</p>
          </div>
          <div className="ml-auto flex flex-wrap items-end gap-2 text-[11px]">
            <label className="flex flex-col gap-1"><span className="text-muted-foreground">信号</span>
              <select className="h-8 rounded-md border border-border/60 bg-background px-2" value={method} onChange={e => setMethod(e.target.value as 'ratio_ma' | 'momentum')}>
                <option value="ratio_ma">比值均线交叉</option>
                <option value="momentum">相对动量</option>
              </select>
            </label>
            <label className="flex flex-col gap-1"><span className="text-muted-foreground">{method === 'ratio_ma' ? '均线周期' : '动量窗口'}</span>
              <input type="number" min={5} max={250} className="h-8 w-20 rounded-md border border-border/60 bg-background px-2" value={lookback} onChange={e => setLookback(Number(e.target.value) || 20)} />
            </label>
            {method === 'momentum' && (
              <label className="flex flex-col gap-1"><span className="text-muted-foreground">调仓间隔</span>
                <input type="number" min={1} max={60} className="h-8 w-20 rounded-md border border-border/60 bg-background px-2" value={rebalance} onChange={e => setRebalance(Number(e.target.value) || 5)} />
              </label>
            )}
            {savedAt && <span className="self-end pb-1 text-[10px] text-muted-foreground" title={`保存于 ${savedAt}`}>{dirty ? '参数已改，点击运行更新' : '已加载上次回测'}</span>}
            <button type="button" disabled={running || loading} onClick={() => void run()} className="h-8 rounded-md bg-primary px-3 text-[11.5px] font-medium text-primary-foreground disabled:opacity-50">
              {running ? '回测中…' : savedRequest ? '重新运行回测' : '运行轮动回测'}
            </button>
          </div>
        </div>

        {result && !result.error && (
          <>
            <div className="mt-3 grid grid-cols-2 gap-2 text-[11px] sm:grid-cols-3 lg:grid-cols-6">
              {[
                ['总收益', pct(result.metrics.total_return)],
                ['年化', pct(result.metrics.annualized_return)],
                ['最大回撤', pct(result.metrics.max_drawdown)],
                ['切换次数', String(result.metrics.switch_count)],
                ['持有 A', pct(result.metrics.hold_a_return)],
                ['持有 B', pct(result.metrics.hold_b_return)],
              ].map(([label, value]) => (
                <div key={label} className="rounded-md border border-border/50 bg-muted/10 px-2 py-1.5">
                  <div className="text-muted-foreground">{label}</div>
                  <div className="mt-0.5 text-[12.5px] font-semibold tabular-nums">{value}</div>
                </div>
              ))}
            </div>

            <p className="mt-2 text-[10.5px] text-muted-foreground">
              {savedAt && <span className="mr-2 rounded bg-muted/40 px-1.5 py-0.5 text-[10px]">保存于 {savedAt.replace('T', ' ').slice(0, 19)}{dirty ? ' · 参数已修改' : ''}</span>}
              区间 {result.start} → {result.end} · {result.label} · 当前持有：
              <b className="text-foreground">{holding === 'A' ? nameOf(resultSymbolA) : holding === 'B' ? nameOf(resultSymbolB) : '—'}</b>
              {result.switches.length > 0 && (
                <span className="ml-2">最近切换 {result.switches[result.switches.length - 1].date}：{result.switches[result.switches.length - 1].from === 'A' ? nameOf(resultSymbolA) : nameOf(resultSymbolB)} → {result.switches[result.switches.length - 1].to === 'A' ? nameOf(resultSymbolA) : nameOf(resultSymbolB)}</span>
              )}
            </p>

            <div className="mt-2">
              <RotationChart
                source="equity"
                dates={result.dates}
                series={equitySeries}
                height={220}
                yFormat={value => value.toFixed(0)}
                markers={switchMarkers}
                range={range}
                onRange={setRange}
                hover={hover}
                onHover={setHover}
                resetToken={resetToken}
              />
            </div>

            {result.switches.length > 0 && (
              <details className="mt-2">
                <summary className="cursor-pointer text-[11px] text-muted-foreground">切换记录（{result.switches.length} 次）</summary>
                <div className="mt-1 max-h-56 overflow-auto rounded-md border border-border/50">
                  <table className="w-full text-[10.5px]">
                    <thead className="sticky top-0 bg-muted/40 text-muted-foreground">
                      <tr><th className="px-2 py-1 text-left">日期</th><th className="px-2 py-1 text-left">卖出</th><th className="px-2 py-1 text-left">买入</th></tr>
                    </thead>
                    <tbody>
                      {result.switches.map((row, index) => (
                        <tr
                          key={`${row.date}-${index}`}
                          className="cursor-pointer border-t border-border/40 hover:bg-muted/30"
                          onMouseEnter={() => setHover({ date: row.date, source: 'table' })}
                          onFocus={() => setHover({ date: row.date, source: 'table' })}
                          onClick={() => setHover({ date: row.date, source: 'table' })}
                          onMouseLeave={() => setHover(null)}
                          tabIndex={0}
                        >
                          <td className="px-2 py-1 tabular-nums">{row.date}</td>
                          <td className="px-2 py-1">{row.from === 'A' ? nameOf(resultSymbolA) : nameOf(resultSymbolB)}</td>
                          <td className="px-2 py-1">{row.to === 'A' ? nameOf(resultSymbolA) : nameOf(resultSymbolB)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
          </>
        )}
      </section>
    </div>
  )
}
