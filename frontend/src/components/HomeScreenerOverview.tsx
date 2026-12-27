import { useEffect, useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { Activity, ChevronRight, Flame, Layers } from 'lucide-react'
import { screenerApi, type ScreenerHomeSummary } from '@panwatch/api'
import { useScreenerSentiment } from '@/hooks/use-screener-sentiment'

const candidateModes: Record<string, string> = { yijiner: '一进二', erjinsan: '二进三', weak_to_strong: '弱转强', weak_pullback: '回调弱转强' }
const readError = '暂时读取失败'
const formatChange = (value?: number | null) => value == null ? '--' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
const linkClass = 'inline-flex min-h-10 items-center gap-0.5 rounded text-xs text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring sm:min-h-7'

function Sparkline({ values, className = 'text-rose-300' }: { values: number[]; className?: string }) {
  const id = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  if (values.length < 2) return null
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = Math.max(1, max - min)
  const points = values.map((value, index) => ({
    x: (index / (values.length - 1)) * 160,
    y: 36 - ((value - min) / span) * 30,
  }))
  const line = points.map((point, index) => `${index === 0 ? 'M' : 'L'} ${point.x.toFixed(1)} ${point.y.toFixed(1)}`).join(' ')
  const area = `${line} L 160 44 L 0 44 Z`
  const last = points[points.length - 1]
  return (
    <svg viewBox="0 0 160 44" className={`mt-2 h-11 w-full ${className}`} preserveAspectRatio="none" role="img" aria-label={`近 ${values.length} 日趋势`}>
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="currentColor" stopOpacity="0.28" />
          <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={area} fill={`url(#${id})`} />
      <path d={line} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
      <circle cx={last.x} cy={last.y} r="2.4" fill="currentColor" />
    </svg>
  )
}

export default function HomeScreenerOverview() {
  const { sentiment, history, status } = useScreenerSentiment(undefined, 20)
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
  const trend = (history?.points || []).map(point => point.score).filter((score): score is number => typeof score === 'number')

  return <section className="dashboard-overview" aria-label="选股速览">
    <article className="card dashboard-overview-card dashboard-overview-sentiment" aria-label="接力情绪温度">
      <header className="dashboard-overview-head flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-1.5 text-sm font-semibold"><Activity className="h-4 w-4 text-rose-400" aria-hidden="true" />情绪温度</h2>
        <Link className={linkClass} to="/screener#market-sentiment">查看趋势 <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>
      </header>
      {sentiment ? <>
        <div className="dashboard-score-row mt-1 flex flex-wrap items-baseline gap-2">
          <strong className="dashboard-score-big text-4xl font-semibold leading-none tabular-nums">{sentiment.score ?? '--'}</strong>
          <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${String(sentiment.stage || '').includes('退潮') ? 'bg-emerald-500/15 text-emerald-500' : 'bg-accent text-foreground'}`}>{sentiment.stage}</span>
          <time className="ml-auto text-xs tabular-nums text-muted-foreground">{sentiment.trade_date}</time>
        </div>
        {trend.length >= 2 && <Sparkline values={trend} className={String(sentiment.stage || '').includes('退潮') ? 'text-emerald-400' : 'text-rose-400'} />}
        <div className="dashboard-chip-row mt-2 flex flex-wrap gap-1.5 text-[11px]">
          <span className="rounded bg-rose-500/10 px-1.5 py-0.5 text-rose-300">涨停 {sentiment.zt_count ?? '--'}</span>
          <span className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-emerald-300">跌停 {sentiment.dt_count ?? '--'}</span>
          <span className="rounded bg-accent px-1.5 py-0.5 text-muted-foreground">炸板 {sentiment.zhaban_rate == null ? '--' : `${sentiment.zhaban_rate}%`}</span>
          <span className="rounded bg-accent px-1.5 py-0.5 text-muted-foreground">最高 {sentiment.max_height ?? '--'} 板</span>
          <span className="rounded bg-accent px-1.5 py-0.5 text-muted-foreground">溢价 {formatChange(sentiment.prev_zt_premium)}</span>
        </div>
        {sentiment.board_env && <div className="dashboard-env-row mt-2 flex items-center justify-between gap-2 rounded-md border border-border/60 bg-muted/20 px-2 py-1.5 text-[11px]">
          <span className="text-muted-foreground">打板环境</span>
          <b className={sentiment.board_env.level === 'avoid' ? 'text-amber-400' : sentiment.board_env.level === 'normal' ? 'text-rose-400' : 'text-sky-400'}>{sentiment.board_env.label}</b>
        </div>}
        {(status === 'error' || status === 'empty') && <p className="text-xs text-muted-foreground">最近可用记录</p>}
      </> : <p role="status" className="mt-2 text-xs text-muted-foreground">{status === 'loading' ? '正在读取…' : status === 'error' ? readError : '暂无情绪记录'}</p>}
    </article>

    <article className="card dashboard-overview-card dashboard-overview-candidates" aria-label="接力候选池速览">
      <header className="dashboard-overview-head flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-1.5 text-sm font-semibold"><Flame className="h-4 w-4 text-amber-400" aria-hidden="true" />接力候选池</h2>
        <Link className={linkClass} to={candidatePath}>打开候选池 <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>
      </header>
      {candidates ? <>
        <p className="dashboard-overview-meta mt-1 text-xs tabular-nums text-muted-foreground">
          <b className="text-foreground">{candidates.count} 只</b> · {candidates.trade_date.slice(5)} 入池 · {candidates.observation_date.slice(5)} 观察
        </p>
        <ul className="dashboard-candidate-list mt-2 space-y-2">
          {candidates.items.map(item => <li key={item.symbol}>
            <Link className="group block rounded px-1 py-0.5 hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring" to={`${candidatePath}&symbol=${encodeURIComponent(item.symbol)}`}>
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="truncate font-medium">{item.name || item.symbol}</span>
                <span className="shrink-0 tabular-nums text-muted-foreground">{candidateModes[item.mode]}{item.score != null && ` · ${item.score}分`}</span>
              </div>
              <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-muted" aria-hidden="true">
                <div className="h-full rounded-full bg-gradient-to-r from-amber-400 to-rose-500" style={{ width: `${Math.max(4, Math.min(100, item.score ?? 0))}%` }} />
              </div>
            </Link>
          </li>)}
        </ul>
      </> : <p role="status" className="mt-2 text-xs text-muted-foreground">{summaryStatus}</p>}
    </article>

    <article className="card dashboard-overview-card dashboard-overview-ladder" aria-label="连涨天梯速览">
      <header className="dashboard-overview-head flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-1.5 text-sm font-semibold"><Layers className="h-4 w-4 text-sky-400" aria-hidden="true" />连涨天梯</h2>
        <Link className={linkClass} to="/screener?view=ladder">打开天梯 <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" /></Link>
      </header>
      {ladder ? <>
        <p className="dashboard-overview-meta mt-1 text-xs tabular-nums text-muted-foreground">{ladder.trade_date.slice(5)} · 天梯 <b className="text-foreground">{ladder.limit_up} 只</b> · 最高 <b className="text-foreground">{ladder.max_days} 板</b></p>
        <ul className="dashboard-ladder-list mt-2 space-y-1.5 text-xs">
          {ladder.levels.map(level => <li key={level.days} className="flex items-start gap-2">
            <span className="w-11 shrink-0 rounded bg-accent/60 px-1.5 py-0.5 text-center text-[10.5px] font-medium">{level.days > 1 ? `${level.days} 板` : '首板'}</span>
            <span className="min-w-0 flex-1 truncate text-muted-foreground" title={level.names.join('、')}>{level.names.length ? level.names.join('、') : '—'}</span>
            <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground">{level.count} 只</span>
          </li>)}
        </ul>
      </> : <p role="status" className="mt-2 text-xs text-muted-foreground">{summaryStatus}</p>}
    </article>
  </section>
}
