import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { fetchAPI } = vi.hoisted(() => ({ fetchAPI: vi.fn() }))

vi.mock('@panwatch/api', () => ({ fetchAPI }))
vi.mock('@panwatch/biz-ui/components/stock-insight-modal', () => ({
  default: (props: { open: boolean; stockName?: string }) => (
    props.open ? <div data-testid="stock-modal">{props.stockName}</div> : null
  ),
}))

import ThemeAtlas from '@/components/ThemeAtlas'

const robotLeader = {
  thscode: '002101.SZ',
  ticker: '002101',
  name: '广东鸿图',
  continue_day_cnt: 3,
  continue_day_text: '3连板',
  board_num: 3,
  limit_up_time: '09:31',
  seal_money: 169189730,
  price_change_ratio_pct: 9.9886,
  limit_up_reason: '机器人关节模组壳体+低空经济+创新基金',
}

const hotLeader = {
  ...robotLeader,
  thscode: '002017.SZ',
  ticker: '002017',
  name: '东信和平',
  continue_day_cnt: 2,
  continue_day_text: '2连板',
  board_num: 2,
  limit_up_time: '09:58',
  seal_money: 72818353,
  price_change_ratio_pct: 10.0105,
  limit_up_reason: '后量子密码+数字身份安全+央企',
  hot_rank: 6,
  heat: '3633764',
  rank_change: 0,
  rank_trend: 'flat',
}

const payload = {
  trade_date: '2026-12-24',
  generated_at: '2026-12-24T20:00:00+08:00',
  stats: { themes: 2, streak_themes: 2, hot_themes: 2 },
  stock_themes: {
    '002101.SZ': [
      { code: '885517.TI', name: '机器人概念', most_relevant: true, reason_hit: '关节模组' },
      { code: '885004.TI', name: '低空经济', most_relevant: false, reason_hit: null },
      { code: '885002.TI', name: '5G', most_relevant: false, reason_hit: null },
      { code: '885003.TI', name: '国企改革', most_relevant: false, reason_hit: null },
      { code: '885006.TI', name: '一体化压铸', most_relevant: false, reason_hit: null },
    ],
    '002017.SZ': [
      { code: '885005.TI', name: '量子科技', most_relevant: true, reason_hit: '量子' },
      { code: '885002.TI', name: '5G', most_relevant: false, reason_hit: null },
      { code: '885003.TI', name: '国企改革', most_relevant: false, reason_hit: null },
      { code: '885517.TI', name: '机器人概念', most_relevant: false, reason_hit: null },
    ],
    '002104.SZ': [
      { code: '885008.TI', name: '数字货币', most_relevant: true, reason_hit: '数字货币' },
      { code: '885002.TI', name: '5G', most_relevant: false, reason_hit: null },
      { code: '885005.TI', name: '量子科技', most_relevant: false, reason_hit: null },
    ],
  },
  items: [
    {
      code: '885517.TI',
      name: '机器人概念',
      max_board: 3,
      hot_leader: hotLeader,
      streak_leaders: [robotLeader],
    },
    {
      code: '885002.TI',
      name: '5G',
      max_board: 2,
      hot_leader: { ...hotLeader, hot_rank: 19, heat: '2307652' },
      streak_leaders: [
        {
          ...robotLeader,
          thscode: '002104.SZ',
          ticker: '002104',
          name: '恒宝股份',
          continue_day_cnt: 2,
          continue_day_text: '2连板',
          board_num: 2,
          limit_up_time: '09:25',
          limit_up_reason: '量子安全+eSIM',
        },
        { ...hotLeader, hot_rank: undefined },
      ],
    },
  ],
}

describe('ThemeAtlas', () => {
  beforeEach(() => {
    fetchAPI.mockReset()
    fetchAPI.mockResolvedValue(payload)
  })

  it('renders left themes and right leader cards, supports filters/search and opens stock', async () => {
    render(<ThemeAtlas />)
    await waitFor(() => expect(screen.getByRole('heading', { name: '机器人概念' })).toBeTruthy())
    expect(fetchAPI).toHaveBeenCalledWith('/screener/theme-atlas', { timeoutMs: 60000 })
    expect(screen.getAllByText('广东鸿图').length).toBeGreaterThan(0)
    expect(screen.getAllByText('东信和平').length).toBeGreaterThan(0)
    expect(screen.getByText(/共 2 个题材/)).toBeTruthy()

    // 龙头卡片把所有所属题材写在一起，并标注最相关
    const robotCard = screen.getByRole('button', { name: '查看 广东鸿图 个股详情' })
    expect(robotCard.textContent).toMatch(/所属题材\s*5/)
    expect(within(robotCard).getAllByText('最相关')).toHaveLength(1)
    expect(robotCard.textContent).toContain('最相关：机器人概念')
    expect(robotCard.textContent).toContain('机器人概念')
    expect(robotCard.textContent).toContain('低空经济')
    expect(robotCard.textContent).toContain('一体化压铸')

    // 当前题材不是最相关时：当前题材排最前，但“最相关”仍标在真正匹配的题材上
    const hotCard = screen.getByRole('button', { name: '查看 东信和平 个股详情' })
    expect(hotCard.textContent).toContain('最相关：量子科技')
    expect(hotCard.textContent).toContain('5G')
    expect(hotCard.textContent).toContain('国企改革')
    expect(hotCard.textContent).toContain('机器人概念')

    fireEvent.click(screen.getByRole('button', { name: /^5G/ }))
    expect(screen.getByRole('heading', { name: '5G' })).toBeTruthy()
    expect(screen.getAllByText('恒宝股份').length).toBeGreaterThan(0)
    // 同一只股票既是连板龙头又是人气龙头：合并为一张卡片，展示两个角色
    const eastCard = screen.getByRole('button', { name: '查看 东信和平 个股详情' })
    expect(eastCard.textContent).toContain('连板龙头')
    expect(eastCard.textContent).toContain('人气龙头')
    expect(eastCard.textContent).toMatch(/所属题材\s*4/)
    expect(eastCard.textContent).toContain('最相关：量子科技')
    const hengbaoCard = screen.getByRole('button', { name: '查看 恒宝股份 个股详情' })
    expect(hengbaoCard.textContent).toMatch(/所属题材\s*3/)
    expect(hengbaoCard.textContent).toContain('最相关：数字货币')

    fireEvent.click(screen.getByRole('button', { name: '查看 恒宝股份 个股详情' }))
    expect(screen.getByTestId('stock-modal').textContent).toBe('恒宝股份')

    fireEvent.change(screen.getByLabelText('搜索题材'), { target: { value: '机器人' } })
    expect(screen.queryByRole('button', { name: /5G/ })).toBeNull()
    expect(screen.getByRole('heading', { name: '机器人概念' })).toBeTruthy()
    expect(screen.getByText(/共 1 个题材 \/ 2/)).toBeTruthy()
  })

  it('shows error state and allows retrying', async () => {
    fetchAPI.mockRejectedValueOnce(new Error('官方接口超时'))
    render(<ThemeAtlas />)
    await waitFor(() => expect(screen.getByText(/题材版图读取失败/)).toBeTruthy())
    expect(screen.getByText(/官方接口超时/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '重新取数' }))
    await waitFor(() => expect(screen.getByRole('heading', { name: '机器人概念' })).toBeTruthy())
    expect(fetchAPI).toHaveBeenLastCalledWith('/screener/theme-atlas?refresh=true', { timeoutMs: 60000 })
  })

  it('does not fake a most-relevant theme when the reason has no match', async () => {
    fetchAPI.mockResolvedValue({
      ...payload,
      stock_themes: {
        ...payload.stock_themes,
        '002101.SZ': [
          { code: '885517.TI', name: '机器人概念', most_relevant: false, reason_hit: null },
          { code: '885004.TI', name: '低空经济', most_relevant: false, reason_hit: null },
        ],
      },
    })
    render(<ThemeAtlas />)
    await waitFor(() => expect(screen.getByRole('heading', { name: '机器人概念' })).toBeTruthy())
    const card = screen.getByRole('button', { name: '查看 广东鸿图 个股详情' })
    expect(card.textContent).toContain('涨停原因未直接提及所属题材')
    expect(within(card).queryByText('最相关')).toBeNull()
    expect(card.textContent).toContain('低空经济')
  })
})
