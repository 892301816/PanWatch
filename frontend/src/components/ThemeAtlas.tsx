import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'
import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  Clock,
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
  is_limit_up?: boolean
  change_5d_pct?: number | null
  hot_theme_rank?: number
  rising_rank?: number
}

type ThemeKind = 'concept' | 'industry'

type AtlasThemeTag = {
  code: string
  name: string
  kind?: ThemeKind
  most_relevant: boolean
  reason_hit?: string | null
}

type AtlasTheme = {
  code: string
  name: string
  kind?: ThemeKind
  max_board: number
  hot_leader: AtlasLeader | null
  hot_leaders?: AtlasLeader[]
  rising_leaders?: AtlasLeader[]
  streak_leaders: AtlasLeader[]
}

type AtlasStats = {
  themes?: number
  streak_themes?: number
  rising_themes?: number
  hot_themes?: number
  catalog_concepts?: number
  catalog_industries?: number
  industry_themes?: number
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

type AtlasFilter = 'all' | 'limitup' | 'streak' | 'rising' | 'hot' | 'multi'

type LeaderRole = 'streak' | 'rising' | 'hot'

type ThemeRoleRanks = Partial<Record<LeaderRole, number>>

type BoardLeader = AtlasLeader & {
  roles: LeaderRole[]
  themeRoles: Record<string, ThemeRoleRanks>
  themes: AtlasThemeTag[]
}

const COLLAPSED_THEME_LIMIT = 6

const FILTERS: Array<[AtlasFilter, string]> = [
  ['all', '全部'],
  ['limitup', '涨停'],
  ['streak', '连板龙头'],
  ['rising', '领涨龙头'],
  ['hot', '人气龙头'],
  ['multi', '多龙头'],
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

const isLimitUpLeader = (
  leader: Pick<AtlasLeader, 'is_limit_up' | 'limit_up_time' | 'continue_day_cnt'>,
) =>
  leader.is_limit_up ?? Boolean(leader.limit_up_time || (leader.continue_day_cnt ?? 0) >= 1)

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

function buildLeaderBoard(
  items: AtlasTheme[],
  stockThemes: Record<string, AtlasThemeTag[]>,
): BoardLeader[] {
  const byCode = new Map<string, Omit<BoardLeader, 'themes'>>()
  const add = (leader: AtlasLeader, role: LeaderRole, themeCode: string, rank?: number) => {
    const existing = byCode.get(leader.thscode)
    if (existing) {
      const mergedThemeRoles = {
        ...existing.themeRoles,
        [themeCode]: {
          ...(existing.themeRoles[themeCode] || {}),
          [role]: rank ?? existing.themeRoles[themeCode]?.[role],
        },
      }
      const mergedLeader: Omit<BoardLeader, 'themes'> = {
        ...existing,
        roles: existing.roles.includes(role) ? existing.roles : [...existing.roles, role],
        themeRoles: mergedThemeRoles,
      }
      for (const [key, value] of Object.entries(leader) as Array<[keyof AtlasLeader, unknown]>) {
        if (value !== undefined && value !== null) {
          ;(mergedLeader as Record<string, unknown>)[key] = value
        }
      }
      // 同一只股票在不同题材里的涨停板/热榜数据取更强的一份
      if ((existing.board_num ?? 0) > (mergedLeader.board_num ?? 0)) {
        mergedLeader.board_num = existing.board_num
        mergedLeader.continue_day_cnt = existing.continue_day_cnt
        mergedLeader.continue_day_text = existing.continue_day_text
        mergedLeader.limit_up_time = existing.limit_up_time
        mergedLeader.seal_money = existing.seal_money
        mergedLeader.limit_up_reason = existing.limit_up_reason
        mergedLeader.is_limit_up = existing.is_limit_up
      }
      if (
        existing.hot_rank != null &&
        (mergedLeader.hot_rank == null || existing.hot_rank < mergedLeader.hot_rank)
      ) {
        mergedLeader.hot_rank = existing.hot_rank
        mergedLeader.heat = existing.heat
        mergedLeader.rank_change = existing.rank_change
        mergedLeader.rank_trend = existing.rank_trend
      }
      byCode.set(leader.thscode, {
        ...mergedLeader,
      })
      return
    }
    byCode.set(leader.thscode, {
      ...leader,
      roles: [role],
      themeRoles: { [themeCode]: { [role]: rank } },
    })
  }
  for (const item of items) {
    for (const leader of item.streak_leaders || []) add(leader, 'streak', item.code)
    for (const [index, leader] of (item.rising_leaders || []).entries()) {
      add(leader, 'rising', item.code, leader.rising_rank ?? index + 1)
    }
    const hotLeaders = item.hot_leaders?.length
      ? item.hot_leaders
      : item.hot_leader
        ? [item.hot_leader]
        : []
    for (const [index, leader] of hotLeaders.entries()) {
      add(leader, 'hot', item.code, leader.hot_theme_rank ?? index + 1)
    }
  }
  return Array.from(byCode.values())
    .map(leader => ({ ...leader, themes: stockThemes[leader.thscode] || [] }))
    .sort((a, b) => {
      const limitUpDiff = Number(isLimitUpLeader(b)) - Number(isLimitUpLeader(a))
      if (limitUpDiff !== 0) return limitUpDiff
      const boardDiff = (b.board_num ?? 0) - (a.board_num ?? 0)
      if (boardDiff !== 0) return boardDiff
      const hotDiff =
        (a.hot_rank ?? Number.MAX_SAFE_INTEGER) - (b.hot_rank ?? Number.MAX_SAFE_INTEGER)
      if (hotDiff !== 0) return hotDiff
      const risingDiff =
        (b.change_5d_pct ?? -Number.MAX_SAFE_INTEGER) -
        (a.change_5d_pct ?? -Number.MAX_SAFE_INTEGER)
      if (risingDiff !== 0) return risingDiff
      const dayDiff = (b.continue_day_cnt ?? 0) - (a.continue_day_cnt ?? 0)
      if (dayDiff !== 0) return dayDiff
      return a.name.localeCompare(b.name, 'zh-CN')
    })
}

function bestRoleRank(
  leader: BoardLeader,
  role: LeaderRole,
  activeThemeCode?: string,
): number | undefined {
  if (activeThemeCode) {
    const rank = leader.themeRoles[activeThemeCode]?.[role]
    if (rank != null) return rank
  }
  let best: number | undefined
  for (const ranks of Object.values(leader.themeRoles)) {
    const rank = ranks[role]
    if (rank != null && (best == null || rank < best)) best = rank
  }
  return best
}

function LeaderRow({
  leader,
  activeThemeCode,
  onOpen,
}: {
  leader: BoardLeader
  activeThemeCode?: string
  onOpen: (leader: AtlasLeader) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const hasStreak = leader.roles.includes('streak')
  const hasRising = leader.roles.includes('rising')
  const hasHot = leader.roles.includes('hot')
  const risingRank = hasRising ? bestRoleRank(leader, 'rising', activeThemeCode) : undefined
  const hotThemeRank = hasHot ? bestRoleRank(leader, 'hot', activeThemeCode) : undefined
  const isLimitUp = isLimitUpLeader(leader)
  const primaryTheme = leader.themes.find(theme => theme.most_relevant)
  const orderedThemes =
    activeThemeCode && leader.themes.some(theme => theme.code === activeThemeCode)
      ? [...leader.themes].sort(
          (a, b) => Number(b.code === activeThemeCode) - Number(a.code === activeThemeCode),
        )
      : leader.themes
  const hasMoreThemes = orderedThemes.length > COLLAPSED_THEME_LIMIT
  const visibleThemes = expanded || !hasMoreThemes ? orderedThemes : orderedThemes.slice(0, COLLAPSED_THEME_LIMIT)
  const singleLineThemes = !expanded && hasMoreThemes
  const detailTitle = [
    leader.limit_up_reason ? `涨停原因：${leader.limit_up_reason}` : '',
    leader.change_5d_pct != null ? `5日涨幅 ${fmtPct(leader.change_5d_pct)}` : '',
    isLimitUp
      ? `首次涨停 ${leader.limit_up_time || '—'} · 封单 ${fmtMoney(leader.seal_money)}`
      : `当日 ${fmtPct(leader.price_change_ratio_pct)} · 未涨停`,
    hasHot ? `热榜 #${leader.hot_rank ?? '—'} · 热度 ${fmtHeat(leader.heat)}` : '',
  ]
    .filter(Boolean)
    .join('\n')
  return (
    <li className="grid gap-1.5 px-3 py-1.5 lg:grid-cols-[minmax(0,1.15fr)_minmax(300px,0.85fr)] lg:items-center lg:gap-4">
      {/* 左：所属全部题材；默认折叠 +N，可展开 */}
      <div className="flex min-w-0 items-center gap-1.5">
        <div
          className={`flex min-w-0 flex-1 flex-wrap items-center gap-1 ${
            singleLineThemes ? 'flex-nowrap overflow-hidden' : ''
          }`}
          aria-label={`${leader.name} 所属题材`}
        >
          {visibleThemes.map(theme => {
            const isMost = theme.most_relevant
            const isFilterMatch = theme.code === activeThemeCode
            const hint = isMost
              ? theme.reason_hit
                ? `最相关：与涨停原因匹配「${theme.reason_hit}」`
                : '最相关：该股仅属于这一个题材'
              : isFilterMatch
                ? '筛选中的题材'
                : theme.name
            return (
              <span
                key={theme.code}
                title={hint}
                className={`inline-flex max-w-full shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] leading-none ${
                  isMost
                    ? 'border-amber-500/50 bg-amber-500/15 font-medium text-amber-200'
                    : isFilterMatch
                      ? 'border-primary/50 bg-primary/10 font-medium text-primary'
                      : 'border-border/50 bg-background/40 text-muted-foreground'
                } ${isFilterMatch ? 'ring-1 ring-inset ring-primary/40' : ''}`}
              >
                {theme.kind === 'industry' && (
                  <span className="shrink-0 rounded-sm bg-sky-500/15 px-1 text-[8.5px] leading-[13px] text-sky-300">
                    行业
                  </span>
                )}
                <span className="truncate">{theme.name}</span>
                {isMost && (
                  <span className="shrink-0 rounded-sm bg-amber-400/20 px-1 text-[9px] font-medium leading-[13px] text-amber-200">
                    最相关
                  </span>
                )}
              </span>
            )
          })}
          {leader.themes.length > 0 && !primaryTheme && (
            <span className="shrink-0 text-[10px] leading-none text-amber-300/80">涨停原因未直接提及所属题材</span>
          )}
          {leader.themes.length === 0 && (
            <span className="text-[11px] text-muted-foreground">暂无所属题材</span>
          )}
        </div>
        {hasMoreThemes && (
          <button
            type="button"
            onClick={() => setExpanded(value => !value)}
            aria-expanded={expanded}
            aria-label={`${expanded ? '收起' : '展开'}${leader.name}全部题材`}
            className="shrink-0 rounded border border-border/60 bg-background/40 px-1.5 py-0.5 text-[10px] leading-none text-muted-foreground transition-colors hover:border-primary/40 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
          >
            {expanded ? '收起' : `+${orderedThemes.length - COLLAPSED_THEME_LIMIT}`}
          </button>
        )}
      </div>

      {/* 右：紧凑龙头卡片，点击查看详情；完整涨停原因放在悬停提示与详情中 */}
      <button
        type="button"
        onClick={() => onOpen(leader)}
        aria-label={`查看 ${leader.name} 个股详情`}
        title={detailTitle}
        className="group flex min-w-0 flex-col rounded-lg border border-border/60 bg-background/40 px-2.5 py-2 text-left transition-colors hover:border-primary/40 hover:bg-muted/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
      >
        <span className="flex w-full items-center gap-1.5 overflow-hidden">
          <span className="min-w-0 truncate text-[13px] font-semibold leading-none text-foreground">{leader.name}</span>
          <span className="shrink-0 text-[10px] leading-none tabular-nums text-muted-foreground">{leader.ticker}</span>
          {hasStreak && (
            <span className="shrink-0 rounded bg-rose-500/20 px-1.5 py-0.5 text-[9.5px] font-semibold leading-none text-rose-200">
              连板龙头
            </span>
          )}
          {hasRising && (
            <span className="shrink-0 rounded bg-orange-500/20 px-1.5 py-0.5 text-[9.5px] font-semibold leading-none text-orange-200">
              领涨龙头{risingRank ?? ''}
            </span>
          )}
          {hasHot && (
            <span className="shrink-0 rounded bg-amber-500/20 px-1.5 py-0.5 text-[9.5px] font-semibold leading-none text-amber-200">
              人气龙头{hotThemeRank ?? ''}
            </span>
          )}
          <span className={`ml-auto shrink-0 text-[13px] font-semibold leading-none tabular-nums ${pctTone(leader.price_change_ratio_pct)}`}>
            {fmtPct(leader.price_change_ratio_pct)}
          </span>
        </span>
        <span className="mt-1.5 flex w-full items-center gap-1.5 overflow-hidden whitespace-nowrap text-[10px] leading-none text-muted-foreground">
          {isLimitUp ? (
            <>
              <span
                className={`shrink-0 font-medium ${
                  leader.continue_day_cnt >= 2 ? 'text-rose-200' : 'text-sky-300'
                }`}
              >
                {leader.continue_day_text ||
                  (leader.continue_day_cnt >= 2 ? `${leader.continue_day_cnt}连板` : '首板')}
              </span>
              <span className="shrink-0">首封 {leader.limit_up_time || '—'}</span>
              <span className="shrink-0">封单 {fmtMoney(leader.seal_money)}</span>
            </>
          ) : (
            <span className="shrink-0 font-medium text-sky-300">未涨停</span>
          )}
          {leader.change_5d_pct != null && (
            <span className={`shrink-0 font-medium ${pctTone(leader.change_5d_pct)}`}>
              5日 {fmtPct(leader.change_5d_pct)}
            </span>
          )}
          {hasHot && leader.hot_rank != null && (
            <span className="shrink-0 font-medium text-amber-300">热榜 #{leader.hot_rank}</span>
          )}
          {hasHot && <span className="shrink-0">热度 {fmtHeat(leader.heat)}</span>}
          {hasHot && (
            <span className="flex shrink-0 items-center gap-0.5">
              排名 <RankChange leader={leader} />
            </span>
          )}
        </span>
      </button>
    </li>
  )
}

export default function ThemeAtlas() {
  const [data, setData] = useState<AtlasResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [themeFilter, setThemeFilter] = useState('')
  const [filter, setFilter] = useState<AtlasFilter>('all')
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

  const leaders = useMemo(
    () => buildLeaderBoard(data?.items || [], data?.stock_themes || {}),
    [data],
  )

  const themeOptions = useMemo(() => {
    const counts = new Map<string, { code: string; name: string; kind?: ThemeKind; count: number }>()
    for (const leader of leaders) {
      for (const theme of leader.themes) {
        const existing = counts.get(theme.code)
        if (existing) existing.count += 1
        else {
          counts.set(theme.code, {
            code: theme.code,
            name: theme.name,
            kind: theme.kind,
            count: 1,
          })
        }
      }
    }
    return Array.from(counts.values()).sort(
      (a, b) => b.count - a.count || a.name.localeCompare(b.name, 'zh-CN'),
    )
  }, [leaders])

  useEffect(() => {
    if (themeFilter && !themeOptions.some(option => option.code === themeFilter)) {
      setThemeFilter('')
    }
  }, [themeFilter, themeOptions])

  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase()
    return leaders.filter(leader => {
      if (filter === 'limitup' && !isLimitUpLeader(leader)) return false
      if (filter === 'streak' && !leader.roles.includes('streak')) return false
      if (filter === 'rising' && !leader.roles.includes('rising')) return false
      if (filter === 'hot' && !leader.roles.includes('hot')) return false
      if (filter === 'multi' && leader.roles.length < 2) return false
      if (themeFilter && !leader.themes.some(theme => theme.code === themeFilter)) return false
      if (!keyword) return true
      return (
        leader.name.toLowerCase().includes(keyword) ||
        leader.ticker.toLowerCase().includes(keyword) ||
        leader.thscode.toLowerCase().includes(keyword) ||
        leader.themes.some(
          theme => theme.name.toLowerCase().includes(keyword) || theme.code.toLowerCase().includes(keyword),
        )
      )
    })
  }, [leaders, query, filter, themeFilter])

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
              左题材 · 右龙头 ｜ 概念＋行业 ｜ 连板 · 5日领涨 · 热榜人气 ｜ 官方 API
            </p>
          </div>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2 text-[10.5px] text-muted-foreground">
          {stats && (
            <span className="hidden items-center gap-1.5 tabular-nums sm:inline-flex">
              <span>龙头 <b className="font-medium text-foreground">{leaders.length}</b> 只</span>
              <span>题材 <b className="font-medium text-foreground">{stats.themes ?? 0}</b></span>
              <span>连板 <b className="font-medium text-foreground">{stats.streak_themes ?? 0}</b></span>
              <span>领涨 <b className="font-medium text-foreground">{stats.rising_themes ?? 0}</b></span>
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
        <>
          <div className="flex flex-wrap items-center gap-2 border-b border-border/40 px-3 py-2.5">
            <div className="relative min-w-[160px] flex-1 sm:max-w-xs">
              <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
              <input
                value={query}
                onChange={event => setQuery(event.target.value)}
                placeholder="搜索龙头 / 题材 / 代码"
                aria-label="搜索龙头或题材"
                className="h-8 w-full rounded-lg border border-border/60 bg-background/50 pl-7 pr-2 text-[12px] outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-primary/60"
              />
            </div>
            <div className="relative w-full sm:w-44">
              <select
                value={themeFilter}
                onChange={event => setThemeFilter(event.target.value)}
                aria-label="按题材筛选"
                title="按所属题材筛选龙头"
                className="h-8 w-full appearance-none rounded-lg border border-border/60 bg-background/50 pl-2 pr-7 text-[12px] text-foreground outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
              >
                <option value="">全部题材</option>
                {themeOptions.map(option => (
                  <option key={option.code} value={option.code}>
                    {option.name}
                    {option.kind === 'industry' ? ' · 行业' : ''}（{option.count}）
                  </option>
                ))}
              </select>
              <ChevronDown
                className="pointer-events-none absolute right-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
            </div>
            <div className="flex flex-wrap items-center gap-1" role="group" aria-label="筛选龙头">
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
            <span className="ml-auto text-[10px] tabular-nums text-muted-foreground">
              共 {filtered.length} 只龙头{filtered.length !== leaders.length ? ` / ${leaders.length}` : ''}
            </span>
          </div>

          <div className="hidden border-b border-border/40 px-3 py-1.5 text-[10px] text-muted-foreground lg:grid lg:grid-cols-[minmax(0,1.15fr)_minmax(300px,0.85fr)] lg:gap-4">
            <span>题材（该龙头所属全部题材，标注最相关）</span>
            <span>龙头</span>
          </div>

          {filtered.length === 0 ? (
            <p className="px-3 py-16 text-center text-[12px] text-muted-foreground">
              {leaders.length === 0 ? '暂无题材龙头数据' : '没有符合条件的龙头'}
            </p>
          ) : (
            <ul className="divide-y divide-border/40">
              {filtered.map(leader => (
                <LeaderRow
                  key={leader.thscode}
                  leader={leader}
                  activeThemeCode={themeFilter || undefined}
                  onOpen={openStock}
                />
              ))}
            </ul>
          )}

          <p className="border-t border-border/40 px-3 py-3 text-[10.5px] leading-5 text-muted-foreground">
            按龙头归并：左侧列出该股所属全部概念/行业题材，右侧展示龙头信息。{' '}
            <b className="font-medium text-foreground/80">最相关</b>＝与官方涨停原因文本直接匹配的所属题材（匹配更长、原因中更靠前者优先，支持常见同义说法）；
            原因未命中且属于多题材时不强行标注，仅单一所属题材时自动标注。
            <b className="font-medium text-foreground/80">连板龙头</b>＝当日连板天梯中该题材最高板位的涨停股；
            <b className="font-medium text-foreground/80">领涨龙头</b>＝该题材成分股中近 5 个交易日涨幅前 3（非交易所官方标签，按公开行情计算）；
            <b className="font-medium text-foreground/80">人气龙头</b>＝该题材成分股中同花顺 24h 热榜排名前 3（不再限定今日涨停）。
            领涨/人气排名为公开数据计算口径，不等同同花顺 App 原始标签；已剔除 ST／未开板新股及融资融券、陆股通、指数成份等交易属性概念。
            盘后展示最近交易日数据，不计算评分。
          </p>
        </>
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
