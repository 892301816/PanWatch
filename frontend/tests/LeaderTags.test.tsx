import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import LeaderTags from '@/components/LeaderTags'

describe('LeaderTags', () => {
  it('renders combined 连板/领涨/人气 leader labels and hides empty tags', () => {
    const { container, rerender } = render(
      <LeaderTags
        tags={[
          { kind: 'streak', label: '连板龙头' },
          { kind: 'rising', label: '领涨龙头1', rank: 1 },
          { kind: 'hot', label: '人气龙头2', rank: 2 },
        ]}
      />,
    )
    expect(screen.getByLabelText('龙头标签')).toBeTruthy()
    expect(screen.getByText('连板龙头').className).toContain('is-streak')
    expect(screen.getByText('领涨龙头1').className).toContain('is-rising')
    expect(screen.getByText('人气龙头2').className).toContain('is-hot')
    rerender(<LeaderTags tags={[]} />)
    expect(container.textContent).toBe('')
  })
})
