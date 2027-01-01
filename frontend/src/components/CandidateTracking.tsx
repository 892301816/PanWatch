import { useEffect, useMemo, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { Archive, BellRing, ChevronRight, RefreshCw, Settings2, X } from 'lucide-react'
import {
  fetchAPI,
  operationPlansApi,
  screenerApi,
  type IntradaySupport,
  type OperationPlan,
  type WatchDecisionBoard,
  type WatchDecisionItem,
  type WatchTrackItem,
} from '@panwatch/api'
import IntradayMini, { todayStr } from './IntradayMini'
import { inDecisionWindow } from './candidateTrackingTime'
import {
  actionEntries,
  fmtPct,
  fmtPrice,
  resultRecap,
  statusOf,
  tabForStatus,
  type ActionEntry,
  type TrackingAction,
  type TrackingTab,
} from './candidateTrackingModel'
import './candidate-desk.css'
import './candidate-tracking.css'

type Props = {
  items: WatchTrackItem[]
  busy: string | null
  loading: boolean
  failed: boolean
  watchlist: Set<string>
  reload: () => Promise<void>
  openCandidate: (item: WatchTrackItem) => void
  openStock: (item: WatchTrackItem) => void
  addStock: (item: WatchTrackItem) => void
  change: (item: WatchTrackItem) => void
}

type Automation = {
  auto_plan: boolean
  auto_alert: boolean
  intraday: boolean
  plan_mode: 'candidate' | 'operation_plan'
}

type AlertItem = {
  id: number
  symbol: string
  name: string
  label: string
  signal: string
  reason?: string
  created_at: string
  plan_id?: number
  phase?: string
}

type PlanAlertRule = {
  id: number
  name: string
  enabled: boolean
  condition_group: { op: string; items: Array<{ type: string; op: string; value: unknown }> }
  source_label?: string
  source_plan_id?: number
}

const TABS: Array<{ id: TrackingTab; label: string }> = [
  { id: 'live', label: '今日盘中' },
  { id: 'waiting', label: '待观察' },
  { id: 'result', label: '已出结果' },
  { id: 'archive', label: '已归档' },
]

function formatTime(value?: string | null) {
  if (!value) return ''
  if (value.includes(':')) return value
  return value.match(/.{2}/g)?.join(':') || value
}

function fmtSeal(value?: string | null) {
  if (!value) return '--'
  const digits = value.replace(/[^0-9]/g, '')
  if (digits.length >= 6) return `${digits.slice(0, 2)}:${digits.slice(2, 4)}:${digits.slice(4, 6)}`
  return formatTime(value) || '--'
}

function metricNumber(value: unknown): number | null {
  if (value == null || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function toggleId(set: Set<number>, id: number): Set<number> {
  const next = new Set(set)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  return next
}

function prefersReducedMotion() {
  return typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

function badgeFor(item: WatchTrackItem, decision?: WatchDecisionItem) {
  const verdict = decision?.verdict || ''
  if (verdict === '封板确认' || verdict === '排队') return { label: '封板', kind: 'sealed' }
  if (verdict === '炸板') return { label: '炸板', kind: 'broken' }
  if (verdict === '承接差' || verdict === '承接偏弱' || verdict === '放弃') return { label: verdict, kind: 'risk' }
  if (verdict === '可打，看承接' || verdict === '等回封' || verdict === '等弱转强' || verdict === '弱转强买点') {
    return { label: verdict, kind: 'watch' }
  }
  const latest = item.latest?.label || ''
  if (latest.includes('涨停') && !latest.includes('离开') && !latest.includes('未')) return { label: '封板', kind: 'sealed' }
  if (latest.includes('离开') && latest.includes('涨停')) return { label: '炸板', kind: 'broken' }
  if (latest) return { label: latest, kind: 'muted' }
  return { label: '盘中观察', kind: 'muted' }
}

function cardTone(item: WatchTrackItem, action: TrackingAction) {
  if (item.support) return `ct-tone-${item.support.level}`
  if (action.tone === 'risk') return 'ct-tone-poor'
  if (action.tone === 'hold') return 'ct-tone-strong'
  return 'ct-tone-neutral'
}

function toolsAvailable(item: WatchTrackItem) {
  return !item.archived || Boolean(item.ai_view || item.plan_id)
}

function evidenceAvailable(item: WatchTrackItem, decision?: WatchDecisionItem) {
  return Boolean(item.support || decision)
}

export default function CandidateTracking({
  items,
  busy,
  loading,
  failed,
  watchlist,
  reload,
  openCandidate,
  openStock,
  addStock,
  change,
}: Props) {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [reviewing, setReviewing] = useState<number | null>(null)
  const [reviewError, setReviewError] = useState('')
  const [automation, setAutomation] = useState<Automation | null>(null)
  const [automationBusy, setAutomationBusy] = useState(false)
  const [testingAlert, setTestingAlert] = useState(false)
  const [aiRunning, setAiRunning] = useState(false)
  const [decision, setDecision] = useState<WatchDecisionBoard | null>(null)
  const [planning, setPlanning] = useState<number | null>(null)
  const [alerts, setAlerts] = useState<AlertItem[]>([])
  const [planOpen, setPlanOpen] = useState(false)
  const [planLoading, setPlanLoading] = useState(false)
  const [planDetail, setPlanDetail] = useState<OperationPlan | null>(null)
  const [planRemarks, setPlanRemarks] = useState('')
  const [planStatus, setPlanStatus] = useState('pending')
  const [planBusy, setPlanBusy] = useState(false)
  const [planAlerts, setPlanAlerts] = useState<PlanAlertRule[]>([])
  const [tabChoice, setTabChoice] = useState<TrackingTab | null>(null)
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set())
  const [toolsOpen, setToolsOpen] = useState<Set<number>>(() => new Set())
  const [flashId, setFlashId] = useState<number | null>(null)

  async function loadDecision() {
    try {
      setDecision(await screenerApi.watchDecisionBoard())
    } catch {
      /* 非交易时段或接口异常时保持旧数据 */
    }
  }

  async function refreshAlerts() {
    try {
      const res = await screenerApi.watchAlerts()
      setAlerts(res.items)
    } catch {
      /* 提醒拉取失败不阻塞页面 */
    }
  }

  async function testAlert() {
    if (testingAlert) return
    setTestingAlert(true)
    setReviewError('')
    try {
      await screenerApi.testCandidateAlert()
      await refreshAlerts()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '测试提醒生成失败')
    } finally {
      setTestingAlert(false)
    }
  }

  async function runDecisionAi() {
    if (aiRunning) return
    setAiRunning(true)
    setReviewError('')
    try {
      await screenerApi.watchDecisionAi()
      await loadDecision()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : 'AI 复核失败')
    } finally {
      setAiRunning(false)
    }
  }

  async function toggleAutomation(key: 'auto_plan' | 'auto_alert' | 'intraday') {
    if (!automation || automationBusy) return
    setAutomationBusy(true)
    setReviewError('')
    try {
      setAutomation(await screenerApi.updateWatchAutomation({ [key]: !automation[key] }))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '自动化开关保存失败')
    } finally {
      setAutomationBusy(false)
    }
  }

  async function updatePlanMode(mode: 'candidate' | 'operation_plan') {
    if (!automation || automationBusy) return
    setAutomationBusy(true)
    setReviewError('')
    try {
      setAutomation(await screenerApi.updateWatchAutomation({ plan_mode: mode }))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '跟踪方案保存失败')
    } finally {
      setAutomationBusy(false)
    }
  }

  async function openPlan(id: number) {
    setPlanOpen(true)
    setPlanLoading(true)
    setPlanDetail(null)
    setReviewError('')
    try {
      const [plan, rules] = await Promise.all([
        operationPlansApi.get(id),
        fetchAPI<PlanAlertRule[]>('/price-alerts'),
      ])
      setPlanDetail(plan)
      setPlanRemarks(plan.remarks || '')
      setPlanStatus(plan.status || 'pending')
      setPlanAlerts(rules.filter(rule => rule.source_plan_id === id))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '读取操作计划失败')
      setPlanOpen(false)
    } finally {
      setPlanLoading(false)
    }
  }

  async function savePlan() {
    if (!planDetail) return
    setPlanBusy(true)
    setReviewError('')
    try {
      const next = await operationPlansApi.setStatus(planDetail.id, planStatus, planRemarks)
      setPlanDetail(next)
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '计划保存失败')
    } finally {
      setPlanBusy(false)
    }
  }

  async function togglePlanAlert(ruleId: number, enabled: boolean) {
    try {
      await fetchAPI(`/price-alerts/${ruleId}/toggle`, { method: 'POST', body: JSON.stringify({ enabled }) })
      setPlanAlerts(prev => prev.map(rule => rule.id === ruleId ? { ...rule, enabled } : rule))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '提醒开关保存失败')
    }
  }

  async function updatePlanAlert(
    ruleId: number,
    condition: { op: string; items: Array<{ type: string; op: string; value: unknown }> },
  ) {
    try {
      await fetchAPI(`/price-alerts/${ruleId}`, { method: 'PUT', body: JSON.stringify({ condition_group: condition }) })
      setPlanAlerts(prev => prev.map(rule => rule.id === ruleId ? { ...rule, condition_group: condition } : rule))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '提醒条件保存失败')
    }
  }

  async function deletePlanAlert(ruleId: number) {
    try {
      await fetchAPI(`/price-alerts/${ruleId}`, { method: 'DELETE' })
      setPlanAlerts(prev => prev.filter(rule => rule.id !== ruleId))
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '提醒删除失败')
    }
  }

  async function makePlan(item: WatchTrackItem) {
    setReviewError('')
    setPlanning(item.id)
    try {
      await screenerApi.generateWatchPlan(item.id)
      await reload()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : '操作计划生成失败')
    } finally {
      setPlanning(null)
    }
  }

  async function review(id: number) {
    setReviewError('')
    setReviewing(id)
    try {
      await screenerApi.analyzeWatch(id)
      await reload()
    } catch (error) {
      setReviewError(error instanceof Error ? error.message : 'AI 研判失败')
    } finally {
      setReviewing(null)
    }
  }

  function toggleExpanded(id: number) {
    setExpanded(prev => toggleId(prev, id))
  }

  function toggleTools(id: number) {
    setToolsOpen(prev => toggleId(prev, id))
  }

  function focusCard(item: WatchTrackItem) {
    setTabChoice(tabForStatus(statusOf(item)))
    setExpanded(prev => new Set(prev).add(item.id))
    setFlashId(item.id)
    window.setTimeout(() => {
      document.getElementById(`ct-card-${item.id}`)?.scrollIntoView({
        behavior: prefersReducedMotion() ? 'auto' : 'smooth',
        block: 'center',
      })
    }, 80)
  }

  function handleTabKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>, index: number) {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    let next = index
    if (event.key === 'ArrowRight') next = (index + 1) % TABS.length
    if (event.key === 'ArrowLeft') next = (index - 1 + TABS.length) % TABS.length
    if (event.key === 'Home') next = 0
    if (event.key === 'End') next = TABS.length - 1
    const id = TABS[next].id
    setTabChoice(id)
    window.requestAnimationFrame(() => document.getElementById(`ct-tab-${id}`)?.focus())
  }

  useEffect(() => {
    screenerApi.watchAutomation().then(setAutomation).catch(() => {})
    void refreshAlerts()
    void loadDecision()
    const decisionTimer = window.setInterval(() => {
      if (!document.hidden && inDecisionWindow()) void loadDecision()
    }, 30000)
    const alertTimer = window.setInterval(() => {
      if (!document.hidden) void refreshAlerts()
    }, 60000)
    return () => {
      window.clearInterval(decisionTimer)
      window.clearInterval(alertTimer)
    }
  }, [])

  useEffect(() => {
    if (flashId == null) return
    const timer = window.setTimeout(() => setFlashId(null), 1200)
    return () => window.clearTimeout(timer)
  }, [flashId])

  const decisionBySymbol = useMemo(
    () => new Map((decision?.items || []).map(item => [item.symbol, item])),
    [decision],
  )
  const orderedEntries = useMemo(() => actionEntries(items, decision), [items, decision])
  const liveEntries = useMemo(() => orderedEntries.filter(entry => statusOf(entry.item) === 'live'), [orderedEntries])
  const waitingEntries = useMemo(() => orderedEntries.filter(entry => statusOf(entry.item) === 'waiting'), [orderedEntries])
  const queueEntries = useMemo(() => orderedEntries.slice(0, 4), [orderedEntries])
  const resultItems = useMemo(
    () => items.filter(item => statusOf(item) === 'result').sort((a, b) => b.trade_date.localeCompare(a.trade_date) || b.id - a.id),
    [items],
  )
  const archivedItems = useMemo(
    () => items.filter(item => statusOf(item) === 'archived').sort((a, b) => b.trade_date.localeCompare(a.trade_date) || b.id - a.id),
    [items],
  )
  const tabCounts: Record<TrackingTab, number> = {
    live: liveEntries.length,
    waiting: waitingEntries.length,
    result: resultItems.length,
    archive: archivedItems.length,
  }
  const defaultTab: TrackingTab = tabCounts.live > 0
    ? 'live'
    : tabCounts.waiting > 0
      ? 'waiting'
      : tabCounts.result > 0
        ? 'result'
        : tabCounts.archive > 0
          ? 'archive'
          : 'live'
  const activeTab = tabChoice ?? defaultTab
  const todayShanghai = todayStr()

  function renderSupportBlock(support: IntradaySupport) {
    const flag = support.sealed ? '封板' : support.risk_flags.includes('below_vwap') ? '均价下方' : ''
    return (
      <div className={`ct-support is-${support.level}`}>
        <div className="ct-support-head">
          <span className="ct-support-label">分时承接</span>
          <strong className="ct-support-grade">{support.label}</strong>
          <span className="ct-support-score">{support.score}<small>/100</small></span>
          {flag && <span className="ct-support-flag">{flag}</span>}
        </div>
        <div className="ct-meter" role="img" aria-label={`分时承接 ${support.score} 分，${support.label}`}>
          <span style={{ width: `${Math.max(0, Math.min(100, support.score))}%` }} />
        </div>
        <p className="ct-support-summary">{support.summary}</p>
      </div>
    )
  }

  function renderSupportLevels(support: IntradaySupport) {
    const drawdown = metricNumber(support.metrics.drawdown_pct)
    return (
      <div className="ct-levels-row">
        <span className="ct-level"><i>分时均价</i><b>{fmtPrice(support.levels.vwap)}</b></span>
        <span className="ct-level"><i>开盘</i><b>{fmtPrice(support.levels.open)}</b></span>
        <span className="ct-level"><i>近20分低点</i><b>{fmtPrice(support.levels.recent_low)}</b></span>
        <span className="ct-level"><i>日内高点</i><b>{fmtPrice(support.levels.high)}</b></span>
        <span className="ct-level-delta">
          {support.sealed ? '封板 · 未开板' : drawdown != null ? `距高点 ${fmtPct(drawdown)}` : ''}
        </span>
      </div>
    )
  }

  function renderEvidence(item: WatchTrackItem, decisionItem?: WatchDecisionItem) {
    const support = item.support
    if (!support && !decisionItem) return null
    return (
      <div className="ct-evidence">
        {support && (
          <>
            <div className="ct-evidence-grid">
              <div>
                <h4>评分拆解 <small>五项加权 · 满分 100</small></h4>
                {support.factors.map(factor => (
                  <div className="ct-factor-row" key={factor.key} title={factor.detail}>
                    <span>{factor.label}</span>
                    <span className="ct-factor-bar" aria-hidden="true">
                      <span style={{ width: `${Math.max(0, Math.min(100, factor.score))}%` }} />
                    </span>
                    <b>{Math.round(factor.score)}</b>
                  </div>
                ))}
                {support.score_cap != null && support.raw_score != null && support.raw_score > support.score && (
                  <p className="ct-evidence-note">基础分 {support.raw_score}，按当日跌幅封顶为 {support.score_cap}。</p>
                )}
              </div>
              <div>
                <h4>关键依据</h4>
                <ul>
                  {support.reasons.map((reason, index) => <li key={index}>{reason}</li>)}
                </ul>
              </div>
            </div>
            <div className="ct-discipline">
              <strong>纪律参考</strong>
              <p>{support.hint}</p>
            </div>
          </>
        )}
        {decisionItem && (
          <div className="ct-decision-box">
            <div className="ct-decision-head">
              <span>决策数据</span>
              <small>{decisionItem.phase}</small>
            </div>
            <div className="ct-decision-grid">
              <span><i>竞价</i><b>{fmtPct(decisionItem.auction_pct)}</b></span>
              <span><i>开盘</i><b>{fmtPct(decisionItem.open_pct)}</b></span>
              <span><i>现价</i><b>{fmtPct(decisionItem.pct)}</b></span>
              <span><i>量能</i><b>{decisionItem.volume_frac > 0 ? `${Math.round(decisionItem.volume_frac * 100)}%` : '--'}</b></span>
              <span><i>首封</i><b>{fmtSeal(decisionItem.first_seal)}</b></span>
              <span><i>开板</i><b>{decisionItem.break_count ?? 0}</b></span>
              <span><i>规则结论</i><b>{decisionItem.verdict || '--'}</b></span>
            </div>
            {decisionItem.ai_verdict && (
              <div className="ct-ai-line">
                AI：<b>{decisionItem.ai_verdict}</b>
                {decisionItem.ai_reason ? ` ${decisionItem.ai_reason}` : ''}
              </div>
            )}
          </div>
        )}
        {support && (
          <p className="ct-evidence-note">规则提示，不构成投资建议；盘中实时变化，请结合盘口与自身纪律判断。</p>
        )}
      </div>
    )
  }

  function renderTools(item: WatchTrackItem) {
    const hasPlan = Boolean(item.plan_id)
    const hasAi = Boolean(item.ai_view)
    return (
      <div className="ct-tools">
        <div className="ct-tool-card">
          <div className="ct-tool-head">
            操作计划{hasPlan && item.plan_alert_count ? ` · 提醒 ${item.plan_alert_count} 条` : ''}
          </div>
          {hasPlan ? (
            <>
              <p className="ct-tool-text">{item.plan_summary || '计划已生成'}</p>
              <div className="ct-tool-actions">
                <button type="button" className="ct-btn ct-btn-secondary" onClick={() => void openPlan(item.plan_id!)}>
                  查看 / 编辑计划
                </button>
                <button
                  type="button"
                  className="ct-btn ct-btn-secondary"
                  disabled={planning !== null}
                  onClick={() => void makePlan(item)}
                >
                  {planning === item.id ? '生成中…' : '重新生成'}
                </button>
              </div>
            </>
          ) : hasAi ? (
            <button
              type="button"
              className="ct-btn ct-btn-secondary"
              disabled={planning !== null}
              onClick={() => void makePlan(item)}
            >
              {planning === item.id ? '生成中…' : '生成操作计划'}
            </button>
          ) : (
            <p className="ct-tool-text">先完成个股 AI 研判，再生成操作计划。</p>
          )}
        </div>
        <div className="ct-tool-card">
          <div className="ct-tool-head">个股 AI 研判</div>
          {hasAi ? (
            <p className="ct-ai-view">{item.ai_view}</p>
          ) : (
            <button
              type="button"
              className="ct-btn ct-btn-secondary"
              disabled={reviewing !== null}
              onClick={() => void review(item.id)}
            >
              {reviewing === item.id ? '研判中…' : '开始研判'}
            </button>
          )}
        </div>
        {!item.archived && (
          <div className="ct-tool-card">
            <div className="ct-tool-head">自选</div>
            <button
              type="button"
              className="ct-btn ct-btn-secondary"
              disabled={watchlist.has(item.symbol) || busy !== null}
              onClick={() => addStock(item)}
            >
              {watchlist.has(item.symbol) ? '已在自选' : '加入自选'}
            </button>
          </div>
        )}
      </div>
    )
  }

  function renderLiveCard(entry: ActionEntry, ordinal: number) {
    const { item, action } = entry
    const support = item.support
    const decisionItem = decisionBySymbol.get(item.symbol)
    const badge = badgeFor(item, decisionItem)
    const price = metricNumber(support?.metrics.price)
    const pct = item.latest?.pct ?? null
    const evidenceOpen = expanded.has(item.id)
    const toolsIsOpen = toolsOpen.has(item.id)
    const canExpandEvidence = evidenceAvailable(item, decisionItem)
    const canOpenTools = toolsAvailable(item)
    const chartDate = item.observation_date && item.observation_date <= todayShanghai ? item.observation_date : undefined
    const tone = cardTone(item, action)
    return (
      <article
        key={item.id}
        id={`ct-card-${item.id}`}
        className={`ct-card ${tone} ${evidenceOpen ? 'is-open' : ''} ${flashId === item.id ? 'is-flash' : ''}`}
      >
        <div className="ct-card-top">
          <div className="ct-identity">
            <span className="ct-priority" title="风险优先排序">{`P${ordinal}`}</span>
            <div className="ct-identity-main">
              <div className="ct-name-line">
                <button type="button" className="ct-name-btn" onClick={() => openStock(item)} title="打开个股概览">
                  {item.name}
                </button>
                <span className="ct-code">{item.symbol}</span>
                <span className="ct-inline-tag">{item.source_label || item.source || '跟踪'}</span>
              </div>
              <div className="ct-meta-line">
                {item.theme && <span>{item.theme}</span>}
                {item.level ? <span>{item.level} 连板</span> : null}
                <span>{item.trade_date} 入池 → {item.observation_date || '待定'} 观察</span>
              </div>
            </div>
          </div>
          <div className="ct-quote">
            <span className={`ct-status-pill is-${badge.kind}`}>{badge.label}</span>
            {price != null && <b>{fmtPrice(price)}</b>}
            {pct != null && (
              <span className={`ct-pct ${pct > 0 ? 'is-up' : pct < 0 ? 'is-down' : ''}`}>{fmtPct(pct)}</span>
            )}
          </div>
        </div>

        <div className={`ct-next-action is-${action.tone}${action.sealed ? ' is-sealed' : ''}`}>
          <span className="ct-next-mark" aria-hidden="true">
            {action.tone === 'risk' ? '!' : action.tone === 'hold' ? '✓' : '→'}
          </span>
          <div>
            <div className="ct-next-label">接下来 <b>{action.title}</b></div>
            <p className="ct-next-copy">{action.copy}</p>
          </div>
        </div>

        <div className="ct-metrics-row">
          {support ? renderSupportBlock(support) : (
            <div className="ct-support-pending">
              <span>分时承接</span>
              <strong>等待分钟数据</strong>
              <p>分钟数据不足 5 根时不出分；先按上面的规则结论观察。</p>
            </div>
          )}
          {chartDate !== undefined && (
            <div className="ct-chart">
              <IntradayMini
                symbol={item.symbol}
                date={chartDate}
                showPattern
                compact
                onOpen={() => openStock(item)}
              />
            </div>
          )}
        </div>

        {support && renderSupportLevels(support)}

        <div className="ct-card-actions">
          <button type="button" className="ct-btn ct-btn-primary" onClick={() => openStock(item)}>
            打开分时
          </button>
          {canExpandEvidence && (
            <button
              type="button"
              className="ct-btn ct-btn-secondary"
              aria-expanded={evidenceOpen}
              aria-controls={evidenceOpen ? `ct-evidence-${item.id}` : undefined}
              onClick={() => toggleExpanded(item.id)}
            >
              {evidenceOpen ? '收起依据' : '展开依据'}
            </button>
          )}
          <span className="ct-action-spacer" />
          {canOpenTools && (
            <button
              type="button"
              className="ct-link-btn"
              aria-expanded={toolsIsOpen}
              aria-controls={toolsIsOpen ? `ct-tools-${item.id}` : undefined}
              onClick={() => toggleTools(item.id)}
            >
              计划与提醒{item.plan_alert_count ? ` ${item.plan_alert_count}` : ''}
            </button>
          )}
          {item.has_candidate && (
            <button type="button" className="ct-link-btn" onClick={() => openCandidate(item)}>回到对照</button>
          )}
          {!watchlist.has(item.symbol) && (
            <button type="button" className="ct-link-btn" disabled={busy !== null} onClick={() => addStock(item)}>
              加入自选
            </button>
          )}
          <button type="button" className="ct-link-btn" disabled={busy !== null} onClick={() => change(item)}>
            归档
          </button>
        </div>

        {canExpandEvidence && evidenceOpen && (
          <div id={`ct-evidence-${item.id}`}>{renderEvidence(item, decisionItem)}</div>
        )}
        {canOpenTools && toolsIsOpen && <div id={`ct-tools-${item.id}`}>{renderTools(item)}</div>}
      </article>
    )
  }

  function renderWaitingCard(entry: ActionEntry) {
    const { item } = entry
    const toolsIsOpen = toolsOpen.has(item.id)
    const canOpenTools = toolsAvailable(item)
    return (
      <article
        key={item.id}
        id={`ct-card-${item.id}`}
        className={`ct-card ct-waiting-card ct-tone-neutral ${flashId === item.id ? 'is-flash' : ''}`}
      >
        <div className="ct-card-top">
          <div className="ct-identity">
            <span className="ct-priority" title="等待观察日">待</span>
            <div className="ct-identity-main">
              <div className="ct-name-line">
                <button type="button" className="ct-name-btn" onClick={() => openStock(item)} title="打开个股概览">
                  {item.name}
                </button>
                <span className="ct-code">{item.symbol}</span>
                <span className="ct-inline-tag">{item.source_label || item.source || '候选池'}</span>
              </div>
              <div className="ct-meta-line">
                {item.theme && <span>{item.theme}</span>}
                {item.level ? <span>{item.level} 连板</span> : null}
                <span>{item.trade_date} 入池 → {item.observation_date || '下一交易日'} 观察</span>
              </div>
            </div>
          </div>
          <span className="ct-waiting-status">等待竞价</span>
        </div>

        <div className="ct-stage-line" aria-label="跟踪阶段">
          <div className="ct-stage is-current">
            <span className="ct-stage-name"><span className="ct-stage-dot" aria-hidden="true" />竞价</span>
            <small>9:15–9:25 · 等待</small>
          </div>
          <div className="ct-stage">
            <span className="ct-stage-name"><span className="ct-stage-dot" aria-hidden="true" />承接</span>
            <small>9:30 开盘后评分</small>
          </div>
          <div className="ct-stage">
            <span className="ct-stage-name"><span className="ct-stage-dot" aria-hidden="true" />结果</span>
            <small>收盘后复盘</small>
          </div>
        </div>

        <div className="ct-waiting-note">
          <span className="ct-next-label">现在 <b>不判断承接</b></span>
          <p>观察日 {item.observation_date || '下一交易日'} 9:15 开始自动跟踪；有分钟数据后再判断承接，不用旧分时凑分。</p>
        </div>

        <div className="ct-card-actions">
          {item.has_candidate ? (
            <button type="button" className="ct-btn ct-btn-primary" onClick={() => openCandidate(item)}>
              回到候选对照
            </button>
          ) : (
            <button type="button" className="ct-btn ct-btn-primary" onClick={() => openStock(item)}>
              打开个股
            </button>
          )}
          <span className="ct-action-spacer" />
          {canOpenTools && (
            <button
              type="button"
              className="ct-link-btn"
              aria-expanded={toolsIsOpen}
              aria-controls={toolsIsOpen ? `ct-tools-${item.id}` : undefined}
              onClick={() => toggleTools(item.id)}
            >
              计划与提醒
            </button>
          )}
          {!watchlist.has(item.symbol) && (
            <button type="button" className="ct-link-btn" disabled={busy !== null} onClick={() => addStock(item)}>
              加入自选
            </button>
          )}
          <button type="button" className="ct-link-btn" disabled={busy !== null} onClick={() => change(item)}>
            归档
          </button>
        </div>

        {canOpenTools && toolsIsOpen && <div id={`ct-tools-${item.id}`}>{renderTools(item)}</div>}
      </article>
    )
  }

  function renderResultCard(item: WatchTrackItem, archived: boolean) {
    const recap = resultRecap(item)
    const toolsIsOpen = toolsOpen.has(item.id)
    const canOpenTools = toolsAvailable(item)
    return (
      <article
        key={item.id}
        id={`ct-card-${item.id}`}
        className={`ct-card ct-result-card ct-tone-${recap.win ? 'win' : 'miss'} ${archived ? 'ct-archived-card' : ''} ${flashId === item.id ? 'is-flash' : ''}`}
      >
        <div className="ct-card-top">
          <div className="ct-identity">
            <span className="ct-priority" title={archived ? '已归档' : '复盘'}>{archived ? '归档' : '复盘'}</span>
            <div className="ct-identity-main">
              <div className="ct-name-line">
                <button type="button" className="ct-name-btn" onClick={() => openStock(item)} title="打开个股概览">
                  {item.name}
                </button>
                <span className="ct-code">{item.symbol}</span>
                <span className="ct-inline-tag">{item.source_label || item.source || '跟踪'}</span>
              </div>
              <div className="ct-meta-line">
                {item.theme && <span>{item.theme}</span>}
                {item.level ? <span>{item.level} 连板</span> : null}
                <span>{item.trade_date} 入池 → {item.observation_date || '待定'} 观察</span>
              </div>
            </div>
          </div>
        </div>

        <div className={`ct-result-band ${recap.win ? 'is-win' : 'is-miss'}`}>
          <span className="ct-result-label">{recap.outcome}</span>
          {recap.pct != null && (
            <span className={`ct-result-pct ${recap.pct > 0 ? 'is-up' : recap.pct < 0 ? 'is-down' : ''}`}>{fmtPct(recap.pct)}</span>
          )}
          {recap.time && <span className="ct-result-time">{formatTime(recap.time)}</span>}
          {recap.judgement && (
            <>
              <span className="ct-result-divider" aria-hidden="true" />
              <span className="ct-result-judge">当时判断：AI {recap.judgement}</span>
            </>
          )}
        </div>

        {item.support && (
          <div className={`ct-result-support is-${item.support.level}`}>
            <span className="ct-result-support-label">分时承接</span>
            <strong>{item.support.label}</strong>
            <span className="ct-result-support-score">
              {item.support.score}<small>/100</small>
            </span>
            <span className="ct-result-support-summary">{item.support.summary}</span>
          </div>
        )}

        <div className="ct-review-grid">
          <div className="ct-review-block">
            <span className="ct-review-label">当初为什么买</span>
            <p>{recap.why}</p>
          </div>
          <div className="ct-review-block">
            <span className="ct-review-label">结果之后，下次怎么做</span>
            <p>{recap.next}</p>
          </div>
        </div>

        <div className="ct-card-actions">
          <button type="button" className="ct-btn ct-btn-primary" onClick={() => openStock(item)}>
            {archived ? '打开个股' : '打开分时复盘'}
          </button>
          {canOpenTools && (
            <button
              type="button"
              className="ct-btn ct-btn-secondary"
              aria-expanded={toolsIsOpen}
              aria-controls={toolsIsOpen ? `ct-tools-${item.id}` : undefined}
              onClick={() => toggleTools(item.id)}
            >
              {toolsIsOpen ? '收起详情' : '展开详情'}
            </button>
          )}
          <span className="ct-action-spacer" />
          {!archived && item.has_candidate && (
            <button type="button" className="ct-link-btn" onClick={() => openCandidate(item)}>回到对照</button>
          )}
          {!archived && !watchlist.has(item.symbol) && (
            <button type="button" className="ct-link-btn" disabled={busy !== null} onClick={() => addStock(item)}>
              加入自选
            </button>
          )}
          <button type="button" className="ct-link-btn" disabled={busy !== null} onClick={() => change(item)}>
            {archived ? '恢复跟踪' : '归档'}
          </button>
        </div>

        {canOpenTools && toolsIsOpen && <div id={`ct-tools-${item.id}`}>{renderTools(item)}</div>}
      </article>
    )
  }

  function renderEmptyTab(tab: TrackingTab) {
    const text: Record<TrackingTab, string> = {
      live: '今天还没有盘中跟踪对象。到观察日的 9:15–15:00 会自动更新。',
      waiting: '当前没有等待观察的候选。',
      result: '还没有已出结果的跟踪记录。',
      archive: '还没有归档记录。',
    }
    return <div className="ct-empty-state">{text[tab]}</div>
  }

  function renderTabContent(tab: TrackingTab) {
    if (tab === 'live') {
      return tabCounts.live > 0
        ? <div className="ct-cards-grid">{liveEntries.map((entry, index) => renderLiveCard(entry, index + 1))}</div>
        : renderEmptyTab(tab)
    }
    if (tab === 'waiting') {
      return tabCounts.waiting > 0
        ? <div className="ct-cards-grid">{waitingEntries.map(entry => renderWaitingCard(entry))}</div>
        : renderEmptyTab(tab)
    }
    if (tab === 'result') {
      return tabCounts.result > 0
        ? (
          <>
            <p className="ct-panel-note">结果页回答三个问题：<b>当初为什么买？过程哪里走弱 / 走强？下次同样的分时该怎么做？</b></p>
            <div className="ct-cards-grid">{resultItems.map(item => renderResultCard(item, false))}</div>
          </>
        )
        : renderEmptyTab(tab)
    }
    return tabCounts.archive > 0
      ? <div className="ct-cards-grid">{archivedItems.map(item => renderResultCard(item, true))}</div>
      : renderEmptyTab(tab)
  }

  return (
    <section className="ct-page" aria-label="我的跟踪">
      <header className="ct-head">
        <div className="ct-head-title">
          <div className="ct-eyebrow">CANDIDATE TRACKING <span>/</span> 我的跟踪</div>
          <h2>我的跟踪</h2>
          <p>先处理走弱风险，再确认强承接；每个结论都能展开到依据。</p>
        </div>
        <div className="ct-head-side">
          <div className="ct-status-row">
            <span className="ct-live-pill"><span className="ct-live-dot" aria-hidden="true" />自动跟踪 9:15–15:00</span>
            <span className="ct-chip">阶段 <b>{decision?.phase || '待更新'}</b></span>
            <span className="ct-chip">环境 <b>{decision?.environment?.label || '--'}</b></span>
            {decision?.updated_at && <span className="ct-updated">更新 {decision.updated_at}</span>}
            <button
              type="button"
              className={`ct-settings-toggle ${settingsOpen ? 'is-active' : ''}`}
              aria-expanded={settingsOpen}
              aria-controls="ct-settings-panel"
              onClick={() => setSettingsOpen(value => !value)}
            >
              <Settings2 aria-hidden="true" />
              跟踪设置
            </button>
          </div>
        </div>
      </header>

      {settingsOpen && (
        <section id="ct-settings-panel" className="ct-settings-panel" aria-label="跟踪设置">
          {!automation ? (
            <p className="ct-muted">正在读取跟踪设置…</p>
          ) : (
            <>
              <div className="ct-settings-row">
                {automation.plan_mode === 'operation_plan' && (
                  <>
                    <label className="ct-check">
                      <input
                        type="checkbox"
                        checked={automation.auto_plan}
                        disabled={automationBusy}
                        onChange={() => void toggleAutomation('auto_plan')}
                      />
                      AI 后自动生成操作计划
                    </label>
                    <label className="ct-check">
                      <input
                        type="checkbox"
                        checked={automation.auto_alert}
                        disabled={automationBusy}
                        onChange={() => void toggleAutomation('auto_alert')}
                      />
                      计划自动转价格提醒
                    </label>
                  </>
                )}
                <label className="ct-check">
                  <input
                    type="checkbox"
                    checked={automation.intraday}
                    disabled={automationBusy}
                    onChange={() => void toggleAutomation('intraday')}
                  />
                  竞价与盘中监控
                </label>
                <label className="ct-select-label">
                  方案
                  <select
                    value={automation.plan_mode}
                    disabled={automationBusy}
                    onChange={event => void updatePlanMode(event.target.value as 'candidate' | 'operation_plan')}
                  >
                    <option value="candidate">候选池打板</option>
                    <option value="operation_plan">操作计划</option>
                  </select>
                </label>
                <span className="ct-settings-note">盘中监控窗口 9:15–15:00；首次扫描积累采样后才会触发异动。</span>
              </div>
              <div className="ct-settings-actions">
                {automation.plan_mode === 'candidate' && (
                  <>
                    <button
                      type="button"
                      className="ct-btn ct-btn-secondary"
                      disabled={testingAlert}
                      onClick={() => void testAlert()}
                    >
                      {testingAlert ? '生成中…' : '触发一条测试提醒'}
                    </button>
                    <button
                      type="button"
                      className="ct-btn ct-btn-secondary"
                      disabled={aiRunning}
                      onClick={() => void runDecisionAi()}
                    >
                      {aiRunning ? 'AI 复核中…' : 'AI 复核一次'}
                    </button>
                  </>
                )}
                <button type="button" className="ct-link-btn" onClick={() => void reload()}>
                  <RefreshCw aria-hidden="true" />
                  刷新跟踪
                </button>
              </div>
              <div className="ct-alert-history">
                <div className="ct-alert-title"><BellRing aria-hidden="true" /> 最近提醒 <span>{alerts.length}</span></div>
                {alerts.length > 0 ? (
                  <ul>
                    {alerts.slice(0, 5).map(alert => (
                      <li key={alert.id}>
                        <span className="ct-alert-time">{alert.created_at.slice(5, 16).replace('T', ' ')}</span>
                        <b>{alert.name || alert.symbol}</b>
                        <span>{alert.label}：{alert.signal}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>交易日 9:26 竞价、9:30–15:00 盘中触发后在这里显示；当前还没有触发提醒。</p>
                )}
              </div>
            </>
          )}
        </section>
      )}

      {failed && (
        <div className="ct-alert-banner" role="alert">
          跟踪记录更新失败。
          <button type="button" className="ct-link-btn" onClick={() => void reload()}>重新读取</button>
        </div>
      )}
      {reviewError && <div className="ct-alert-banner" role="alert">{reviewError}</div>}

      {loading && items.length === 0 && <div className="ct-loading" role="status">正在读取跟踪记录…</div>}

      {!loading && !failed && items.length === 0 && (
        <div className="ct-empty-panel">
          <Archive className="ct-empty-icon" aria-hidden="true" />
          <h3>还没有跟踪记录</h3>
          <p>在候选详情点「跟踪本次候选」，记录会显示在这里；观察日 9:15–15:00 会自动更新竞价、承接与结果。</p>
        </div>
      )}

      {items.length > 0 && (
        <>
          {queueEntries.length > 0 && (
            <section className="ct-queue" aria-labelledby="ct-queue-title">
              <div className="ct-queue-head">
                <div className="ct-queue-title">
                  <span className="ct-section-kicker">NOW</span>
                  <h3 id="ct-queue-title">今天先看什么</h3>
                </div>
                <p>风险优先 · 点击跳到对应股票并展开依据</p>
              </div>
              <div className="ct-queue-grid">
                {queueEntries.map((entry, index) => (
                  <button
                    key={entry.item.id}
                    type="button"
                    className={`ct-queue-item is-${entry.action.tone}${entry.action.sealed ? ' is-sealed' : ''}`}
                    onClick={() => focusCard(entry.item)}
                    title={`定位到 ${entry.item.name}`}
                  >
                    <span className="ct-queue-rank">{String(index + 1).padStart(2, '0')}</span>
                    <span className="ct-queue-body">
                      <span className="ct-queue-line">
                        <span className="ct-queue-kind">{entry.action.queueKind}</span>
                        <span className="ct-queue-stock">
                          {entry.item.name} <small>{entry.item.symbol}</small>
                        </span>
                      </span>
                      <span className="ct-queue-copy">{entry.action.queueCopy}</span>
                    </span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                ))}
              </div>
            </section>
          )}

          <div className="ct-board-bar">
            <div className="ct-tabs" role="tablist" aria-label="跟踪状态">
              {TABS.map((tab, index) => (
                <button
                  key={tab.id}
                  id={`ct-tab-${tab.id}`}
                  type="button"
                  role="tab"
                  aria-selected={activeTab === tab.id}
                  aria-controls={`ct-panel-${tab.id}`}
                  tabIndex={activeTab === tab.id ? 0 : -1}
                  className={`ct-tab ${activeTab === tab.id ? 'is-active' : ''}`}
                  onClick={() => setTabChoice(tab.id)}
                  onKeyDown={event => handleTabKeyDown(event, index)}
                >
                  {tab.label} <span className="ct-count">{tabCounts[tab.id]}</span>
                </button>
              ))}
            </div>
            <div className="ct-board-hint">卡片默认只给结论和下一步；点「展开依据」看 5 项评分</div>
          </div>

          {TABS.map(tab => (
            <section
              key={tab.id}
              id={`ct-panel-${tab.id}`}
              className="ct-panel"
              role="tabpanel"
              aria-labelledby={`ct-tab-${tab.id}`}
              hidden={activeTab !== tab.id}
            >
              {activeTab === tab.id ? renderTabContent(tab.id) : null}
            </section>
          ))}
        </>
      )}

      <footer className="ct-fineprint">
        规则提示，不构成投资建议。分时承接分由 5 项分钟 K 特征加权（均价位置、短线方向、高点回撤、量价方向、关键位防守）并受当日跌幅封顶；封板、大幅低开等状态会单独标记。实时变化请结合盘口与自身纪律判断。
      </footer>

      {planOpen && (
        <div className="ct-modal-backdrop" role="dialog" aria-modal="true" aria-label="操作计划" onClick={() => setPlanOpen(false)}>
          <div className="ct-modal" onClick={event => event.stopPropagation()}>
            <div className="ct-modal-head">
              <h3>{planDetail?.stock_name || '操作计划'} <small>{planDetail?.stock_symbol}</small></h3>
              <span>{planDetail?.plan_date}</span>
              <button type="button" className="ct-modal-close" aria-label="关闭操作计划" onClick={() => setPlanOpen(false)}>
                <X aria-hidden="true" />
              </button>
            </div>
            {planLoading && <p className="ct-muted">读取中…</p>}
            {planDetail && (
              <>
                <p className="ct-plan-line"><b>总体判断：</b>{planDetail.overall_judgment || '--'}</p>
                <p className="ct-plan-line"><b>总结：</b>{planDetail.summary || '--'}</p>
                <p className="ct-plan-line ct-muted"><b>风险：</b>{planDetail.risk_warning || '--'}</p>
                <h4>情景与价位</h4>
                <ul className="ct-plan-scenarios">
                  {(planDetail.scenarios || []).map((scenario, index) => (
                    <li key={index}>
                      <b>{scenario.title}</b>（{scenario.action_type}）{scenario.condition}
                      {scenario.entry_low > 0 && <span> · 买入 {scenario.entry_low}-{scenario.entry_high}</span>}
                      {scenario.stop_loss_num > 0 && <span> · 止损 {scenario.stop_loss_num}</span>}
                      {scenario.target1_low > 0 && <span> · 目标 {scenario.target1_low}{scenario.target1_high ? `-${scenario.target1_high}` : ''}</span>}
                    </li>
                  ))}
                </ul>
                <h4>计划提炼与状态</h4>
                <div className="ct-plan-status-row">
                  <select value={planStatus} onChange={event => setPlanStatus(event.target.value)} aria-label="计划状态">
                    <option value="pending">待执行</option>
                    <option value="executing">执行中</option>
                    <option value="completed">已完成</option>
                    <option value="expired">已过期</option>
                  </select>
                  <input
                    value={planRemarks}
                    onChange={event => setPlanRemarks(event.target.value)}
                    placeholder="备注"
                    aria-label="计划备注"
                  />
                  <button type="button" className="ct-btn ct-btn-primary" disabled={planBusy} onClick={() => void savePlan()}>
                    {planBusy ? '保存中…' : '保存'}
                  </button>
                </div>
                <h4>价格提醒（{planAlerts.length}）</h4>
                {!planAlerts.length && <p className="ct-muted">这份计划还没有价格提醒</p>}
                {planAlerts.length > 0 && (
                  <div className="ct-plan-alert-scroll">
                    <table className="ct-plan-table">
                      <tbody>
                        {planAlerts.map(rule => {
                          const item = rule.condition_group?.items?.[0]
                          const value = item?.value
                          return (
                            <tr key={rule.id}>
                              <td>{rule.source_label || rule.name}</td>
                              <td className="ct-nowrap">{item?.type} {item?.op}</td>
                              <td>
                                {Array.isArray(value) ? (
                                  <span className="ct-range-inputs">
                                    <input
                                      type="number"
                                      defaultValue={Number(value[0])}
                                      aria-label="提醒区间下限"
                                      onBlur={event => void updatePlanAlert(rule.id, {
                                        ...rule.condition_group,
                                        items: [{ ...item!, value: [Number(event.target.value), Number(value[1])] }],
                                      })}
                                    />
                                    <span>-</span>
                                    <input
                                      type="number"
                                      defaultValue={Number(value[1])}
                                      aria-label="提醒区间上限"
                                      onBlur={event => void updatePlanAlert(rule.id, {
                                        ...rule.condition_group,
                                        items: [{ ...item!, value: [Number(value[0]), Number(event.target.value)] }],
                                      })}
                                    />
                                  </span>
                                ) : (
                                  <input
                                    type="number"
                                    defaultValue={Number(value)}
                                    aria-label="提醒阈值"
                                    onBlur={event => void updatePlanAlert(rule.id, {
                                      ...rule.condition_group,
                                      items: [{ ...item!, value: Number(event.target.value) }],
                                    })}
                                  />
                                )}
                              </td>
                              <td>
                                <label className="ct-check">
                                  <input
                                    type="checkbox"
                                    checked={rule.enabled}
                                    onChange={event => void togglePlanAlert(rule.id, event.target.checked)}
                                  />
                                  启用
                                </label>
                              </td>
                              <td>
                                <button type="button" className="ct-link-btn" onClick={() => void deletePlanAlert(rule.id)}>删除</button>
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
