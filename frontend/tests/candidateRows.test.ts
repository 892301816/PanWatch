import { describe, expect, it } from 'vitest'

import {
  buildCandidateRows,
  groupCandidateEntries,
} from '@/components/candidateRows'

const data = {
  yijiner: [{ symbol: '002012', name: '凯恩股份', score: 100 }],
  erjinsan: [],
  weak_to_strong: [{ symbol: '002979', name: '雷赛智能', score: null }],
  weak_pullback: [{ symbol: '002979', name: '雷赛智能', score: 52 }],
}

describe('candidateRows', () => {
  it('merges one stock present in both weak modes into one row', () => {
    const rows = buildCandidateRows(groupCandidateEntries(data), '全部', '')
    expect(rows.map(row => row.r.symbol)).toEqual(['002012', '002979'])
    const merged = rows.find(row => row.r.symbol === '002979')!
    expect(merged.modes).toEqual(['weak_to_strong', 'weak_pullback'])
    expect(merged.entries).toHaveLength(2)
    // 默认取信息更完整的回调弱转强详情，避免再出现两条同股记录
    expect(merged.m).toBe('weak_pullback')
    expect(merged.r.score).toBe(52)
  })

  it('keeps each mode filter showing the matching record for that mode', () => {
    const groups = groupCandidateEntries(data)
    const weak = buildCandidateRows(groups, 'weak_to_strong', '')
    expect(weak).toHaveLength(1)
    expect(weak[0].r.score).toBeNull()
    expect(weak[0].modes).toEqual(['weak_to_strong'])

    const pullback = buildCandidateRows(groups, 'weak_pullback', '')
    expect(pullback).toHaveLength(1)
    expect(pullback[0].r.score).toBe(52)
    expect(pullback[0].modes).toEqual(['weak_pullback'])
  })

  it('searches name or code across all merged entries', () => {
    const groups = groupCandidateEntries(data)
    expect(buildCandidateRows(groups, '全部', '0029').map(row => row.r.symbol)).toEqual(['002979'])
    expect(buildCandidateRows(groups, '全部', '雷赛').map(row => row.r.symbol)).toEqual(['002979'])
    expect(buildCandidateRows(groups, '全部', '不存在')).toEqual([])
  })
})
