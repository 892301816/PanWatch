import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Activity, AlertTriangle, Bell, Bot, Check, Plus, RefreshCw, Star, Zap } from 'lucide-react'
import { fetchAPI, type CandidateLeaderTag } from '@panwatch/api'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import { Button } from '@panwatch/base-ui/components/ui/button'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'
import MovementIntradayChart from './MovementIntradayChart'
import LeaderTags from './LeaderTags'
import { PUSH_EVENT_TYPES, pushTypesSummary, selectedPushTypes, togglePushType } from './movementSettings'
import {
  exclusionPatchIfChanged,
  legacyExclusionTarget,
  legacyExclusionsPresent,
  type ExclusionLegacyValues,
  type ExclusionValues,
} from './intradayExclusions'

interface MovementSettings {
  enabled: boolean
  notify: boolean
  notify_event_types?: string[]
  include_risk: boolean
  exclude_st: boolean
  exclude_chinext: boolean
  exclude_star: boolean
  cooldown_minutes: number
  notify_min_score: number
  max_alerts_per_scan: number
  min_amount_yi: number
  surge_3m_pct: number
  surge_5m_pct: number
  dive_3m_pct: number
  weak_recover_pct: number
  weak_min_change_pct: number
  breakout_min_change_pct: number
  breakout_min_vol_ratio: number
  resonance_min_count: number
}

interface MovementStatus {
  last_checked_at?: string
  last_scan_at?: string
  last_event_at?: string
  last_error?: string
  last_summary?: string
  last_scanned?: number
  last_candidates?: number
  last_created?: number
  last_pushed?: number
  enabled?: boolean
  is_trading?: boolean
  sample_symbols?: number
}

interface MovementEvent {
  id: number
  event_type: string
  event_label: string
  direction: 'opportunity' | 'risk' | string
  symbol: string
  name: string
  leader_tags?: CandidateLeaderTag[]
  board?: string
  is_st?: boolean
  sector?: string
  price?: number | null
  change_pct?: number | null
  move_pct?: number | null
  amount_yi?: number | null
  score?: number
  confirmed?: boolean
  kline_note?: string
  title?: string
  summary?: string
  metrics?: Record<string, number | string | null | undefined | Array<string>>
  notified?: boolean
  notify_error?: string
  is_read?: boolean
  is_muted?: boolean
  time?: string
  trade_date?: string
  in_watchlist?: boolean
  in_position?: boolean
}

interface MovementListResponse {
  trade_date: string
  events: MovementEvent[]
  count: number
  counts: Record<string, number>
  available_dates: string[]
  settings: MovementSettings
  status: MovementStatus
  leader_tags_date?: string | null
}

const EVENT_TYPES: Array<[string, string]> = [
  ['', '全部'],
  ['straight_surge', '直线拉升'],
  ['weak_to_strong', '弱转强'],
  ['volume_breakout', '放量突破'],
  ['sector_resonance', '板块共振'],
  ['high_dive', '高台跳水'],
]

const EVENT_TONE: Record<string, string> = {
  straight_surge: 'border-rose-500/30 bg-rose-500/10 text-rose-300',
  weak_to_strong: 'border-amber-500/30 bg-amber-500/10 text-amber-300',
  volume_breakout: 'border-primary/30 bg-primary/10 text-primary',
  sector_resonance: 'border-violet-500/30 bg-violet-500/10 text-violet-300',
  high_dive: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300',
}

const pct = (value?: number | null) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
const tone = (value?: number | null) => value == null ? 'text-muted-foreground' : value > 0 ? 'text-rose-400' : value < 0 ? 'text-emerald-400' : 'text-muted-foreground'
const fmtNum = (value: unknown, digits = 2) => value == null || value === '' || Number.isNaN(Number(value)) ? '—' : Number(value).toFixed(digits)
const fmtTime = (value?: string) => {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value.slice(0, 19).replace('T', ' ')
  return Number.isNaN(date.getTime()) ? value : date.toLocaleTimeString('zh-CN', { hour12: false })
}
const readFilterPreference = (key: string, fallback = false) => {
  try {
    if (typeof window === 'undefined') return fallback
    const value = window.localStorage.getItem(key)
    return value == null ? fallback : value === '1'
  } catch {
    return fallback
  }
}
const readExplicitFilterPreference = (key: string): boolean | null => {
  try {
    if (typeof window === 'undefined') return null
    const value = window.localStorage.getItem(key)
    if (value === '1') return true
    if (value === '0') return false
    return null
  } catch {
    return null
  }
}
const EXCLUSIONS_MIGRATION_KEY = 'panwatch-intraday-excludes-global-v2'

function SummaryCell({ label, value, valueClass = '' }: { label: string; value: ReactNode; valueClass?: string }) {
  return <div className="rounded-md bg-muted/20 px-2 py-1.5 min-w-0">
    <div className="text-[10px] text-muted-foreground">{label}</div>
    <div className={`mt-0.5 truncate text-[12px] font-semibold tabular-nums ${valueClass}`}>{value}</div>
  </div>
}

export default function IntradayMovements() {
  const sequence = useRef(0)
  const initialExcludes = useRef<ExclusionValues>({
    exclude_st: readFilterPreference('panwatch-intraday-exclude-st'),
    exclude_chinext: readFilterPreference('panwatch-intraday-exclude-chinext'),
    exclude_star: readFilterPreference('panwatch-intraday-exclude-star', true),
  })
  const legacyExcludes = useRef<ExclusionLegacyValues>({
    exclude_st: readExplicitFilterPreference('panwatch-intraday-exclude-st'),
    exclude_chinext: readExplicitFilterPreference('panwatch-intraday-exclude-chinext'),
    exclude_star: readExplicitFilterPreference('panwatch-intraday-exclude-star'),
  })
  const exclusionsSynced = useRef(false)
  const [data, setData] = useState<MovementListResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [scope, setScope] = useState<'all' | 'watchlist' | 'position'>('all')
  const [eventType, setEventType] = useState('')
  const [unreadOnly, setUnreadOnly] = useState(false)
  const [excludeSt, setExcludeSt] = useState(initialExcludes.current.exclude_st)
  const [excludeChiNext, setExcludeChiNext] = useState(initialExcludes.current.exclude_chinext)
  const [excludeStar, setExcludeStar] = useState(initialExcludes.current.exclude_star)
  const [date, setDate] = useState('')
  const [busyId, setBusyId] = useState<number | null>(null)
  const [scanning, setScanning] = useState(false)
  const [savingSettings, setSavingSettings] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [draft, setDraft] = useState<MovementSettings | null>(null)
  const [modal, setModal] = useState<{ open: boolean; symbol: string; name: string }>({ open: false, symbol: '', name: '' })

  const load = useCallback(async () => {
    const req = ++sequence.current
    try {
      const qs = new URLSearchParams({ scope, limit: '150' })
      if (date) qs.set('date', date)
      if (eventType) qs.set('event_type', eventType)
      if (unreadOnly) qs.set('unread_only', 'true')
      if (excludeSt) qs.set('exclude_st', 'true')
      if (excludeChiNext) qs.set('exclude_chinext', 'true')
      if (excludeStar) qs.set('exclude_star', 'true')
      const res = await fetchAPI<MovementListResponse>(`/intraday-movements?${qs.toString()}`, { cache: 'no-store' })
      if (req !== sequence.current) return
      setData(res)
      setError('')
    } catch (e) {
      if (req === sequence.current) setError(e instanceof Error ? e.message : '读取盘中异动失败')
    } finally {
      if (req === sequence.current) setLoading(false)
    }
  }, [scope, eventType, unreadOnly, excludeSt, excludeChiNext, excludeStar, date])

  useEffect(() => {
    try {
      window.localStorage.setItem('panwatch-intraday-exclude-st', excludeSt ? '1' : '0')
      window.localStorage.setItem('panwatch-intraday-exclude-chinext', excludeChiNext ? '1' : '0')
      window.localStorage.setItem('panwatch-intraday-exclude-star', excludeStar ? '1' : '0')
    } catch {
      // 隐私模式或无 localStorage 时仅本次会话生效
    }
  }, [excludeSt, excludeChiNext, excludeStar])

  useEffect(() => {
    setLoading(true)
    void load()
    const timer = window.setInterval(() => {
      if (!document.hidden) void load()
    }, 5000)
    return () => {
      sequence.current += 1
      window.clearInterval(timer)
    }
  }, [load])

  const flash = (message: string) => {
    setNotice(message)
    window.setTimeout(() => setNotice(current => current === message ? '' : current), 5000)
  }

  async function saveSettings(
    patch: Partial<MovementSettings>,
    options?: { silent?: boolean },
  ): Promise<boolean> {
    if (!data || savingSettings) return false
    setSavingSettings(true)
    setError('')
    try {
      const res = await fetchAPI<{ settings: MovementSettings; status: MovementStatus }>('/intraday-movements/settings', {
        method: 'PUT',
        body: JSON.stringify(patch),
      })
      setData(prev => prev ? { ...prev, settings: res.settings, status: res.status } : prev)
      setDraft(res.settings)
      if (!options?.silent) flash('规则已保存')
      return true
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存规则失败')
      return false
    } finally {
      setSavingSettings(false)
    }
  }

  useEffect(() => {
    const serverSettings = data?.settings
    if (!serverSettings || exclusionsSynced.current) return
    exclusionsSynced.current = true
    const server: ExclusionValues = {
      exclude_st: Boolean(serverSettings.exclude_st),
      exclude_chinext: Boolean(serverSettings.exclude_chinext),
      exclude_star: Boolean(serverSettings.exclude_star),
    }
    let migrated = false
    try {
      migrated = window.localStorage.getItem(EXCLUSIONS_MIGRATION_KEY) === '1'
    } catch {
      migrated = false
    }
    const legacy = legacyExcludes.current
    const useLegacy = !migrated && legacyExclusionsPresent(legacy)
    const target = useLegacy ? legacyExclusionTarget(server, legacy) : server
    setExcludeSt(target.exclude_st)
    setExcludeChiNext(target.exclude_chinext)
    setExcludeStar(target.exclude_star)
    const patch = exclusionPatchIfChanged(server, target)
    if (Object.keys(patch).length === 0) {
      try {
        window.localStorage.setItem(EXCLUSIONS_MIGRATION_KEY, '1')
      } catch {
        // 无 localStorage 时服务端设置仍是真相
      }
      return
    }
    // 旧版浏览器只把三个排除项留在 localStorage；首次升级时静默迁移到服务端，
    // 迁移成功后用标记避免下次再用旧值覆盖用户之后在别处做的修改。
    void saveSettings(patch, { silent: true }).then(ok => {
      if (!ok) return
      try {
        window.localStorage.setItem(EXCLUSIONS_MIGRATION_KEY, '1')
      } catch {
        // 无 localStorage 时由服务端设置兜底
      }
    })
  }, [data?.settings])

  async function updateExclusions(patch: Partial<ExclusionValues>): Promise<boolean> {
    if (!data || savingSettings) return false
    const previous: ExclusionValues = {
      exclude_st: excludeSt,
      exclude_chinext: excludeChiNext,
      exclude_star: excludeStar,
    }
    const next = { ...previous, ...patch }
    setExcludeSt(next.exclude_st)
    setExcludeChiNext(next.exclude_chinext)
    setExcludeStar(next.exclude_star)
    setData(prev => prev ? { ...prev, settings: { ...prev.settings, ...next } } : prev)
    const ok = await saveSettings(patch)
    if (!ok) {
      setExcludeSt(previous.exclude_st)
      setExcludeChiNext(previous.exclude_chinext)
      setExcludeStar(previous.exclude_star)
      setData(prev => prev ? { ...prev, settings: { ...prev.settings, ...previous } } : prev)
    }
    return ok
  }

  async function scanNow() {
    if (scanning) return
    setScanning(true)
    setError('')
    try {
      const res = await fetchAPI<{ ok?: boolean; skipped?: string; scanned?: number; created?: number; pushed?: number; error?: string }>('/intraday-movements/scan', { method: 'POST' })
      if (res.error) setError(res.error)
      else if (res.skipped === 'non_trading') flash('当前为非交易时段，未执行扫描；下一交易日 9:30 后会自动运行')
      else if (res.skipped === 'disabled') flash('自动扫描已暂停，请先打开开关')
      else flash(`扫描 ${res.scanned ?? 0} 只，新增 ${res.created ?? 0} 条异动，推送 ${res.pushed ?? 0} 条`)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '扫描失败')
    } finally {
      setScanning(false)
    }
  }

  async function eventAction(event: MovementEvent, action: 'read' | 'mute' | 'track' | 'analyze') {
    if (busyId === event.id) return
    setBusyId(event.id)
    setError('')
    try {
      if (action === 'read' || action === 'mute') {
        const patch = action === 'read' ? { is_read: !event.is_read } : { is_muted: !event.is_muted }
        const updated = await fetchAPI<MovementEvent>(`/intraday-movements/${event.id}/state`, { method: 'PUT', body: JSON.stringify(patch) })
        setData(prev => prev ? {
          ...prev,
          events: prev.events.map(item => item.id === updated.id
            ? { ...item, is_read: updated.is_read, is_muted: updated.is_muted, notified: updated.notified, notify_error: updated.notify_error }
            : item),
        } : prev)
      } else if (action === 'track') {
        const res = await fetchAPI<{ ok?: boolean; message?: string }>(`/intraday-movements/${event.id}/track`, { method: 'POST' })
        flash(res.message || '已加入候选跟踪')
      } else {
        const res = await fetchAPI<{ message?: string }>(`/intraday-movements/${event.id}/analyze`, { method: 'POST' })
        flash(res.message || '已交给盘中 Agent 分析')
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusyId(null)
    }
  }

  async function markAllRead() {
    if (!data || busyId !== null) return
    try {
      await fetchAPI('/intraday-movements/read-all', { method: 'PUT', body: JSON.stringify({ date: data.trade_date }) })
      flash('本页异动已全部标为已读')
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '标记失败')
    }
  }

  const settings = data?.settings
  const status = data?.status
  const trading = Boolean(status?.is_trading)
  const events = data?.events || []
  const hasActiveFilter = scope !== 'all' || Boolean(eventType) || unreadOnly || excludeSt || excludeChiNext || excludeStar
  const clearFilters = () => {
    setScope('all')
    setEventType('')
    setUnreadOnly(false)
    const patch: Partial<ExclusionValues> = {}
    if (excludeSt) patch.exclude_st = false
    if (excludeChiNext) patch.exclude_chinext = false
    if (excludeStar) patch.exclude_star = false
    if (Object.keys(patch).length > 0) void updateExclusions(patch)
  }
  const exclusionText = [excludeSt && '排除 ST', excludeChiNext && '排除创业板', excludeStar && '排除科创板'].filter(Boolean).join('、')
  const selectedNotifyTypes = selectedPushTypes(settings?.notify_event_types)
  const notifySummary = pushTypesSummary(settings?.notify_event_types)

  return (
    <div className="space-y-3">
      <section className="card p-3.5">
        <div className="flex flex-wrap items-center gap-2">
          <Activity className="h-4 w-4 text-primary" />
          <h2 className="text-sm font-semibold">盘中异动</h2>
          <span className="text-[11px] text-muted-foreground">全 A 股规则扫描 · 分钟 K 确认 · 只提醒，不自动交易</span>
          <span className={`rounded-full px-2 py-0.5 text-[10px] ${!settings?.enabled ? 'bg-muted text-muted-foreground' : trading ? 'bg-rose-500/15 text-rose-300' : 'bg-muted text-muted-foreground'}`}>
            {!settings?.enabled ? '自动扫描已暂停' : trading ? `交易中 · 扫描中` : '非交易时段'}
          </span>
          <div className="ml-auto flex items-center gap-2">
            <Button variant="outline" size="sm" className="h-7 text-[11px]" disabled={scanning} onClick={() => void scanNow()}>
              <RefreshCw className={`h-3 w-3 ${scanning ? 'animate-spin' : ''}`} />
              {scanning ? '扫描中…' : '立即扫描'}
            </Button>
            <button
              type="button"
              onClick={() => {
                if (!settingsOpen) setDraft(settings || null)
                setSettingsOpen(value => !value)
              }}
              className="rounded-md border border-border px-2 py-1 text-[11px] text-muted-foreground hover:bg-accent"
            >
              规则设置
            </button>
          </div>
        </div>

        {settings && (
          <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-border/40 pt-2.5 text-[11px] text-muted-foreground">
            <label className="flex cursor-pointer items-center gap-1.5">
              <Switch className="scale-75" checked={settings.enabled} disabled={savingSettings} onCheckedChange={checked => void saveSettings({ enabled: checked })} />
              自动扫描
            </label>
            <label className="flex cursor-pointer items-center gap-1.5">
              <Switch className="scale-75" checked={settings.notify} disabled={savingSettings || !settings.enabled} onCheckedChange={checked => void saveSettings({ notify: checked })} />
              消息提醒
            </label>
            <label className="flex cursor-pointer items-center gap-1.5">
              <Switch className="scale-75" checked={settings.include_risk} disabled={savingSettings} onCheckedChange={checked => void saveSettings({ include_risk: checked })} />
              风险异动
            </label>
            <span>扫描：每 15 秒（仅交易时段拉取全市场）</span>
            <span>最近扫描 {fmtTime(status?.last_scan_at)}</span>
            <span title="直线拉升、放量突破和跳水依赖短窗历史采样；启动后约 3–6 分钟完成预热">采样 {status?.sample_symbols ?? 0} 只</span>
            {status?.last_error && <span className="text-amber-400">最近错误：{status.last_error}</span>}
          </div>
        )}

        {settings && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-border/40 pt-2 text-[11px]" role="group" aria-label="消息推送事件类型">
            <span className="mr-0.5 text-muted-foreground">推送异动</span>
            {PUSH_EVENT_TYPES.map(([key, label]) => {
              const active = selectedNotifyTypes.includes(key)
              return (
                <button
                  key={key}
                  type="button"
                  aria-pressed={active}
                  title={`${active ? '已开启' : '已关闭'}「${label}」推送；事件列表仍会记录全部异动`}
                  disabled={savingSettings}
                  onClick={() => void saveSettings({ notify_event_types: togglePushType(settings.notify_event_types, key) })}
                  className={`rounded-md border px-2 py-1 text-[11px] transition disabled:opacity-60 ${
                    active
                      ? 'border-primary/60 bg-primary/15 text-primary'
                      : 'border-border/60 text-muted-foreground hover:bg-accent'
                  }`}
                >
                  {label}
                </button>
              )
            })}
            <span className="ml-auto text-[10px] text-muted-foreground">
              {notifySummary} · 只影响推送，事件列表仍记录全部
            </span>
          </div>
        )}

        {settingsOpen && settings && draft && (
          <div className="mt-3 rounded-lg border border-border/50 bg-muted/10 p-3">
            <div className="flex flex-wrap items-baseline gap-2">
              <h3 className="text-[12px] font-semibold">扫描规则</h3>
              <span className="text-[10px] text-muted-foreground">改完点击保存；阈值来自短线经验值，并非收益保证</span>
            </div>
            <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              {([
                ['surge_3m_pct', '直线拉升 · 3分钟 %', 0.5],
                ['surge_5m_pct', '直线拉升 · 5分钟 %', 0.5],
                ['dive_3m_pct', '高台跳水 · 3分钟 %', 0.5],
                ['weak_recover_pct', '弱转强 · 低点回升 %', 0.5],
                ['breakout_min_change_pct', '放量突破 · 当日涨幅 %', 0.5],
                ['breakout_min_vol_ratio', '放量突破 · 量比下限', 0.1],
                ['min_amount_yi', '最低成交额（亿）', 0.1],
                ['resonance_min_count', '板块共振 · 最少只数', 1],
                ['cooldown_minutes', '同股同类型冷却（分钟）', 1],
                ['notify_min_score', '推送最低评分', 1],
                ['max_alerts_per_scan', '单轮最多推送', 1],
              ] as Array<[keyof MovementSettings, string, number]>).map(([key, label, step]) => (
                <label key={key} className="min-w-0 text-[10px] text-muted-foreground">
                  <span className="block truncate">{label}</span>
                  <input
                    type="number"
                    step={step}
                    value={String(draft[key] ?? '')}
                    onChange={e => setDraft(prev => prev ? { ...prev, [key]: Number(e.target.value) } : prev)}
                    className="mt-1 h-7 w-full rounded border border-border/60 bg-background px-2 text-[11px] text-foreground outline-none focus:border-primary/60"
                  />
                </label>
              ))}
            </div>
            <div className="mt-3 flex items-center gap-2">
              <Button size="sm" className="h-7 text-[11px]" disabled={savingSettings} onClick={() => void saveSettings(draft)}>
                {savingSettings ? '保存中…' : '保存规则'}
              </Button>
              <Button variant="ghost" size="sm" className="h-7 text-[11px]" onClick={() => setDraft(settings)}>还原</Button>
            </div>
          </div>
        )}

        {(notice || error) && <div className={`mt-2 text-[11px] ${error ? 'text-red-300' : 'text-amber-300'}`}>{error || notice}</div>}
      </section>

      <section className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        <SummaryCell label={hasActiveFilter ? '筛选后事件' : '今日异动事件'} value={data?.count ?? 0} />
        <SummaryCell label="最近一轮扫描" value={status?.last_scanned ? `${status.last_scanned} 只` : '等待交易时段'} />
        <SummaryCell label="最近候选" value={status?.last_candidates ?? 0} />
        <SummaryCell label="最近推送" value={status?.last_pushed ?? 0} valueClass={status?.last_pushed ? 'text-primary' : ''} />
      </section>

      <section className="card p-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex overflow-hidden rounded border border-border text-[11px]">
            {([
              ['all', '全部'],
              ['watchlist', '自选'],
              ['position', '持仓'],
            ] as Array<[typeof scope, string]>).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setScope(key)}
                className={`px-2 py-1 transition ${scope === key ? 'bg-primary text-primary-foreground' : 'hover:bg-accent'}`}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap gap-1">
            {EVENT_TYPES.map(([key, label]) => (
              <button
                key={key || 'all'}
                type="button"
                onClick={() => setEventType(key)}
                className={`rounded px-2 py-1 text-[11px] transition ${eventType === key ? 'bg-primary text-primary-foreground' : 'border border-border/60 text-muted-foreground hover:bg-accent'}`}
              >
                {label}{data?.counts && key ? ` ${data.counts[key] || 0}` : ''}
              </button>
            ))}
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-2 text-[11px]">
            {data && data.available_dates.length > 0 && (
              <select
                aria-label="选择日期"
                value={date || data.trade_date}
                onChange={e => setDate(e.target.value)}
                className="h-7 rounded border border-border/60 bg-background px-1.5 text-[11px]"
              >
                {data.available_dates.map(item => <option key={item} value={item}>{item}</option>)}
              </select>
            )}
            <button
              type="button"
              aria-pressed={excludeSt}
              disabled={savingSettings}
              title="排除 ST：同时过滤事件列表和消息推送，不改变异动记录"
              onClick={() => void updateExclusions({ exclude_st: !excludeSt })}
              className={`rounded border px-2 py-1 transition disabled:opacity-50 ${excludeSt ? 'border-primary bg-primary/10 text-primary' : 'border-border/60 text-muted-foreground hover:bg-accent'}`}
            >
              排除 ST
            </button>
            <button
              type="button"
              aria-pressed={excludeChiNext}
              disabled={savingSettings}
              title="排除创业板（300/301 开头）：同时过滤事件列表和消息推送"
              onClick={() => void updateExclusions({ exclude_chinext: !excludeChiNext })}
              className={`rounded border px-2 py-1 transition disabled:opacity-50 ${excludeChiNext ? 'border-primary bg-primary/10 text-primary' : 'border-border/60 text-muted-foreground hover:bg-accent'}`}
            >
              排除创业板
            </button>
            <button
              type="button"
              aria-pressed={excludeStar}
              disabled={savingSettings}
              title="排除科创板（688/689 开头）：同时过滤事件列表和消息推送"
              onClick={() => void updateExclusions({ exclude_star: !excludeStar })}
              className={`rounded border px-2 py-1 transition disabled:opacity-50 ${excludeStar ? 'border-primary bg-primary/10 text-primary' : 'border-border/60 text-muted-foreground hover:bg-accent'}`}
            >
              排除科创板
            </button>
            <button
              type="button"
              onClick={() => setUnreadOnly(value => !value)}
              className={`rounded border px-2 py-1 transition ${unreadOnly ? 'border-primary bg-primary/10 text-primary' : 'border-border/60 text-muted-foreground hover:bg-accent'}`}
            >
              只看未读
            </button>
            <button type="button" onClick={() => void markAllRead()} className="text-muted-foreground hover:text-primary">全部已读</button>
          </div>
        </div>
        <div className="mt-1.5 text-[10px] text-muted-foreground">
          {status?.last_summary || '首次扫描前会先积累采样；规则触发后立即显示，分钟 K 确认通过才会推送。'}
          {hasActiveFilter && (excludeSt || excludeChiNext || excludeStar) && (
            <span className="ml-2 text-primary/80">排除项同时应用到列表与消息推送。</span>
          )}
          {hasActiveFilter && <span className="ml-2">范围 / 类型 / 未读筛选只影响当前列表。</span>}
          {data?.leader_tags_date && (
            <span className="ml-2">
              龙头标签：{data.leader_tags_date} 题材版图口径（连板 / 5日领涨 / 24h热榜人气）
            </span>
          )}
        </div>
      </section>

      {loading && !data ? (
        <div className="card py-10 text-center text-[12px] text-muted-foreground">正在读取盘中异动…</div>
      ) : events.length === 0 ? (
        <div className="card px-4 py-10 text-center text-[12px] leading-6 text-muted-foreground">
          {hasActiveFilter ? (
            <>
              <div>当前筛选条件下没有事件{exclusionText ? `（已开启：${exclusionText}）` : ''}。</div>
              <button type="button" onClick={clearFilters} className="mt-2 text-primary hover:underline">清除筛选，查看全部</button>
            </>
          ) : !settings?.enabled
            ? '自动扫描已暂停；打开上方「自动扫描」或点击「立即扫描」开始监控。'
            : trading
              ? '正在扫描全市场；达到阈值的直线拉升、弱转强、放量突破或板块共振会出现在这里。'
              : '当前为非交易时段；下一交易日 9:30 后自动扫描。事件会保存到当天历史，盘中再回来即可看到。'}
        </div>
      ) : (
        <div className="space-y-2">
          {events.map(event => {
            const m = event.metrics || {}
            const show3m = m.kline_change_3m_pct ?? m.change_3m_pct
            const showVol = m.kline_volume_ratio ?? m.volume_ratio_window
            const isRisk = event.direction === 'risk'
            const eventDate = event.trade_date || data?.trade_date
            return (
              <article
                key={event.id}
                className={`card p-3 transition ${event.is_read ? 'opacity-75' : ''} ${isRisk ? 'border-emerald-500/25' : ''}`}
              >
                <div className="flex flex-col gap-3 md:flex-row md:items-stretch">
                  <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-start gap-x-2 gap-y-1.5">
                  <span className="mt-0.5 shrink-0 font-mono text-[11px] text-muted-foreground">{event.time || '—'}</span>
                  <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium ${EVENT_TONE[event.event_type] || 'border-border text-muted-foreground'}`}>
                    {event.event_label}
                  </span>
                  {event.in_position && <span className="rounded bg-rose-500/15 px-1.5 py-0.5 text-[10px] text-rose-300">持仓</span>}
                  {event.in_watchlist && <Star className="mt-0.5 h-3 w-3 fill-amber-400 text-amber-400" />}
                  <button type="button" onClick={() => setModal({ open: true, symbol: event.symbol, name: event.name })} className="text-left">
                    <span className="text-[14px] font-semibold hover:text-primary hover:underline">{event.name}</span>
                    <span className="ml-1.5 font-mono text-[11px] text-muted-foreground">{event.symbol}</span>
                  </button>
                  <LeaderTags tags={event.leader_tags} className="mt-0.5" />
                  {event.sector && <span className="rounded bg-accent/70 px-1.5 py-0.5 text-[10px] text-muted-foreground">{event.sector}</span>}
                  <span className="ml-auto flex shrink-0 items-baseline gap-1.5 tabular-nums">
                    <span className="text-[13px] font-semibold">{event.price != null ? Number(event.price).toFixed(2) : '—'}</span>
                    <span className={`text-[12px] font-medium ${tone(event.change_pct)}`}>{pct(event.change_pct)}</span>
                  </span>
                </div>

                <div className="mt-1.5 flex flex-wrap items-baseline gap-x-2 gap-y-1">
                  <span className="text-[12px] font-medium text-foreground/90">{event.title}</span>
                  <span className="text-[10px] text-muted-foreground">评分 {event.score ?? '—'}</span>
                  <span className={`text-[10px] ${event.confirmed ? 'text-emerald-400' : 'text-amber-400'}`}>{event.confirmed ? '分钟 K 已确认' : '待分钟 K 确认'}</span>
                  {event.notified && <span className="text-[10px] text-primary">已推送</span>}
                  {event.notify_error && <span className="text-[10px] text-amber-400">未推送：{event.notify_error}</span>}
                </div>
                {event.summary && <p className="mt-1 line-clamp-2 text-[11px] leading-5 text-muted-foreground">{event.summary}</p>}
                <div className="mt-1.5 flex flex-wrap items-center gap-1 text-[10px] text-muted-foreground">
                  {show3m != null && <span className="rounded bg-accent/60 px-1.5 py-0.5">短窗 {Number(show3m) > 0 ? '+' : ''}{fmtNum(show3m)}%</span>}
                  {showVol != null && <span className="rounded bg-accent/60 px-1.5 py-0.5">量比 {fmtNum(showVol)}x</span>}
                  {event.amount_yi != null && <span className="rounded bg-accent/60 px-1.5 py-0.5">成交 {fmtNum(event.amount_yi, 1)} 亿</span>}
                  {event.event_type === 'sector_resonance' && m.member_count != null && <span className="rounded bg-violet-500/10 px-1.5 py-0.5 text-violet-300">{m.member_count} 只共振 · 占比 {fmtNum(m.member_ratio_pct, 1)}%</span>}
                  {event.kline_note && <span>{event.kline_note}</span>}
                </div>

                <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-border/30 pt-2">
                  <button
                    type="button"
                    disabled={busyId === event.id}
                    onClick={() => void eventAction(event, 'track')}
                    className="inline-flex items-center gap-1 rounded border border-border/60 px-2 py-1 text-[10px] text-muted-foreground transition hover:bg-accent hover:text-foreground disabled:opacity-50"
                  >
                    <Plus className="h-3 w-3" />加入候选跟踪
                  </button>
                  <button
                    type="button"
                    disabled={busyId === event.id}
                    onClick={() => void eventAction(event, 'analyze')}
                    className="inline-flex items-center gap-1 rounded border border-primary/40 px-2 py-1 text-[10px] text-primary transition hover:bg-primary/10 disabled:opacity-50"
                  >
                    <Bot className="h-3 w-3" />盘中 Agent 深挖
                  </button>
                  <button
                    type="button"
                    disabled={busyId === event.id}
                    onClick={() => void eventAction(event, 'read')}
                    className="ml-auto inline-flex items-center gap-1 rounded px-2 py-1 text-[10px] text-muted-foreground transition hover:bg-accent disabled:opacity-50"
                  >
                    {event.is_read ? <Check className="h-3 w-3" /> : <Zap className="h-3 w-3" />}
                    {event.is_read ? '已读' : '标为已读'}
                  </button>
                  <button
                    type="button"
                    disabled={busyId === event.id}
                    onClick={() => void eventAction(event, 'mute')}
                    className={`inline-flex items-center gap-1 rounded px-2 py-1 text-[10px] transition hover:bg-accent disabled:opacity-50 ${event.is_muted ? 'text-amber-300' : 'text-muted-foreground'}`}
                    title="静音只影响该条事件，不再推送；记录仍保留"
                  >
                    {event.is_muted ? <AlertTriangle className="h-3 w-3" /> : <Bell className="h-3 w-3" />}
                    {event.is_muted ? '已静音' : '静音此条'}
                  </button>
                </div>
                  </div>
                  <div className="w-full shrink-0 self-stretch md:w-[300px] lg:w-[316px]">
                    <div className="h-full rounded-lg border border-border/40 bg-background/25 p-2">
                      <MovementIntradayChart event={event} date={eventDate} trading={trading} />
                    </div>
                  </div>
                </div>
              </article>
            )
          })}
        </div>
      )}

      <StockInsightModal
        open={modal.open}
        onOpenChange={open => setModal(prev => ({ ...prev, open }))}
        symbol={modal.symbol}
        market="CN"
        stockName={modal.name}
      />
    </div>
  )
}
