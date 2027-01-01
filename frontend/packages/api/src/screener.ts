import { fetchAPI } from './client'

export interface ScreenerField {
  key: string
  label: string
  unit: string
  group: string
  type: 'number' | 'string' | 'list' | 'boolean'
  available?: boolean
}

export interface ScreenerCondition {
  field: string
  op: string
  value: unknown
}

export interface ScreenerStrategy {
  code: string
  id?: number
  name: string
  description?: string
  conditions: ScreenerCondition[]
  logic?: 'all' | 'any'
  exclude?: string[]
  order_by?: string
  limit?: number
  is_preset?: boolean
}

export interface ScreenerItem {
  symbol: string
  name: string
  market: string
  price: number | null
  change_pct: number | null
  amplitude: number | null
  turnover_rate: number | null
  volume_ratio: number | null
  amount: number | null
  float_mv: number | null
  total_mv: number | null
  main_net_inflow: number | null
  /** 距20日均线 % */
  ma20_dev?: number | null
  /** 距20日新高 %(0 = 正好新高) */
  high20_gap?: number | null
  /** 今日成交额 / 前5日平均成交额 */
  amount_ratio_5d?: number | null
  pe_ttm: number | null
  pb: number | null
  industry: string
  board?: string
  is_st: boolean
  limit_up_days: number
  limit_up_stat_days: number
  limit_up_stat_count: number
  seal_fund: number | null
  break_count: number
  first_seal_time: string
  concepts: Array<{ code: string; name: string; change_pct: number | null }>
  tags: string[]
  spark: number[]
}

export interface ScreenerRunResponse {
  refreshing?: boolean
  data_source?: string
  trade_date: string
  /** 命中总数(分页前) */
  count: number
  total?: number
  /** 本次实际返回条数 */
  returned?: number
  offset?: number
  universe: number
  items: ScreenerItem[]
  as_of: string
  /** 数据降级提示(如涨停池取数失败改用本地日K推算) */
  warnings?: string[]
  applied?: {
    logic: 'all' | 'any'
    conditions: ScreenerCondition[]
    exclude: string[]
    order_by: string
    limit: number
  }
}

export interface ScreenerMetaResponse {
  fields: ScreenerField[]
  ops: Record<string, string>
  presets: ScreenerStrategy[]
  rules: ScreenerStrategy[]
  status: {
    trade_date: string
    count: number
    trading_session: boolean
    cached: boolean
    source: string
    concepts: { rows: number; concepts: number }
  }
  disclaimer: string
}

export interface LadderItem {
  symbol: string
  name: string
  time: string
  concept: string
  /** 主主题 + 最多 2 个副主题(主题优先,风格标签靠后) */
  concepts?: string[]
  industry: string
  stat: string
  seal_fund: number | null
  break_count: number
  /** 昨日涨停、今日未涨停：板位记在「昨日板数+1」并打 × */
  broken?: boolean
  broken_from?: number
  broken_reason?: 'abnormal' | 'emotion' | ''
  broken_room?: number | null
  /** 连板概率分（游资 9 因子，0-100） */
  score?: number | null
  score_factors?: Array<{ key: string; label: string; points: number; detail: string; missing?: boolean }>
  auction_pct?: number | null
  /** 距监管异动的涨幅空间（近3日累计偏离，主板20%/创业板30%） */
  abnormal_threshold?: number | null
  abnormal_deviation?: number | null
  abnormal_room?: number | null
  abnormal_hit?: boolean | null
  source?: 'eastmoney' | 'local' | string
  fields_complete?: boolean
  confirmed_local?: boolean
  conflict?: boolean
}

export interface LadderResponse {
  trade_date: string
  stats: { trade_date: string; limit_up: number; limit_down: number; limit_down_source?: string; max_days: number }
  groups: Array<{ level: string; days: number; promotion?: number | null; items: LadderItem[] }>
  filter?: { concept: string | null; count: number; max_days: number }
  concept_index_ready: boolean
  source?: 'eastmoney' | 'eastmoney+local' | 'local' | string
  quality?: 'ok' | 'partial' | string
  counts?: { east: number; local: number; merged: number; conflicts: number }
  warnings?: string[]
}

export interface BoardItem {
  kind?: 'concept' | 'topic'
  concepts?: string[]
  code: string
  name: string
  change_pct: number | null
  main_net_inflow: number | null
  limit_up_count: number
  max_days: number
  members: number
  leader_name: string
  leader_code: string
  leader_change_pct: number | null
  score: number
}

export interface ScreenerParseResponse {
  conditions: ScreenerCondition[]
  logic: 'all' | 'any'
  exclude: string[]
  order_by: string
  limit: number
  explanation: string
  warnings: string[]
  ok: boolean
  model?: string
  raw?: string
}

const json = (body: unknown): RequestInit => ({
  method: 'POST',
  body: JSON.stringify(body),
})

export const screenerApi = {
  homeSummary: (signal?: AbortSignal) =>
    fetchAPI<ScreenerHomeSummary>('/screener/home-summary', { signal }),

  sentimentHistory: (days = 20, date?: string, signal?: AbortSignal) =>
    fetchAPI<SentimentHistoryResponse>(
      `/screener/sentiment/history?days=${days}${date ? `&date=${encodeURIComponent(date)}` : ''}`,
      { signal },
    ),
  sentiment: (date?: string, signal?: AbortSignal) =>
    fetchAPI<SentimentResponse>(`/screener/sentiment${date ? `?date=${encodeURIComponent(date)}` : ''}`, { signal }),
  meta: () => fetchAPI<ScreenerMetaResponse>('/screener/meta'),

  run: (payload: {
    conditions: ScreenerCondition[]
    logic?: 'all' | 'any'
    exclude?: string[]
    order_by?: string
    limit?: number
    offset?: number
    save?: boolean
    code?: string
    with_spark?: boolean
    refresh?: boolean
  }, options?: { timeoutMs?: number }) =>
    fetchAPI<ScreenerRunResponse>('/screener/run', {
      ...json(payload),
      timeoutMs: options?.timeoutMs ?? 60000,
    }),

  ladder: (date?: string, concept?: string | null) => {
    const qs = new URLSearchParams()
    if (date) qs.set('date', date)
    if (concept) qs.set('concept', concept)
    const query = qs.toString()
    return fetchAPI<LadderResponse>(query ? `/screener/ladder?${query}` : '/screener/ladder')
  },

  ladderDown: (date?: string) => {
    const qs = new URLSearchParams()
    if (date) qs.set('date', date)
    const query = qs.toString()
    return fetchAPI<LadderResponse>(query ? `/screener/ladder/down?${query}` : '/screener/ladder/down')
  },

  boards: (date?: string, limit = 30, includeStyle = false, sort: 'score' | 'limit_up' = 'score', q?: string) => {
    const qs = new URLSearchParams({ limit: String(limit), sort })
    if (q) qs.set('q', q)
    if (date) qs.set('date', date)
    if (includeStyle) qs.set('include_style', 'true')
    return fetchAPI<{ trade_date: string; items: BoardItem[]; error?: string }>(
      `/screener/boards?${qs.toString()}`
    )
  },

  /** 今日概念名候选(条件编辑器用) */
  candidates: (date?: string) =>
    fetchAPI<CandidatesResponse>(`/screener/candidates${date ? `?date=${encodeURIComponent(date)}` : ''}`, {
      timeoutMs: 120000,
    }),
  auction: (date?: string) =>
    fetchAPI<AuctionResponse>(`/screener/auction${date ? `?date=${encodeURIComponent(date)}` : ''}`),
  pullbackReversal: (date?: string) =>
    fetchAPI<PullbackReversalResponse>(`/screener/pullback-reversal${date ? `?date=${encodeURIComponent(date)}` : ''}`, {
      timeoutMs: 120000,
    }),
  scoreBacktest: (days = 120) =>
    fetchAPI<ScoreBacktestResponse>(`/screener/score/backtest?days=${days}`, { timeoutMs: 400000 }),
  scoreSamples: (days = 120, scoreMin?: number, level?: number) =>
    fetchAPI<{ total: number; items: ScoreSample[] }>(
      `/screener/score/samples?days=${days}${scoreMin != null ? `&score_min=${scoreMin}` : ''}${level != null ? `&level=${level}` : ''}`,
      { timeoutMs: 400000 }
    ),

  addWatch: (payload: { symbol: string; name?: string; source?: string; score?: number | null; date?: string; add_to_watchlist?: boolean; group_key?: string }) =>
    fetchAPI<WatchTrackItem>('/screener/watch', { method: 'POST', body: JSON.stringify(payload), timeoutMs: 60000 }),
  listWatch: (date?: string, days = 10, withContext = false) =>
    fetchAPI<{ items: WatchTrackItem[]; count: number }>(
      `/screener/watch?days=${days}${date ? `&date=${encodeURIComponent(date)}` : ''}${withContext ? '&with_context=true' : ''}`
    ),
  archiveWatch: (id: number) => fetchAPI<WatchTrackItem>(`/screener/watch/${id}/archive`, { method: 'PUT' }),
  removeWatch: (id: number) =>
    fetchAPI<{ removed: boolean }>(`/screener/watch/${id}`, { method: 'DELETE' }),
  watchStats: () => fetchAPI<WatchStats>('/screener/watch/stats', { timeoutMs: 60000 }),
  watchAutomation: () =>
    fetchAPI<{ auto_plan: boolean; auto_alert: boolean; intraday: boolean; plan_mode: 'candidate' | 'operation_plan' }>('/screener/watch/automation'),
  updateWatchAutomation: (payload: { auto_plan?: boolean; auto_alert?: boolean; intraday?: boolean; plan_mode?: 'candidate' | 'operation_plan' }) =>
    fetchAPI<{ auto_plan: boolean; auto_alert: boolean; intraday: boolean; plan_mode: 'candidate' | 'operation_plan' }>('/screener/watch/automation', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  testCandidateAlert: () =>
    fetchAPI<{ symbol: string; name: string; label: string; signal: string; action: string }>('/screener/watch/candidate-test', { method: 'POST' }),
  candidateRules: () =>
    fetchAPI<{ rules: Array<{ id: string; title: string; action: string; detail: string }> }>('/screener/watch/candidate-rules'),
  watchDecisionAi: () =>
    fetchAPI<{ ok: boolean; reviewed?: number; fired?: number; reason?: string }>('/screener/watch/decision-ai', { method: 'POST', timeoutMs: 120000 }),
  watchDecisionBoard: () =>
    fetchAPI<WatchDecisionBoard>('/screener/watch/decision-board', { timeoutMs: 60000 }),
  watchAlerts: () =>
    fetchAPI<{ items: Array<{ id: number; symbol: string; name: string; label: string; signal: string; reason: string; created_at: string; plan_id?: number; phase?: string }> }>('/screener/watch/alerts'),
  generateWatchPlan: (id: number) =>
    fetchAPI<{ plan_id: number }>(`/screener/watch/${id}/plan`, { method: 'POST', timeoutMs: 180000 }),

  analyzeWatch: (id: number, modelId?: number) =>
    fetchAPI<{ analysis: Record<string, unknown>; text: string }>('/screener/watch/ai', {
      method: 'POST',
      body: JSON.stringify({ id, model_id: modelId ?? null }),
      timeoutMs: 90000,
    }),

  topics: () =>
    fetchAPI<{ items: Array<{ name: string; concepts: string[]; user: boolean }>; concept_total: number }>(
      '/screener/topics'
    ),
  aiTopic: (text: string, modelId?: number) =>
    fetchAPI<{ name: string; keywords: string[]; concepts: string[]; matched: number; note: string }>(
      '/screener/topics/ai',
      { method: 'POST', body: JSON.stringify({ text, model_id: modelId ?? null }), timeoutMs: 90000 }
    ),
  saveTopic: (name: string, concepts: string[]) =>
    fetchAPI<{ name: string; concepts: string[]; saved: boolean }>('/screener/topics', {
      method: 'POST',
      body: JSON.stringify({ name, concepts }),
    }),
  deleteTopic: (name: string) =>
    fetchAPI<{ name: string; removed: boolean }>(`/screener/topics/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),

  concepts: () =>
    fetchAPI<{ trade_date: string; items: Array<{ name: string; rank: number }>; source: string }>(
      '/screener/concepts',
      { timeoutMs: 60000 }
    ),

  parse: (text: string) =>
    fetchAPI<ScreenerParseResponse>('/screener/parse', {
      ...json({ text }),
      timeoutMs: 60000,
    }),

  refresh: () =>
    fetchAPI<{ trade_date: string; count: number; concept_rows: number }>(
      '/screener/refresh',
      { method: 'POST', timeoutMs: 180000 }
    ),

  createRule: (payload: {
    name: string
    conditions: ScreenerCondition[]
    logic?: 'all' | 'any'
    exclude?: string[]
    order_by?: string
    limit?: number
  }) => fetchAPI<ScreenerStrategy>('/screener/rules', json(payload)),

  deleteRule: (id: number) =>
    fetchAPI<{ deleted: number }>(`/screener/rules/${id}`, { method: 'DELETE' }),
}


export interface SentimentResponse {
  trade_date: string
  available: boolean
  zt_count?: number
  zb_count?: number
  dt_count?: number
  max_height?: number
  zhaban_rate?: number
  prev_zt_premium?: number | null
  promotion?: Record<string, number | null>
  broken?: { count: number; avg_pct: number | null; limit_down: number }
  leader?: {
    symbol: string | null
    name: string
    height: number
    status: 'limit_up' | 'broken' | 'unknown'
    reason?: string
    abnormal_room?: number | null
  }
  relay?: { concept: string; today_zt: number; prev_zt: number; new_two_board: number }
  score?: number
  breakdown?: Array<{ label: string; value: number; detail: string }>
  stage?: string
  verdict?: string
  board_env?: { level: string; label: string; hint: string; detail: string }
  reasons?: string[]
}


export interface SentimentHistoryPoint {
  trade_date: string
  score: number
  stage: string
  zt_count: number
  dt_count: number
  max_height: number
  zhaban_rate: number
  premium: number | null
  broken_count: number
  promotion_1_2: number | null
  promotion_2_3: number | null
}

export interface SentimentHistoryResponse {
  trade_date: string
  days: number
  points: SentimentHistoryPoint[]
}

export interface ScreenerHomeSummary {
  candidates: {
    trade_date: string
    observation_date: string
    count: number
    items: Array<{ symbol: string; name: string; mode: 'yijiner' | 'erjinsan' | 'weak_to_strong' | 'weak_pullback'; score: number | null }>
  } | null
  ladder: {
    trade_date: string
    limit_up: number
    max_days: number
    levels: Array<{ days: number; count: number; names: string[] }>
  } | null
}

export interface CandidatePullbackEvidence {
  zt_date: string
  zt_days: number
  board_label: string
  days: number
  pct: number
  vol_ratio: number
  support_price: number
  zt_low: number
  ma5: number
  ma10: number
  t_close: number
  t_change: number
  t_vol_ratio5: number | null
  theme_name: string
  theme_rank: number | null
  reasons: string[]
  actionable: boolean
  next_pct: number | null
  next_open_pct: number | null
  next_limit_up: boolean | null
}

export interface CandidateLeaderTag {
  kind: 'streak' | 'rising' | 'hot'
  label: string
  rank?: number
}

export interface CandidateItem {
  symbol: string
  name: string
  score: number | null
  limit_up_days?: number
  broken_from?: number
  broken_reason?: string
  change_pct?: number
  first_seal_time?: string
  turnover_rate?: number | null
  concept?: string
  factors?: Array<{ key: string; label: string; points: number; detail: string; missing?: boolean }>
  auction_pct?: number | null
  auction_volume?: number | null
  auction_fetched_at?: string
  auction_status?: string
  pullback?: CandidatePullbackEvidence
  leader_tags?: CandidateLeaderTag[]
}

export interface CandidatesResponse {
  observation_date: string
  observation_changes?: Record<string, { pct: number; time: string; source: 'intraday' | 'close' }>
  market_stage: string
  reconstructed: boolean
  concept_date: string|null
  leader_tags_date?: string | null
  dates: string[]
  groups: Array<{key:string;theme:string;theme_code?:string|null;cycle?:string;mode?:'yijiner'|'erjinsan'|'weak_to_strong'|'weak_pullback';level:number;candidates:string[];members:{symbol:string;name:string;leader_tags?:CandidateLeaderTag[]}[];auctions?:Record<string,{pct:number|null;amount?:number|null;open_price?:number|null;fetched_at?:string}>}>

  trade_date: string
  yijiner: CandidateItem[]
  erjinsan: CandidateItem[]
  weak_to_strong: CandidateItem[]
  weak_to_strong_confirmed: CandidateItem[]
  weak_pullback: CandidateItem[]
  auction_count: number
}

export interface PullbackReversalItem {
  rank: number
  symbol: string
  name: string
  zt_date: string
  zt_days: number
  board_label: string
  pullback_days: number
  pullback_pct: number
  vol_ratio: number
  zt_close: number
  t_close: number
  t_open: number
  t_high: number
  t_low: number
  t_change: number
  prev_change: number
  t_vol_ratio5: number | null
  above_ma5: boolean
  above_ma10: boolean
  holds_zt_low: boolean
  ma5: number
  ma10: number
  zt_low: number
  support_price: number
  amount: number
  turnover_rate: number | null
  first_seal_time: string
  break_count: number
  seal_fund: number
  limit_pct: number
  industry: string
  theme_name: string
  theme_rank: number | null
  score: number
  base_score: number
  parts: Record<string, number>
  reasons: string[]
  actionable: boolean
  next_open_pct: number | null
  next_pct: number | null
  next_limit_up: boolean | null
  auction_pct: number | null
  auction_volume: number | null
  auction_fetched_at?: string
  auction_status: string
}

export interface PullbackReversalResponse {
  trade_date: string
  observation_date: string
  count: number
  items: PullbackReversalItem[]
  actionable: string[]
  max_positions: number
  min_score: number
  market: { score: number | null; stage: string; tradable: boolean; reason: string }
  params: Record<string, number>
  dates: string[]
  auction_count: number
}

export interface AuctionResponse {
  trade_date: string
  count: number
  items: Array<{ symbol: string; name: string; pct: number | null; volume: number | null; open_price: number | null; fetched_at: string }>
}

export interface ScoreLayer {
  label: string
  samples: number
  wins: number
  rate: number
  lift: number
}

export interface ScoreLevelLayer {
  level: number
  level_label: string
  samples: number
  baseline_rate: number
  buckets: ScoreLayer[]
}

export interface ScoreSample {
  trade_date: string
  symbol: string
  name: string
  limit_up_days: number
  score: number
  next_limit_up: boolean
}

export interface ScoreBacktestResponse {
  trade_date: string
  days: number
  baseline: number
  total_samples: number
  layers: ScoreLayer[]
  level_layers: ScoreLevelLayer[]
  factors_available: string[]
  note: string
}

export interface IntradaySupportFactor {
  key: string
  label: string
  score: number
  detail: string
}

/** 分时承接强弱：由分钟 K / 分时点评分，规则提示、不构成投资建议。 */
export interface IntradaySupport {
  score: number
  raw_score?: number
  score_cap?: number | null
  level: 'strong' | 'neutral' | 'weak' | 'poor'
  label: string
  tone: 'up' | 'neutral' | 'warn' | 'down'
  summary: string
  hint: string
  reasons: string[]
  risk_flags: string[]
  factors: IntradaySupportFactor[]
  levels: {
    vwap: number | null
    open: number | null
    high: number | null
    low: number | null
    recent_low: number | null
    prior_low?: number | null
  }
  metrics: Record<string, number | string | null>
  sealed?: boolean
  as_of: string
  trade_date: string
  source: string
  bars: number
}

export interface WatchTrackItem {
  group_key?: string
  archived?: boolean
  observation_date?: string
  theme?: string | null
  level?: number | null
  has_candidate?: boolean
  status?: 'waiting' | 'live' | 'result' | 'archived'
  latest?: { label: string; pct: number | null; time: string }
  /** 最近一个观察日的分时承接判断；仅非归档且观察日为最近观察日时返回。 */
  support?: IntradaySupport
  id: number
  trade_date: string
  symbol: string
  name: string
  source: string
  source_label: string
  score: number | null
  set_price: number | null
  added_at: string
  ai_view: string
  ai_at: string
  plan_id?: number
  plan_date?: string
  plan_summary?: string
  plan_status?: string
  plan_alert_count?: number
  next_limit_up: number | null
  next_pct: number | null
  settled: boolean
  watchlist_added?: boolean
  duplicated?: boolean
}

export interface WatchDecisionItem {
  symbol: string
  name: string
  source: string
  trade_date: string
  score: number | null
  auction_pct: number | null
  auction_amount: number | null
  auction_ratio: number | null
  open_pct: number | null
  pct: number | null
  high_pct: number | null
  vwap: number | null
  volume_frac: number
  first_seal: string
  break_count: number
  seal_fund: number | null
  verdict: string
  action: string
  tone: 'buy' | 'sell' | 'watch' | 'neutral'
  hint: string
  phase: string
  support?: IntradaySupport
  ai_verdict?: string
  ai_action?: string
  ai_reason?: string
  ai_at?: string
}

export interface WatchDecisionBoard {
  environment: { level: string; label: string; hint: string; detail: string }
  items: WatchDecisionItem[]
  phase: string
  updated_at: string
}

export interface WatchStats {
  total: { samples: number; limit_up: number; win_rate: number; avg_next_pct: number }
  groups: Array<{ source: string; source_label: string; samples: number; limit_up: number; win_rate: number; avg_next_pct: number }>
}
