import { render, screen, fireEvent } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ResultChart } from '@panwatch/biz-ui/components/StrategyBacktest'

const bars = Array.from({ length: 40 }, (_, index) => ({
  date: `2026-01-${String(index + 1).padStart(2, '0')}`,
  open: 10 + index * 0.1,
  high: 10.4 + index * 0.1,
  low: 9.8 + index * 0.1,
  close: 10.2 + index * 0.1,
  volume: 1000,
}))

const result = {
  curve: [
    { date: bars[0].date, price_pct: 0, equity_pct: 0 },
    { date: bars[10].date, price_pct: 3, equity_pct: 5 },
    { date: bars[39].date, price_pct: 8, equity_pct: 12 },
  ],
  chart_bars: bars,
  trades: [],
} as unknown as Parameters<typeof ResultChart>[0]['result']

const orders = [
  {
    signal_date: bars[5].date,
    execution_date: bars[6].date,
    side: 'buy' as const,
    status: 'filled' as const,
    price: bars[6].close,
    fill_price: bars[6].close,
  },
  {
    signal_date: bars[20].date,
    execution_date: bars[21].date,
    side: 'sell' as const,
    status: 'filled' as const,
    price: bars[21].close,
    fill_price: bars[21].close,
  },
] as unknown as Parameters<typeof ResultChart>[0]['orders']

describe('回测结果 K 线视图', () => {
  it('可以切换到 K 线并渲染蜡烛与买卖点', () => {
    const onSelect = vi.fn()
    const { container } = render(
      <ResultChart result={result} orders={orders} selectedOrder={null} onSelectOrder={onSelect} />,
    )
    expect(screen.getByRole('button', { name: 'K线买卖点' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'K线买卖点' }))
    const svg = container.querySelector('svg[aria-label="K线与买卖点"]')
    expect(svg).toBeTruthy()
    expect(svg!.querySelectorAll('rect').length).toBe(bars.length)
    expect(svg!.querySelectorAll('g[role="button"]').length).toBe(orders.length)
    fireEvent.click(svg!.querySelectorAll('g[role="button"]')[0] as Element)
    expect(onSelect).toHaveBeenCalled()
  })
})
