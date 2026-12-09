import { fetchAPI } from './client'

/** 机会中心：观察单、运行账与手动触发。 */

export interface OpportunityItem {
  id: number
  market: string
  symbol: string
  name: string
  strategy_id: number
  revision_id: number
  rules_hash: string
  strategy_name: string
  enter_date: string
  enter_source: string
  enter_reason: string
  candidate_score: number | null
  candidate_evidence?: {
    bucket?: string
    reason?: string
    score?: number | null
    raw_score?: number | null
    limit_up_days?: number | null
    first_seal_time?: string
    turnover_rate?: number | null
    factors?: Array<{
      key: string
      label: string
      points?: number | null
      detail?: string
      missing?: boolean
    }>
  }
  rank_in_strategy: number | null
  trigger_desc: string
  trigger_price: number | null
  invalid_price: number | null
  expire_date: string | null
  data_as_of: string
  emotion_stage?: string
  status: string
  status_label: string
  triggered_at: string | null
  trigger_actual: number | null
  closed_reason: string
  push_state: string
  push_at: string | null
}

export interface OpportunityRun {
  id: number
  kind: string
  trade_date: string
  status: string
  started_at: string | null
  finished_at: string | null
  universe_size: number
  checked: number
  missing_data: number
  hit_count: number
  watch_created: number
  triggered: number
  pushed: number
  quota?: number
  emotion_stage?: string
  error: string
}

export interface OpportunitySummary {
  trade_date: string
  counts: {
    total: number
    triggered: number
    pending: number
    closed: number
  }
  triggered: OpportunityItem[]
  pending: OpportunityItem[]
  run: OpportunityRun | null
}

export interface OpportunityWatchList {
  items: OpportunityItem[]
  total: number
}

export interface OpportunityRunList {
  items: OpportunityRun[]
  total: number
}

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') return
    search.set(key, String(value))
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

export function fetchOpportunitySummary(date?: string, limit = 10): Promise<OpportunitySummary> {
  return fetchAPI<OpportunitySummary>(`/opportunity/summary${query({ date, limit })}`, { timeoutMs: 30000 })
}

export function fetchOpportunityWatches(params: {
  date?: string
  status?: string
  source?: string
  limit?: number
} = {}): Promise<OpportunityWatchList> {
  return fetchAPI<OpportunityWatchList>(`/opportunity/watches${query(params)}`)
}

export function fetchOpportunityRuns(date?: string, limit = 20): Promise<OpportunityRunList> {
  return fetchAPI<OpportunityRunList>(`/opportunity/runs${query({ date, limit })}`)
}

export function runOpportunityClose(date?: string): Promise<{
  run_id: number | null
  trade_date: string
  status: string
  universe_size?: number
  checked?: number
  missing_data?: number
  hit_count?: number
  watch_created?: number
  pushed?: number
  rejected?: number
  items: OpportunityItem[]
  error?: string
}> {
  return fetchAPI(`/opportunity/runs/close${query({ date })}`, { method: 'POST', timeoutMs: 240000 })
}

export function closeOpportunityWatch(id: number, reason = ''): Promise<{ ok: boolean; item: OpportunityItem }> {
  return fetchAPI(`/opportunity/watches/${id}/close${query({ reason })}`, { method: 'POST' })
}

export interface OpportunityRejection {
  id: number
  trade_date: string
  symbol: string
  name: string
  source: string
  strategy_name: string
  kind: string
  reason: string
  missing: string[]
  candidate_score: number | null
  rank_in_strategy: number | null
}

export interface OpportunityReviewDay {
  trade_date: string
  created?: number
  triggered?: number
  invalidated?: number
  expired?: number
  pending?: number
  below_quota?: number
  not_matched?: number
  no_data?: number
  emotion_gate?: number
  run_status?: string
  universe_size?: number
  emotion_stage?: string
  quota?: number
}

export interface OpportunityReview {
  start: string
  end: string
  days: OpportunityReviewDay[]
  totals: {
    created: number
    triggered: number
    invalidated: number
    expired: number
    below_quota: number
    not_matched: number
    trigger_rate: number
  }
}

export function fetchOpportunityRejections(params: {
  date?: string
  kind?: string
  limit?: number
} = {}): Promise<{ trade_date?: string; items: OpportunityRejection[]; total: number; counts?: Record<string, number> }> {
  return fetchAPI(`/opportunity/rejections${query(params)}`)
}

export function fetchOpportunityReview(days = 10): Promise<OpportunityReview> {
  return fetchAPI<OpportunityReview>(`/opportunity/review${query({ days })}`)
}

export function evaluateOpportunityTriggers(date?: string, kind: 'close' | 'intraday' = 'close'): Promise<{
  day: string
  kind: string
  checked: number
  triggered: number
  invalidated: number
  pushed: number
}> {
  return fetchAPI(`/opportunity/triggers/evaluate${query({ date, kind })}`, { method: 'POST' })
}
