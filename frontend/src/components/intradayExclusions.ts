export type ExclusionKey = 'exclude_st' | 'exclude_chinext' | 'exclude_star'
export type ExclusionValues = Record<ExclusionKey, boolean>
export type ExclusionLegacyValues = Record<ExclusionKey, boolean | null>

export const EXCLUSION_KEYS: ExclusionKey[] = ['exclude_st', 'exclude_chinext', 'exclude_star']

export function legacyExclusionsPresent(legacy: ExclusionLegacyValues): boolean {
  return EXCLUSION_KEYS.some(key => legacy[key] != null)
}

/** 旧的列表排除开关有值就沿用；某个键没有旧值时使用服务端设置。 */
export function legacyExclusionTarget(
  server: ExclusionValues,
  legacy: ExclusionLegacyValues,
): ExclusionValues {
  return {
    exclude_st: legacy.exclude_st ?? server.exclude_st,
    exclude_chinext: legacy.exclude_chinext ?? server.exclude_chinext,
    exclude_star: legacy.exclude_star ?? server.exclude_star,
  }
}

export function exclusionPatchIfChanged(
  server: ExclusionValues,
  target: ExclusionValues,
): Partial<ExclusionValues> {
  const patch: Partial<ExclusionValues> = {}
  for (const key of EXCLUSION_KEYS) {
    if (server[key] !== target[key]) patch[key] = target[key]
  }
  return patch
}
