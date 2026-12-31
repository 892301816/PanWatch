import { fetchAPI } from './client'

export interface AlertHitToday {
  rule_id: number
  rule_name: string
  symbol: string
  name: string
  market: string
  trigger_time: string
  snapshot: Record<string, unknown>
}

export interface PortfolioTodo {
  type: string // no_alert | alert_expiring
  symbol?: string
  market?: string
  message: string
}

export interface HomePulseMover {
  symbol: string
  name: string
  change_pct: number | null
  tag: string
  board: string
  industry: string
  first_seal_time?: string
  break_count?: number
  limit_up_days?: number
}

export interface HomePulseMovers {
  available: boolean
  trade_date: string
  source: string
  updated_at: string
  counts: { limit_up: number; limit_down: number; broken: number }
  limit_up: HomePulseMover[]
  limit_down: HomePulseMover[]
  broken: HomePulseMover[]
  warnings?: string[]
  partial?: boolean
}

export interface HomePulseFlowPoint {
  time: string
  sh: number | null
  sz: number | null
  total: number | null
}

export interface HomePulseMainFlow {
  available: boolean
  trade_date: string | null
  updated_at: string
  main_net_inflow?: number | null
  sh_main_net_inflow?: number | null
  sz_main_net_inflow?: number | null
  is_today?: boolean
  series: HomePulseFlowPoint[]
  warnings?: string[]
  stale?: boolean
}

export interface HomePulseEtfPoint {
  date: string
  net_inflow_yi: number
}

export interface HomePulseEtfFlow {
  available: boolean
  status?: string
  latest_date?: string | null
  latest_net_inflow_yi?: number | null
  previous_date?: string | null
  previous_net_inflow_yi?: number | null
  change_vs_previous_yi?: number | null
  sum_60d_yi?: number | null
  series: HomePulseEtfPoint[]
  etf_count?: number
  codes_used?: number
  source?: string
  note?: string
  warnings?: string[]
  computed_at?: string
  stale?: boolean
  error?: string
}

export interface HomeMarketPulseResponse {
  as_of: string
  movers: HomePulseMovers
  main_flow: HomePulseMainFlow
  etf_flow: HomePulseEtfFlow
}

export const homeApi = {
  /** 今日(本地时区)全部提醒命中,跨规则聚合。 */
  alertHitsToday: () => fetchAPI<AlertHitToday[]>('/price-alerts/hits/today'),

  /** 首页空态待办:持仓未设提醒 / 提醒即将到期。 */
  todos: () => fetchAPI<{ todos: PortfolioTodo[]; count: number }>('/portfolio/todos'),

  /** 首页市场脉搏：个股异动池 + 主力资金分时 + 宽基 ETF 申赎估算。 */
  marketPulse: () => fetchAPI<HomeMarketPulseResponse>('/market/home-pulse', { cache: 'no-store' }),
}
