import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Bell, ExternalLink, Newspaper, RefreshCw, Sparkles, Star, Zap } from 'lucide-react'
import { fetchAPI } from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'

interface MessageItem {
  id: string
  source: string
  title: string
  content: string
  time: string
  url: string
  category: string
  importance: number
  symbols: string[]
  in_watchlist: boolean
  in_position: boolean
  event?: string
  sectors?: string[]
  valuable?: boolean
  push_worthy?: boolean
  valuable_reason?: string
  radar_score?: number
  related_symbols?: string[]
}

interface RadarConfig {
  enabled: boolean
  push: boolean
  agent: boolean
  has_default_channel: boolean
  watermark?: string
  last_scan_at?: string
  last_alert_at?: string
  last_error?: string
  last_summary?: string
}

interface FeedResponse {
  refreshing?: boolean
  updated_at?: string
  refresh_error?: string
  total: number
  returned: number
  hours: number
  watchlist_size: number
  watchlist_hits: number
  position_size: number
  position_hits: number
  valuable_count?: number
  category_counts: Record<string, number>
  source_counts: Record<string, number>
  items: MessageItem[]
  brief: string
  disclaimer: string
  radar?: RadarConfig
}

const HOUR_OPTIONS = [
  { value: 6, label: '6小时' },
  { value: 24, label: '24小时' },
  { value: 72, label: '3天' },
  { value: 168, label: '7天' },
]

const CATEGORY_COLORS: Record<string, string> = {
  政策监管: 'bg-blue-500/15 text-blue-600 dark:text-blue-400',
  宏观数据: 'bg-violet-500/15 text-violet-600 dark:text-violet-400',
  公司事件: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400',
  行业催化: 'bg-amber-500/15 text-amber-600 dark:text-amber-400',
  海外地缘: 'bg-rose-500/15 text-rose-600 dark:text-rose-400',
  其他: 'bg-accent text-muted-foreground',
}

const CLAMP_2_LINES = {
  display: '-webkit-box',
  WebkitBoxOrient: 'vertical',
  WebkitLineClamp: 2,
  overflow: 'hidden',
} as const

function formatRadarTime(value?: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export default function MessagesPage() {
  const sequence = useRef(0)
  const briefActive = useRef(false)
  const briefScope = useRef('')
  const [data, setData] = useState<FeedResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [hours, setHours] = useState(168)
  const [category, setCategory] = useState<string>('')
  const [watchlistOnly, setWatchlistOnly] = useState(false)
  const [positionOnly, setPositionOnly] = useState(false)
  const [valuableOnly, setValuableOnly] = useState(false)
  const [briefLoading, setBriefLoading] = useState(false)
  const [radarSaving, setRadarSaving] = useState('')
  const [radarScanning, setRadarScanning] = useState(false)
  const [modal, setModal] = useState<{ open: boolean; symbol: string; name: string }>({
    open: false,
    symbol: '',
    name: '',
  })

  const load = useCallback(
    async (withBrief = false, refresh = false) => {
      const request = ++sequence.current
      if (withBrief) briefActive.current = true
      try {
        setError('')
        const qs = new URLSearchParams({ hours: String(hours), limit: '300' })
        if (category) qs.set('category', category)
        if (watchlistOnly) qs.set('watchlist_only', 'true')
        if (positionOnly) qs.set('position_only', 'true')
        if (withBrief) qs.set('with_brief', 'true')
        if (refresh) qs.set('refresh', 'true')
        const res = await fetchAPI<FeedResponse>(`/messages/feed?${qs.toString()}`)
        if (request === sequence.current) {
          const scope = [hours, category, watchlistOnly, positionOnly].join('|')
          if (withBrief) briefScope.current = scope
          setData(prev => ({
            ...res,
            brief: withBrief ? res.brief : briefScope.current === scope ? prev?.brief || res.brief : '',
          }))
        }
      } catch (e) {
        if (request === sequence.current) setError(e instanceof Error ? e.message : '加载失败')
      } finally {
        if (request === sequence.current) setLoading(false)
        if (withBrief) {
          briefActive.current = false
          setBriefLoading(false)
        }
      }
    },
    [hours, category, watchlistOnly, positionOnly],
  )

  useEffect(() => {
    setLoading(true)
    void load()
    const timer = window.setInterval(() => {
      if (!document.hidden && !briefActive.current) void load()
    }, 10000)
    return () => {
      sequence.current += 1
      window.clearInterval(timer)
    }
  }, [load])

  const updateRadar = useCallback(
    async (patch: Partial<Pick<RadarConfig, 'enabled' | 'push' | 'agent'>>) => {
      if (!data?.radar) return
      const field = Object.keys(patch)[0] || ''
      setRadarSaving(field)
      setData(prev =>
        prev?.radar ? { ...prev, radar: { ...prev.radar, ...patch } } : prev,
      )
      try {
        const updated = await fetchAPI<RadarConfig>('/messages/radar', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(patch),
        })
        setData(prev => (prev ? { ...prev, radar: updated } : prev))
      } catch (e) {
        setError(e instanceof Error ? e.message : '雷达设置保存失败')
        void load()
      } finally {
        setRadarSaving('')
      }
    },
    [data?.radar, load],
  )

  const scanRadarNow = useCallback(async () => {
    setRadarScanning(true)
    try {
      await fetchAPI<{ ok?: boolean; bootstrap?: boolean; new?: number; valuable?: number; pushed?: number; error?: string }>(
        '/messages/radar/scan',
        { method: 'POST' },
      )
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '扫描失败')
    } finally {
      setRadarScanning(false)
    }
  }, [load])

  const categories = useMemo(() => {
    if (!data) return []
    const order = ['政策监管', '宏观数据', '公司事件', '行业催化', '海外地缘', '其他']
    return order.filter(c => (data.category_counts[c] || 0) > 0)
  }, [data])

  const filteredItems = useMemo(() => {
    if (!data) return []
    return valuableOnly ? data.items.filter(m => m.valuable) : data.items
  }, [data, valuableOnly])

  const highlights = useMemo(() => {
    if (!data) return []
    return data.items
      .filter(m => m.valuable)
      .slice()
      .sort((a, b) => {
        const pushDiff = Number(Boolean(b.push_worthy)) - Number(Boolean(a.push_worthy))
        if (pushDiff !== 0) return pushDiff
        return (b.radar_score || 0) - (a.radar_score || 0)
      })
      .slice(0, 6)
  }, [data])

  // 无筛选时按分类分组展示；选了某个分类就是平铺
  const grouped = useMemo(() => {
    if (!data) return []
    if (category) return [{ cat: category, items: filteredItems }]
    const buckets = new Map<string, MessageItem[]>()
    for (const m of filteredItems) {
      const list = buckets.get(m.category) || []
      list.push(m)
      buckets.set(m.category, list)
    }
    const order = ['政策监管', '宏观数据', '公司事件', '行业催化', '海外地缘', '其他']
    return order
      .filter(c => buckets.has(c))
      .map(c => ({ cat: c, items: buckets.get(c)! }))
  }, [data, category, filteredItems])

  const radar = data?.radar
  const valuableCount = data ? data.items.filter(m => m.valuable).length : 0
  const windowLabel = data
    ? HOUR_OPTIONS.find(o => o.value === data.hours)?.label || `${data.hours}小时`
    : ''

  const renderSymbolButtons = (symbols: string[], limit = 4) => (
    <span className="inline-flex flex-wrap gap-1 align-middle">
      {symbols.slice(0, limit).map(s => (
        <button
          key={s}
          type="button"
          onClick={() => setModal({ open: true, symbol: s, name: '' })}
          className="rounded bg-accent px-1 text-[9px] text-muted-foreground transition-colors hover:bg-primary hover:text-primary-foreground"
        >
          {s}
        </button>
      ))}
    </span>
  )

  return (
    <div className="mx-auto max-w-5xl space-y-3 p-3">
      <div className="card p-4">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <Newspaper className="h-4 w-4 text-primary" />
          <h1 className="text-sm font-semibold">消息</h1>
          <span className="text-[11px] text-muted-foreground">
            快讯与公告归集 · 自动打板块/催化标签 · 重要消息雷达（规则筛选，仅供研究参考）
          </span>
        </div>

        {/* 筛选器 */}
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <div className="flex overflow-hidden rounded border border-border">
            {HOUR_OPTIONS.map(o => (
              <button
                key={o.value}
                type="button"
                onClick={() => setHours(o.value)}
                className={`px-2 py-0.5 transition-colors ${hours === o.value ? 'bg-primary text-primary-foreground' : 'hover:bg-accent'}`}
              >
                {o.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => setValuableOnly(v => !v)}
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 transition-colors ${
              valuableOnly ? 'border-amber-500/60 bg-amber-500/15 text-amber-700 dark:text-amber-300' : 'border-border hover:bg-accent'
            }`}
            title="只看被重要消息雷达标记的线索"
          >
            <Bell className="h-3 w-3" />
            只看重要{data ? `（${valuableCount}）` : ''}
          </button>

          <button
            type="button"
            onClick={() => setWatchlistOnly(v => !v)}
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 transition-colors ${
              watchlistOnly ? 'border-primary bg-primary/10 text-primary' : 'border-border hover:bg-accent'
            }`}
          >
            <Star className={`h-3 w-3 ${watchlistOnly ? 'fill-current' : ''}`} />
            只看自选股{data ? `（${data.watchlist_hits}）` : ''}
          </button>

          <button
            type="button"
            onClick={() => setPositionOnly(v => !v)}
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 transition-colors ${
              positionOnly ? 'border-primary bg-primary/10 text-primary' : 'border-border hover:bg-accent'
            }`}
            title="只看命中持仓股的消息"
          >
            只看持仓{data ? `（${data.position_hits}）` : ''}
          </button>

          <div className="flex flex-wrap gap-1">
            <button
              type="button"
              onClick={() => setCategory('')}
              className={`rounded px-2 py-0.5 transition-colors ${!category ? 'bg-primary text-primary-foreground' : 'hover:bg-accent'}`}
            >
              全部{data ? ` ${data.total}` : ''}
            </button>
            {categories.map(c => (
              <button
                key={c}
                type="button"
                onClick={() => setCategory(c === category ? '' : c)}
                className={`rounded px-2 py-0.5 transition-colors ${
                  category === c ? 'bg-primary text-primary-foreground' : 'hover:bg-accent'
                }`}
              >
                {c} {data?.category_counts[c]}
              </button>
            ))}
          </div>

          <div className="ml-auto flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              className="h-6 text-[11px]"
              disabled={briefLoading}
              onClick={() => {
                setBriefLoading(true)
                void load(true)
              }}
            >
              <Sparkles className={`h-3 w-3 ${briefLoading ? 'animate-pulse' : ''}`} />
              {briefLoading ? '生成中…' : 'AI 汇总'}
            </Button>
            <button
              type="button"
              onClick={() => void load(false, true)}
              className="text-muted-foreground transition-colors hover:text-primary"
              title="刷新"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        {data && (
          <div className="mt-2 text-[11px] text-muted-foreground">
            {data.refreshing ? '正在后台更新消息 · ' : '本地消息缓存 · '}
            {data.updated_at ? `更新于 ${new Date(data.updated_at).toLocaleTimeString()} · ` : ''}
            {data.refresh_error && <span className="text-amber-600">{data.refresh_error} · </span>}
            时间窗 {windowLabel} · 共 {data.total} 条{data.total > data.items.length ? `（展示 ${data.items.length} 条）` : ''} · 重点 {valuableCount} 条 · 自选 {data.watchlist_size} 只/命中 {data.watchlist_hits} 条 · 持仓{' '}
            {data.position_size} 只/命中 {data.position_hits} 条
          </div>
        )}
      </div>

      {radar && (
        <div className="card p-3">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <div className="flex items-center gap-1.5 text-[12px] font-medium">
              <Bell className="h-3.5 w-3.5 text-amber-500" />
              重要消息雷达
              <span className={`rounded px-1.5 py-0.5 text-[9px] font-normal ${radar.enabled ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400' : 'bg-accent text-muted-foreground'}`}>
                {radar.enabled ? '运行中' : '已关闭'}
              </span>
            </div>
            <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted-foreground">
              <Switch
                className="scale-75"
                checked={radar.enabled}
                disabled={radarSaving !== ''}
                onCheckedChange={checked => void updateRadar({ enabled: checked })}
              />
              自动监测
            </label>
            <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted-foreground">
              <Switch
                className="scale-75"
                checked={radar.push}
                disabled={!radar.enabled || radarSaving !== ''}
                onCheckedChange={checked => void updateRadar({ push: checked })}
              />
              发生重要消息时推送通知
            </label>
            <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted-foreground">
              <Switch
                className="scale-75"
                checked={radar.agent}
                disabled={!radar.enabled || radarSaving !== ''}
                onCheckedChange={checked => void updateRadar({ agent: checked })}
              />
              交易时段触发盘中 Agent 分析
            </label>
            <button
              type="button"
              onClick={() => void scanRadarNow()}
              disabled={!radar.enabled || radarScanning}
              className="ml-auto inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-accent disabled:cursor-not-allowed disabled:opacity-50"
              title="立即扫描一次新快讯；不会补推历史消息"
            >
              <Zap className={`h-3 w-3 ${radarScanning ? 'animate-pulse' : ''}`} />
              {radarScanning ? '扫描中…' : '立即扫描'}
            </button>
          </div>
          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
            <span>每 3 分钟扫描新快讯，仅单一高置信事件进入推送；不补推历史消息。</span>
            {radar.last_scan_at && <span>上次扫描 {formatRadarTime(radar.last_scan_at)}</span>}
            {radar.last_alert_at && <span>上次告警 {formatRadarTime(radar.last_alert_at)}</span>}
            {radar.last_summary && <span>{radar.last_summary}</span>}
            {radar.last_error && <span className="text-amber-600">最近问题：{radar.last_error}</span>}
          </div>
          {radar.enabled && radar.push && !radar.has_default_channel && (
            <div className="mt-1.5 text-[10px] text-amber-600">
              未检测到已启用的默认通知渠道，重要消息暂时无法送达；请先在通知渠道里启用一个默认渠道。
            </div>
          )}
          {radar.enabled && radar.agent && (
            <div className="mt-1.5 text-[10px] text-muted-foreground">
              盘中 Agent 只会在对应市场交易时段、且匹配到自选/持仓股（或同板块近期消息关联出的标的）时触发；非交易时段只推送不触发，避免占用模型调用与误报。
            </div>
          )}
        </div>
      )}

      {error && (
        <div className="rounded bg-destructive/10 px-3 py-2 text-[12px] text-destructive">{error}</div>
      )}

      {data?.brief && (
        <div className="card border-primary/30 p-3">
          <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-primary">
            <Sparkles className="h-3.5 w-3.5" />
            AI 汇总
          </div>
          <div className="whitespace-pre-wrap text-[12px] leading-relaxed">{data.brief}</div>
        </div>
      )}

      {!loading && data && data.items.length > 0 && !valuableOnly && highlights.length > 0 && (
        <div className="card border-amber-500/30 p-4">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <span className="flex h-5 w-5 items-center justify-center rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-400">
              <Bell className="h-3 w-3" />
            </span>
            <span className="text-[13px] font-semibold">重点关注</span>
            <span className="text-[11px] text-muted-foreground">
              重要消息雷达 · 规则识别的重要线索与关联板块，不是买卖建议
            </span>
          </div>
          <div className="space-y-2">
            {highlights.map(m => (
              <div key={m.id} className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-3">
                <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-muted-foreground">
                  {m.event && (
                    <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-700 dark:text-amber-300">
                      {m.event}
                    </span>
                  )}
                  {(m.sectors || []).slice(0, 4).map(sector => (
                    <span key={sector} className="rounded bg-background/70 px-1.5 py-0.5 text-foreground/80">
                      {sector}
                    </span>
                  ))}
                  {m.push_worthy && (
                    <span className="rounded bg-primary/10 px-1.5 py-0.5 text-primary">推送级</span>
                  )}
                  <span className="ml-auto font-mono">
                    {m.time} · {m.source}
                  </span>
                </div>
                <div className="mt-1.5 text-[13px] font-medium leading-snug">
                  {m.url ? (
                    <a href={m.url} target="_blank" rel="noreferrer" className="hover:text-primary hover:underline">
                      {m.title}
                      <ExternalLink className="ml-1 inline h-3 w-3 opacity-50" />
                    </a>
                  ) : (
                    m.title
                  )}
                </div>
                {m.valuable_reason && (
                  <p className="mt-1 text-[11px] leading-relaxed text-amber-700 dark:text-amber-300">
                    为何重要：{m.valuable_reason}
                  </p>
                )}
                {m.content && (
                  <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground" style={CLAMP_2_LINES}>
                    {m.content}
                  </p>
                )}
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[10px] text-muted-foreground">
                  {m.in_position && (
                    <span className="rounded bg-rose-500/15 px-1 font-medium text-rose-500">持仓相关</span>
                  )}
                  {m.in_watchlist && (
                    <span className="inline-flex items-center gap-0.5 text-amber-600 dark:text-amber-400">
                      <Star className="h-3 w-3 fill-current" />
                      自选相关
                    </span>
                  )}
                  {m.symbols.length > 0 && renderSymbolButtons(m.symbols, 5)}
                  {(m.related_symbols || []).length > 0 && (
                    <span className="inline-flex flex-wrap items-center gap-1">
                      <span className="text-muted-foreground/80">相关自选</span>
                      {renderSymbolButtons(m.related_symbols || [], 5)}
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {loading ? (
        <div className="card py-10 text-center text-[12px] text-muted-foreground">加载中…</div>
      ) : !data || filteredItems.length === 0 ? (
        <div className="card py-10 text-center text-[12px] text-muted-foreground">
          {data?.refreshing ? '缓存暂无消息，正在后台获取…' : valuableOnly ? '当前筛选下没有重要线索 · 试试关闭「只看重要」或拉长时间窗' : '该条件下暂无消息'}
          {!valuableOnly && (watchlistOnly || positionOnly)
            ? ` · 试试取消「${positionOnly ? '只看持仓' : '只看自选股'}」`
            : ''}
        </div>
      ) : (
        grouped.map(({ cat, items }) => (
          <div key={cat} className="card p-4">
            <div className="mb-2 flex items-center gap-2">
              <span className={`rounded px-1.5 py-0.5 text-[10px] ${CATEGORY_COLORS[cat] || CATEGORY_COLORS['其他']}`}>
                {cat}
              </span>
              <span className="text-[11px] text-muted-foreground">{items.length} 条</span>
            </div>
            <div className="divide-y divide-border/40">
              {items.map(m => (
                <div key={m.id} className="flex items-start gap-2 py-1.5">
                  {m.in_position && (
                    <span
                      className="mt-0.5 shrink-0 rounded bg-rose-500/15 px-1 text-[9px] font-medium text-rose-500"
                      title="持仓股相关"
                    >
                      持
                    </span>
                  )}
                  {m.in_watchlist && (
                    <Star className="mt-0.5 h-3 w-3 shrink-0 fill-amber-400 text-amber-400" />
                  )}
                  <span className="mt-0.5 shrink-0 font-mono text-[11px] text-muted-foreground">
                    {m.time}
                  </span>
                  <span className="mt-0.5 shrink-0 rounded bg-accent px-1 text-[9px] text-muted-foreground">
                    {m.source}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1">
                      {m.event && (
                        <span className="rounded bg-amber-500/15 px-1 text-[9px] text-amber-700 dark:text-amber-300">
                          {m.event}
                        </span>
                      )}
                      {(m.sectors || []).slice(0, 3).map(sector => (
                        <span key={sector} className="rounded bg-primary/10 px-1 text-[9px] text-primary">
                          {sector}
                        </span>
                      ))}
                      {m.valuable && (
                        <span className="rounded bg-amber-500/10 px-1 text-[9px] text-amber-700 dark:text-amber-300">
                          重点线索
                        </span>
                      )}
                    </div>
                    <div className="text-[12px] leading-snug">
                      {m.url ? (
                        <a
                          href={m.url}
                          target="_blank"
                          rel="noreferrer"
                          className="hover:text-primary hover:underline"
                        >
                          {m.title}
                          <ExternalLink className="ml-1 inline h-3 w-3 opacity-50" />
                        </a>
                      ) : (
                        m.title
                      )}
                    </div>
                    {m.content && (
                      <p className="mt-0.5 text-[11px] leading-snug text-muted-foreground/85" style={CLAMP_2_LINES}>
                        {m.content}
                      </p>
                    )}
                    {(m.symbols.length > 0 || (m.related_symbols || []).length > 0) && (
                      <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[9px] text-muted-foreground">
                        {m.symbols.length > 0 && renderSymbolButtons(m.symbols, 4)}
                        {(m.related_symbols || []).length > 0 && m.symbols.length === 0 && (
                          <>
                            <span className="text-muted-foreground/70">相关自选</span>
                            {renderSymbolButtons(m.related_symbols || [], 4)}
                          </>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ))
      )}

      {data?.disclaimer && (
        <div className="px-1 text-[10px] leading-relaxed text-muted-foreground/70">{data.disclaimer}</div>
      )}

      <StockInsightModal
        open={modal.open}
        onOpenChange={o => setModal(m => ({ ...m, open: o }))}
        symbol={modal.symbol}
        market="CN"
        stockName={modal.name}
      />
    </div>
  )
}
