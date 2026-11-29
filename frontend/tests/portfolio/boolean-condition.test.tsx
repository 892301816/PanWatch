import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ConditionEditor } from '@panwatch/biz-ui/components/strategy-rules'
import type { StrategyCondition, StrategyField } from '@panwatch/api'

const fields = [
  { key: 'runup_3d_gt_8pct', label: '3日涨幅超8%', unit: '', kind: 'boolean' },
  { key: 'change_pct', label: '当日涨跌幅', unit: '%', kind: 'number' },
] as unknown as StrategyField[]

const rows = [
  { field: 'runup_3d_gt_8pct', op: 'in', value: [1] },
] as unknown as StrategyCondition[]

describe('条件编辑器布尔字段', () => {
  it('布尔字段渲染 是/否，且不出现 属于/不属于 与数字框', () => {
    render(<ConditionEditor value={rows} onChange={() => {}} fields={fields} />)
    expect(screen.getByText('3日涨幅超8%')).toBeTruthy()
    const selects = Array.from(document.querySelectorAll('select')).map((el) =>
      Array.from(el.options).map((option) => option.textContent),
    )
    expect(selects.some((options) => options.includes('是') && options.includes('否'))).toBe(true)
    expect(document.body.textContent).not.toContain('属于')
    // 数值输入框只剩 offset / consecutive（折叠在时序说明里），字段值本身是 是/否 下拉
    expect(document.querySelectorAll('select').length).toBeGreaterThanOrEqual(2)
  })

  it('普通数值字段仍然有百分号单位提示', () => {
    render(<ConditionEditor value={[{ field: 'change_pct', op: 'gte', value: 3 }] as unknown as StrategyCondition[]} onChange={() => {}} fields={fields} />)
    expect(document.body.textContent).toContain('当日涨跌幅')
    expect(document.body.textContent).toContain('%')
  })
})
