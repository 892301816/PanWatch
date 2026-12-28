import { useEffect, useRef, useState } from 'react'
import { Activity } from 'lucide-react'
import IntradayMini from './IntradayMini'

interface MovementChartEvent {
  symbol: string
  trade_date?: string
  change_pct?: number | null
}

interface Props {
  event: MovementChartEvent
  date?: string
  trading?: boolean
}

const TZ = 'Asia/Shanghai'
const todayStr = () => new Date().toLocaleDateString('sv-SE', { timeZone: TZ })

export default function MovementIntradayChart({ event, date, trading }: Props) {
  const targetDate = date || event.trade_date
  const isTodayEvent = !targetDate || targetDate === todayStr()
  const [inView, setInView] = useState(false)
  const holderRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const element = holderRef.current
    if (!element) return
    if (typeof IntersectionObserver === 'undefined') {
      setInView(true)
      return
    }
    const observer = new IntersectionObserver(entries => {
      setInView(entries.some(entry => entry.isIntersecting))
    }, { rootMargin: '240px 0px' })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  return <div ref={holderRef} className="min-w-0">
    <div className="mb-1 flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[10px] leading-4 text-muted-foreground">
      <span className="inline-flex items-center gap-1"><Activity className="h-3 w-3" />分时走势</span>
      <span>
        {!isTodayEvent ? '历史分时' : trading ? '盘中每 30 秒刷新' : '当日分时'}
      </span>
    </div>
    {inView ? (
      <IntradayMini symbol={event.symbol} date={targetDate} pct={event.change_pct} detailed />
    ) : (
      <div className="flex h-[112px] items-center justify-center rounded border border-dashed border-border/50 text-[10px] text-muted-foreground">
        滚动到此处加载分时…
      </div>
    )}
  </div>
}
