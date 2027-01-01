import type { WatchDecisionBoard, WatchDecisionItem, WatchTrackItem } from '@panwatch/api'

export type TrackingStatus = 'waiting' | 'live' | 'result' | 'archived'
export type TrackingTab = 'live' | 'waiting' | 'result' | 'archive'
export type ActionTone = 'risk' | 'watch' | 'hold' | 'waiting'

export interface TrackingAction {
  tone: ActionTone
  title: string
  copy: string
  queueKind: string
  queueCopy: string
  priority: number
  sealed: boolean
}

export interface ActionEntry {
  item: WatchTrackItem
  action: TrackingAction
}

export interface ResultRecap {
  outcome: string
  pct: number | null
  time: string
  win: boolean
  judgement: string
  why: string
  next: string
}

export function statusOf(item: WatchTrackItem): TrackingStatus {
  if (item.status) return item.status
  if (item.archived) return 'archived'
  return item.next_limit_up != null ? 'result' : 'waiting'
}

export function tabForStatus(status: TrackingStatus): TrackingTab {
  return status === 'archived' ? 'archive' : status
}

/** 去掉后端提示的“承接差：/走弱预警：”这类前缀，标题已经表达了动作。 */
export function hintBody(text?: string | null): string {
  const value = (text || '').trim()
  if (!value) return ''
  const match = value.match(/^[^：:]{1,18}[：:]\s*(.+)$/s)
  return match ? match[1].trim() : value
}

function fmtScore(value: number | null | undefined): string {
  return value == null || !Number.isFinite(Number(value)) ? '--' : String(Math.round(Number(value)))
}

function fallbackCopy(text: string | null | undefined, fallback: string): string {
  return (text || '').trim() || fallback
}

function isBroken(decision?: WatchDecisionItem | null): boolean {
  const verdict = decision?.verdict || ''
  return verdict.includes('炸板')
}

function isSealedDecision(decision?: WatchDecisionItem | null): boolean {
  const verdict = decision?.verdict || ''
  return verdict === '封板确认' || verdict === '排队'
}

/**
 * 把“状态 + 承接分 + 规则结论”翻译成一个下一步动作。
 * 前端只做规则化展示；不把承接强/弱直接等同于买卖建议。
 */
export function deriveAction(item: WatchTrackItem, decision?: WatchDecisionItem | null): TrackingAction {
  const status = statusOf(item)
  if (status === 'waiting') {
    return {
      tone: 'waiting',
      title: '等待竞价：暂不判断承接',
      copy: '观察日 9:15 开始自动跟踪；有分钟数据后再判断承接，不用旧分时凑分。',
      queueKind: '待观察',
      queueCopy: '等待竞价 · 9:25 后再看承接',
      priority: 6,
      sealed: false,
    }
  }
  if (status === 'result' || status === 'archived') {
    return {
      tone: 'waiting',
      title: status === 'archived' ? '已归档' : '已出结果',
      copy: '结果与复盘保留在记录中。',
      queueKind: status === 'archived' ? '已归档' : '已出结果',
      queueCopy: '',
      priority: status === 'archived' ? 99 : 90,
      sealed: false,
    }
  }

  const support = item.support
  const supportHint = hintBody(support?.hint)
  const latestLabel = item.latest?.label || ''
  const broken = isBroken(decision)
  const sealed = Boolean(support?.sealed || isSealedDecision(decision))
  const scoreText = fmtScore(support?.score)

  if (support) {
    if (support.level === 'poor') {
      return {
        tone: 'risk',
        title: '先处理风险',
        copy: fallbackCopy(supportHint, support.summary || '分时承接差，按纪律优先控制风险。'),
        queueKind: '先处理风险',
        queueCopy: `承接差 ${scoreText} · 反抽分时均价不过，按纪律降风险`,
        priority: 0,
        sealed: false,
      }
    }
    if (support.level === 'weak') {
      return {
        tone: 'risk',
        title: '走弱预警：不追加，先降风险',
        copy: fallbackCopy(supportHint, support.summary || '承接偏弱，先观察能否修复。'),
        queueKind: '走弱预警',
        queueCopy: `承接偏弱 ${scoreText} · 不追加，跌破近20分低点先降风险`,
        priority: 1,
        sealed: false,
      }
    }
    if (support.level === 'neutral') {
      return {
        tone: 'watch',
        title: broken ? '观察：回封后能否站稳均价' : '观察：能否站稳分时均价',
        copy: fallbackCopy(supportHint, support.summary || '承接一般，等方向进一步确认。'),
        queueKind: '观察',
        queueCopy: `承接一般 ${scoreText} · 等站稳分时均价，不追加`,
        priority: 2,
        sealed: false,
      }
    }
    if (sealed) {
      return {
        tone: 'hold',
        title: '持有观察：只看封单与开板',
        copy: fallbackCopy(supportHint, '以封单稳定和是否炸板为准；开板后回封无力，再按纪律处理。'),
        queueKind: '持有观察',
        queueCopy: `封板 · 强承接 ${scoreText}：盯封单，开板再处理`,
        priority: 4,
        sealed: true,
      }
    }
    if (broken) {
      return {
        tone: 'watch',
        title: '等确认：回封力度',
        copy: `分时承接仍强（${scoreText}），但涨停已打开、未回封；不回封不追，回封后再看封单是否扎实。`,
        queueKind: '等确认',
        queueCopy: `强承接 ${scoreText}，但炸板未回封：看回封，不追半路`,
        priority: 1.5,
        sealed: false,
      }
    }
    return {
      tone: 'hold',
      title: '持有观察：守住分时均价',
      copy: fallbackCopy(supportHint, support.summary || '强承接，守住分时均价再观察。'),
      queueKind: '持有观察',
      queueCopy: `强承接 ${scoreText} · 守住分时均价再持有`,
      priority: 3.5,
      sealed: false,
    }
  }

  if (decision) {
    const verdict = decision.verdict || ''
    if (verdict === '炸板') {
      return {
        tone: 'risk',
        title: '炸板：先看回封与承接',
        copy: fallbackCopy(decision.hint, '涨停打开，先看回封力度；回封无力按纪律处理。'),
        queueKind: '先处理风险',
        queueCopy: '涨停炸板 · 先看回封与承接',
        priority: 1,
        sealed: false,
      }
    }
    if (verdict === '承接差') {
      return {
        tone: 'risk',
        title: '先处理风险',
        copy: fallbackCopy(decision.hint, '分时承接差，按纪律优先控制风险。'),
        queueKind: '先处理风险',
        queueCopy: '承接差 · 按纪律降风险',
        priority: 0,
        sealed: false,
      }
    }
    if (verdict === '承接偏弱' || verdict === '放弃') {
      return {
        tone: 'risk',
        title: verdict === '放弃' ? '放弃：不参与' : '走弱预警：不追加',
        copy: fallbackCopy(decision.hint, '先观察承接能否修复。'),
        queueKind: verdict === '放弃' ? '放弃' : '走弱预警',
        queueCopy: `${verdict} · 先观察承接能否修复`,
        priority: verdict === '放弃' ? 1.2 : 1,
        sealed: false,
      }
    }
    if (verdict === '封板确认' || verdict === '排队') {
      return {
        tone: 'hold',
        title: verdict === '排队' ? '排队观察：一字板不追' : '持有观察：只看封单与开板',
        copy: fallbackCopy(decision.hint, '以封单稳定和是否炸板为准。'),
        queueKind: '持有观察',
        queueCopy: verdict === '排队' ? '一字板 · 排队观察，盘中不追' : '封板确认 · 盯封单与开板',
        priority: 4,
        sealed: true,
      }
    }
    if (verdict === '等回封') {
      return {
        tone: 'watch',
        title: '等确认：回封力度',
        copy: fallbackCopy(decision.hint, '高开加速后只等换手回封，不追第一波。'),
        queueKind: '等确认',
        queueCopy: '等回封 · 不回封不追',
        priority: 2,
        sealed: false,
      }
    }
    if (verdict === '可打，看承接' || verdict === '等弱转强' || verdict === '弱转强买点') {
      return {
        tone: 'watch',
        title: verdict === '等弱转强' ? '等弱转强确认' : '看承接：不追第一波',
        copy: fallbackCopy(decision.hint, '先看开盘承接，再决定是否参与。'),
        queueKind: verdict === '等弱转强' ? '等确认' : '观察',
        queueCopy: `${verdict} · 先看盘口承接`,
        priority: verdict === '等弱转强' ? 2 : 2.5,
        sealed: false,
      }
    }
    return {
      tone: 'watch',
      title: '盘中观察',
      copy: fallbackCopy(decision.hint, '先看分时承接与关键位。'),
      queueKind: '观察',
      queueCopy: `${verdict || '盘中观察'} · 看承接`,
      priority: 2.5,
      sealed: false,
    }
  }

  if (latestLabel && !latestLabel.includes('未') && !latestLabel.includes('炸板') && !latestLabel.includes('离开')
    && (latestLabel.includes('涨停') || latestLabel.includes('封板'))) {
    return {
      tone: 'hold',
      title: '持有观察：只看封单与开板',
      copy: '已封板；以封单稳定和是否炸板为准，开板后回封无力再按纪律处理。',
      queueKind: '持有观察',
      queueCopy: '封板 · 盯封单与开板',
      priority: 4,
      sealed: true,
    }
  }
  return {
    tone: 'watch',
    title: '盘中观察：等待分钟数据',
    copy: '分钟数据不足时不出承接分；先看最新状态，不追涨杀跌。',
    queueKind: '观察',
    queueCopy: '等待分钟数据',
    priority: 3,
    sealed: false,
  }
}

export function compareActionEntries(a: ActionEntry, b: ActionEntry): number {
  return (
    a.action.priority - b.action.priority
    || (a.item.support?.score ?? 100) - (b.item.support?.score ?? 100)
    || b.item.id - a.item.id
  )
}

export function actionEntries(items: WatchTrackItem[], decision?: WatchDecisionBoard | null): ActionEntry[] {
  const bySymbol = new Map((decision?.items || []).map(item => [item.symbol, item]))
  return items
    .filter(item => ['live', 'waiting'].includes(statusOf(item)))
    .map(item => ({ item, action: deriveAction(item, bySymbol.get(item.symbol)) }))
    .sort(compareActionEntries)
}

export function buildActionQueue(items: WatchTrackItem[], decision?: WatchDecisionBoard | null, limit = 4): ActionEntry[] {
  return actionEntries(items, decision).slice(0, limit)
}

export function fmtPct(value?: number | null): string {
  if (value == null || !Number.isFinite(Number(value))) return '--'
  const number = Number(value)
  return `${number > 0 ? '+' : ''}${number.toFixed(2)}%`
}

export function fmtPrice(value?: number | null): string {
  if (value == null || !Number.isFinite(Number(value))) return '--'
  return Number(value).toFixed(2)
}

function truncate(value: string, max: number): string {
  if (value.length <= max) return value
  return `${value.slice(0, max - 1).replace(/[，,；;。.\s]+$/g, '')}…`
}

export function summarizeAiView(aiView?: string | null): { judgement: string; excerpt: string } {
  const text = (aiView || '').replace(/\s+/g, ' ').trim()
  if (!text) return { judgement: '', excerpt: '' }
  const parts = text.split('|').map(part => part.trim()).filter(Boolean)
  let judgement = ''
  let body = parts
  if (parts.length > 1 && parts[0].length <= 6 && /看多|看空|中性|偏多|偏空/.test(parts[0])) {
    judgement = parts[0]
    body = parts.slice(1)
  }
  const useful = body.filter(part => !/^(风险|计划|止损|止盈|仓位)[：:]/.test(part))
  const reason = (useful.length ? useful : body).join('；') || text
  return { judgement, excerpt: truncate(reason, 150) }
}

export function resultRecap(item: WatchTrackItem): ResultRecap {
  const outcome = item.latest?.label || (item.archived ? '已归档' : '观察日结果')
  const pct = item.latest?.pct ?? item.next_pct ?? null
  const time = item.latest?.time || ''
  const win = item.next_limit_up === 1
    || (Boolean(outcome) && !outcome.includes('未') && (outcome.includes('晋级') || outcome.includes('涨停')))
  const ai = summarizeAiView(item.ai_view)
  let why = ''
  if (ai.excerpt) {
    why = `${ai.judgement ? `AI 研判「${ai.judgement}」：` : ''}${ai.excerpt}`
  } else {
    const labels = [
      item.source_label || item.source,
      item.theme,
      item.level ? `${item.level} 连板` : '',
    ].filter(Boolean)
    why = labels.length ? `候选来源：${labels.join(' · ')}。` : '暂无当时的 AI 研判。'
  }
  const supportHint = hintBody(item.support?.hint)
  const next = truncate(
    supportHint || (win
      ? '下次保留：竞价放量 + 分时承接在均价上方 + 封板确认；开板后回封无力再按纪律处理。'
      : '下次先看开盘后能否站稳分时均价；若承接分跌破 40、反抽均价不过，按纪律先处理，不等收盘。'),
    220,
  )
  return { outcome, pct, time, win, judgement: ai.judgement, why: truncate(why, 170), next }
}
