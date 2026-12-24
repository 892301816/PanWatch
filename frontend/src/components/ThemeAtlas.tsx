import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'
import {
  ArrowDown,
  ArrowUp,
  Clock,
  Flame,
  Minus,
  Radar,
  RefreshCw,
  Search,
  TrendingUp,
} from 'lucide-react'

type AtlasLeader = {
  thscode: string
  ticker: string
  name: string
  continue_day_cnt: number
  continue_day_text: string
  board_num: number | null
  limit_up_time: string | null
  seal_money: number | null
  price_change_ratio_pct: number | null
  limit_up_reason: string | null
  hot_rank?: number
  heat?: string | null
  rank_change?: number | null
  rank_trend?: string
}

type AtlasTheme = {
  code: string
  name: string
  max_board: number
  hot_leader: AtlasLeader | null
  streak_leaders: AtlasLeader[]
}

type AtlasStats = {
  themes?: number
  streak_themes?: number
  hot_themes?: number
}

type AtlasResponse = {
  trade_date: string
  generated_at?: string
  hot_period?: string
  stats?: AtlasStats
  items: AtlasTheme[]
  warning?: string
  stale?: boolean
}

type AtlasFilter = 'all' | 'streak' | 'hot' | 'both'

const FILTERS: Array<[AtlasFilter, string]> = [
  ['all', '全部'],
  ['streak', '连板龙头'],
  ['hot', '人气龙头'],
  ['both', '双龙头'],
]

const fmtPct = (value?: number | null) => {
  if (value == null || Number.isNaN(Number(value))) return '—'
  const n = Number(value)
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}

const fmtMoney = (value?: number | null) => {
  if (value == null || !Number.isFinite(Number(value))) return '—'
  const n = Number(value)
  if (Math.abs(n) >= 1e8) return `${(n / 1e8).toFixed(2)} 亿`
  if (Math.abs(n) >= 1e4) return `${(n / 1e4).toFixed(0)} 万`
  return `${n} 元`
}

const fmtHeat = (value?: string | null) => {
  if (value == null || value === '') return '—'
  const n = Number(value)
  if (!Number.isFinite(n)) return String(value)
  if (Math.abs(n) >= 1e8) return `${(n / 1e8).toFixed(2)} 亿`
  if (Math.abs(n) >= 1e4) return `${(n / 1e4).toFixed(1)} 万`
  return String(n)
}

const pctTone = (value?: number | null) => {
  if (value == null || Number.isNaN(Number(value))) return 'text-muted-foreground'
  const n = Number(value)
  return n > 0 ? 'text-stock-up' : n < 0 ? 'text-stock-down' : 'text-muted-foreground'
}

function RankChange({ leader }: { leader: AtlasLeader }) {
  const change = leader.rank_change
  const trend = leader.rank_trend || 'flat'
  const up = (change != null && change > 0) || (change == null && trend === 'up')
  const down = (change != null && change < 0) || (change == null && trend === 'down')
  const Icon = up ? ArrowUp : down ? ArrowDown : Minus
  const tone = up ? 'text-amber-300' : down ? 'text-sky-300' : 'text-muted-foreground'
  const text = change == null || change === 0 ? (up ? '上升' : down ? '下降' : '持平') : `${Math.abs(change)}`
  return (
    <span className={`inline-flex items-center gap-0.5 tabular-nums ${tone}`}>
      <Icon className="h-3 w-3" aria-hidden="true" />
      {text}
    </span>
  )
}

function LeaderCard({
  leader,
  tone,
  onOpen,
}: {
  leader: AtlasLeader
  tone: 'streak' | 'hot'
  onOpen: (leader: AtlasLeader) => void
}) {
  const reasons = (leader.limit_up_reason || '')
    .split('+')
    .map(part => part.trim())
    .filter(Boolean)
  return (
    <button
      type="button"
      onClick={() => onOpen(leader)}
      aria-label={`查看 ${leader.name} 个股详情`}
      className="group flex h-full min-w-0 flex-col rounded-xl border border-border/60 bg-background/40 p-3 text-left transition-colors hover:border-primary/40 hover:bg-muted/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
    >
      <span className="flex w-full items-start gap-2">
        <span className="min-w-0">
          <span className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
            <span className="truncate text-[14px] font-semibold text-foreground">{leader.name}</span>
            <span className="text-[10.5px] tabular-nums text-muted-foreground">{leader.ticker}</span>
          </span>
          <span className="mt-1.5 flex flex-wrap items-center gap-1">
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] font-medium leading-none ${
                leader.continue_day_cnt >= 2
                  ? 'bg-rose-500/15 text-rose-300'
                  : 'bg-sky-500/15 text-sky-300'
              }`}
            >
              {leader.continue_day_text || (leader.continue_day_cnt >= 2 ? `${leader.continue_day_cnt}连板` : '首板')}
            </span>
            {tone === 'hot' && leader.board_num != null && leader.board_num >= 2 && (
              <span className="rounded border border-border/60 px-1.5 py-0.5 text-[10px] leading-none text-muted-foreground">
                天梯 {leader.board_num} 板
              </span>
            )}
            {leader.hot_rank != null && (
              <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium leading-none text-amber-300">
                热榜 #{leader.hot_rank}
              </span>
            )}
          </span>
        </span>
        <span className={`ml-auto shrink-0 text-[15px] font-semibold tabular-nums ${pctTone(leader.price_change_ratio_pct)}`}>
          {fmtPct(leader.price_change_ratio_pct)}
        </span>
      </span>

      <span className="mt-3 grid w-full grid-cols-2 gap-x-3 gap-y-2 text-[11px]">
        <span className="min-w-0">
          <span className="block text-[10px] leading-none text-muted-foreground">首次涨停</span>
          <span className="mt-1 flex items-center gap-1 tabular-nums text-foreground">
            <Clock className="h-3 w-3 text-muted-foreground" aria-hidden="true" />
            {leader.limit_up_time || '—'}
          </span>
        </span>
        <span className="min-w-0">
          <span className="block text-[10px] leading-none text-muted-foreground">封单额</span>
          <span className="mt-1 block tabular-nums text-foreground">{fmtMoney(leader.seal_money)}</span>
        </span>
        {tone === 'hot' && (
          <>
            <span className="min-w-0">
              <span className="block text-[10px] leading-none text-muted-foreground">热榜热度</span>
              <span className="mt-1 block tabular-nums text-foreground">{fmtHeat(leader.heat)}</span>
            </span>
            <span className="min-w-0">
              <span className="block text-[10px] leading-none text-muted-foreground">排名变化</span>
              <span className="mt-1 block">
                <RankChange leader={leader} />
              </span>
            </span>
          </>
        )}
      </span>

      {reasons.length > 0 && (
        <span className="mt-3 flex w-full flex-wrap gap-1 border-t border-border/40 pt-2">
          {reasons.map(reason => (
            <span
              key={reason}
              className="max-w-full truncate rounded border border-border/50 bg-muted/30 px-1.5 py-0.5 text-[10px] leading-none text-muted-foreground"
              title={reason}
            >
              {reason}
            </span>
          ))}
        </span>
      )}
    </button>
  )
}

export default function ThemeAtlas() {
  const [data, setData] = useState<AtlasResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<AtlasFilter>('all')
  const [activeCode, setActiveCode] = useState('')
  const [stock, setStock] = useState<{ symbol: string; name: string } | null>(null)
  const dataRef = useRef<AtlasResponse | null>(null)

  const load = useCallback(async (mode: 'initial' | 'silent' | 'manual') => {
    if (mode === 'initial') setLoading(true)
    if (mode === 'manual') setRefreshing(true)
    try {
      const res = await fetchAPI<AtlasResponse>(
        `/screener/theme-atlas${mode === 'manual' ? '?refresh=true' : ''}`,
        { timeoutMs: 60000 },
      )
      dataRef.current = res
      setData(res)
      setError(res.warning || '')
    } catch (err) {
      const message = err instanceof Error ? err.message : '读取失败'
      if (!dataRef.current) setError(message)
      else setError(`刷新失败，继续展示上次数据：${message}`)
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [])

  useEffect(() => {
    void load('initial')
    const timer = window.setInterval(() => {
      if (!document.hidden) void load('silent')
    }, 180_000)
    const onVisible = () => {
      if (!document.hidden) void load('silent')
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [load])

  const items = data?.items || []
  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase()
    return items.filter(item => {
      if (keyword && !item.name.toLowerCase().includes(keyword) && !item.code.toLowerCase().includes(keyword)) {
        return false
      }
      if (filter === 'streak') return item.streak_leaders.length > 0
      if (filter === 'hot') return Boolean(item.hot_leader)
      if (filter === 'both') return item.streak_leaders.length > 0 && Boolean(item.hot_leader)
      return true
    })
  }, [items, query, filter])

  const selected = filtered.find(item => item.code === activeCode) || filtered[0] || null
  const openStock = (leader: AtlasLeader) => setStock({ symbol: leader.ticker, name: leader.name })
  const stats = data?.stats

  return (
    <section className="rounded-xl border border-border/60 bg-card/70" aria-label="题材版图">
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border/50 px-3 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary" aria-hidden="true">
            <Radar className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-[15px] font-semibold leading-none">题材版图</h2>
            <p className="mt-1.5 text-[10.5px] leading-none text-muted-foreground">
              左题材 · 右龙头 ｜ 官方 API：题材目录 · 涨停池 · 连板天梯 · 24h 热榜
            </p>
          </div>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2 text-[10.5px] text-muted-foreground">
          {stats && (
            <span className="hidden items-center gap-1.5 tabular-nums sm:inline-flex">
              <span>题材 <b className="font-medium text-foreground">{stats.themes ?? items.length}</b></span>
              <span>连板 <b className="font-medium text-foreground">{stats.streak_themes ?? 0}</b></span>
              <span>人气 <b className="font-medium text-foreground">{stats.hot_themes ?? 0}</b></span>
            </span>
          )}
          {data?.trade_date && (
            <span className="inline-flex items-center gap-1 rounded-md border border-border/60 px-1.5 py-1 tabular-nums">
              <Clock className="h-3 w-3" aria-hidden="true" />
              {data.trade_date}
            </span>
          )}
          {data?.generated_at && data.generated_at.length >= 19 && (
            <span className="hidden tabular-nums md:inline">更新 {data.generated_at.slice(11, 19)}</span>
          )}
          <button
            type="button"
            onClick={() => void load('manual')}
            disabled={refreshing || loading}
            className="inline-flex items-center gap-1 rounded-md border border-border/60 px-2 py-1 text-[11px] text-foreground transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${refreshing ? 'animate-spin' : ''}`} aria-hidden="true" />
            {refreshing ? '取数中…' : '刷新'}
          </button>
        </div>
      </header>

      {error && data && (
        <div role="alert" className="border-b border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-[11px] text-amber-300">
          {error}
        </div>
      )}

      {loading && !data && (
        <div className="flex flex-col items-center gap-2 px-4 py-20 text-center text-[12px] text-muted-foreground" role="status">
          <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" />
          正在通过同花顺官方 API 取数…
        </div>
      )}

      {!loading && !data && error && (
        <div className="flex flex-col items-center gap-3 px-4 py-16 text-center">
          <span className="text-[12px] text-amber-300">题材版图读取失败：{error}</span>
          <button
            type="button"
            onClick={() => void load('manual')}
            className="rounded-md bg-primary px-3 py-1.5 text-[11.5px] font-medium text-primary-foreground disabled:opacity-50"
            disabled={refreshing}
          >
            {refreshing ? '取数中…' : '重新取数'}
          </button>
        </div>
      )}

      {data && (
        <div className="grid lg:grid-cols-[288px_minmax(0,1fr)]">
          <aside className="flex min-w-0 flex-col border-b border-border/50 lg:border-b-0 lg:border-r" aria-label="题材列表">
            <div className="space-y-2 border-b border-border/40 p-3">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
                <input
                  value={query}
                  onChange={event => setQuery(event.target.value)}
                  placeholder="搜索题材"
                  aria-label="搜索题材"
                  className="h-8 w-full rounded-lg border border-border/60 bg-background/50 pl-7 pr-2 text-[12px] outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-primary/60"
                />
              </div>
              <div className="flex flex-wrap items-center gap-1" role="group" aria-label="筛选题材">
                {FILTERS.map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={filter === key}
                    onClick={() => setFilter(key)}
                    className={`rounded-md px-2 py-1 text-[10.5px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 ${
                      filter === key
                        ? 'bg-primary/15 font-medium text-primary'
                        : 'text-muted-foreground hover:bg-muted/30 hover:text-foreground'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="max-h-[300px] min-h-0 overflow-y-auto p-1.5 lg:max-h-[620px]" aria-label="题材">
              {filtered.length === 0 ? (
                <p className="px-2 py-8 text-center text-[11.5px] text-muted-foreground">没有符合条件的题材</p>
              ) : (
                <ul className="space-y-0.5">
                  {filtered.map(item => {
                    const active = selected?.code === item.code
                    return (
                      <li key={item.code}>
                        <button
                          type="button"
                          aria-pressed={active}
                          onClick={() => setActiveCode(item.code)}
                          className={`flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 ${
                            active
                              ? 'bg-primary/15 text-foreground ring-1 ring-inset ring-primary/30'
                              : 'text-muted-foreground hover:bg-muted/30 hover:text-foreground'
                          }`}
                        >
                          <span
                            className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                              item.max_board >= 2 ? 'bg-rose-400' : item.hot_leader ? 'bg-amber-400' : 'bg-muted-foreground/40'
                            }`}
                            aria-hidden="true"
                          />
                          <span className="min-w-0 flex-1 truncate text-[12.5px] font-medium">{item.name}</span>
                          <span className="flex shrink-0 items-center gap-1">
                            {item.max_board >= 2 && (
                              <span className="rounded bg-rose-500/15 px-1 py-0.5 text-[9.5px] font-medium leading-none text-rose-300">
                                {item.max_board}板
                              </span>
                            )}
                            {item.hot_leader?.hot_rank != null && (
                              <span className="rounded bg-amber-500/15 px-1 py-0.5 text-[9.5px] font-medium leading-none text-amber-300">
                                热#{item.hot_leader.hot_rank}
                              </span>
                            )}
                          </span>
                        </button>
                      </li>
                    )
                  })}
                </ul>
              )}
            </div>
            <div className="border-t border-border/40 px-3 py-2 text-[10px] text-muted-foreground">
              共 {filtered.length} 个题材{filtered.length !== items.length ? ` / ${items.length}` : ''} · 每 3 分钟自动刷新
            </div>
          </aside>

          <div className="min-w-0 p-3 sm:p-4">
            {selected ? (
              <>
                <div className="flex flex-wrap items-start gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-[18px] font-semibold leading-none text-foreground">{selected.name}</h3>
                      <span className="rounded border border-border/60 px-1.5 py-0.5 text-[10px] tabular-nums text-muted-foreground">
                        {selected.code}
                      </span>
                      {selected.max_board >= 2 && (
                        <span className="rounded bg-rose-500/15 px-1.5 py-0.5 text-[10.5px] font-medium text-rose-300">
                          天梯最高 {selected.max_board} 板
                        </span>
                      )}
                    </div>
                    <p className="mt-2 text-[11px] text-muted-foreground">只展示官方接口数据筛出的龙头，不计算评分。</p>
                  </div>
                </div>

                <div className="mt-4 space-y-5">
                  {selected.streak_leaders.length > 0 && (
                    <section aria-label={`${selected.name} 连板龙头`}>
                      <header className="flex flex-wrap items-center gap-2">
                        <span className="flex h-6 w-6 items-center justify-center rounded-md bg-rose-500/15 text-rose-300" aria-hidden="true">
                          <TrendingUp className="h-3.5 w-3.5" />
                        </span>
                        <h4 className="text-[12.5px] font-semibold text-foreground">连板龙头</h4>
                        <span className="text-[10.5px] text-muted-foreground">
                          连板天梯 · 最高 {selected.max_board} 板
                          {selected.streak_leaders.length > 1 ? ` · 并列 ${selected.streak_leaders.length} 只` : ''}
                        </span>
                      </header>
                      <div className="mt-2 grid gap-2 sm:grid-cols-2 2xl:grid-cols-3">
                        {selected.streak_leaders.map(leader => (
                          <LeaderCard key={`streak-${leader.thscode}`} leader={leader} tone="streak" onOpen={openStock} />
                        ))}
                      </div>
                    </section>
                  )}

                  {selected.hot_leader && (
                    <section aria-label={`${selected.name} 人气龙头`}>
                      <header className="flex flex-wrap items-center gap-2">
                        <span className="flex h-6 w-6 items-center justify-center rounded-md bg-amber-500/15 text-amber-300" aria-hidden="true">
                          <Flame className="h-3.5 w-3.5" />
                        </span>
                        <h4 className="text-[12.5px] font-semibold text-foreground">人气龙头</h4>
                        <span className="text-[10.5px] text-muted-foreground">24h 热榜中该题材今日涨停股里排名最高的一只</span>
                      </header>
                      <div className="mt-2 grid gap-2 sm:grid-cols-2 2xl:grid-cols-3">
                        <LeaderCard leader={selected.hot_leader} tone="hot" onOpen={openStock} />
                      </div>
                    </section>
                  )}
                </div>

                <p className="mt-5 border-t border-border/40 pt-3 text-[10.5px] leading-5 text-muted-foreground">
                  口径：<b className="font-medium text-foreground/80">连板龙头</b>＝当日连板天梯中该题材最高板位的涨停股（并列全部展示）；
                  <b className="font-medium text-foreground/80">人气龙头</b>＝该题材今日涨停股中 24h 热榜排名最高的一只。
                  已剔除 ST／未开板新股及融资融券、陆股通、指数成份等交易属性概念。盘后展示最近交易日数据，不计算评分。
                  无龙头的题材不展示。
                </p>
              </>
            ) : (
              <div className="flex min-h-[260px] items-center justify-center text-[12px] text-muted-foreground">
                {query.trim() || filter !== 'all' ? '没有符合条件的题材' : '暂无题材龙头数据'}
              </div>
            )}
          </div>
        </div>
      )}

      <StockInsightModal
        open={Boolean(stock)}
        onOpenChange={(open: boolean) => {
          if (!open) setStock(null)
        }}
        symbol={stock?.symbol || ''}
        market="CN"
        stockName={stock?.name || ''}
        hasPosition={false}
      />
    </section>
  )
}
