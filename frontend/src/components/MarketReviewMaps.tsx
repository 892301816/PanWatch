import { useState, type ReactNode } from 'react'
import { Activity, AlertTriangle, Layers, TrendingUp } from 'lucide-react'

export interface MarketMaps {
  meta?: { trade_date?: string; prev_trade_date?: string | null; version?: string; generated_at?: string }
  sentiment?: {
    score?: number | null
    stage?: string
    verdict?: string
    zt_count?: number
    dt_count?: number
    zhaban_rate?: number | null
    prev_zt_premium?: number | null
    promotion?: Record<string, number | null>
    broken?: { count?: number; avg_pct?: number | null; limit_down?: number }
    leader?: { name?: string; height?: number }
    relay?: { concept?: string; today_zt?: number }
    reasons?: string[]
    money_effect?: { tone?: string; label?: string }
    max_days?: number
    ladder?: Array<{ days: number; label: string; count: number; names: string[] }>
    ladder_gaps?: number[]
    sectors?: Array<{ name: string; count: number; max_days: number; resonant?: boolean; leaders?: Array<{ name: string }> }>
    resonant_sector_count?: number
  }
  capital?: {
    total_amount_yi?: number | null
    amount_change_pct?: number | null
    top5_share_pct?: number | null
    top5_amount_yi?: number | null
    top5?: Array<{ rank: number; symbol: string; name: string; amount_yi?: number; change_pct?: number | null }>
    style?: { summary?: string }
    large_small?: { available?: boolean; label?: string; spread_1d?: number; large?: { name: string; change_1d: number }; small?: { name: string; change_1d: number } }
    seal_quality?: {
      one_shot_count?: number
      reopened_count?: number
      early_seal_count?: number
      late_seal_count?: number
      median_seal_ratio_pct?: number | null
    }
    dragon_tiger?: { note?: string }
  }
  risk?: {
    level?: 'red' | 'yellow' | 'green' | string
    label?: string
    action_hint?: string
    reasons?: string[]
    limit_down_count?: number
    prev_limit_loser_count?: number
    big_loss_count?: number
    volume_down_count?: number
    high_board_broken_count?: number
    big_loss?: Array<{ symbol: string; name: string; change_pct?: number | null; drop_from_high?: number | null }>
    volume_down?: Array<{ symbol: string; name: string; change_pct?: number | null; amount_yi?: number | null; amount_ratio_5d?: number | null }>
    high_board_broken?: Array<{ symbol: string; name: string; prev_days?: number; change_pct?: number | null }>
    prev_limit_losers?: Array<{ symbol: string; name: string; prev_limit_up_days?: number; change_pct?: number | null }>
    approx_note?: string
  }
  action?: {
    risk_level?: string
    bias?: string
    target_min?: number
    target_max?: number
    count?: number
    data_note?: string
    buckets?: Array<{
      key: string
      label: string
      items: Array<{
        symbol: string
        name: string
        role: string
        thesis: string
        trigger: string
        invalidation: string
        metrics?: Record<string, number | string | null>
      }>
    }>
  }
  data_gaps?: string[]
}

const pct = (v?: number | null) => v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)}%`
const tone = (v?: number | null) => v == null ? 'text-muted-foreground' : v > 0 ? 'text-rose-400' : v < 0 ? 'text-emerald-400' : 'text-muted-foreground'
const amount = (v?: number | null) => v == null ? '—' : `${v.toFixed(1)} 亿`
const num = (v?: number | null, digits = 1) => v == null ? '—' : v.toFixed(digits)

function Stat({ label, value, valueClass = '' }: { label: string; value: ReactNode; valueClass?: string }) {
  return <div className="min-w-0">
    <div className="text-[10px] text-muted-foreground">{label}</div>
    <div className={`mt-0.5 truncate text-[13px] font-semibold tabular-nums ${valueClass}`}>{value}</div>
  </div>
}

function MapCard({ title, icon, tag, children }: { title: string; icon: ReactNode; tag?: ReactNode; children: ReactNode }) {
  return <section className="card flex min-w-0 flex-col p-3.5" aria-label={title}>
    <div className="flex items-center gap-1.5">
      {icon}
      <h2 className="text-[13px] font-semibold">{title}</h2>
      {tag && <span className="ml-auto">{tag}</span>}
    </div>
    {children}
  </section>
}

function Detail({ title, children }: { title: string; children: ReactNode }) {
  return <details className="mt-2 text-[11px] text-muted-foreground">
    <summary className="cursor-pointer select-none font-medium text-muted-foreground hover:text-foreground">{title}</summary>
    <div className="mt-1.5 space-y-1.5">{children}</div>
  </details>
}

function RiskRow({ name, symbol, pctValue, extra }: { name: string; symbol: string; pctValue?: number | null; extra: ReactNode }) {
  return <div className="flex items-center gap-2 text-[11px]">
    <span className="min-w-0 flex-1 truncate">{name}<span className="ml-1 font-mono text-[10px] text-muted-foreground">{symbol}</span></span>
    <span className="shrink-0 text-[10px] text-muted-foreground">{extra}</span>
    <span className={`w-14 shrink-0 text-right tabular-nums ${tone(pctValue)}`}>{pct(pctValue)}</span>
  </div>
}

export default function MarketReviewMaps({ maps, loading = false }: { maps: MarketMaps | null; loading?: boolean }) {
  const [riskTab, setRiskTab] = useState('big_loss')
  if (!maps || !maps.sentiment) {
    return loading ? <div className="card py-5 text-center text-[12px] text-muted-foreground">正在计算情绪 / 资金 / 风险三张地图…</div> : null
  }
  const s = maps.sentiment || {}
  const c = maps.capital || {}
  const r = maps.risk || {}
  const a = maps.action || {}
  const ladder = s.ladder || []
  const ladderMax = Math.max(1, ...ladder.map(item => item.count || 0))
  const resonant = (s.sectors || []).filter(item => item.resonant)
  const riskTone = r.level === 'red'
    ? 'border-red-500/30 bg-red-500/10 text-red-300'
    : r.level === 'green'
      ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
      : 'border-amber-500/30 bg-amber-500/10 text-amber-300'
  const effectTone = s.money_effect?.tone === 'hot'
    ? 'bg-rose-500/15 text-rose-300'
    : s.money_effect?.tone === 'cold'
      ? 'bg-emerald-500/15 text-emerald-300'
      : 'bg-amber-500/15 text-amber-300'
  const buckets = a.buckets || []
  const totalItems = a.count ?? buckets.reduce((sum, bucket) => sum + bucket.items.length, 0)
  const biasTone = r.level === 'red' ? 'bg-red-500/15 text-red-300' : r.level === 'green' ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-300'
  const riskTabs = [
    { key: 'big_loss', label: '大面股', count: r.big_loss_count ?? 0, body: (r.big_loss || []).map(item => (
      <RiskRow key={item.symbol} name={item.name} symbol={item.symbol} pctValue={item.change_pct} extra={`回撤 ${pct(item.drop_from_high)}`} />
    )) },
    { key: 'volume_down', label: '放量下跌', count: r.volume_down_count ?? 0, body: (r.volume_down || []).map(item => (
      <RiskRow key={item.symbol} name={item.name} symbol={item.symbol} pctValue={item.change_pct} extra={`量 ${num(item.amount_ratio_5d)}x`} />
    )) },
    { key: 'high_board_broken', label: '高位断板', count: r.high_board_broken_count ?? 0, body: (r.high_board_broken || []).map(item => (
      <RiskRow key={item.symbol} name={item.name} symbol={item.symbol} pctValue={item.change_pct} extra={`昨 ${item.prev_days} 板`} />
    )) },
    { key: 'prev_limit_losers', label: '昨涨停掉队', count: r.prev_limit_loser_count ?? 0, body: (r.prev_limit_losers || []).map(item => (
      <RiskRow key={item.symbol} name={item.name} symbol={item.symbol} pctValue={item.change_pct} extra={`昨 ${item.prev_limit_up_days} 板`} />
    )) },
  ]
  const activeRisk = riskTabs.find(tab => tab.key === riskTab) || riskTabs[0]

  return <div className="space-y-3">
    {/* 一分钟速览：先给结论和少数关键数字，明细默认折叠 */}
    <section className="card grid grid-cols-2 gap-2 p-3 lg:grid-cols-4" aria-label="一分钟速览">
      <div className="min-w-0 rounded-md bg-muted/15 px-2.5 py-2">
        <div className="text-[10px] text-muted-foreground">情绪</div>
        <div className="mt-0.5 flex items-baseline gap-1.5"><b className="text-lg tabular-nums">{s.score ?? '—'}</b><span className="truncate text-[11px] font-medium">{s.stage || '—'}</span><span className={`ml-auto shrink-0 rounded px-1.5 py-0.5 text-[9px] ${effectTone}`}>{s.money_effect?.label || '—'}</span></div>
        <div className="mt-0.5 text-[10px] text-muted-foreground">涨停 {s.zt_count ?? '—'} · 跌停 {s.dt_count ?? '—'} · 炸板 {s.zhaban_rate == null ? '—' : `${s.zhaban_rate}%`}</div>
      </div>
      <div className="min-w-0 rounded-md bg-muted/15 px-2.5 py-2">
        <div className="text-[10px] text-muted-foreground">资金</div>
        <div className="mt-0.5 flex items-baseline gap-1.5"><b className="text-lg tabular-nums">{c.top5_share_pct == null ? '—' : `${c.top5_share_pct}%`}</b><span className="text-[11px] font-medium">前五成交占比</span></div>
        <div className="mt-0.5 text-[10px] text-muted-foreground">全市场 {amount(c.total_amount_yi)} · 较上日 <span className={tone(c.amount_change_pct)}>{pct(c.amount_change_pct)}</span></div>
      </div>
      <div className="min-w-0 rounded-md bg-muted/15 px-2.5 py-2">
        <div className="text-[10px] text-muted-foreground">风险</div>
        <div className="mt-0.5 flex items-baseline gap-1.5"><b className={`rounded px-1.5 py-0.5 text-[12px] ${riskTone}`}>{r.label || '—'}</b></div>
        <div className="mt-0.5 text-[10px] text-muted-foreground">大面 {r.big_loss_count ?? '—'} · 放量下跌 {r.volume_down_count ?? '—'}</div>
      </div>
      <div className="min-w-0 rounded-md bg-muted/15 px-2.5 py-2">
        <div className="text-[10px] text-muted-foreground">明日观察池</div>
        <div className="mt-0.5 flex items-baseline gap-1.5"><b className="text-lg tabular-nums">{totalItems}</b><span className="text-[11px] font-medium">/ {a.target_min ?? 5}–{a.target_max ?? 8} 只</span><span className={`ml-auto shrink-0 rounded px-1.5 py-0.5 text-[9px] ${biasTone}`}>{a.bias || '等确认'}</span></div>
        <div className="mt-0.5 text-[10px] text-muted-foreground">风险约束：{r.label || '—'}</div>
      </div>
    </section>

    <div className="grid items-stretch gap-3 lg:grid-cols-3">
      <MapCard title="情绪地图" icon={<Activity className="h-4 w-4 text-rose-400" />} tag={<span className="rounded bg-accent px-1.5 py-0.5 text-[10px] text-muted-foreground">{s.stage || '—'}</span>}>
        <div className="mt-2 flex items-end gap-2">
          <strong className="text-3xl font-semibold leading-none tabular-nums">{s.score ?? '—'}</strong>
          <span className={`rounded-full px-2 py-0.5 text-[10px] ${effectTone}`}>{s.money_effect?.label || '—'}</span>
        </div>
        <p className="mt-1 line-clamp-1 text-[11px] text-muted-foreground" title={s.verdict || ''}>{s.verdict || '—'}</p>
        <div className="mt-2.5 grid grid-cols-4 gap-2 rounded-md bg-muted/15 px-2.5 py-2">
          <Stat label="涨停" value={s.zt_count ?? '—'} valueClass="text-rose-400" />
          <Stat label="跌停" value={s.dt_count ?? '—'} valueClass="text-emerald-400" />
          <Stat label="炸板率" value={s.zhaban_rate == null ? '—' : `${s.zhaban_rate}%`} />
          <Stat label="昨涨停溢价" value={pct(s.prev_zt_premium)} valueClass={tone(s.prev_zt_premium)} />
        </div>
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-muted-foreground">
          <span>1→2 {s.promotion?.['1->2'] == null ? '—' : `${s.promotion['1->2']}%`}</span>
          <span>2→3 {s.promotion?.['2->3'] == null ? '—' : `${s.promotion['2->3']}%`}</span>
          <span>断板 {s.broken?.count ?? '—'} 只 / 均跌 {pct(s.broken?.avg_pct)}</span>
        </div>
        <div className="mt-2.5 border-t border-border/40 pt-2">
          <div className="flex items-center justify-between text-[11px]"><span className="font-medium">连板梯队</span><span className="text-[10px] text-muted-foreground">最高 {s.max_days ?? '—'} 板</span></div>
          <div className="mt-1.5 flex flex-wrap items-end gap-x-3 gap-y-1">
            {ladder.map(level => <div key={level.days} className="flex items-center gap-1">
              <span className="text-[11px] text-muted-foreground">{level.label}</span>
              <b className="text-[12px] tabular-nums">{level.count}</b>
              <span className="h-1.5 rounded-full bg-rose-400/70" style={{ width: `${Math.max(8, Math.round(level.count / ladderMax * 34))}px` }} />
            </div>)}
            {ladder.length === 0 && <span className="text-[11px] text-muted-foreground">暂无梯队</span>}
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
            <span>{(s.ladder_gaps || []).length ? `断层：${s.ladder_gaps!.map(d => `${d}板`).join('、')}` : '梯队无断层'}</span>
            <span>{resonant.length} 个共振板块</span>
          </div>
        </div>
        <Detail title="展开板块与个股明细">
          {ladder.map(level => <div key={level.days}><span className="text-foreground/80">{level.label}：</span>{level.names?.join('、') || '—'}</div>)}
          {(s.sectors || []).slice(0, 6).map(sector => <div key={sector.name} className="flex justify-between gap-2"><span>{sector.name}{sector.resonant ? ' · 共振' : ''}</span><span className="shrink-0">{sector.count} 家 · 最高 {sector.max_days} 板 · {sector.leaders?.[0]?.name || '—'}</span></div>)}
        </Detail>
      </MapCard>

      <MapCard title="资金地图" icon={<TrendingUp className="h-4 w-4 text-amber-400" />} tag={<span className="text-[10px] text-muted-foreground">成交额口径</span>}>
        <div className="mt-2.5 grid grid-cols-3 gap-2 rounded-md bg-muted/15 px-2.5 py-2">
          <Stat label="全市场成交额" value={amount(c.total_amount_yi)} />
          <Stat label="较上日" value={pct(c.amount_change_pct)} valueClass={tone(c.amount_change_pct)} />
          <Stat label="前五占比" value={c.top5_share_pct == null ? '—' : `${c.top5_share_pct}%`} />
        </div>
        <div className="mt-2.5">
          <div className="mb-1 flex items-center justify-between text-[11px]"><span className="font-medium">成交额前五</span><span className="text-[10px] text-muted-foreground">合计 {amount(c.top5_amount_yi)}</span></div>
          <div className="space-y-1">
            {(c.top5 || []).map(item => <div key={item.symbol} className="flex items-center gap-1.5 text-[11px]">
              <span className="w-3.5 shrink-0 text-muted-foreground">{item.rank}</span>
              <span className="min-w-0 flex-1 truncate">{item.name}<span className="ml-1 font-mono text-[9px] text-muted-foreground">{item.symbol}</span></span>
              <span className="w-14 shrink-0 text-right tabular-nums text-muted-foreground">{amount(item.amount_yi)}</span>
              <span className={`w-14 shrink-0 text-right tabular-nums ${tone(item.change_pct)}`}>{pct(item.change_pct)}</span>
            </div>)}
          </div>
        </div>
        <div className="mt-2 border-t border-border/40 pt-2 text-[10px] leading-5 text-muted-foreground">
          {c.style?.summary || '风格数据不足'}
          {c.large_small?.available && c.large_small.label && <div>{c.large_small.label}{c.large_small.spread_1d != null ? `（大小盘中位差 ${c.large_small.spread_1d > 0 ? '+' : ''}${c.large_small.spread_1d}%）` : ''}</div>}
        </div>
        <Detail title="展开封板质量与缺口">
          <div className="flex flex-wrap gap-1.5 text-[10px]">
            <span className="rounded bg-rose-500/10 px-1.5 py-0.5 text-rose-300">一次封死 {c.seal_quality?.one_shot_count ?? '—'}</span>
            <span className="rounded bg-amber-500/10 px-1.5 py-0.5 text-amber-300">开板回封 {c.seal_quality?.reopened_count ?? '—'}</span>
            <span className="rounded bg-accent/60 px-1.5 py-0.5">早封(≤10:00) {c.seal_quality?.early_seal_count ?? '—'}</span>
            <span className="rounded bg-accent/60 px-1.5 py-0.5">尾盘回封 {c.seal_quality?.late_seal_count ?? '—'}</span>
            {c.seal_quality?.median_seal_ratio_pct != null && <span className="rounded bg-accent/60 px-1.5 py-0.5">封单/流通中位 {c.seal_quality.median_seal_ratio_pct}%</span>}
          </div>
          <div>{c.dragon_tiger?.note || '龙虎榜机构/游资席位尚未接入'}</div>
        </Detail>
      </MapCard>

      <MapCard title="风险地图" icon={<AlertTriangle className="h-4 w-4 text-amber-400" />} tag={<span className={`rounded-full border px-2 py-0.5 text-[10px] ${riskTone}`}>{r.label || '—'}</span>}>
        <div className="mt-2 grid grid-cols-4 gap-2 rounded-md bg-muted/15 px-2.5 py-2">
          <Stat label="跌停" value={r.limit_down_count ?? '—'} valueClass="text-emerald-400" />
          <Stat label="大面股" value={r.big_loss_count ?? '—'} valueClass="text-rose-400" />
          <Stat label="放量下跌" value={r.volume_down_count ?? '—'} />
          <Stat label="高位断板" value={r.high_board_broken_count ?? '—'} />
        </div>
        <p className="mt-2 line-clamp-2 text-[11px] leading-5 text-foreground/80" title={r.action_hint || ''}>{r.action_hint || '—'}</p>
        <div className="mt-2 flex flex-wrap gap-1" role="tablist" aria-label="风险清单">
          {riskTabs.map(tab => <button
            key={tab.key}
            type="button"
            role="tab"
            aria-selected={activeRisk.key === tab.key}
            onClick={() => setRiskTab(tab.key)}
            className={`rounded px-1.5 py-0.5 text-[10px] transition ${activeRisk.key === tab.key ? 'bg-primary text-primary-foreground' : 'bg-muted/30 text-muted-foreground hover:bg-accent'}`}
          >
            {tab.label} {tab.count}
          </button>)}
        </div>
        <div className="mt-2 min-h-[104px] space-y-1">
          {activeRisk.body.length ? activeRisk.body.slice(0, 4) : <p className="text-[11px] text-muted-foreground">该类别暂无符合条件标的</p>}
          {activeRisk.body.length > 4 && <p className="text-[10px] text-muted-foreground">仅展示前 4 只，共 {activeRisk.count} 只</p>}
        </div>
        <Detail title="风险判定依据">
          {(r.reasons || []).map(reason => <div key={reason}>· {reason}</div>)}
          {r.approx_note && <div>· {r.approx_note}</div>}
        </Detail>
      </MapCard>
    </div>

    <section className="card p-3.5" aria-label="明日行动板">
      <div className="flex flex-wrap items-center gap-2">
        <Layers className="h-4 w-4 text-primary" />
        <h2 className="text-[13px] font-semibold">明日行动板</h2>
        <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary">观察池 {totalItems} / 目标 {a.target_min ?? 5}–{a.target_max ?? 8} 只</span>
        <span className={`rounded px-1.5 py-0.5 text-[10px] ${biasTone}`}>{a.bias || '等确认'}</span>
        <span className="ml-auto hidden text-[10px] text-muted-foreground sm:inline">先看角色与依据；触发 / 失效条件点击展开</span>
      </div>
      <p className="mt-1 text-[10px] text-muted-foreground">{a.data_note || '规则化次日观察池，仅供复盘研究，不构成投资建议。'}</p>
      <div className="mt-2.5 grid gap-2 md:grid-cols-2 xl:grid-cols-4">
        {buckets.map(bucket => <div key={bucket.key} className="min-w-0 rounded-lg border border-border/50 bg-muted/10 p-2.5">
          <div className="mb-1.5 flex items-center justify-between">
            <h3 className="text-[12px] font-semibold">{bucket.label}</h3>
            <span className="text-[10px] text-muted-foreground">{bucket.items.length} 只</span>
          </div>
          {bucket.items.length === 0 ? <p className="text-[11px] text-muted-foreground">暂无符合规则的标的，不为凑数放宽。</p> : <div className="space-y-1.5">
            {bucket.items.map(item => <article key={item.symbol} className="rounded-md border border-border/40 bg-background/40 p-2">
              <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
                <span className="text-[12px] font-semibold">{item.name}</span>
                <span className="font-mono text-[10px] text-muted-foreground">{item.symbol}</span>
                <span className="ml-auto rounded bg-accent/70 px-1 text-[9px] text-muted-foreground">{item.role}</span>
              </div>
              <p className="mt-1 line-clamp-2 text-[11px] leading-5 text-foreground/80" title={item.thesis}>{item.thesis}</p>
              <details className="mt-1 text-[10px] leading-5 text-muted-foreground">
                <summary className="cursor-pointer text-amber-300/90">触发 / 失效条件</summary>
                <p className="mt-0.5"><span className="text-amber-300/90">触发观察：</span>{item.trigger}</p>
                <p className="mt-0.5"><span className="font-medium">失效条件：</span>{item.invalidation}</p>
              </details>
              <div className="mt-1 flex flex-wrap gap-1 text-[9px] text-muted-foreground">
                {bucket.key === 'leader' && <><span className="rounded bg-accent/60 px-1 py-0.5">连板 {item.metrics?.limit_up_days ?? '—'}</span><span className="rounded bg-accent/60 px-1 py-0.5">首封 {item.metrics?.first_seal ?? '—'}</span><span className="rounded bg-accent/60 px-1 py-0.5">开板 {item.metrics?.break_count ?? '—'} 次</span></>}
                {bucket.key === 'broken_reverse' && <><span className="rounded bg-accent/60 px-1 py-0.5">昨 {item.metrics?.prev_limit_up_days ?? '—'} 板</span><span className={`rounded px-1 py-0.5 ${tone(item.metrics?.change_pct as number | null)}`}>今日 {pct(item.metrics?.change_pct as number | null)}</span></>}
                {bucket.key === 'resilient' && <><span className={`rounded px-1 py-0.5 ${tone(item.metrics?.change_pct as number | null)}`}>今日 {pct(item.metrics?.change_pct as number | null)}</span><span className="rounded bg-accent/60 px-1 py-0.5">相对中位 +{num(item.metrics?.relative_to_median_pct as number | null, 2)}%</span></>}
                {bucket.key === 'low_volume' && <><span className={`rounded px-1 py-0.5 ${tone(item.metrics?.change_pct as number | null)}`}>今日 {pct(item.metrics?.change_pct as number | null)}</span><span className="rounded bg-accent/60 px-1 py-0.5">量比前5日均 {num(item.metrics?.volume_ratio_5d as number | null)}x</span></>}
              </div>
            </article>)}
          </div>}
        </div>)}
      </div>
    </section>

    {(maps.data_gaps || []).length > 0 && <details className="px-1 text-[10px] leading-5 text-muted-foreground/80">
      <summary className="cursor-pointer">地图数据口径与缺口（{maps.data_gaps!.length}）</summary>
      <ul className="mt-1 space-y-0.5">{maps.data_gaps!.map(gap => <li key={gap}>· {gap}</li>)}</ul>
    </details>}
  </div>
}
