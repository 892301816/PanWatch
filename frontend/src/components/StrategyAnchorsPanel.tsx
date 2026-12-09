import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { strategyApi, type StrategyAnchors, type StrategyPlaybook } from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@panwatch/base-ui/components/ui/dialog'

const TRIGGER_MODES = [
  { value: 'entry_high', label: '站上入池日最高价' },
  { value: 'prev_high', label: '站上前一日高点' },
  { value: 'pct', label: '较入池收盘再涨 %' },
  { value: 'price', label: '指定价格' },
] as const

const INVALID_MODES = [
  { value: 'low5', label: '跌破近 5 日低点' },
  { value: 'pct', label: '较入池收盘回撤 %' },
  { value: 'price', label: '指定价格' },
] as const

function anchorsSummary(item: StrategyPlaybook): string {
  const anchors = item.config?.anchors
  if (!anchors) return '未设置（按入池日最高 / 近5日低点）'
  const trigger = TRIGGER_MODES.find(mode => mode.value === anchors.trigger?.mode)?.label || '入池日最高'
  const invalid = INVALID_MODES.find(mode => mode.value === anchors.invalid?.mode)?.label || '近5日低点'
  const days = anchors.expire_days ? ` · ${anchors.expire_days} 天` : ''
  return `等：${trigger}；失效：${invalid}${days}`
}

interface Props {
  onChanged?: () => void
}

/** 「等什么」配置：策略自带的价格锚点，决定观察单的触发价、失效价与有效期。 */
export default function StrategyAnchorsPanel({ onChanged }: Props) {
  const [items, setItems] = useState<StrategyPlaybook[]>([])
  const [loading, setLoading] = useState(false)
  const [editing, setEditing] = useState<StrategyPlaybook | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const [triggerMode, setTriggerMode] = useState<string>('entry_high')
  const [triggerValue, setTriggerValue] = useState('')
  const [invalidMode, setInvalidMode] = useState<string>('low5')
  const [invalidValue, setInvalidValue] = useState('')
  const [expireDays, setExpireDays] = useState('2')

  const load = async () => {
    setLoading(true)
    try {
      const data = await strategyApi.playbooks()
      setItems((data.items || []).filter(item => item.enabled))
    } catch (err: any) {
      setError(err?.message || '策略加载失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const openEditor = (item: StrategyPlaybook) => {
    const anchors = item.config?.anchors
    setTriggerMode(anchors?.trigger?.mode || 'entry_high')
    setTriggerValue(anchors?.trigger?.value != null ? String(anchors.trigger.value) : '')
    setInvalidMode(anchors?.invalid?.mode || 'low5')
    setInvalidValue(anchors?.invalid?.value != null ? String(anchors.invalid.value) : '')
    setExpireDays(String(anchors?.expire_days ?? 2))
    setEditing(item)
    setError('')
  }

  const save = async () => {
    if (!editing) return
    const anchors: StrategyAnchors = {
      trigger: {
        mode: triggerMode as StrategyAnchors['trigger'] extends undefined ? never : any,
        ...(triggerMode === 'pct' || triggerMode === 'price'
          ? { value: Number(triggerValue) }
          : {}),
      },
      invalid: {
        mode: invalidMode as any,
        ...(invalidMode === 'pct' || invalidMode === 'price'
          ? { value: Number(invalidValue) }
          : {}),
      },
      expire_days: Math.max(1, Math.min(10, Number(expireDays) || 2)),
    }
    setSaving(true)
    setError('')
    try {
      await strategyApi.save({
        scope: editing.scope,
        symbol: editing.symbol,
        name: editing.name,
        buy: editing.buy,
        sell: editing.sell,
        avoid: editing.avoid,
        note: editing.note,
        enabled: editing.enabled,
        market: editing.market,
        timing: editing.timing,
        config: { ...(editing.config || {}), anchors },
      })
      setEditing(null)
      await load()
      onChanged?.()
    } catch (err: any) {
      setError(err?.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="mt-5">
      <div className="mb-2 flex items-center gap-2">
        <h2 className="text-[13.5px] font-semibold">「为什么」与「等什么」怎么来的</h2>
        <span className="text-[11.5px] text-muted-foreground">
          已启用策略 {items.length} 张 · 点「设置等什么」改触发价与失效价
        </span>
      </div>
      {error && <p className="text-[12px] text-rose-600 dark:text-rose-400">{error}</p>}
      <div className="overflow-hidden rounded-xl border border-border/60 bg-card">
        {loading && items.length === 0 && (
          <p className="flex items-center gap-2 px-3 py-2 text-[12px] text-muted-foreground">
            <Loader2 size={12} className="animate-spin" /> 加载策略…
          </p>
        )}
        {!loading && items.length === 0 && (
          <p className="px-3 py-3 text-[12px] text-muted-foreground">
            还没有启用的策略卡。到「策略中心 → 我的策略」建一张全局策略，这里会显示它的锚点与命中条件。
          </p>
        )}
        {items.map(item => (
          <div
            key={item.id}
            className="flex flex-wrap items-center gap-2 border-t border-border/60 px-3 py-2 text-[12.5px] first:border-t-0"
          >
            <span className="font-medium">{item.name}</span>
            <span className="rounded-md border border-border bg-muted/50 px-1.5 py-0.5 text-[10.5px] text-muted-foreground">
              {item.scope === 'global' ? '全局' : `仅 ${item.symbol}`}
            </span>
            <span className="text-[11.5px] text-muted-foreground">
              买入条件 {item.buy?.length ?? 0} 条 · 为什么会写：命中几条、哪几条
            </span>
            <span className="ml-auto text-[11.5px] text-muted-foreground">{anchorsSummary(item)}</span>
            <Button size="sm" variant="ghost" onClick={() => openEditor(item)}>
              设置等什么
            </Button>
          </div>
        ))}
      </div>

      <Dialog open={editing !== null} onOpenChange={open => { if (!open) setEditing(null) }}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>设置「等什么」 · {editing?.name}</DialogTitle>
            <DialogDescription>
              观察单建单时按这里的口径算好触发价与失效价；不设置就按入池日最高 / 近 5 日低点。
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 text-[12.5px]">
            <label className="block">
              <span className="text-muted-foreground">触发方式</span>
              <select
                className="mt-1 w-full rounded-lg border border-border bg-background px-2 py-1.5"
                value={triggerMode}
                onChange={event => setTriggerMode(event.target.value)}
              >
                {TRIGGER_MODES.map(mode => (
                  <option key={mode.value} value={mode.value}>{mode.label}</option>
                ))}
              </select>
            </label>
            {(triggerMode === 'pct' || triggerMode === 'price') && (
              <label className="block">
                <span className="text-muted-foreground">{triggerMode === 'pct' ? '再涨百分比（%）' : '触发价（元）'}</span>
                <input
                  className="mt-1 w-full rounded-lg border border-border bg-background px-2 py-1.5"
                  value={triggerValue}
                  onChange={event => setTriggerValue(event.target.value)}
                  inputMode="decimal"
                />
              </label>
            )}
            <label className="block">
              <span className="text-muted-foreground">失效方式</span>
              <select
                className="mt-1 w-full rounded-lg border border-border bg-background px-2 py-1.5"
                value={invalidMode}
                onChange={event => setInvalidMode(event.target.value)}
              >
                {INVALID_MODES.map(mode => (
                  <option key={mode.value} value={mode.value}>{mode.label}</option>
                ))}
              </select>
            </label>
            {(invalidMode === 'pct' || invalidMode === 'price') && (
              <label className="block">
                <span className="text-muted-foreground">{invalidMode === 'pct' ? '回撤百分比（%）' : '失效价（元）'}</span>
                <input
                  className="mt-1 w-full rounded-lg border border-border bg-background px-2 py-1.5"
                  value={invalidValue}
                  onChange={event => setInvalidValue(event.target.value)}
                  inputMode="decimal"
                />
              </label>
            )}
            <label className="block">
              <span className="text-muted-foreground">观察有效期（交易日，1–10）</span>
              <input
                className="mt-1 w-full rounded-lg border border-border bg-background px-2 py-1.5"
                value={expireDays}
                onChange={event => setExpireDays(event.target.value)}
                inputMode="numeric"
              />
            </label>
            {error && <p className="text-rose-600 dark:text-rose-400">{error}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <Button variant="ghost" onClick={() => setEditing(null)}>取消</Button>
              <Button variant="secondary" disabled={saving} onClick={() => void save()}>
                {saving ? <Loader2 size={14} className="mr-1 animate-spin" /> : null}
                保存
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </section>
  )
}
