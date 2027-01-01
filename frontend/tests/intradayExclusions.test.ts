import { describe, expect, it } from 'vitest'
import {
  exclusionPatchIfChanged,
  legacyExclusionTarget,
  legacyExclusionsPresent,
} from '../src/components/intradayExclusions'

describe('intraday exclusion migration', () => {
  const server = { exclude_st: false, exclude_chinext: false, exclude_star: true }

  it('keeps new users on server defaults', () => {
    const legacy = { exclude_st: null, exclude_chinext: null, exclude_star: null }
    expect(legacyExclusionsPresent(legacy)).toBe(false)
    expect(legacyExclusionTarget(server, legacy)).toEqual(server)
    expect(exclusionPatchIfChanged(server, server)).toEqual({})
  })

  it('migrates old local switches explicitly, including false values', () => {
    const legacy = { exclude_st: true, exclude_chinext: true, exclude_star: false }
    expect(legacyExclusionsPresent(legacy)).toBe(true)
    const target = legacyExclusionTarget(server, legacy)
    expect(target).toEqual({ exclude_st: true, exclude_chinext: true, exclude_star: false })
    expect(exclusionPatchIfChanged(server, target)).toEqual({
      exclude_st: true,
      exclude_chinext: true,
      exclude_star: false,
    })
  })

  it('fills only missing legacy keys from server', () => {
    const legacy = { exclude_st: null, exclude_chinext: true, exclude_star: null }
    expect(legacyExclusionTarget(server, legacy)).toEqual({
      exclude_st: false,
      exclude_chinext: true,
      exclude_star: true,
    })
  })
})
