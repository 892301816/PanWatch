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
  is_limit_up: true,
  continue_day_cnt: 3,
  continue_day_text: '3连板',
  board_num: 3,
  limit_up_time: '09:31',
  seal_money: 169189730,
  price_change_ratio_pct: 9.9886,
  limit_up_reason: '机器人关节模组壳体+低空经济+创新基金',
}

// 同为 2 连板、没有进入人气龙头榜时，对象不带热榜字段
const eastStreakLeader = {
  thscode: '002017.SZ',
  ticker: '002017',
  name: '东信和平',
  is_limit_up: true,
  continue_day_cnt: 2,
  continue_day_text: '2连板',
  board_num: 2,
  limit_up_time: '09:58',
  seal_money: 72818353,
  price_change_ratio_pct: 10.0105,
  limit_up_reason: '后量子密码+数字身份安全+央企',
}

const hotLeader = {
  ...eastStreakLeader,
  hot_rank: 6,
  hot_theme_rank: 1,
  heat: '3633764',
  rank_change: 0,
  rank_trend: 'flat',
}

const hengbaoLeader = {
  ...robotLeader,
  thscode: '002104.SZ',
  ticker: '002104',
  name: '恒宝股份',
  continue_day_cnt: 2,
  continue_day_text: '2连板',
  board_num: 2,
  limit_up_time: '09:25',
  limit_up_reason: '量子安全+eSIM',
}

const payload = {
  trade_date: '2026-12-24',
  generated_at: '2026-12-24T20:00:00+08:00',
  stats: { themes: 2, streak_themes: 2, rising_themes: 0, hot_themes: 2 },
  stock_themes: {
    '002101.SZ': [
      { code: '885517.TI', name: '机器人概念', kind: 'concept', most_relevant: true, reason_hit: '关节模组' },
      { code: '885004.TI', name: '低空经济', most_relevant: false, reason_hit: null },
      { code: '885002.TI', name: '5G', most_relevant: false, reason_hit: null },
      { code: '885003.TI', name: '国企改革', most_relevant: false, reason_hit: null },
      { code: '885006.TI', name: '一体化压铸', most_relevant: false, reason_hit: null },
      { code: '885009.TI', name: '储能', most_relevant: false, reason_hit: null },
      { code: '885010.TI', name: '充电桩', most_relevant: false, reason_hit: null },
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
      hot_leaders: [hotLeader],
      rising_leaders: [],
      streak_leaders: [robotLeader],
    },
    {
      code: '885002.TI',
      name: '5G',
      max_board: 2,
      hot_leader: hotLeader,
      hot_leaders: [hotLeader],
      rising_leaders: [],
      streak_leaders: [hengbaoLeader, eastStreakLeader],
    },
  ],
}

const leaderButtons = () =>
  screen.getAllByRole('button', { name: /^查看 .* 个股详情$/ })

const leaderRow = (name: string) =>
  screen.getByRole('button', { name: `查看 ${name} 个股详情` }).closest('li')!

describe('ThemeAtlas', () => {
  beforeEach(() => {
    fetchAPI.mockReset()
    fetchAPI.mockResolvedValue(payload)
  })

  it('列出每只龙头全部题材在左侧、龙头在右侧，并合并角色、标注最相关和支持筛选搜索', async () => {
    render(<ThemeAtlas />)
    await waitFor(() => expect(screen.getByRole('button', { name: '查看 广东鸿图 个股详情' })).toBeTruthy())
    expect(fetchAPI).toHaveBeenCalledWith('/screener/theme-atlas', { timeoutMs: 60000 })

    // 去重后每只龙头一行：3 板在前，然后 2 板中有人气热榜排名的在前
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 广东鸿图 个股详情',
      '查看 东信和平 个股详情',
      '查看 恒宝股份 个股详情',
    ])
    expect(screen.getByText(/共 3 只龙头/)).toBeTruthy()

    // 左侧写在一起的是同一只龙头所属的全部题材，而不是每个题材各重复一张龙头卡
    const robotCard = screen.getByRole('button', { name: '查看 广东鸿图 个股详情' })
    const robotRow = leaderRow('广东鸿图')
    expect(robotRow.textContent).toContain('机器人概念')
    expect(robotRow.textContent).toContain('低空经济')
    expect(robotRow.textContent).toContain('5G')
    expect(robotRow.textContent).toContain('国企改革')
    expect(robotRow.textContent).toContain('一体化压铸')
    expect(robotRow.textContent).toContain('储能')
    // 默认折叠：只显示前 6 个，剩余 +1 可展开
    expect(robotRow.textContent).not.toContain('充电桩')
    expect(within(robotRow).getAllByText('最相关')).toHaveLength(1)
    expect(within(robotCard).getByText('连板龙头')).toBeTruthy()
    expect(within(robotCard).queryByText(/人气龙头/)).toBeNull()
    expect(robotCard.textContent).toContain('3连板')
    expect(robotCard.textContent).toContain('首封 09:31')
    expect(robotCard.textContent).toContain('封单 1.69 亿')
    const expand = within(robotRow).getByRole('button', { name: '展开广东鸿图全部题材' })
    expect(expand.textContent).toBe('+1')
    fireEvent.click(expand)
    expect(robotRow.textContent).toContain('充电桩')
    expect(within(robotRow).getByRole('button', { name: '收起广东鸿图全部题材' }).textContent).toBe('收起')
    fireEvent.click(within(robotRow).getByRole('button', { name: '收起广东鸿图全部题材' }))
    expect(robotRow.textContent).not.toContain('充电桩')

    // 同一只股票既在涨停池连板、又登上热榜人气龙头：只出现一次，合并展示两个角色
    const eastCard = screen.getByRole('button', { name: '查看 东信和平 个股详情' })
    const eastRow = leaderRow('东信和平')
    expect(eastRow.textContent).toContain('量子科技')
    expect(eastRow.textContent).toContain('5G')
    expect(eastRow.textContent).toContain('国企改革')
    expect(eastRow.textContent).toContain('机器人概念')
    expect(within(eastRow).getAllByText('最相关')).toHaveLength(1)
    expect(within(eastCard).getByText('连板龙头')).toBeTruthy()
    expect(within(eastCard).getByText('人气龙头1')).toBeTruthy()
    expect(eastCard.textContent).toContain('热榜 #6')
    expect(eastCard.textContent).toContain('热度 363.4 万')
    expect(within(eastRow).queryByRole('button', { name: /全部题材/ })).toBeNull()

    // 多龙头（至少两个角色）筛选只剩东信和平；人气龙头筛选也只剩它
    fireEvent.click(screen.getByRole('button', { name: '多龙头' }))
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 东信和平 个股详情',
    ])
    expect(screen.getByText(/共 1 只龙头 \/ 3/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '人气龙头' }))
    expect(leaderButtons()).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '连板龙头' }))
    expect(leaderButtons()).toHaveLength(3)
    fireEvent.click(screen.getByRole('button', { name: '全部' }))
    expect(leaderButtons()).toHaveLength(3)

    // 搜索题材名：低空经济只命中广东鸿图（它的所属题材里有低空经济）
    fireEvent.change(screen.getByLabelText('搜索龙头或题材'), { target: { value: '低空经济' } })
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 广东鸿图 个股详情',
    ])
    // 搜索龙头名打开个股详情
    fireEvent.change(screen.getByLabelText('搜索龙头或题材'), { target: { value: '东信' } })
    expect(leaderButtons()).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '查看 东信和平 个股详情' }))
    expect(screen.getByTestId('stock-modal').textContent).toBe('东信和平')
  })

  it('shows error state and allows retrying', async () => {
    fetchAPI.mockRejectedValueOnce(new Error('官方接口超时'))
    render(<ThemeAtlas />)
    await waitFor(() => expect(screen.getByText(/题材版图读取失败/)).toBeTruthy())
    expect(screen.getByText(/官方接口超时/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '重新取数' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '查看 广东鸿图 个股详情' })).toBeTruthy())
    expect(fetchAPI).toHaveBeenLastCalledWith('/screener/theme-atlas?refresh=true', { timeoutMs: 60000 })
  })

  it('filters leaders by the theme dropdown and combines with role filters', async () => {
    render(<ThemeAtlas />)
    await waitFor(() => expect(screen.getByRole('button', { name: '查看 广东鸿图 个股详情' })).toBeTruthy())
    const select = screen.getByRole('combobox', { name: '按题材筛选' }) as HTMLSelectElement
    const options = Array.from(select.options).map(option => option.textContent)
    expect(options[0]).toBe('全部题材')
    expect(options).toContain('5G（3）')
    expect(options).toContain('机器人概念（2）')
    expect(options).toContain('低空经济（1）')
    expect(options).toContain('数字货币（1）')
    expect(select.value).toBe('')

    // 选低空经济：只保留所属题材含低空经济的广东鸿图
    fireEvent.change(select, { target: { value: '885004.TI' } })
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 广东鸿图 个股详情',
    ])
    expect(screen.getByText(/共 1 只龙头 \/ 3/)).toBeTruthy()
    expect(leaderRow('广东鸿图').textContent).toContain('低空经济')

    // 与角色筛选组合：低空经济 ∩ 人气龙头为空
    fireEvent.click(screen.getByRole('button', { name: '人气龙头' }))
    expect(screen.queryAllByRole('button', { name: /^查看 .* 个股详情$/ })).toHaveLength(0)
    expect(screen.getByText('没有符合条件的龙头')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '全部' }))

    // 切换为数字货币：只剩恒宝股份
    fireEvent.change(select, { target: { value: '885008.TI' } })
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 恒宝股份 个股详情',
    ])
    // 切回全部题材恢复 3 只
    fireEvent.change(select, { target: { value: '' } })
    expect(leaderButtons()).toHaveLength(3)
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
    await waitFor(() => expect(screen.getByRole('button', { name: '查看 广东鸿图 个股详情' })).toBeTruthy())
    const row = leaderRow('广东鸿图')
    expect(row.textContent).toContain('涨停原因未直接提及所属题材')
    expect(within(row).queryByText('最相关')).toBeNull()
    expect(row.textContent).toContain('机器人概念')
    expect(row.textContent).toContain('低空经济')
  })

  it('shows industry themes, ranked rising/hot leaders and non-limit-up leaders', async () => {
    const keheng = {
      thscode: '300340.SZ',
      ticker: '300340',
      name: '科恒股份',
      is_limit_up: true,
      continue_day_cnt: 1,
      continue_day_text: '首板',
      board_num: null,
      limit_up_time: '09:31',
      seal_money: 120000000,
      price_change_ratio_pct: 20.03,
      limit_up_reason: '锂电池材料',
      rising_rank: 1,
      change_5d_pct: 17.45,
    }
    const shenyang = {
      thscode: '002580.SZ',
      ticker: '002580',
      name: '圣阳股份',
      is_limit_up: false,
      continue_day_cnt: 0,
      continue_day_text: '未涨停',
      board_num: null,
      limit_up_time: null,
      seal_money: null,
      price_change_ratio_pct: 5.68,
      limit_up_reason: null,
      hot_rank: 70,
      heat: '897673',
      rank_change: 0,
      rank_trend: 'flat',
      hot_theme_rank: 1,
      change_5d_pct: 10.0,
    }
    const xiwu = {
      thscode: '688778.SH',
      ticker: '688778',
      name: '厦钨新能',
      is_limit_up: false,
      continue_day_cnt: 0,
      continue_day_text: '未涨停',
      board_num: null,
      limit_up_time: null,
      seal_money: null,
      price_change_ratio_pct: 9.03,
      limit_up_reason: null,
      rising_rank: 2,
      change_5d_pct: 16.03,
    }
    const shangshui = {
      ...xiwu,
      thscode: '301513.SZ',
      ticker: '301513',
      name: '尚水智能',
      price_change_ratio_pct: 8.27,
      rising_rank: 3,
      change_5d_pct: 11.88,
    }
    fetchAPI.mockResolvedValue({
      trade_date: '2026-12-25',
      stats: { themes: 2, streak_themes: 0, rising_themes: 1, hot_themes: 2, industry_themes: 1 },
      stock_themes: {
        '002580.SZ': [
          { code: '881281.TI', name: '电池', kind: 'industry', most_relevant: true, reason_hit: null },
          { code: '885710.TI', name: '锂电池概念', kind: 'concept', most_relevant: false, reason_hit: null },
        ],
        '688778.SH': [
          { code: '881281.TI', name: '电池', kind: 'industry', most_relevant: true, reason_hit: null },
        ],
        '301513.SZ': [
          { code: '881281.TI', name: '电池', kind: 'industry', most_relevant: true, reason_hit: null },
        ],
        '300340.SZ': [
          { code: '881281.TI', name: '电池', kind: 'industry', most_relevant: true, reason_hit: '锂电池' },
        ],
      },
      items: [
        {
          code: '881281.TI',
          name: '电池',
          kind: 'industry',
          max_board: 0,
          hot_leader: shenyang,
          hot_leaders: [shenyang],
          rising_leaders: [keheng, xiwu, shangshui],
          streak_leaders: [],
        },
        {
          code: '885710.TI',
          name: '锂电池概念',
          kind: 'concept',
          max_board: 0,
          hot_leader: { ...shenyang, hot_theme_rank: 2 },
          hot_leaders: [{ ...shenyang, hot_theme_rank: 2 }],
          rising_leaders: [],
          streak_leaders: [],
        },
      ],
    })
    render(<ThemeAtlas />)
    await waitFor(() => expect(screen.getByRole('button', { name: '查看 圣阳股份 个股详情' })).toBeTruthy())
    const select = screen.getByRole('combobox', { name: '按题材筛选' }) as HTMLSelectElement
    const options = Array.from(select.options).map(option => option.textContent)
    expect(options).toContain('电池 · 行业（4）')
    expect(options).toContain('锂电池概念（1）')
    // 涨停股置顶，其余按热榜/5日涨幅排序
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 科恒股份 个股详情',
      '查看 圣阳股份 个股详情',
      '查看 厦钨新能 个股详情',
      '查看 尚水智能 个股详情',
    ])
    const kehengCard = screen.getByRole('button', { name: '查看 科恒股份 个股详情' })
    expect(within(kehengCard).getByText('领涨龙头1')).toBeTruthy()
    expect(kehengCard.textContent).toContain('首板')
    expect(kehengCard.textContent).toContain('首封 09:31')

    const shenyangCard = screen.getByRole('button', { name: '查看 圣阳股份 个股详情' })
    const shenyangRow = leaderRow('圣阳股份')
    expect(shenyangRow.textContent).toContain('电池')
    expect(shenyangRow.textContent).toContain('行业')
    expect(shenyangRow.textContent).toContain('锂电池概念')
    expect(within(shenyangCard).getByText('人气龙头1')).toBeTruthy()
    expect(shenyangCard.textContent).toContain('未涨停')
    expect(shenyangCard.textContent).toContain('5日 +10.00%')
    expect(shenyangCard.textContent).toContain('热榜 #70')
    expect(shenyangCard.textContent).toContain('+5.68%')
    expect(shenyangCard.textContent).not.toContain('首封')

    const xiwuCard = screen.getByRole('button', { name: '查看 厦钨新能 个股详情' })
    expect(within(xiwuCard).getByText('领涨龙头2')).toBeTruthy()
    expect(xiwuCard.textContent).toContain('5日 +16.03%')
    expect(xiwuCard.textContent).toContain('未涨停')
    expect(xiwuCard.textContent).not.toContain('首封')
    expect(within(xiwuCard).queryByText(/人气龙头/)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '领涨龙头' }))
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 科恒股份 个股详情',
      '查看 厦钨新能 个股详情',
      '查看 尚水智能 个股详情',
    ])
    fireEvent.click(screen.getByRole('button', { name: '涨停' }))
    expect(leaderButtons().map(button => button.getAttribute('aria-label'))).toEqual([
      '查看 科恒股份 个股详情',
    ])
    fireEvent.click(screen.getByRole('button', { name: '人气龙头' }))
    expect(leaderButtons()).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: '全部' }))

    // 同一只股票在不同题材里排名不同：按题材筛选时显示该题材下的排名
    fireEvent.change(select, { target: { value: '885710.TI' } })
    expect(leaderButtons()).toHaveLength(1)
    expect(
      within(screen.getByRole('button', { name: '查看 圣阳股份 个股详情' })).getByText('人气龙头2'),
    ).toBeTruthy()
    fireEvent.change(select, { target: { value: '881281.TI' } })
    expect(leaderButtons()).toHaveLength(4)
    expect(
      within(screen.getByRole('button', { name: '查看 圣阳股份 个股详情' })).getByText('人气龙头1'),
    ).toBeTruthy()
  })
})
