const SHANGHAI_CLOCK = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Shanghai',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

export function shanghaiMinutes(date: Date = new Date()) {
  const parts = SHANGHAI_CLOCK.formatToParts(date)
  const hour = Number(parts.find(part => part.type === 'hour')?.value || 0) % 24
  const minute = Number(parts.find(part => part.type === 'minute')?.value || 0)
  return hour * 60 + minute
}

/** 跟踪看板从 9:15 集合竞价开始轮询，到 15:00 收盘结束。 */
export function inDecisionWindow(date: Date = new Date()) {
  const minutes = shanghaiMinutes(date)
  return minutes >= 9 * 60 + 15 && minutes <= 15 * 60
}
