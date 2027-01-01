/** 消息推送事件类型：与后端 EVENT_TYPES 保持一致；空选择表示不推送。 */
export const PUSH_EVENT_TYPES: Array<[string, string]> = [
  ['straight_surge', '直线拉升'],
  ['weak_to_strong', '弱转强'],
  ['volume_breakout', '放量突破'],
  ['sector_resonance', '板块共振'],
  ['high_dive', '高台跳水'],
]

const VALID_TYPES = new Set(PUSH_EVENT_TYPES.map(([key]) => key))

/** 旧设置没有 notify_event_types 时，保持原先“全部类型都推送”的行为。 */
export function selectedPushTypes(value?: string[] | null): string[] {
  if (value == null) return PUSH_EVENT_TYPES.map(([key]) => key)
  const selected = new Set(value.filter(key => VALID_TYPES.has(key)))
  return PUSH_EVENT_TYPES.map(([key]) => key).filter(key => selected.has(key))
}

export function togglePushType(value: string[] | null | undefined, key: string): string[] {
  if (!VALID_TYPES.has(key)) return selectedPushTypes(value)
  const selected = selectedPushTypes(value)
  return selected.includes(key) ? selected.filter(item => item !== key) : [...selected, key]
}

export function pushTypesSummary(value?: string[] | null): string {
  const selected = selectedPushTypes(value)
  if (selected.length === PUSH_EVENT_TYPES.length) return `全部 ${selected.length} 类`
  if (selected.length === 0) return '未选择（不推送）'
  const labels = new Map(PUSH_EVENT_TYPES)
  return selected.map(key => labels.get(key) || key).join('、')
}
