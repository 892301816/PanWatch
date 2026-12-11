import { useEffect, useState } from 'react'
import { fetchAPI } from '@panwatch/api'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@panwatch/base-ui/components/ui/dialog'

type Config = {
  base_scores: Record<string, number>
  action_rules: Record<string, number>
  action_thresholds: Record<string, number>
  score_rules: Record<string, number>
  suggestion_rules: Record<string, number>
  validity: { market_min_score: number; watch_min_score: number; min_plan_quality: number; actions: string[] }
}

const sectionTitles: Record<string, string> = {
  base_scores: '动作基础分',
  action_rules: '档位判定规则（决定建仓/加仓/观望/回避）',
  action_thresholds: '档位阈值',
  score_rules: '加减项（决定排序分数）',
  suggestion_rules: '自选 / Agent 建议加减项',
}

const labels: Record<string, string> = {
  buy: '建仓', add: '加仓', hold: '持有', watch: '观望', alert: '提醒', reduce: '减仓', sell: '卖出', avoid: '回避',
  ma_bull: '均线多头', ma_bear: '均线空头',
  macd_golden: 'MACD 金叉', macd_dead: 'MACD 死叉',
  volume_up: '放量', volume_down: '缩量', volume_up_ratio: '放量阈值(倍)', volume_down_ratio: '缩量阈值(倍)',
  pct_ok: '涨幅适中加分', pct_ok_min: '涨幅下限%', pct_ok_max: '涨幅上限%',
  pct_hot: '涨幅过热扣分', pct_hot_min: '过热阈值%',
  pct_rebound: '超跌反弹加分', pct_rebound_max: '超跌阈值%',
  support_near: '回踩支撑加分', support_near_pct: '支撑附近范围%',
  tag_each: '每个标签加分', tag_cap: '标签加分上限',
  turnover_high: '成交额高加分', turnover_high_amount: '成交额高阈值(元)',
  turnover_mid: '成交额中加分', turnover_mid_amount: '成交额中阈值(元)',
  rsi_oversold: 'RSI 超卖加分', rsi_overbought: 'RSI 超买扣分',
  kdj_golden: 'KDJ 金叉加分', kdj_dead: 'KDJ 死叉扣分',
  volume_high: '量比高加分', volume_high_ratio: '量比高阈值', volume_mid: '量比中加分', volume_mid_ratio: '量比中阈值',
  context_bonus_max: '上下文质量加分上限', context_penalty_min: '上下文质量扣分下限',
  fresh_hours: '新鲜度小时', fresh_bonus: '新鲜度加分', stale_hours: '过时小时', stale_penalty: '过时扣分',
  market_min_score: '市场池最低分', watch_min_score: '关注池最低分', min_plan_quality: '计划质量下限',
}

const formatValue = (key: string, value: number) => {
  if (key.endsWith('_amount')) return (value / 1e8).toFixed(1)
  return Number.isInteger(value) ? String(value) : String(value)
}

export default function ScoringSettingsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const [config, setConfig] = useState<Config | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setError('')
    fetchAPI<{ config: Config }>('/recommendations/scoring-config')
      .then(res => setConfig(res.config))
      .catch(err => setError(err instanceof Error ? err.message : '读取失败'))
  }, [open])

  const patch = (section: string, key: string, value: string) => {
    setConfig(prev => {
      if (!prev) return prev
      const numeric = Number(value)
      if (!Number.isFinite(numeric)) return prev
      const sections = prev as unknown as Record<string, Record<string, number>>
      const bucket: Record<string, number> = { ...(sections[section] || {}) }
      bucket[key] = section === 'score_rules' && key.endsWith('_amount') ? numeric * 1e8 : numeric
      return { ...(prev as unknown as Record<string, unknown>), [section]: bucket } as unknown as Config
    })
  }

  const save = async () => {
    if (!config) return
    setBusy(true)
    setError('')
    try {
      const res = await fetchAPI<{ config: Config }>('/recommendations/scoring-config', {
        method: 'PUT',
        body: JSON.stringify(config),
      })
      setConfig(res.config)
      onOpenChange(false)
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  const reset = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await fetchAPI<{ config: Config }>('/recommendations/scoring-config/reset', { method: 'POST' })
      setConfig(res.config)
    } catch (err) {
      setError(err instanceof Error ? err.message : '重置失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
        <DialogTitle>机会打分设置</DialogTitle>
        <DialogDescription>
          改完保存后，下次「扫描系统候选」按新规则重算；档位阈值需满足 回避 &lt; 加仓 &lt; 建仓。
        </DialogDescription>
        {error && <p className="mt-2 text-[12px] text-amber-500">{error}</p>}
        {!config && !error && <p className="mt-3 text-[12px] text-muted-foreground">加载中…</p>}
        {config && (
          <div className="mt-3 space-y-4">
            {Object.entries(sectionTitles).map(([section, title]) => (
              <section key={section}>
                <h4 className="text-[13px] font-medium">{title}</h4>
                <div className="mt-2 grid grid-cols-2 gap-2 md:grid-cols-3">
                  {Object.entries((config as unknown as Record<string, Record<string, number>>)[section]).map(([key, value]) => (
                    <label key={key} className="flex items-center justify-between gap-2 rounded border border-border px-2 py-1 text-[11.5px]">
                      <span className="text-muted-foreground">{labels[key] || key}</span>
                      <input
                        type="number"
                        step="0.1"
                        className="w-20 rounded bg-transparent text-right outline-none"
                        value={formatValue(key, value)}
                        onChange={event => patch(section, key, event.target.value)}
                      />
                    </label>
                  ))}
                </div>
              </section>
            ))}
            <section>
              <h4 className="text-[13px] font-medium">有效候选门槛</h4>
              <div className="mt-2 grid grid-cols-2 gap-2 md:grid-cols-3">
                {(['market_min_score', 'watch_min_score', 'min_plan_quality'] as const).map(key => (
                  <label key={key} className="flex items-center justify-between gap-2 rounded border border-border px-2 py-1 text-[11.5px]">
                    <span className="text-muted-foreground">{labels[key]}</span>
                    <input
                      type="number"
                      step="1"
                      className="w-20 rounded bg-transparent text-right outline-none"
                      value={config.validity[key]}
                      onChange={event => {
                        const numeric = Number(event.target.value)
                        if (!Number.isFinite(numeric)) return
                        setConfig(prev => prev ? { ...prev, validity: { ...prev.validity, [key]: numeric } } : prev)
                      }}
                    />
                  </label>
                ))}
              </div>
            </section>
            <div className="flex items-center justify-end gap-2 pt-1">
              <button className="text-[12px] text-muted-foreground" onClick={() => void reset()} disabled={busy}>恢复默认</button>
              <button className="rounded bg-primary px-3 py-1 text-[12px] text-primary-foreground" onClick={() => void save()} disabled={busy}>
                {busy ? '保存中…' : '保存'}
              </button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
