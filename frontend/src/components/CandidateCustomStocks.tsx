import { useEffect, useMemo, useRef, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import { CandleSpark, type SparkBar } from './CandleSpark'
import IntradayMini, { LIVE_REFRESH_MS, inPollingSession } from './IntradayMini'
import './candidate-desk.css'

type CustomStock = { symbol: string; name: string }
type StockOption = { symbol: string; name: string }
type QuoteRow = {
  symbol: string
  current_price?: number | null
  change_pct?: number | null
  turnover?: number | null
}

type Props = {
  openStock: (stock: { symbol: string; name: string }, initialMiniMode?: 'kline' | 'intraday') => void
}

const errorText = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const pctText = (value?: number | null) => (value == null ? '' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`)
const color = (value?: number | null) => (value == null || value === 0 ? '' : value > 0 ? 'text-stock-up' : 'text-stock-down')
const money = (value?: number | null) => {
  if (value == null || !Number.isFinite(Number(value))) return '—'
  const n = Number(value)
  return n >= 1e8 ? `${(n / 1e8).toFixed(2)} 亿` : `${(n / 1e4).toFixed(1)} 万`
}

/** 接力候选池的「自定义股票」栏：可从股票库添加/移除，盘中随分时图实时刷新。 */
export default function CandidateCustomStocks({ openStock }: Props) {
  const [items, setItems] = useState<CustomStock[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [options, setOptions] = useState<StockOption[]>([])
  const [searching, setSearching] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [searchError, setSearchError] = useState('')
  const [active, setActive] = useState(0)
  const [quotes, setQuotes] = useState<Record<string, QuoteRow>>({})
  const [sparks, setSparks] = useState<Record<string, SparkBar[]>>({})
  const [sparkTried, setSparkTried] = useState<Record<string, true>>({})
  const blurTimer = useRef<number | null>(null)
  const sparkLoading = useRef<Record<string, true>>({})

  useEffect(() => {
    let alive = true
    fetchAPI<{ items: CustomStock[] }>('/screener/desk/custom-stocks')
      .then(res => {
        if (alive) setItems(Array.isArray(res?.items) ? res.items : [])
      })
      .catch(err => {
        if (alive) setError(errorText(err))
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    const keyword = query.trim()
    setSearchError('')
    if (!keyword) {
      setOptions([])
      setSearching(false)
      return
    }
    let cancelled = false
    setSearching(true)
    const timer = window.setTimeout(() => {
      fetchAPI<{ items: StockOption[] }>(
        `/screener/stock-search?q=${encodeURIComponent(keyword)}&limit=8`,
      )
        .then(result => {
          if (cancelled) return
          setOptions(result.items || [])
          setActive(0)
          setSearchOpen(true)
        })
        .catch(() => {
          if (!cancelled) {
            setOptions([])
            setSearchError('股票搜索失败，请稍后重试')
          }
        })
        .finally(() => {
          if (!cancelled) setSearching(false)
        })
    }, 220)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [query])

  const symbols = useMemo(() => items.map(item => item.symbol), [items])
  const symbolsKey = symbols.join(',')

  useEffect(() => {
    if (!symbols.length) {
      setQuotes({})
      return
    }
    let alive = true
    const loadQuotes = async () => {
      try {
        const rows = await fetchAPI<QuoteRow[]>('/quotes/batch', {
          method: 'POST',
          body: JSON.stringify({ items: symbols.map(symbol => ({ symbol, market: 'CN' })) }),
        })
        if (!alive) return
        setQuotes(previous => {
          const next = { ...previous }
          for (const row of rows || []) {
            if (row?.symbol) next[row.symbol] = row
          }
          return next
        })
      } catch {
        // 成交额/现价缺失时仍展示分时图和 K 线
      }
    }
    void loadQuotes()
    const timer = window.setInterval(() => {
      if (!document.hidden && inPollingSession()) void loadQuotes()
    }, LIVE_REFRESH_MS)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
    // symbolsKey 表示列表的成员集合；数组本身每次渲染都会重新创建。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [symbolsKey])

  useEffect(() => {
    const need = symbols.filter(symbol => !sparkTried[symbol] && !sparkLoading.current[symbol])
    if (!need.length) return
    need.forEach(symbol => {
      sparkLoading.current[symbol] = true
    })
    fetchAPI<{ data: Record<string, SparkBar[]> }>(
      `/dataset/spark-ohlc?symbols=${need.join(',')}&days=20&fallback=false&include_live=true`,
    )
      .then(res => setSparks(previous => ({ ...previous, ...(res.data || {}) })))
      .catch(() => {})
      .finally(() => {
        need.forEach(symbol => {
          delete sparkLoading.current[symbol]
        })
        setSparkTried(previous => {
          const next = { ...previous }
          need.forEach(symbol => {
            next[symbol] = true
          })
          return next
        })
      })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [symbolsKey, sparkTried])

  async function persist(next: CustomStock[], busyKey: string) {
    setBusy(busyKey)
    setError('')
    try {
      const saved = await fetchAPI<{ items: CustomStock[] }>('/screener/desk/custom-stocks', {
        method: 'PUT',
        body: JSON.stringify({ items: next }),
      })
      setItems(Array.isArray(saved?.items) ? saved.items : next)
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(null)
    }
  }

  async function addStock(option: StockOption) {
    if (busy) return
    if (items.some(item => item.symbol === option.symbol)) {
      setSearchError('该股票已在自定义列表中')
      return
    }
    if (items.length >= 20) {
      setSearchError('自定义股票最多 20 只')
      return
    }
    setQuery('')
    setOptions([])
    setSearchOpen(false)
    await persist(
      [...items, { symbol: option.symbol, name: option.name || option.symbol }],
      `add:${option.symbol}`,
    )
  }

  async function removeStock(symbol: string) {
    if (busy) return
    await persist(items.filter(item => item.symbol !== symbol), `remove:${symbol}`)
  }

  function choose(option: StockOption | undefined) {
    if (option) void addStock(option)
  }

  const empty = !loading && items.length === 0

  return <details className="cd-comparison cd-custom-stocks" open>
    <summary className="cd-heading">
      <h3>自定义股票 <small>添加任意 A 股，点击分时图查看完整走势</small></h3>
      <small>{loading ? '读取中…' : `${items.length} 只`}</small>
    </summary>
    <div className="cd-custom-tools">
      <div className="cd-custom-search">
        <input
          className="cd-search"
          type="search"
          aria-label="添加自定义股票"
          placeholder="添加自定义股票：代码或名称"
          value={query}
          disabled={busy !== null}
          onChange={event => {
            setQuery(event.target.value)
            setSearchOpen(true)
          }}
          onFocus={() => {
            if (options.length) setSearchOpen(true)
          }}
          onBlur={() => {
            blurTimer.current = window.setTimeout(() => setSearchOpen(false), 140)
          }}
          onKeyDown={event => {
            if (event.key === 'ArrowDown') {
              event.preventDefault()
              setActive(index => Math.min(options.length - 1, index + 1))
            } else if (event.key === 'ArrowUp') {
              event.preventDefault()
              setActive(index => Math.max(0, index - 1))
            } else if (event.key === 'Enter') {
              event.preventDefault()
              choose(options[active] || options[0])
            } else if (event.key === 'Escape') {
              setSearchOpen(false)
            }
          }}
        />
        {searchOpen && query.trim() && (
          <div className="cd-custom-options" role="listbox" aria-label="自定义股票搜索结果">
            {searching ? (
              <div className="cd-custom-option-state">搜索中…</div>
            ) : searchError ? (
              <div className="cd-custom-option-state cd-custom-error">{searchError}</div>
            ) : options.length === 0 ? (
              <div className="cd-custom-option-state">没有匹配的股票</div>
            ) : options.map((option, index) => (
              <button
                key={option.symbol}
                type="button"
                role="option"
                aria-selected={index === active}
                className={index === active ? 'is-active' : ''}
                onMouseEnter={() => setActive(index)}
                onMouseDown={() => {
                  if (blurTimer.current) window.clearTimeout(blurTimer.current)
                }}
                onClick={() => choose(option)}
              >
                <span className="cd-custom-option-symbol">{option.symbol}</span>
                <span>{option.name}</span>
              </button>
            ))}
          </div>
        )}
      </div>
      <span className="cd-custom-hint">
        交易时段分时每 30 秒自动刷新；盘前显示上一交易日。点击分时图在个股概览查看完整分时。
      </span>
    </div>
    {error && <p className="cd-custom-error" role="alert">{error}</p>}
    {loading ? (
      <p className="cd-custom-empty">正在读取自定义股票…</p>
    ) : empty ? (
      <p className="cd-custom-empty">还没有自定义股票。输入代码或名称添加，盘中可像自选股一样查看实时分时与近 20 日 K 线。</p>
    ) : (
      <table className="cd-table cd-custom-table">
        <thead>
          <tr><th scope="col">股票</th><th scope="col">分时图</th><th scope="col">成交额</th><th scope="col">近20日K线</th></tr>
        </thead>
        <tbody>
          {items.map(item => {
            const quote = quotes[item.symbol]
            const pct = quote?.change_pct ?? null
            const removeBusy = busy === `remove:${item.symbol}`
            return <tr key={item.symbol}>
              <th scope="row">
                <span className="cd-compare-name">
                  <button
                    type="button"
                    className="cd-stock-link"
                    aria-label={`查看 ${item.name} 个股详情`}
                    onClick={() => openStock(item)}
                  >{item.name}</button>
                  {pct != null && <span className={`tabular-nums ${color(pct)}`}>{pctText(pct)}</span>}
                </span>
                <small>
                  {item.symbol}{quote?.current_price != null ? ` · 现价 ${Number(quote.current_price).toFixed(2)}` : ''}
                  {' '}
                  <button
                    type="button"
                    className="cd-custom-remove"
                    disabled={busy !== null}
                    aria-label={`移除自定义股票 ${item.name}`}
                    onClick={() => void removeStock(item.symbol)}
                  >{removeBusy ? '移除中…' : '移除'}</button>
                </small>
              </th>
              <td data-label="分时图">
                <IntradayMini
                  symbol={item.symbol}
                  pct={pct}
                  showPattern
                  onOpen={() => openStock(item, 'intraday')}
                />
              </td>
              <td data-label="成交额">{money(quote?.turnover)}</td>
              <td data-label="近20日K线">
                <div className="cd-kline"><CandleSpark bars={sparks[item.symbol]} pending={!sparkTried[item.symbol]} /></div>
              </td>
            </tr>
          })}
        </tbody>
      </table>
    )}
  </details>
}
