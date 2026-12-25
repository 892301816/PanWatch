import type { CandidateItem, CandidatesResponse } from '@panwatch/api'

export type CandidateMode = 'yijiner' | 'erjinsan' | 'weak_to_strong' | 'weak_pullback'
export type CandidateEntry = { r: CandidateItem; m: CandidateMode }
export type CandidateRow = CandidateEntry & {
  modes: CandidateMode[]
  entries: CandidateEntry[]
}

export const candidateModes: CandidateMode[] = [
  'yijiner',
  'erjinsan',
  'weak_to_strong',
  'weak_pullback',
]

// 同一只股票可能同时满足弱转强与回调弱转强。合并为一行时优先展示信息更完整的回调弱转强，
// 但两个模式在筛选器里仍各自保留自己的候选记录。
const modePriority: Record<CandidateMode, number> = {
  yijiner: 0,
  erjinsan: 1,
  weak_pullback: 2,
  weak_to_strong: 3,
}

export function groupCandidateEntries(
  data: Pick<CandidatesResponse, CandidateMode>,
): Map<string, CandidateEntry[]> {
  const grouped = new Map<string, CandidateEntry[]>()
  for (const m of candidateModes) {
    for (const r of data[m] || []) {
      const entries = grouped.get(r.symbol)
      if (entries) entries.push({ r, m })
      else grouped.set(r.symbol, [{ r, m }])
    }
  }
  return grouped
}

export function buildCandidateRows(
  groups: ReadonlyMap<string, CandidateEntry[]>,
  mode: '全部' | CandidateMode,
  search: string,
): CandidateRow[] {
  const keyword = search.trim().toLocaleLowerCase()
  const rows: CandidateRow[] = []
  for (const entries of groups.values()) {
    const matching = entries.filter(({ m }) => mode === '全部' || m === mode)
    if (!matching.length) continue
    if (
      keyword &&
      !entries.some(
        ({ r }) =>
          r.symbol.includes(keyword) || r.name.toLocaleLowerCase().includes(keyword),
      )
    ) {
      continue
    }
    const primary = [...matching].sort((a, b) => modePriority[a.m] - modePriority[b.m])[0]
    rows.push({
      ...primary,
      modes: Array.from(new Set(matching.map(({ m }) => m))),
      entries: matching,
    })
  }
  return rows
}
