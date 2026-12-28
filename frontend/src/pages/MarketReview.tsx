import { useEffect, useMemo, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import { Activity, AlertTriangle, BarChart3, Brain, ChevronRight, Clock, History, RefreshCw, Sparkles, TrendingUp } from 'lucide-react'
import MarketReviewMaps, { type MarketMaps } from '@/components/MarketReviewMaps'

type NewsReview = {
  title: string
  status: string
  direction: string
  horizon: string
  summary: string
  evidence_refs: string[]
}

type Scenario = {
  name: string
  direction: string
  summary: string
  triggers: string[]
  invalidations: string[]
  sectors: string[]
}

type WatchItem = { indicator: string; condition: string; meaning: string }

type ReviewReport = {
  one_line: string
  regime: string
  market_review: string
  week_review: string[]
  news_review: NewsReview[]
  scenarios: Scenario[]
  style_and_sectors: { strong: string[]; weak: string[]; rotation: string }
  portfolio_view: string
  watch_next: WatchItem[]
  risks: string[]
  data_gaps: string[]
  evidence_refs: string[]
}

type ReviewEvidence = {
  meta?: { trade_date?: string; news_cutoff?: string; generated_at?: string; mode?: string }
  indices?: Array<{ code: string; name: string; close?: number | null; change_1d?: number | null; change_5d?: number | null; change_20d?: number | null; stale?: boolean }>
  breadth?: { up?: number; down?: number; flat?: number; total?: number; advance_ratio?: number | null; median_change_pct?: number | null; total_amount?: number | null; prev_amount?: number | null; amount_change_pct?: number | null; date?: string }
  limit_up?: { count?: number; max_days?: number; multi_board_count?: number; first_seal_earliest?: string; break_count_positive?: number }
  sentiment?: { today?: Record<string, unknown>; stale?: boolean }
  themes?: Array<{ name: string; score?: number | null; stage?: string; zt_today?: number; max_days?: number; rank_rank?: number }>
  style?: { summary?: string; relative_20d?: number | null }
  portfolio?: { holding_count?: number; watch_count?: number; holdings?: Array<{ symbol: string; name: string }> }
  news?: Array<{ ref: string; title: string; time?: string; source?: string; url?: string; category?: string; summary?: string }>
  old_news?: Array<{ ref: string; title: string; time?: string; source?: string; url?: string }>
  news_topics?: Array<{ ref: string; window_days: number; snapshot_date?: string; summary?: string; topics?: string[] }>
  data_gaps?: string[]
}

type ReviewResponse = {
  available: boolean
  id?: number
  mode?: string
  title?: string
  trade_date?: string
  news_cutoff?: string
  created_at?: string
  one_line?: string
  report?: ReviewReport
  evidence?: ReviewEvidence
  model?: string
  prompt_version?: string
  source_count?: number
  cached?: boolean
  error?: string
}

type HistoryItem = { id: number; mode: string; title: string; trade_date: string; created_at: string; one_line?: string; source_count?: number }

const fmtPct = (value?: number | null) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
const fmtNum = (value?: number | null) => value == null ? '—' : value.toFixed(value >= 100 ? 0 : 1)
const fmtTime = (value?: string) => value ? value.replace('T', ' ').slice(0, 16) : '—'
const directionClass = (direction: string) => /利空/.test(direction) ? 'text-emerald-400' : /利多/.test(direction) ? 'text-rose-400' : /不确定/.test(direction) ? 'text-amber-300' : 'text-muted-foreground'
const changeClass = (value?: number | null) => value == null ? 'text-muted-foreground' : value > 0 ? 'text-rose-400' : value < 0 ? 'text-emerald-400' : 'text-muted-foreground'

function Section({ title, icon, children, className = '' }: { title: string; icon?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return <section className={`card p-4 ${className}`}>
    <h2 className="mb-3 flex items-center gap-2 text-[13px] font-semibold">{icon}{title}</h2>
    {children}
  </section>
}

export default function MarketReview() {
  const [latest, setLatest] = useState<ReviewResponse | null>(null)
  const [history, setHistory] = useState<HistoryItem[]>([])
  const [loading, setLoading] = useState(true)
  const [generating, setGenerating] = useState<'' | 'auto' | 'force'>('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [maps, setMaps] = useState<MarketMaps | null>(null)
  const [mapsLoading, setMapsLoading] = useState(true)
  const [mapsError, setMapsError] = useState('')

  async function loadMaps(day?: string) {
    setMapsLoading(true)
    setMapsError('')
    try {
      const query = day ? `?date=${encodeURIComponent(day)}` : ''
      const res = await fetchAPI<MarketMaps>(`/market-review/maps${query}`, { cache: 'no-store' })
      setMaps(res)
    } catch (err) {
      setMapsError(err instanceof Error ? err.message : '读取复盘地图失败')
    } finally {
      setMapsLoading(false)
    }
  }

  async function loadHistory() {
    try {
      const res = await fetchAPI<{ items: HistoryItem[] }>('/market-review/history?limit=30')
      setHistory(res.items || [])
    } catch {
      /* 历史读取失败不阻止当前报告展示 */
    }
  }

  async function loadLatest() {
    setLoading(true)
    setError('')
    try {
      const res = await fetchAPI<ReviewResponse>('/market-review/latest', { cache: 'no-store' })
      setLatest(res.available ? res : null)
      void loadMaps(res.available ? res.trade_date : undefined)
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取市场复盘失败')
      void loadMaps()
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void loadLatest()
    void loadHistory()
  }, [])

  async function generate(force: boolean) {
    if (generating) return
    setGenerating(force ? 'force' : 'auto')
    setError('')
    setNotice('')
    try {
      const res = await fetchAPI<ReviewResponse>('/market-review/generate', {
        method: 'POST',
        body: JSON.stringify({ mode: 'auto', force }),
        timeoutMs: 300000,
      })
      if (!res.available) {
        setError(res.error || '生成失败，请稍后重试')
        return
      }
      setLatest(res)
      void loadMaps(res.trade_date)
      setNotice(res.cached ? '证据没有变化，已复用最近一次报告' : force ? '已强制重新生成并保存' : '已生成并保存')
      void loadHistory()
    } catch (err) {
      setError(err instanceof Error ? err.message : '生成失败')
    } finally {
      setGenerating('')
    }
  }

  async function openReport(id: number) {
    if (generating) return
    setError('')
    setNotice('')
    try {
      const res = await fetchAPI<ReviewResponse>(`/market-review/${id}`, { cache: 'no-store' })
      if (res.available) {
        setLatest(res)
        void loadMaps(res.trade_date)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取报告失败')
    }
  }

  const report = latest?.report
  const evidence = latest?.evidence || {}
  const newsMap = useMemo(() => {
    const map = new Map<string, { title: string; url?: string; time?: string; source?: string }>()
    for (const item of [...(evidence.news || []), ...(evidence.old_news || [])]) {
      map.set(item.ref || '', { title: item.title, url: item.url, time: item.time, source: item.source })
    }
    return map
  }, [evidence])

  const modeLabel = latest?.mode === 'weekend' ? '周末特别版' : '盘后版'
  const breadth = evidence.breadth || {}
  const sentToday = evidence.sentiment?.today || {}
  const limitUp = evidence.limit_up || {}
  const sentPromotion = (sentToday.promotion && typeof sentToday.promotion === 'object') ? sentToday.promotion as Record<string, number> : {}
  const sentLeader = sentToday.leader
  const sentLeaderName = sentLeader && typeof sentLeader === 'object' ? String((sentLeader as { name?: string }).name || '—') : String(sentLeader ?? '—')
  const sentRelay = (sentToday.relay && typeof sentToday.relay === 'object') ? sentToday.relay as { concept?: string } : {}
  const sentBoardEnv = (sentToday.board_env && typeof sentToday.board_env === 'object') ? sentToday.board_env as { detail?: string; label?: string } : {}

  return <div className="space-y-3 px-4 md:px-6 pb-8 pt-3">
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h1 className="flex items-center gap-2 text-xl font-bold"><Brain className="h-5 w-5 text-primary" />市场全景 AI 复盘</h1>
        <p className="mt-1 text-xs text-muted-foreground">三张地图（情绪 / 资金 / 风险）+ 明日行动板 + 新闻与情景推演</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="历史报告"
          className="h-9 max-w-[260px] rounded-md border border-border/60 bg-background px-2 text-xs"
          value={latest?.id || ''}
          onChange={event => { const id = Number(event.target.value); if (id) void openReport(id) }}
        >
          <option value="">{history.length ? '选择历史报告…' : '暂无历史报告'}</option>
          {history.map(item => <option key={item.id} value={item.id}>{item.created_at} · {item.mode === 'weekend' ? '周末版' : '盘后版'} · {item.trade_date}</option>)}
        </select>
        <button
          type="button"
          disabled={!!generating}
          onClick={() => void generate(false)}
          className="inline-flex h-9 items-center gap-1.5 rounded-md bg-primary px-3 text-xs font-medium text-primary-foreground disabled:opacity-50"
        >
          <Sparkles className="h-3.5 w-3.5" />{generating === 'auto' ? '生成中…' : '生成最新研判'}
        </button>
        <button
          type="button"
          disabled={!!generating}
          onClick={() => void generate(true)}
          className="inline-flex h-9 items-center gap-1.5 rounded-md border border-border/60 px-3 text-xs text-muted-foreground hover:bg-muted/40 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${generating === 'force' ? 'animate-spin' : ''}`} />{generating === 'force' ? '重算中…' : '强制更新'}
        </button>
      </div>
    </header>

    {error && <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /><span>{error}</span></div>}
    {notice && <p className="text-[11px] text-muted-foreground">{notice}</p>}
    {loading && <p className="py-16 text-center text-sm text-muted-foreground">正在读取最近一次市场复盘…</p>}
    {mapsError && <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">三张地图读取失败：{mapsError}</div>}
    <MarketReviewMaps maps={maps} loading={mapsLoading} />

    {!loading && !report && <section className="card p-8 text-center">
      <Brain className="mx-auto h-10 w-10 text-muted-foreground/50" />
      <h2 className="mt-3 text-base font-semibold">还没有生成过市场全景复盘</h2>
      <p className="mx-auto mt-2 max-w-xl text-xs leading-6 text-muted-foreground">上方三张地图由本地数据实时计算；点击「生成最新研判」会让 AI 基于地图、指数、情绪、题材、新闻与历史记忆生成情景推演。首次生成需要几十秒。</p>
    </section>}

    {!loading && report && <div className="space-y-3">
      <div className="flex flex-wrap items-baseline gap-2 px-1">
        <h2 className="text-[13px] font-semibold">AI 解读与情景推演</h2>
        <span className="text-[10px] text-muted-foreground">基于上方三张地图、新闻与历史记忆生成；地图事实优先</span>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
        <span className="rounded-full bg-primary/15 px-2 py-0.5 font-medium text-primary">{modeLabel}</span>
        <span className="inline-flex items-center gap-1"><Clock className="h-3 w-3" />行情截至 <b className="text-foreground">{latest?.trade_date || evidence.meta?.trade_date || '—'}</b></span>
        <span>消息截至 <b className="text-foreground">{fmtTime(latest?.news_cutoff)}</b></span>
        <span>生成于 {latest?.created_at || '—'}</span>
        {latest?.source_count != null && <span>· 引用 {latest.source_count} 条</span>}
        {latest?.model && <span>· {latest.model}</span>}
        {latest?.cached && <span className="rounded bg-muted/50 px-1.5 py-0.5">缓存结果</span>}
      </div>

      <section className="card relative overflow-hidden p-5">
        <div className="pointer-events-none absolute -right-8 -top-10 h-36 w-36 rounded-full bg-primary/10 blur-2xl" />
        <div className="relative flex flex-wrap items-start gap-2">
          {report.regime && <span className="rounded-full border border-primary/30 bg-primary/10 px-2.5 py-1 text-xs font-semibold text-primary">{report.regime}</span>}
          <span className="text-[11px] text-muted-foreground">AI 研判结论</span>
        </div>
        <p className="relative mt-3 text-[16px] font-semibold leading-7">{report.one_line}</p>
      </section>

      <section className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        {(evidence.indices || []).slice(0, 4).map(idx => <div key={idx.code} className="card p-3">
          <div className="flex items-center justify-between text-[11px] text-muted-foreground"><span>{idx.name}</span>{idx.stale && <span className="text-amber-400">旧</span>}</div>
          <div className="mt-1 flex items-baseline gap-2"><b className="text-lg tabular-nums">{fmtNum(idx.close)}</b><span className={`text-xs tabular-nums ${changeClass(idx.change_1d)}`}>{fmtPct(idx.change_1d)}</span></div>
          <div className="mt-1 text-[10px] text-muted-foreground">5日 {fmtPct(idx.change_5d)} · 20日 {fmtPct(idx.change_20d)}</div>
        </div>)}
        {breadth.total != null && <div className="card p-3">
          <div className="text-[11px] text-muted-foreground">市场宽度</div>
          <div className="mt-1 flex items-baseline gap-2"><b className="text-lg text-rose-400">{breadth.up ?? '—'}</b><span className="text-xs text-muted-foreground">涨</span><b className="text-lg text-emerald-400">{breadth.down ?? '—'}</b><span className="text-xs text-muted-foreground">跌</span></div>
          <div className="mt-1 text-[10px] text-muted-foreground">中位涨幅 {fmtPct(breadth.median_change_pct)} · 成交额 {fmtNum(breadth.total_amount)} 亿</div>
        </div>}
      </section>

      <div className="grid gap-3 lg:grid-cols-3">
        <Section title="市场结构综述" icon={<Activity className="h-4 w-4 text-primary" />} className="lg:col-span-2">
          <p className="whitespace-pre-wrap text-[12.5px] leading-7 text-foreground/90">{report.market_review || '暂无综述'}</p>
          {(report.week_review || []).length > 0 && <ul className="mt-3 space-y-1.5 border-t border-border/40 pt-3 text-[12px] leading-6">
            {report.week_review.map((line, index) => <li key={index} className="flex gap-2"><span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-primary/70" /><span>{line}</span></li>)}
          </ul>}
        </Section>
        <Section title="市场情绪与涨停结构" icon={<BarChart3 className="h-4 w-4 text-amber-400" />}>
          <div className="space-y-2 text-[12px]">
            <div className="flex flex-wrap gap-x-4 gap-y-1">
              <span>情绪温度 <b>{sentToday.score != null ? String(sentToday.score) : '—'}</b></span>
              <span>阶段 <b>{String(sentToday.stage ?? '—')}</b></span>
              <span>涨停 <b className="text-rose-400">{String(sentToday.zt_count ?? limitUp.count ?? '—')}</b></span>
              <span>跌停 <b className="text-emerald-400">{String(sentToday.dt_count ?? '—')}</b></span>
              <span>最高板 <b>{String(sentToday.max_height ?? limitUp.max_days ?? '—')}</b></span>
            </div>
            {sentRelay.concept && <div className="text-muted-foreground">接力方向：{sentRelay.concept}</div>}
            <div className="text-muted-foreground">龙头：{sentLeaderName}</div>
            {(sentToday.zhaban_rate != null || sentPromotion['1->2'] != null) && <div className="text-muted-foreground">炸板率 {sentToday.zhaban_rate != null ? `${String(sentToday.zhaban_rate)}%` : '—'} · 1→2 {sentPromotion['1->2'] != null ? `${sentPromotion['1->2']}%` : '—'}</div>}
            {sentToday.prev_zt_premium != null && <div className="text-muted-foreground">昨涨停溢价 {fmtPct(sentToday.prev_zt_premium as number)}</div>}
            {sentBoardEnv.detail && <div className="text-[10px] leading-5 text-amber-400/80">{sentBoardEnv.detail}</div>}
          </div>
        </Section>
      </div>

      {(report.news_review || []).length > 0 && <Section title="消息面：周末增量 / 近期主线 / 历史背景" icon={<Sparkles className="h-4 w-4 text-amber-400" />}>
        <div className="grid gap-2 md:grid-cols-2">
          {report.news_review.map((item, index) => <article key={index} className="rounded-lg border border-border/50 bg-muted/10 p-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <h3 className="text-[12.5px] font-semibold leading-5">{item.title || '未命名事件'}</h3>
              <span className={`shrink-0 text-[11px] font-semibold ${directionClass(item.direction)}`}>{item.direction || '中性'}</span>
            </div>
            <div className="mt-1 flex flex-wrap gap-1.5 text-[10px] text-muted-foreground">
              {item.status && <span className="rounded bg-background/70 px-1.5 py-0.5">{item.status}</span>}
              {item.horizon && <span className="rounded bg-background/70 px-1.5 py-0.5">{item.horizon}</span>}
            </div>
            {item.summary && <p className="mt-2 text-[12px] leading-6 text-foreground/80">{item.summary}</p>}
            {(item.evidence_refs || []).length > 0 && <div className="mt-2 flex flex-wrap gap-1">
              {item.evidence_refs.map(ref => {
                const source = newsMap.get(ref)
                return source?.url
                  ? <a key={ref} href={source.url} target="_blank" rel="noreferrer" className="max-w-full truncate rounded bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary hover:underline" title={source.title}>{source.source || '原文'} · {source.time || ''}</a>
                  : <span key={ref} className="rounded bg-muted/50 px-1.5 py-0.5 text-[10px] text-muted-foreground">{ref}</span>
              })}
            </div>}
          </article>)}
        </div>
      </Section>}

      {(report.scenarios || []).length > 0 && <Section title="未来 1–5 个交易日情景推演" icon={<ChevronRight className="h-4 w-4 text-primary" />}>
        <div className="grid gap-3 lg:grid-cols-3">
          {report.scenarios.map((scenario, index) => <article key={index} className="rounded-lg border border-border/50 bg-muted/10 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-[13px] font-semibold">{scenario.name}</h3>
              <span className="rounded-full bg-primary/10 px-2 py-0.5 text-[11px] text-primary">{scenario.direction}</span>
            </div>
            {scenario.summary && <p className="mt-2 text-[12px] leading-6 text-foreground/85">{scenario.summary}</p>}
            {(scenario.triggers || []).length > 0 && <div className="mt-3 text-[11px] leading-6">
              <div className="text-emerald-400">触发 / 确认</div>
              <ul className="mt-1 list-disc pl-4 text-muted-foreground">{scenario.triggers.map((line, i) => <li key={i}>{line}</li>)}</ul>
            </div>}
            {(scenario.invalidations || []).length > 0 && <div className="mt-2 text-[11px] leading-6">
              <div className="text-amber-400">证伪 / 失效</div>
              <ul className="mt-1 list-disc pl-4 text-muted-foreground">{scenario.invalidations.map((line, i) => <li key={i}>{line}</li>)}</ul>
            </div>}
            {(scenario.sectors || []).length > 0 && <div className="mt-2 flex flex-wrap gap-1">{scenario.sectors.map((name, i) => <span key={i} className="rounded bg-background/70 px-1.5 py-0.5 text-[10px] text-muted-foreground">{name}</span>)}</div>}
          </article>)}
        </div>
      </Section>}

      <div className="grid gap-3 lg:grid-cols-2">
        <Section title="风格与板块" icon={<TrendingUp className="h-4 w-4 text-rose-400" />}>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <div className="mb-1 text-[11px] text-rose-400">相对强势</div>
              <div className="flex flex-wrap gap-1.5">{(report.style_and_sectors?.strong || []).map((name, i) => <span key={i} className="rounded bg-rose-500/10 px-2 py-1 text-[11px] text-rose-300">{name}</span>)}</div>
            </div>
            <div>
              <div className="mb-1 text-[11px] text-emerald-400">相对弱势</div>
              <div className="flex flex-wrap gap-1.5">{(report.style_and_sectors?.weak || []).map((name, i) => <span key={i} className="rounded bg-emerald-500/10 px-2 py-1 text-[11px] text-emerald-300">{name}</span>)}</div>
            </div>
          </div>
          {report.style_and_sectors?.rotation && <p className="mt-3 text-[12px] leading-6 text-foreground/80">{report.style_and_sectors.rotation}</p>}
          <details className="mt-3 text-[11px] text-muted-foreground">
            <summary className="cursor-pointer">题材强度前 10 数据</summary>
            <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1">
              {(evidence.themes || []).slice(0, 10).map(item => <div key={item.name} className="flex justify-between gap-2"><span className="truncate">{item.name}</span><span className="shrink-0 tabular-nums">{item.score ?? '—'} · {item.stage || '—'}</span></div>)}
            </div>
          </details>
        </Section>
        <Section title="组合与持仓影响" icon={<Brain className="h-4 w-4 text-primary" />}>
          <p className="whitespace-pre-wrap text-[12px] leading-6 text-foreground/85">{report.portfolio_view || '暂无持仓影响分析'}</p>
          <div className="mt-2 text-[10.5px] text-muted-foreground">当前持仓 {evidence.portfolio?.holding_count ?? 0} 只 · 自选 {evidence.portfolio?.watch_count ?? 0} 只</div>
        </Section>
      </div>

      {(report.watch_next || []).length > 0 && <Section title="下一阶段重点观察指标" icon={<Activity className="h-4 w-4 text-amber-400" />}>
        <div className="grid gap-2 md:grid-cols-2">
          {report.watch_next.map((item, index) => <div key={index} className="rounded-md border border-border/40 bg-muted/10 p-2.5 text-[12px] leading-5">
            <div className="font-semibold">{item.indicator}</div>
            {item.condition && <div className="mt-0.5 text-foreground/80">{item.condition}</div>}
            {item.meaning && <div className="mt-1 text-[11px] text-muted-foreground">{item.meaning}</div>}
          </div>)}
        </div>
      </Section>}

      <div className="grid gap-3 lg:grid-cols-2">
        {(report.risks || []).length > 0 && <Section title="风险提示" icon={<AlertTriangle className="h-4 w-4 text-amber-400" />}>
          <ul className="space-y-1.5 text-[12px] leading-6">
            {report.risks.map((line, index) => <li key={index} className="flex gap-2"><span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-amber-400" /><span>{line}</span></li>)}
          </ul>
        </Section>}
        {(report.data_gaps || []).length > 0 && <Section title="数据缺口与口径" icon={<AlertTriangle className="h-4 w-4 text-muted-foreground" />}>
          <ul className="space-y-1 text-[11px] leading-5 text-muted-foreground">
            {(report.data_gaps || []).map((line, index) => <li key={index}>· {line}</li>)}
          </ul>
        </Section>}
      </div>

      <details className="card p-4 text-[11px] text-muted-foreground">
        <summary className="flex cursor-pointer items-center gap-2 text-[12px] font-semibold text-foreground"><History className="h-4 w-4" />查看本次使用的数据与来源</summary>
        <div className="mt-3 grid gap-4 md:grid-cols-2">
          <div>
            <h3 className="mb-1.5 font-medium text-foreground">近期新闻（{evidence.news?.length || 0}）</h3>
            <div className="max-h-56 space-y-1.5 overflow-auto pr-1">
              {(evidence.news || []).map(item => <div key={item.ref} className="leading-5">
                <span className="mr-1 text-foreground/60">{item.time}</span>
                {item.url ? <a href={item.url} target="_blank" rel="noreferrer" className="text-primary hover:underline">{item.title}</a> : item.title}
                <span className="ml-1 text-foreground/40">· {item.source}{item.category ? ` / ${item.category}` : ''}</span>
              </div>)}
            </div>
          </div>
          <div>
            <h3 className="mb-1.5 font-medium text-foreground">历史新闻主题</h3>
            {(evidence.news_topics || []).length === 0 && <p>暂无历史主题快照</p>}
            {(evidence.news_topics || []).map(topic => <div key={topic.ref} className="mb-2 leading-5">
              <div className="text-foreground/70">{topic.window_days} 日窗口 · {topic.snapshot_date || ''}</div>
              <div>{topic.summary || '—'}</div>
            </div>)}
            {(evidence.old_news || []).length > 0 && <div className="mt-3">
              <h3 className="mb-1.5 font-medium text-foreground">更早新闻缓存</h3>
              {(evidence.old_news || []).slice(0, 6).map(item => <div key={item.ref} className="leading-5"><span className="mr-1">{item.time}</span>{item.title}</div>)}
            </div>}
          </div>
        </div>
        {(report.evidence_refs || []).length > 0 && <div className="mt-3 border-t border-border/40 pt-2">
          <span>参考证据：</span><span className="break-all">{report.evidence_refs.join('、')}</span>
        </div>}
      </details>
    </div>}
  </div>
}
