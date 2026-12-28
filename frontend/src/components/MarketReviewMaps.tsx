import type { ReactNode } from 'react'
import { Activity, AlertTriangle, Layers, TrendingUp } from 'lucide-react'

export interface MarketMaps {
  meta?: {
    trade_date?: string
    prev_trade_date?: string | null
    version?: string
    generated_at?: string
    data_source_note?: string
    counts?: Record<string, number>
  }
  sentiment?: {
    trade_date?: string
    score?: number | null
    stage?: string
    verdict?: string
    zt_count?: number
    dt_count?: number
    zhaban_rate?: number | null
    prev_zt_premium?: number | null
    promotion?: Record<string, number | null>
    broken?: { count?: number; avg_pct?: number | null; limit_down?: number }
    leader?: { symbol?: string | null; name?: string; height?: number; status?: string; reason?: string }
    relay?: { concept?: string; today_zt?: number; prev_zt?: number }
    board_env?: { level?: string; label?: string; hint?: string; detail?: string }
    reasons?: string[]
    money_effect?: { tone?: string; label?: string }
    limit_up_pool_count?: number
    max_days?: number
    ladder?: Array<{ days: number; label: string; count: number; names: string[]; symbols: string[] }>
    ladder_gaps?: number[]
    sectors?: Array<{
      name: string
      count: number
      max_days: number
      resonant?: boolean
      has_leader?: boolean
      leaders?: Array<{ symbol: string; name: string; days: number }>
    }>
    resonant_sector_count?: number
  }
  capital?: {
    trade_date?: string
    total_amount_yi?: number | null
    prev_total_amount_yi?: number | null
    amount_change_pct?: number | null
    top5?: Array<{ rank: number; symbol: string; name: string; amount_yi?: number; change_pct?: number | null; industry?: string }>
    top5_amount_yi?: number | null
    top5_share_pct?: number | null
    style?: { summary?: string; relative_20d?: number | null }
    large_small?: { available?: boolean; label?: string; spread_1d?: number; large?: { name: string; change_1d: number }; small?: { name: string; change_1d: number } }
    seal_quality?: {
      count?: number
      one_shot_count?: number
      reopened_count?: number
      reopened_ratio_pct?: number | null
      early_seal_count?: number
      late_seal_count?: number
      weak_seal_count?: number
      median_seal_ratio_pct?: number | null
    }
    dragon_tiger?: { available?: boolean; note?: string }
  }
  risk?: {
    trade_date?: string
    level?: 'red' | 'yellow' | 'green' | string
    label?: string
    action_hint?: string
    reasons?: string[]
    limit_down_count?: number
    prev_limit_loser_count?: number
    big_loss_count?: number
    volume_down_count?: number
    high_board_broken_count?: number
    big_loss?: Array<{ symbol: string; name: string; change_pct?: number | null; high_pct?: number | null; drop_from_high?: number | null; amount_yi?: number | null }>
    volume_down?: Array<{ symbol: string; name: string; change_pct?: number | null; amount_yi?: number | null; amount_ratio_5d?: number | null }>
    high_board_broken?: Array<{ symbol: string; name: string; prev_days?: number; change_pct?: number | null }>
    prev_limit_losers?: Array<{ symbol: string; name: string; prev_limit_up_days?: number; change_pct?: number | null; limit_down_like?: boolean }>
    approx_note?: string
  }
  action?: {
    trade_date?: string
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
        bucket: string
        bucket_label: string
        role: string
        thesis: string
        trigger: string
        invalidation: string
        bias?: string
        metrics?: Record<string, number | string | null>
      }>
    }>
  }
  data_gaps?: string[]
}

const pct = (v?: number | null) => v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)}%`
const pctTone = (v?: number | null) => v == null ? 'text-muted-foreground' : v > 0 ? 'text-rose-400' : v < 0 ? 'text-emerald-400' : 'text-muted-foreground'
const amount = (v?: number | null) => v == null ? '—' : `${v.toFixed(1)} 亿`
const num = (v?: number | null, digits = 1) => v == null ? '—' : v.toFixed(digits)
const metric = (label: string, value: ReactNode, tone = '') => <div className="rounded-md bg-muted/20 px-2 py-1.5">
  <div className="text-[10px] text-muted-foreground">{label}</div>
  <div className={`mt-0.5 text-[13px] font-semibold tabular-nums ${tone}`}>{value}</div>
</div>

function MapCard({ title, icon, note, children }: { title: string; icon: ReactNode; note?: string; children: ReactNode }) {
  return <section className="card flex h-full min-w-0 flex-col p-4" aria-label={title}>
    <header className="flex items-center justify-between gap-2">
      <h2 className="flex items-center gap-1.5 text-[13px] font-semibold">{icon}{title}</h2>
      {note && <span className="text-[10px] text-muted-foreground">{note}</span>}
    </header>
    {children}
  </section>
}

function SmallList({ title, count, items, empty, shown = 4 }: {
  title: string
  count?: number
  items: ReactNode[]
  empty: string
  shown?: number
}) {
  return <div className="mt-2">
    <div className="flex items-center justify-between text-[11px] font-medium">
      <span>{title}</span>
      <span className="font-normal text-muted-foreground">共 {count ?? items.length} 只</span>
    </div>
    {items.length === 0 ? <p className="mt-1 text-[11px] text-muted-foreground">{empty}</p> : <div className="mt-1 space-y-1">
      {items.slice(0, shown)}
      {items.length > shown && <p className="text-[10px] text-muted-foreground">仅展示前 {shown} 只</p>}
    </div>}
  </div>
}

export default function MarketReviewMaps({ maps, loading = false }: { maps: MarketMaps | null; loading?: boolean }) {
  if (!maps || !maps.sentiment) {
    return loading ? <div className="card py-6 text-center text-[12px] text-muted-foreground">正在计算情绪 / 资金 / 风险三张地图…</div> : null
  }
  const s = maps.sentiment || {}
  const c = maps.capital || {}
  const r = maps.risk || {}
  const a = maps.action || {}
  const ladder = s.ladder || []
  const ladderMax = Math.max(1, ...ladder.map(x => x.count || 0))
  const resonantSectors = (s.sectors || []).filter(x => x.resonant).slice(0, 5)
  const topSectors = (s.sectors || []).slice(0, 3)
  const effectTone = s.money_effect?.tone === 'hot'
    ? 'border-rose-500/25 bg-rose-500/10 text-rose-300'
    : s.money_effect?.tone === 'cold'
      ? 'border-emerald-500/25 bg-emerald-500/10 text-emerald-300'
      : 'border-amber-500/25 bg-amber-500/10 text-amber-300'
  const riskTone = r.level === 'red'
    ? 'border-red-500/30 bg-red-500/10 text-red-300'
    : r.level === 'green'
      ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
      : 'border-amber-500/30 bg-amber-500/10 text-amber-300'
  const biasTone = r.level === 'red' ? 'bg-red-500/15 text-red-300' : r.level === 'green' ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-300'
  const buckets = a.buckets || []
  const totalItems = a.count ?? buckets.reduce((sum, bucket) => sum + bucket.items.length, 0)

  return <div className="space-y-3">
    <div className="grid items-stretch gap-3 lg:grid-cols-3">
      <MapCard title="情绪地图" icon={<Activity className="h-4 w-4 text-rose-400" />} note={s.stage || ''}>
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <strong className="text-4xl font-semibold leading-none tabular-nums">{s.score ?? '—'}</strong>
          <span className="rounded bg-accent px-1.5 py-0.5 text-[11px] text-foreground">{s.stage || '—'}</span>
          <span className={`ml-auto rounded-full border px-2 py-0.5 text-[11px] ${effectTone}`}>{s.money_effect?.label || '—'}</span>
        </div>
        {s.verdict && <p className="mt-2 text-[11px] leading-5 text-muted-foreground">{s.verdict}</p>}
        <div className="mt-3 grid grid-cols-3 gap-1.5">
          {metric('涨停', s.zt_count ?? '—', 'text-rose-400')}
          {metric('跌停', s.dt_count ?? '—', 'text-emerald-400')}
          {metric('炸板率', s.zhaban_rate == null ? '—' : `${s.zhaban_rate}%`)}
          {metric('昨涨停溢价', pct(s.prev_zt_premium), pctTone(s.prev_zt_premium))}
          {metric('1→2 晋级率', s.promotion?.['1->2'] == null ? '—' : `${s.promotion['1->2']}%`)}
          {metric('2→3 晋级率', s.promotion?.['2->3'] == null ? '—' : `${s.promotion['2->3']}%`)}
        </div>
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
          <span>断板 {s.broken?.count ?? '—'} 只</span>
          <span>断板均跌 {pct(s.broken?.avg_pct)}</span>
          {s.relay?.concept && <span>接力方向：{s.relay.concept}（{s.relay.today_zt ?? 0} 家）</span>}
          {s.leader?.name && <span>龙头：{s.leader.name}{s.leader.height ? ` ${s.leader.height} 板` : ''}</span>}
        </div>
        <div className="mt-3 border-t border-border/40 pt-2">
          <div className="mb-1.5 flex items-center justify-between text-[11px] font-medium">
            <span>连板梯队</span>
            <span className="font-normal text-muted-foreground">最高 {s.max_days ?? '—'} 板</span>
          </div>
          {ladder.length === 0 ? <p className="text-[11px] text-muted-foreground">暂无梯队数据</p> : <div className="space-y-1.5">
            {ladder.map(level => <div key={level.days}>
              <div className="flex items-center gap-2 text-[11px]">
                <span className="w-10 shrink-0">{level.label}</span>
                <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-muted/60">
                  <div className="h-full rounded-full bg-rose-400/80" style={{ width: `${Math.max(6, Math.round(level.count / ladderMax * 100))}%` }} />
                </div>
                <span className="w-8 shrink-0 text-right tabular-nums">{level.count} 家</span>
              </div>
              {level.names?.length > 0 && <div className="mt-0.5 truncate pl-12 text-[10px] text-muted-foreground" title={level.names.join('、')}>{level.names.join('、')}</div>}
            </div>)}
          </div>}
          {(s.ladder_gaps?.length || 0) > 0 && <p className="mt-1.5 text-[10px] text-amber-400">梯队断层：{s.ladder_gaps!.map(d => `${d}板`).join('、')} 缺位</p>}
        </div>
        <div className="mt-3 border-t border-border/40 pt-2">
          <div className="mb-1.5 flex items-center justify-between text-[11px] font-medium">
            <span>板块涨停结构</span>
            <span className="font-normal text-muted-foreground">{s.resonant_sector_count ?? 0} 个共振板块</span>
          </div>
          {(resonantSectors.length ? resonantSectors : topSectors).length === 0
            ? <p className="text-[11px] text-muted-foreground">暂无板块数据</p>
            : <div className="space-y-1">
              {(resonantSectors.length ? resonantSectors : topSectors).map(sector => <div key={sector.name} className="flex items-center justify-between gap-2 text-[11px]">
                <span className="min-w-0 truncate">{sector.name}{sector.resonant ? ' · 共振' : ''}</span>
                <span className="shrink-0 text-muted-foreground">{sector.count} 家 · 最高 {sector.max_days} 板 · {sector.leaders?.[0]?.name || '—'}</span>
              </div>)}
              {resonantSectors.length === 0 && <p className="text-[10px] text-muted-foreground">没有涨停≥3家的板块，暂不认定板块级龙头行情</p>}
            </div>}
        </div>
      </MapCard>

      <MapCard title="资金地图" icon={<TrendingUp className="h-4 w-4 text-amber-400" />} note="成交额口径">
        <div className="mt-3 grid grid-cols-3 gap-1.5">
          {metric('全市场成交额', amount(c.total_amount_yi))}
          {metric('较上日', pct(c.amount_change_pct), pctTone(c.amount_change_pct))}
          {metric('前5成交额占比', c.top5_share_pct == null ? '—' : `${c.top5_share_pct}%`)}
        </div>
        {(c.style?.summary || c.large_small?.label) && <div className="mt-2 space-y-1 text-[11px] leading-5 text-muted-foreground">
          {c.style?.summary && <div>{c.style.summary}</div>}
          {c.large_small?.available && <div>{c.large_small.label}{c.large_small.spread_1d != null ? `（大小盘当日差 ${c.large_small.spread_1d > 0 ? '+' : ''}${c.large_small.spread_1d}%）` : ''}</div>}
        </div>}
        <div className="mt-3 border-t border-border/40 pt-2">
          <div className="mb-1.5 flex items-center justify-between text-[11px] font-medium">
            <span>成交额前五</span>
            <span className="font-normal text-muted-foreground">合计 {amount(c.top5_amount_yi)}</span>
          </div>
          {(c.top5 || []).length === 0 ? <p className="text-[11px] text-muted-foreground">暂无成交额数据</p> : <div className="space-y-1">
            {(c.top5 || []).map(item => <div key={item.symbol} className="flex items-center gap-2 text-[11px]">
              <span className="w-4 shrink-0 text-muted-foreground">{item.rank}</span>
              <span className="min-w-0 flex-1 truncate">{item.name}<span className="ml-1 text-[10px] text-muted-foreground">{item.symbol}</span></span>
              <span className="w-16 shrink-0 text-right tabular-nums text-muted-foreground">{amount(item.amount_yi)}</span>
              <span className={`w-14 shrink-0 text-right tabular-nums ${pctTone(item.change_pct)}`}>{pct(item.change_pct)}</span>
            </div>)}
          </div>}
        </div>
        <div className="mt-3 border-t border-border/40 pt-2">
          <div className="mb-1.5 text-[11px] font-medium">封板质量</div>
          <div className="flex flex-wrap gap-1.5 text-[10px]">
            <span className="rounded bg-rose-500/10 px-1.5 py-0.5 text-rose-300">一次封死 {c.seal_quality?.one_shot_count ?? '—'}</span>
            <span className="rounded bg-amber-500/10 px-1.5 py-0.5 text-amber-300">开板回封 {c.seal_quality?.reopened_count ?? '—'}</span>
            <span className="rounded bg-accent px-1.5 py-0.5 text-muted-foreground">早封(≤10:00) {c.seal_quality?.early_seal_count ?? '—'}</span>
            <span className="rounded bg-accent px-1.5 py-0.5 text-muted-foreground">尾盘回封 {c.seal_quality?.late_seal_count ?? '—'}</span>
            {c.seal_quality?.median_seal_ratio_pct != null && <span className="rounded bg-accent px-1.5 py-0.5 text-muted-foreground">封单/流通中位 {c.seal_quality.median_seal_ratio_pct}%</span>}
          </div>
          {c.dragon_tiger?.note && <p className="mt-2 text-[10px] leading-4 text-muted-foreground/80">龙虎榜：{c.dragon_tiger.note}</p>}
        </div>
      </MapCard>

      <MapCard title="风险地图" icon={<AlertTriangle className="h-4 w-4 text-amber-400" />} note="雷区扫描">
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <span className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${riskTone}`}>{r.label || '—'}</span>
          {r.reasons?.slice(0, 3).map(reason => <span key={reason} className="rounded bg-accent/70 px-1.5 py-0.5 text-[10px] text-muted-foreground">{reason}</span>)}
        </div>
        {r.action_hint && <p className="mt-2 text-[11px] leading-5 text-foreground/80">{r.action_hint}</p>}
        <div className="mt-3 grid grid-cols-2 gap-1.5">
          {metric('跌停家数', r.limit_down_count ?? '—', 'text-emerald-400')}
          {metric('大面股（冲高回落）', r.big_loss_count ?? '—', 'text-rose-400')}
          {metric('放量下跌', r.volume_down_count ?? '—')}
          {metric('高位断板', r.high_board_broken_count ?? '—')}
        </div>
        <SmallList title="大面股" count={r.big_loss_count} items={(r.big_loss || []).map(item => <div key={item.symbol} className="flex items-center gap-2 text-[11px]">
          <span className="min-w-0 flex-1 truncate">{item.name}<span className="ml-1 text-[10px] text-muted-foreground">{item.symbol}</span></span>
          <span className={`shrink-0 tabular-nums ${pctTone(item.change_pct)}`}>{pct(item.change_pct)}</span>
          <span className="w-16 shrink-0 text-right text-[10px] tabular-nums text-muted-foreground">回撤 {pct(item.drop_from_high)}</span>
        </div>)} empty="暂无符合条件的冲高回落股" />
        <SmallList title="放量下跌" count={r.volume_down_count} items={(r.volume_down || []).map(item => <div key={item.symbol} className="flex items-center gap-2 text-[11px]">
          <span className="min-w-0 flex-1 truncate">{item.name}<span className="ml-1 text-[10px] text-muted-foreground">{item.symbol}</span></span>
          <span className={`shrink-0 tabular-nums ${pctTone(item.change_pct)}`}>{pct(item.change_pct)}</span>
          <span className="w-20 shrink-0 text-right text-[10px] text-muted-foreground">量 {num(item.amount_ratio_5d)}x · {amount(item.amount_yi)}</span>
        </div>)} empty="暂无放量下跌股" />
        <SmallList title="高位断板" count={r.high_board_broken_count} items={(r.high_board_broken || []).map(item => <div key={item.symbol} className="flex items-center gap-2 text-[11px]">
          <span className="min-w-0 flex-1 truncate">{item.name}<span className="ml-1 text-[10px] text-muted-foreground">{item.symbol}</span></span>
          <span className="shrink-0 text-[10px] text-muted-foreground">昨 {item.prev_days} 板</span>
          <span className={`w-14 shrink-0 text-right tabular-nums ${pctTone(item.change_pct)}`}>{pct(item.change_pct)}</span>
        </div>)} empty="暂无高位断板股" />
        <SmallList title="昨涨停掉队" count={r.prev_limit_loser_count} items={(r.prev_limit_losers || []).map(item => <div key={item.symbol} className="flex items-center gap-2 text-[11px]">
          <span className="min-w-0 flex-1 truncate">{item.name}<span className="ml-1 text-[10px] text-muted-foreground">{item.symbol}</span></span>
          <span className="shrink-0 text-[10px] text-muted-foreground">昨 {item.prev_limit_up_days} 板</span>
          <span className={`w-14 shrink-0 text-right tabular-nums ${pctTone(item.change_pct)}`}>{pct(item.change_pct)}</span>
        </div>)} empty="昨日涨停今日未明显掉队" shown={3} />
        {r.approx_note && <p className="mt-2 text-[10px] leading-4 text-muted-foreground/70">{r.approx_note}</p>}
      </MapCard>
    </div>

    <section className="card p-4" aria-label="明日行动板">
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="flex items-center gap-1.5 text-[13px] font-semibold"><Layers className="h-4 w-4 text-primary" />明日行动板</h2>
        <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary">观察池 {totalItems} / 目标 {a.target_min ?? 5}–{a.target_max ?? 8} 只</span>
        <span className={`rounded px-1.5 py-0.5 text-[10px] ${biasTone}`}>{a.bias || '等确认'}</span>
        <span className="text-[10px] text-muted-foreground">情绪 × 资金 × 风险约束</span>
      </header>
      {a.data_note && <p className="mt-1 text-[10px] text-muted-foreground">{a.data_note}</p>}
      <div className="mt-3 grid gap-2 md:grid-cols-2 xl:grid-cols-4">
        {buckets.map(bucket => <div key={bucket.key} className="min-w-0 rounded-lg border border-border/50 bg-muted/10 p-2.5">
          <div className="mb-2 flex items-center justify-between">
            <h3 className="text-[12px] font-semibold">{bucket.label}</h3>
            <span className="text-[10px] text-muted-foreground">{bucket.items.length} 只</span>
          </div>
          {bucket.items.length === 0
            ? <p className="text-[11px] leading-5 text-muted-foreground">今日无符合规则的标的，不为凑数放宽条件。</p>
            : <div className="space-y-2">
              {bucket.items.map(item => <article key={item.symbol} className="rounded-md border border-border/40 bg-background/40 p-2">
                <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
                  <span className="text-[12px] font-semibold">{item.name}</span>
                  <span className="font-mono text-[10px] text-muted-foreground">{item.symbol}</span>
                  <span className="ml-auto rounded bg-accent/70 px-1 text-[9px] text-muted-foreground">{item.role}</span>
                </div>
                <p className="mt-1 text-[11px] leading-5 text-foreground/80">{item.thesis}</p>
                <p className="mt-1 text-[10px] leading-5 text-amber-300/90"><span className="font-medium">触发观察：</span>{item.trigger}</p>
                <p className="mt-0.5 text-[10px] leading-5 text-muted-foreground"><span className="font-medium">失效条件：</span>{item.invalidation}</p>
                <div className="mt-1 flex flex-wrap gap-1 text-[9px] text-muted-foreground">
                  {bucket.key === 'leader' && <>
                    <span className="rounded bg-accent/60 px-1 py-0.5">连板 {item.metrics?.limit_up_days ?? '—'}</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">首封 {item.metrics?.first_seal ?? '—'}</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">开板 {item.metrics?.break_count ?? '—'} 次</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">{item.metrics?.sector || '—'} {item.metrics?.sector_limit_up_count ?? '—'} 家</span>
                  </>}
                  {bucket.key === 'broken_reverse' && <>
                    <span className="rounded bg-accent/60 px-1 py-0.5">昨 {item.metrics?.prev_limit_up_days ?? '—'} 板</span>
                    <span className={`rounded px-1 py-0.5 ${pctTone(item.metrics?.change_pct as number | null)}`}>今日 {pct(item.metrics?.change_pct as number | null)}</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">成交 {amount(item.metrics?.amount_yi as number | null)}</span>
                  </>}
                  {bucket.key === 'resilient' && <>
                    <span className={`rounded px-1 py-0.5 ${pctTone(item.metrics?.change_pct as number | null)}`}>今日 {pct(item.metrics?.change_pct as number | null)}</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">相对中位 +{num(item.metrics?.relative_to_median_pct as number | null, 2)}%</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">成交 {amount(item.metrics?.amount_yi as number | null)}</span>
                  </>}
                  {bucket.key === 'low_volume' && <>
                    <span className={`rounded px-1 py-0.5 ${pctTone(item.metrics?.change_pct as number | null)}`}>今日 {pct(item.metrics?.change_pct as number | null)}</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">量为前5日均值 {num(item.metrics?.volume_ratio_5d as number | null)}x</span>
                    <span className="rounded bg-accent/60 px-1 py-0.5">距20日高 {num(((1 - Number(item.metrics?.position_20d || 0)) * 100), 1)}%</span>
                  </>}
                </div>
              </article>)}
            </div>}
        </div>)}
      </div>
    </section>

    {(maps.data_gaps || []).length > 0 && <details className="px-1 text-[10px] leading-5 text-muted-foreground/80">
      <summary className="cursor-pointer">地图数据口径与缺口（{maps.data_gaps!.length}）</summary>
      <ul className="mt-1 space-y-0.5">
        {maps.data_gaps!.map(gap => <li key={gap}>· {gap}</li>)}
      </ul>
    </details>}
  </div>
}
