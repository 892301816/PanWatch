import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { insightApi } from '@panwatch/api'
import IntradayMini from '@/components/IntradayMini'

const LIVE_PAYLOAD = {
  prev_close: 10,
  trade_date: '2026-12-31',
  points: [
    { time: '09:30', price: 10.1, avg_price: 10.1, volume: 100, amount: 101000 },
    { time: '09:31', price: 10.2, avg_price: 10.15, volume: 100, amount: 102000 },
  ],
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('IntradayMini', () => {
  it('交易时段每 30 秒刷新分时，并可点击打开完整分时图', async () => {
    vi.useFakeTimers()
    // 北京时间 2026-12-31 10:00（周四，上午交易时段）
    vi.setSystemTime(new Date('2026-12-31T02:00:00Z'))
    const intraday = vi.spyOn(insightApi, 'intraday').mockResolvedValue(LIVE_PAYLOAD)
    const onOpen = vi.fn()

    render(<IntradayMini symbol="600901" date="2026-12-31" onOpen={onOpen} />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(intraday).toHaveBeenCalledTimes(1)
    const openButton = screen.getByRole('button', { name: '查看 600901 完整分时图' })
    expect(screen.queryByRole('slider')).toBeNull()
    fireEvent.click(openButton)
    expect(onOpen).toHaveBeenCalledTimes(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    expect(intraday).toHaveBeenCalledTimes(2)
  })

  it('非交易时段不启动实时轮询', async () => {
    vi.useFakeTimers()
    // 北京时间 2026-12-31 20:00（已收盘）
    vi.setSystemTime(new Date('2026-12-31T12:00:00Z'))
    const intraday = vi.spyOn(insightApi, 'intraday').mockResolvedValue(LIVE_PAYLOAD)

    render(<IntradayMini symbol="600902" date="2026-12-31" />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(intraday).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000)
    })
    expect(intraday).toHaveBeenCalledTimes(1)
  })
})
