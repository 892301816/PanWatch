import { describe, expect, it } from 'vitest'
import type { IntradaySupport, WatchDecisionItem, WatchTrackItem } from '@panwatch/api'
import {
  actionEntries,
  buildActionQueue,
  deriveAction,
  resultRecap,
  statusOf,
  summarizeAiView,
} from '../src/components/candidateTrackingModel'

function makeItem(overrides: Partial<WatchTrackItem> = {}): WatchTrackItem {
  return {
    id: 1,
    trade_date: '2026-12-30',
    symbol: '002529',
    name: '海源复材',
    source: 'intraday',
    source_label: '盘中异动',
    score: 88,
    set_price: 4.1,
    added_at: '2026-12-30 15:00:00',
    ai_view: '',
    ai_at: '',
    next_limit_up: null,
    next_pct: null,
    settled: false,
    ...overrides,
  }
}

function makeSupport(
  level: IntradaySupport['level'],
  score: number,
  overrides: Partial<IntradaySupport> = {},
): IntradaySupport {
  const label = { strong: '强承接', neutral: '承接一般', weak: '承接偏弱', poor: '承接差' }[level]
  return {
    score,
    raw_score: score,
    score_cap: null,
    level,
    label,
    tone: level === 'strong' ? 'up' : level === 'neutral' ? 'neutral' : level === 'weak' ? 'warn' : 'down',
    summary: `${label}摘要`,
    hint: `${label}：按纪律处理。`,
    reasons: ['原因一'],
    risk_flags: [],
    factors: [],
    levels: { vwap: 4.4, open: 4.38, high: 4.6, low: 4.23, recent_low: 4.32 },
    metrics: { price: 4.32 },
    sealed: false,
    as_of: '15:00',
    trade_date: '2026-12-31',
    source: 'minute_kline',
    bars: 240,
    ...overrides,
  }
}

function makeDecision(overrides: Partial<WatchDecisionItem> = {}): WatchDecisionItem {
  return {
    symbol: '002529',
    name: '海源复材',
    source: 'intraday',
    trade_date: '2026-12-30',
    score: 88,
    auction_pct: 4.7,
    auction_amount: null,
    auction_ratio: null,
    open_pct: 4.78,
    pct: 3.35,
    high_pct: 10.05,
    vwap: 4.4,
    volume_frac: 2,
    first_seal: '',
    break_count: 0,
    seal_fund: null,
    verdict: '炸板',
    action: '炸板',
    tone: 'sell',
    hint: '涨停打开，打板仓位止盈/止损',
    phase: '午后跟踪',
    ...overrides,
  }
}

describe('candidate tracking action model', () => {
  it('derives status and tab mapping from API fallbacks', () => {
    expect(statusOf(makeItem({ status: 'live' }))).toBe('live')
    expect(statusOf(makeItem({ archived: true }))).toBe('archived')
    expect(statusOf(makeItem({ next_limit_up: 1 }))).toBe('result')
    expect(statusOf(makeItem({ next_limit_up: null }))).toBe('waiting')
  })

  it('prioritises poor support over a broken-board watch action', () => {
    const poor = deriveAction(
      makeItem({ status: 'live', support: makeSupport('poor', 26, { hint: '承接差：已有仓位按纪律优先处理。' }) }),
      makeDecision(),
    )
    expect(poor.tone).toBe('risk')
    expect(poor.title).toBe('先处理风险')
    expect(poor.priority).toBe(0)
    expect(poor.copy).toBe('已有仓位按纪律优先处理。')
    expect(poor.queueCopy).toContain('承接差 26')

    const brokenStrong = deriveAction(
      makeItem({ status: 'live', support: makeSupport('strong', 79) }),
      makeDecision(),
    )
    expect(brokenStrong.tone).toBe('watch')
    expect(brokenStrong.title).toBe('等确认：回封力度')
    expect(brokenStrong.copy).toContain('79')
    expect(brokenStrong.copy).toContain('未回封')
    expect(brokenStrong.priority).toBe(1.5)
  })

  it('marks sealed action separately and downgrades weak support', () => {
    const sealed = deriveAction(
      makeItem({
        status: 'live',
        support: makeSupport('strong', 85, { sealed: true, hint: '持有观察：只看封单与开板。' }),
      }),
      makeDecision({ verdict: '排队', hint: '一字板，只能竞价排队，盘中无法追' }),
    )
    expect(sealed.tone).toBe('hold')
    expect(sealed.sealed).toBe(true)
    expect(sealed.priority).toBe(4)
    expect(sealed.copy).toBe('只看封单与开板。')

    const weak = deriveAction(
      makeItem({ status: 'live', support: makeSupport('weak', 45, { hint: '走弱预警：反抽不过就先降风险。' }) }),
      makeDecision({ verdict: '等弱转强' }),
    )
    expect(weak.tone).toBe('risk')
    expect(weak.title).toContain('走弱预警')
    expect(weak.copy).toBe('反抽不过就先降风险。')
  })

  it('falls back to rule verdict when support is not available', () => {
    const sealed = deriveAction(makeItem({ status: 'live' }), makeDecision({ verdict: '封板确认', hint: '已封板' }))
    expect(sealed.sealed).toBe(true)
    expect(sealed.tone).toBe('hold')

    const abandoned = deriveAction(makeItem({ status: 'live' }), makeDecision({ verdict: '放弃', hint: '低开转弱' }))
    expect(abandoned.tone).toBe('risk')
    expect(abandoned.title).toBe('放弃：不参与')

    const waiting = deriveAction(makeItem({ status: 'waiting' }))
    expect(waiting.tone).toBe('waiting')
    expect(waiting.priority).toBe(6)
  })

  it('sorts action queue by risk priority and excludes result/archive', () => {
    const items = [
      makeItem({ id: 4, symbol: '002912', status: 'live', support: makeSupport('strong', 85, { sealed: true }) }),
      makeItem({ id: 3, symbol: '600665', status: 'live', support: makeSupport('neutral', 56) }),
      makeItem({ id: 2, symbol: '002529', status: 'live', support: makeSupport('poor', 26) }),
      makeItem({ id: 5, symbol: '003029', status: 'waiting' }),
      makeItem({ id: 6, symbol: '600797', status: 'result', latest: { label: '收盘晋级', pct: 10, time: '15:00' } }),
    ]
    const entries = actionEntries(items, null)
    expect(entries.map(entry => entry.item.symbol)).toEqual(['002529', '600665', '002912', '003029'])
    expect(entries.map(entry => entry.action.tone)).toEqual(['risk', 'watch', 'hold', 'waiting'])
    const queue = buildActionQueue(items, null, 2)
    expect(queue.map(entry => entry.item.symbol)).toEqual(['002529', '600665'])
  })
})

describe('result recap model', () => {
  it('extracts a concise AI reason and uses the result to pick the template', () => {
    const miss = resultRecap(makeItem({
      status: 'result',
      latest: { label: '收盘未晋级', pct: 1.43, time: '15:00' },
      ai_view: '看多 | 两连板后缩量反包，短线结构完好。 | 风险：封单偏薄，竞价走弱容易被砸。 | 计划：高开减仓。',
    }))
    expect(miss.win).toBe(false)
    expect(miss.why).toContain('AI 研判「看多」')
    expect(miss.why).toContain('缩量反包')
    expect(miss.why).not.toContain('计划')
    expect(miss.next).toContain('分时均价')

    const win = resultRecap(makeItem({
      status: 'result',
      latest: { label: '收盘晋级', pct: 10.01, time: '15:00' },
      ai_view: '',
    }))
    expect(win.win).toBe(true)
    expect(win.next).toContain('竞价放量')
    expect(win.why).toContain('候选来源')
  })

  it('prefers an actual support hint for the next step and truncates long AI text', () => {
    const recap = resultRecap(makeItem({
      status: 'result',
      latest: { label: '收盘涨停', pct: 9.99, time: '15:00' },
      support: makeSupport('strong', 85, { sealed: true, hint: '持有观察：以封单稳定和是否炸板为准。' }),
      ai_view: `看多 | ${'很长'.repeat(200)} | 风险：x`,
    }))
    expect(recap.win).toBe(true)
    expect(recap.next).toBe('以封单稳定和是否炸板为准。')
    expect(recap.why.endsWith('…')).toBe(true)
  })

  it('truncates long AI excerpts to the card budget', () => {
    const summary = summarizeAiView(`看空 | ${'回撤'.repeat(120)}`)
    expect(summary.judgement).toBe('看空')
    expect(summary.excerpt.endsWith('…')).toBe(true)
    expect(summary.excerpt.length).toBeLessThanOrEqual(150)
  })
})
