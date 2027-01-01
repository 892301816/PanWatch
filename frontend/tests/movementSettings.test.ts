import { describe, expect, it } from 'vitest'
import {
  PUSH_EVENT_TYPES,
  pushTypesSummary,
  selectedPushTypes,
  togglePushType,
} from '../src/components/movementSettings'

describe('movement notification type settings', () => {
  it('keeps old configs as all selected and supports clearing all', () => {
    expect(selectedPushTypes(undefined)).toEqual(PUSH_EVENT_TYPES.map(([key]) => key))
    expect(selectedPushTypes(null)).toHaveLength(5)
    expect(selectedPushTypes([])).toEqual([])
    expect(pushTypesSummary(undefined)).toBe('全部 5 类')
    expect(pushTypesSummary([])).toBe('未选择（不推送）')
  })

  it('toggles types independently and ignores unknown keys', () => {
    let selected: string[] = selectedPushTypes(undefined)
    selected = togglePushType(selected, 'volume_breakout')
    selected = togglePushType(selected, 'sector_resonance')
    selected = togglePushType(selected, 'high_dive')
    expect(selected).toEqual(['straight_surge', 'weak_to_strong'])
    expect(pushTypesSummary(selected)).toBe('直线拉升、弱转强')
    selected = togglePushType(selected, 'straight_surge')
    selected = togglePushType(selected, 'not_a_type')
    expect(selected).toEqual(['weak_to_strong'])
    expect(togglePushType(selected, 'weak_to_strong')).toEqual([])
    expect(selectedPushTypes(['weak_to_strong', 'weak_to_strong', 'bogus'])).toEqual(['weak_to_strong'])
  })
})
