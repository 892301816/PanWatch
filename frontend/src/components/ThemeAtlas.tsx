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

type LeaderRole = 'streak' | 'hot'

type DisplayLeader = AtlasLeader & {
  roles: LeaderRole[]
}

type AtlasThemeTag = {
  code: string
  name: string
  most_relevant: boolean
  reason_hit?: string | null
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
  stock_themes?: Record<string, AtlasThemeTag[]>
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

function mergeLeaders(theme: AtlasTheme): DisplayLeader[] {
  const byCode = new Map<string, DisplayLeader>()
  const order: string[] = []
  const add = (leader: AtlasLeader, role: LeaderRole) => {
    const existing = byCode.get(leader.thscode)
    if (existing) {
      byCode.set(leader.thscode, {
        ...existing,
        ...leader,
        roles: existing.roles.includes(role) ? existing.roles : [...existing.roles, role],
      })
      return
    }
    byCode.set(leader.thscode, { ...leader, roles: [role] })
    order.push(leader.thscode)
  }
  theme.streak_leaders.forEach(leader => add(leader, 'streak'))
  if (theme.hot_leader) add(theme.hot_leader, 'hot')
  return order.map(code => byCode.get(code)!).filter((leader): leader is DisplayLeader => Boolean(leader))
}

function LeaderCard({
  leader,
  currentThemeCode,
  stockThemes,
  onOpen,
}: {
  leader: DisplayLeader
  currentThemeCode: string
  stockThemes: AtlasThemeTag[]
  onOpen: (leader: AtlasLeader) => void
}) {
  const reasons = (leader.limit_up_reason || '')
    .split('+')
    .map(part => part.trim())
    .filter(Boolean)
  const hasHot = leader.roles.includes('hot')
  const themes = [...stockThemes].sort((a, b) => {
    const aCurrent = a.code === currentThemeCode
    const bCurrent = b.code === currentThemeCode
    if (aCurrent !== bCurrent) return aCurrent ? -1 : 1
    if (a.most_relevant !== b.most_relevant) return a.most_relevant ? -1 : 1
    return a.name.localeCompare(b.name, 'zh-CN')
  })
  const primaryTheme = themes.find(theme => theme.most_relevant)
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
            {leader.roles.includes('streak') && (
              <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold leading-none text-rose-200">
                连板龙头
              </span>
            )}
            {hasHot && (
              <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold leading-none text-amber-200">
                人气龙头
              </span>
            )}
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] leading-none ${
                leader.continue_day_cnt >= 2
                  ? 'border border-rose-500/30 bg-rose-500/10 text-rose-200'
                  : 'bg-sky-500/15 text-sky-300'
              }`}
            >
              {leader.continue_day_text || (leader.continue_day_cnt >= 2 ? `${leader.continue_day_cnt}连板` : '首板')}
            </span>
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
        {hasHot && (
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

      {themes.length > 0 && (
        <span className="mt-3 flex w-full flex-col gap-1.5 border-t border-border/40 pt-2">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] leading-none text-muted-foreground">
            <span>所属题材 <span className="tabular-nums text-foreground/70">{themes.length}</span></span>
            {primaryTheme ? (
              <span className="ml-auto">
                最相关：<b className="font-medium text-amber-300">{primaryTheme.name}</b>
              </span>
            ) : (
              <span className="ml-auto">涨停原因未直接提及所属题材</span>
            )}
          </span>
          <span className="flex flex-wrap gap-1" aria-label={`${leader.name} 所属题材`}>
            {themes.map(theme => {
              const isMost = theme.most_relevant
              const isCurrent = theme.code === currentThemeCode
              const tone = isMost
                ? 'border-amber-500/50 bg-amber-500/15 text-amber-200'
                : isCurrent
                  ? 'border-primary/50 bg-primary/10 text-primary'
                  : 'border-border/50 bg-background/40 text-muted-foreground'
              const hint = isMost
                ? theme.reason_hit
                  ? `最相关：与涨停原因匹配「${theme.reason_hit}」`
                  : '最相关：该股仅属于这一个题材'
                : isCurrent
                  ? '当前题材'
                  : theme.name
              return (
                <span
                  key={theme.code}
                  title={hint}
                  className={`inline-flex max-w-full items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] leading-none ${tone} ${
                    isCurrent ? 'font-medium' : ''
                  }`}
                >
                  <span className="truncate">{theme.name}</span>
                  {isMost && (
                    <span className="shrink-0 rounded-sm bg-amber-400/20 px-1 text-[9px] font-medium leading-[13px] text-amber-200">
                      最相关
                    </span>
                  )}
                </span>
              )
            })}
          </span>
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
  const selectedLeaders = useMemo(() => (selected ? mergeLeaders(selected) : []), [selected])
  const stockThemes = data?.stock_themes || {}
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
                    <p className="mt-2 text-[11px] text-muted-foreground">
                      只展示官方接口数据筛出的龙头；卡片列出该股所属全部题材，并标注最相关。
                    </p>
                  </div>
                </div>

                <section className="mt-4" aria-label={`${selected.name} 龙头`}>
                  <header className="flex flex-wrap items-center gap-2">
                    <span className="flex h-6 w-6 items-center justify-center rounded-md bg-primary/10 text-primary" aria-hidden="true">
                      <Flame className="h-3.5 w-3.5" />
                    </span>
                    <h4 className="text-[12.5px] font-semibold text-foreground">龙头</h4>
                    <span className="text-[10.5px] text-muted-foreground">
                      {selectedLeaders.length} 只 ·{' '}
                      {selected.max_board >= 2 ? `连板天梯最高 ${selected.max_board} 板` : '今日涨停股'}
                      {' '}· 同一只股票的多个角色合并展示
                    </span>
                  </header>
                  <div className="mt-2 grid gap-2 sm:grid-cols-2 2xl:grid-cols-3">
                    {selectedLeaders.map(leader => (
                      <LeaderCard
                        key={leader.thscode}
                        leader={leader}
                        currentThemeCode={selected.code}
                        stockThemes={stockThemes[leader.thscode] || []}
                        onOpen={openStock}
                      />
                    ))}
                  </div>
                </section>

                <p className="mt-5 border-t border-border/40 pt-3 text-[10.5px] leading-5 text-muted-foreground">
                  口径：<b className="font-medium text-foreground/80">连板龙头</b>＝当日连板天梯中该题材最高板位的涨停股（并列全部展示）；
                  <b className="font-medium text-foreground/80">人气龙头</b>＝该题材今日涨停股中 24h 热榜排名最高的一只。
                  同一龙头所属的全部题材集中列在卡片内，其中与官方涨停原因文本直接匹配（匹配更长、更靠前者优先，支持常见同义说法）的标为「最相关」；原因未命中时，仅单一所属题材自动标注，多题材不强行标注。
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
