import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, ChevronDown, Loader2, Play, RefreshCw, Sparkles } from 'lucide-react'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'
import StrategyAnchorsPanel from '@/components/StrategyAnchorsPanel'
import {
  fetchOpportunityRejections,
  fetchOpportunityReview,
  fetchOpportunitySummary,
  runOpportunityClose,
  type OpportunityItem,
  type OpportunityRejection,
  type OpportunityReview,
  type OpportunitySummary,
} from '@panwatch/api'

const SOURCE_LABELS: Record<string, string> = {
  playbook: '我的策略',
  screener_pool: '选股候选池',
  market_scan: '市场池',
  watchlist_agent: 'Agent建议',
}

const REJECTION_LABELS: Record<string, string> = {
  not_matched: '未满足条件',
  below_quota: '名额之外',
  no_data: '数据不足',
  no_strategy: '无适用策略',
  emotion_gate: '情绪门控',
}

const REJECTION_ORDER = ['not_matched', 'below_quota', 'no_data', 'emotion_gate', 'no_strategy']

const REJECTION_HINTS: Record<string, string> = {
  not_matched: '有策略卡管到，但买入条件没满足',
  below_quota: '已经命中，只是超出当天名额',
  no_data: '日线不足 60 根或行情缺失，留待补算',
  emotion_gate: '情绪处于风险阶段，按门控没有建单',
  no_strategy: '只是没有策略卡管到它们，不是被规则否掉',
}

function sourceLabel(source: string): string {
  if (!source) return '未知来源'
  return source
    .split('+')
    .map(part => SOURCE_LABELS[part] ?? part)
    .join(' + ')
}

function money(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return Number(value).toFixed(2)
}

function WatchCard({ item, onOpen }: { item: OpportunityItem; onOpen?: (item: OpportunityItem) => void }) {
  const triggered = item.status === 'triggered'
  const finished = item.status === 'closed' || item.status === 'expired' || item.status === 'invalidated'
  return (
    <div
      role={onOpen ? 'button' : undefined}
      tabIndex={onOpen ? 0 : undefined}
      title={onOpen ? '点击查看个股详情' : undefined}
      onClick={() => onOpen?.(item)}
      onKeyDown={event => {
        if (!onOpen) return
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          onOpen(item)
        }
      }}
      className={`card p-4 ${onOpen ? 'cursor-pointer transition-colors hover:border-primary/45' : ''} ${triggered ? 'border-emerald-500/45' : ''} ${finished ? 'opacity-70' : ''}`}
    >
      <div className="flex items-baseline gap-2">
        <span className="text-[15px] font-semibold">{item.name || item.symbol}</span>
        <span className="font-mono text-[11px] text-muted-foreground">{item.symbol}</span>
        {item.candidate_score !== null && (
          <span className="ml-auto text-[11.5px] text-muted-foreground">
            候选分 <span className="font-mono text-foreground">{Math.round(item.candidate_score)}</span>
          </span>
        )}
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10.5px]">
        <span className="rounded-md border border-border bg-muted/50 px-1.5 py-0.5 text-muted-foreground">
          {sourceLabel(item.enter_source)}
        </span>
        {item.strategy_name && (
          <span className="rounded-md border border-primary/40 bg-primary/10 px-1.5 py-0.5 text-primary">
            {item.strategy_name}
          </span>
        )}
        {item.rank_in_strategy ? (
          <span className="rounded-md border border-border bg-muted/50 px-1.5 py-0.5 text-muted-foreground">
            策略内第 {item.rank_in_strategy}
          </span>
        ) : null}
        {item.emotion_stage ? (
          <span className="rounded-md border border-border bg-muted/50 px-1.5 py-0.5 text-muted-foreground">
            情绪 {item.emotion_stage}
          </span>
        ) : null}
        <span
          className={`ml-auto rounded-md border px-1.5 py-0.5 ${
            triggered
              ? 'border-emerald-500/45 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
              : 'border-border bg-muted/50 text-muted-foreground'
          }`}
        >
          {item.status_label}
        </span>
      </div>

      <dl className="mt-2.5 grid grid-cols-[52px_1fr] gap-x-2 gap-y-1 text-[12.5px]">
        <dt className="text-[11.5px] text-muted-foreground">为什么</dt>
        <dd>{item.enter_reason || '—'}</dd>
        <dt className="text-[11.5px] text-muted-foreground">等什么</dt>
        <dd className="font-medium">
          {item.trigger_desc || '次日确认'}
          {item.trigger_price !== null && (
            <span className="ml-1 font-mono">（触发价 {money(item.trigger_price)}）</span>
          )}
        </dd>
        <dt className="text-[11.5px] text-muted-foreground">何时失效</dt>
        <dd className="font-mono text-[12px]">
          {item.invalid_price !== null ? `${money(item.invalid_price)} · ` : ''}
          {item.expire_date ? `${item.expire_date} 到期` : '—'}
        </dd>
      </dl>

      {!!item.candidate_evidence?.factors?.length && (
        <details className="mt-2 rounded-lg border border-border/50 bg-muted/20 px-2 py-1.5" onClick={event => event.stopPropagation()}>
          <summary className="cursor-pointer text-[11.5px] text-muted-foreground">
            候选池打分 · {Math.round(item.candidate_score ?? 0)} 分
            {item.candidate_evidence.limit_up_days ? ` · ${item.candidate_evidence.limit_up_days} 板` : ''}
            {item.candidate_evidence.first_seal_time ? ` · 首封 ${item.candidate_evidence.first_seal_time}` : ''}
          </summary>
          <ul className="mt-1.5 space-y-1">
            {item.candidate_evidence.factors.map(factor => (
              <li key={factor.key || factor.label} className="flex items-start gap-2 text-[11.5px]">
                <span className="min-w-[64px] shrink-0 text-muted-foreground">{factor.label}</span>
                <span
                  className={`shrink-0 font-mono ${
                    factor.missing
                      ? 'text-muted-foreground'
                      : (factor.points ?? 0) > 0
                        ? 'text-red-500'
                        : (factor.points ?? 0) < 0
                          ? 'text-emerald-500'
                          : 'text-muted-foreground'
                  }`}
                >
                  {factor.missing ? '缺数据' : (factor.points ?? 0) > 0 ? `+${factor.points}` : factor.points}
                </span>
                <span className="min-w-0 text-muted-foreground">{factor.detail}</span>
              </li>
            ))}
          </ul>
        </details>
      )}

      <div className="mt-2.5 flex items-center gap-2 border-t border-dashed border-border pt-2 text-[11px] text-muted-foreground">
        <span>数据 {item.data_as_of || '—'}</span>
        {item.triggered_at && <span className="text-emerald-600 dark:text-emerald-400">{item.triggered_at}</span>}
        <span className="ml-auto">
          {item.push_state === 'sent'
            ? `已推送${item.push_at ? ` ${item.push_at.slice(11, 16)}` : ''}`
            : item.push_state === 'skipped'
              ? '只记录未推送'
              : '未推送'}
        </span>
      </div>
    </div>
  )
}

function RunStrip({ run }: { run: OpportunitySummary['run'] }) {
  if (!run) {
    return (
      <div className="card-subtle px-3 py-2.5 text-[12px] text-muted-foreground">
        今天还没有运行过收盘选股。点右上角「立即运行」可以先跑一次。
      </div>
    )
  }
  const failed = run.status === 'failed'
  const partial = run.status === 'partial'
  const statusText = failed ? '运行失败' : partial ? '行情不足·未跑完' : '运行成功'
  const statusClass = failed
    ? 'border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-400'
    : partial
      ? 'border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-400'
      : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className={`rounded-lg border px-2.5 py-1 text-[12px] font-medium ${statusClass}`}>{statusText}</span>
      {run.emotion_stage ? (
        <span className="rounded-lg border border-border bg-card px-2.5 py-1 text-[12px]">
          情绪 <span className="font-medium">{run.emotion_stage}</span>
        </span>
      ) : null}
      {[
        ['扫描', run.universe_size, '只'],
        ['检查', run.checked, '只'],
        ['缺数据', run.missing_data, '只'],
        ['命中', run.hit_count, '只'],
        ['推送', run.pushed, '条'],
      ].map(([label, value, unit]) => (
        <span
          key={String(label)}
          className="inline-flex items-baseline gap-1.5 rounded-lg border border-border bg-card px-2.5 py-1 text-[12px]"
        >
          <span className="text-[11.5px] text-muted-foreground">{label}</span>
          <span className="font-mono text-[13px] font-semibold">{value}</span>
          <span className="text-[11px] text-muted-foreground">{unit}</span>
        </span>
      ))}
      {run.error && (
        <span className="inline-flex items-center gap-1 text-[11.5px] text-rose-600 dark:text-rose-400">
          <AlertTriangle size={12} /> {run.error.slice(0, 80)}
        </span>
      )}
    </div>
  )
}

export default function OpportunityCenter() {
  const [summary, setSummary] = useState<OpportunitySummary | null>(null)
  const [rejections, setRejections] = useState<OpportunityRejection[]>([])
  const [review, setReview] = useState<OpportunityReview | null>(null)
  const [loading, setLoading] = useState(false)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [expandedKind, setExpandedKind] = useState('')
  const [detailStock, setDetailStock] = useState<{ symbol: string; name: string } | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    const [summaryResult, rejectionResult, reviewResult] = await Promise.allSettled([
      fetchOpportunitySummary(),
      fetchOpportunityRejections({ limit: 120 }),
      fetchOpportunityReview(7),
    ])
    if (summaryResult.status === 'fulfilled') {
      setSummary(summaryResult.value)
    } else {
      setError((summaryResult.reason as Error)?.message || '加载失败')
    }
    setRejections(rejectionResult.status === 'fulfilled' ? rejectionResult.value.items : [])
    setReview(reviewResult.status === 'fulfilled' ? reviewResult.value : null)
    setLoading(false)
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const runNow = async () => {
    setRunning(true)
    setNotice('')
    setError('')
    try {
      const result = await runOpportunityClose()
      if (result.status === 'failed') {
        setError(result.error || '运行失败')
      } else {
        setNotice(
          `本次扫描 ${result.universe_size ?? 0} 只，命中 ${result.hit_count ?? 0} 只，新建 ${
            result.watch_created ?? 0
          } 张观察单，落选 ${result.rejected ?? 0} 条。`,
        )
      }
      await load()
    } catch (err: any) {
      setError(err?.message || '运行失败')
    } finally {
      setRunning(false)
    }
  }

  const counts = summary?.counts
  const triggered = summary?.triggered ?? []
  const pending = summary?.pending ?? []
  const empty = !loading && (counts?.total ?? 0) === 0
  const rejectionCounts = rejections.reduce<Record<string, number>>((acc, item) => {
    acc[item.kind] = (acc[item.kind] ?? 0) + 1
    return acc
  }, {})

  return (
    <div className="mx-auto w-full max-w-[1180px] px-4 py-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-[21px] font-semibold tracking-tight">
            <Sparkles size={18} className="text-primary" />
            今日重点观察
          </h1>
          <p className="mt-1 text-[12.5px] text-muted-foreground">
            {summary?.trade_date ? `${summary.trade_date} · ` : ''}
            机会中心只回答：今天盯谁、在等什么、为什么是它
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button className="btn-secondary" onClick={() => void load()} disabled={loading}>
            {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
            刷新
          </button>
          <button className="btn-primary" onClick={() => void runNow()} disabled={running}>
            {running ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
            立即运行
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-[12.5px] text-rose-700 dark:text-rose-300">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}
      {notice && !error && (
        <div className="mt-3 rounded-lg border border-primary/30 bg-primary/10 px-3 py-2 text-[12.5px] text-primary">
          {notice}
        </div>
      )}

      <div className="mt-4">
        <RunStrip run={summary?.run ?? null} />
      </div>

      {empty && (
        <div className="card mt-4 px-4 py-10 text-center">
          <p className="text-[13.5px] font-medium">今天没有观察单</p>
          <p className="mt-1.5 text-[12.5px] text-muted-foreground">
            可能是当日候选池为空，或候选都不满足你启用的策略条件，或情绪门控挡下了。零命中也算运行成功，
            不会用别的票凑数。点「立即运行」手动跑一次大约需要 30～60 秒。
          </p>
        </div>
      )}

      <StrategyAnchorsPanel onChanged={() => void load()} />

      {triggered.length > 0 && (
        <section className="mt-5">
          <div className="mb-2 flex items-center gap-2">
            <h2 className="text-[13.5px] font-semibold">已触发</h2>
            <span className="text-[11.5px] text-muted-foreground">{triggered.length} 只</span>
          </div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {triggered.map(item => (
              <WatchCard key={item.id} item={item} onOpen={stock => setDetailStock(stock)} />
            ))}
          </div>
        </section>
      )}

      {pending.length > 0 && (
        <section className="mt-5">
          <div className="mb-2 flex items-center gap-2">
            <h2 className="text-[13.5px] font-semibold">待观察</h2>
            <span className="text-[11.5px] text-muted-foreground">
              {pending.length} 只 · 后台盯全部，首页只放前几只
            </span>
          </div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {pending.map(item => (
              <WatchCard key={item.id} item={item} onOpen={stock => setDetailStock(stock)} />
            ))}
          </div>
        </section>
      )}

      {rejections.length > 0 && (
        <section className="mt-5">
          <div className="mb-2 flex items-center gap-2">
            <h2 className="text-[13.5px] font-semibold">为什么没入选</h2>
            <span className="text-[11.5px] text-muted-foreground">
              {rejections.length} 只候选 · 按原因分组，点开看明细
            </span>
          </div>
          <div className="space-y-2">
            {REJECTION_ORDER.filter(kind => rejectionCounts[kind]).map(kind => {
              const rows = rejections.filter(item => item.kind === kind)
              const shown = expandedKind === kind ? rows : rows.slice(0, 6)
              const hint = REJECTION_HINTS[kind] || ''
              return (
                <details
                  key={kind}
                  className="overflow-hidden rounded-xl border border-border/60 bg-card"
                  open={kind !== 'no_strategy'}
                  onToggle={event => {
                    const open = (event.target as HTMLDetailsElement).open
                    if (open && expandedKind !== kind) setExpandedKind('')
                  }}
                >
                  <summary className="flex cursor-pointer items-center gap-2 px-3 py-2 text-[12.5px]">
                    <ChevronDown size={13} className="text-muted-foreground" />
                    <span className="font-medium">{REJECTION_LABELS[kind] ?? kind}</span>
                    <span className="rounded-md border border-border bg-muted/50 px-1.5 py-0.5 text-[10.5px] text-muted-foreground">
                      {rejectionCounts[kind]} 只
                    </span>
                    {hint && <span className="text-[11.5px] text-muted-foreground">{hint}</span>}
                    {kind === 'no_strategy' && (
                      <a className="ml-auto text-[11.5px] text-primary hover:underline" href="/strategy">
                        去建全局策略 →
                      </a>
                    )}
                  </summary>
                  <div className="border-t border-border/60">
                    {kind === 'no_strategy' && (
                      <p className="px-3 py-2 text-[11.5px] text-muted-foreground">
                        这些票只是没有策略卡管到它们，不是被规则否掉。建一张全局策略后，它们才会进入「为什么 / 等什么」的判断。
                      </p>
                    )}
                    {shown.map(item => (
                      <div
                        key={item.id}
                        className="flex items-start gap-2 border-t border-border/50 px-3 py-1.5 text-[12px] first:border-t-0"
                      >
                        <button
                          type="button"
                          className="shrink-0 font-medium hover:text-primary"
                          onClick={() => setDetailStock({ symbol: item.symbol, name: item.name || item.symbol })}
                        >
                          {item.name || item.symbol}
                        </button>
                        <span className="shrink-0 font-mono text-[10.5px] text-muted-foreground">{item.symbol}</span>
                        {item.candidate_score !== null && (
                          <span className="shrink-0 text-[10.5px] text-muted-foreground">
                            {Math.round(item.candidate_score)} 分
                          </span>
                        )}
                        <span className="min-w-0 text-muted-foreground">{item.reason || '—'}</span>
                        {item.missing?.length ? (
                          <span className="ml-auto flex shrink-0 flex-wrap gap-1">
                            {item.missing.slice(0, 3).map(name => (
                              <span
                                key={name}
                                className="rounded border border-amber-500/40 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-600 dark:text-amber-400"
                              >
                                {name}
                              </span>
                            ))}
                          </span>
                        ) : null}
                      </div>
                    ))}
                    {rows.length > shown.length && (
                      <button
                        type="button"
                        className="w-full border-t border-border/50 px-3 py-1.5 text-left text-[11.5px] text-primary hover:bg-muted/40"
                        onClick={() => setExpandedKind(kind)}
                      >
                        显示全部 {rows.length} 只
                      </button>
                    )}
                  </div>
                </details>
              )
            })}
          </div>
        </section>
      )}

      {review && (
        <section className="mt-5">
          <div className="mb-2 flex items-center gap-2">
            <h2 className="text-[13.5px] font-semibold">近 7 天复盘</h2>
            <span className="text-[11.5px] text-muted-foreground">
              建单 {review.totals.created} · 触发 {review.totals.triggered} · 触发率{' '}
              {(review.totals.trigger_rate * 100).toFixed(1)}% · 名额外命中 {review.totals.below_quota}
            </span>
          </div>
          {review.days.length ? (
            <div className="overflow-hidden rounded-xl border border-border/60 bg-card">
              <div
                className="grid items-center gap-2 border-b border-border/60 bg-muted/40 px-3 py-2 text-[11.5px] text-muted-foreground"
                style={{ gridTemplateColumns: '.9fr .5fr .5fr .5fr .6fr .6fr' }}
              >
                <div>日期</div>
                <div>建单</div>
                <div>触发</div>
                <div>到期</div>
                <div>名额外</div>
                <div>情绪</div>
              </div>
              {review.days.slice(0, 7).map(day => (
                <div
                  key={day.trade_date}
                  className="grid items-center gap-2 border-t border-border/60 px-3 py-2 text-[12.5px]"
                  style={{ gridTemplateColumns: '.9fr .5fr .5fr .5fr .6fr .6fr' }}
                >
                  <div className="font-mono text-[12px]">{day.trade_date}</div>
                  <div className="font-mono">{day.created ?? 0}</div>
                  <div className="font-mono">{day.triggered ?? 0}</div>
                  <div className="font-mono">{day.expired ?? 0}</div>
                  <div className="font-mono">{day.below_quota ?? 0}</div>
                  <div className="text-muted-foreground">{day.emotion_stage || '—'}</div>
                </div>
              ))}
            </div>
          ) : (
            <div className="card-subtle px-3 py-2.5 text-[12px] text-muted-foreground">
              近 7 天还没有运行记录。
            </div>
          )}
        </section>
      )}

      {detailStock && (
        <StockInsightModal
          open
          onOpenChange={open => {
            if (!open) setDetailStock(null)
          }}
          symbol={detailStock.symbol}
          market="CN"
          stockName={detailStock.name}
        />
      )}
    </div>
  )
}
