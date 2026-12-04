import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight } from 'lucide-react'
import { screenerApi, type ScreenerHomeSummary } from '@panwatch/api'
import { useScreenerSentiment } from '@/hooks/use-screener-sentiment'

const candidateModes = { yijiner: '一进二', erjinsan: '二进三', weak_to_strong: '弱转强' }
const readError = '暂时读取失败'
const formatChange = (value?: number | null) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
const linkClass = 'inline-flex min-h-10 items-center gap-0.5 rounded text-xs text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring sm:min-h-7'

export default function HomeScreenerOverview() {
  const { sentiment, status } = useScreenerSentiment()
  const [summary, setSummary] = useState<ScreenerHomeSummary | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    let pending = false
    const load = () => {
      if (pending) return
      pending = true
      void screenerApi.homeSummary(controller.signal)
        .then(data => {
          if (controller.signal.aborted) return
          setSummary(data)
          setFailed(false)
        })
        .catch(() => { if (!controller.signal.aborted) setFailed(true) })
        .finally(() => { pending = false })
    }
    load()
    const timer = window.setInterval(() => { if (!document.hidden) load() }, 60000)
    return () => {
      controller.abort()
      window.clearInterval(timer)
    }
  }, [])

  const ladder = summary?.ladder
  const candidates = summary?.candidates
  const candidatePath = candidates
    ? '/screener?' + new URLSearchParams({ view: 'candidates', date: candidates.trade_date })
    : '/screener?view=candidates'
  const summaryStatus = failed ? readError : summary ? '暂无已保存记录' : '正在读取…'

  return <section className="mb-3 grid min-w-0 gap-3 md:grid-cols-3" aria-label="选股速览">
    <article className="card min-w-0 p-3" aria-label="接力情绪温度">
      <header className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">情绪温度</h2>
        <Link className={linkClass} to="/screener#market-sentiment">查看趋势 <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>
      </header>
      {sentiment ? <>
        <div className="mt-1 flex flex-wrap items-baseline gap-2">
          <strong className="text-3xl font-semibold leading-none tabular-nums">{sentiment.score ?? '—'}</strong>
          <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${sentiment.stage?.includes('退潮') ? 'bg-emerald-500/15 text-emerald-500' : 'bg-accent text-foreground'}`}>{sentiment.stage}</span>
          <time className="text-xs tabular-nums text-muted-foreground">{sentiment.trade_date}</time>
        </div>
        <p className="mt-2 text-xs leading-5 text-muted-foreground">
          涨停 {sentiment.zt_count ?? '—'} · 跌停 {sentiment.dt_count ?? '—'} · 最高 {sentiment.max_height ?? '—'} 板
        </p>
        <p className="text-xs leading-5 text-muted-foreground">
          炸板率 {sentiment.zhaban_rate == null ? '—' : `${sentiment.zhaban_rate}%`} · 昨涨停溢价 {formatChange(sentiment.prev_zt_premium)}
        </p>
        {(status === 'error' || status === 'empty') && <p className="text-xs text-muted-foreground">最近可用记录</p>}
      </> : <p role="status" className="mt-2 text-xs text-muted-foreground">{status === 'loading' ? '正在读取…' : status === 'error' ? readError : '暂无情绪记录'}</p>}
    </article>
    <article className="card min-w-0 p-3" aria-label="接力候选池速览">
      <header className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">接力候选池</h2>
        <Link className={linkClass} to={candidatePath}>打开候选池 <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>
      </header>
      {candidates ? <>
        <p className="mt-1 text-xs tabular-nums text-muted-foreground">
          <b className="text-foreground">{candidates.count} 只</b> · {candidates.trade_date.slice(5)} 入池 · {candidates.observation_date.slice(5)} 观察
        </p>
        <ul className="mt-1 divide-y divide-border/60">
          {candidates.items.map(item => <li key={item.symbol}>
            <Link className="flex min-h-8 items-center justify-between gap-2 rounded px-1 text-xs hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring" to={`${candidatePath}&symbol=${encodeURIComponent(item.symbol)}`}>
              <span className="truncate font-medium">{item.name || item.symbol}</span>
              <span className="shrink-0 tabular-nums text-muted-foreground">{candidateModes[item.mode]}{item.score != null && ` · ${item.score} 分`}</span>
            </Link>
          </li>)}
        </ul>
      </> : <p role="status" className="mt-2 text-xs text-muted-foreground">{summaryStatus}</p>}
    </article>
    <article className="card min-w-0 p-3" aria-label="连涨天梯速览">
      <header className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">连涨天梯</h2>
        <Link className={linkClass} to="/screener?view=ladder">打开天梯 <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>
      </header>
      {ladder ? <>
        <p className="mt-1 text-xs tabular-nums text-muted-foreground">{ladder.trade_date.slice(5)} · 入梯队 <b className="text-foreground">{ladder.limit_up} 只</b> · 最高 <b className="text-foreground">{ladder.max_days} 板</b></p>
        <ul className="mt-1 divide-y divide-border/60">
          {ladder.levels.map(level => <li key={level.days} className="flex min-h-8 items-center gap-2 text-xs">
            <span className="shrink-0 rounded bg-accent/60 px-1.5 py-0.5 font-medium">{level.days > 1 ? `${level.days} 板` : '首板'}</span>
            <span className="min-w-0 flex-1 truncate" title={level.names.join('、')}>{level.names.join('、')}</span>
            <span className="shrink-0 text-muted-foreground">{level.count} 只</span>
          </li>)}
        </ul>
      </> : <p role="status" className="mt-2 text-xs text-muted-foreground">{summaryStatus}</p>}
    </article>
  </section>
}
