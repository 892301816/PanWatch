import { describe, expect, it } from 'vitest'
import { inDecisionWindow, shanghaiMinutes } from '../src/components/candidateTrackingTime'

describe('candidate tracking polling window', () => {
  it('covers auction through close in Shanghai time', () => {
    // 2026-12-31 是周四；UTC + 8 = 上海时间。
    expect(inDecisionWindow(new Date('2026-12-31T01:14:00Z'))).toBe(false)
    expect(inDecisionWindow(new Date('2026-12-31T01:15:00Z'))).toBe(true)
    expect(inDecisionWindow(new Date('2026-12-31T03:30:00Z'))).toBe(true)
    expect(inDecisionWindow(new Date('2026-12-31T04:00:00Z'))).toBe(true)
    expect(inDecisionWindow(new Date('2026-12-31T07:00:00Z'))).toBe(true)
    expect(inDecisionWindow(new Date('2026-12-31T07:01:00Z'))).toBe(false)
    expect(shanghaiMinutes(new Date('2026-12-31T16:30:00Z'))).toBe(30)
  })
})
