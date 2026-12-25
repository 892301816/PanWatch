import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import WealthPanel from '@/components/WealthPanel'

const mocks = vi.hoisted(() => ({
  overview: vi.fn(), dividends: vi.fn(), stocks: vi.fn(), updateStrategy: vi.fn(),
  plans: vi.fn(), updatePlan: vi.fn(), trades: vi.fn(), processDividends: vi.fn(), advice: vi.fn(),
  tradesLedger: vi.fn(), dailyReview: vi.fn(),
}))
vi.mock('@panwatch/api', () => ({
  portfolioApi: {
    wealthOverview: mocks.overview, dividendRecords: mocks.dividends, updateStrategy: mocks.updateStrategy,
    dcaList: mocks.plans, dcaUpdate: mocks.updatePlan, trades: mocks.trades,
    tradesLedger: mocks.tradesLedger, dailyReview: mocks.dailyReview,
    processDividends: mocks.processDividends, wealthAiAdvice: mocks.advice,
  },
  stocksApi: { list: mocks.stocks },
}))

const basePlan = {
  id: 10, account_id: 1, account_name: '长期配置', stock_id: 1, name: '宽基定投', symbol: '510300',
  amount: 2000, frequency: 'monthly', day_of_month: 15, day_of_week: 0,
  start_date: '2026-01-15', next_run_date: '2026-11-15', enabled: true,
  executed_count: 8, total_invested: 16000, note: '',
}

const emptySummary = {
  count: 0, buy_count: 0, sell_count: 0, buy_amount: 0, sell_amount: 0,
  fees: 0, realized_pnl: 0, unknown_pnl_count: 0, estimated_count: 0,
}

const ledgerResponse = (
  items: Array<Record<string, unknown>> = [],
  extra: Record<string, unknown> = {},
) => ({
  items, total: items.length, limit: 20, offset: 0, has_more: false,
  summary: {
    ...emptySummary,
    count: items.length,
    buy_count: items.filter(item => ['buy', 'dca', 'reinvest'].includes(String(item.action))).length,
    sell_count: items.filter(item => item.action === 'sell').length,
    estimated_count: items.filter(item => item.is_estimated).length,
  },
  daily: [],
  ...extra,
})

beforeEach(() => {
  mocks.overview.mockResolvedValue({
    goals: { annual_passive_income: 12000, emergency_months: 6, annual_return_target: 8 },
    accounts: [
      { id: 1, name: '长期配置', available_funds: 10000, strategy_type: 'steady', risk_policy: {}, fee_policy: {}, dividend_reinvest: true, positions: [], dca_plans: [] },
      { id: 2, name: '成长投资', available_funds: 5000, strategy_type: 'aggr', risk_policy: {}, fee_policy: {}, dividend_reinvest: false, positions: [], dca_plans: [] },
    ],
    dca_due: [{ id: 10, account_id: 1 }], trades: [],
  })
  mocks.dividends.mockResolvedValue([])
  mocks.stocks.mockResolvedValue([])
  mocks.plans.mockResolvedValue([])
  mocks.trades.mockResolvedValue([])
  mocks.tradesLedger.mockResolvedValue(ledgerResponse())
  mocks.dailyReview.mockResolvedValue({ items: [], total: 0 })
  mocks.advice.mockResolvedValue({ content: '当前账户可用资金 12345 元', generated_at: '2026-11-05T12:00:00', disclaimer: '研究参考' })
})
afterEach(() => { cleanup(); vi.resetAllMocks() })

describe('wealth workspace compatibility', () => {
  it('keeps account controls and plan forms reachable without writing when changing modes', async () => {
    const { rerender } = render(<WealthPanel mode="overview" />)
    await screen.findByRole('heading', { name: '全账户组合分析' })
    expect(screen.queryByText('今日待办')).toBeNull()
    expect(screen.queryByText('编辑目标')).toBeNull()

    rerender(<WealthPanel mode="accounts" accountId={1} />)
    await screen.findByText('长期配置')
    expect(screen.queryByText('成长投资')).toBeNull()
    expect(screen.getByText('费用设置')).toBeTruthy()
    expect(screen.getByText('分红再投')).toBeTruthy()

    rerender(<WealthPanel mode="dca" accountId={1} />)
    fireEvent.click(await screen.findByRole('button', { name: '新建定投' }))
    expect(mocks.plans).toHaveBeenCalledWith(1)
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('option', { name: '长期配置' })).toBeTruthy()
    expect(within(dialog).queryByRole('option', { name: '成长投资' })).toBeNull()
    fireEvent.keyDown(dialog, { key: 'Escape', code: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    rerender(<WealthPanel mode="records" accountId={1} />)
    expect(await screen.findByRole('heading', { name: '统一账本' })).toBeTruthy()
    await waitFor(() => expect(mocks.tradesLedger).toHaveBeenLastCalledWith({
      account_id: 1, start_date: undefined, end_date: undefined, offset: 0, limit: 20,
    }))
    expect(mocks.dailyReview).toHaveBeenLastCalledWith({ account_id: 1, limit: 30 })
    rerender(<WealthPanel mode="goals" />)
    expect(await screen.findByText('编辑目标')).toBeTruthy()
    expect(mocks.updateStrategy).not.toHaveBeenCalled()
    expect(mocks.updatePlan).not.toHaveBeenCalled()
    expect(mocks.processDividends).not.toHaveBeenCalled()
    expect(mocks.advice).not.toHaveBeenCalled()
  })

  it('keeps a paused plan visible and restores it through the existing update endpoint', async () => {
    let enabled = true
    mocks.plans.mockImplementation(async () => [{ ...basePlan, enabled }])
    mocks.updatePlan.mockImplementation(async (_id, changes) => { enabled = changes.enabled; return { ...basePlan, enabled } })
    const changed = vi.fn()
    render(<WealthPanel mode="dca" accountId={1} onChanged={changed} />)
    fireEvent.click(await screen.findByRole('button', { name: '暂停' }))
    expect(await screen.findByRole('button', { name: '恢复' })).toBeTruthy()
    expect(mocks.updatePlan).toHaveBeenNthCalledWith(1, 10, { enabled: false })
    expect(screen.getByText('宽基定投')).toBeTruthy()
    expect((screen.getByRole('button', { name: '记录成交' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: '恢复' }))
    await screen.findByRole('button', { name: '暂停' })
    expect(mocks.updatePlan).toHaveBeenNthCalledWith(2, 10, { enabled: true })
    expect((screen.getByRole('button', { name: '记录成交' }) as HTMLButtonElement).disabled).toBe(false)
    expect(changed).toHaveBeenCalledTimes(2)
  })

  it('filters both ledger sections by account and hides sensitive numbers in privacy mode', async () => {
    const rows = [
      { id: 1, account_id: 1, name: '账户一交易', action: 'buy', quantity: 100, price: 12.34, amount: 1234, total_fee: 5, realized_pnl: 0, trade_date: '2026-11-01', source: 'manual' },
      { id: 2, account_id: 2, name: '账户二交易', action: 'sell', quantity: 200, price: 28.39, amount: 5678, total_fee: 6, realized_pnl: 120, trade_date: '2026-11-02', source: 'manual' },
    ]
    mocks.tradesLedger.mockImplementation(async (params: { account_id?: number; offset?: number }) => {
      const items = rows.filter(row => row.account_id === params.account_id)
      return ledgerResponse(items, { offset: params.offset ?? 0 })
    })
    mocks.dividends.mockResolvedValue([
      { id: 1, account_id: 1, account_name: '长期配置', name: '账户一分红', amount: 300, action: 'cash', ex_date: '2026-10-01' },
      { id: 2, account_id: 2, account_name: '成长投资', name: '账户二分红', amount: 400, action: 'cash', ex_date: '2026-10-02' },
    ])
    const { rerender } = render(<WealthPanel mode="records" accountId={1} privateMode />)
    await screen.findByText('账户一交易')
    expect(screen.queryByText('账户二交易')).toBeNull()
    expect(screen.getByText('账户一分红')).toBeTruthy()
    expect(screen.queryByText('账户二分红')).toBeNull()
    expect(screen.queryByText('¥1234.00')).toBeNull()
    expect(screen.getAllByText('••••').length).toBeGreaterThan(0)
    rerender(<WealthPanel mode="records" accountId={2} />)
    await screen.findByText('账户二交易')
    expect(screen.queryByText('账户一交易')).toBeNull()
    await waitFor(() => expect(mocks.tradesLedger).toHaveBeenLastCalledWith({
      account_id: 2, start_date: undefined, end_date: undefined, offset: 0, limit: 20,
    }))
    expect(mocks.processDividends).not.toHaveBeenCalled()
  })

  it('shows daily review, estimated P&L labels, date filters and paginates the ledger', async () => {
    const rows = [
      {
        id: 101, account_id: 1, stock_symbol: '600900', stock_name: '长江电力', name: '长江电力',
        action: 'sell', quantity: 50, price: 30, amount: 1500, total_fee: 0,
        realized_pnl: 100, is_estimated: true, trade_date: '2026-12-25', source: 'screenshot',
        note: '[截图] 持仓 100→50；现价估算，费用估算 0.00，非券商逐笔成交',
      },
      {
        id: 102, account_id: 1, stock_symbol: '600900', stock_name: '长江电力', name: '长江电力',
        action: 'buy', quantity: 100, price: 28, amount: 2800, total_fee: 5,
        realized_pnl: 0, is_estimated: false, trade_date: '2026-12-24', source: 'manual',
      },
    ]
    const daySummary = {
      ...emptySummary, count: 1, sell_count: 1, sell_amount: 1500,
      realized_pnl: 100, estimated_count: 1,
    }
    mocks.tradesLedger.mockImplementation(async (params: { start_date?: string; end_date?: string; offset?: number }) => {
      const filtered =
        params.start_date && params.end_date
          ? rows.filter(row => row.trade_date === params.start_date && row.trade_date === params.end_date)
          : rows
      const offset = params.offset ?? 0
      const items = filtered.slice(offset, offset + 20)
      return {
        items,
        total: filtered.length,
        limit: 20,
        offset,
        has_more: offset + items.length < filtered.length,
        summary: {
          ...emptySummary,
          count: filtered.length,
          buy_count: filtered.filter(row => row.action === 'buy').length,
          sell_count: filtered.filter(row => row.action === 'sell').length,
          sell_amount: filtered.filter(row => row.action === 'sell').reduce((sum, row) => sum + row.amount, 0),
          buy_amount: filtered.filter(row => row.action === 'buy').reduce((sum, row) => sum + row.amount, 0),
          realized_pnl: filtered.filter(row => row.action === 'sell').reduce((sum, row) => sum + row.realized_pnl, 0),
          estimated_count: filtered.filter(row => row.is_estimated).length,
        },
        daily: [
          { date: '2026-12-25', ...daySummary },
          {
            ...emptySummary, date: '2026-12-24', count: 1, buy_count: 1,
            buy_amount: 2800, fees: 5,
          },
        ],
      }
    })
    mocks.dailyReview.mockResolvedValue({
      items: [{
        date: '2026-12-25', account_id: 1, account_name: '长期配置', has_snapshot: true,
        snapshot: {
          broker: '中信建设证券', total_assets: 11450.07, market_value: 2812,
          available_funds: 8638.07, withdrawable: 5709.54, floating_pnl: -226.5,
          daily_pnl: -58, daily_pnl_pct: -0.5, position_ratio: 24.6,
          positions_count: 1, source: 'screenshot', updated_at: '',
        },
        trades: daySummary,
      }],
      total: 1,
    })

    render(<WealthPanel mode="records" accountId={1} />)
    const review = await screen.findByRole('region', { name: '简版收盘复盘' })
    expect(await within(review).findByText('¥11450.07')).toBeTruthy()
    expect(within(review).getByText('-¥58.00（-0.50%）')).toBeTruthy()
    expect(within(review).getAllByText('持仓截图快照').length).toBeGreaterThan(0)

    const ledger = await screen.findByRole('region', { name: '交易记录' })
    expect(await within(ledger).findByText('+100.00')).toBeTruthy()
    expect(within(ledger).getByText('持仓截图估算')).toBeTruthy()
    expect(within(ledger).getAllByText('+¥100.00').length).toBeGreaterThan(0)
    expect(within(ledger).getByText(/其中持仓截图估算 1 笔/)).toBeTruthy()
    expect(within(ledger).getByText('按日合计')).toBeTruthy()
    expect(within(ledger).getByRole('button', { name: '查看 2026-12-25 交易' })).toBeTruthy()

    fireEvent.click(within(ledger).getByRole('button', { name: '查看 2026-12-25 交易' }))
    await waitFor(() => expect(mocks.tradesLedger).toHaveBeenLastCalledWith({
      account_id: 1, start_date: '2026-12-25', end_date: '2026-12-25', offset: 0, limit: 20,
    }))
    await waitFor(() => expect(within(ledger).queryByText('2800.00')).toBeNull())
    expect(within(ledger).getByText('+100.00')).toBeTruthy()
  })

  it('loads the next ledger page and disables out-of-range paging', async () => {
    const pageRows = Array.from({ length: 25 }, (_, index) => ({
      id: index + 1, account_id: 1, name: `分页标的${index + 1}`, symbol: '600900',
      action: 'buy', quantity: 10, price: 10, amount: 100, total_fee: 1,
      realized_pnl: 0, is_estimated: false, trade_date: '2026-12-01', source: 'manual',
    }))
    mocks.tradesLedger.mockImplementation(async (params: { offset?: number }) => {
      const offset = params.offset ?? 0
      const items = pageRows.slice(offset, offset + 20)
      return ledgerResponse(items, {
        total: pageRows.length, offset, has_more: offset + items.length < pageRows.length,
        summary: {
          ...emptySummary, count: pageRows.length, buy_count: pageRows.length,
          buy_amount: 2500, fees: 25,
        },
      })
    })
    render(<WealthPanel mode="records" accountId={1} />)
    const ledger = await screen.findByRole('region', { name: '交易记录' })
    await within(ledger).findByText('分页标的1')
    expect(within(ledger).getByText('第 1–20 条，共 25 条')).toBeTruthy()
    expect((within(ledger).getByRole('button', { name: '上一页' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(within(ledger).getByRole('button', { name: '下一页' }))
    await waitFor(() => expect(mocks.tradesLedger).toHaveBeenLastCalledWith({
      account_id: 1, start_date: undefined, end_date: undefined, offset: 20, limit: 20,
    }))
    await within(ledger).findByText('分页标的21')
    expect(within(ledger).getByText('第 21–25 条，共 25 条')).toBeTruthy()
    expect((within(ledger).getByRole('button', { name: '下一页' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(within(ledger).getByRole('button', { name: '上一页' }))
    await waitFor(() => expect(mocks.tradesLedger).toHaveBeenLastCalledWith({
      account_id: 1, start_date: undefined, end_date: undefined, offset: 0, limit: 20,
    }))
    expect(await within(ledger).findByText('分页标的1')).toBeTruthy()
  })

  it('opens an existing due plan from focusPlanId without recording a trade', async () => {
    mocks.plans.mockResolvedValue([basePlan])
    const handled = vi.fn()
    const { rerender } = render(<WealthPanel mode="dca" accountId={1} focusPlanId={10} onFocusPlanHandled={handled} />)
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('heading', { name: '记一笔 · 宽基定投' })).toBeTruthy()
    expect(handled).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(dialog, { key: 'Escape', code: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    rerender(<WealthPanel mode="dca" accountId={1} focusPlanId={null} onFocusPlanHandled={handled} />)
    rerender(<WealthPanel mode="dca" accountId={1} focusPlanId={10} onFocusPlanHandled={handled} />)
    expect(await screen.findByRole('dialog')).toBeTruthy()
    expect(handled).toHaveBeenCalledTimes(2)
    expect(mocks.updatePlan).not.toHaveBeenCalled()
  })

  it('retries a failed plan query and keeps global AI scope explicit', async () => {
    mocks.plans.mockRejectedValueOnce(new Error('offline')).mockResolvedValue([])
    const { rerender } = render(<WealthPanel mode="dca" />)
    await screen.findByRole('alert')
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    await screen.findByRole('button', { name: '新建定投' })
    rerender(<WealthPanel mode="overview" accountId={1} />)
    fireEvent.click(await screen.findByRole('button', { name: '分析全部账户' }))
    await screen.findByText('当前账户可用资金 12345 元')
    expect(screen.getByText('分析覆盖全部账户，不受账户筛选影响。')).toBeTruthy()
    rerender(<WealthPanel mode="overview" accountId={1} privateMode />)
    expect(screen.queryByText('当前账户可用资金 12345 元')).toBeNull()
    expect(screen.queryByText('今日待办')).toBeNull()
  })
})
