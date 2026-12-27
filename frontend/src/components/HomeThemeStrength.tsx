import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, Flame, X } from 'lucide-react'
import { fetchAPI } from '@panwatch/api'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'

type Leader = {
  symbol: string
  name: string
  days?: number
  change_pct?: number
  is_zt?: boolean
  tag?: string
  leader_score?: number
  leader_reasons?: string[]
}

type ThemeItem = {
  code: string
  name: string
  score: number
  stage: string
  action?: string
  members?: number
  change_pct?: number
  zt_today: number
  zt_prev: number
  max_days: number
  ladder?: number
  breadth?: number
  amount_share?: number
  first_seal?: string
  accel?: number
  tips?: string[]
  risks?: string[]
  parts?: Record<string, number>
  leaders?: Leader[]
}

type StrengthResponse = { trade_date?: string; items?: ThemeItem[] }
type AiResponse = { available?: boolean; summary?: string; at?: string }

const stageTone = (stage: string) => {
  if (stage.includes('主升')) return 'bg-rose-500/15 text-rose-300'
  if (stage.includes('发酵')) return 'bg-amber-500/15 text-amber-300'
  if (stage.includes('分歧')) return 'bg-sky-500/15 text-sky-300'
  return 'bg-muted text-muted-foreground'
}

const fmt = (value?: number | null, digits = 1) => value == null || Number.isNaN(Number(value)) ? '--' : Number(value).toFixed(digits)
const sealText = (value?: string) => {
  const digits = (value || '').replace(/[^0-9]/g, '')
  return digits.length >= 6 ? `${digits.slice(0, 2)}:${digits.slice(2, 4)}` : (value || '--')
}

export default function HomeThemeStrength() {
  const [data, setData] = useState<StrengthResponse | null>(null)
  const [ai, setAi] = useState<AiResponse | null>(null)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState<ThemeItem | null>(null)
  const [stock, setStock] = useState<{ symbol: string; name: string } | null>(null)

  useEffect(() => {
    let alive = true
    const load = () => {
      void fetchAPI<StrengthResponse>('/screener/themes/strength?limit=10')
        .then(res => { if (alive) { setData(res); setFailed(false) } })
        .catch(() => { if (alive) setFailed(true) })
      void fetchAPI<AiResponse>('/screener/themes/strength/ai')
        .then(res => { if (alive) setAi(res) })
        .catch(() => undefined)
    }
    load()
    const timer = window.setInterval(() => { if (!document.hidden) load() }, 5 * 60 * 1000)
    return () => { alive = false; window.clearInterval(timer) }
  }, [])

  const items = (data?.items || []).slice(0, 10)

  return <>
    <section className="card dashboard-panel dashboard-theme-panel min-w-0" aria-label="题材强度速览">
      <header className="dashboard-panel-head flex flex-wrap items-center gap-2">
        <Flame className="h-4 w-4 text-orange-400" aria-hidden="true" />
        <h2 className="text-sm font-semibold">题材强度</h2>
        {data?.trade_date && <span className="text-[11px] text-muted-foreground">{data.trade_date} · 取选股题材强度前 10</span>}
        <Link className="ml-auto inline-flex min-h-10 items-center gap-0.5 rounded text-xs text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring sm:min-h-7" to="/screener?view=boards">
          查看完整题材强度 <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
        </Link>
      </header>

      {items.length > 0 ? <ol className="dashboard-theme-list mt-3 grid min-w-0 gap-1.5 lg:grid-cols-2">
        {items.map((item, index) => <li key={item.code} className="min-w-0">
          <button
            type="button"
            onClick={() => setSelected(item)}
            className="dashboard-theme-row flex w-full min-w-0 items-center gap-2 rounded-md border border-border/60 bg-muted/20 px-2 py-2 text-left transition-colors hover:border-primary/40 hover:bg-accent/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label={`查看 ${item.name} 题材详情`}
          >
            <span className="dashboard-theme-rank w-5 shrink-0 text-center text-[10px] font-semibold tabular-nums text-muted-foreground">#{index + 1}</span>
            <span className="min-w-0 flex-1">
              <span className="flex min-w-0 items-center gap-1.5 text-xs">
                <span className="min-w-0 flex-1 truncate font-medium" title={item.name}>{item.name}</span>
                <span className={`shrink-0 rounded px-1 py-0.5 text-[9.5px] ${stageTone(item.stage || '')}`}>{item.stage}</span>
                <b className="dashboard-theme-score w-7 shrink-0 text-right text-sm font-semibold tabular-nums">{item.score.toFixed(0)}</b>
              </span>
              <span className="dashboard-theme-bar mt-1 block h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden="true">
                <span className="block h-full rounded-full bg-gradient-to-r from-orange-400 to-rose-500" style={{ width: `${Math.max(4, Math.min(100, item.score))}%` }} />
              </span>
              <span className="mt-1 flex flex-wrap gap-x-2 text-[10px] text-muted-foreground">
                <span>涨停 {item.zt_today}</span>
                {item.max_days > 1 && <span>最高 {item.max_days} 板</span>}
                {(item.leaders || []).length > 0 && <span className="min-w-0 truncate">龙头 {(item.leaders || []).slice(0, 3).map(leader => leader.name).join('、')}</span>}
              </span>
            </span>
          </button>
        </li>)}
      </ol> : <p role="status" className="mt-2 text-xs text-muted-foreground">{failed ? '题材强度读取失败' : '正在读取题材强度…'}</p>}

      {ai?.available && ai.summary && <p className="dashboard-theme-ai mt-2 line-clamp-2 text-[11px] leading-5 text-muted-foreground">
        <span className="mr-1 rounded bg-primary/10 px-1 py-0.5 text-[10px] text-primary">AI</span>{ai.summary}
      </p>}
    </section>

    {selected && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-3" role="dialog" aria-modal="true" aria-label={`${selected.name} 题材详情`} onClick={() => setSelected(null)}>
      <div className="max-h-[86vh] w-full max-w-2xl overflow-y-auto rounded-xl border border-border bg-background p-4 shadow-2xl" onClick={event => event.stopPropagation()}>
        <div className="flex items-start gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-semibold">{selected.name}</h3>
              <span className={`rounded border px-1.5 py-0.5 text-[10px] ${stageTone(selected.stage || '')}`}>{selected.stage}</span>
              <b className="ml-auto text-2xl font-semibold tabular-nums">{selected.score.toFixed(0)}</b>
            </div>
            {selected.action && <p className="mt-1 text-[11.5px] text-muted-foreground">{selected.action}</p>}
          </div>
          <button type="button" aria-label="关闭题材详情" onClick={() => setSelected(null)} className="rounded p-1 text-muted-foreground hover:bg-accent/40 hover:text-foreground"><X className="h-4 w-4" /></button>
        </div>

        <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1.5 rounded-md border border-border/50 bg-muted/20 p-2 text-[11px] sm:grid-cols-4">
          <div><dt className="text-muted-foreground">成分股</dt><dd>{selected.members ?? '--'} 只</dd></div>
          <div><dt className="text-muted-foreground">今日涨停</dt><dd>{selected.zt_today} 只</dd></div>
          <div><dt className="text-muted-foreground">昨日涨停</dt><dd>{selected.zt_prev} 只</dd></div>
          <div><dt className="text-muted-foreground">最高板</dt><dd>{selected.max_days} 板</dd></div>
          <div><dt className="text-muted-foreground">梯队</dt><dd>{selected.ladder ?? '--'} 只</dd></div>
          <div><dt className="text-muted-foreground">首封</dt><dd>{sealText(selected.first_seal)}</dd></div>
          <div><dt className="text-muted-foreground">均涨</dt><dd>{fmt(selected.change_pct)}%</dd></div>
          <div><dt className="text-muted-foreground">额占比</dt><dd>{fmt(selected.amount_share, 2)}%</dd></div>
        </dl>

        {selected.parts && Object.keys(selected.parts).length > 0 && <div className="mt-3">
          <div className="text-[11.5px] font-medium">评分构成</div>
          <div className="mt-1.5 grid grid-cols-2 gap-1.5 sm:grid-cols-5">
            {Object.entries(selected.parts).map(([label, value]) => {
              const max = label.includes('涨停结构') ? 32 : label.includes('龙头高度') || label.includes('板块宽度') ? 20 : 15
              return <div key={label} className="rounded-md border border-border/50 bg-muted/20 px-1.5 py-1.5">
                <div className="text-[9.5px] leading-none text-muted-foreground">{label}</div>
                <div className="mt-1 text-[11px] tabular-nums">{fmt(value, 1)}<span className="text-[9px] text-muted-foreground">/{max}</span></div>
                <div className="mt-1 h-1 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary/70" style={{ width: `${Math.min(100, (value / max) * 100)}%` }} /></div>
              </div>
            })}
          </div>
        </div>}

        {(selected.tips || []).length > 0 && <ul className="mt-3 space-y-1 text-[11px] text-muted-foreground">
          {(selected.tips || []).map(tip => <li key={tip}>· {tip}</li>)}
        </ul>}
        {(selected.risks || []).length > 0 && <ul className="mt-1.5 space-y-1 text-[11px] text-amber-500">
          {(selected.risks || []).map(risk => <li key={risk}>⚠ {risk}</li>)}
        </ul>}

        {(selected.leaders || []).length > 0 && <div className="mt-3">
          <div className="mb-1.5 flex items-center justify-between">
            <h4 className="text-[11.5px] font-medium">龙头 / 前排（{selected.leaders!.length}）</h4>
            <span className="text-[10px] text-muted-foreground">按连板高度、首封时间排序</span>
          </div>
          <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
            {(selected.leaders || []).slice(0, 10).map(leader => <button
              key={leader.symbol}
              type="button"
              onClick={() => setStock({ symbol: leader.symbol, name: leader.name })}
              className="min-w-0 rounded-md border border-border/50 bg-muted/20 px-2 py-1.5 text-left transition-colors hover:border-primary/40 hover:bg-accent/30"
              title={leader.leader_reasons?.join(' · ') || leader.name}
            >
              <span className="flex items-center justify-between gap-1">
                <span className="truncate text-[11px] font-medium">{leader.name}</span>
                <span className={`shrink-0 rounded px-1 py-0.5 text-[9.5px] leading-none ${leader.tag === '龙头' ? 'bg-rose-500/20 text-rose-300' : 'bg-muted text-muted-foreground'}`}>{leader.tag || (leader.is_zt ? `${leader.days || 1}板` : '前排')}</span>
              </span>
              <span className="mt-0.5 flex items-center justify-between text-[10px] text-muted-foreground">
                <span>{leader.symbol}</span>
                <span className={(leader.change_pct ?? 0) >= 0 ? 'text-rose-400' : 'text-emerald-400'}>{fmt(leader.change_pct)}%</span>
              </span>
            </button>)}
          </div>
        </div>}
      </div>
    </div>}

    <StockInsightModal
      open={Boolean(stock)}
      onOpenChange={(open: boolean) => { if (!open) setStock(null) }}
      symbol={stock?.symbol || ''}
      market="CN"
      stockName={stock?.name || ''}
      hasPosition={false}
    />
  </>
}
